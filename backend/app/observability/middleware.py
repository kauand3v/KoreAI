"""HTTP middleware: request id, timing, request log and HTTP metrics.

Migrated from the prototype ``prototypes/kore-ai/proxy/middleware.py`` (it
used ``print``). For every HTTP request it:

- sets the request id (see :mod:`app.observability.context`) and returns it
  in ``X-Request-ID``;
- measures the duration and returns it in ``X-Process-Time-Ms``;
- logs method, path, status and duration (the path is escaped so a client
  cannot forge log lines);
- with metrics, counts the request by method, route template (not the raw
  path, which would make every id a new series) and status.

It is a plain ASGI middleware, so the request id reaches the endpoint and
everything it starts.
"""

from __future__ import annotations

import logging
import time

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .context import REQUEST_ID_HEADER, accept_request_id, reset_request_id, set_request_id

logger = logging.getLogger("koreai.http")

PROCESS_TIME_HEADER = "X-Process-Time-Ms"


def sanitize_for_log(value: str) -> str:
    """Escape non-printable characters (newlines, ANSI escapes) so a client
    cannot forge or hide log lines through the request path."""
    return "".join(
        char if char.isprintable() else char.encode("unicode_escape").decode("ascii")
        for char in value
    )


def _route_template(scope: Scope) -> str:
    route = scope.get("route")
    path = getattr(route, "path", None)
    return path if isinstance(path, str) else "unmatched"


class RequestContextMiddleware:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = dict(scope.get("headers") or [])
        request_id = accept_request_id(
            headers.get(REQUEST_ID_HEADER.lower().encode(), b"").decode("latin-1")
        )
        token = set_request_id(request_id)
        start = time.perf_counter()
        status_code = 500

        async def send_with_headers(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = message["status"]
                response_headers = MutableHeaders(scope=message)
                response_headers[REQUEST_ID_HEADER] = request_id
                response_headers[PROCESS_TIME_HEADER] = (
                    f"{(time.perf_counter() - start) * 1000:.2f}"
                )
            await send(message)

        try:
            await self.app(scope, receive, send_with_headers)
        finally:
            elapsed = time.perf_counter() - start
            logger.info(
                "%s %s -> %d (%.2f ms)",
                scope["method"],
                sanitize_for_log(scope["path"]),
                status_code,
                elapsed * 1000,
            )
            app = scope.get("app")
            metrics = getattr(getattr(app, "state", None), "metrics", None)
            if metrics is not None:
                metrics.http_request(scope["method"], _route_template(scope), status_code, elapsed)
            reset_request_id(token)
