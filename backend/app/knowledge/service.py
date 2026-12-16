"""Knowledge service: document ingestion, the document registry and search.

Ingestion of one document:

1. **Accept** (synchronous): check the tenant, size and PDF signature, record
   the document as ``processing``. At most ``KNOWLEDGE_MAX_ACTIVE_INGESTIONS``
   documents are processed at once.
2. **Extract** the text of each page (in a worker thread).
3. **Chunk** the pages.
4. **Embed** the chunks with ``EMBEDDING_MODEL``.
5. **Store** the vectors in Qdrant with the tenant, document, page and text,
   and mark the document ``ready`` (or ``failed`` with the reason).

Steps 2 to 5 run in the background; callers poll the document's status.
Logs name tenants, documents and counts, never file names or document text.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import unicodedata

from app.core.lifecycle import ShuttingDownError
from app.core.llm import Embedder, LLMError
from app.core.tenancy import validate_tenant_id
from app.observability.usage import use_usage_scope

from .chunking import chunk_pages
from .config import KnowledgeSettings
from .documents import DocumentRecord, DocumentStatus, DocumentStore
from .pdf import PDF_MAGIC, PDFExtractionError, extract_pdf_pages
from .retrieval import RetrievedChunk, Retriever
from .vector_store import ChunkRecord, VectorStore, VectorStoreError, chunk_point_id

logger = logging.getLogger(__name__)

PDF_CONTENT_TYPE = "application/pdf"


class DocumentRejectedError(ValueError):
    """The upload cannot be ingested (wrong type, too large, bad name)."""


class TooManyIngestionsError(RuntimeError):
    pass


class DocumentBusyError(RuntimeError):
    """The document is still being processed."""


def clean_filename(name: str) -> str:
    """The last path component of ``name``, without control characters."""
    base = name.replace("\\", "/").rsplit("/", 1)[-1]
    base = "".join(ch for ch in base if unicodedata.category(ch)[0] != "C").strip()
    if not base or base in (".", ".."):
        raise DocumentRejectedError("filename is empty")
    return base[:255]


class KnowledgeService:
    def __init__(
        self,
        documents: DocumentStore,
        store: VectorStore,
        embedder: Embedder,
        settings: KnowledgeSettings | None = None,
    ):
        self.documents = documents
        self.store = store
        self.embedder = embedder
        self.settings = settings or KnowledgeSettings()
        self.retriever = Retriever(
            embedder,
            store,
            documents=documents,
            top_k=self.settings.top_k,
            min_score=self.settings.min_score,
        )
        self._tasks: dict[str, asyncio.Task[None]] = {}
        #: False once :meth:`drain` started: no new document is accepted.
        self.accepting = True

    def recover(self) -> int:
        """Mark documents interrupted by a previous shutdown as failed."""
        count = self.documents.fail_interrupted()
        if count:
            logger.warning("documents interrupted by a restart marked failed count=%d", count)
        return count

    @property
    def active_ingestions(self) -> int:
        return len(self._tasks)

    def submit(
        self,
        tenant_id: str,
        filename: str,
        data: bytes,
        content_type: str = PDF_CONTENT_TYPE,
    ) -> DocumentRecord:
        """Accept a document and start ingesting it in the background.

        Must be called from a running event loop. Raises
        :class:`DocumentRejectedError`, :class:`TooManyIngestionsError`, or
        :class:`~app.core.lifecycle.ShuttingDownError` once :meth:`drain` started.
        """
        if not self.accepting:
            raise ShuttingDownError("documents")
        validate_tenant_id(tenant_id)
        if content_type != PDF_CONTENT_TYPE:
            raise DocumentRejectedError("only PDF documents are supported")
        if len(data) > self.settings.max_upload_bytes:
            raise DocumentRejectedError(
                f"the document is larger than {self.settings.max_upload_bytes} bytes"
            )
        if not data.startswith(PDF_MAGIC):
            raise DocumentRejectedError("the file is not a PDF")
        if self.active_ingestions >= self.settings.max_active_ingestions:
            raise TooManyIngestionsError("too many documents are being processed")

        record = DocumentRecord(
            tenant_id=tenant_id,
            filename=clean_filename(filename),
            content_type=content_type,
            size_bytes=len(data),
            sha256=hashlib.sha256(data).hexdigest(),
            embedding_model=self.embedder.model_ref,
        )
        self.documents.add(record)
        task = asyncio.create_task(self._ingest(record, data), name=f"ingest-{record.id}")
        self._tasks[record.id] = task
        task.add_done_callback(lambda _: self._tasks.pop(record.id, None))
        logger.info(
            "document accepted tenant=%s document=%s bytes=%d", tenant_id, record.id, len(data)
        )
        return record

    async def ingest(self, tenant_id: str, filename: str, data: bytes) -> DocumentRecord:
        """Ingest a document and wait for the result (``ready`` or ``failed``)."""
        record = self.submit(tenant_id, filename, data)
        task = self._tasks.get(record.id)
        if task is not None:
            await asyncio.shield(task)
        result = self.documents.get(tenant_id, record.id)
        if result is None:  # deleted by another caller once processing ended
            raise LookupError(f"document {record.id} no longer exists")
        return result

    async def _ingest(self, record: DocumentRecord, data: bytes) -> None:
        tenant, doc_id = record.tenant_id, record.id
        stored = False
        try:
            pages = await asyncio.to_thread(
                extract_pdf_pages, data, max_pages=self.settings.max_pages
            )
            chunks = chunk_pages(
                pages, size=self.settings.chunk_size, overlap=self.settings.chunk_overlap
            )
            if len(chunks) > self.settings.max_chunks:
                raise PDFExtractionError(
                    f"the document has {len(chunks)} chunks, the limit is "
                    f"{self.settings.max_chunks}"
                )
            # Embedding tokens count for the document's tenant, not for any run.
            with use_usage_scope(tenant_id=tenant, run_id=None, task_id=None, cost=None):
                embedded = await self.embedder.embed([c.text for c in chunks])
            await self.store.ensure_collection(embedded.dimension)
            stored = True
            await self.store.upsert(
                [
                    ChunkRecord(
                        id=chunk_point_id(tenant, doc_id, chunk.index),
                        vector=vector,
                        tenant_id=tenant,
                        document_id=doc_id,
                        filename=record.filename,
                        page=chunk.page,
                        chunk_index=chunk.index,
                        text=chunk.text,
                        embedding_model=self.embedder.model_ref,
                    )
                    for chunk, vector in zip(chunks, embedded.vectors, strict=True)
                ]
            )
        except asyncio.CancelledError:
            self.documents.mark_failed(tenant, doc_id, "interrupted: the server stopped")
            raise
        except PDFExtractionError as exc:
            self._fail(record, str(exc))
        except LLMError as exc:
            self._fail(record, f"embedding failed: {exc}")
        except VectorStoreError as exc:
            self._fail(record, f"vector store error: {exc}")
            if stored:
                await self._discard_vectors(record)
        except Exception as exc:
            logger.exception("ingestion crashed tenant=%s document=%s", tenant, doc_id)
            self._fail(record, f"internal error: {type(exc).__name__}")
            if stored:
                await self._discard_vectors(record)
        else:
            self.documents.mark_ready(
                tenant,
                doc_id,
                pages=len(pages),
                chunks=len(chunks),
                embedding_tokens=embedded.usage.prompt_tokens,
            )
            logger.info(
                "document ready tenant=%s document=%s pages=%d chunks=%d embedding_tokens=%d",
                tenant,
                doc_id,
                len(pages),
                len(chunks),
                embedded.usage.prompt_tokens,
            )

    def _fail(self, record: DocumentRecord, error: str) -> None:
        self.documents.mark_failed(record.tenant_id, record.id, error)
        logger.warning(
            "document failed tenant=%s document=%s error=%s", record.tenant_id, record.id, error
        )

    async def _discard_vectors(self, record: DocumentRecord) -> None:
        try:
            await self.store.delete_document(tenant_id=record.tenant_id, document_id=record.id)
        except VectorStoreError:
            # Harmless: retrieval drops chunks of documents that are not ready.
            logger.warning(
                "partial vectors left tenant=%s document=%s", record.tenant_id, record.id
            )

    def list_documents(self, tenant_id: str, *, limit: int = 100) -> list[DocumentRecord]:
        return self.documents.list(validate_tenant_id(tenant_id), limit=limit)

    def get_document(self, tenant_id: str, document_id: str) -> DocumentRecord | None:
        return self.documents.get(validate_tenant_id(tenant_id), document_id)

    async def delete_document(self, tenant_id: str, document_id: str) -> bool:
        """Delete a document and its vectors. ``False`` if the tenant has no such document.

        Raises :class:`DocumentBusyError` while it is processing and
        :class:`VectorStoreError` if its vectors cannot be deleted (the
        document is then kept, so the delete can be retried).
        """
        record = self.get_document(tenant_id, document_id)
        if record is None:
            return False
        if record.status is DocumentStatus.PROCESSING:
            raise DocumentBusyError("the document is still being processed")
        await self.store.delete_document(tenant_id=tenant_id, document_id=document_id)
        self.documents.delete(tenant_id, document_id)
        logger.info("document deleted tenant=%s document=%s", tenant_id, document_id)
        return True

    async def search(
        self, tenant_id: str, query: str, *, top_k: int | None = None
    ) -> list[RetrievedChunk]:
        return await self.retriever.retrieve(tenant_id, query, top_k=top_k)

    async def drain(self, grace_seconds: float) -> int:
        """Stop accepting documents and wait up to ``grace_seconds`` for the
        ingestions in progress. Returns how many are still running."""
        self.accepting = False
        tasks = set(self._tasks.values())
        if tasks and grace_seconds > 0:
            await asyncio.wait(tasks, timeout=grace_seconds)
        left = sum(1 for task in tasks if not task.done())
        if left:
            logger.warning(
                "ingestions still in progress at shutdown will be cancelled count=%d", left
            )
        return left

    async def ping(self) -> None:
        """Raise :class:`~app.knowledge.vector_store.VectorStoreError` unless the
        vector store answers (readiness check)."""
        ping = getattr(self.store, "ping", None)
        if ping is not None:
            await ping()

    async def aclose(self) -> None:
        """Cancel ingestions in progress and release the vector store."""
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await self.store.aclose()
