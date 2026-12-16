"""Shutdown coordination (Phase 6, "Improve scalability and reliability").

When the backend stops (a deploy, a scale-down, ``docker stop``), work in
progress gets ``SHUTDOWN_GRACE_SECONDS`` to finish before it is cancelled:
the orchestrator and the knowledge service stop accepting new runs and
uploads (:class:`ShuttingDownError`, answered ``503`` by the API) and wait
for the runs and document ingestions already started. Whatever is still
running when the grace period ends is cancelled and recorded as
interrupted, as before.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass


@dataclass(frozen=True)
class ReadinessCheck:
    """One dependency checked by ``GET /ready``.

    ``check`` raises when the dependency cannot be used. A ``required`` check
    that fails makes the instance not ready (``503``); an optional one only
    reports ``degraded``, because every instance shares that dependency and
    taking them all out of rotation would not help (e.g. Qdrant, Redis).
    """

    check: Callable[[], Awaitable[None]]
    required: bool = False


class ShuttingDownError(RuntimeError):
    """The server is shutting down and does not start new work."""

    def __init__(self, what: str = "work"):
        super().__init__(f"the server is shutting down and does not accept new {what}")
