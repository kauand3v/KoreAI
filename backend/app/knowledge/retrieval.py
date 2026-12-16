"""RAG retrieval: the passages of a tenant's documents most relevant to a query."""

from __future__ import annotations

import logging

from pydantic import BaseModel

from app.core.llm import Embedder, LLMError
from app.core.tenancy import validate_tenant_id
from app.observability.tracing import span
from app.observability.usage import use_usage_scope

from .documents import DocumentStore
from .vector_store import VectorStore, VectorStoreError

logger = logging.getLogger(__name__)


class RetrievalError(Exception):
    """The query could not be embedded or the vector store failed."""


class RetrievedChunk(BaseModel):
    chunk_id: str
    document_id: str
    filename: str
    page: int
    chunk_index: int
    text: str
    score: float


class Retriever:
    """Embeds a query and searches the tenant's chunks.

    With a ``documents`` registry, chunks whose document is not ``ready``
    (still processing, failed or deleted) are dropped, so a citation always
    points to a document the tenant can see.
    """

    def __init__(
        self,
        embedder: Embedder,
        store: VectorStore,
        *,
        documents: DocumentStore | None = None,
        top_k: int = 5,
        min_score: float | None = None,
    ):
        self._embedder = embedder
        self._store = store
        self._documents = documents
        self.top_k = top_k
        self._min_score = min_score

    async def retrieve(
        self, tenant_id: str, query: str, *, top_k: int | None = None
    ) -> list[RetrievedChunk]:
        validate_tenant_id(tenant_id)
        query = query.strip()
        if not query:
            raise ValueError("query must not be empty")
        with span("retrieval.search", embedding_model=str(self._embedder.model_ref)) as search:
            try:
                # The query's embedding tokens count for the tenant (and the
                # run, inside one).
                with use_usage_scope(tenant_id=tenant_id):
                    vector = await self._embedder.embed_query(query)
                found = await self._store.search(
                    tenant_id=tenant_id,
                    vector=vector,
                    embedding_model=self._embedder.model_ref,
                    limit=top_k or self.top_k,
                    min_score=self._min_score,
                )
            except LLMError as exc:
                search.fail(f"query embedding failed: {exc}")
                raise RetrievalError(f"query embedding failed: {exc}") from exc
            except VectorStoreError as exc:
                search.fail(f"vector search failed: {exc}")
                raise RetrievalError(f"vector search failed: {exc}") from exc

            if self._documents is not None:
                ready = self._documents.ready_ids(tenant_id, {c.document_id for c in found})
                found = [c for c in found if c.document_id in ready]
            search.set(results=len(found))
        logger.info("retrieval tenant=%s results=%d", tenant_id, len(found))
        return [
            RetrievedChunk(
                chunk_id=c.id,
                document_id=c.document_id,
                filename=c.filename,
                page=c.page,
                chunk_index=c.chunk_index,
                text=c.text,
                score=c.score,
            )
            for c in found
        ]
