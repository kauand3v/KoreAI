"""Anthropic Messages API adapter (mocked HTTP, no network)."""

import asyncio

import httpx
import pytest

from app.core.llm import (
    AnthropicProvider,
    AuthenticationError,
    ChatRequest,
    ConfigurationError,
    InvalidRequestError,
    Message,
    ProviderResponseError,
    ProviderUnavailableError,
    RateLimitError,
    ToolCall,
    ToolDefinition,
)

from .conftest import json_body, mock_client

SCHEMA = {"type": "object", "properties": {"q": {"type": "string"}}, "required": ["q"]}


def answer(content, **extra):
    return {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": "claude-test-1",
        "content": content,
        "stop_reason": "end_turn",
        "usage": {"input_tokens": 12, "output_tokens": 5},
        **extra,
    }


def provider(handler, **options) -> AnthropicProvider:
    return AnthropicProvider("sk-ant-test", client=mock_client(handler), **options)


def test_requires_an_api_key():
    with pytest.raises(ConfigurationError, match="ANTHROPIC_API_KEY"):
        AnthropicProvider("")


def test_sends_headers_system_and_default_max_tokens():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["headers"] = request.headers
        seen["body"] = json_body(request)
        return httpx.Response(200, json=answer([{"type": "text", "text": "pong"}]))

    request = ChatRequest(
        messages=[
            Message(role="system", content="Be brief."),
            Message(role="system", content="Answer in English."),
            Message(role="user", content="ping"),
        ],
        temperature=1.5,
    )
    response = asyncio.run(provider(handler, default_max_tokens=321).chat(request, "claude-x"))

    assert seen["url"] == "https://api.anthropic.com/v1/messages"
    assert seen["headers"]["x-api-key"] == "sk-ant-test"
    assert seen["headers"]["anthropic-version"] == "2023-06-01"
    body = seen["body"]
    assert body["model"] == "claude-x"
    assert body["system"] == "Be brief.\n\nAnswer in English."
    assert body["messages"] == [{"role": "user", "content": "ping"}]
    assert body["max_tokens"] == 321
    assert body["temperature"] == 1.0  # the API accepts 0..1
    assert "tools" not in body
    assert response.content == "pong"
    assert response.provider == "anthropic"
    assert response.model == "claude-test-1"
    assert response.usage.prompt_tokens == 12
    assert response.usage.completion_tokens == 5
    assert response.finish_reason == "end_turn"


def test_request_max_tokens_wins_over_the_default():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json_body(request)
        return httpx.Response(200, json=answer([{"type": "text", "text": "ok"}]))

    request = ChatRequest(messages=[Message(role="user", content="x")], max_tokens=50)
    asyncio.run(provider(handler).chat(request, "m"))
    assert seen["body"]["max_tokens"] == 50
    assert "system" not in seen["body"]


def test_tools_tool_use_and_tool_results():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json_body(request)
        return httpx.Response(
            200,
            json=answer(
                [
                    {"type": "text", "text": "Looking it up."},
                    {"type": "tool_use", "id": "toolu_2", "name": "crm__find", "input": {"q": "x"}},
                ],
                stop_reason="tool_use",
            ),
        )

    calls = [
        ToolCall(id="toolu_a", name="crm__find", arguments={"q": "acme"}),
        ToolCall(id="toolu_b", name="crm__find", arguments={"q": "beta"}),
    ]
    request = ChatRequest(
        messages=[
            Message(role="user", content="find acme and beta"),
            Message(role="assistant", content="", tool_calls=calls),
            Message(role="tool", content="acme: 1", tool_call_id="toolu_a", name="crm__find"),
            Message(role="tool", content="beta: 2", tool_call_id="toolu_b", name="crm__find"),
        ],
        tools=[ToolDefinition(name="crm__find", description="Find contacts", parameters=SCHEMA)],
    )
    response = asyncio.run(provider(handler).chat(request, "m"))

    body = seen["body"]
    assert body["tools"] == [
        {"name": "crm__find", "description": "Find contacts", "input_schema": SCHEMA}
    ]
    assert body["messages"][1] == {
        "role": "assistant",
        "content": [  # no empty text block
            {"type": "tool_use", "id": "toolu_a", "name": "crm__find", "input": {"q": "acme"}},
            {"type": "tool_use", "id": "toolu_b", "name": "crm__find", "input": {"q": "beta"}},
        ],
    }
    # Both results go in one user turn, in order.
    assert body["messages"][2] == {
        "role": "user",
        "content": [
            {"type": "tool_result", "tool_use_id": "toolu_a", "content": "acme: 1"},
            {"type": "tool_result", "tool_use_id": "toolu_b", "content": "beta: 2"},
        ],
    }
    assert len(body["messages"]) == 3
    assert response.content == "Looking it up."
    assert response.tool_calls == [ToolCall(id="toolu_2", name="crm__find", arguments={"q": "x"})]
    assert response.finish_reason == "tool_use"


def test_assistant_text_is_kept_with_tool_calls():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json_body(request)
        return httpx.Response(200, json=answer([{"type": "text", "text": "done"}]))

    call = ToolCall(id="t1", name="a", arguments={})
    request = ChatRequest(
        messages=[
            Message(role="user", content="go"),
            Message(role="assistant", content="Calling a.", tool_calls=[call]),
            Message(role="tool", content="ok", tool_call_id="t1", name="a"),
        ]
    )
    asyncio.run(provider(handler).chat(request, "m"))
    assert seen["body"]["messages"][1]["content"][0] == {"type": "text", "text": "Calling a."}


def test_other_block_types_are_ignored():
    def handler(request: httpx.Request) -> httpx.Response:
        blocks = [
            {"type": "thinking", "thinking": "...", "signature": "s"},
            {"type": "text", "text": "A"},
        ]
        return httpx.Response(200, json=answer(blocks))

    request = ChatRequest(messages=[Message(role="user", content="q")])
    response = asyncio.run(provider(handler).chat(request, "m"))
    assert response.content == "A"


@pytest.mark.parametrize(
    ("status", "error"),
    [
        (400, InvalidRequestError),
        (401, AuthenticationError),
        (429, RateLimitError),
        (529, ProviderUnavailableError),  # overloaded
    ],
)
def test_http_errors_map_to_provider_errors(status, error):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json={"type": "error", "error": {"message": "nope"}})

    with pytest.raises(error):
        asyncio.run(
            provider(handler).chat(ChatRequest(messages=[Message(role="user", content="q")]), "m")
        )


@pytest.mark.parametrize(
    "payload",
    [
        {"content": "not a list"},
        {"content": [{"type": "text"}]},
        {"content": [{"type": "tool_use", "id": "t"}]},
        {"content": ["text"]},
        # Usage that is not an object: an unusable answer, so the router falls back.
        {"content": [{"type": "text", "text": "hi"}], "usage": [12, 5]},
        {"content": [{"type": "text", "text": "hi"}], "usage": "12"},
        {"content": [{"type": "text", "text": "hi"}], "usage": {"input_tokens": "12"}},
        {"content": [{"type": "text", "text": "hi"}], "usage": {"output_tokens": -1}},
    ],
)
def test_malformed_answers_are_response_errors(payload):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    with pytest.raises(ProviderResponseError):
        asyncio.run(
            provider(handler).chat(ChatRequest(messages=[Message(role="user", content="q")]), "m")
        )


def test_a_request_with_only_system_messages_is_invalid():
    def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover - not called
        raise AssertionError("no request expected")

    request = ChatRequest(messages=[Message(role="system", content="s")])
    with pytest.raises(InvalidRequestError):
        asyncio.run(provider(handler).chat(request, "m"))


@pytest.mark.parametrize(
    ("content", "details"),
    [
        ([], {"type": "refusal", "category": "cyber", "explanation": "declined"}),
        # Partial text before the refusal is not an answer either.
        ([{"type": "text", "text": "Hello.."}], {"type": "refusal", "category": None}),
    ],
)
def test_a_refusal_is_an_invalid_request(request_, content, details):
    # Final for this request: no fallback, and the circuit breaker does not
    # count it (the same rule as Gemini's refusals).
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json=answer(content, stop_reason="refusal", stop_details=details)
        )

    with pytest.raises(InvalidRequestError, match="refused") as caught:
        asyncio.run(provider(handler).chat(request_, "claude-test"))
    assert not caught.value.retryable
    assert str(details["category"]) in str(caught.value)
    assert caught.value.usage.total_tokens == 17  # billed: counted by the router
