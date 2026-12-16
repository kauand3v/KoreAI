"""Text embeddings, the model side of document retrieval (Phase 3).

:class:`EmbeddingProvider` is the interface an adapter implements to turn
texts into vectors; the Ollama and OpenAI adapters implement it next to
``chat``. :class:`Embedder` binds one provider and one model and batches
requests.

There is deliberately no fallback between embedding models: vectors from
different models live in different spaces, so mixing them in one index
would make search results meaningless. If the embedding model fails, the
operation fails.

With a ``cache`` (Phase 6, :mod:`app.core.cache`), vectors are reused for a
text the same tenant already embedded with the same model: only the texts
not in the cache are sent to the provider (and counted as usage).
"""

from __future__ import annotations

import logging
import math
from abc import ABC, abstractmethod
from collections.abc import Sequence

from pydantic import BaseModel, Field

from app.core.cache import Cache, cache_key
from app.observability.usage import current_scope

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
        cache: Cache | None = None,
    ):
        if batch_size < 1:
            raise ValueError("batch_size must be at least 1")
        self._provider = provider
        self._model = model
        self._batch_size = batch_size
        #: Records each batch's tokens for cost tracking (set by the app).
        self.usage = usage
        #: Reuses vectors already computed for the tenant (set by the app).
        self.cache = cache

    @property
    def model_ref(self) -> str:
        """The model as ``<provider>/<model>``, stored with every vector."""
        return f"{self._provider.name}/{self._model}"

    async def embed(self, texts: Sequence[str]) -> EmbeddingResult:
        found: list[list[float] | None] = [None] * len(texts)
        keys: list[str] = []
        if self.cache is not None and texts:
            tenant = current_scope().tenant_id
            keys = [cache_key("embedding", 1, tenant, self.model_ref, t) for t in texts]
            for index, value in enumerate(await self.cache.get_many(keys)):
                found[index] = _cached_vector(value)
        missing = [i for i, vector in enumerate(found) if vector is None]
        prompt_tokens = 0
        fresh: dict[str, list[float]] = {}
        for start in range(0, len(missing), self._batch_size):
            indexes = missing[start : start + self._batch_size]
            batch = [texts[i] for i in indexes]
            response = await self._provider.embed(batch, self._model)
            vectors = check_vectors(self._provider.name, response.vectors, len(batch))
            for index, vector in zip(indexes, vectors, strict=True):
                found[index] = vector
                if keys:
                    fresh[keys[index]] = vector
            prompt_tokens += response.usage.prompt_tokens
            self._record(response.usage.prompt_tokens)
        result = [vector for vector in found if vector is not None]
        if len({len(v) for v in result}) > 1:
            raise ProviderResponseError(self._provider.name, "embeddings have different sizes")
        if fresh and self.cache is not None:
            await self.cache.set_many(fresh)
        return EmbeddingResult(vectors=result, usage=Usage(prompt_tokens=prompt_tokens))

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


def _cached_vector(value: object) -> list[float] | None:
    """A cached vector, or ``None`` when the entry is missing or not a vector."""
    if not isinstance(value, list) or not value:
        return None
    if not all(isinstance(x, int | float) and not isinstance(x, bool) for x in value):
        return None
    return [float(x) for x in value]


def build_embedder(
    registry: ProviderRegistry,
    model: ModelRef | str,
    *,
    batch_size: int = 32,
    usage: UsageRecorder | None = None,
    cache: Cache | None = None,
) -> Embedder:
    """An embedder on a registered provider. Fails at startup if it cannot embed."""
    ref = model if isinstance(model, ModelRef) else ModelRef.parse(model)
    provider = registry.get(ref.provider)
    if not isinstance(provider, EmbeddingProvider):
        raise ConfigurationError(f"provider {ref.provider!r} does not support embeddings")
    return Embedder(provider, ref.model, batch_size=batch_size, usage=usage, cache=cache)
