"""Adapter for the OpenAI Chat Completions API.

``base_url`` can point at any OpenAI-compatible server.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import httpx

from ..base import HTTPProvider
from ..embeddings import EmbeddingProvider, EmbeddingResponse, check_vectors
from ..errors import ConfigurationError, ProviderResponseError
from ..types import ChatRequest, ChatResponse, Usage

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
            "messages": [m.model_dump() for m in request.messages],
        }
        if request.temperature is not None:
            payload["temperature"] = request.temperature
        if request.max_tokens is not None:
            payload["max_completion_tokens"] = request.max_tokens

        data = await self._post_json("/chat/completions", payload)

        try:
            choice = data["choices"][0]
            content = choice["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise ProviderResponseError(self.name, "response has no choices[0].message") from exc
        if not isinstance(content, str):
            raise ProviderResponseError(self.name, "choices[0].message.content is not text")

        usage = data.get("usage") or {}
        return ChatResponse(
            content=content,
            provider=self.name,
            model=data.get("model") or model,
            usage=Usage(
                prompt_tokens=usage.get("prompt_tokens") or 0,
                completion_tokens=usage.get("completion_tokens") or 0,
            ),
            finish_reason=choice.get("finish_reason"),
        )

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
        usage = data.get("usage") or {}
        return EmbeddingResponse(
            vectors=check_vectors(self.name, vectors, len(texts)),
            provider=self.name,
            model=data.get("model") or model,
            usage=Usage(prompt_tokens=usage.get("prompt_tokens") or 0),
        )
