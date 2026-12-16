"""Agent runtime over HTTP: start runs and read their state.

Only mounted when ``RUNS_API_ENABLED=true``. Every request must carry the
shared key from ``RUNS_API_KEY`` in the ``X-API-Key`` header. This is a
stopgap that keeps the endpoints from being open, not user authentication,
which is planned for Phase 5. Each run spends LLM tokens, so the number of
runs in flight is capped by ``RUNS_API_MAX_ACTIVE``.

Runs execute in the background: ``POST`` answers ``202`` with the new run and
clients poll ``GET /api/v1/runs/{id}`` until its status is ``completed`` or
``failed``. Runs are kept in memory and are lost on restart.
"""

from __future__ import annotations

import hmac
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.security import APIKeyHeader
from pydantic import BaseModel, Field

from app.core.config import Settings, get_settings
from app.orchestration import Orchestrator, Run, RunStatus

_api_key = APIKeyHeader(name="X-API-Key", auto_error=False)


def require_api_key(
    key: str | None = Depends(_api_key),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
) -> None:
    expected = settings.runs_api_key.get_secret_value() if settings.runs_api_key else ""
    if not expected or key is None or not hmac.compare_digest(key.encode(), expected.encode()):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "missing or invalid API key")


def get_orchestrator(request: Request) -> Orchestrator:
    return request.app.state.orchestrator


router = APIRouter(prefix="/api/v1/runs", tags=["runs"], dependencies=[Depends(require_api_key)])


class RunRequest(BaseModel):
    objective: str = Field(min_length=1, description="What the agents should accomplish.")
    agent: str | None = Field(
        default=None,
        description="Run the objective with this agent only, skipping planning.",
    )


class RunSummary(BaseModel):
    id: str
    status: RunStatus
    objective: str
    created_at: datetime
    finished_at: datetime | None


@router.post("", status_code=status.HTTP_202_ACCEPTED, response_model=Run)
async def start_run(
    body: RunRequest,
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
        return orchestrator.submit(body.objective, agent=body.agent)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("", response_model=list[RunSummary])
async def list_runs(
    limit: int = Query(default=20, ge=1, le=100),
    orchestrator: Orchestrator = Depends(get_orchestrator),  # noqa: B008
) -> list[RunSummary]:
    return [
        RunSummary(
            id=run.id,
            status=run.status,
            objective=run.objective[:200],
            created_at=run.created_at,
            finished_at=run.finished_at,
        )
        for run in orchestrator.store.list()[:limit]
    ]


@router.get("/{run_id}", response_model=Run)
async def get_run(
    run_id: str,
    orchestrator: Orchestrator = Depends(get_orchestrator),  # noqa: B008
) -> Run:
    run = orchestrator.store.get(run_id)
    if run is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "run not found")
    return run
