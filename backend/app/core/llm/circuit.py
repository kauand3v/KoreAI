"""Circuit breakers for models (Phase 6, "Implement model fallback").

Without them, every call to a model that is down waits for its timeout or
error before the router falls back, and a rate-limited model keeps being
hit. :class:`CircuitBreakers` keeps one breaker per ``<provider>/<model>``:

- **closed**: calls go through. ``failure_threshold`` consecutive failures
  that another model could avoid (outages, timeouts, rate limits, rejected
  credentials, unusable answers) **open** it.
- **open**: the router skips the model and goes straight to the next one in
  the chain, for ``cooldown_seconds``.
- **half-open**: after the cooldown, one call (the probe) goes through;
  other calls keep skipping the model until the probe ends. A successful
  probe closes the breaker, a failed one opens it again.

Errors caused by the request itself (``InvalidRequestError``) say nothing
about the model's health and are not counted. Breakers live in the process:
each backend instance learns about failures by itself.

:meth:`CircuitBreakers.acquire` hands out a :class:`Ticket` for each call it
lets through, and the outcome is reported with that ticket. A call that was
already in flight when the breaker changed state (a provider timeout can be
longer than the cooldown) holds a ticket from an earlier state: its outcome
is ignored, so it can neither close or reopen the breaker nor free the probe
slot of a half-open breaker.

The idea comes from the experimental Go gateway
(``prototypes/kore-ai/.../proxy/circuitbreaker.go``), with one breaker per
model instead of one for a primary/fallback pair, and a single probe.
"""

from __future__ import annotations

import enum
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

from .types import ModelRef


class CircuitState(enum.StrEnum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


@dataclass(frozen=True)
class Ticket:
    """Permission for one call, from :meth:`CircuitBreakers.acquire`.

    ``generation`` is the breaker's state change count when the call was let
    through; ``probe`` marks the single call allowed by a half-open breaker.
    """

    generation: int
    probe: bool = False


@dataclass
class _Breaker:
    state: CircuitState = CircuitState.CLOSED
    failures: int = 0
    opened_at: float = 0.0
    probing: bool = False
    #: Incremented on every state change; tickets from older ones are stale.
    generation: int = 0


class CircuitBreakers:
    def __init__(
        self,
        failure_threshold: int = 5,
        cooldown_seconds: float = 30.0,
        *,
        clock: Callable[[], float] = time.monotonic,
        on_change: Callable[[ModelRef, CircuitState], None] | None = None,
    ):
        if failure_threshold < 1:
            raise ValueError("failure_threshold must be at least 1")
        if cooldown_seconds <= 0:
            raise ValueError("cooldown_seconds must be positive")
        self.failure_threshold = failure_threshold
        self.cooldown_seconds = cooldown_seconds
        self._clock = clock
        #: Told about every state change (metrics, logs).
        self.on_change = on_change
        self._breakers: dict[str, _Breaker] = {}
        # Calls run on one event loop, but the lock keeps the state consistent
        # if a router is shared across threads.
        self._lock = threading.Lock()

    def state(self, ref: ModelRef) -> CircuitState:
        with self._lock:
            breaker = self._breakers.get(str(ref))
            if breaker is None:
                return CircuitState.CLOSED
            if breaker.state is CircuitState.OPEN and self._cooled_down(breaker):
                return CircuitState.HALF_OPEN
            return breaker.state

    def acquire(self, ref: ModelRef) -> Ticket | None:
        """A ticket if a call to ``ref`` may go out now, else ``None``. For a
        half-open breaker the ticket makes this call the probe. Report the
        outcome with :meth:`success`, :meth:`failure` or :meth:`release`,
        passing the ticket."""
        changed = None
        with self._lock:
            breaker = self._breakers.setdefault(str(ref), _Breaker())
            if breaker.state is CircuitState.CLOSED:
                return Ticket(breaker.generation)
            if breaker.state is CircuitState.OPEN:
                if not self._cooled_down(breaker):
                    return None
                breaker.state = changed = CircuitState.HALF_OPEN
                breaker.generation += 1
            if breaker.probing:
                ticket = None
            else:
                breaker.probing = True
                ticket = Ticket(breaker.generation, probe=True)
        self._notify(ref, changed)
        return ticket

    def success(self, ref: ModelRef, ticket: Ticket | None = None) -> None:
        """The call answered: the breaker closes and its failures reset."""
        changed = None
        with self._lock:
            breaker = self._breakers.get(str(ref))
            if breaker is None or self._stale(breaker, ticket):
                return
            if breaker.state is not CircuitState.CLOSED:
                changed = CircuitState.CLOSED
                breaker.generation += 1
            breaker.state = CircuitState.CLOSED
            breaker.failures = 0
            breaker.probing = False
        self._notify(ref, changed)

    def failure(self, ref: ModelRef, ticket: Ticket | None = None) -> None:
        """The call failed in a way another model could avoid."""
        changed = None
        with self._lock:
            breaker = self._breakers.setdefault(str(ref), _Breaker())
            if self._stale(breaker, ticket):
                return
            breaker.failures += 1
            breaker.probing = False
            if breaker.state is CircuitState.HALF_OPEN or (
                breaker.state is CircuitState.CLOSED and breaker.failures >= self.failure_threshold
            ):
                breaker.state = changed = CircuitState.OPEN
                breaker.opened_at = self._clock()
                breaker.generation += 1
        self._notify(ref, changed)

    def release(self, ref: ModelRef, ticket: Ticket | None = None) -> None:
        """The call ended without telling anything about the model (e.g. it
        was cancelled): the probe slot it held, if any, is freed."""
        with self._lock:
            breaker = self._breakers.get(str(ref))
            if breaker is None or self._stale(breaker, ticket):
                return
            if ticket is None or ticket.probe:
                breaker.probing = False

    def retry_in(self, ref: ModelRef) -> float:
        """Seconds until an open breaker lets a probe through (0 otherwise)."""
        with self._lock:
            breaker = self._breakers.get(str(ref))
            if breaker is None or breaker.state is not CircuitState.OPEN:
                return 0.0
            return max(0.0, breaker.opened_at + self.cooldown_seconds - self._clock())

    @staticmethod
    def _stale(breaker: _Breaker, ticket: Ticket | None) -> bool:
        # No ticket: a direct report (tests, tools), applied to the current state.
        return ticket is not None and ticket.generation != breaker.generation

    def _cooled_down(self, breaker: _Breaker) -> bool:
        return self._clock() - breaker.opened_at >= self.cooldown_seconds

    def _notify(self, ref: ModelRef, state: CircuitState | None) -> None:
        if state is not None and self.on_change is not None:
            self.on_change(ref, state)
