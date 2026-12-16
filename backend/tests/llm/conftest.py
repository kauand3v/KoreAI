"""Shared helpers for LLM tests. No test here makes a real network call."""

from __future__ import annotations

import json
from collections.abc import Callable

import httpx
import pytest

from app.core.llm import ChatRequest, ChatResponse, LLMProvider, Message, ProviderError


@pytest.fixture
def request_() -> ChatRequest:
    return ChatRequest(messages=[Message(role="user", content="ping")])


def mock_client(handler: Callable[[httpx.Request], httpx.Response]) -> httpx.AsyncClient:
    """An httpx client whose requests are answered by ``handler``, offline."""
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def json_body(request: httpx.Request) -> dict:
    return json.loads(request.content)


class FakeProvider(LLMProvider):
    """Provider that returns canned answers or raises queued errors."""

    def __init__(self, name: str, error: ProviderError | None = None):
        self.name = name
        self.error = error
        self.calls: list[str] = []
        self.closed = False

    async def chat(self, request: ChatRequest, model: str) -> ChatResponse:
        self.calls.append(model)
        if self.error is not None:
            raise self.error
        return ChatResponse(content=f"{self.name}:{model}", provider=self.name, model=model)

    async def aclose(self) -> None:
        self.closed = True
