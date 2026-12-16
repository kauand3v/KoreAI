import asyncio

import httpx
import pytest

from app.core.llm import (
    AuthenticationError,
    ChatRequest,
    ConfigurationError,
    InvalidRequestError,
    Message,
    OpenAIProvider,
    ProviderResponseError,
    ProviderUnavailableError,
    RateLimitError,
)

from .conftest import json_body, mock_client


def test_chat_translates_request_and_response():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers["authorization"]
        seen["body"] = json_body(request)
        return httpx.Response(
            200,
            json={
                "model": "gpt-4o-mini-2024-07-18",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "pong"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 9, "completion_tokens": 1, "total_tokens": 10},
            },
        )

    provider = OpenAIProvider("sk-test", client=mock_client(handler))
    request = ChatRequest(
        messages=[Message(role="user", content="ping")], temperature=0, max_tokens=10
    )
    response = asyncio.run(provider.chat(request, "gpt-4o-mini"))

    assert seen["url"] == "https://api.openai.com/v1/chat/completions"
    assert seen["auth"] == "Bearer sk-test"
    assert seen["body"] == {
        "model": "gpt-4o-mini",
        "messages": [{"role": "user", "content": "ping"}],
        "temperature": 0,
        "max_completion_tokens": 10,
    }
    assert response.content == "pong"
    assert response.model == "gpt-4o-mini-2024-07-18"
    assert response.usage.total_tokens == 10


def test_requires_api_key():
    with pytest.raises(ConfigurationError):
        OpenAIProvider("")


@pytest.mark.parametrize(
    ("status", "error", "retryable"),
    [
        (401, AuthenticationError, True),
        (429, RateLimitError, True),
        (503, ProviderUnavailableError, True),
        (400, InvalidRequestError, False),
    ],
)
def test_http_errors_are_mapped(request_, status, error, retryable):
    provider = OpenAIProvider(
        "sk-test", client=mock_client(lambda r: httpx.Response(status, json={"error": "x"}))
    )
    with pytest.raises(error) as info:
        asyncio.run(provider.chat(request_, "gpt-4o-mini"))
    assert info.value.status_code == status
    assert info.value.retryable is retryable


def test_timeout_is_unavailable(request_):
    def handler(request):
        raise httpx.ReadTimeout("slow")

    with pytest.raises(ProviderUnavailableError):
        asyncio.run(OpenAIProvider("sk-test", client=mock_client(handler)).chat(request_, "m"))


def test_non_json_response(request_):
    provider = OpenAIProvider(
        "sk-test", client=mock_client(lambda r: httpx.Response(200, text="<html>"))
    )
    with pytest.raises(ProviderResponseError):
        asyncio.run(provider.chat(request_, "m"))


def test_empty_choices(request_):
    provider = OpenAIProvider(
        "sk-test", client=mock_client(lambda r: httpx.Response(200, json={"choices": []}))
    )
    with pytest.raises(ProviderResponseError):
        asyncio.run(provider.chat(request_, "m"))


@pytest.mark.parametrize("content", [None, "", "partial"])
def test_content_withheld_by_the_filter_is_an_invalid_request(request_, content):
    # Final for this request, like the other providers' refusals: no fallback,
    # not counted by the circuit breaker.
    body = {
        "choices": [
            {
                "message": {"role": "assistant", "content": content},
                "finish_reason": "content_filter",
            }
        ]
    }
    provider = OpenAIProvider(
        "sk-test", client=mock_client(lambda r: httpx.Response(200, json=body))
    )
    with pytest.raises(InvalidRequestError, match="content_filter") as caught:
        asyncio.run(provider.chat(request_, "m"))
    assert not caught.value.retryable


def test_an_explicit_refusal_is_an_invalid_request(request_):
    body = {
        "choices": [
            {
                "message": {"role": "assistant", "content": None, "refusal": "I can't help."},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 8, "completion_tokens": 4},
    }
    provider = OpenAIProvider(
        "sk-test", client=mock_client(lambda r: httpx.Response(200, json=body))
    )
    with pytest.raises(InvalidRequestError, match="refused") as caught:
        asyncio.run(provider.chat(request_, "m"))
    assert not caught.value.retryable
    assert caught.value.usage.total_tokens == 12


@pytest.mark.parametrize("count", ["12", 1.5, -3, True])
def test_a_token_count_that_is_not_a_count_is_a_response_error(request_, count):
    body = {
        "choices": [{"message": {"role": "assistant", "content": "hi"}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": count},
    }
    provider = OpenAIProvider(
        "sk-test", client=mock_client(lambda r: httpx.Response(200, json=body))
    )
    with pytest.raises(ProviderResponseError, match="token count"):
        asyncio.run(provider.chat(request_, "m"))


def test_usage_that_is_not_an_object_is_a_response_error(request_):
    # An unusable answer: the router falls back instead of failing on it.
    body = {
        "choices": [{"message": {"role": "assistant", "content": "hi"}, "finish_reason": "stop"}],
        "usage": ["12", "5"],
    }
    provider = OpenAIProvider(
        "sk-test", client=mock_client(lambda r: httpx.Response(200, json=body))
    )
    with pytest.raises(ProviderResponseError, match="usage is not an object"):
        asyncio.run(provider.chat(request_, "m"))
