"""Execution traces: what a run did, step by step, with timings and outcomes.

Each run has a trace (``run.trace_id``) made of spans. A span is one step:
``run`` (the root), ``plan``, ``task``, ``llm.chat`` (one per model attempt,
so fallbacks show as several spans), ``tool.call``, ``retrieval.search`` and
``review``. Each span has a parent, start and end times, a status (``ok`` or
``error`` with the error) and a few attributes (agent, model, token counts,
tool, status...). Attributes never hold prompts, outputs, tool arguments or
results: a trace shows what happened, not the data.

Spans are recorded through context variables: the orchestrator opens the
trace when a run starts, and code anywhere below it (the model router, the
tool executor, the retriever) calls :func:`span` without being handed the
trace. Outside a run, :func:`span` does nothing.

Traces are kept with the run (``GET /api/v1/runs/{id}/trace``), capped at
``max_spans`` per run.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, Field, computed_field

from app.security.secrets import redact

logger = logging.getLogger(__name__)

AttributeValue = str | int | float | bool | None

#: Most spans kept per run; later spans are counted in ``Trace.dropped_spans``.
DEFAULT_MAX_SPANS = 500


def _now() -> datetime:
    return datetime.now(UTC)


def new_trace_id() -> str:
    return uuid.uuid4().hex


class Span(BaseModel):
    span_id: str = Field(default_factory=lambda: uuid.uuid4().hex[:16])
    parent_id: str | None = None
    name: str
    status: Literal["ok", "error"] = "ok"
    error: str | None = None
    attributes: dict[str, AttributeValue] = Field(default_factory=dict)
    started_at: datetime = Field(default_factory=_now)
    finished_at: datetime | None = None

    @computed_field
    @property
    def duration_ms(self) -> float | None:
        if self.finished_at is None:
            return None
        return (self.finished_at - self.started_at).total_seconds() * 1000

    def set(self, **attributes: AttributeValue) -> None:
        self.attributes.update(attributes)

    def fail(self, error: str) -> None:
        self.status = "error"
        self.error = redact(error)[:500]


class Trace:
    """Collects the spans of one run into ``spans`` (a list owned by the run)."""

    def __init__(
        self, trace_id: str, spans: list[Span] | None = None, *, max_spans: int = DEFAULT_MAX_SPANS
    ):
        self.trace_id = trace_id
        self.spans: list[Span] = spans if spans is not None else []
        self.max_spans = max_spans
        self.dropped_spans = 0

    def add(self, span: Span) -> bool:
        if len(self.spans) >= self.max_spans:
            self.dropped_spans += 1
            return False
        self.spans.append(span)
        return True


_trace: ContextVar[Trace | None] = ContextVar("koreai_trace", default=None)
_parent: ContextVar[str | None] = ContextVar("koreai_span", default=None)


def current_trace() -> Trace | None:
    return _trace.get()


@contextmanager
def use_trace(trace: Trace) -> Iterator[Trace]:
    """Record the spans opened inside the ``with`` block (and the tasks it starts) in ``trace``."""
    trace_token = _trace.set(trace)
    parent_token = _parent.set(None)
    try:
        yield trace
    finally:
        _parent.reset(parent_token)
        _trace.reset(trace_token)


class _NoSpan:
    """Stands in for a span outside a trace, so callers need no checks."""

    def set(self, **attributes: AttributeValue) -> None:
        return None

    def fail(self, error: str) -> None:
        return None


_NO_SPAN = _NoSpan()


@contextmanager
def span(name: str, **attributes: AttributeValue) -> Iterator[Span | _NoSpan]:
    """Open a span named ``name`` under the current one.

    An exception that escapes the block marks the span ``error`` (and is
    re-raised); cancellation is recorded as ``cancelled``. Call
    ``span.fail(...)`` for errors that are handled inside the block.
    """
    trace = _trace.get()
    if trace is None:
        yield _NO_SPAN
        return
    item = Span(name=name, parent_id=_parent.get(), attributes=dict(attributes))
    if not trace.add(item):
        yield _NO_SPAN
        return
    token = _parent.set(item.span_id)
    try:
        yield item
    except BaseException as exc:
        if item.status == "ok":
            cancelled = isinstance(exc, asyncio.CancelledError)
            item.fail("cancelled" if cancelled else f"{type(exc).__name__}: {exc}")
        raise
    finally:
        item.finished_at = _now()
        _parent.reset(token)
