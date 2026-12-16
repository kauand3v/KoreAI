"""Agent runtime over HTTP: start runs and read their state.

Only mounted when ``RUNS_API_ENABLED=true``. Every request must be
authenticated (see :mod:`app.security.auth`): with ``AUTH_MODE=api_keys``, a
personal key that acts for one tenant; with the shared key, ``RUNS_API_KEY``.
Each run spends LLM tokens, so the runs in flight are capped by
``RUNS_API_MAX_ACTIVE`` and, per tenant, by ``RUNS_MAX_ACTIVE_PER_TENANT``.
Each run records who started it (``created_by``).

Runs execute in the background: ``POST`` answers ``202`` with the new run and
clients poll ``GET /api/v1/runs/{id}`` until its status is ``completed``,
``failed`` or ``cancelled``. Runs are kept in memory, or in SQLite with ``MEMORY_ENABLED``
(task memory), which keeps finished runs across restarts.

A run works for the request's tenant (the key's tenant, or ``X-Tenant-ID``
with the shared key): the Researcher searches that tenant's documents, the
run can belong to one of its conversations, and the run is only listed and
readable by the same tenant. With the shared key and no header a run has no
tenant, as in Phase 2.

``GET /api/v1/runs/{id}/trace`` returns the run's execution trace (spans of
planning, tasks, LLM calls, tool calls, searches and the review); the run
itself is returned without it.

Execution controls (Phase 5), with the ``runs:write`` permission:

- ``POST /api/v1/runs/{id}/cancel`` stops a run in progress. It ends
  ``cancelled``, with who cancelled it as its error, and the cancellation is
  audited. ``409`` when the run already finished.
- ``POST /api/v1/runs/{id}/resume`` starts a new run from a ``failed`` or
  ``cancelled`` one: same objective, conversation and plan, the tasks that
  succeeded are reused and the others run again. It answers ``202`` with the
  new run (``resumed_from`` names the original, which is not changed), and
  counts against the same limits as a new run. ``409`` when the run cannot
  be resumed (completed, still in progress, or stopped before it had a
  plan).
"""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field

from app.api.deps import (
    CurrentPrincipal,
    OptionalTenantId,
    authenticate,
    get_metrics,
    get_orchestrator,
    require,
)
from app.core.config import Settings, get_settings
from app.core.lifecycle import ShuttingDownError
from app.observability.metrics import Metrics
from app.observability.tracing import Span
from app.orchestration import Orchestrator, Run, RunStatus
from app.security import Permission

router = APIRouter(prefix="/api/v1/runs", tags=["runs"], dependencies=[Depends(authenticate)])

#: The trace is served by its own endpoint, not with the run.
_WITHOUT_TRACE = {"trace"}


class RunRequest(BaseModel):
    objective: str = Field(min_length=1, description="What the agents should accomplish.")
    agent: str | None = Field(
        default=None,
        description="Run the objective with this agent only, skipping planning.",
    )
    conversation_id: str | None = Field(
        default=None,
        description="Conversation of the X-Tenant-ID tenant this run continues "
        "(needs MEMORY_ENABLED). Its recent messages are given to the agents, and the "
        "objective and result are added to it when the run completes.",
    )


class RunSummary(BaseModel):
    id: str
    status: RunStatus
    conversation_id: str | None
    created_by: str | None
    resumed_from: str | None
    objective: str
    created_at: datetime
    finished_at: datetime | None


class RunTrace(BaseModel):
    run_id: str
    trace_id: str
    spans: list[Span]


@router.post(
    "",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=Run,
    response_model_exclude=_WITHOUT_TRACE,
    dependencies=[Depends(require(Permission.RUNS_WRITE))],
)
async def start_run(
    body: RunRequest,
    principal: CurrentPrincipal,
    tenant_id: OptionalTenantId,
    orchestrator: Orchestrator = Depends(get_orchestrator),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
    metrics: Metrics | None = Depends(get_metrics),  # noqa: B008
) -> Run:
    if body.agent is not None and body.agent not in orchestrator.agents:
        available = ", ".join(orchestrator.agents_for(tenant_id))
        raise HTTPException(
            422,
            f"unknown agent {body.agent!r} (available: {available})",
        )
    if body.agent is not None and body.agent not in orchestrator.agents_for(tenant_id):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, f"agent {body.agent!r} is not available for this tenant"
        )
    _check_capacity(orchestrator, settings, metrics, tenant_id)
    try:
        return orchestrator.submit(
            body.objective,
            agent=body.agent,
            tenant_id=tenant_id,
            conversation_id=body.conversation_id,
            actor=principal.id,
        )
    except ShuttingDownError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


def _check_capacity(
    orchestrator: Orchestrator, settings: Settings, metrics: Metrics | None, tenant_id: str | None
) -> None:
    """Refuse a new run (429) when RUNS_API_MAX_ACTIVE or RUNS_MAX_ACTIVE_PER_TENANT is reached."""
    if orchestrator.active_runs >= settings.runs_api_max_active:
        if metrics is not None:
            metrics.limit_hit("runs_active")
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "too many runs in progress")
    per_tenant = settings.runs_max_active_per_tenant
    if per_tenant is not None and orchestrator.active_runs_for(tenant_id) >= per_tenant:
        if metrics is not None:
            metrics.limit_hit("runs_active_per_tenant")
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS, "too many runs in progress for this tenant"
        )


@router.get(
    "", response_model=list[RunSummary], dependencies=[Depends(require(Permission.RUNS_READ))]
)
async def list_runs(
    tenant_id: OptionalTenantId,
    limit: int = Query(default=20, ge=1, le=100),
    orchestrator: Orchestrator = Depends(get_orchestrator),  # noqa: B008
) -> list[RunSummary]:
    return [
        RunSummary(
            id=run.id,
            status=run.status,
            conversation_id=run.conversation_id,
            created_by=run.created_by,
            resumed_from=run.resumed_from,
            objective=run.objective[:200],
            created_at=run.created_at,
            finished_at=run.finished_at,
        )
        for run in orchestrator.store.list(tenant_id=tenant_id, limit=limit)
    ]


def _tenant_run(orchestrator: Orchestrator, run_id: str, tenant_id: str | None) -> Run:
    run = orchestrator.store.get(run_id)
    if run is None or run.tenant_id != tenant_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "run not found")
    return run


@router.get(
    "/{run_id}",
    response_model=Run,
    response_model_exclude=_WITHOUT_TRACE,
    dependencies=[Depends(require(Permission.RUNS_READ))],
)
async def get_run(
    run_id: str,
    tenant_id: OptionalTenantId,
    orchestrator: Orchestrator = Depends(get_orchestrator),  # noqa: B008
) -> Run:
    return _tenant_run(orchestrator, run_id, tenant_id)


@router.get(
    "/{run_id}/trace",
    response_model=RunTrace,
    dependencies=[Depends(require(Permission.RUNS_READ))],
)
async def get_run_trace(
    run_id: str,
    tenant_id: OptionalTenantId,
    orchestrator: Orchestrator = Depends(get_orchestrator),  # noqa: B008
) -> RunTrace:
    run = _tenant_run(orchestrator, run_id, tenant_id)
    return RunTrace(run_id=run.id, trace_id=run.trace_id, spans=list(run.trace))


@router.post(
    "/{run_id}/cancel",
    response_model=Run,
    response_model_exclude=_WITHOUT_TRACE,
    dependencies=[Depends(require(Permission.RUNS_WRITE))],
)
async def cancel_run(
    run_id: str,
    principal: CurrentPrincipal,
    tenant_id: OptionalTenantId,
    orchestrator: Orchestrator = Depends(get_orchestrator),  # noqa: B008
) -> Run:
    run = _tenant_run(orchestrator, run_id, tenant_id)
    if run.finished:
        raise HTTPException(status.HTTP_409_CONFLICT, f"run already {run.status}")
    cancelled = await orchestrator.cancel(run.id, actor=principal.id)
    if cancelled is None:
        # Recorded as active but not executing in this process.
        raise HTTPException(status.HTTP_409_CONFLICT, "run is not in progress on this server")
    return cancelled


@router.post(
    "/{run_id}/resume",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=Run,
    response_model_exclude=_WITHOUT_TRACE,
    dependencies=[Depends(require(Permission.RUNS_WRITE))],
)
async def resume_run(
    run_id: str,
    principal: CurrentPrincipal,
    tenant_id: OptionalTenantId,
    orchestrator: Orchestrator = Depends(get_orchestrator),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
    metrics: Metrics | None = Depends(get_metrics),  # noqa: B008
) -> Run:
    source = _tenant_run(orchestrator, run_id, tenant_id)
    try:
        source.check_resumable()
    except ValueError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    _check_capacity(orchestrator, settings, metrics, tenant_id)
    try:
        return orchestrator.resume(source, actor=principal.id)
    except ShuttingDownError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from exc
    except (LookupError, ValueError) as exc:
        # e.g. the run's conversation was deleted since it ran.
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
