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
from ..types import ChatRequest, ChatResponse, Usage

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
            "messages": [m.model_dump() for m in request.messages],
            "stream": False,
        }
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
            provider=self.name,
            model=data.get("model") or model,
            usage=Usage(
                prompt_tokens=data.get("prompt_eval_count") or 0,
                completion_tokens=data.get("eval_count") or 0,
            ),
            finish_reason=data.get("done_reason"),
        )

    async def embed(self, texts: Sequence[str], model: str) -> EmbeddingResponse:
        # /api/embed takes a batch of inputs and returns one vector per input.
        data = await self._post_json("/api/embed", {"model": model, "input": list(texts)})
        return EmbeddingResponse(
            vectors=check_vectors(self.name, data.get("embeddings"), len(texts)),
            provider=self.name,
            model=data.get("model") or model,
            usage=Usage(prompt_tokens=data.get("prompt_eval_count") or 0),
        )
