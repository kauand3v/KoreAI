"""Errors of the multimodal layer, each with a stable code and an HTTP status.

Every refusal and failure of media handling is a :class:`MediaError`. Its
``code`` is part of the API contract (clients branch on it); its message is
for people and never contains media content or transcribed text.

Over HTTP an error answers its ``status_code`` with the body
``{"detail": "<message>", "code": "<code>"}``: ``detail`` is the field every
other KoreAI error already carries, so existing clients keep working, and
``code`` is added. Errors that may succeed later carry ``Retry-After``.

=================================  ======  ===========================================
code                               status  meaning
=================================  ======  ===========================================
``media_empty``                    422     the upload has no content
``malformed_upload``               422     the multipart body cannot be read, or a
                                           field is missing, repeated or unknown
``invalid_language``               422     the language hint is not a language code
``media_too_large``                413     larger than the size limit
``unsupported_media_type``         415     format not recognised or not accepted here,
                                           or the declared type or extension disagrees
                                           with the content
``duration_unreadable``            422     the duration could not be read
``duration_too_short``             422     shorter than the minimum duration
``duration_too_long``              422     longer than the maximum duration
``media_unprocessable``            422     the provider could not process the content
``no_speech_detected``             422     the transcription came back empty
``transcript_rejected``            422     the transcription was withheld by the
                                           Guardian's rules (the text is not returned)
``modality_not_allowed``           403     the tenant may not use this modality
``notice_outdated``                409     the accepted notice is not the current one
``consent_required``               428     the caller has not accepted the current
                                           processing notice
``too_many_media_requests``        429     the concurrency limit is reached
``provider_misconfigured``         502     the provider refused the credentials
``provider_error``                 502     the provider adapter failed unexpectedly
``media_unavailable``              503     shutting down, or no provider could answer
``media_storage_unavailable``      503     temporary media storage cannot be used
``provider_timeout``               504     the provider did not answer in time
``upload_timeout``                 408     the upload did not arrive in time
``image_unreadable``               422     the image cannot be decoded
``image_too_large``                422     the image has more pixels than allowed
``attachment_not_found``           404     no such attachment for this tenant (or
                                           expired)
``attachment_quota_exceeded``      409     the tenant keeps the most attachments
                                           allowed
``attachment_storage_unavailable`` 503     attachments cannot be written or read
``client_disconnected``            499     the client left before the answer (logged
                                           only: nobody receives it)
=================================  ======  ===========================================
"""

from __future__ import annotations

import math
from typing import ClassVar

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel


class MediaErrorBody(BaseModel):
    """The JSON body of every media error response."""

    detail: str
    code: str


class MediaError(Exception):
    """Base class. Subclasses fix the HTTP status; ``code`` may be narrowed
    per instance (e.g. which duration limit was hit)."""

    status_code: ClassVar[int] = 400
    default_code: ClassVar[str] = "media_error"

    def __init__(self, message: str, *, code: str | None = None, retry_after: float | None = None):
        super().__init__(message)
        self.message = message
        self.code = code or self.default_code
        self.retry_after = retry_after

    def body(self) -> MediaErrorBody:
        return MediaErrorBody(detail=self.message, code=self.code)

    def headers(self) -> dict[str, str]:
        if self.retry_after is None:
            return {}
        return {"Retry-After": str(max(1, math.ceil(self.retry_after)))}


class MediaTooLargeError(MediaError):
    status_code = 413
    default_code = "media_too_large"


class UnsupportedMediaTypeError(MediaError):
    status_code = 415
    default_code = "unsupported_media_type"


class MediaRejectedError(MediaError):
    """The content was received but cannot be used (empty, duration out of
    range, unreadable, nothing transcribed)."""

    status_code = 422
    default_code = "media_rejected"


class ModalityNotAllowedError(MediaError):
    status_code = 403
    default_code = "modality_not_allowed"


class NoSpeechError(MediaRejectedError):
    """The provider answered with an empty transcript (it still bills the audio)."""

    default_code = "no_speech_detected"

    def __init__(self, message: str, *, provider: str, model: str):
        super().__init__(message)
        self.provider = provider
        self.model = model


class TranscriptRejectedError(MediaRejectedError):
    """The Guardian found a blocked pattern or a credential in the transcript."""

    default_code = "transcript_rejected"

    def __init__(self, message: str, *, rules: tuple[str, ...]):
        super().__init__(message)
        self.rules = rules


class ConsentRequiredError(MediaError):
    status_code = 428
    default_code = "consent_required"

    def __init__(self, message: str, *, notice_version: str):
        super().__init__(message)
        self.notice_version = notice_version


class NoticeOutdatedError(ConsentRequiredError):
    """Consent was given for a notice that is no longer the current one."""

    status_code = 409
    default_code = "notice_outdated"


class MediaBusyError(MediaError):
    status_code = 429
    default_code = "too_many_media_requests"


class ProviderMisconfiguredError(MediaError):
    status_code = 502
    default_code = "provider_misconfigured"


class ProviderFailureError(MediaError):
    """The provider adapter failed in a way it does not describe (a bug)."""

    status_code = 502
    default_code = "provider_error"


class MediaUnavailableError(MediaError):
    status_code = 503
    default_code = "media_unavailable"


class ProviderTimeoutError(MediaError):
    status_code = 504
    default_code = "provider_timeout"


class UploadTimeoutError(MediaError):
    """The upload was not received within ``MEDIA_UPLOAD_TIMEOUT_SECONDS``."""

    status_code = 408
    default_code = "upload_timeout"


class ClientDisconnectedError(MediaError):
    """The client closed the connection before the answer; the work in
    progress was cancelled. The response is never delivered."""

    status_code = 499
    default_code = "client_disconnected"


async def media_error_handler(request: Request, exc: Exception) -> JSONResponse:
    if not isinstance(exc, MediaError):  # registered for MediaError only
        raise exc
    return JSONResponse(exc.body().model_dump(), status_code=exc.status_code, headers=exc.headers())


def install_error_handler(app: FastAPI) -> None:
    """Answer every :class:`MediaError` raised by a route as documented above."""
    app.add_exception_handler(MediaError, media_error_handler)
