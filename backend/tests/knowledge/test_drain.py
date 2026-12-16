"""Phase 6: document ingestions during a graceful shutdown, and the readiness ping."""

import asyncio

import pytest

from app.core.lifecycle import ShuttingDownError
from app.core.llm import Embedder

from .conftest import HashingEmbeddingProvider, make_service
from .pdfs import make_pdf


class GatedProvider(HashingEmbeddingProvider):
    """Embeddings that wait for ``gate`` (to keep an ingestion in progress)."""

    def __init__(self):
        super().__init__()
        self.gate = asyncio.Event()

    async def embed(self, texts, model):
        await self.gate.wait()
        return await super().embed(texts, model)


def test_document_ingestions_finish_during_drain(db, vectors):
    provider = GatedProvider()
    service = make_service(db, vectors, Embedder(provider, "hash"))

    async def scenario():
        record = service.submit("acme", "a.pdf", make_pdf(["Hello world"]))
        draining = asyncio.create_task(service.drain(5))
        await asyncio.sleep(0.01)
        with pytest.raises(ShuttingDownError):
            service.submit("acme", "b.pdf", make_pdf(["Other"]))
        provider.gate.set()
        assert await draining == 0
        return service.get_document("acme", record.id)

    document = asyncio.run(scenario())
    assert document.status == "ready"


def test_ingestions_left_after_drain_are_counted(db, vectors):
    service = make_service(db, vectors, Embedder(GatedProvider(), "hash"))

    async def scenario():
        service.submit("acme", "a.pdf", make_pdf(["Hello"]))
        left = await service.drain(0.05)
        await service.aclose()
        return left

    assert asyncio.run(scenario()) == 1


def test_vector_store_ping(service):
    asyncio.run(service.ping())
