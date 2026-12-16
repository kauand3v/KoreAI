"""Knowledge layer (Phase 3 — Knowledge and Memory).

Document ingestion (:class:`KnowledgeService`), PDF text extraction
(:func:`extract_pdf_pages`), chunking (:func:`chunk_pages`), the vector store
(:class:`QdrantVectorStore`, behind the :class:`VectorStore` interface), RAG
retrieval (:class:`Retriever`) and document citations (:class:`Citation`,
:class:`CitationRegistry`).

Every record carries a tenant id and every search and delete is scoped to
one tenant. Graph RAG and relationship-aware retrieval are not implemented.
"""

from .chunking import Chunk, chunk_pages, split_text
from .citations import (
    Citation,
    CitationRegistry,
    cited_labels,
    label_number,
    next_label_number,
    rewrite_labels,
    sort_citations,
    strip_markers,
)
from .config import KnowledgeSettings
from .documents import DocumentRecord, DocumentStatus, DocumentStore
from .pdf import PageText, PDFExtractionError, extract_pdf_pages
from .qdrant import QdrantVectorStore
from .retrieval import RetrievalError, RetrievedChunk, Retriever
from .service import (
    DocumentBusyError,
    DocumentRejectedError,
    KnowledgeService,
    TooManyIngestionsError,
    clean_filename,
)
from .vector_store import (
    ChunkRecord,
    InMemoryVectorStore,
    ScoredChunk,
    VectorStore,
    VectorStoreError,
    chunk_point_id,
)

__all__ = [
    "Chunk",
    "ChunkRecord",
    "Citation",
    "CitationRegistry",
    "DocumentBusyError",
    "DocumentRecord",
    "DocumentRejectedError",
    "DocumentStatus",
    "DocumentStore",
    "InMemoryVectorStore",
    "KnowledgeService",
    "KnowledgeSettings",
    "PDFExtractionError",
    "PageText",
    "QdrantVectorStore",
    "RetrievalError",
    "RetrievedChunk",
    "Retriever",
    "ScoredChunk",
    "TooManyIngestionsError",
    "VectorStore",
    "VectorStoreError",
    "chunk_pages",
    "chunk_point_id",
    "cited_labels",
    "clean_filename",
    "extract_pdf_pages",
    "label_number",
    "next_label_number",
    "rewrite_labels",
    "sort_citations",
    "split_text",
    "strip_markers",
]
