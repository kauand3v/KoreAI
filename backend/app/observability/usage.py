"""Token consumption and cost: one record per model call, per tenant and run.

:class:`UsageMeter` receives every successful chat call (from the model
router) and every embedding batch (from the embedder), prices it with the
operator's price table (:mod:`app.core.llm.pricing`) and records it:

- in the usage ledger (SQLite table ``llm_usage``, or memory), with the
  tenant, run and task the call was made for, so ``GET /api/v1/usage`` can
  report a tenant's tokens and cost by model, day or run;
- on the run's :class:`RunCost`, so every run shows what it cost;
- in the ``koreai_llm_cost_total`` metric.

Who a call was made for comes from the usage scope (:func:`use_usage_scope`),
a context variable the orchestrator sets for each run and task, and the
knowledge service for document uploads and searches. Calls outside any
scope are recorded without a tenant. Recording never raises: a ledger
failure is logged and the call goes on.

Only identifiers, model names and counts are stored: no prompts or answers.
"""

from __future__ import annotations

import contextvars
import logging
import sqlite3
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Literal, Protocol

from pydantic import BaseModel, Field

from app.core.db import SQLiteDatabase

logger = logging.getLogger(__name__)

UsageKind = Literal["chat", "embedding"]
GroupBy = Literal["model", "day", "run"]


def _now() -> datetime:
    return datetime.now(UTC)


class Prices(Protocol):
    """What the meter needs from :class:`app.core.llm.pricing.PriceTable`."""

    currency: str

    def cost(
        self, provider: str, model: str, prompt_tokens: int, completion_tokens: int = 0
    ) -> float | None: ...


class CostObserver(Protocol):
    def llm_cost(self, provider: str, model: str, amount: float) -> None: ...


class RunCost(BaseModel):
    """What a run's model calls cost, live while it runs."""

    currency: str
    amount: float = 0.0
    #: Calls with a price, and calls of models without one (their tokens are
    #: counted in the run's usage, their cost is unknown).
    priced_calls: int = 0
    unpriced_calls: int = 0

    def add(self, cost: float | None) -> None:
        if cost is None:
            self.unpriced_calls += 1
        else:
            self.amount += cost
            self.priced_calls += 1


@dataclass(frozen=True)
class UsageScope:
    tenant_id: str | None = None
    run_id: str | None = None
    task_id: str | None = None
    cost: RunCost | None = None


_NO_SCOPE = UsageScope()
_SCOPE: contextvars.ContextVar[UsageScope | None] = contextvars.ContextVar(
    "koreai_usage_scope", default=None
)


def current_scope() -> UsageScope:
    return _SCOPE.get() or _NO_SCOPE


@contextmanager
def use_usage_scope(**fields: object) -> Iterator[UsageScope]:
    """Attribute model calls inside the block. Fields not given are inherited."""
    scope = replace(current_scope(), **fields)  # type: ignore[arg-type]
    token = _SCOPE.set(scope)
    try:
        yield scope
    finally:
        _SCOPE.reset(token)


class UsageRecord(BaseModel):
    id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    at: datetime
    tenant_id: str | None = None
    run_id: str | None = None
    task_id: str | None = None
    kind: UsageKind
    provider: str
    model: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost: float | None = None


class UsageTotals(BaseModel):
    calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost: float = 0.0
    #: Calls of models without a price: their cost is not in ``cost``.
    unpriced_calls: int = 0


class UsageGroup(UsageTotals):
    key: str


class UsageSummary(BaseModel):
    tenant_id: str | None
    currency: str
    since: datetime | None
    until: datetime | None
    group_by: GroupBy
    total: UsageTotals
    groups: list[UsageGroup]


def _group_key(record: UsageRecord, group_by: GroupBy) -> str:
    if group_by == "model":
        return f"{record.provider}/{record.model}"
    if group_by == "day":
        return record.at.date().isoformat()
    return record.run_id or "-"


def summarize(
    records: list[UsageRecord],
    *,
    tenant_id: str | None,
    currency: str,
    since: datetime | None,
    until: datetime | None,
    group_by: GroupBy,
) -> UsageSummary:
    total = UsageTotals()
    groups: dict[str, UsageGroup] = {}
    for record in records:
        key = _group_key(record, group_by)
        group = groups.setdefault(key, UsageGroup(key=key))
        for bucket in (total, group):
            bucket.calls += 1
            bucket.prompt_tokens += record.prompt_tokens
            bucket.completion_tokens += record.completion_tokens
            if record.cost is None:
                bucket.unpriced_calls += 1
            else:
                bucket.cost += record.cost
    if group_by == "day":
        ordered = sorted(groups.values(), key=lambda g: g.key)
    else:
        ordered = sorted(groups.values(), key=lambda g: (-g.cost, -g.calls, g.key))
    return UsageSummary(
        tenant_id=tenant_id,
        currency=currency,
        since=since,
        until=until,
        group_by=group_by,
        total=total,
        groups=ordered,
    )


class UsageStore(Protocol):
    def add(self, record: UsageRecord) -> None: ...

    def records(
        self, *, tenant_id: str | None, since: datetime | None, until: datetime | None
    ) -> list[UsageRecord]: ...


class InMemoryUsageStore:
    def __init__(self) -> None:
        self._records: list[UsageRecord] = []

    def add(self, record: UsageRecord) -> None:
        self._records.append(record)

    def records(
        self, *, tenant_id: str | None, since: datetime | None, until: datetime | None
    ) -> list[UsageRecord]:
        return [
            r
            for r in self._records
            if r.tenant_id == tenant_id
            and (since is None or r.at >= since)
            and (until is None or r.at < until)
        ]


_SCHEMA = """
CREATE TABLE IF NOT EXISTS llm_usage (
    id TEXT PRIMARY KEY,
    at TEXT NOT NULL,
    tenant_id TEXT,
    run_id TEXT,
    task_id TEXT,
    kind TEXT NOT NULL,
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    prompt_tokens INTEGER NOT NULL,
    completion_tokens INTEGER NOT NULL,
    cost REAL
);
CREATE INDEX IF NOT EXISTS ix_llm_usage_tenant_at ON llm_usage (tenant_id, at);
"""


class SQLiteUsageStore:
    def __init__(self, db: SQLiteDatabase):
        self._db = db
        db.executescript(_SCHEMA)

    def add(self, record: UsageRecord) -> None:
        self._db.execute(
            "INSERT INTO llm_usage (id, at, tenant_id, run_id, task_id, kind, provider, model, "
            "prompt_tokens, completion_tokens, cost) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                record.id,
                record.at.astimezone(UTC).isoformat(),
                record.tenant_id,
                record.run_id,
                record.task_id,
                record.kind,
                record.provider,
                record.model,
                record.prompt_tokens,
                record.completion_tokens,
                record.cost,
            ),
        )

    def records(
        self, *, tenant_id: str | None, since: datetime | None, until: datetime | None
    ) -> list[UsageRecord]:
        sql = "SELECT * FROM llm_usage WHERE tenant_id IS ?"
        params: list[object] = [tenant_id]
        if since is not None:
            sql += " AND at >= ?"
            params.append(since.isoformat())
        if until is not None:
            sql += " AND at < ?"
            params.append(until.isoformat())
        return [_load(row) for row in self._db.query(sql + " ORDER BY at", tuple(params))]


def _utc(value: datetime | None) -> datetime | None:
    """Times without a zone are taken as UTC."""
    if value is None:
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _load(row: sqlite3.Row) -> UsageRecord:
    return UsageRecord(
        id=row["id"],
        at=datetime.fromisoformat(row["at"]),
        tenant_id=row["tenant_id"],
        run_id=row["run_id"],
        task_id=row["task_id"],
        kind=row["kind"],
        provider=row["provider"],
        model=row["model"],
        prompt_tokens=row["prompt_tokens"],
        completion_tokens=row["completion_tokens"],
        cost=row["cost"],
    )


class UsageMeter:
    def __init__(
        self,
        prices: Prices,
        store: UsageStore | None = None,
        *,
        metrics: CostObserver | None = None,
        clock: Callable[[], datetime] = _now,
    ):
        self.prices = prices
        self.store = store or InMemoryUsageStore()
        self.metrics = metrics
        self._clock = clock

    @property
    def currency(self) -> str:
        return self.prices.currency

    def new_run_cost(self) -> RunCost:
        return RunCost(currency=self.currency)

    def record(
        self,
        kind: UsageKind,
        provider: str,
        model: str,
        *,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
    ) -> float | None:
        """Price and record one call for the current scope; returns its cost."""
        cost = self.prices.cost(provider, model, prompt_tokens, completion_tokens)
        scope = current_scope()
        if scope.cost is not None:
            scope.cost.add(cost)
        record = UsageRecord(
            at=self._clock(),
            tenant_id=scope.tenant_id,
            run_id=scope.run_id,
            task_id=scope.task_id,
            kind=kind,
            provider=provider,
            model=model,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            cost=cost,
        )
        try:
            self.store.add(record)
        except Exception:
            logger.exception("usage record not stored provider=%s model=%s", provider, model)
        if self.metrics is not None and cost:
            try:
                self.metrics.llm_cost(provider, model, cost)
            except Exception:
                logger.exception("cost metrics failed")
        return cost

    def summary(
        self,
        tenant_id: str | None,
        *,
        since: datetime | None = None,
        until: datetime | None = None,
        group_by: GroupBy = "model",
    ) -> UsageSummary:
        since, until = _utc(since), _utc(until)
        records = self.store.records(tenant_id=tenant_id, since=since, until=until)
        return summarize(
            records,
            tenant_id=tenant_id,
            currency=self.currency,
            since=since,
            until=until,
            group_by=group_by,
        )
