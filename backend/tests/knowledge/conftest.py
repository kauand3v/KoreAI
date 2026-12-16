"""Helpers for knowledge tests. Embeddings are computed locally: no model or network."""

from __future__ import annotations

import math
import re
import zlib
from collections.abc import Sequence

import pytest

from app.core.db import SQLiteDatabase
from app.core.llm import Embedder, EmbeddingProvider, EmbeddingResponse, ProviderError, Usage
from app.knowledge import DocumentStore, InMemoryVectorStore, KnowledgeService, KnowledgeSettings

DIMENSION = 64


def hashed_vector(text: str, dimension: int = DIMENSION) -> list[float]:
    """Bag-of-words vector: texts that share words are similar."""
    vector = [0.0] * dimension
    for word in re.findall(r"\w+", text.lower()):
        vector[zlib.crc32(word.encode()) % dimension] += 1.0
    norm = math.sqrt(sum(x * x for x in vector))
    if not norm:
        vector[0] = 1.0
        return vector
    return [x / norm for x in vector]


class HashingEmbeddingProvider(EmbeddingProvider):
    """Deterministic stand-in for an embedding model."""

    name = "fake"

    def __init__(self, dimension: int = DIMENSION, error: ProviderError | None = None):
        self.dimension = dimension
        self.error = error
        self.calls: list[list[str]] = []

    async def embed(self, texts: Sequence[str], model: str) -> EmbeddingResponse:
        self.calls.append(list(texts))
        if self.error is not None:
            raise self.error
        return EmbeddingResponse(
            vectors=[hashed_vector(t, self.dimension) for t in texts],
            provider=self.name,
            model=model,
            usage=Usage(prompt_tokens=sum(len(t.split()) for t in texts)),
        )


@pytest.fixture
def db():
    database = SQLiteDatabase(":memory:")
    yield database
    database.close()


@pytest.fixture
def provider() -> HashingEmbeddingProvider:
    return HashingEmbeddingProvider()


@pytest.fixture
def embedder(provider) -> Embedder:
    return Embedder(provider, "hash-64", batch_size=8)


@pytest.fixture
def vectors() -> InMemoryVectorStore:
    return InMemoryVectorStore()


def make_service(db, vectors, embedder, **settings) -> KnowledgeService:
    values = {"chunk_size": 200, "chunk_overlap": 20} | settings
    return KnowledgeService(DocumentStore(db), vectors, embedder, KnowledgeSettings(**values))


@pytest.fixture
def service(db, vectors, embedder) -> KnowledgeService:
    return make_service(db, vectors, embedder)
