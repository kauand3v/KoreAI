"""Secret management: where secrets come from, and keeping them out of logs.

Sources. Every secret the backend reads (``RUNS_API_KEY``, ``METRICS_TOKEN``,
``OPENAI_API_KEY``, ``QDRANT_API_KEY``, ``SLACK_BOT_TOKEN``,
``SLACK_SIGNING_SECRET`` and the credentials of REST connectors) can be given
either as an environment variable or as a file named by ``<NAME>_FILE``, for
example ``OPENAI_API_KEY_FILE=/run/secrets/openai_api_key`` with Docker or
Kubernetes secrets. A file keeps the secret out of the process environment,
``docker inspect`` and the compose file. Setting both is an error, so it is
always clear which value is used.

Logs. Every secret read through :func:`read_secret` is remembered (in
process memory only), and :class:`RedactingFilter`, installed on the log
handlers by :func:`app.core.logging.configure_logging`, replaces those values
and anything shaped like a well-known credential (:data:`SECRET_PATTERNS`)
with ``[REDACTED]`` before a record is written.
"""

from __future__ import annotations

import logging
import os
import re
import threading
from collections.abc import Mapping
from pathlib import Path

#: Suffix of the variable that names a file holding the secret.
FILE_SUFFIX = "_FILE"
#: Largest secret file read. Secrets are short; a large file is a mistake.
MAX_SECRET_FILE_BYTES = 64 * 1024
#: Shortest value remembered for redaction (shorter values would mangle logs).
MIN_REDACTED_LENGTH = 8
REDACTED = "[REDACTED]"

# Credential formats with a distinctive shape, so false positives are rare.
# Used by the Guardian (to block outputs and tool data) and by log redaction.
SECRET_PATTERNS: dict[str, re.Pattern[str]] = {
    "private key": re.compile(r"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----"),
    "AWS access key": re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    "GitHub token": re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{60,})\b"),
    "OpenAI API key": re.compile(r"\bsk-(?!ant-)(?:proj-|svcacct-)?[A-Za-z0-9_-]{32,}\b"),
    "Anthropic API key": re.compile(r"\bsk-ant-[A-Za-z0-9_-]{32,}\b"),
    "Slack token": re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}\b"),
    "Google API key": re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"),
    "KoreAI API key": re.compile(r"\bkai_[0-9a-f]{12}_[A-Za-z0-9_-]{32,}\b"),
}


class SecretError(ValueError):
    """A secret is configured twice, or its file cannot be used."""


_known: set[str] = set()
_known_lock = threading.Lock()


def remember(value: str | None) -> None:
    """Remember ``value`` so log records never show it."""
    if value and len(value) >= MIN_REDACTED_LENGTH:
        with _known_lock:
            _known.add(value)


def forget_all() -> None:
    """Forget every remembered value (for tests)."""
    with _known_lock:
        _known.clear()


def redact(text: str) -> str:
    """``text`` with remembered secrets and credential-shaped strings replaced."""
    with _known_lock:
        values = sorted(_known, key=len, reverse=True)
    for value in values:
        if value in text:
            text = text.replace(value, REDACTED)
    for pattern in SECRET_PATTERNS.values():
        text = pattern.sub(REDACTED, text)
    return text


def read_secret_file(path: str, *, name: str) -> str:
    """The content of the secret file ``path`` (surrounding whitespace removed)."""
    file = Path(path)
    try:
        if file.stat().st_size > MAX_SECRET_FILE_BYTES:
            raise SecretError(f"{name}{FILE_SUFFIX}: {path} is larger than a secret should be")
        value = file.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        raise SecretError(f"{name}{FILE_SUFFIX}: {path} does not exist") from None
    except (OSError, UnicodeDecodeError) as exc:
        raise SecretError(
            f"{name}{FILE_SUFFIX}: cannot read {path} ({type(exc).__name__})"
        ) from None
    if not value:
        raise SecretError(f"{name}{FILE_SUFFIX}: {path} is empty")
    return value


def read_secret(name: str, env: Mapping[str, str] | None = None) -> str | None:
    """The secret ``name`` from the environment or from the file in ``<name>_FILE``.

    Returns ``None`` when neither is set (empty values count as unset). Raises
    :class:`SecretError` when both are set or the file is unusable. The value
    is remembered for log redaction.
    """
    env = os.environ if env is None else env
    value = env.get(name, "").strip()
    path = env.get(name + FILE_SUFFIX, "").strip()
    if value and path:
        raise SecretError(f"set {name} or {name}{FILE_SUFFIX}, not both")
    if path:
        value = read_secret_file(path, name=name)
    remember(value or None)
    return value or None


class RedactingFilter(logging.Filter):
    """Replaces secrets in log records (message, arguments and exception text)."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # a broken record is still logged, unformatted
            return True
        cleaned = redact(message)
        if cleaned != message:
            record.msg, record.args = cleaned, None
        if record.exc_info and not record.exc_text:
            record.exc_text = logging.Formatter().formatException(record.exc_info)
        if record.exc_text:
            record.exc_text = redact(record.exc_text)
        return True
