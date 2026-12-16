"""HTTP request timing middleware.

Migrated from the prototype ``prototypes/kore-ai/proxy/middleware.py``: it used ``print``;
this version uses the logging module and exposes the duration as a header so
clients and tests can observe it.
"""

import logging
import time

from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import Response

logger = logging.getLogger("koreai.http")

PROCESS_TIME_HEADER = "X-Process-Time-Ms"


def sanitize_for_log(value: str) -> str:
    """Escape non-printable characters (newlines, ANSI escapes) so a client
    cannot forge or hide log lines through the request path."""
    return "".join(
        char if char.isprintable() else char.encode("unicode_escape").decode("ascii")
        for char in value
    )


class RequestTimingMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        start = time.perf_counter()
        response = await call_next(request)
        elapsed_ms = (time.perf_counter() - start) * 1000
        response.headers[PROCESS_TIME_HEADER] = f"{elapsed_ms:.2f}"
        logger.info(
            "%s %s -> %d (%.2f ms)",
            request.method,
            sanitize_for_log(request.scope["path"]),
            response.status_code,
            elapsed_ms,
        )
        return response
