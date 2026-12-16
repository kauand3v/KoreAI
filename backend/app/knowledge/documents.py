"""Document registry: one row per ingested document, in SQLite.

Every method takes the tenant and filters on it, so a document of another
tenant behaves exactly like one that does not exist.
"""

from __future__ import annotations

import sqlite3
import uuid
from datetime import UTC, datetime
from enum import StrEnum

from pydantic import BaseModel, Field

from app.core.db import SQLiteDatabase
from app.core.tenancy import validate_tenant_id

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    filename TEXT NOT NULL,
    content_type TEXT NOT NULL,
    size_bytes INTEGER NOT NULL,
    sha256 TEXT NOT NULL,
    status TEXT NOT NULL,
    error TEXT,
    pages INTEGER NOT NULL DEFAULT 0,
    chunks INTEGER NOT NULL DEFAULT 0,
    embedding_model TEXT NOT NULL,
    embedding_tokens INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_documents_tenant ON documents (tenant_id, created_at);
"""


def _now() -> datetime:
    return datetime.now(UTC)


class DocumentStatus(StrEnum):
    PROCESSING = "processing"
    READY = "ready"
    FAILED = "failed"


class DocumentRecord(BaseModel):
    id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    tenant_id: str
    filename: str
    content_type: str
    size_bytes: int
    sha256: str
    status: DocumentStatus = DocumentStatus.PROCESSING
    error: str | None = None
    pages: int = 0
    chunks: int = 0
    embedding_model: str
    #: Tokens spent embedding the document's chunks.
    embedding_tokens: int = 0
    created_at: datetime = Field(default_factory=_now)
    updated_at: datetime = Field(default_factory=_now)


def _record(row: sqlite3.Row) -> DocumentRecord:
    return DocumentRecord.model_validate(dict(row))


class DocumentStore:
    def __init__(self, db: SQLiteDatabase):
        self._db = db
        db.executescript(SCHEMA)

    def add(self, record: DocumentRecord) -> None:
        validate_tenant_id(record.tenant_id)
        row = record.model_dump(mode="json")
        columns = ", ".join(row)
        marks = ", ".join("?" for _ in row)
        self._db.execute(f"INSERT INTO documents ({columns}) VALUES ({marks})", list(row.values()))  # noqa: S608 (column names are fixed)

    def get(self, tenant_id: str, document_id: str) -> DocumentRecord | None:
        row = self._db.query_one(
            "SELECT * FROM documents WHERE tenant_id = ? AND id = ?", (tenant_id, document_id)
        )
        return _record(row) if row else None

    def list(self, tenant_id: str, *, limit: int = 100) -> list[DocumentRecord]:
        rows = self._db.query(
            "SELECT * FROM documents WHERE tenant_id = ? ORDER BY created_at DESC, id LIMIT ?",
            (tenant_id, limit),
        )
        return [_record(row) for row in rows]

    def ready_ids(self, tenant_id: str, document_ids: set[str]) -> set[str]:
        """The ids among ``document_ids`` that belong to the tenant and are ready."""
        if not document_ids:
            return set()
        ids = sorted(document_ids)
        marks = ", ".join("?" for _ in ids)
        rows = self._db.query(
            f"SELECT id FROM documents WHERE tenant_id = ? AND status = ? AND id IN ({marks})",  # noqa: S608
            (tenant_id, DocumentStatus.READY.value, *ids),
        )
        return {row["id"] for row in rows}

    def mark_ready(
        self, tenant_id: str, document_id: str, *, pages: int, chunks: int, embedding_tokens: int
    ) -> None:
        self._db.execute(
            "UPDATE documents SET status = ?, error = NULL, pages = ?, chunks = ?, "
            "embedding_tokens = ?, updated_at = ? WHERE tenant_id = ? AND id = ?",
            (
                DocumentStatus.READY.value,
                pages,
                chunks,
                embedding_tokens,
                _now().isoformat(),
                tenant_id,
                document_id,
            ),
        )

    def mark_failed(self, tenant_id: str, document_id: str, error: str) -> None:
        self._db.execute(
            "UPDATE documents SET status = ?, error = ?, updated_at = ? "
            "WHERE tenant_id = ? AND id = ?",
            (DocumentStatus.FAILED.value, error[:500], _now().isoformat(), tenant_id, document_id),
        )

    def delete(self, tenant_id: str, document_id: str) -> bool:
        return (
            self._db.execute(
                "DELETE FROM documents WHERE tenant_id = ? AND id = ?", (tenant_id, document_id)
            )
            > 0
        )

    def fail_interrupted(self) -> int:
        """Mark documents left ``processing`` by a stopped server as failed."""
        return self._db.execute(
            "UPDATE documents SET status = ?, error = ?, updated_at = ? WHERE status = ?",
            (
                DocumentStatus.FAILED.value,
                "interrupted: the server stopped before ingestion finished",
                _now().isoformat(),
                DocumentStatus.PROCESSING.value,
            ),
        )
