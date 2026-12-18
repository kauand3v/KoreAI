"""Multimodal settings, read from environment variables (Phase 7.0).

Read only when ``MULTIMODAL_ENABLED=true`` (a core setting, off by default).

- ``MEDIA_TMP_DIR``: absolute directory for temporary media files (default
  ``/tmp/koreai-media``; a ``tmpfs`` in the production Compose stack).
- ``MEDIA_TMP_MAX_AGE_SECONDS``: age after which a leftover entry is swept
  (default ``900``).
- ``MEDIA_MAX_ACTIVE`` / ``MEDIA_MAX_ACTIVE_PER_TENANT``: media requests
  processed at the same time, in total and per tenant (``4`` / ``2``;
  ``MEDIA_MAX_ACTIVE_PER_TENANT`` empty: only the total applies).
- ``AUDIO_MAX_BYTES``: largest audio upload (default ``25000000``, the
  OpenAI transcription limit of 25 MB, in decimal bytes).
- ``AUDIO_MIN_SECONDS`` / ``AUDIO_MAX_SECONDS``: accepted audio duration
  (``0.5`` / ``600``).
- ``AUDIO_FORMATS``: comma-separated audio formats accepted, among ``mp3``,
  ``wav``, ``ogg``, ``flac`` and ``m4a`` (default: all five).
- ``STT_MODEL``: speech-to-text model, ``<provider>/<model>`` (none by
  default: no speech provider). ``STT_FALLBACK_MODELS``: comma-separated
  models tried next. ``STT_TIMEOUT_SECONDS``: time limit per attempt
  (``120``). ``STT_REGION``: where the provider processes audio, as shown in
  the processing notice (none: the provider's default).
- ``OPENAI_STT_BASE_URL`` (Phase 7.1): base URL of the OpenAI speech API, for
  instance a regional domain when the OpenAI project has data residency
  (default: ``OPENAI_BASE_URL``).
- ``MEDIA_UPLOAD_TIMEOUT_SECONDS`` (Phase 7.1): time allowed to receive an
  upload once its request holds a processing slot (default ``120``), so a
  slow client cannot hold a slot indefinitely.
- ``AUDIO_NOTICE_EXTRA`` (Phase 7.1): text added to the audio processing
  notice, such as the provider's retention terms as agreed in your contract
  (none by default). Changing it changes the notice version, so callers
  accept it again.

Image attachments (Phase 7.2a, with ``ATTACHMENTS_ENABLED``):

- ``IMAGE_MAX_BYTES``: largest image upload (default ``5000000``).
- ``IMAGE_MAX_PIXELS``: most pixels an image may decode to (default
  ``24000000``; a JPEG is measured after decoding at a reduced scale).
- ``IMAGE_MAX_SIDE``: longest side of the stored image, in pixels (default
  ``1568``; larger images are reduced, never enlarged).
- ``IMAGE_FORMATS``: accepted image formats among ``png``, ``jpeg``,
  ``webp`` and ``gif`` (default: all four).
- ``ATTACHMENTS_DIR``: absolute directory of the stored images (default:
  ``attachments`` next to ``SQLITE_PATH``, so ``/data/attachments`` in the
  production stack).
- ``ATTACHMENTS_RETENTION_DAYS``: days an attachment is kept (default ``7``).
- ``ATTACHMENTS_MAX_PER_TENANT``: attachments a tenant may keep at once
  (default ``1000``).

The speech-to-text adapter of Phase 7.1 is OpenAI's (``openai/<model>``, with
``OPENAI_API_KEY``); a model of another provider is refused at startup.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import PurePosixPath

from pydantic import BaseModel, Field, field_validator, model_validator

from app.core.llm.types import ModelRef

from .formats import Modality, formats_for
from .images import ImageLimits
from .validation import MediaLimits

AUDIO_FORMAT_NAMES = tuple(fmt.name for fmt in formats_for(Modality.AUDIO))
IMAGE_FORMAT_NAMES = tuple(fmt.name for fmt in formats_for(Modality.IMAGE))


def _split(value: object) -> object:
    if isinstance(value, str):
        return tuple(part.strip() for part in value.split(",") if part.strip())
    return value


class MultimodalSettings(BaseModel):
    tmp_dir: str = "/tmp/koreai-media"  # noqa: S108 - private 0700 directory, see tempfiles
    tmp_max_age_seconds: float = Field(default=900.0, ge=60, le=86400)
    max_active: int = Field(default=4, ge=1, le=256)
    max_active_per_tenant: int | None = Field(default=2, ge=1, le=256)
    audio_max_bytes: int = Field(default=25_000_000, ge=1, le=100_000_000)
    audio_min_seconds: float = Field(default=0.5, ge=0)
    audio_max_seconds: float = Field(default=600.0, gt=0, le=7200)
    audio_formats: tuple[str, ...] = AUDIO_FORMAT_NAMES
    stt_model: ModelRef | None = None
    stt_fallback_models: tuple[ModelRef, ...] = ()
    stt_timeout_seconds: float = Field(default=120.0, gt=0, le=600)
    stt_region: str | None = Field(default=None, max_length=64)
    openai_stt_base_url: str | None = Field(default=None, max_length=500)
    audio_notice_extra: str | None = Field(default=None, max_length=4000)
    upload_timeout_seconds: float = Field(default=120.0, gt=0, le=3600)
    image_max_bytes: int = Field(default=5_000_000, ge=1, le=50_000_000)
    # Pillow refuses more than about 89 million pixels by itself.
    image_max_pixels: int = Field(default=24_000_000, ge=1, le=89_000_000)
    image_max_side: int = Field(default=1568, ge=64, le=8000)
    image_formats: tuple[str, ...] = IMAGE_FORMAT_NAMES
    attachments_dir: str | None = Field(default=None, max_length=500)
    attachments_retention_days: float = Field(default=7.0, gt=0, le=365)
    attachments_max_per_tenant: int = Field(default=1000, ge=1, le=1_000_000)

    @field_validator("audio_formats", "image_formats", mode="before")
    @classmethod
    def _formats(cls, value: object) -> object:
        return _split(value)

    @field_validator("stt_model", mode="before")
    @classmethod
    def _model(cls, value: object) -> object:
        return ModelRef.parse(value) if isinstance(value, str) else value

    @field_validator("stt_fallback_models", mode="before")
    @classmethod
    def _fallbacks(cls, value: object) -> object:
        value = _split(value)
        if isinstance(value, tuple):
            return tuple(ModelRef.parse(v) if isinstance(v, str) else v for v in value)
        return value

    @model_validator(mode="after")
    def _check(self) -> MultimodalSettings:
        if not PurePosixPath(self.tmp_dir).is_absolute():
            raise ValueError("MEDIA_TMP_DIR must be an absolute path")
        if not self.audio_formats:
            raise ValueError("AUDIO_FORMATS must name at least one format")
        unknown = sorted(set(self.audio_formats) - set(AUDIO_FORMAT_NAMES))
        if unknown:
            raise ValueError(
                f"AUDIO_FORMATS names unknown formats: {', '.join(unknown)} "
                f"(available: {', '.join(AUDIO_FORMAT_NAMES)})"
            )
        if not self.image_formats:
            raise ValueError("IMAGE_FORMATS must name at least one format")
        unknown_images = sorted(set(self.image_formats) - set(IMAGE_FORMAT_NAMES))
        if unknown_images:
            raise ValueError(
                f"IMAGE_FORMATS names unknown formats: {', '.join(unknown_images)} "
                f"(available: {', '.join(IMAGE_FORMAT_NAMES)})"
            )
        if self.audio_min_seconds >= self.audio_max_seconds:
            raise ValueError("AUDIO_MIN_SECONDS must be below AUDIO_MAX_SECONDS")
        if self.stt_fallback_models and self.stt_model is None:
            raise ValueError("STT_FALLBACK_MODELS requires STT_MODEL")
        chain = self.speech_chain()
        if len({str(ref) for ref in chain}) != len(chain):
            raise ValueError("STT_MODEL and STT_FALLBACK_MODELS must not repeat a model")
        return self

    def audio_limits(self) -> MediaLimits:
        return MediaLimits(
            modality=Modality.AUDIO,
            formats=frozenset(self.audio_formats),
            max_bytes=self.audio_max_bytes,
            min_seconds=self.audio_min_seconds,
            max_seconds=self.audio_max_seconds,
        )

    def image_limits(self) -> ImageLimits:
        return ImageLimits(
            media=MediaLimits(
                modality=Modality.IMAGE,
                formats=frozenset(self.image_formats),
                max_bytes=self.image_max_bytes,
            ),
            max_pixels=self.image_max_pixels,
            max_side=self.image_max_side,
        )

    def speech_chain(self) -> list[ModelRef]:
        """``STT_MODEL`` then ``STT_FALLBACK_MODELS``; empty without a model."""
        if self.stt_model is None:
            return []
        return [self.stt_model, *self.stt_fallback_models]

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> MultimodalSettings:
        env = os.environ if env is None else env
        keys = {
            "tmp_dir": "MEDIA_TMP_DIR",
            "tmp_max_age_seconds": "MEDIA_TMP_MAX_AGE_SECONDS",
            "max_active": "MEDIA_MAX_ACTIVE",
            "audio_max_bytes": "AUDIO_MAX_BYTES",
            "audio_min_seconds": "AUDIO_MIN_SECONDS",
            "audio_max_seconds": "AUDIO_MAX_SECONDS",
            "audio_formats": "AUDIO_FORMATS",
            "stt_model": "STT_MODEL",
            "stt_fallback_models": "STT_FALLBACK_MODELS",
            "stt_timeout_seconds": "STT_TIMEOUT_SECONDS",
            "stt_region": "STT_REGION",
            "openai_stt_base_url": "OPENAI_STT_BASE_URL",
            "audio_notice_extra": "AUDIO_NOTICE_EXTRA",
            "upload_timeout_seconds": "MEDIA_UPLOAD_TIMEOUT_SECONDS",
            "image_max_bytes": "IMAGE_MAX_BYTES",
            "image_max_pixels": "IMAGE_MAX_PIXELS",
            "image_max_side": "IMAGE_MAX_SIDE",
            "image_formats": "IMAGE_FORMATS",
            "attachments_dir": "ATTACHMENTS_DIR",
            "attachments_retention_days": "ATTACHMENTS_RETENTION_DAYS",
            "attachments_max_per_tenant": "ATTACHMENTS_MAX_PER_TENANT",
        }
        values: dict[str, object] = {
            field: value for field, key in keys.items() if (value := env.get(key, "").strip())
        }
        # Set but empty means "no per-tenant limit", as with RUNS_MAX_ACTIVE_PER_TENANT.
        if "MEDIA_MAX_ACTIVE_PER_TENANT" in env:
            per_tenant = env["MEDIA_MAX_ACTIVE_PER_TENANT"].strip()
            values["max_active_per_tenant"] = per_tenant or None
        return cls.model_validate(values)
