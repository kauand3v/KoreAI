"""Multimodal foundation (Phase 7.0 — Multimodal Capabilities).

The shared groundwork for the Phase 7 stages (voice, then images, documents
and multimodal workflows), with no user-facing feature of its own:

- :mod:`.formats`: the media formats recognised by their content
  (:class:`MediaFormat`, :class:`Modality`, :func:`detect_format`).
- :mod:`.validation`: size limits while reading, format checks against the
  declared type and extension, duration limits (:class:`MediaLimits`,
  :class:`MediaDescriptor`, :func:`identify`, :func:`read_limited`,
  :func:`check_duration`).
- :mod:`.errors`: one error type per refusal or failure, each with a
  stable code and HTTP status (:class:`MediaError`).
- :mod:`.tempfiles`: private temporary workspaces removed when their
  request ends, and a sweep for leftovers (:class:`TempMediaStore`).
- :mod:`.speech`: the provider-neutral speech-to-text interface and router
  (:class:`SpeechToTextProvider`, :class:`SpeechRouter`).
- :mod:`.providers`: the speech-to-text adapters (OpenAI, Phase 7.1) and
  :func:`build_speech_providers`.
- :mod:`.upload`: bounded ``multipart/form-data`` parsing in memory, with no
  spooling to disk (:func:`read_upload`).
- :mod:`.duration`: the duration read from an audio file's headers
  (:func:`probe_duration`).
- :mod:`.images`: decoding and sanitising uploaded images (Phase 7.2a,
  :func:`sanitize_image`).
- :mod:`.attachments`: sanitised images kept for a limited time
  (:class:`AttachmentService`, table ``attachments``).
- :mod:`.consent`: versioned processing notices and recorded consent
  (:class:`ProcessingNotice`, :class:`ConsentRegistry`).
- :mod:`.usage`: per-minute usage and cost of media processing
  (:class:`MediaUsageMeter`, table ``media_usage``).
- :mod:`.runtime`: how all of it joins the service lifecycle
  (:class:`MultimodalRuntime`, built when ``MULTIMODAL_ENABLED`` is on).

Media content is never stored in the database, logged or cached. With
``MULTIMODAL_ENABLED`` off (the default) nothing here is built. The audio
routes of Phase 7.1 (:mod:`app.api.routes.audio`) are mounted only when
``VOICE_ENABLED`` is on too, and the attachment routes of Phase 7.2a
(:mod:`app.api.routes.attachments`) only when ``ATTACHMENTS_ENABLED`` is.
"""

from .attachments import (
    AttachmentFiles,
    AttachmentNotFoundError,
    AttachmentQuotaError,
    AttachmentRecord,
    AttachmentRegistry,
    AttachmentService,
)
from .config import MultimodalSettings
from .consent import (
    ConsentRecord,
    ConsentRegistry,
    ConsentStore,
    InMemoryConsentStore,
    ProcessingNotice,
    SQLiteConsentStore,
)
from .errors import (
    ClientDisconnectedError,
    ConsentRequiredError,
    MediaBusyError,
    MediaError,
    MediaErrorBody,
    MediaRejectedError,
    MediaTooLargeError,
    MediaUnavailableError,
    ModalityNotAllowedError,
    NoSpeechError,
    NoticeOutdatedError,
    ProviderFailureError,
    ProviderMisconfiguredError,
    ProviderTimeoutError,
    TranscriptRejectedError,
    UnsupportedMediaTypeError,
    UploadTimeoutError,
    install_error_handler,
)
from .formats import FORMATS, FORMATS_BY_NAME, MediaFormat, Modality, detect_format, formats_for
from .images import ImageLimits, SanitizedImage, sanitize_image
from .runtime import (
    MediaSlots,
    MultimodalRuntime,
    build_attachment_service,
    build_multimodal_runtime,
)
from .speech import SpeechRouter, SpeechToTextProvider, Transcript, TranscriptionRequest
from .tempfiles import TempMediaStore, TempWorkspace
from .usage import (
    InMemoryMediaUsageStore,
    MediaPrice,
    MediaPriceTable,
    MediaUsageMeter,
    MediaUsageRecord,
    MediaUsageTotal,
    SQLiteMediaUsageStore,
)
from .validation import MediaDescriptor, MediaLimits, check_duration, identify, read_limited

__all__ = [
    "AttachmentFiles",
    "AttachmentNotFoundError",
    "AttachmentQuotaError",
    "AttachmentRecord",
    "AttachmentRegistry",
    "AttachmentService",
    "FORMATS",
    "FORMATS_BY_NAME",
    "ClientDisconnectedError",
    "ConsentRecord",
    "ConsentRegistry",
    "ConsentRequiredError",
    "ConsentStore",
    "ImageLimits",
    "InMemoryConsentStore",
    "InMemoryMediaUsageStore",
    "MediaBusyError",
    "MediaDescriptor",
    "MediaError",
    "MediaErrorBody",
    "MediaFormat",
    "MediaLimits",
    "MediaPrice",
    "MediaPriceTable",
    "MediaRejectedError",
    "MediaSlots",
    "MediaTooLargeError",
    "MediaUnavailableError",
    "MediaUsageMeter",
    "MediaUsageRecord",
    "MediaUsageTotal",
    "Modality",
    "ModalityNotAllowedError",
    "MultimodalRuntime",
    "MultimodalSettings",
    "NoSpeechError",
    "NoticeOutdatedError",
    "ProcessingNotice",
    "ProviderFailureError",
    "ProviderMisconfiguredError",
    "ProviderTimeoutError",
    "SQLiteConsentStore",
    "SanitizedImage",
    "SQLiteMediaUsageStore",
    "SpeechRouter",
    "SpeechToTextProvider",
    "TempMediaStore",
    "TempWorkspace",
    "Transcript",
    "TranscriptRejectedError",
    "TranscriptionRequest",
    "UnsupportedMediaTypeError",
    "UploadTimeoutError",
    "build_attachment_service",
    "build_multimodal_runtime",
    "check_duration",
    "detect_format",
    "formats_for",
    "identify",
    "install_error_handler",
    "read_limited",
    "sanitize_image",
]
