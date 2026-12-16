"""QdrantVectorStore against a real Qdrant server.

Runs only when ``QDRANT_TEST_URL`` is set (CI starts a Qdrant service for
it). Each test uses its own collection and deletes it afterwards.
"""

import asyncio
import os
import time
import uuid

import httpx
import pytest

from app.knowledge import (
    DocumentStore,
    KnowledgeService,
    KnowledgeSettings,
    QdrantVectorStore,
    VectorStoreError,
)

from .conftest import hashed_vector
from .pdfs import make_pdf

URL = os.environ.get("QDRANT_TEST_URL", "")

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not URL, reason="QDRANT_TEST_URL is not set"),
]


@pytest.fixture
def collection():
    deadline = time.monotonic() + 30
    while True:  # the CI service may still be starting
        try:
            httpx.get(URL, timeout=2).raise_for_status()
            break
        except httpx.HTTPError:
            if time.monotonic() > deadline:
                raise
            time.sleep(1)
    name = f"test_{uuid.uuid4().hex[:12]}"
    yield name
    httpx.delete(f"{URL.rstrip('/')}/collections/{name}", timeout=10)


def test_service_ingests_searches_and_deletes_per_tenant(collection, db, embedder):
    async def scenario():
        store = QdrantVectorStore(URL, collection)
        service = KnowledgeService(
            DocumentStore(db), store, embedder, KnowledgeSettings(chunk_size=200, chunk_overlap=0)
        )
        acme = await service.ingest(
            "acme", "acme.pdf", make_pdf(["Submission deadline is 12 March.", "Guarantee 5%."])
        )
        globex = await service.ingest(
            "globex", "globex.pdf", make_pdf(["Submission deadline is 30 June."])
        )
        assert acme.status == "ready" and globex.status == "ready"

        acme_hits = await service.search("acme", "submission deadline")
        globex_hits = await service.search("globex", "submission deadline")
        assert acme_hits and {h.document_id for h in acme_hits} == {acme.id}
        assert acme_hits[0].page == 1 and "12 March" in acme_hits[0].text
        assert {h.document_id for h in globex_hits} == {globex.id}
        assert await service.search("initech", "submission deadline") == []

        assert await service.delete_document("globex", acme.id) is False
        assert await service.delete_document("acme", acme.id) is True
        assert await service.search("acme", "submission deadline") == []
        assert {h.document_id for h in await service.search("globex", "deadline")} == {globex.id}

        # Raw store check: nothing of acme is left in the collection.
        left = await store.search(
            tenant_id="acme",
            vector=hashed_vector("deadline"),
            embedding_model=embedder.model_ref,
            limit=10,
        )
        assert left == []

        with pytest.raises(VectorStoreError, match="size 64"):
            await QdrantVectorStore(URL, collection).ensure_collection(32)
        await service.aclose()

    asyncio.run(scenario())
