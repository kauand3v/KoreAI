"""Image attachments over HTTP (Phase 7.2a).

Mounted when ``ATTACHMENTS_ENABLED=true`` (which needs
``MULTIMODAL_ENABLED``). Every request is authenticated and acts for its
tenant; an attachment of another tenant answers ``404`` like one that does
not exist.

- ``POST /api/v1/attachments`` (``attachments:write``): upload one image as
  ``multipart/form-data`` in the ``file`` field::

      curl -X POST localhost:8000/api/v1/attachments \\
        -H "Authorization: Bearer $KEY" -F file=@photo.jpg

  The image is decoded, stripped of its metadata (EXIF and GPS included),
  reduced to ``IMAGE_MAX_SIDE`` and encoded again; only that version is
  kept, for ``ATTACHMENTS_RETENTION_DAYS`` (7 by default).
- ``GET /api/v1/attachments`` and ``GET /api/v1/attachments/{id}``
  (``attachments:read``): metadata.
- ``GET /api/v1/attachments/{id}/content`` (``attachments:read``): the
  stored image.
- ``DELETE /api/v1/attachments/{id}`` (``attachments:write``): delete it now.

Nothing here sends an image to a model (Phase 7.2b). Audit entries
(``attachment.uploaded``, ``attachment.rejected``, ``attachment.deleted``,
``attachment.expired``) hold metadata only.
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, Query, Request, Response, status
from pydantic import BaseModel
from starlette.requests import ClientDisconnect

from app.api.deps import CurrentPrincipal, TenantId, authenticate, get_audit, require
from app.multimodal import (
    AttachmentRecord,
    AttachmentService,
    MediaError,
    MediaErrorBody,
    MediaUnavailableError,
    Modality,
    MultimodalRuntime,
)
from app.multimodal.errors import ClientDisconnectedError, UploadTimeoutError
from app.multimodal.upload import read_upload
from app.security import AuditLog, AuditOutcome, Permission

router = APIRouter(
    prefix="/api/v1/attachments", tags=["attachments"], dependencies=[Depends(authenticate)]
)


def get_multimodal(request: Request) -> MultimodalRuntime:
    return request.app.state.multimodal


def _service(runtime: MultimodalRuntime) -> AttachmentService:
    if runtime.attachments is None:
        raise MediaUnavailableError("attachments are not configured", code="media_unavailable")
    return runtime.attachments


class AttachmentResponse(BaseModel):
    id: str
    kind: str
    #: The client's file name (last path component), for display only.
    filename: str | None
    #: Format of the stored image: ``png`` or ``jpeg``.
    format: str
    mime_type: str
    size_bytes: int
    width: int
    height: int
    sha256: str
    created_at: datetime
    expires_at: datetime

    @classmethod
    def of(cls, record: AttachmentRecord) -> AttachmentResponse:
        return cls.model_validate(record.model_dump(exclude={"tenant_id", "created_by"}))


def _errors(*statuses: int) -> dict[int | str, dict[str, Any]]:
    return {code: {"model": MediaErrorBody} for code in statuses}


_UPLOAD_BODY = {
    "requestBody": {
        "required": True,
        "content": {
            "multipart/form-data": {
                "schema": {
                    "type": "object",
                    "required": ["file"],
                    "properties": {
                        "file": {
                            "type": "string",
                            "format": "binary",
                            "description": "The image: PNG, JPEG, WebP or GIF (first frame), "
                            "as IMAGE_FORMATS allows. Checked by its content.",
                        },
                    },
                }
            }
        },
    }
}

#: Headers of a served image: never sniffed, never run, never cached.
_CONTENT_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'none'; sandbox",
    "Cache-Control": "private, no-store",
}


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=AttachmentResponse,
    openapi_extra=_UPLOAD_BODY,
    responses=_errors(403, 408, 409, 413, 415, 422, 429, 503),
    dependencies=[Depends(require(Permission.ATTACHMENTS_WRITE))],
)
async def upload_attachment(
    request: Request,
    principal: CurrentPrincipal,
    tenant_id: TenantId,
    runtime: MultimodalRuntime = Depends(get_multimodal),  # noqa: B008
    audit: AuditLog = Depends(get_audit),  # noqa: B008
) -> AttachmentResponse:
    try:
        service = _service(runtime)
        async with runtime.admitted(tenant_id, Modality.IMAGE):
            try:
                async with asyncio.timeout(runtime.settings.upload_timeout_seconds):
                    upload = await read_upload(
                        request.stream(),
                        content_type=request.headers.get("content-type"),
                        max_file_bytes=service.limits.media.max_bytes,
                        declared_length=request.headers.get("content-length"),
                    )
            except TimeoutError:
                raise UploadTimeoutError("the upload did not arrive in time") from None
            except ClientDisconnect:
                raise ClientDisconnectedError("the client disconnected during the upload") from None
            record, image = await service.upload(
                tenant_id=tenant_id,
                principal_id=principal.id,
                data=upload.file.data,
                filename=upload.file.filename,
                content_type=upload.file.content_type,
            )
    except MediaError as exc:
        audit.record(
            "attachment.rejected",
            actor=principal.id,
            tenant_id=tenant_id,
            outcome=AuditOutcome.DENIED,
            details={"code": exc.code},
        )
        raise
    audit.record(
        "attachment.uploaded",
        actor=principal.id,
        tenant_id=tenant_id,
        target_type="attachment",
        target_id=record.id,
        details={
            "format": record.format,
            "bytes": record.size_bytes,
            "width": record.width,
            "height": record.height,
            "source_format": image.source_format,
            "source_bytes": image.source_bytes,
            "source_width": image.source_width,
            "source_height": image.source_height,
        },
    )
    return AttachmentResponse.of(record)


@router.get(
    "",
    response_model=list[AttachmentResponse],
    responses=_errors(503),
    dependencies=[Depends(require(Permission.ATTACHMENTS_READ))],
)
async def list_attachments(
    tenant_id: TenantId,
    limit: int = Query(default=50, ge=1, le=200),
    runtime: MultimodalRuntime = Depends(get_multimodal),  # noqa: B008
) -> list[AttachmentResponse]:
    return [AttachmentResponse.of(r) for r in _service(runtime).list(tenant_id, limit=limit)]


@router.get(
    "/{attachment_id}",
    response_model=AttachmentResponse,
    responses=_errors(404, 503),
    dependencies=[Depends(require(Permission.ATTACHMENTS_READ))],
)
async def get_attachment(
    attachment_id: str,
    tenant_id: TenantId,
    runtime: MultimodalRuntime = Depends(get_multimodal),  # noqa: B008
) -> AttachmentResponse:
    return AttachmentResponse.of(_service(runtime).get(tenant_id, attachment_id))


@router.get(
    "/{attachment_id}/content",
    response_class=Response,
    responses={
        200: {"content": {"image/png": {}, "image/jpeg": {}}, "description": "The stored image"},
        **_errors(404, 503),
    },
    dependencies=[Depends(require(Permission.ATTACHMENTS_READ))],
)
async def get_attachment_content(
    attachment_id: str,
    tenant_id: TenantId,
    runtime: MultimodalRuntime = Depends(get_multimodal),  # noqa: B008
) -> Response:
    record, data = await _service(runtime).read(tenant_id, attachment_id)
    extension = "jpg" if record.format == "jpeg" else record.format
    return Response(
        content=data,
        media_type=record.mime_type,
        headers={
            **_CONTENT_HEADERS,
            "Content-Disposition": f'inline; filename="attachment-{record.id}.{extension}"',
        },
    )


@router.delete(
    "/{attachment_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=_errors(404, 503),
    dependencies=[Depends(require(Permission.ATTACHMENTS_WRITE))],
)
async def delete_attachment(
    attachment_id: str,
    principal: CurrentPrincipal,
    tenant_id: TenantId,
    runtime: MultimodalRuntime = Depends(get_multimodal),  # noqa: B008
    audit: AuditLog = Depends(get_audit),  # noqa: B008
) -> Response:
    record = await _service(runtime).delete(tenant_id, attachment_id)
    audit.record(
        "attachment.deleted",
        actor=principal.id,
        tenant_id=tenant_id,
        target_type="attachment",
        target_id=record.id,
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
