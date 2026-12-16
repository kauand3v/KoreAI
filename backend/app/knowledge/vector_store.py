"""Vector store interface and the records it holds.

Tenant isolation is part of the interface: :meth:`VectorStore.search` and
:meth:`VectorStore.delete_document` take the tenant as a required argument
and implementations always filter on it, so no caller can search or delete
across tenants by forgetting a filter.

:class:`QdrantVectorStore` (:mod:`app.knowledge.qdrant`) is the store used by
the platform. :class:`InMemoryVectorStore` implements the same semantics in
process memory; tests use it, and it is the reference for what a store must
do. It keeps nothing across restarts.
"""

from __future__ import annotations

import math
import uuid
from collections.abc import Sequence
from typing import Protocol

from pydantic import BaseModel

from app.core.tenancy import validate_tenant_id

# Fixed namespace so the same (tenant, document, chunk) always gets the same id.
_POINT_NAMESPACE = uuid.UUID("5b0c5f8e-6f0e-4c4f-9a43-0e7c7f1d2a61")


class VectorStoreError(Exception):
    """The vector store could not complete the operation."""


class ChunkRecord(BaseModel):
    """One chunk of a document, with its vector, as stored."""

    id: str
    vector: list[float]
    tenant_id: str
    document_id: str
    filename: str
    page: int
    chunk_index: int
    text: str
    embedding_model: str

    def payload(self) -> dict[str, object]:
        return self.model_dump(exclude={"id", "vector"})


class ScoredChunk(BaseModel):
    id: str
    score: float
    tenant_id: str
    document_id: str
    filename: str
    page: int
    chunk_index: int
    text: str


def chunk_point_id(tenant_id: str, document_id: str, chunk_index: int) -> str:
    """Stable id of a chunk. The tenant is part of it, so tenants never share ids."""
    return str(uuid.uuid5(_POINT_NAMESPACE, f"{tenant_id}/{document_id}/{chunk_index}"))


class VectorStore(Protocol):
    async def ensure_collection(self, dimension: int) -> None:
        """Create the collection for vectors of ``dimension`` if needed.

        Raises :class:`VectorStoreError` if it exists with another dimension.
        """

    async def upsert(self, records: Sequence[ChunkRecord]) -> None: ...

    async def search(
        self,
        *,
        tenant_id: str,
        vector: Sequence[float],
        embedding_model: str,
        limit: int,
        min_score: float | None = None,
    ) -> list[ScoredChunk]:
        """Most similar chunks of ``tenant_id`` embedded with ``embedding_model``."""

    async def delete_document(self, *, tenant_id: str, document_id: str) -> None: ...

    async def aclose(self) -> None: ...


def _cosine(a: Sequence[float], b: Sequence[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    norm = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    return dot / norm if norm else 0.0


class InMemoryVectorStore:
    """Cosine-similarity store in process memory (tests and reference)."""

    def __init__(self) -> None:
        self.records: dict[str, ChunkRecord] = {}
        self.dimension: int | None = None

    async def ensure_collection(self, dimension: int) -> None:
        if self.dimension is None:
            self.dimension = dimension
        elif self.dimension != dimension:
            raise VectorStoreError(
                f"collection has vectors of size {self.dimension}, got {dimension}"
            )

    async def upsert(self, records: Sequence[ChunkRecord]) -> None:
        for record in records:
            validate_tenant_id(record.tenant_id)
            if self.dimension is None or len(record.vector) != self.dimension:
                raise VectorStoreError("vector size does not match the collection")
            self.records[record.id] = record

    async def search(
        self,
        *,
        tenant_id: str,
        vector: Sequence[float],
        embedding_model: str,
        limit: int,
        min_score: float | None = None,
    ) -> list[ScoredChunk]:
        validate_tenant_id(tenant_id)
        if self.dimension is not None and len(vector) != self.dimension:
            raise VectorStoreError("query vector size does not match the collection")
        scored = [
            ScoredChunk(score=_cosine(vector, r.vector), **r.model_dump(exclude={"vector"}))
            for r in self.records.values()
            if r.tenant_id == tenant_id and r.embedding_model == embedding_model
        ]
        if min_score is not None:
            scored = [s for s in scored if s.score >= min_score]
        scored.sort(key=lambda s: s.score, reverse=True)
        return scored[:limit]

    async def delete_document(self, *, tenant_id: str, document_id: str) -> None:
        validate_tenant_id(tenant_id)
        for key in [
            k
            for k, r in self.records.items()
            if r.tenant_id == tenant_id and r.document_id == document_id
        ]:
            del self.records[key]

    async def ping(self) -> None:
        return None

    async def aclose(self) -> None:
        return None
