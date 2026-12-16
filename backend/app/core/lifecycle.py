"""Shutdown coordination (Phase 6, "Improve scalability and reliability").

When the backend stops (a deploy, a scale-down, ``docker stop``), work in
progress gets ``SHUTDOWN_GRACE_SECONDS`` to finish before it is cancelled:
the orchestrator and the knowledge service stop accepting new runs and
uploads (:class:`ShuttingDownError`, answered ``503`` by the API) and wait
for the runs and document ingestions already started. Whatever is still
running when the grace period ends is cancelled and recorded as
interrupted, as before.

Uvicorn closes its listeners and finishes the requests already open before
the app's shutdown runs. :func:`stop_accepting_on_signal` makes the backend
refuse new work from the moment the signal arrives, so requests still open
during that time cannot start runs the drain would then have to wait for.
"""

from __future__ import annotations

import logging
import signal
import threading
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from types import FrameType

logger = logging.getLogger(__name__)

#: The signals a server stops on (``docker stop`` and Kubernetes send SIGTERM).
SHUTDOWN_SIGNALS = (signal.SIGTERM, signal.SIGINT)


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


@contextmanager
def stop_accepting_on_signal(
    stop: Callable[[], None], signals: tuple[signal.Signals, ...] = SHUTDOWN_SIGNALS
) -> Iterator[None]:
    """While the block runs, call ``stop`` when a shutdown signal arrives,
    then the handler that was installed before (the server's, which starts
    its own shutdown).

    Only a Python-level handler can be chained, and only on the main thread
    (where signals are handled); otherwise nothing changes and work is
    refused when the app's shutdown starts, as before. The previous handlers
    are put back at the end.
    """
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    installed: dict[signal.Signals, tuple[Callable, object]] = {}
    for sig in signals:
        previous = signal.getsignal(sig)
        if not callable(previous):
            continue

        def handler(signum: int, frame: FrameType | None, _previous=previous) -> None:
            try:
                stop()
            except Exception:
                logger.exception("stopping new work on a shutdown signal failed")
            _previous(signum, frame)

        signal.signal(sig, handler)
        installed[sig] = (handler, previous)
    try:
        yield
    finally:
        for sig, (handler, previous) in installed.items():
            if signal.getsignal(sig) is handler:
                signal.signal(sig, previous)
