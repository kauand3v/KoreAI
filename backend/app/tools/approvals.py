"""Human approval of tool calls.

When an agent calls a tool that needs approval (see
:class:`~app.tools.registry.ApprovalPolicy`), the call is **not run**. An
:class:`Approval` is stored with the exact tool and arguments, the agent
is told that the action awaits approval, and the run carries on. A human
then approves or rejects it (``/api/v1/approvals`` or Slack buttons):

- **approve**: the tool runs with exactly the stored arguments, after the
  permission, schema and Guardian checks are made again; the approval ends
  ``executed`` (with the result) or ``failed`` (with the error);
- **reject**: nothing runs; the approval ends ``rejected``;
- nobody decides within ``TOOL_APPROVAL_TTL_SECONDS``: it ends ``expired``.

Approving does not resume the run that asked: a run never waits for a
human, so it cannot hold agent slots or time out while an approval is open.
The run records the call as ``pending_approval`` with the approval id, and
the approval records the outcome.

Every decision is a compare-and-set on the stored status, so two people
approving at once run the tool once. With an audit log, every decision is
recorded with who made it (``approval.approved``, ``approval.rejected``).
An approval that was being executed when the server stopped is marked
``failed`` on the next start, because whether the action happened is
unknown.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any, Protocol

from pydantic import BaseModel, Field

from app.core.db import SQLiteDatabase
from app.security.audit import AuditLog, AuditOutcome

from .base import Tool, ToolAccess, ToolCallRecord, ToolCallStatus, ToolContext

logger = logging.getLogger(__name__)


class ApprovalStatus(StrEnum):
    PENDING = "pending"
    #: Approved; the tool is running.
    APPROVED = "approved"
    REJECTED = "rejected"
    EXPIRED = "expired"
    EXECUTED = "executed"
    FAILED = "failed"


FINAL_STATUSES = frozenset(
    {
        ApprovalStatus.REJECTED,
        ApprovalStatus.EXPIRED,
        ApprovalStatus.EXECUTED,
        ApprovalStatus.FAILED,
    }
)


def _now() -> datetime:
    return datetime.now(UTC)


class Approval(BaseModel):
    id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    tool: str
    access: ToolAccess
    arguments: dict[str, Any]
    agent: str
    tenant_id: str | None = None
    run_id: str | None = None
    task_id: str | None = None
    status: ApprovalStatus = ApprovalStatus.PENDING
    created_at: datetime = Field(default_factory=_now)
    expires_at: datetime
    decided_at: datetime | None = None
    #: Who decided: ``key:<id>`` (an API key), ``shared-key`` (the shared
    #: RUNS_API_KEY) or ``slack:<user id>``.
    decided_by: str | None = None
    reason: str | None = None
    result: str | None = None
    error: str | None = None
    finished_at: datetime | None = None
    #: Where the request was announced (e.g. Slack channel and message ts).
    notification: dict[str, str] | None = None


class ApprovalNotFoundError(LookupError):
    pass


class ApprovalConflictError(RuntimeError):
    """The approval is not pending (already decided or expired)."""


class ApprovalStore(Protocol):
    def add(self, approval: Approval) -> None: ...

    def get(self, approval_id: str) -> Approval | None: ...

    def replace_if(self, approval: Approval, expected: ApprovalStatus) -> bool:
        """Store ``approval`` only if the stored status is still ``expected``."""
        ...

    def set_notification(self, approval_id: str, notification: dict[str, str]) -> None: ...

    def list(
        self,
        *,
        tenant_id: str | None,
        any_tenant: bool = False,
        status: ApprovalStatus | None = None,
        run_id: str | None = None,
        limit: int = 50,
    ) -> list[Approval]: ...

    def due(self, now: datetime) -> list[Approval]:
        """Pending approvals whose ``expires_at`` is past."""
        ...

    def with_status(self, status: ApprovalStatus) -> list[Approval]: ...


class InMemoryApprovalStore:
    """For tests and for code that does not need approvals to outlive the process."""

    def __init__(self) -> None:
        self._items: dict[str, Approval] = {}

    def add(self, approval: Approval) -> None:
        self._items[approval.id] = approval.model_copy(deep=True)

    def get(self, approval_id: str) -> Approval | None:
        item = self._items.get(approval_id)
        return item.model_copy(deep=True) if item else None

    def replace_if(self, approval: Approval, expected: ApprovalStatus) -> bool:
        current = self._items.get(approval.id)
        if current is None or current.status is not expected:
            return False
        stored = approval.model_copy(deep=True)
        stored.notification = current.notification
        self._items[approval.id] = stored
        return True

    def set_notification(self, approval_id: str, notification: dict[str, str]) -> None:
        if approval_id in self._items:
            self._items[approval_id].notification = dict(notification)

    def list(
        self,
        *,
        tenant_id: str | None,
        any_tenant: bool = False,
        status: ApprovalStatus | None = None,
        run_id: str | None = None,
        limit: int = 50,
    ) -> list[Approval]:
        items = [
            a
            for a in sorted(self._items.values(), key=lambda a: a.created_at, reverse=True)
            if (any_tenant or a.tenant_id == tenant_id)
            and (status is None or a.status is status)
            and (run_id is None or a.run_id == run_id)
        ]
        return [a.model_copy(deep=True) for a in items[:limit]]

    def due(self, now: datetime) -> list[Approval]:
        return [
            a.model_copy(deep=True)
            for a in self._items.values()
            if a.status is ApprovalStatus.PENDING and a.expires_at <= now
        ]

    def with_status(self, status: ApprovalStatus) -> list[Approval]:
        return [a.model_copy(deep=True) for a in self._items.values() if a.status is status]


SCHEMA = """
CREATE TABLE IF NOT EXISTS tool_approvals (
    id TEXT PRIMARY KEY,
    tenant_id TEXT,
    run_id TEXT,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    data TEXT NOT NULL,
    notification TEXT
);
CREATE INDEX IF NOT EXISTS ix_tool_approvals_tenant ON tool_approvals (tenant_id, created_at);
CREATE INDEX IF NOT EXISTS ix_tool_approvals_status ON tool_approvals (status, expires_at);
"""


class SQLiteApprovalStore:
    """Approvals in SQLite, so pending requests survive restarts."""

    def __init__(self, db: SQLiteDatabase):
        self._db = db
        db.executescript(SCHEMA)

    def add(self, approval: Approval) -> None:
        self._db.execute(
            "INSERT INTO tool_approvals (id, tenant_id, run_id, status, created_at, expires_at, "
            "data, notification) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                approval.id,
                approval.tenant_id,
                approval.run_id,
                approval.status.value,
                approval.created_at.isoformat(),
                approval.expires_at.isoformat(),
                approval.model_dump_json(exclude={"notification"}),
                json.dumps(approval.notification) if approval.notification else None,
            ),
        )

    def get(self, approval_id: str) -> Approval | None:
        row = self._db.query_one(
            "SELECT data, notification FROM tool_approvals WHERE id = ?", (approval_id,)
        )
        return _load(row) if row else None

    def replace_if(self, approval: Approval, expected: ApprovalStatus) -> bool:
        changed = self._db.execute(
            "UPDATE tool_approvals SET status = ?, data = ? WHERE id = ? AND status = ?",
            (
                approval.status.value,
                approval.model_dump_json(exclude={"notification"}),
                approval.id,
                expected.value,
            ),
        )
        return changed == 1

    def set_notification(self, approval_id: str, notification: dict[str, str]) -> None:
        self._db.execute(
            "UPDATE tool_approvals SET notification = ? WHERE id = ?",
            (json.dumps(notification), approval_id),
        )

    def list(
        self,
        *,
        tenant_id: str | None,
        any_tenant: bool = False,
        status: ApprovalStatus | None = None,
        run_id: str | None = None,
        limit: int = 50,
    ) -> list[Approval]:
        clauses, params = [], []
        if not any_tenant:
            clauses.append("tenant_id IS ?")
            params.append(tenant_id)
        if status is not None:
            clauses.append("status = ?")
            params.append(status.value)
        if run_id is not None:
            clauses.append("run_id = ?")
            params.append(run_id)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self._db.query(
            f"SELECT data, notification FROM tool_approvals {where} "  # noqa: S608
            "ORDER BY created_at DESC, id LIMIT ?",
            (*params, limit),
        )
        return [_load(row) for row in rows]

    def due(self, now: datetime) -> list[Approval]:
        rows = self._db.query(
            "SELECT data, notification FROM tool_approvals WHERE status = ? AND expires_at <= ?",
            (ApprovalStatus.PENDING.value, now.isoformat()),
        )
        return [_load(row) for row in rows]

    def with_status(self, status: ApprovalStatus) -> list[Approval]:
        rows = self._db.query(
            "SELECT data, notification FROM tool_approvals WHERE status = ?", (status.value,)
        )
        return [_load(row) for row in rows]


def _load(row: sqlite3.Row) -> Approval:
    approval = Approval.model_validate_json(row["data"])
    if row["notification"]:
        approval.notification = json.loads(row["notification"])
    return approval


class ApprovalNotifier(Protocol):
    """Announces approval requests to the people who decide them (e.g. in Slack)."""

    async def created(self, approval: Approval) -> dict[str, str] | None:
        """Announce a new request; return a reference to the announcement, if any."""
        ...

    async def decided(self, approval: Approval) -> None:
        """Update the announcement once the request reached a final state."""
        ...


#: Runs an approved call (the executor's ``run_approved``).
ApprovedRunner = Callable[[Approval], Awaitable[ToolCallRecord]]


class ApprovalService:
    def __init__(
        self,
        store: ApprovalStore,
        *,
        ttl_seconds: float = 86_400,
        notifier: ApprovalNotifier | None = None,
        clock: Callable[[], datetime] = _now,
        audit: AuditLog | None = None,
    ):
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be positive")
        self.store = store
        self.ttl = timedelta(seconds=ttl_seconds)
        self.notifier = notifier
        self.audit = audit
        self._clock = clock
        self._runner: ApprovedRunner | None = None

    def bind(self, runner: ApprovedRunner) -> None:
        """Set the function that runs approved calls (done once, at startup)."""
        self._runner = runner

    async def request(
        self, tool: Tool, arguments: dict[str, Any], context: ToolContext
    ) -> Approval:
        """Store a pending approval for ``tool`` with ``arguments`` and announce it."""
        now = self._clock()
        approval = Approval(
            tool=tool.name,
            access=tool.access,
            arguments=arguments,
            agent=context.agent,
            tenant_id=context.tenant_id,
            run_id=context.run_id,
            task_id=context.task_id,
            created_at=now,
            expires_at=now + self.ttl,
        )
        self.store.add(approval)
        logger.info(
            "approval requested approval_id=%s tool=%s agent=%s run_id=%s",
            approval.id,
            approval.tool,
            approval.agent,
            approval.run_id,
        )
        if self.notifier is not None:
            try:
                ref = await self.notifier.created(approval)
            except Exception:
                logger.exception("approval notification failed approval_id=%s", approval.id)
            else:
                if ref:
                    self.store.set_notification(approval.id, ref)
                    approval.notification = ref
        return approval

    def get(
        self, approval_id: str, *, tenant_id: str | None = None, any_tenant: bool = False
    ) -> Approval:
        approval = self.store.get(approval_id)
        if approval is None or not (any_tenant or approval.tenant_id == tenant_id):
            raise ApprovalNotFoundError("approval not found")
        if approval.status is ApprovalStatus.PENDING and approval.expires_at <= self._clock():
            approval = self._expire(approval) or self.store.get(approval_id) or approval
        return approval

    def list(
        self,
        *,
        tenant_id: str | None = None,
        any_tenant: bool = False,
        status: ApprovalStatus | None = None,
        run_id: str | None = None,
        limit: int = 50,
    ) -> list[Approval]:
        self.expire_due()
        return self.store.list(
            tenant_id=tenant_id, any_tenant=any_tenant, status=status, run_id=run_id, limit=limit
        )

    def expire_due(self) -> list[Approval]:
        """Mark pending approvals past their deadline as expired."""
        expired = []
        for approval in self.store.due(self._clock()):
            if (done := self._expire(approval)) is not None:
                expired.append(done)
        return expired

    def _expire(self, approval: Approval) -> Approval | None:
        done = approval.model_copy(
            update={"status": ApprovalStatus.EXPIRED, "finished_at": self._clock()}
        )
        if self.store.replace_if(done, ApprovalStatus.PENDING):
            logger.info("approval expired approval_id=%s", approval.id)
            return done
        return None

    async def approve(
        self,
        approval_id: str,
        *,
        decided_by: str,
        tenant_id: str | None = None,
        any_tenant: bool = False,
    ) -> Approval:
        """Approve a pending request and run the tool. Returns the final approval."""
        if self._runner is None:
            raise RuntimeError("no runner bound to the approval service")
        pending = self._pending(approval_id, tenant_id=tenant_id, any_tenant=any_tenant)
        approved = pending.model_copy(
            update={
                "status": ApprovalStatus.APPROVED,
                "decided_at": self._clock(),
                "decided_by": decided_by,
            }
        )
        if not self.store.replace_if(approved, ApprovalStatus.PENDING):
            raise ApprovalConflictError("approval was decided by someone else")
        logger.info("approval approved approval_id=%s by=%s", approval_id, decided_by)
        self._audit("approval.approved", approved)

        try:
            record = await self._runner(approved)
        except Exception as exc:
            logger.exception("approved tool call crashed approval_id=%s", approval_id)
            record = ToolCallRecord(
                tool=approved.tool,
                status=ToolCallStatus.FAILED,
                error=f"unexpected error: {type(exc).__name__}",
            )
        executed = record.status is ToolCallStatus.EXECUTED
        final = approved.model_copy(
            update={
                "status": ApprovalStatus.EXECUTED if executed else ApprovalStatus.FAILED,
                "result": record.result,
                "error": record.error,
                "finished_at": self._clock(),
            }
        )
        self.store.replace_if(final, ApprovalStatus.APPROVED)
        logger.info("approval finished approval_id=%s status=%s", approval_id, final.status)
        await self._notify_decided(final)
        return final

    async def reject(
        self,
        approval_id: str,
        *,
        decided_by: str,
        reason: str | None = None,
        tenant_id: str | None = None,
        any_tenant: bool = False,
    ) -> Approval:
        pending = self._pending(approval_id, tenant_id=tenant_id, any_tenant=any_tenant)
        now = self._clock()
        rejected = pending.model_copy(
            update={
                "status": ApprovalStatus.REJECTED,
                "decided_at": now,
                "decided_by": decided_by,
                "reason": reason,
                "finished_at": now,
            }
        )
        if not self.store.replace_if(rejected, ApprovalStatus.PENDING):
            raise ApprovalConflictError("approval was decided by someone else")
        logger.info("approval rejected approval_id=%s by=%s", approval_id, decided_by)
        self._audit("approval.rejected", rejected)
        await self._notify_decided(rejected)
        return rejected

    def _audit(self, action: str, approval: Approval) -> None:
        if self.audit is None:
            return
        self.audit.record(
            action,
            actor=approval.decided_by or "unknown",
            tenant_id=approval.tenant_id,
            outcome=AuditOutcome.SUCCESS,
            target_type="approval",
            target_id=approval.id,
            details={"tool": approval.tool, "agent": approval.agent, "run_id": approval.run_id},
        )

    def _pending(self, approval_id: str, *, tenant_id: str | None, any_tenant: bool) -> Approval:
        approval = self.get(approval_id, tenant_id=tenant_id, any_tenant=any_tenant)
        if approval.status is not ApprovalStatus.PENDING:
            raise ApprovalConflictError(f"approval is {approval.status.value}, not pending")
        return approval

    async def _notify_decided(self, approval: Approval) -> None:
        if self.notifier is None:
            return
        try:
            await self.notifier.decided(approval)
        except Exception:
            logger.exception("approval notification failed approval_id=%s", approval.id)

    def recover(self) -> int:
        """Mark approvals left running by a stopped server as failed. Returns how many."""
        count = 0
        for approval in self.store.with_status(ApprovalStatus.APPROVED):
            failed = approval.model_copy(
                update={
                    "status": ApprovalStatus.FAILED,
                    "error": "interrupted: the server stopped while the tool was running; "
                    "the action may or may not have happened",
                    "finished_at": self._clock(),
                }
            )
            if self.store.replace_if(failed, ApprovalStatus.APPROVED):
                count += 1
        if count:
            logger.warning("approvals interrupted by a restart marked failed count=%d", count)
        return count
