"""Decoding and sanitising uploaded images (Phase 7.2a).

An uploaded image is untrusted: it is decoded once, with Pillow limited to
the four accepted decoders, and only a new encoding of its pixels is kept.
In order:

1. The format comes from the signature (:func:`.validation.identify`), and
   the declared type and extension must agree with it.
2. Pillow opens it with ``formats=`` restricted to PNG, JPEG, WebP and GIF,
   so no other decoder (EPS, TIFF, PSD...) can be reached by a crafted file.
   Pillow's decompression-bomb warning counts as a refusal.
3. A JPEG is decoded at a reduced scale when it is far larger than needed
   (``draft``), which keeps memory low for large photos.
4. The pixel count is checked against ``IMAGE_MAX_PIXELS`` before the pixels
   are decoded (``image_too_large``).
5. Only the first frame is kept (animated GIF, PNG or WebP).
6. The EXIF orientation is applied, then every piece of metadata is dropped:
   EXIF (including GPS), XMP, ICC profiles, comments and text chunks.
7. The longest side is reduced to ``IMAGE_MAX_SIDE`` pixels (1,568 by
   default), never enlarged.
8. The pixels are encoded again: JPEG (quality 90) for JPEG and opaque WebP
   sources, PNG otherwise (transparency, GIF, PNG).

The original bytes are never stored. Decoding runs in a worker thread.
"""

from __future__ import annotations

import io
import logging
import warnings
from dataclasses import dataclass

from PIL import Image, ImageOps, UnidentifiedImageError

from .errors import MediaRejectedError
from .validation import MediaLimits, identify

logger = logging.getLogger(__name__)

#: Accepted format names (ours) and the Pillow decoder of each.
PILLOW_FORMATS = {"png": "PNG", "jpeg": "JPEG", "webp": "WEBP", "gif": "GIF"}

JPEG_QUALITY = 90


@dataclass(frozen=True)
class ImageLimits:
    media: MediaLimits
    max_pixels: int
    max_side: int


@dataclass(frozen=True)
class SanitizedImage:
    data: bytes
    #: ``png`` or ``jpeg``: the format of ``data``.
    format: str
    mime_type: str
    width: int
    height: int
    #: The format, size and dimensions of the upload (metadata only).
    source_format: str
    source_bytes: int
    source_width: int
    source_height: int


def _unreadable(message: str = "the image cannot be decoded") -> MediaRejectedError:
    return MediaRejectedError(message, code="image_unreadable")


def _too_large(max_pixels: int) -> MediaRejectedError:
    return MediaRejectedError(
        f"the image has more than {max_pixels} pixels", code="image_too_large"
    )


def sanitize_image(
    data: bytes,
    limits: ImageLimits,
    *,
    content_type: str | None = None,
    filename: str | None = None,
) -> SanitizedImage:
    """Validate ``data`` and return a clean re-encoding of its first frame
    (see the module docstring). Raises :class:`MediaError` subclasses."""
    descriptor = identify(data, limits.media, content_type=content_type, filename=filename)
    decoder = PILLOW_FORMATS[descriptor.format]
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data), formats=[decoder]) as opened:
                source_width, source_height = opened.size
                if opened.format == "JPEG":
                    # Decode at 1/2, 1/4 or 1/8 scale when that still
                    # leaves at least max_side on the longest side.
                    opened.draft("RGB", (limits.max_side, limits.max_side))
                width, height = opened.size
                if width < 1 or height < 1:
                    raise _unreadable()
                if width * height > limits.max_pixels:
                    raise _too_large(limits.max_pixels)
                opened.seek(0)
                frame = opened.copy()  # decodes the first frame only
    except MediaRejectedError:
        raise
    except (Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise _too_large(limits.max_pixels) from None
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError, EOFError) as exc:
        # The message of a decoder error may quote the content: log the type.
        logger.info("image decoding failed error=%s", type(exc).__name__)
        raise _unreadable() from None
    except Exception as exc:  # any other decoder failure on untrusted input
        logger.warning("image decoding failed unexpectedly error=%s", type(exc).__name__)
        raise _unreadable() from None
    return _encode(frame, descriptor.format, len(data), source_width, source_height, limits)


def _has_alpha(image: Image.Image) -> bool:
    return image.mode in ("RGBA", "LA", "PA") or (
        image.mode == "P" and "transparency" in image.info
    )


def _encode(
    frame: Image.Image,
    source_format: str,
    source_bytes: int,
    source_width: int,
    source_height: int,
    limits: ImageLimits,
) -> SanitizedImage:
    try:
        oriented = ImageOps.exif_transpose(frame)
    except Exception as exc:  # a broken EXIF block must not reject the image
        logger.info("image orientation ignored error=%s", type(exc).__name__)
        oriented = frame
    alpha = _has_alpha(oriented)
    pixels = oriented.convert("RGBA" if alpha else "RGB")
    pixels.thumbnail((limits.max_side, limits.max_side), Image.Resampling.LANCZOS)
    # A new image holds the pixels and nothing else: no EXIF, XMP, ICC
    # profile, comment or text chunk can be carried over by an encoder.
    clean = Image.new(pixels.mode, pixels.size)
    clean.paste(pixels)
    output = io.BytesIO()
    if not alpha and source_format in ("jpeg", "webp"):
        clean.save(output, format="JPEG", quality=JPEG_QUALITY, optimize=True)
        fmt, mime = "jpeg", "image/jpeg"
    else:
        clean.save(output, format="PNG", optimize=True)
        fmt, mime = "png", "image/png"
    return SanitizedImage(
        data=output.getvalue(),
        format=fmt,
        mime_type=mime,
        width=clean.width,
        height=clean.height,
        source_format=source_format,
        source_bytes=source_bytes,
        source_width=source_width,
        source_height=source_height,
    )
