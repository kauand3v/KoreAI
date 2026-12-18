"""Media formats the backend can recognise, by their leading bytes.

A format is identified from the content itself (its signature, the "magic
bytes" at the start of the file), never from the file name or the
``Content-Type`` a client sends: those are only hints, checked against the
signature by :func:`app.multimodal.validation.identify`.

Recognising a format does not mean it is accepted: each use (voice, images,
documents) names the formats it allows in its :class:`MediaLimits`.

Audio formats are the ones the planned transcription step accepts (Phase
7.0 plan): MP3, WAV, Ogg (Opus or Vorbis), FLAC and M4A/MP4 audio. WebM is
not recognised on purpose: its duration cannot be read without an extra
system tool, which needs its own decision. Image and document signatures
are here so every stage shares one registry; nothing accepts them yet.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum


class Modality(StrEnum):
    AUDIO = "audio"
    IMAGE = "image"
    DOCUMENT = "document"


#: Bytes needed to tell every registered format apart.
SIGNATURE_BYTES = 16

#: MP4 brands of files that may hold audio. A video MP4 uses the same brands:
#: whether a file has an audio track is up to the component that decodes it.
_MP4_BRANDS = frozenset(
    {b"M4A ", b"M4B ", b"mp41", b"mp42", b"isom", b"iso2", b"iso4", b"iso5", b"iso6"}
)


def _is_mp3(head: bytes) -> bool:
    if head.startswith(b"ID3"):
        return True
    if len(head) < 3 or head[0] != 0xFF or head[1] & 0xE0 != 0xE0:
        return False
    version = (head[1] >> 3) & 0x03
    layer = (head[1] >> 1) & 0x03
    bitrate = head[2] >> 4
    # Version 01 is reserved; layer 00 is reserved for MPEG audio (and is
    # what AAC ADTS streams use); bitrate index 1111 is invalid.
    return version != 0x01 and layer != 0x00 and bitrate != 0x0F


def _is_wav(head: bytes) -> bool:
    return head[:4] == b"RIFF" and head[8:12] == b"WAVE"


def _is_ogg(head: bytes) -> bool:
    return head[:4] == b"OggS"


def _is_flac(head: bytes) -> bool:
    return head[:4] == b"fLaC"


def _is_mp4_audio(head: bytes) -> bool:
    return head[4:8] == b"ftyp" and head[8:12] in _MP4_BRANDS


def _is_png(head: bytes) -> bool:
    return head[:8] == b"\x89PNG\r\n\x1a\n"


def _is_jpeg(head: bytes) -> bool:
    return head[:3] == b"\xff\xd8\xff"


def _is_gif(head: bytes) -> bool:
    return head[:6] in (b"GIF87a", b"GIF89a")


def _is_webp(head: bytes) -> bool:
    return head[:4] == b"RIFF" and head[8:12] == b"WEBP"


def _is_pdf(head: bytes) -> bool:
    return head[:5] == b"%PDF-"


@dataclass(frozen=True)
class MediaFormat:
    """One recognised format. ``mime_types[0]`` and ``extensions[0]`` are the
    canonical ones; the others are accepted as hints from clients."""

    name: str
    modality: Modality
    mime_types: tuple[str, ...]
    extensions: tuple[str, ...]
    matches: Callable[[bytes], bool]

    @property
    def mime_type(self) -> str:
        return self.mime_types[0]

    @property
    def extension(self) -> str:
        return self.extensions[0]


FORMATS: tuple[MediaFormat, ...] = (
    MediaFormat(
        "mp3", Modality.AUDIO, ("audio/mpeg", "audio/mp3", "audio/mpeg3"), (".mp3",), _is_mp3
    ),
    MediaFormat(
        "wav",
        Modality.AUDIO,
        ("audio/wav", "audio/x-wav", "audio/wave", "audio/vnd.wave"),
        (".wav",),
        _is_wav,
    ),
    MediaFormat(
        "ogg", Modality.AUDIO, ("audio/ogg", "audio/opus"), (".ogg", ".oga", ".opus"), _is_ogg
    ),
    MediaFormat("flac", Modality.AUDIO, ("audio/flac", "audio/x-flac"), (".flac",), _is_flac),
    MediaFormat(
        "m4a",
        Modality.AUDIO,
        ("audio/mp4", "audio/x-m4a", "audio/m4a", "video/mp4"),
        (".m4a", ".mp4"),
        _is_mp4_audio,
    ),
    MediaFormat("png", Modality.IMAGE, ("image/png",), (".png",), _is_png),
    MediaFormat("jpeg", Modality.IMAGE, ("image/jpeg",), (".jpg", ".jpeg"), _is_jpeg),
    MediaFormat("gif", Modality.IMAGE, ("image/gif",), (".gif",), _is_gif),
    MediaFormat("webp", Modality.IMAGE, ("image/webp",), (".webp",), _is_webp),
    MediaFormat("pdf", Modality.DOCUMENT, ("application/pdf",), (".pdf",), _is_pdf),
)

FORMATS_BY_NAME: dict[str, MediaFormat] = {fmt.name: fmt for fmt in FORMATS}


def formats_for(modality: Modality) -> tuple[MediaFormat, ...]:
    return tuple(fmt for fmt in FORMATS if fmt.modality is modality)


def detect_format(head: bytes) -> MediaFormat | None:
    """The format whose signature ``head`` (the first bytes of the content)
    carries, or ``None``. At most one format matches any input."""
    for fmt in FORMATS:
        if fmt.matches(head):
            return fmt
    return None
