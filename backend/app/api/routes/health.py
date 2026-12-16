"""Liveness and readiness endpoints.

``GET /health`` (liveness) reports that the API process is up. It does not
check external services (Qdrant, model providers): a liveness probe must not
fail because a dependency is down.

``GET /ready`` (readiness, Phase 6) reports whether this instance should
receive traffic: ``200`` once startup is complete, ``503`` while it starts,
while it shuts down (runs in progress are finishing, see
:mod:`app.core.lifecycle`) or when a required dependency (the database)
fails its check. Shared dependencies (the cache, the vector store) are
checked and reported, but their failure only makes the answer
``degraded``: every instance depends on them, so taking instances out of
rotation would not help. Only check names and ``ok``/``error`` are shown,
never error details.
"""

import asyncio
import logging
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Depends, Request, Response, status
from pydantic import BaseModel

from app.core.config import Settings, get_settings
from app.core.lifecycle import ReadinessCheck

logger = logging.getLogger(__name__)

router = APIRouter(tags=["health"])

#: Most time one readiness check may take.
CHECK_TIMEOUT_SECONDS = 2.0


class HealthResponse(BaseModel):
    status: Literal["ok"]
    service: str
    version: str
    environment: str
    timestamp: datetime


class ReadinessResponse(BaseModel):
    status: Literal["ready", "degraded", "starting", "draining", "not_ready"]
    checks: dict[str, Literal["ok", "error"]]
    timestamp: datetime


@router.get("/health", response_model=HealthResponse)
async def health(settings: Settings = Depends(get_settings)) -> HealthResponse:  # noqa: B008
    return HealthResponse(
        status="ok",
        service=settings.service_name,
        version=settings.app_version,
        environment=settings.environment,
        timestamp=datetime.now(UTC),
    )


@router.get(
    "/ready",
    response_model=ReadinessResponse,
    responses={503: {"model": ReadinessResponse, "description": "Not ready for traffic."}},
)
async def ready(request: Request, response: Response) -> ReadinessResponse:
    state = request.app.state
    now = datetime.now(UTC)
    if getattr(state, "draining", False):
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return ReadinessResponse(status="draining", checks={}, timestamp=now)
    if not getattr(state, "started", False):
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return ReadinessResponse(status="starting", checks={}, timestamp=now)

    checks: dict[str, ReadinessCheck] = getattr(state, "readiness_checks", {}) or {}
    names = list(checks)
    outcomes = await asyncio.gather(*(_run(name, checks[name]) for name in names))
    results = dict(zip(names, outcomes, strict=True))
    if any(results[name] == "error" and checks[name].required for name in names):
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        verdict = "not_ready"
    elif "error" in results.values():
        verdict = "degraded"
    else:
        verdict = "ready"
    return ReadinessResponse(status=verdict, checks=results, timestamp=now)


async def _run(name: str, check: ReadinessCheck) -> Literal["ok", "error"]:
    try:
        await asyncio.wait_for(check.check(), timeout=CHECK_TIMEOUT_SECONDS)
    except Exception as exc:  # noqa: BLE001 - any failure means "error"
        logger.warning("readiness check failed check=%s error=%s", name, type(exc).__name__)
        return "error"
    return "ok"
