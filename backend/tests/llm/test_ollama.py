import asyncio

import httpx
import pytest

from app.core.llm import (
    ChatRequest,
    Message,
    OllamaProvider,
    ProviderResponseError,
    ProviderUnavailableError,
)

from .conftest import json_body, mock_client


def test_chat_translates_request_and_response():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["body"] = json_body(request)
        return httpx.Response(
            200,
            json={
                "model": "llama3.1",
                "message": {"role": "assistant", "content": "pong"},
                "done": True,
                "done_reason": "stop",
                "prompt_eval_count": 5,
                "eval_count": 2,
            },
        )

    provider = OllamaProvider("http://ollama:11434/", client=mock_client(handler))
    request = ChatRequest(
        messages=[Message(role="system", content="be brief"), Message(role="user", content="ping")],
        temperature=0.2,
        max_tokens=50,
    )
    response = asyncio.run(provider.chat(request, "llama3.1"))

    assert seen["url"] == "http://ollama:11434/api/chat"
    assert seen["body"] == {
        "model": "llama3.1",
        "messages": [
            {"role": "system", "content": "be brief"},
            {"role": "user", "content": "ping"},
        ],
        "stream": False,
        "options": {"temperature": 0.2, "num_predict": 50},
    }
    assert response.content == "pong"
    assert response.provider == "ollama"
    assert response.usage.total_tokens == 7
    assert response.finish_reason == "stop"


def test_omits_options_when_not_set(request_):
    def handler(request):
        assert "options" not in json_body(request)
        return httpx.Response(200, json={"message": {"role": "assistant", "content": "ok"}})

    response = asyncio.run(OllamaProvider(client=mock_client(handler)).chat(request_, "m"))
    assert response.model == "m"
    assert response.usage.total_tokens == 0


def test_connection_error_is_unavailable(request_):
    def handler(request):
        raise httpx.ConnectError("connection refused")

    with pytest.raises(ProviderUnavailableError):
        asyncio.run(OllamaProvider(client=mock_client(handler)).chat(request_, "m"))


def test_malformed_response(request_):
    provider = OllamaProvider(
        client=mock_client(lambda r: httpx.Response(200, json={"done": True}))
    )
    with pytest.raises(ProviderResponseError):
        asyncio.run(provider.chat(request_, "m"))
