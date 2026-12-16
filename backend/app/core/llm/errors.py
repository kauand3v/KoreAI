"""Errors raised by the LLM provider layer.

``retryable`` tells the router whether trying another model can help:
outages, timeouts, rate limits and authentication problems are specific to
one provider, while an invalid request would fail everywhere.
"""

from __future__ import annotations

from .types import Usage


class LLMError(Exception):
    """Base class for every error raised by the LLM layer."""

    #: Tokens billed for answers that could not be used (empty answers before
    #: this error), so that callers count them in run usage; 0 when none.
    usage: Usage = Usage()


class ConfigurationError(LLMError):
    """Invalid model reference, unknown provider or missing credentials."""


class ProviderError(LLMError):
    retryable: bool = True

    def __init__(self, provider: str, message: str, *, status_code: int | None = None):
        self.provider = provider
        self.status_code = status_code
        super().__init__(f"[{provider}] {message}")


class ProviderUnavailableError(ProviderError):
    """Network failure, timeout or 5xx response."""


class RateLimitError(ProviderError):
    """HTTP 429 from the provider."""


class AuthenticationError(ProviderError):
    """HTTP 401/403: credentials are missing or rejected."""


class InvalidRequestError(ProviderError):
    """HTTP 4xx caused by the request itself; another model will not fix it."""

    retryable = False


class ProviderResponseError(ProviderError):
    """The provider answered, but the payload could not be understood."""


class AllModelsFailedError(LLMError):
    """Every model in the primary + fallback chain failed."""

    def __init__(self, errors: list[tuple[str, ProviderError]], usage: Usage | None = None):
        self.errors = errors
        if usage is not None:
            self.usage = usage
        detail = "; ".join(f"{model}: {err}" for model, err in errors)
        super().__init__(f"all models failed: {detail}")


_TRANSIENT = (ProviderUnavailableError, RateLimitError)


def is_transient(exc: BaseException) -> bool:
    """True when ``exc``, or an error it was raised from, means the model
    providers were only temporarily unable to answer: every model tried was
    unavailable or rate limited. Trying again later can then succeed, unlike
    for an invalid request, rejected credentials or an unusable answer."""
    seen: set[int] = set()
    error: BaseException | None = exc
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        if isinstance(error, AllModelsFailedError):
            return bool(error.errors) and all(isinstance(e, _TRANSIENT) for _, e in error.errors)
        if isinstance(error, ProviderError):
            return isinstance(error, _TRANSIENT)
        error = error.__cause__
    return False


def error_for_status(provider: str, status_code: int, body: str) -> ProviderError:
    """Map an HTTP error status to the matching ``ProviderError`` subclass."""
    message = f"HTTP {status_code}: {body[:500]}"
    if status_code in (401, 403):
        return AuthenticationError(provider, message, status_code=status_code)
    if status_code == 429:
        return RateLimitError(provider, message, status_code=status_code)
    if status_code >= 500:
        return ProviderUnavailableError(provider, message, status_code=status_code)
    return InvalidRequestError(provider, message, status_code=status_code)
