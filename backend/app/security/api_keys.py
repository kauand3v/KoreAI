"""API keys: one key per user or service, bound to one tenant.

A key looks like ``kai_<id>_<secret>``: ``id`` (12 hex characters) names the
key in listings, logs and audit events; ``secret`` (256 random bits) proves
possession. Only the SHA-256 hash of the whole key is stored, so the database
cannot be used to call the API, and the key is shown once, when it is created.
A fast hash is enough because the secret is random, not chosen by a person.

Keys are created, listed and revoked by an operator with the command line
(``python -m app.security keys ...``, see :mod:`app.security.cli`), never
over HTTP. A key can expire (``expires_at``); a revoked or expired key is
refused. ``last_used_at`` is updated at most once a minute per key.

Each key has a role (:mod:`.rbac`) that limits what it may do in its tenant.
Keys stored before roles existed get the ``admin`` role when the table is
upgraded, which keeps the access they had.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from pydantic import BaseModel

from app.core.db import SQLiteDatabase
from app.core.tenancy import validate_tenant_id

from .rbac import DEFAULT_ROLE, Role

KEY_PATTERN = re.compile(r"^kai_([0-9a-f]{12})_([A-Za-z0-9_-]{32,128})$")
KEY_NAME_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9 _.@-]{0,63}$"
_KEY_NAME = re.compile(KEY_NAME_PATTERN)
#: ``last_used_at`` is written at most this often per key.
TOUCH_INTERVAL = timedelta(seconds=60)

SCHEMA = """
CREATE TABLE IF NOT EXISTS api_keys (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    name TEXT NOT NULL,
    key_hash TEXT NOT NULL,
    created_at TEXT NOT NULL,
    created_by TEXT,
    expires_at TEXT,
    revoked_at TEXT,
    last_used_at TEXT,
    role TEXT NOT NULL DEFAULT 'admin'
);
CREATE INDEX IF NOT EXISTS ix_api_keys_tenant ON api_keys (tenant_id, created_at);
"""


def _now() -> datetime:
    return datetime.now(UTC)


class APIKey(BaseModel):
    """A key as stored: everything but the secret."""

    id: str
    tenant_id: str
    name: str
    role: Role = DEFAULT_ROLE
    created_at: datetime
    created_by: str | None = None
    expires_at: datetime | None = None
    revoked_at: datetime | None = None
    last_used_at: datetime | None = None

    def state(self, now: datetime) -> str:
        if self.revoked_at is not None:
            return "revoked"
        if self.expires_at is not None and self.expires_at <= now:
            return "expired"
        return "active"


@dataclass(frozen=True)
class IssuedKey:
    """A new key: its record and the key itself, shown once."""

    key: APIKey
    token: str


class KeyRejectedError(Exception):
    """A presented key is malformed, unknown, revoked or expired.

    ``reason`` is one of ``invalid_key``, ``unknown_key``, ``revoked_key``,
    ``expired_key``; ``key_id`` is set when the key named one.
    """

    def __init__(self, reason: str, key_id: str | None = None):
        self.reason = reason
        self.key_id = key_id
        super().__init__(reason)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def key_id_of(token: str) -> str | None:
    """The id a well-formed key names, else ``None``."""
    match = KEY_PATTERN.fullmatch(token)
    return match.group(1) if match else None


def generate_token() -> tuple[str, str]:
    """A new ``(key id, key)``."""
    key_id = secrets.token_hex(6)
    return key_id, f"kai_{key_id}_{secrets.token_urlsafe(32)}"


class APIKeyStore:
    """API keys in SQLite."""

    def __init__(self, db: SQLiteDatabase, *, clock: Callable[[], datetime] = _now):
        self._db = db
        self._clock = clock
        db.executescript(SCHEMA)
        columns = {row["name"] for row in db.query("PRAGMA table_info(api_keys)")}
        if "role" not in columns:
            # Keys made before roles existed keep the access they had.
            db.execute("ALTER TABLE api_keys ADD COLUMN role TEXT NOT NULL DEFAULT 'admin'")

    def create(
        self,
        tenant_id: str,
        name: str,
        *,
        role: Role | str = DEFAULT_ROLE,
        expires_at: datetime | None = None,
        created_by: str | None = None,
    ) -> IssuedKey:
        validate_tenant_id(tenant_id)
        try:
            role = Role(role)
        except ValueError:
            raise ValueError(
                f"unknown role {role!r} (roles: {', '.join(r.value for r in Role)})"
            ) from None
        if not _KEY_NAME.fullmatch(name):
            raise ValueError(
                "key name must be 1-64 characters: letters, digits, spaces and '_.@-', "
                "starting with a letter or digit"
            )
        now = self._clock()
        if expires_at is not None and expires_at <= now:
            raise ValueError("expires_at must be in the future")
        key_id, token = generate_token()
        key = APIKey(
            id=key_id,
            tenant_id=tenant_id,
            name=name,
            role=role,
            created_at=now,
            created_by=created_by,
            expires_at=expires_at,
        )
        self._db.execute(
            "INSERT INTO api_keys (id, tenant_id, name, key_hash, created_at, created_by, "
            "expires_at, role) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                key.id,
                key.tenant_id,
                key.name,
                hash_token(token),
                key.created_at.isoformat(),
                key.created_by,
                key.expires_at.isoformat() if key.expires_at else None,
                key.role.value,
            ),
        )
        return IssuedKey(key=key, token=token)

    def get(self, key_id: str) -> APIKey | None:
        row = self._db.query_one("SELECT * FROM api_keys WHERE id = ?", (key_id,))
        return _load(row) if row else None

    def list(self, *, tenant_id: str | None = None) -> list[APIKey]:
        if tenant_id is None:
            rows = self._db.query("SELECT * FROM api_keys ORDER BY created_at, id")
        else:
            rows = self._db.query(
                "SELECT * FROM api_keys WHERE tenant_id = ? ORDER BY created_at, id", (tenant_id,)
            )
        return [_load(row) for row in rows]

    def revoke(self, key_id: str) -> APIKey | None:
        """Revoke a key (no effect on a key already revoked). ``None``: no such key."""
        self._db.execute(
            "UPDATE api_keys SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL",
            (self._clock().isoformat(), key_id),
        )
        return self.get(key_id)

    def verify(self, token: str) -> APIKey:
        """The key ``token`` is, if it is active; else raise :class:`KeyRejectedError`."""
        key_id = key_id_of(token)
        if key_id is None:
            raise KeyRejectedError("invalid_key")
        row = self._db.query_one("SELECT * FROM api_keys WHERE id = ?", (key_id,))
        # Compare even when the id is unknown, so timing does not tell ids apart.
        expected = row["key_hash"] if row else hash_token("")
        if not hmac.compare_digest(expected, hash_token(token)) or row is None:
            raise KeyRejectedError("unknown_key", key_id)
        key = _load(row)
        now = self._clock()
        state = key.state(now)
        if state != "active":
            raise KeyRejectedError(f"{state}_key", key_id)
        if key.last_used_at is None or now - key.last_used_at >= TOUCH_INTERVAL:
            self._db.execute(
                "UPDATE api_keys SET last_used_at = ? WHERE id = ?", (now.isoformat(), key_id)
            )
            key.last_used_at = now
        return key


def _load(row: sqlite3.Row) -> APIKey:
    def when(value: str | None) -> datetime | None:
        return datetime.fromisoformat(value) if value else None

    return APIKey(
        id=row["id"],
        tenant_id=row["tenant_id"],
        name=row["name"],
        role=Role(row["role"]),
        created_at=datetime.fromisoformat(row["created_at"]),
        created_by=row["created_by"],
        expires_at=when(row["expires_at"]),
        revoked_at=when(row["revoked_at"]),
        last_used_at=when(row["last_used_at"]),
    )
