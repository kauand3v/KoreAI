"""Dependencies shared by the API routes: API key, tenant and services."""

from __future__ import annotations

import hmac
from typing import Annotated

from fastapi import Depends, Header, HTTPException, Request, status
from fastapi.security import APIKeyHeader

from app.core.config import Settings, get_settings
from app.core.tenancy import TENANT_ID_PATTERN
from app.knowledge import KnowledgeService
from app.memory import ConversationStore
from app.orchestration import Orchestrator
from app.tools import Tooling

_api_key = APIKeyHeader(name="X-API-Key", auto_error=False)


def require_api_key(
    key: str | None = Depends(_api_key),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
) -> None:
    """Check the shared ``RUNS_API_KEY``. Not user authentication (Phase 5)."""
    expected = settings.runs_api_key.get_secret_value() if settings.runs_api_key else ""
    if not expected or key is None or not hmac.compare_digest(key.encode(), expected.encode()):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "missing or invalid API key")


_TENANT_DESCRIPTION = (
    "Tenant the request acts for. Data of other tenants is never visible. Until user "
    "authentication exists (Phase 5), any holder of the API key can name any tenant."
)

#: ``X-Tenant-ID`` header, required.
TenantId = Annotated[
    str,
    Header(
        alias="X-Tenant-ID",
        pattern=TENANT_ID_PATTERN,
        max_length=64,
        description=_TENANT_DESCRIPTION,
    ),
]

#: ``X-Tenant-ID`` header, optional (runs work without a tenant, as in Phase 2).
OptionalTenantId = Annotated[
    str | None,
    Header(
        alias="X-Tenant-ID",
        pattern=TENANT_ID_PATTERN,
        max_length=64,
        description=_TENANT_DESCRIPTION,
    ),
]


def get_orchestrator(request: Request) -> Orchestrator:
    return request.app.state.orchestrator


def get_knowledge(request: Request) -> KnowledgeService:
    return request.app.state.knowledge


def get_conversations(request: Request) -> ConversationStore:
    return request.app.state.conversations


def get_tooling(request: Request) -> Tooling:
    return request.app.state.tooling
