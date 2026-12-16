"""Adapter for the OpenAI Chat Completions API.

``base_url`` can point at any OpenAI-compatible server.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

import httpx

from ..base import HTTPProvider, refusal, token_count, usage_object
from ..embeddings import EmbeddingProvider, EmbeddingResponse, check_vectors
from ..errors import ConfigurationError, ProviderResponseError
from ..types import ChatRequest, ChatResponse, Message, ToolCall, Usage

DEFAULT_OPENAI_URL = "https://api.openai.com/v1"


class OpenAIProvider(HTTPProvider, EmbeddingProvider):
    name = "openai"

    def __init__(
        self,
        api_key: str,
        base_url: str = DEFAULT_OPENAI_URL,
        *,
        timeout: float = 60.0,
        client: httpx.AsyncClient | None = None,
    ):
        if not api_key:
            raise ConfigurationError("OpenAIProvider requires an API key (OPENAI_API_KEY)")
        super().__init__(
            base_url,
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=timeout,
            client=client,
        )

    async def chat(self, request: ChatRequest, model: str) -> ChatResponse:
        payload: dict[str, Any] = {
            "model": model,
            "messages": [_wire_message(m) for m in request.messages],
        }
        if request.temperature is not None:
            payload["temperature"] = request.temperature
        if request.max_tokens is not None:
            payload["max_completion_tokens"] = request.max_tokens
        if request.tools:
            payload["tools"] = [
                {"type": "function", "function": tool.model_dump()} for tool in request.tools
            ]

        data = await self._post_json("/chat/completions", payload)

        counts = usage_object(self.name, data.get("usage"))
        usage = Usage(
            prompt_tokens=token_count(self.name, counts.get("prompt_tokens")),
            completion_tokens=token_count(self.name, counts.get("completion_tokens")),
        )
        try:
            choice = data["choices"][0]
            message = choice["message"]
            content = message["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise ProviderResponseError(self.name, "response has no choices[0].message") from exc
        # An explicit refusal (with a null content), or content withheld by
        # the provider's filter: final for this request, like the other
        # providers' refusals.
        if message.get("refusal"):
            raise refusal(self.name, "request refused by the model", usage)
        if choice.get("finish_reason") == "content_filter":
            raise refusal(self.name, "answer withheld (finish reason content_filter)", usage)
        tool_calls = self._tool_calls(message)
        # The content is null when the model only calls tools.
        if content is None and tool_calls:
            content = ""
        if not isinstance(content, str):
            raise ProviderResponseError(self.name, "choices[0].message.content is not text")

        return ChatResponse(
            content=content,
            tool_calls=tool_calls,
            provider=self.name,
            model=data.get("model") or model,
            usage=usage,
            finish_reason=choice.get("finish_reason"),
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
        data = await self._post_json("/embeddings", {"model": model, "input": list(texts)})
        items = data.get("data")
        if not isinstance(items, list) or not all(isinstance(i, dict) for i in items):
            raise ProviderResponseError(self.name, "response has no data list")
        try:
            # Each item carries its input position; do not rely on list order.
            vectors = [i["embedding"] for i in sorted(items, key=lambda i: i["index"])]
        except (KeyError, TypeError) as exc:
            raise ProviderResponseError(self.name, "data items need index and embedding") from exc
        counts = usage_object(self.name, data.get("usage"))
        return EmbeddingResponse(
            vectors=check_vectors(self.name, vectors, len(texts)),
            provider=self.name,
            model=data.get("model") or model,
            usage=Usage(prompt_tokens=token_count(self.name, counts.get("prompt_tokens"))),
        )


def _wire_message(message: Message) -> dict[str, Any]:
    """A neutral message in Chat Completions format."""
    wire: dict[str, Any] = {"role": message.role, "content": message.content}
    if message.role == "assistant" and message.tool_calls:
        wire["content"] = message.content or None
        wire["tool_calls"] = [
            {
                "id": call.id,
                "type": "function",
                # Arguments the model got wrong are replayed as an empty object:
                # the tool message that follows explains the problem.
                "function": {"name": call.name, "arguments": json.dumps(call.arguments)},
            }
            for call in message.tool_calls
        ]
    if message.role == "tool":
        wire["tool_call_id"] = message.tool_call_id
    return wire
