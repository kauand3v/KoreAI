"""Ingestion pipeline: PDF -> pages -> chunks -> embeddings -> vector store."""

import asyncio

import pytest

from app.core.llm import ProviderUnavailableError
from app.knowledge import (
    DocumentBusyError,
    DocumentRejectedError,
    DocumentStatus,
    TooManyIngestionsError,
    VectorStoreError,
    clean_filename,
)

from .conftest import HashingEmbeddingProvider, make_service
from .pdfs import make_pdf

NOTICE = make_pdf(
    [
        "Public procurement notice 42/2026.\nMandatory documents: tax certificate.",
        "",
        "The submission deadline is 12 March 2026 at 10:00.\nBid guarantee: 5% of the value.",
    ]
)


def test_ingest_stores_chunks_with_page_tenant_and_model(service, vectors, provider):
    record = asyncio.run(service.ingest("acme", "uploads/Notice 42.pdf", NOTICE))

    assert record.status is DocumentStatus.READY
    assert record.filename == "Notice 42.pdf"
    assert record.pages == 3 and record.chunks == len(vectors.records) == 2
    assert record.embedding_model == "fake/hash-64"
    assert record.embedding_tokens > 0 and record.size_bytes == len(NOTICE)
    stored = sorted(vectors.records.values(), key=lambda r: r.chunk_index)
    assert [(r.page, r.tenant_id, r.document_id) for r in stored] == [
        (1, "acme", record.id),
        (3, "acme", record.id),
    ]
    assert "12 March 2026" in stored[1].text
    assert provider.calls == [[r.text for r in stored]]


def test_search_finds_the_page_of_the_answer(service):
    async def scenario():
        await service.ingest("acme", "notice.pdf", NOTICE)
        return await service.search("acme", "When is the submission deadline?", top_k=1)

    (hit,) = asyncio.run(scenario())
    assert hit.page == 3 and "deadline" in hit.text and hit.filename == "notice.pdf"


def test_tenants_never_see_each_others_documents(service):
    async def scenario():
        mine = await service.ingest("acme", "a.pdf", NOTICE)
        theirs = await service.ingest("globex", "b.pdf", make_pdf(["Globex deadline 30 June"]))
        assert {h.document_id for h in await service.search("acme", "deadline")} == {mine.id}
        assert {h.document_id for h in await service.search("globex", "deadline")} == {theirs.id}
        assert await service.search("initech", "deadline") == []
        assert service.get_document("globex", mine.id) is None
        assert [d.id for d in service.list_documents("acme")] == [mine.id]
        assert await service.delete_document("globex", mine.id) is False
        assert await service.delete_document("acme", mine.id) is True
        assert await service.search("acme", "deadline") == []
        assert {h.document_id for h in await service.search("globex", "deadline")} == {theirs.id}

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("data", "content_type", "message"),
    [
        (b"not a pdf", "application/pdf", "not a PDF"),
        (NOTICE, "text/plain", "only PDF"),
        (b"%PDF-" + b"x" * 2000, "application/pdf", "larger than 1000 bytes"),
    ],
)
def test_uploads_are_checked_before_anything_is_stored(
    db, vectors, embedder, data, content_type, message
):
    service = make_service(db, vectors, embedder, max_upload_bytes=1000)

    async def scenario():
        with pytest.raises(DocumentRejectedError, match=message):
            service.submit("acme", "x.pdf", data, content_type)

    asyncio.run(scenario())
    assert service.list_documents("acme") == []


@pytest.mark.parametrize("name", ["", "   ", "dir/", "..", "\x00\x01"])
def test_bad_filenames_are_rejected(name):
    with pytest.raises(DocumentRejectedError):
        clean_filename(name)


def test_clean_filename_keeps_only_the_base_name():
    assert clean_filename("C:\\Users\\x\\notice.pdf") == "notice.pdf"
    assert clean_filename("../../etc/pass\nwd.pdf") == "passwd.pdf"


@pytest.mark.parametrize(
    ("data", "settings", "error"),
    [
        (make_pdf(["", ""]), {}, "no extractable text"),
        (make_pdf(["a", "b", "c"]), {"max_pages": 2}, "the limit is 2"),
        (make_pdf(["word " * 200]), {"max_chunks": 2}, "chunks, the limit is 2"),
    ],
)
def test_unusable_documents_fail_with_a_reason(db, vectors, embedder, data, settings, error):
    service = make_service(db, vectors, embedder, **settings)
    record = asyncio.run(service.ingest("acme", "x.pdf", data))

    assert record.status is DocumentStatus.FAILED and error in record.error
    assert vectors.records == {}


def test_embedding_failure_fails_the_document(db, vectors):
    from app.core.llm import Embedder

    broken = Embedder(HashingEmbeddingProvider(error=ProviderUnavailableError("fake", "down")), "m")
    record = asyncio.run(make_service(db, vectors, broken).ingest("acme", "x.pdf", NOTICE))

    assert record.status is DocumentStatus.FAILED
    assert record.error.startswith("embedding failed: [fake] down")


class FlakyStore:
    """Accepts the collection, then fails on upsert; remembers cleanups."""

    def __init__(self):
        self.deleted = []

    async def ensure_collection(self, dimension):
        return None

    async def upsert(self, records):
        raise VectorStoreError("qdrant is unreachable: ConnectError")

    async def search(self, **kwargs):
        return []

    async def delete_document(self, *, tenant_id, document_id):
        self.deleted.append((tenant_id, document_id))

    async def aclose(self):
        return None


def test_vector_store_failure_fails_the_document_and_cleans_up(db, embedder):
    store = FlakyStore()
    record = asyncio.run(make_service(db, store, embedder).ingest("acme", "x.pdf", NOTICE))

    assert record.status is DocumentStatus.FAILED
    assert "vector store error: qdrant is unreachable" in record.error
    assert store.deleted == [("acme", record.id)]


class BlockingProvider(HashingEmbeddingProvider):
    def __init__(self):
        super().__init__()
        self.release = asyncio.Event()

    async def embed(self, texts, model):
        await self.release.wait()
        return await super().embed(texts, model)


def test_concurrency_cap_busy_delete_and_shutdown(db, vectors):
    from app.core.llm import Embedder

    provider = BlockingProvider()
    service = make_service(db, vectors, Embedder(provider, "m"), max_active_ingestions=1)

    async def scenario():
        record = service.submit("acme", "x.pdf", NOTICE)
        assert record.status is DocumentStatus.PROCESSING
        with pytest.raises(TooManyIngestionsError):
            service.submit("acme", "y.pdf", NOTICE)
        with pytest.raises(DocumentBusyError):
            await service.delete_document("acme", record.id)
        await asyncio.sleep(0)
        await service.aclose()  # cancels the ingestion
        return record

    record = asyncio.run(scenario())
    got = service.get_document("acme", record.id)
    assert got.status is DocumentStatus.FAILED and "interrupted" in got.error
    assert service.active_ingestions == 0


def test_recover_marks_documents_of_a_stopped_server_failed(db, vectors, embedder):
    from app.knowledge import DocumentRecord, DocumentStore

    DocumentStore(db).add(
        DocumentRecord(
            tenant_id="acme",
            filename="x.pdf",
            content_type="application/pdf",
            size_bytes=1,
            sha256="0",
            embedding_model="m",
        )
    )
    assert make_service(db, vectors, embedder).recover() == 1
