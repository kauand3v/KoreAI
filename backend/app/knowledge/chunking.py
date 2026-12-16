"""Document chunking.

Pages are split into chunks of at most ``size`` characters, with about
``overlap`` characters repeated between consecutive chunks of a page so that
a sentence cut at a boundary is still found whole in one of them.

Splits prefer natural boundaries: paragraphs, then lines, then sentences,
then words; a single word longer than ``size`` is cut. Chunks never span two
pages, so each chunk, and each citation built from it, has exactly one page.
"""

from __future__ import annotations

from collections.abc import Sequence

from pydantic import BaseModel

from .pdf import PageText

_SEPARATORS = ("\n\n", "\n", ". ", " ")


class Chunk(BaseModel):
    index: int  # position in the document, from 0
    page: int
    text: str


def _pieces(text: str, size: int, separators: Sequence[str]) -> list[str]:
    """Split ``text`` into pieces of at most ``size`` characters.

    Joining the pieces gives back ``text``: separators stay at the end of the
    piece before them.
    """
    if len(text) <= size:
        return [text]
    for position, separator in enumerate(separators):
        if separator not in text:
            continue
        parts = text.split(separator)
        pieces: list[str] = []
        for i, part in enumerate(parts):
            piece = part + separator if i < len(parts) - 1 else part
            if not piece:
                continue
            if len(piece) <= size:
                pieces.append(piece)
            else:
                pieces.extend(_pieces(piece, size, separators[position + 1 :]))
        return pieces
    return [text[i : i + size] for i in range(0, len(text), size)]


def split_text(text: str, *, size: int, overlap: int) -> list[str]:
    """Split ``text`` into chunks of at most ``size`` characters with ``overlap``."""
    if size < 1:
        raise ValueError("size must be at least 1")
    if not 0 <= overlap < size:
        raise ValueError("overlap must be at least 0 and smaller than size")

    chunks: list[str] = []
    window: list[str] = []
    length = 0
    for piece in _pieces(text, size, _SEPARATORS):
        if window and length + len(piece) > size:
            chunks.append("".join(window))
            # Keep the end of the previous chunk as overlap, as long as it is
            # within ``overlap`` and leaves room for the new piece.
            while window and (length > overlap or length + len(piece) > size):
                length -= len(window.pop(0))
        window.append(piece)
        length += len(piece)
    if window:
        chunks.append("".join(window))
    return [chunk.strip() for chunk in chunks if chunk.strip()]


def chunk_pages(pages: Sequence[PageText], *, size: int, overlap: int) -> list[Chunk]:
    """Chunk every page, numbering chunks across the whole document."""
    chunks: list[Chunk] = []
    for page in pages:
        for text in split_text(page.text, size=size, overlap=overlap):
            chunks.append(Chunk(index=len(chunks), page=page.number, text=text))
    return chunks
