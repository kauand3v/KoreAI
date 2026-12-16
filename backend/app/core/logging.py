"""Logging configuration for the backend process.

Every record carries the id of the HTTP request it belongs to
(``[req=...]``, ``-`` outside a request), and secrets are replaced with
``[REDACTED]`` before anything is written (see :mod:`app.security.secrets`).
"""

import logging

from app.observability.context import RequestIdFilter
from app.security.secrets import RedactingFilter

LOG_FORMAT = "%(asctime)s %(levelname)s [%(name)s] [req=%(request_id)s] %(message)s"


def _install_filters(handler: logging.Handler) -> None:
    for kind in (RequestIdFilter, RedactingFilter):
        if not any(isinstance(f, kind) for f in handler.filters):
            handler.addFilter(kind())


def configure_logging(level: str) -> None:
    """Configure root logging once; safe to call repeatedly."""
    logging.basicConfig(level=level, format=LOG_FORMAT)
    root = logging.getLogger()
    root.setLevel(level)
    for handler in root.handlers:
        _install_filters(handler)
