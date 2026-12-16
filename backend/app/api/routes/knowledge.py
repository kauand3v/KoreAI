"""Knowledge over HTTP: upload, list and delete documents, and search them.

Mounted when ``KNOWLEDGE_ENABLED=true``. Every request is authenticated and
acts for its tenant (the key's tenant, or ``X-Tenant-ID`` with the shared
key); a document of another tenant answers ``404``, exactly like one that
does not exist. Uploads and deletions are audited.

Upload a PDF as the raw request body (no multipart), so its size is checked
while it is read::

    curl -X POST "localhost:8000/api/v1/knowledge/documents?filename=notice.pdf" \\
      -H "X-API-Key: $KEY" -H "X-Tenant-ID: acme" \\
      -H "Content-Type: application/pdf" --data-binary @notice.pdf

Ingestion runs in the background: the answer is ``202`` with the document
``processing``; poll ``GET /documents/{id}`` until it is ``ready`` or
``failed``. ``POST /search`` returns the passages a query retrieves, with
their document and page, and spends embedding tokens only.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, Field

from app.api.deps import CurrentPrincipal, TenantId, authenticate, get_audit, get_knowledge, require
from app.core.lifecycle import ShuttingDownError
from app.knowledge import (
    DocumentBusyError,
    DocumentRecord,
    DocumentRejectedError,
    KnowledgeService,
    RetrievalError,
    RetrievedChunk,
    TooManyIngestionsError,
    VectorStoreError,
)
from app.knowledge.service import PDF_CONTENT_TYPE
from app.security import AuditLog, Permission

router = APIRouter(
    prefix="/api/v1/knowledge", tags=["knowledge"], dependencies=[Depends(authenticate)]
)


class SearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    top_k: int | None = Field(default=None, ge=1, le=20)


class SearchResponse(BaseModel):
    results: list[RetrievedChunk]


# A literal: the status constant was renamed across Starlette versions.
_TOO_LARGE = 413


async def _read_body(request: Request, limit: int) -> bytes:
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > limit:
        raise HTTPException(_TOO_LARGE, f"the document is larger than {limit} bytes")
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > limit:
            raise HTTPException(_TOO_LARGE, f"the document is larger than {limit} bytes")
    return bytes(data)


@router.post(
    "/documents",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=DocumentRecord,
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {PDF_CONTENT_TYPE: {"schema": {"type": "string", "format": "binary"}}},
        }
    },
    dependencies=[Depends(require(Permission.DOCUMENTS_WRITE))],
)
async def upload_document(
    request: Request,
    principal: CurrentPrincipal,
    tenant_id: TenantId,
    filename: str = Query(min_length=1, max_length=255, description="Original file name."),
    knowledge: KnowledgeService = Depends(get_knowledge),  # noqa: B008
    audit: AuditLog = Depends(get_audit),  # noqa: B008
) -> DocumentRecord:
    content_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if content_type != PDF_CONTENT_TYPE:
        raise HTTPException(
            status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            "send the PDF with Content-Type: application/pdf",
        )
    data = await _read_body(request, knowledge.settings.max_upload_bytes)
    try:
        record = knowledge.submit(tenant_id, filename, data, content_type)
    except TooManyIngestionsError as exc:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, str(exc)) from exc
    except ShuttingDownError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from exc
    except DocumentRejectedError as exc:
        raise HTTPException(422, str(exc)) from exc
    audit.record(
        "document.uploaded",
        actor=principal.id,
        tenant_id=tenant_id,
        target_type="document",
        target_id=record.id,
        details={"bytes": len(data)},
    )
    return record


@router.get(
    "/documents",
    response_model=list[DocumentRecord],
    dependencies=[Depends(require(Permission.DOCUMENTS_READ))],
)
async def list_documents(
    tenant_id: TenantId,
    limit: int = Query(default=50, ge=1, le=200),
    knowledge: KnowledgeService = Depends(get_knowledge),  # noqa: B008
) -> list[DocumentRecord]:
    return knowledge.list_documents(tenant_id, limit=limit)


@router.get(
    "/documents/{document_id}",
    response_model=DocumentRecord,
    dependencies=[Depends(require(Permission.DOCUMENTS_READ))],
)
async def get_document(
    document_id: str,
    tenant_id: TenantId,
    knowledge: KnowledgeService = Depends(get_knowledge),  # noqa: B008
) -> DocumentRecord:
    record = knowledge.get_document(tenant_id, document_id)
    if record is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "document not found")
    return record


@router.delete(
    "/documents/{document_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require(Permission.DOCUMENTS_WRITE))],
)
async def delete_document(
    document_id: str,
    principal: CurrentPrincipal,
    tenant_id: TenantId,
    knowledge: KnowledgeService = Depends(get_knowledge),  # noqa: B008
    audit: AuditLog = Depends(get_audit),  # noqa: B008
) -> Response:
    try:
        deleted = await knowledge.delete_document(tenant_id, document_id)
    except DocumentBusyError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    except VectorStoreError as exc:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "the vector store is unavailable; retry later"
        ) from exc
    if not deleted:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "document not found")
    audit.record(
        "document.deleted",
        actor=principal.id,
        tenant_id=tenant_id,
        target_type="document",
        target_id=document_id,
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/search",
    response_model=SearchResponse,
    dependencies=[Depends(require(Permission.DOCUMENTS_READ))],
)
async def search(
    body: SearchRequest,
    tenant_id: TenantId,
    knowledge: KnowledgeService = Depends(get_knowledge),  # noqa: B008
) -> SearchResponse:
    try:
        results = await knowledge.search(tenant_id, body.query, top_k=body.top_k)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except RetrievalError as exc:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "search is unavailable; retry later"
        ) from exc
    return SearchResponse(results=results)
