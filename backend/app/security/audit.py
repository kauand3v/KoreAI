"""Audit log: who did what, for which tenant, when, and with what outcome.

Every event is written as one JSON line to the ``koreai.audit`` logger (so it
can be shipped with the other logs) and, when the backend has its SQLite
database, to the ``audit_events`` table. The table is append-only: nothing
in the code updates or deletes events. Tenants read their own events with
``GET /api/v1/audit``.

Events never contain secrets, prompts, outputs, tool arguments or results:
only identifiers (run, approval, document, conversation, key), names (tool,
agent) and outcomes. Detail values are short scalars, run through
:func:`app.security.secrets.redact`.

Recorded actions:

=========================  ==================================================
``auth.failed``            a request was refused: missing, invalid, unknown,
                           revoked or expired key, or a tenant the key cannot
                           act for (``outcome: denied``)
``access.denied``          a key's role does not allow the operation
                           (``outcome: denied``, see :mod:`.rbac`)
``api_key.created``        an operator created a key (command line)
``api_key.revoked``        an operator revoked a key (command line)
``run.created``            a run was started (``failure`` when the Guardian
                           blocked its objective)
``run.limit_exceeded``     a run was stopped by an execution limit
``run.cancelled``          someone cancelled a run in progress
``run.resumed``            someone resumed a failed run as a new run
``tool.called``            an agent's tool call was run, refused or held for
                           approval
``approval.approved``      someone approved a held tool call
``approval.rejected``      someone rejected a held tool call
``document.uploaded``      a document was uploaded
``document.deleted``       a document was deleted
``conversation.created``   a conversation was created
``conversation.deleted``   a conversation was deleted
``consent.accepted``       a caller accepted a media processing notice
                           (Phase 7; target: the notice version)
``consent.revoked``        a caller withdrew consent for a modality
``media.temp_swept``       leftover temporary media files were removed
                           (actor ``system``; details: how many)
``audio.transcribed``      an audio file went to the speech provider
                           (Phase 7.1; success or failure; details: size,
                           format, seconds, provider, model, error code;
                           never the audio or the text)
``audio.rejected``         an audio upload was refused before reaching the
                           provider (details: the error code)
``attachment.uploaded``    an image attachment was stored (Phase 7.2a;
                           target: the attachment; details: formats, sizes
                           and dimensions, never the image or its name)
``attachment.rejected``    an image upload was refused (details: the code)
``attachment.deleted``     an attachment was deleted by a caller
``attachment.expired``     expired attachments and stray files were purged
                           (actor ``system``; details: how many)
=========================  ==================================================

Recording never raises: if the database write fails, the event is still in
the log stream and the failure is logged.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import uuid
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from enum import StrEnum
from typing import Protocol

from pydantic import BaseModel, Field

from app.core.db import SQLiteDatabase
from app.observability.context import current_request_id

from .secrets import redact

logger = logging.getLogger("koreai.audit")

DetailValue = str | int | float | bool | None
_MAX_DETAIL_CHARS = 200
_MAX_DETAILS = 20


def _now() -> datetime:
    return datetime.now(UTC)


class AuditOutcome(StrEnum):
    SUCCESS = "success"
    #: Refused by an authentication, authorization or policy check.
    DENIED = "denied"
    #: Attempted and failed.
    FAILURE = "failure"


class AuditEvent(BaseModel):
    id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    occurred_at: datetime = Field(default_factory=_now)
    tenant_id: str | None = None
    #: ``key:<id>``, ``shared-key``, ``slack:<user id>``, ``agent:<name>``, ``cli``,
    #: ``system`` (the backend itself) or ``anonymous``.
    actor: str
    action: str
    outcome: AuditOutcome = AuditOutcome.SUCCESS
    target_type: str | None = None
    target_id: str | None = None
    request_id: str | None = None
    details: dict[str, DetailValue] = Field(default_factory=dict)


class AuditStore(Protocol):
    def add(self, event: AuditEvent) -> None: ...

    def list(
        self,
        *,
        tenant_id: str | None,
        action: str | None = None,
        since: datetime | None = None,
        limit: int = 100,
    ) -> list[AuditEvent]:
        """Events of ``tenant_id``, newest first. ``action`` ending in ``.`` is a prefix."""
        ...


def _matches(event: AuditEvent, action: str | None) -> bool:
    if action is None:
        return True
    return event.action.startswith(action) if action.endswith(".") else event.action == action


class InMemoryAuditStore:
    def __init__(self) -> None:
        self.events: list[AuditEvent] = []

    def add(self, event: AuditEvent) -> None:
        self.events.append(event.model_copy(deep=True))

    def list(
        self,
        *,
        tenant_id: str | None,
        action: str | None = None,
        since: datetime | None = None,
        limit: int = 100,
    ) -> list[AuditEvent]:
        found = [
            e
            for e in reversed(self.events)
            if e.tenant_id == tenant_id
            and _matches(e, action)
            and (since is None or e.occurred_at >= since)
        ]
        return [e.model_copy(deep=True) for e in found[:limit]]


SCHEMA = """
CREATE TABLE IF NOT EXISTS audit_events (
    id TEXT PRIMARY KEY,
    occurred_at TEXT NOT NULL,
    tenant_id TEXT,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    outcome TEXT NOT NULL,
    target_type TEXT,
    target_id TEXT,
    request_id TEXT,
    details TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_audit_events_tenant ON audit_events (tenant_id, occurred_at);
"""


class SQLiteAuditStore:
    """Audit events in SQLite. Append-only: there is no update or delete."""

    def __init__(self, db: SQLiteDatabase):
        self._db = db
        db.executescript(SCHEMA)

    def add(self, event: AuditEvent) -> None:
        self._db.execute(
            "INSERT INTO audit_events (id, occurred_at, tenant_id, actor, action, outcome, "
            "target_type, target_id, request_id, details) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                event.id,
                event.occurred_at.isoformat(),
                event.tenant_id,
                event.actor,
                event.action,
                event.outcome.value,
                event.target_type,
                event.target_id,
                event.request_id,
                json.dumps(event.details, ensure_ascii=False),
            ),
        )

    def list(
        self,
        *,
        tenant_id: str | None,
        action: str | None = None,
        since: datetime | None = None,
        limit: int = 100,
    ) -> list[AuditEvent]:
        clauses, params = ["tenant_id IS ?"], [tenant_id]
        if action is not None:
            if action.endswith("."):
                clauses.append("substr(action, 1, ?) = ?")
                params += [len(action), action]
            else:
                clauses.append("action = ?")
                params.append(action)
        if since is not None:
            clauses.append("occurred_at >= ?")
            params.append(since.astimezone(UTC).isoformat())
        rows = self._db.query(
            f"SELECT * FROM audit_events WHERE {' AND '.join(clauses)} "  # noqa: S608
            "ORDER BY occurred_at DESC, id LIMIT ?",
            (*params, limit),
        )
        return [_load(row) for row in rows]


def _load(row: sqlite3.Row) -> AuditEvent:
    return AuditEvent(
        id=row["id"],
        occurred_at=datetime.fromisoformat(row["occurred_at"]),
        tenant_id=row["tenant_id"],
        actor=row["actor"],
        action=row["action"],
        outcome=AuditOutcome(row["outcome"]),
        target_type=row["target_type"],
        target_id=row["target_id"],
        request_id=row["request_id"],
        details=json.loads(row["details"]),
    )


def _clean(details: Mapping[str, object] | None) -> dict[str, DetailValue]:
    cleaned: dict[str, DetailValue] = {}
    for key, value in list((details or {}).items())[:_MAX_DETAILS]:
        if value is None or isinstance(value, bool | int | float):
            cleaned[str(key)] = value
        else:
            cleaned[str(key)] = redact(str(value))[:_MAX_DETAIL_CHARS]
    return cleaned


class AuditLog:
    def __init__(self, store: AuditStore | None = None, *, clock: Callable[[], datetime] = _now):
        self.store = store
        self._clock = clock

    def record(
        self,
        action: str,
        *,
        actor: str,
        tenant_id: str | None = None,
        outcome: AuditOutcome = AuditOutcome.SUCCESS,
        target_type: str | None = None,
        target_id: str | None = None,
        details: Mapping[str, object] | None = None,
    ) -> AuditEvent:
        event = AuditEvent(
            occurred_at=self._clock(),
            tenant_id=tenant_id,
            actor=actor,
            action=action,
            outcome=outcome,
            target_type=target_type,
            target_id=target_id,
            request_id=current_request_id(),
            details=_clean(details),
        )
        logger.info("%s", event.model_dump_json())
        if self.store is not None:
            try:
                self.store.add(event)
            except Exception:
                logger.exception("audit event not stored event_id=%s", event.id)
        return event

    def list(
        self,
        *,
        tenant_id: str | None,
        action: str | None = None,
        since: datetime | None = None,
        limit: int = 100,
    ) -> list[AuditEvent]:
        if self.store is None:
            return []
        return self.store.list(tenant_id=tenant_id, action=action, since=since, limit=limit)
