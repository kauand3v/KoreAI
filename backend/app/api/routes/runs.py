"""Agent runtime over HTTP: start runs and read their state.

Only mounted when ``RUNS_API_ENABLED=true``. Every request must carry the
shared key from ``RUNS_API_KEY`` in the ``X-API-Key`` header. This is a
stopgap that keeps the endpoints from being open, not user authentication,
which is planned for Phase 5. Each run spends LLM tokens, so the number of
runs in flight is capped by ``RUNS_API_MAX_ACTIVE``.

Runs execute in the background: ``POST`` answers ``202`` with the new run and
clients poll ``GET /api/v1/runs/{id}`` until its status is ``completed`` or
``failed``. Runs are kept in memory, or in SQLite with ``MEMORY_ENABLED``
(task memory), which keeps finished runs across restarts.

An optional ``X-Tenant-ID`` header runs the objective for that tenant: the
Researcher searches that tenant's documents, the run can belong to one of
its conversations, and the run is only listed and readable with the same
tenant. Without the header a run has no tenant, as in Phase 2.
"""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field

from app.api.deps import OptionalTenantId, get_orchestrator, require_api_key
from app.core.config import Settings, get_settings
from app.orchestration import Orchestrator, Run, RunStatus

router = APIRouter(prefix="/api/v1/runs", tags=["runs"], dependencies=[Depends(require_api_key)])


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
    objective: str
    created_at: datetime
    finished_at: datetime | None


@router.post("", status_code=status.HTTP_202_ACCEPTED, response_model=Run)
async def start_run(
    body: RunRequest,
    tenant_id: OptionalTenantId = None,
    orchestrator: Orchestrator = Depends(get_orchestrator),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
) -> Run:
    if body.agent is not None and body.agent not in orchestrator.agents:
        available = ", ".join(orchestrator.agents.names())
        raise HTTPException(
            422,
            f"unknown agent {body.agent!r} (available: {available})",
        )
    if orchestrator.active_runs >= settings.runs_api_max_active:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "too many runs in progress")
    try:
        return orchestrator.submit(
            body.objective,
            agent=body.agent,
            tenant_id=tenant_id,
            conversation_id=body.conversation_id,
        )
    except LookupError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("", response_model=list[RunSummary])
async def list_runs(
    tenant_id: OptionalTenantId = None,
    limit: int = Query(default=20, ge=1, le=100),
    orchestrator: Orchestrator = Depends(get_orchestrator),  # noqa: B008
) -> list[RunSummary]:
    return [
        RunSummary(
            id=run.id,
            status=run.status,
            conversation_id=run.conversation_id,
            objective=run.objective[:200],
            created_at=run.created_at,
            finished_at=run.finished_at,
        )
        for run in orchestrator.store.list(tenant_id=tenant_id, limit=limit)
    ]


@router.get("/{run_id}", response_model=Run)
async def get_run(
    run_id: str,
    tenant_id: OptionalTenantId = None,
    orchestrator: Orchestrator = Depends(get_orchestrator),  # noqa: B008
) -> Run:
    run = orchestrator.store.get(run_id)
    if run is None or run.tenant_id != tenant_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "run not found")
    return run
