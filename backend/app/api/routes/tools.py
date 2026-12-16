"""Tools and approval requests over HTTP.

Mounted when ``TOOLS_ENABLED=true`` (which needs the runs API and uses its
authentication).

- ``GET /api/v1/tools``: the configured tools, their schemas, whether calls
  need approval and which agents may call them. A tenant sees only the tools
  and agents its runs may use (owned tools, tenant permissions); the shared
  key without ``X-Tenant-ID`` sees the whole configuration.
- ``/api/v1/approvals``: approval requests made by agents' tool calls. List
  and read them, then approve (the tool runs with the stored arguments and
  the answer carries the outcome) or reject. Like runs, approvals belong to
  the tenant of the run that asked (``X-Tenant-ID``); other tenants' answer
  ``404``. A request that is no longer pending answers ``409``.

Decisions record who made them in ``decided_by``: the API key that decided
(``key:<id>``, with ``AUTH_MODE=api_keys``) or ``shared-key`` (the shared
key does not identify a person). Slack approvals record the Slack user.
Every decision is also an audit event.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field

from app.api.deps import (
    CurrentPrincipal,
    OptionalTenantId,
    authenticate,
    get_orchestrator,
    get_tooling,
    require,
)
from app.orchestration import Orchestrator
from app.security import Permission
from app.tools import (
    Approval,
    ApprovalConflictError,
    ApprovalNotFoundError,
    ApprovalStatus,
    Tool,
    ToolAccess,
    ToolExecutor,
    Tooling,
)

router = APIRouter(prefix="/api/v1", tags=["tools"], dependencies=[Depends(authenticate)])


class ToolInfo(BaseModel):
    name: str
    connector: str
    description: str
    access: ToolAccess
    requires_approval: bool
    agents: list[str]
    input_schema: dict[str, Any]


class RejectRequest(BaseModel):
    reason: str | None = Field(default=None, max_length=1000)


@router.get(
    "/tools", response_model=list[ToolInfo], dependencies=[Depends(require(Permission.TOOLS_READ))]
)
async def list_tools(
    tenant_id: OptionalTenantId,
    tooling: Tooling = Depends(get_tooling),  # noqa: B008
    orchestrator: Orchestrator = Depends(get_orchestrator),  # noqa: B008
) -> list[ToolInfo]:
    executor = tooling.executor
    if tenant_id is None:
        # The shared key without X-Tenant-ID: the whole configuration.
        return [
            _info(executor, tool, executor.permissions.agents_for(tool.name))
            for tool in executor.registry
        ]
    # A tenant sees the tools its runs may use, and which of its agents may call them.
    agents = set(orchestrator.agents_for(tenant_id))
    return [
        _info(
            executor, tool, [a for a in executor.permissions.agents_for(tool.name) if a in agents]
        )
        for tool in executor.registry
        if executor.serves(tool, tenant_id)
    ]


def _info(executor: ToolExecutor, tool: Tool, agents: list[str]) -> ToolInfo:
    return ToolInfo(
        name=tool.name,
        connector=tool.connector,
        description=tool.description,
        access=tool.access,
        requires_approval=executor.policy.requires_approval(tool),
        agents=agents,
        input_schema=tool.input_schema,
    )


@router.get(
    "/approvals",
    response_model=list[Approval],
    dependencies=[Depends(require(Permission.TOOLS_READ))],
)
async def list_approvals(
    tenant_id: OptionalTenantId,
    status_: ApprovalStatus | None = Query(default=None, alias="status"),  # noqa: B008
    run_id: str | None = Query(default=None, max_length=64),
    limit: int = Query(default=50, ge=1, le=200),
    tooling: Tooling = Depends(get_tooling),  # noqa: B008
) -> list[Approval]:
    return tooling.approvals.list(tenant_id=tenant_id, status=status_, run_id=run_id, limit=limit)


@router.get(
    "/approvals/{approval_id}",
    response_model=Approval,
    dependencies=[Depends(require(Permission.TOOLS_READ))],
)
async def get_approval(
    approval_id: str,
    tenant_id: OptionalTenantId,
    tooling: Tooling = Depends(get_tooling),  # noqa: B008
) -> Approval:
    try:
        return tooling.approvals.get(approval_id, tenant_id=tenant_id)
    except ApprovalNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc


@router.post(
    "/approvals/{approval_id}/approve",
    response_model=Approval,
    dependencies=[Depends(require(Permission.APPROVALS_DECIDE))],
)
async def approve(
    approval_id: str,
    principal: CurrentPrincipal,
    tenant_id: OptionalTenantId,
    tooling: Tooling = Depends(get_tooling),  # noqa: B008
) -> Approval:
    try:
        return await tooling.approvals.approve(
            approval_id, decided_by=principal.id, tenant_id=tenant_id
        )
    except ApprovalNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except ApprovalConflictError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc


@router.post(
    "/approvals/{approval_id}/reject",
    response_model=Approval,
    dependencies=[Depends(require(Permission.APPROVALS_DECIDE))],
)
async def reject(
    approval_id: str,
    principal: CurrentPrincipal,
    tenant_id: OptionalTenantId,
    body: RejectRequest | None = None,
    tooling: Tooling = Depends(get_tooling),  # noqa: B008
) -> Approval:
    try:
        return await tooling.approvals.reject(
            approval_id,
            decided_by=principal.id,
            reason=body.reason if body else None,
            tenant_id=tenant_id,
        )
    except ApprovalNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except ApprovalConflictError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
