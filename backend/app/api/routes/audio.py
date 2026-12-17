"""Audio upload and transcription over HTTP (Phase 7.1).

Mounted when ``VOICE_ENABLED=true`` (which needs ``MULTIMODAL_ENABLED`` and
``STT_MODEL``). Every request is authenticated and acts for its tenant (the
key's tenant, or ``X-Tenant-ID`` with the shared key). Real-time voice and
streaming are not part of this API.

The flow has two steps, so that audio is only sent to the speech provider
after the caller agreed to it:

1. ``GET /api/v1/audio/notice`` returns the processing notice: where the
   audio goes, what the server keeps, and its ``version``. The caller shows
   it to the person and records the agreement with
   ``POST /api/v1/audio/consent`` (``{"notice_version": "..."}``). The
   agreement is kept per key and tenant; ``DELETE /api/v1/audio/consent``
   withdraws it. A new notice (another provider, model, region or text)
   has a new version and needs a new agreement.
2. ``POST /api/v1/audio/transcriptions`` takes the audio as
   ``multipart/form-data``: the file in ``file`` and, optionally, a language
   hint in ``language`` (``pt``, ``en``...)::

       curl -X POST localhost:8000/api/v1/audio/transcriptions \\
         -H "Authorization: Bearer $KEY" -F file=@meeting.mp3 -F language=pt

   The answer holds the text, the language the provider detected (or the
   hint it was given), the duration read from the file, the provider and
   model, the notice version, the format and the size.

Nothing is stored: the audio lives in a private temporary workspace until
the request ends, the transcript is only returned, and no run is created
(the caller decides whether to send the text as a run objective). Audit
entries (``audio.transcribed``, ``audio.rejected``) and media usage hold
metadata only. Errors answer ``{"detail", "code"}`` with the codes of
:mod:`app.multimodal.errors`.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable
from datetime import datetime
from typing import Any, TypeVar

from fastapi import APIRouter, Depends, Query, Request, Response, status
from pydantic import BaseModel, Field
from starlette.requests import ClientDisconnect

from app.api.deps import CurrentPrincipal, TenantId, authenticate, get_audit, require
from app.multimodal import (
    FORMATS_BY_NAME,
    ConsentRecord,
    MediaError,
    MediaErrorBody,
    MediaUnavailableError,
    Modality,
    MultimodalRuntime,
    ProcessingNotice,
    SpeechRouter,
    TranscriptionRequest,
    check_duration,
    identify,
)
from app.multimodal.duration import probe_duration
from app.multimodal.errors import (
    ClientDisconnectedError,
    MediaRejectedError,
    NoSpeechError,
    NoticeOutdatedError,
    TranscriptRejectedError,
    UploadTimeoutError,
)
from app.multimodal.providers.openai import is_language_code
from app.multimodal.upload import read_upload
from app.multimodal.usage import MediaUsageTotal
from app.security import AuditLog, AuditOutcome, Permission

router = APIRouter(prefix="/api/v1/audio", tags=["audio"], dependencies=[Depends(authenticate)])

T = TypeVar("T")

#: The longest language hint accepted (``zh-tw``, ``yue``...).
_MAX_LANGUAGE_CHARS = 12


def get_multimodal(request: Request) -> MultimodalRuntime:
    return request.app.state.multimodal


class NoticeResponse(BaseModel):
    version: str
    modality: str
    #: The ``<provider>/<model>`` references the audio may be sent to, in order.
    providers: list[str]
    region: str | None
    text: str
    #: Whether this key has accepted this version for this tenant.
    accepted: bool


class ConsentRequest(BaseModel):
    notice_version: str = Field(min_length=1, max_length=64)


class ConsentResponse(BaseModel):
    notice_version: str
    accepted_at: datetime


class TranscriptionResponse(BaseModel):
    text: str
    #: Detected by the provider, or the hint it was given; ``None`` when neither.
    language: str | None
    #: Read from the file's headers (the value the duration limits use; usage
    #: bills the larger of it and the length the provider reports, if any).
    duration_seconds: float
    provider: str
    model: str
    notice_version: str
    format: str
    size_bytes: int


class AudioUsageResponse(BaseModel):
    currency: str
    totals: list[MediaUsageTotal]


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
                            "description": "The audio: mp3, wav, ogg (Opus or Vorbis), flac or "
                            "m4a, as AUDIO_FORMATS allows. Checked by its content.",
                        },
                        "language": {
                            "type": "string",
                            "maxLength": _MAX_LANGUAGE_CHARS,
                            "description": "Optional language hint, an ISO 639 code such as "
                            "pt or en.",
                        },
                    },
                }
            }
        },
    }
}


def _configured(runtime: MultimodalRuntime) -> tuple[ProcessingNotice, SpeechRouter]:
    if runtime.audio_notice is None or runtime.speech is None:
        raise MediaUnavailableError("speech-to-text is not configured", code="media_unavailable")
    return runtime.audio_notice, runtime.speech


def _notice(runtime: MultimodalRuntime) -> ProcessingNotice:
    return _configured(runtime)[0]


@router.get(
    "/notice",
    response_model=NoticeResponse,
    responses=_errors(503),
    dependencies=[Depends(require(Permission.RUNS_READ))],
)
async def get_notice(
    principal: CurrentPrincipal,
    tenant_id: TenantId,
    runtime: MultimodalRuntime = Depends(get_multimodal),  # noqa: B008
) -> NoticeResponse:
    notice = _notice(runtime)
    return NoticeResponse(
        version=notice.version,
        modality=notice.modality.value,
        providers=list(notice.providers),
        region=notice.region,
        text=notice.text,
        accepted=runtime.consents.has_accepted(
            tenant_id=tenant_id, principal_id=principal.id, notice=notice
        ),
    )


@router.post(
    "/consent",
    response_model=ConsentResponse,
    responses=_errors(409, 503),
    dependencies=[Depends(require(Permission.RUNS_WRITE))],
)
async def accept_notice(
    body: ConsentRequest,
    principal: CurrentPrincipal,
    tenant_id: TenantId,
    runtime: MultimodalRuntime = Depends(get_multimodal),  # noqa: B008
) -> ConsentResponse:
    notice = _notice(runtime)
    if body.notice_version != notice.version:
        raise NoticeOutdatedError(
            "this is not the current processing notice: fetch it again and accept that version",
            notice_version=notice.version,
        )
    record: ConsentRecord = runtime.consents.accept(
        tenant_id=tenant_id, principal_id=principal.id, notice=notice
    )
    return ConsentResponse(notice_version=record.notice_version, accepted_at=record.accepted_at)


@router.delete(
    "/consent",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require(Permission.RUNS_WRITE))],
)
async def withdraw_consent(
    principal: CurrentPrincipal,
    tenant_id: TenantId,
    runtime: MultimodalRuntime = Depends(get_multimodal),  # noqa: B008
) -> Response:
    runtime.consents.revoke(tenant_id=tenant_id, principal_id=principal.id, modality=Modality.AUDIO)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/usage",
    response_model=AudioUsageResponse,
    dependencies=[Depends(require(Permission.USAGE_READ))],
)
async def audio_usage(
    tenant_id: TenantId,
    since: datetime | None = Query(default=None, description="Only usage from this time on."),  # noqa: B008
    runtime: MultimodalRuntime = Depends(get_multimodal),  # noqa: B008
) -> AudioUsageResponse:
    return AudioUsageResponse(
        currency=runtime.usage.prices.currency,
        totals=runtime.usage.totals(tenant_id=tenant_id, since=since),
    )


class _Attempt:
    """What is known about a transcription request so far (for its audit entry)."""

    def __init__(self) -> None:
        self.size_bytes: int | None = None
        self.format: str | None = None
        self.seconds: float | None = None
        #: The length the provider says it processed, when it says.
        self.provider_seconds: float | None = None
        self.provider_called = False

    def details(self) -> dict[str, object]:
        values = {
            "bytes": self.size_bytes,
            "format": self.format,
            "seconds": self.seconds,
            "provider_seconds": self.provider_seconds,
        }
        return {key: value for key, value in values.items() if value is not None}


def _language(value: str | None) -> str | None:
    if value is None or not value.strip():
        return None
    code = value.strip().lower()
    if len(code) > _MAX_LANGUAGE_CHARS or not is_language_code(code):
        raise MediaRejectedError(
            "language must be an ISO 639 code such as pt or en", code="invalid_language"
        )
    return code


async def _wait_for_disconnect(request: Request) -> None:
    # Called once the body is read: the next message is the disconnect (or
    # nothing, until the response is sent).
    while True:
        message = await request.receive()
        if message["type"] == "http.disconnect":
            return


async def _unless_disconnected(request: Request, work: Awaitable[T]) -> T:
    """Run ``work``, cancelling it if the client disconnects first."""
    task = asyncio.ensure_future(work)
    watcher = asyncio.ensure_future(_wait_for_disconnect(request))
    try:
        await asyncio.wait({task, watcher}, return_when=asyncio.FIRST_COMPLETED)
    except BaseException:
        task.cancel()
        watcher.cancel()
        raise
    if task.done():
        watcher.cancel()
        return task.result()
    task.cancel()
    # Let the cancellation reach the provider call before the workspace goes.
    await asyncio.wait([task])
    raise ClientDisconnectedError("the client disconnected before the transcription finished")


@router.post(
    "/transcriptions",
    response_model=TranscriptionResponse,
    openapi_extra=_UPLOAD_BODY,
    responses=_errors(403, 408, 413, 415, 422, 428, 429, 502, 503, 504),
    dependencies=[Depends(require(Permission.RUNS_WRITE))],
)
async def transcribe(
    request: Request,
    principal: CurrentPrincipal,
    tenant_id: TenantId,
    runtime: MultimodalRuntime = Depends(get_multimodal),  # noqa: B008
    audit: AuditLog = Depends(get_audit),  # noqa: B008
) -> TranscriptionResponse:
    attempt = _Attempt()

    def record(action: str, outcome: AuditOutcome, details: dict[str, object]) -> None:
        audit.record(
            action,
            actor=principal.id,
            tenant_id=tenant_id,
            outcome=outcome,
            target_type="notice",
            target_id=runtime.audio_notice.version if runtime.audio_notice else None,
            details={**attempt.details(), **details},
        )

    def bill(provider: str, model: str, provider_seconds: float | None = None) -> None:
        # The header duration can understate a crafted file; when the provider
        # reports the length it processed, the larger of the two is billed.
        seconds = max(attempt.seconds or 0.0, provider_seconds or 0.0)
        runtime.usage.record(
            "transcription",
            provider=provider,
            model=model,
            seconds=seconds,
            size_bytes=attempt.size_bytes or 0,
            tenant_id=tenant_id,
        )

    try:
        notice, speech = _configured(runtime)
        runtime.consents.require(tenant_id=tenant_id, principal_id=principal.id, notice=notice)
        limits = runtime.settings.audio_limits()
        async with runtime.processing(tenant_id, Modality.AUDIO) as workspace:
            try:
                async with asyncio.timeout(runtime.settings.upload_timeout_seconds):
                    upload = await read_upload(
                        request.stream(),
                        content_type=request.headers.get("content-type"),
                        max_file_bytes=limits.max_bytes,
                        declared_length=request.headers.get("content-length"),
                        text_fields=("language",),
                        max_text_bytes=64,
                    )
            except TimeoutError:
                raise UploadTimeoutError("the upload did not arrive in time") from None
            except ClientDisconnect:
                raise ClientDisconnectedError("the client disconnected during the upload") from None
            language = _language(upload.fields.get("language"))
            descriptor = identify(
                upload.file.data,
                limits,
                content_type=upload.file.content_type,
                filename=upload.file.filename,
            )
            attempt.size_bytes, attempt.format = descriptor.size_bytes, descriptor.format
            media_format = FORMATS_BY_NAME[descriptor.format]
            path = await workspace.write(upload.file.data, suffix=media_format.extension)
            del upload
            attempt.seconds = check_duration(await probe_duration(path), limits)
            attempt.provider_called = True
            transcript = await _unless_disconnected(
                request,
                speech.transcribe(
                    TranscriptionRequest(
                        path=path,
                        format=media_format,
                        duration_seconds=attempt.seconds,
                        language=language,
                    )
                ),
            )
        bill(transcript.provider, transcript.model, transcript.duration_seconds)
        if transcript.duration_seconds is not None:
            attempt.provider_seconds = transcript.duration_seconds
        findings = runtime.guardian.check_output(transcript.text) if runtime.guardian else []
        if findings:
            rules = tuple(sorted({finding.rule for finding in findings}))
            raise TranscriptRejectedError(
                f"the transcription was withheld by policy (rules: {', '.join(rules)})",
                rules=rules,
            )
    except NoSpeechError as exc:
        bill(exc.provider, exc.model)
        record(
            "audio.transcribed",
            AuditOutcome.FAILURE,
            {"code": exc.code, "provider": exc.provider, "model": exc.model},
        )
        raise
    except TranscriptRejectedError as exc:
        record(
            "audio.transcribed",
            AuditOutcome.FAILURE,
            {
                "code": exc.code,
                "rules": list(exc.rules),
                "provider": transcript.provider,
                "model": transcript.model,
            },
        )
        raise
    except MediaError as exc:
        if attempt.provider_called:
            record("audio.transcribed", AuditOutcome.FAILURE, {"code": exc.code})
        else:
            record("audio.rejected", AuditOutcome.DENIED, {"code": exc.code})
        raise
    record(
        "audio.transcribed",
        AuditOutcome.SUCCESS,
        {"provider": transcript.provider, "model": transcript.model},
    )
    return TranscriptionResponse(
        text=transcript.text,
        language=transcript.language,
        duration_seconds=attempt.seconds or 0.0,
        provider=transcript.provider,
        model=transcript.model,
        notice_version=notice.version,
        format=attempt.format or descriptor.format,
        size_bytes=attempt.size_bytes or descriptor.size_bytes,
    )
