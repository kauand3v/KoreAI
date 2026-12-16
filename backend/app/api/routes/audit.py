"""The audit log of the request's tenant over HTTP.

Mounted with the runs API. ``GET /api/v1/audit`` returns the tenant's audit
events, newest first (see :mod:`app.security.audit` for the recorded
actions). Filter with ``action`` (exact, or a prefix ending in ``.`` such as
``approval.``) and ``since``. Events without a tenant (for example refused
requests that named no valid key) are in the log stream and the database,
not here. Needs the backend's SQLite database (always opened when the runs
API is on); without it the list is empty.
"""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, Query

from app.api.deps import TenantId, authenticate, get_audit, require
from app.security import AuditEvent, AuditLog, Permission

router = APIRouter(prefix="/api/v1/audit", tags=["audit"], dependencies=[Depends(authenticate)])


@router.get(
    "", response_model=list[AuditEvent], dependencies=[Depends(require(Permission.AUDIT_READ))]
)
async def list_audit_events(
    tenant_id: TenantId,
    action: str | None = Query(default=None, max_length=64, pattern=r"^[a-z_.]+$"),
    since: datetime | None = Query(default=None, description="Only events at or after this."),  # noqa: B008
    limit: int = Query(default=100, ge=1, le=500),
    audit: AuditLog = Depends(get_audit),  # noqa: B008
) -> list[AuditEvent]:
    return audit.list(tenant_id=tenant_id, action=action, since=since, limit=limit)
