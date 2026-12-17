"""Validation of uploaded media: size while reading, format by content,
declared type and extension against the content, and duration.

Nothing here stores or logs content. :class:`MediaDescriptor` is the only
thing that leaves validation: metadata (format, size, hash, duration),
never bytes.
"""

from __future__ import annotations

import hashlib
import math
from collections.abc import AsyncIterable
from dataclasses import dataclass

from pydantic import BaseModel

from .errors import MediaRejectedError, MediaTooLargeError, UnsupportedMediaTypeError
from .formats import FORMATS_BY_NAME, SIGNATURE_BYTES, MediaFormat, Modality, detect_format

#: Content types that say nothing about the format; they are not checked.
GENERIC_CONTENT_TYPES = frozenset({"", "application/octet-stream", "binary/octet-stream"})


@dataclass(frozen=True)
class MediaLimits:
    """What one use of media accepts. Durations are checked only for media
    that has one (audio)."""

    modality: Modality
    formats: frozenset[str]
    max_bytes: int
    min_seconds: float | None = None
    max_seconds: float | None = None

    def __post_init__(self) -> None:
        if self.max_bytes < 1:
            raise ValueError("max_bytes must be at least 1")
        unknown = sorted(set(self.formats) - FORMATS_BY_NAME.keys())
        if unknown:
            raise ValueError(f"unknown media formats: {', '.join(unknown)}")
        wrong = sorted(
            name for name in self.formats if FORMATS_BY_NAME[name].modality is not self.modality
        )
        if wrong:
            raise ValueError(f"formats {', '.join(wrong)} are not {self.modality} formats")
        if not self.formats:
            raise ValueError("at least one format must be accepted")
        if (
            self.min_seconds is not None
            and self.max_seconds is not None
            and self.min_seconds >= self.max_seconds
        ):
            raise ValueError("min_seconds must be below max_seconds")

    def accepted(self) -> list[MediaFormat]:
        return [FORMATS_BY_NAME[name] for name in sorted(self.formats)]


class MediaDescriptor(BaseModel):
    """Metadata of validated media. Holds no content."""

    modality: Modality
    format: str
    mime_type: str
    size_bytes: int
    sha256: str
    duration_seconds: float | None = None


async def read_limited(
    chunks: AsyncIterable[bytes], *, max_bytes: int, declared_length: str | int | None = None
) -> bytes:
    """Read a body or an upload, refusing it (413) as soon as it is larger
    than ``max_bytes``. A declared length (``Content-Length``) above the
    limit is refused before anything is read."""
    if declared_length is not None:
        text = str(declared_length).strip()
        if text.isdigit() and int(text) > max_bytes:
            raise MediaTooLargeError(f"the upload is larger than {max_bytes} bytes")
    data = bytearray()
    async for chunk in chunks:
        # Checked before copying, so memory never holds more than the limit.
        if len(data) + len(chunk) > max_bytes:
            raise MediaTooLargeError(f"the upload is larger than {max_bytes} bytes")
        data += chunk
    return bytes(data)


def _extension(filename: str) -> str:
    # Only the extension is used; the name itself is never stored or passed on.
    base = filename.replace("\\", "/").rsplit("/", 1)[-1]
    _, dot, ext = base.rpartition(".")
    return f".{ext.lower()[:16]}" if dot and ext else ""


def _content_type(value: str | None) -> str:
    return (value or "").split(";")[0].strip().lower()


def identify(
    data: bytes,
    limits: MediaLimits,
    *,
    content_type: str | None = None,
    filename: str | None = None,
) -> MediaDescriptor:
    """Check ``data`` against ``limits`` and describe it.

    The format comes from the content's signature. A ``content_type`` (other
    than a generic one) and a ``filename`` extension, when given, must agree
    with it. Duration is not known here: see :func:`check_duration`.
    """
    if not data:
        raise MediaRejectedError("the upload is empty", code="media_empty")
    if len(data) > limits.max_bytes:
        raise MediaTooLargeError(f"the upload is larger than {limits.max_bytes} bytes")
    accepted = ", ".join(fmt.name for fmt in limits.accepted())
    fmt = detect_format(data[:SIGNATURE_BYTES])
    if fmt is None:
        raise UnsupportedMediaTypeError(
            f"the content is not a recognised {limits.modality} format (accepted: {accepted})"
        )
    if fmt.name not in limits.formats:
        raise UnsupportedMediaTypeError(f"{fmt.name} is not accepted here (accepted: {accepted})")
    declared = _content_type(content_type)
    if declared not in GENERIC_CONTENT_TYPES and declared not in fmt.mime_types:
        raise UnsupportedMediaTypeError(
            f"the declared content type {declared[:100]!r} does not match the content ({fmt.name})"
        )
    if filename is not None:
        ext = _extension(filename)
        if ext and ext not in fmt.extensions:
            raise UnsupportedMediaTypeError(
                f"the file extension {ext!r} does not match the content ({fmt.name})"
            )
    return MediaDescriptor(
        modality=fmt.modality,
        format=fmt.name,
        mime_type=fmt.mime_type,
        size_bytes=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
    )


def check_duration(seconds: float | None, limits: MediaLimits) -> float:
    """Return ``seconds`` if it is within the limits, else raise (422).

    ``None`` means the duration could not be read: the media is refused
    rather than guessed at.
    """
    if seconds is None or not math.isfinite(seconds) or seconds < 0:
        raise MediaRejectedError(
            "the duration of the media could not be read", code="duration_unreadable"
        )
    if limits.min_seconds is not None and seconds < limits.min_seconds:
        raise MediaRejectedError(
            f"the media is shorter than {limits.min_seconds:g} seconds", code="duration_too_short"
        )
    if limits.max_seconds is not None and seconds > limits.max_seconds:
        raise MediaRejectedError(
            f"the media is longer than {limits.max_seconds:g} seconds", code="duration_too_long"
        )
    return seconds
