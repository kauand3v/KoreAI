"""Usage and cost of media processing, per tenant.

Speech-to-text is billed per minute of audio, not per token, so it is not
recorded in the token ledger (``llm_usage``) but in its own table,
``media_usage``: one record per processed item, with the tenant, provider,
model, seconds, bytes and cost. Only identifiers and numbers are stored:
no media and no text.

Prices are set by the operator, like ``LLM_PRICES``, in ``MEDIA_PRICES``: a
JSON object from ``<provider>/<model>`` (or ``<provider>/*``) to a price per
minute, in ``LLM_PRICE_CURRENCY``::

    MEDIA_PRICES='{"openai/gpt-transcribe": {"per_minute": 0.0045}}'

A model without a price has no cost; its usage is still recorded. Recording
never raises: a ledger failure is logged and processing goes on.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import uuid
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.core.db import SQLiteDatabase

logger = logging.getLogger(__name__)

MediaUsageKind = Literal["transcription"]

_KEY = re.compile(r"^[a-z0-9_-]+/(\*|[^\s]+)$")
_CURRENCY = re.compile(r"^[A-Z]{3}$")


def _now() -> datetime:
    return datetime.now(UTC)


class MediaPrice(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    per_minute: float = Field(ge=0)


class MediaPriceTable:
    def __init__(self, prices: Mapping[str, MediaPrice] | None = None, *, currency: str = "USD"):
        if not _CURRENCY.fullmatch(currency):
            raise ValueError("LLM_PRICE_CURRENCY must be a three-letter code such as USD")
        for key in prices or {}:
            if not _KEY.fullmatch(key):
                raise ValueError(
                    f"MEDIA_PRICES key {key!r} must be '<provider>/<model>' or '<provider>/*'"
                )
        self.prices = dict(prices or {})
        self.currency = currency

    def cost(self, provider: str, model: str, seconds: float) -> float | None:
        price = self.prices.get(f"{provider}/{model}") or self.prices.get(f"{provider}/*")
        if price is None:
            return None
        return price.per_minute * max(seconds, 0.0) / 60.0

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> MediaPriceTable:
        env = os.environ if env is None else env
        currency = env.get("LLM_PRICE_CURRENCY", "").strip() or "USD"
        raw = env.get("MEDIA_PRICES", "").strip()
        if not raw:
            return cls(currency=currency)
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValueError(f"MEDIA_PRICES is not valid JSON: {exc}") from None
        if not isinstance(data, dict):
            raise ValueError("MEDIA_PRICES must be a JSON object")
        try:
            prices = {key: MediaPrice.model_validate(value) for key, value in data.items()}
        except ValidationError as exc:
            raise ValueError(f"MEDIA_PRICES is invalid: {exc}") from None
        return cls(prices, currency=currency)


class MediaUsageRecord(BaseModel):
    id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    at: datetime
    tenant_id: str | None = None
    kind: MediaUsageKind
    provider: str
    model: str
    seconds: float = Field(ge=0)
    size_bytes: int = Field(ge=0)
    cost: float | None = None


class MediaUsageTotal(BaseModel):
    provider: str
    model: str
    items: int
    seconds: float
    cost: float
    unpriced_items: int


class MediaUsageStore(Protocol):
    def add(self, record: MediaUsageRecord) -> None: ...

    def totals(
        self, *, tenant_id: str | None, since: datetime | None = None
    ) -> list[MediaUsageTotal]: ...


def _totals(records: list[MediaUsageRecord]) -> list[MediaUsageTotal]:
    groups: dict[tuple[str, str], MediaUsageTotal] = {}
    for record in records:
        key = (record.provider, record.model)
        total = groups.setdefault(
            key,
            MediaUsageTotal(
                provider=record.provider,
                model=record.model,
                items=0,
                seconds=0.0,
                cost=0.0,
                unpriced_items=0,
            ),
        )
        total.items += 1
        total.seconds += record.seconds
        if record.cost is None:
            total.unpriced_items += 1
        else:
            total.cost += record.cost
    return [groups[key] for key in sorted(groups)]


class InMemoryMediaUsageStore:
    def __init__(self) -> None:
        self.records: list[MediaUsageRecord] = []

    def add(self, record: MediaUsageRecord) -> None:
        self.records.append(record.model_copy())

    def totals(
        self, *, tenant_id: str | None, since: datetime | None = None
    ) -> list[MediaUsageTotal]:
        return _totals(
            [
                r
                for r in self.records
                if r.tenant_id == tenant_id and (since is None or r.at >= since)
            ]
        )


SCHEMA = """
CREATE TABLE IF NOT EXISTS media_usage (
    id TEXT PRIMARY KEY,
    at TEXT NOT NULL,
    tenant_id TEXT,
    kind TEXT NOT NULL,
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    seconds REAL NOT NULL,
    size_bytes INTEGER NOT NULL,
    cost REAL
);
CREATE INDEX IF NOT EXISTS ix_media_usage_tenant ON media_usage (tenant_id, at);
"""


class SQLiteMediaUsageStore:
    def __init__(self, db: SQLiteDatabase):
        self._db = db
        db.executescript(SCHEMA)

    def add(self, record: MediaUsageRecord) -> None:
        self._db.execute(
            "INSERT INTO media_usage (id, at, tenant_id, kind, provider, model, seconds, "
            "size_bytes, cost) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                record.id,
                record.at.astimezone(UTC).isoformat(),
                record.tenant_id,
                record.kind,
                record.provider,
                record.model,
                record.seconds,
                record.size_bytes,
                record.cost,
            ),
        )

    def totals(
        self, *, tenant_id: str | None, since: datetime | None = None
    ) -> list[MediaUsageTotal]:
        clauses, params = ["tenant_id IS ?"], [tenant_id]
        if since is not None:
            clauses.append("at >= ?")
            params.append(since.astimezone(UTC).isoformat())
        rows = self._db.query(
            f"SELECT * FROM media_usage WHERE {' AND '.join(clauses)}",  # noqa: S608
            params,
        )
        return _totals([_load(row) for row in rows])


def _load(row: sqlite3.Row) -> MediaUsageRecord:
    return MediaUsageRecord(
        id=row["id"],
        at=datetime.fromisoformat(row["at"]),
        tenant_id=row["tenant_id"],
        kind=row["kind"],
        provider=row["provider"],
        model=row["model"],
        seconds=row["seconds"],
        size_bytes=row["size_bytes"],
        cost=row["cost"],
    )


class MediaUsageMeter:
    def __init__(
        self,
        prices: MediaPriceTable,
        store: MediaUsageStore | None = None,
        *,
        clock: Callable[[], datetime] = _now,
    ):
        self.prices = prices
        self.store = store or InMemoryMediaUsageStore()
        self._clock = clock

    @property
    def currency(self) -> str:
        return self.prices.currency

    def record(
        self,
        kind: MediaUsageKind,
        *,
        provider: str,
        model: str,
        seconds: float,
        size_bytes: int,
        tenant_id: str | None,
    ) -> MediaUsageRecord:
        record = MediaUsageRecord(
            at=self._clock(),
            tenant_id=tenant_id,
            kind=kind,
            provider=provider,
            model=model,
            seconds=seconds,
            size_bytes=size_bytes,
            cost=self.prices.cost(provider, model, seconds),
        )
        try:
            self.store.add(record)
        except Exception:
            logger.exception("media usage not recorded record_id=%s", record.id)
        return record

    def totals(
        self, *, tenant_id: str | None, since: datetime | None = None
    ) -> list[MediaUsageTotal]:
        return self.store.totals(tenant_id=tenant_id, since=since)
