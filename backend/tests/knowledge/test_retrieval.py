import asyncio

import pytest

from app.core.llm import Embedder, ProviderUnavailableError
from app.knowledge import (
    DocumentStore,
    RetrievalError,
    Retriever,
    VectorStoreError,
)
from app.knowledge.service import KnowledgeService

from .conftest import HashingEmbeddingProvider
from .pdfs import make_pdf


def test_chunks_of_documents_that_are_not_ready_are_dropped(db, vectors, embedder):
    documents = DocumentStore(db)
    service = KnowledgeService(documents, vectors, embedder)

    async def scenario():
        ready = await service.ingest("acme", "a.pdf", make_pdf(["deadline twelve march"]))
        # Simulate vectors left behind by a document that failed or was removed
        # from the registry without its vectors.
        orphan = await service.ingest("acme", "b.pdf", make_pdf(["deadline thirty june"]))
        documents.mark_failed("acme", orphan.id, "interrupted")
        hits = await service.retriever.retrieve("acme", "deadline")
        return ready, hits

    ready, hits = asyncio.run(scenario())
    assert {h.document_id for h in hits} == {ready.id}


def test_errors_are_retrieval_errors(vectors):
    broken = Embedder(HashingEmbeddingProvider(error=ProviderUnavailableError("fake", "down")), "m")
    with pytest.raises(RetrievalError, match="query embedding failed"):
        asyncio.run(Retriever(broken, vectors).retrieve("acme", "q"))

    class DownStore:
        async def search(self, **kwargs):
            raise VectorStoreError("qdrant is unreachable")

    ok = Embedder(HashingEmbeddingProvider(), "m")
    with pytest.raises(RetrievalError, match="vector search failed"):
        asyncio.run(Retriever(ok, DownStore()).retrieve("acme", "q"))


def test_blank_query_and_bad_tenant_are_rejected(embedder, vectors):
    retriever = Retriever(embedder, vectors)
    with pytest.raises(ValueError):
        asyncio.run(retriever.retrieve("acme", "   "))
    with pytest.raises(ValueError):
        asyncio.run(retriever.retrieve("bad tenant", "q"))


def test_top_k_and_min_score(db, vectors, embedder):
    service = KnowledgeService(DocumentStore(db), vectors, embedder)
    pages = [f"topic{i} deadline" for i in range(6)]

    async def scenario():
        await service.ingest("acme", "a.pdf", make_pdf(pages))
        default = await Retriever(embedder, vectors, top_k=4).retrieve("acme", "deadline")
        one = await Retriever(embedder, vectors).retrieve("acme", "deadline", top_k=1)
        strict = await Retriever(embedder, vectors, min_score=0.99).retrieve("acme", "deadline")
        return default, one, strict

    default, one, strict = asyncio.run(scenario())
    assert len(default) == 4 and len(one) == 1 and strict == []
