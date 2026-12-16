"""PDF text extraction, page by page.

Text is kept per page so that every chunk, and every citation built from it,
points to the page it came from (the spec's "references to the original
document pages").

Only PDFs with a text layer are supported. Scanned documents have no text to
extract; they need OCR, which belongs to "image and document understanding"
(Phase 7) and is not implemented.

PDFs come from users, so parsing is bounded: the caller limits the upload
size, :func:`extract_pdf_pages` refuses documents over ``max_pages`` and
password-protected files, and the ingestion service runs it in a worker
thread so a slow document does not block the event loop. Parsing runs in
the backend process: the Phase 5 sandbox (:mod:`app.security.sandbox`) runs
code written by agents, not the backend's own parsing.
"""

from __future__ import annotations

import io
import logging
import re

from pydantic import BaseModel
from pypdf import PdfReader

logger = logging.getLogger(__name__)

PDF_MAGIC = b"%PDF-"

_SPACES = re.compile(r"[ \t\f\v ]+")
_BLANK_LINES = re.compile(r"\n{3,}")


class PDFExtractionError(ValueError):
    """The document is not a PDF that text can be extracted from.

    Messages are safe to show to the user: they never contain document text.
    """


class PageText(BaseModel):
    number: int  # 1-based, as printed by PDF viewers
    text: str


def normalize_text(text: str) -> str:
    """Normalise whitespace while keeping line and paragraph breaks."""
    text = text.replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n")
    lines = (_SPACES.sub(" ", line).strip() for line in text.split("\n"))
    return _BLANK_LINES.sub("\n\n", "\n".join(lines)).strip()


def extract_pdf_pages(data: bytes, *, max_pages: int) -> list[PageText]:
    """Return the text of every page of the PDF in ``data``.

    Raises :class:`PDFExtractionError` for anything that is not a readable,
    unencrypted (or owner-password-only) PDF of at most ``max_pages`` pages
    with some extractable text.
    """
    if not data.startswith(PDF_MAGIC):
        raise PDFExtractionError("the file is not a PDF")
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted and not reader.decrypt(""):
            raise PDFExtractionError("password-protected PDFs are not supported")
        page_count = len(reader.pages)
    except PDFExtractionError:
        raise
    except Exception as exc:  # pypdf raises many exception types on malformed input
        logger.info("pdf rejected: %s", type(exc).__name__)
        raise PDFExtractionError("the PDF could not be read") from exc

    if page_count == 0:
        raise PDFExtractionError("the PDF has no pages")
    if page_count > max_pages:
        raise PDFExtractionError(f"the PDF has {page_count} pages, the limit is {max_pages}")

    pages: list[PageText] = []
    for number, page in enumerate(reader.pages, start=1):
        try:
            text = page.extract_text() or ""
        except Exception as exc:
            logger.info("pdf page rejected page=%d: %s", number, type(exc).__name__)
            raise PDFExtractionError(f"text could not be extracted from page {number}") from exc
        pages.append(PageText(number=number, text=normalize_text(text)))

    if not any(page.text for page in pages):
        raise PDFExtractionError(
            "the PDF has no extractable text (scanned documents need OCR, which is not supported)"
        )
    return pages
