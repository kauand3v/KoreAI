"""Task memory: runs and their tasks, kept in SQLite.

Every run is written when it is created and again when it finishes, with its
plan, the status, output, citations, model and token usage of each task, the
review and the Guardian findings. Outputs the Guardian blocked are never
part of a run, so they are never written. Finished runs outlive the process;
a run that was still active when the server stopped is marked failed on the
next start.

While a run is active the store keeps the live object, so readers see its
current state.
"""

from __future__ import annotations

import logging
import sqlite3

from app.core.db import SQLiteDatabase
from app.orchestration.state import Run, RunStatus

logger = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    tenant_id TEXT,
    conversation_id TEXT,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    finished_at TEXT,
    data TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_runs_tenant ON runs (tenant_id, created_at);
"""

_ACTIVE = (RunStatus.PLANNING.value, RunStatus.RUNNING.value, RunStatus.REVIEWING.value)


class SQLiteRunStore:
    """A :class:`~app.orchestration.RunStore` that persists runs."""

    def __init__(self, db: SQLiteDatabase):
        self._db = db
        self._live: dict[str, Run] = {}
        db.executescript(SCHEMA)

    def _write(self, run: Run) -> None:
        self._db.execute(
            "INSERT INTO runs (id, tenant_id, conversation_id, status, created_at, finished_at, "
            "data) VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT (id) DO UPDATE SET "
            "status = excluded.status, finished_at = excluded.finished_at, data = excluded.data",
            (
                run.id,
                run.tenant_id,
                run.conversation_id,
                run.status.value,
                run.created_at.isoformat(),
                run.finished_at.isoformat() if run.finished_at else None,
                run.model_dump_json(),
            ),
        )

    def save(self, run: Run) -> None:
        self._write(run)
        if run.finished:
            self._live.pop(run.id, None)
        else:
            self._live[run.id] = run

    def update(self, run: Run) -> None:
        self.save(run)

    def get(self, run_id: str) -> Run | None:
        if run := self._live.get(run_id):
            return run
        row = self._db.query_one("SELECT data FROM runs WHERE id = ?", (run_id,))
        return _load(row) if row else None

    def list(self, *, tenant_id: str | None = None, limit: int | None = None) -> list[Run]:
        """Runs of ``tenant_id`` (``None``: runs without a tenant), most recent first."""
        rows = self._db.query(
            "SELECT id, data FROM runs WHERE tenant_id IS ? ORDER BY created_at DESC, id LIMIT ?",
            (tenant_id, -1 if limit is None else limit),
        )
        return [self._live.get(row["id"]) or _load(row) for row in rows]

    def recover(self) -> int:
        """Mark runs left active by a stopped server as failed. Returns how many."""
        marks = ", ".join("?" for _ in _ACTIVE)
        rows = self._db.query(f"SELECT data FROM runs WHERE status IN ({marks})", _ACTIVE)  # noqa: S608
        for row in rows:
            run = _load(row)
            run.abort("interrupted: the server stopped before the run finished")
            self._write(run)
        if rows:
            logger.warning("runs interrupted by a restart marked failed count=%d", len(rows))
        return len(rows)


def _load(row: sqlite3.Row) -> Run:
    return Run.model_validate_json(row["data"])
