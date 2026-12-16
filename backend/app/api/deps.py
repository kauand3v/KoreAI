"""Dependencies shared by the API routes: authentication, tenant, audit and services.

Every protected route depends on :func:`authenticate`, which returns the
:class:`~app.security.Principal` (see :mod:`app.security.auth`). The tenant
a request acts for always comes from the principal: with ``AUTH_MODE=api_keys``
it is the key's tenant; with the shared key it is the ``X-Tenant-ID`` header.

A refused request answers ``401`` (no valid key) or ``403`` (a key that
cannot act for the tenant in ``X-Tenant-ID``), is recorded in the audit log
as ``auth.failed`` and counted in the metrics.

Every route also declares the permission it needs with :func:`require`
(see :mod:`app.security.rbac`). A principal whose role lacks it gets ``403``,
recorded as ``access.denied``.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Annotated

from fastapi import Depends, Header, HTTPException, Request, status
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials, HTTPBearer

from app.core.tenancy import TENANT_ID_PATTERN
from app.knowledge import KnowledgeService
from app.memory import ConversationStore
from app.observability.metrics import Metrics
from app.observability.usage import UsageMeter
from app.orchestration import Orchestrator
from app.security import (
    AuditLog,
    AuditOutcome,
    AuthenticationError,
    Authenticator,
    Permission,
    Principal,
    TenantMismatchError,
)
from app.tools import Tooling

_api_key = APIKeyHeader(
    name="X-API-Key", auto_error=False, description="API key (or use Authorization: Bearer)."
)
_bearer = HTTPBearer(auto_error=False, description="API key as a bearer token.")

_TENANT_DESCRIPTION = (
    "Tenant the request acts for. With AUTH_MODE=api_keys the tenant comes from the key "
    "and this header is optional (a different tenant is refused with 403); with the "
    "shared key it names the tenant. Data of other tenants is never visible."
)

#: The raw ``X-Tenant-ID`` header, validated.
TenantHeader = Annotated[
    str | None,
    Header(
        alias="X-Tenant-ID",
        pattern=TENANT_ID_PATTERN,
        max_length=64,
        description=_TENANT_DESCRIPTION,
    ),
]


def get_audit(request: Request) -> AuditLog:
    audit = getattr(request.app.state, "audit", None)
    return audit if audit is not None else AuditLog()


def get_metrics(request: Request) -> Metrics | None:
    return getattr(request.app.state, "metrics", None)


def get_usage(request: Request) -> UsageMeter | None:
    return getattr(request.app.state, "usage", None)


def authenticate(
    request: Request,
    tenant: TenantHeader = None,
    key: str | None = Depends(_api_key),  # noqa: B008
    bearer: HTTPAuthorizationCredentials | None = Depends(_bearer),  # noqa: B008
) -> Principal:
    """The authenticated caller; ``401``/``403`` (audited) otherwise."""
    authenticator: Authenticator = request.app.state.authenticator
    token = bearer.credentials if bearer is not None else key
    audit = get_audit(request)
    metrics = get_metrics(request)
    try:
        principal = authenticator.authenticate(token, tenant=tenant)
    except AuthenticationError as exc:
        if metrics is not None:
            metrics.auth_failure(exc.reason)
        audit.record(
            "auth.failed",
            actor=f"key:{exc.key_id}" if exc.key_id else "anonymous",
            outcome=AuditOutcome.DENIED,
            details={"reason": exc.reason, "method": request.method, "path": request.url.path},
        )
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "missing or invalid API key",
            headers={"WWW-Authenticate": "Bearer"},
        ) from None
    except TenantMismatchError as exc:
        if metrics is not None:
            metrics.auth_failure("tenant_mismatch")
        audit.record(
            "auth.failed",
            actor=exc.principal.id,
            tenant_id=exc.principal.tenant_id,
            outcome=AuditOutcome.DENIED,
            details={
                "reason": "tenant_mismatch",
                "requested_tenant": exc.requested,
                "method": request.method,
                "path": request.url.path,
            },
        )
        raise HTTPException(status.HTTP_403_FORBIDDEN, str(exc)) from None
    request.state.principal = principal
    return principal


CurrentPrincipal = Annotated[Principal, Depends(authenticate)]


def require(permission: Permission) -> Callable[..., Principal]:
    """A dependency that lets through principals whose role has ``permission``."""

    def check(request: Request, principal: CurrentPrincipal) -> Principal:
        if principal.can(permission):
            return principal
        metrics = get_metrics(request)
        if metrics is not None:
            metrics.auth_failure("forbidden")
        get_audit(request).record(
            "access.denied",
            actor=principal.id,
            tenant_id=principal.tenant_id,
            outcome=AuditOutcome.DENIED,
            details={
                "permission": permission.value,
                "role": principal.role.value,
                "method": request.method,
                "path": request.url.path,
            },
        )
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            f"the {principal.role.value} role does not allow {permission.value}",
        )

    check.permission = permission  # type: ignore[attr-defined]  # read by tests
    return check


def require_tenant(principal: CurrentPrincipal) -> str:
    if principal.tenant_id is None:
        raise HTTPException(422, "the X-Tenant-ID header is required")
    return principal.tenant_id


def optional_tenant(principal: CurrentPrincipal) -> str | None:
    return principal.tenant_id


#: The tenant of the request, required.
TenantId = Annotated[str, Depends(require_tenant)]

#: The tenant of the request, if any (runs work without a tenant with the shared key).
OptionalTenantId = Annotated[str | None, Depends(optional_tenant)]


def get_orchestrator(request: Request) -> Orchestrator:
    return request.app.state.orchestrator


def get_knowledge(request: Request) -> KnowledgeService:
    return request.app.state.knowledge


def get_conversations(request: Request) -> ConversationStore:
    return request.app.state.conversations


def get_tooling(request: Request) -> Tooling:
    return request.app.state.tooling
