"""Adapter for a local or remote Ollama server (native ``/api/chat`` API).

Ported from the experimental Go proxy (``kore-ai/.../proxy/proxyconnector.go``),
which already mapped Ollama's native response to an OpenAI-style contract.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import httpx

from ..base import HTTPProvider
from ..embeddings import EmbeddingProvider, EmbeddingResponse, check_vectors
from ..errors import ProviderResponseError
from ..types import ChatRequest, ChatResponse, Message, ToolCall, Usage

DEFAULT_OLLAMA_URL = "http://localhost:11434"


class OllamaProvider(HTTPProvider, EmbeddingProvider):
    name = "ollama"

    def __init__(
        self,
        base_url: str = DEFAULT_OLLAMA_URL,
        *,
        timeout: float = 120.0,
        client: httpx.AsyncClient | None = None,
    ):
        super().__init__(base_url, timeout=timeout, client=client)

    async def chat(self, request: ChatRequest, model: str) -> ChatResponse:
        payload: dict[str, Any] = {
            "model": model,
            "messages": [_wire_message(m) for m in request.messages],
            "stream": False,
        }
        if request.tools:
            payload["tools"] = [
                {"type": "function", "function": tool.model_dump()} for tool in request.tools
            ]
        options: dict[str, Any] = {}
        if request.temperature is not None:
            options["temperature"] = request.temperature
        if request.max_tokens is not None:
            options["num_predict"] = request.max_tokens
        if options:
            payload["options"] = options

        data = await self._post_json("/api/chat", payload)

        message = data.get("message")
        if not isinstance(message, dict) or not isinstance(message.get("content"), str):
            raise ProviderResponseError(self.name, "response has no message content")

        return ChatResponse(
            content=message["content"],
            tool_calls=self._tool_calls(message),
            provider=self.name,
            model=data.get("model") or model,
            usage=Usage(
                prompt_tokens=data.get("prompt_eval_count") or 0,
                completion_tokens=data.get("eval_count") or 0,
            ),
            finish_reason=data.get("done_reason"),
        )

    def _tool_calls(self, message: dict[str, Any]) -> list[ToolCall]:
        raw = message.get("tool_calls") or []
        if not isinstance(raw, list):
            raise ProviderResponseError(self.name, "message.tool_calls is not a list")
        calls: list[ToolCall] = []
        for item in raw:
            try:
                function = item["function"]
                calls.append(
                    ToolCall.from_wire(item.get("id"), function["name"], function.get("arguments"))
                )
            except (KeyError, TypeError, AttributeError, ValueError) as exc:
                raise ProviderResponseError(self.name, "malformed tool call in response") from exc
        return calls

    async def embed(self, texts: Sequence[str], model: str) -> EmbeddingResponse:
        # /api/embed takes a batch of inputs and returns one vector per input.
        data = await self._post_json("/api/embed", {"model": model, "input": list(texts)})
        return EmbeddingResponse(
            vectors=check_vectors(self.name, data.get("embeddings"), len(texts)),
            provider=self.name,
            model=data.get("model") or model,
            usage=Usage(prompt_tokens=data.get("prompt_eval_count") or 0),
        )


def _wire_message(message: Message) -> dict[str, Any]:
    """A neutral message in Ollama's ``/api/chat`` format."""
    wire: dict[str, Any] = {"role": message.role, "content": message.content}
    if message.role == "assistant" and message.tool_calls:
        # Ollama takes the arguments as an object and matches results by tool name.
        wire["tool_calls"] = [
            {"type": "function", "function": {"name": call.name, "arguments": call.arguments}}
            for call in message.tool_calls
        ]
    if message.role == "tool" and message.name:
        wire["tool_name"] = message.name
    return wire
