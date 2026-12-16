"""Which provider failures are transient (worth trying again later)."""

import pytest

from app.core.llm import (
    AllModelsFailedError,
    AuthenticationError,
    ConfigurationError,
    InvalidRequestError,
    ProviderResponseError,
    ProviderUnavailableError,
    RateLimitError,
    is_transient,
)

DOWN = ProviderUnavailableError("p", "HTTP 503")
LIMITED = RateLimitError("p", "HTTP 429")


def wrapped(cause: BaseException) -> Exception:
    """An error raised ``from`` ``cause``, as agents do."""
    try:
        raise RuntimeError("LLM call failed") from cause
    except RuntimeError as exc:
        return exc


@pytest.mark.parametrize(
    "error",
    [
        DOWN,
        LIMITED,
        AllModelsFailedError([("p/a", DOWN), ("p/b", LIMITED)]),
        wrapped(AllModelsFailedError([("p/a", DOWN)])),
        wrapped(wrapped(LIMITED)),
    ],
)
def test_outages_and_rate_limits_are_transient(error):
    assert is_transient(error)


@pytest.mark.parametrize(
    "error",
    [
        InvalidRequestError("p", "HTTP 400"),
        AuthenticationError("p", "HTTP 401"),
        ProviderResponseError("p", "bad JSON"),
        ConfigurationError("unknown provider"),
        AllModelsFailedError([]),
        AllModelsFailedError([("p/a", DOWN), ("p/b", AuthenticationError("p", "HTTP 401"))]),
        wrapped(InvalidRequestError("p", "HTTP 400")),
        RuntimeError("not from a provider"),
    ],
)
def test_other_errors_are_not(error):
    assert not is_transient(error)
