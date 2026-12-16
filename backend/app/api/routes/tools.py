"""Tools and approval requests over HTTP.

Mounted when ``TOOLS_ENABLED=true`` (which needs the runs API and uses its
authentication).

- ``GET /api/v1/tools``: the configured tools, their schemas, whether calls
  need approval and which agents may call them.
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

from app.api.deps import CurrentPrincipal, OptionalTenantId, authenticate, get_tooling
from app.tools import (
    Approval,
    ApprovalConflictError,
    ApprovalNotFoundError,
    ApprovalStatus,
    ToolAccess,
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


@router.get("/tools", response_model=list[ToolInfo])
async def list_tools(tooling: Tooling = Depends(get_tooling)) -> list[ToolInfo]:  # noqa: B008
    executor = tooling.executor
    return [
        ToolInfo(
            name=tool.name,
            connector=tool.connector,
            description=tool.description,
            access=tool.access,
            requires_approval=executor.policy.requires_approval(tool),
            agents=executor.permissions.agents_for(tool.name),
            input_schema=tool.input_schema,
        )
        for tool in executor.registry
    ]


@router.get("/approvals", response_model=list[Approval])
async def list_approvals(
    tenant_id: OptionalTenantId,
    status_: ApprovalStatus | None = Query(default=None, alias="status"),  # noqa: B008
    run_id: str | None = Query(default=None, max_length=64),
    limit: int = Query(default=50, ge=1, le=200),
    tooling: Tooling = Depends(get_tooling),  # noqa: B008
) -> list[Approval]:
    return tooling.approvals.list(tenant_id=tenant_id, status=status_, run_id=run_id, limit=limit)


@router.get("/approvals/{approval_id}", response_model=Approval)
async def get_approval(
    approval_id: str,
    tenant_id: OptionalTenantId,
    tooling: Tooling = Depends(get_tooling),  # noqa: B008
) -> Approval:
    try:
        return tooling.approvals.get(approval_id, tenant_id=tenant_id)
    except ApprovalNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc


@router.post("/approvals/{approval_id}/approve", response_model=Approval)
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


@router.post("/approvals/{approval_id}/reject", response_model=Approval)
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
