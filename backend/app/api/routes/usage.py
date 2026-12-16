"""Token consumption and cost of the request's tenant over HTTP.

Mounted with the runs API. ``GET /api/v1/usage`` sums the tenant's model
calls (chat and embeddings: runs, document uploads and searches) between
``since`` and ``until``, grouped by ``model`` (default), ``day`` or ``run``.
Costs come from ``LLM_PRICES`` (see :mod:`app.core.llm.pricing`); calls of
models without a price count their tokens and are reported in
``unpriced_calls``. Needs the ``usage:read`` permission (the ``admin``
role).
"""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.api.deps import TenantId, authenticate, get_usage, require
from app.observability.usage import GroupBy, UsageMeter, UsageSummary
from app.security import Permission

router = APIRouter(prefix="/api/v1/usage", tags=["usage"], dependencies=[Depends(authenticate)])


@router.get("", response_model=UsageSummary, dependencies=[Depends(require(Permission.USAGE_READ))])
async def usage_summary(
    tenant_id: TenantId,
    since: datetime | None = Query(default=None, description="Calls at or after this time."),  # noqa: B008
    until: datetime | None = Query(default=None, description="Calls before this time."),  # noqa: B008
    group_by: GroupBy = "model",
    meter: UsageMeter | None = Depends(get_usage),  # noqa: B008
) -> UsageSummary:
    if meter is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "usage tracking is not enabled")
    if since is not None and until is not None and until <= since:
        raise HTTPException(422, "until must be after since")
    return meter.summary(tenant_id, since=since, until=until, group_by=group_by)
