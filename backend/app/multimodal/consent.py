"""Processing notices and consent before media goes to an external provider.

Before a caller's media is sent to a provider, the caller must have accepted
the current :class:`ProcessingNotice` for that modality: what is sent, to
which provider(s) and region, what happens to it locally, and what the
provider's retention is. The notice's ``version`` is a hash of all of that,
so any change (a new text, another model or provider in the chain, another
region) produces a new version and requires a new acceptance.

Consent is recorded per tenant, per principal (the API key, or
``shared-key``) and per modality, in the ``media_consents`` table (or
memory). Accepting and revoking are audited (``consent.accepted``,
``consent.revoked``). A record holds identifiers and the notice version
only. Revoking removes the records, so the next request needs a new
acceptance; the audit log keeps the history.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Protocol

from pydantic import BaseModel, ConfigDict, Field

from app.core.db import SQLiteDatabase
from app.core.tenancy import validate_tenant_id
from app.security.audit import AuditLog

from .errors import ConsentRequiredError
from .formats import Modality


def _now() -> datetime:
    return datetime.now(UTC)


class ProcessingNotice(BaseModel):
    """What a caller agrees to before media of ``modality`` is processed."""

    model_config = ConfigDict(frozen=True)

    modality: Modality
    #: The ``<provider>/<model>`` references the media may be sent to, in order.
    providers: tuple[str, ...] = Field(min_length=1)
    #: Where the provider processes it, as configured (``None``: provider default).
    region: str | None = None
    text: str = Field(min_length=1)

    @property
    def version(self) -> str:
        canonical = json.dumps(
            {
                "modality": self.modality.value,
                "providers": list(self.providers),
                "region": self.region,
                "text": self.text,
            },
            sort_keys=True,
            ensure_ascii=False,
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


class ConsentRecord(BaseModel):
    tenant_id: str
    principal_id: str
    modality: Modality
    notice_version: str
    accepted_at: datetime


class ConsentStore(Protocol):
    def add(self, record: ConsentRecord) -> None: ...

    def has(
        self, tenant_id: str, principal_id: str, modality: Modality, notice_version: str
    ) -> bool: ...

    def remove(self, tenant_id: str, principal_id: str, modality: Modality) -> int: ...


class InMemoryConsentStore:
    """Consent records in a dict. Safe to call from several threads."""

    def __init__(self) -> None:
        self._records: dict[tuple[str, str, str, str], ConsentRecord] = {}
        self._lock = threading.Lock()

    def add(self, record: ConsentRecord) -> None:
        key = (record.tenant_id, record.principal_id, record.modality.value, record.notice_version)
        with self._lock:
            self._records[key] = record.model_copy()

    def has(
        self, tenant_id: str, principal_id: str, modality: Modality, notice_version: str
    ) -> bool:
        with self._lock:
            return (tenant_id, principal_id, modality.value, notice_version) in self._records

    def remove(self, tenant_id: str, principal_id: str, modality: Modality) -> int:
        with self._lock:
            keys = [
                key for key in self._records if key[:3] == (tenant_id, principal_id, modality.value)
            ]
            for key in keys:
                del self._records[key]
            return len(keys)


SCHEMA = """
CREATE TABLE IF NOT EXISTS media_consents (
    tenant_id TEXT NOT NULL,
    principal_id TEXT NOT NULL,
    modality TEXT NOT NULL,
    notice_version TEXT NOT NULL,
    accepted_at TEXT NOT NULL,
    PRIMARY KEY (tenant_id, principal_id, modality, notice_version)
);
"""


class SQLiteConsentStore:
    def __init__(self, db: SQLiteDatabase):
        self._db = db
        db.executescript(SCHEMA)

    def add(self, record: ConsentRecord) -> None:
        self._db.execute(
            "INSERT INTO media_consents (tenant_id, principal_id, modality, notice_version, "
            "accepted_at) VALUES (?, ?, ?, ?, ?) ON CONFLICT (tenant_id, principal_id, modality, "
            "notice_version) DO UPDATE SET accepted_at = excluded.accepted_at",
            (
                record.tenant_id,
                record.principal_id,
                record.modality.value,
                record.notice_version,
                record.accepted_at.isoformat(),
            ),
        )

    def has(
        self, tenant_id: str, principal_id: str, modality: Modality, notice_version: str
    ) -> bool:
        row: sqlite3.Row | None = self._db.query_one(
            "SELECT 1 FROM media_consents WHERE tenant_id = ? AND principal_id = ? "
            "AND modality = ? AND notice_version = ?",
            (tenant_id, principal_id, modality.value, notice_version),
        )
        return row is not None

    def remove(self, tenant_id: str, principal_id: str, modality: Modality) -> int:
        return self._db.execute(
            "DELETE FROM media_consents WHERE tenant_id = ? AND principal_id = ? AND modality = ?",
            (tenant_id, principal_id, modality.value),
        )


class ConsentRegistry:
    """Accept, check and revoke consent, with an audit trail.

    Each change and its audit entry are made under one lock, so the audit
    trail lists accepts and revocations in the order they changed the store,
    even when calls overlap in several threads."""

    def __init__(
        self,
        store: ConsentStore,
        *,
        audit: AuditLog | None = None,
        clock: Callable[[], datetime] = _now,
    ):
        self.store = store
        self.audit = audit
        self._clock = clock
        self._lock = threading.Lock()

    def accept(
        self, *, tenant_id: str, principal_id: str, notice: ProcessingNotice
    ) -> ConsentRecord:
        validate_tenant_id(tenant_id)
        record = ConsentRecord(
            tenant_id=tenant_id,
            principal_id=principal_id,
            modality=notice.modality,
            notice_version=notice.version,
            accepted_at=self._clock(),
        )
        with self._lock:
            self.store.add(record)
            if self.audit is not None:
                self.audit.record(
                    "consent.accepted",
                    actor=principal_id,
                    tenant_id=tenant_id,
                    target_type="notice",
                    target_id=notice.version,
                    details={"modality": notice.modality.value},
                )
        return record

    def has_accepted(self, *, tenant_id: str, principal_id: str, notice: ProcessingNotice) -> bool:
        return self.store.has(tenant_id, principal_id, notice.modality, notice.version)

    def require(self, *, tenant_id: str, principal_id: str, notice: ProcessingNotice) -> None:
        """Raise :class:`ConsentRequiredError` (428) unless the caller accepted
        this exact notice."""
        if not self.has_accepted(tenant_id=tenant_id, principal_id=principal_id, notice=notice):
            raise ConsentRequiredError(
                f"accept the current {notice.modality} processing notice "
                f"(version {notice.version}) first",
                notice_version=notice.version,
            )

    def revoke(self, *, tenant_id: str, principal_id: str, modality: Modality) -> int:
        with self._lock:
            removed = self.store.remove(tenant_id, principal_id, modality)
            if self.audit is not None:
                self.audit.record(
                    "consent.revoked",
                    actor=principal_id,
                    tenant_id=tenant_id,
                    target_type="modality",
                    target_id=modality.value,
                    details={"records": removed},
                )
        return removed
