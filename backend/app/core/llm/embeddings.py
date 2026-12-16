"""Text embeddings, the model side of document retrieval (Phase 3).

:class:`EmbeddingProvider` is the interface an adapter implements to turn
texts into vectors; the Ollama and OpenAI adapters implement it next to
``chat``. :class:`Embedder` binds one provider and one model and batches
requests.

There is deliberately no fallback between embedding models: vectors from
different models live in different spaces, so mixing them in one index
would make search results meaningless. If the embedding model fails, the
operation fails.
"""

from __future__ import annotations

import logging
import math
from abc import ABC, abstractmethod
from collections.abc import Sequence

from pydantic import BaseModel, Field

from .errors import ConfigurationError, ProviderResponseError
from .router import ProviderRegistry, UsageRecorder
from .types import ModelRef, Usage

logger = logging.getLogger(__name__)


class EmbeddingResponse(BaseModel):
    vectors: list[list[float]]
    provider: str
    model: str
    usage: Usage = Field(default_factory=Usage)


class EmbeddingProvider(ABC):
    """A backend able to embed texts with one or more models."""

    name: str

    @abstractmethod
    async def embed(self, texts: Sequence[str], model: str) -> EmbeddingResponse:
        """Return one vector per text, in the same order."""


def check_vectors(provider: str, vectors: object, expected: int) -> list[list[float]]:
    """Validate an adapter's parsed vectors: count, numbers, finite values."""
    if not isinstance(vectors, list) or len(vectors) != expected:
        raise ProviderResponseError(provider, f"expected {expected} embeddings")
    checked: list[list[float]] = []
    for vector in vectors:
        if not isinstance(vector, list) or not vector:
            raise ProviderResponseError(provider, "embedding is not a list of numbers")
        if not all(isinstance(x, int | float) and not isinstance(x, bool) for x in vector):
            raise ProviderResponseError(provider, "embedding is not a list of numbers")
        values = [float(x) for x in vector]
        if not all(math.isfinite(x) for x in values):
            raise ProviderResponseError(provider, "embedding has non-finite values")
        checked.append(values)
    return checked


class EmbeddingResult(BaseModel):
    vectors: list[list[float]]
    usage: Usage = Field(default_factory=Usage)

    @property
    def dimension(self) -> int:
        return len(self.vectors[0]) if self.vectors else 0


class Embedder:
    """Embeds texts with one model, in batches of ``batch_size``."""

    def __init__(
        self,
        provider: EmbeddingProvider,
        model: str,
        *,
        batch_size: int = 32,
        usage: UsageRecorder | None = None,
    ):
        if batch_size < 1:
            raise ValueError("batch_size must be at least 1")
        self._provider = provider
        self._model = model
        self._batch_size = batch_size
        #: Records each batch's tokens for cost tracking (set by the app).
        self.usage = usage

    @property
    def model_ref(self) -> str:
        """The model as ``<provider>/<model>``, stored with every vector."""
        return f"{self._provider.name}/{self._model}"

    async def embed(self, texts: Sequence[str]) -> EmbeddingResult:
        vectors: list[list[float]] = []
        prompt_tokens = 0
        for start in range(0, len(texts), self._batch_size):
            batch = list(texts[start : start + self._batch_size])
            response = await self._provider.embed(batch, self._model)
            vectors.extend(check_vectors(self._provider.name, response.vectors, len(batch)))
            prompt_tokens += response.usage.prompt_tokens
            self._record(response.usage.prompt_tokens)
        if len({len(v) for v in vectors}) > 1:
            raise ProviderResponseError(self._provider.name, "embeddings have different sizes")
        return EmbeddingResult(vectors=vectors, usage=Usage(prompt_tokens=prompt_tokens))

    def _record(self, prompt_tokens: int) -> None:
        if self.usage is None:
            return
        try:
            self.usage.record(
                "embedding", self._provider.name, self._model, prompt_tokens=prompt_tokens
            )
        except Exception:
            logger.exception("usage recording failed")

    async def embed_query(self, text: str) -> list[float]:
        return (await self.embed([text])).vectors[0]


def build_embedder(
    registry: ProviderRegistry,
    model: ModelRef | str,
    *,
    batch_size: int = 32,
    usage: UsageRecorder | None = None,
) -> Embedder:
    """An embedder on a registered provider. Fails at startup if it cannot embed."""
    ref = model if isinstance(model, ModelRef) else ModelRef.parse(model)
    provider = registry.get(ref.provider)
    if not isinstance(provider, EmbeddingProvider):
        raise ConfigurationError(f"provider {ref.provider!r} does not support embeddings")
    return Embedder(provider, ref.model, batch_size=batch_size, usage=usage)
