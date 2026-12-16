"""``GET /metrics``: metrics in the Prometheus text format (see :mod:`app.observability.metrics`).

Mounted when ``METRICS_ENABLED=true``. Requests must carry
``Authorization: Bearer <METRICS_TOKEN>`` (Prometheus: ``authorization:
credentials``). The token is separate from API keys: a scraper does not act
for a tenant, and metrics hold no tenant data.
"""

from __future__ import annotations

import hmac

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.core.config import Settings, get_settings
from app.observability.metrics import CONTENT_TYPE

router = APIRouter(tags=["observability"])
_bearer = HTTPBearer(auto_error=False, description="METRICS_TOKEN")


@router.get("/metrics", response_class=Response)
async def metrics(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
) -> Response:
    expected = settings.metrics_token.get_secret_value() if settings.metrics_token else ""
    given = credentials.credentials if credentials is not None else ""
    if not expected or not hmac.compare_digest(given.encode(), expected.encode()):
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "missing or invalid metrics token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return Response(request.app.state.metrics.render(), media_type=CONTENT_TYPE)
