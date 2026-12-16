"""Conversation memory, in SQLite.

A conversation belongs to one tenant and holds its messages in order: the
objective of each completed run (``user``) and its result (``assistant``),
with the result's citations. A new run in the conversation receives the most
recent messages as context, within a message count and a character budget,
so the planner and agents can resolve follow-ups such as "and the deadline?".

Every method takes the tenant and filters on it: another tenant's
conversation behaves exactly like one that does not exist.
"""

from __future__ import annotations

import json
import os
import sqlite3
import uuid
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, Field, TypeAdapter

from app.agents.base import HistoryMessage
from app.core.db import SQLiteDatabase
from app.core.tenancy import validate_tenant_id
from app.knowledge.citations import Citation, strip_markers

SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_conversations_tenant ON conversations (tenant_id, updated_at);
CREATE TABLE IF NOT EXISTS conversation_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id TEXT NOT NULL REFERENCES conversations (id) ON DELETE CASCADE,
    tenant_id TEXT NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    run_id TEXT,
    citations TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_conversation_messages
    ON conversation_messages (conversation_id, id);
"""

_CITATIONS = TypeAdapter(list[Citation])


def _now() -> datetime:
    return datetime.now(UTC)


class MemorySettings(BaseModel):
    """How much of a conversation a run receives.

    ``MEMORY_HISTORY_MESSAGES``: most recent messages (``0`` turns history off);
    ``MEMORY_HISTORY_MAX_CHARS``: character budget for them, newest kept first.
    """

    history_messages: int = Field(default=10, ge=0, le=100)
    history_max_chars: int = Field(default=12_000, ge=500)

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> MemorySettings:
        env = os.environ if env is None else env
        keys = {
            "history_messages": "MEMORY_HISTORY_MESSAGES",
            "history_max_chars": "MEMORY_HISTORY_MAX_CHARS",
        }
        values = {
            field: value for field, key in keys.items() if (value := env.get(key, "").strip())
        }
        return cls.model_validate(values)


class Conversation(BaseModel):
    id: str
    tenant_id: str
    created_at: datetime
    updated_at: datetime


class ConversationMessage(BaseModel):
    id: int
    role: Literal["user", "assistant"]
    content: str
    run_id: str | None = None
    citations: list[Citation] = Field(default_factory=list)
    created_at: datetime


def _message(row: sqlite3.Row) -> ConversationMessage:
    data = dict(row)
    data["citations"] = _CITATIONS.validate_json(data["citations"])
    return ConversationMessage.model_validate(data)


class ConversationStore:
    def __init__(self, db: SQLiteDatabase, settings: MemorySettings | None = None):
        self._db = db
        self.settings = settings or MemorySettings()
        db.executescript(SCHEMA)

    def create(self, tenant_id: str) -> Conversation:
        validate_tenant_id(tenant_id)
        now = _now()
        conversation = Conversation(
            id=uuid.uuid4().hex, tenant_id=tenant_id, created_at=now, updated_at=now
        )
        self._db.execute(
            "INSERT INTO conversations (id, tenant_id, created_at, updated_at) VALUES (?, ?, ?, ?)",
            (conversation.id, tenant_id, now.isoformat(), now.isoformat()),
        )
        return conversation

    def get(self, tenant_id: str, conversation_id: str) -> Conversation | None:
        row = self._db.query_one(
            "SELECT * FROM conversations WHERE tenant_id = ? AND id = ?",
            (tenant_id, conversation_id),
        )
        return Conversation.model_validate(dict(row)) if row else None

    def exists(self, tenant_id: str, conversation_id: str) -> bool:
        return self.get(tenant_id, conversation_id) is not None

    def list(self, tenant_id: str, *, limit: int = 50) -> list[Conversation]:
        rows = self._db.query(
            "SELECT * FROM conversations WHERE tenant_id = ? ORDER BY updated_at DESC, id LIMIT ?",
            (tenant_id, limit),
        )
        return [Conversation.model_validate(dict(row)) for row in rows]

    def messages(
        self, tenant_id: str, conversation_id: str, *, limit: int | None = None
    ) -> list[ConversationMessage]:
        """Messages of the conversation, oldest first (the last ``limit`` if given)."""
        rows = self._db.query(
            "SELECT id, role, content, run_id, citations, created_at FROM conversation_messages "
            "WHERE tenant_id = ? AND conversation_id = ? ORDER BY id DESC LIMIT ?",
            (tenant_id, conversation_id, -1 if limit is None else limit),
        )
        return [_message(row) for row in reversed(rows)]

    def delete(self, tenant_id: str, conversation_id: str) -> bool:
        """Delete the conversation and all its messages."""
        with self._db.transaction():
            self._db.execute(
                "DELETE FROM conversation_messages WHERE tenant_id = ? AND conversation_id = ?",
                (tenant_id, conversation_id),
            )
            deleted = self._db.execute(
                "DELETE FROM conversations WHERE tenant_id = ? AND id = ?",
                (tenant_id, conversation_id),
            )
        return deleted > 0

    def record_turn(
        self,
        tenant_id: str,
        conversation_id: str,
        *,
        run_id: str,
        objective: str,
        output: str,
        citations: list[Citation],
    ) -> None:
        """Append a completed run's objective and result.

        Does nothing if the conversation was deleted while the run was going.
        """
        now = _now().isoformat()
        with self._db.transaction():
            updated = self._db.execute(
                "UPDATE conversations SET updated_at = ? WHERE tenant_id = ? AND id = ?",
                (now, tenant_id, conversation_id),
            )
            if not updated:
                return
            insert = (
                "INSERT INTO conversation_messages "
                "(conversation_id, tenant_id, role, content, run_id, citations, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)"
            )
            self._db.execute(
                insert, (conversation_id, tenant_id, "user", objective, run_id, "[]", now)
            )
            cited = json.dumps([c.model_dump(mode="json") for c in citations])
            self._db.execute(
                insert, (conversation_id, tenant_id, "assistant", output, run_id, cited, now)
            )

    def history(self, tenant_id: str, conversation_id: str) -> list[HistoryMessage]:
        """The latest messages for a new run's prompt, oldest first.

        Citation labels are removed: they refer to an earlier run's passages
        and would be confused with the new run's labels.
        """
        if self.settings.history_messages == 0:
            return []
        recent = self.messages(tenant_id, conversation_id, limit=self.settings.history_messages)
        budget = self.settings.history_max_chars
        kept: list[HistoryMessage] = []
        for message in reversed(recent):
            content = strip_markers(message.content).strip()
            if len(content) > budget:
                if not kept:  # always keep part of the newest message
                    kept.append(HistoryMessage(role=message.role, content=content[-budget:]))
                break
            budget -= len(content)
            kept.append(HistoryMessage(role=message.role, content=content))
        return list(reversed(kept))
