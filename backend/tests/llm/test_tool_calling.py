"""Tool calling in the provider adapters (mocked HTTP, no network)."""

import asyncio

import httpx
import pytest

from app.core.llm import (
    ChatRequest,
    Message,
    OllamaProvider,
    OpenAIProvider,
    ProviderResponseError,
    ToolCall,
    ToolDefinition,
)

from .conftest import json_body, mock_client

SCHEMA = {"type": "object", "properties": {"q": {"type": "string"}}, "required": ["q"]}
TOOL = ToolDefinition(name="crm__find", description="Find contacts", parameters=SCHEMA)


def conversation() -> list[Message]:
    call = ToolCall(id="call_1", name="crm__find", arguments={"q": "acme"})
    return [
        Message(role="user", content="find acme"),
        Message(role="assistant", content="", tool_calls=[call]),
        Message(
            role="tool", content='{"status": "executed"}', tool_call_id="call_1", name="crm__find"
        ),
    ]


def test_openai_sends_tools_and_tool_messages_and_parses_calls():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json_body(request)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "call_2",
                                    "type": "function",
                                    "function": {"name": "crm__find", "arguments": '{"q": "x"}'},
                                }
                            ],
                        },
                        "finish_reason": "tool_calls",
                    }
                ]
            },
        )

    provider = OpenAIProvider("sk-test", client=mock_client(handler))
    response = asyncio.run(
        provider.chat(ChatRequest(messages=conversation(), tools=[TOOL]), "gpt-4o-mini")
    )

    body = seen["body"]
    assert body["tools"] == [
        {
            "type": "function",
            "function": {"name": "crm__find", "description": "Find contacts", "parameters": SCHEMA},
        }
    ]
    assert body["messages"][1] == {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {
                "id": "call_1",
                "type": "function",
                "function": {"name": "crm__find", "arguments": '{"q": "acme"}'},
            }
        ],
    }
    assert body["messages"][2] == {
        "role": "tool",
        "content": '{"status": "executed"}',
        "tool_call_id": "call_1",
    }
    assert response.content == ""
    assert response.tool_calls == [ToolCall(id="call_2", name="crm__find", arguments={"q": "x"})]


def test_openai_reports_arguments_that_are_not_an_object():
    def handler(request: httpx.Request) -> httpx.Response:
        call = {"id": "c", "type": "function", "function": {"name": "t", "arguments": "{oops"}}
        return httpx.Response(
            200, json={"choices": [{"message": {"content": None, "tool_calls": [call]}}]}
        )

    provider = OpenAIProvider("sk-test", client=mock_client(handler))
    request = ChatRequest(messages=[Message(role="user", content="x")], tools=[TOOL])
    (call,) = asyncio.run(provider.chat(request, "m")).tool_calls

    assert call.arguments == {}
    assert call.invalid_arguments == "{oops"


def test_openai_rejects_malformed_tool_calls():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"choices": [{"message": {"content": None, "tool_calls": [{"id": "c"}]}}]}
        )

    provider = OpenAIProvider("sk-test", client=mock_client(handler))
    with pytest.raises(ProviderResponseError, match="malformed tool call"):
        asyncio.run(provider.chat(ChatRequest(messages=[Message(role="user", content="x")]), "m"))


def test_requests_without_tools_are_unchanged():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json_body(request)
        return httpx.Response(200, json={"message": {"content": "hi"}})

    provider = OllamaProvider(client=mock_client(handler))
    asyncio.run(provider.chat(ChatRequest(messages=[Message(role="user", content="x")]), "m"))

    assert "tools" not in seen["body"]
    assert seen["body"]["messages"] == [{"role": "user", "content": "x"}]


def test_ollama_sends_tools_and_tool_messages_and_parses_calls():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json_body(request)
        return httpx.Response(
            200,
            json={
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{"function": {"name": "crm__find", "arguments": {"q": "y"}}}],
                },
                "done_reason": "stop",
            },
        )

    provider = OllamaProvider(client=mock_client(handler))
    response = asyncio.run(
        provider.chat(ChatRequest(messages=conversation(), tools=[TOOL]), "llama3.1")
    )

    body = seen["body"]
    assert body["tools"][0]["function"]["name"] == "crm__find"
    assert body["messages"][1] == {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            {"type": "function", "function": {"name": "crm__find", "arguments": {"q": "acme"}}}
        ],
    }
    assert body["messages"][2] == {
        "role": "tool",
        "content": '{"status": "executed"}',
        "tool_name": "crm__find",
    }
    (call,) = response.tool_calls
    assert call.name == "crm__find" and call.arguments == {"q": "y"}
    assert call.id.startswith("call_")  # Ollama gives no id: one is generated


def test_tool_call_from_wire_records_who_issued_the_id():
    assert ToolCall.from_wire("g-1", "t", {}, provider="google").issued_by == "google"
    made_up = ToolCall.from_wire(None, "t", {}, provider="google")
    assert made_up.id.startswith("call_") and made_up.issued_by is None
    assert ToolCall.from_wire("a", "t", {}).issued_by is None


def test_tool_call_from_wire_accepts_json_text_and_objects():
    assert ToolCall.from_wire("a", "t", '{"x": 1}').arguments == {"x": 1}
    assert ToolCall.from_wire("a", "t", {"x": 1}).arguments == {"x": 1}
    assert ToolCall.from_wire("a", "t", None).arguments == {}
    assert ToolCall.from_wire("a", "t", "[1, 2]").invalid_arguments == "[1, 2]"
    with pytest.raises(ValueError):
        ToolCall.from_wire("a", "", {})
