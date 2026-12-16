"""Document citations.

An agent that uses retrieved passages receives each one with a label
(``S1``, ``S2``...) and writes the label in square brackets after every fact
it takes from it: ``The deadline is 12 March [S2].`` Grouped labels
(``[S1, S3]``) are accepted. A :class:`Citation` ties a label to the
document, page and text of the passage.

Labels must mean the same thing across a whole run, also when several agents
retrieve passages at the same time and a later agent combines their results.
:class:`CitationRegistry` gives each passage one run-wide label and
:meth:`CitationRegistry.adopt` rewrites an agent's local labels to it.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping

from pydantic import BaseModel

from .retrieval import RetrievedChunk

_MARKER = re.compile(r"\[\s*(S\d+(?:\s*[,;]\s*S\d+)*)\s*\]")
_LABEL = re.compile(r"S(\d+)")


class Citation(BaseModel):
    label: str
    document_id: str
    filename: str
    page: int
    chunk_id: str
    score: float | None = None
    excerpt: str

    @classmethod
    def from_chunk(cls, label: str, chunk: RetrievedChunk) -> Citation:
        return cls(
            label=label,
            document_id=chunk.document_id,
            filename=chunk.filename,
            page=chunk.page,
            chunk_id=chunk.chunk_id,
            score=chunk.score,
            excerpt=chunk.text,
        )


def label_number(label: str) -> int:
    match = _LABEL.fullmatch(label)
    if not match:
        raise ValueError(f"invalid source label {label!r}")
    return int(match.group(1))


def cited_labels(text: str) -> list[str]:
    """Labels cited in ``text``, in order of first appearance."""
    labels: list[str] = []
    for marker in _MARKER.finditer(text):
        for label in _LABEL.findall(marker.group(1)):
            if f"S{label}" not in labels:
                labels.append(f"S{label}")
    return labels


def rewrite_labels(text: str, mapping: Mapping[str, str]) -> str:
    """Replace cited labels using ``mapping``, all at once (so swaps are safe)."""

    def replace(marker: re.Match[str]) -> str:
        labels = [f"S{n}" for n in _LABEL.findall(marker.group(1))]
        return "[" + ", ".join(mapping.get(label, label) for label in labels) + "]"

    return _MARKER.sub(replace, text)


def strip_markers(text: str) -> str:
    """Remove citation markers, e.g. from earlier answers shown as history."""
    return _MARKER.sub("", text)


def sort_citations(citations: Iterable[Citation]) -> list[Citation]:
    unique = {c.label: c for c in citations}
    return sorted(unique.values(), key=lambda c: label_number(c.label))


class CitationRegistry:
    """Run-wide labels for retrieved passages, one per chunk.

    ``known`` are citations that already have run-wide labels (results a
    resumed run takes over): their passages keep those labels and new
    passages get labels after them.
    """

    def __init__(self, known: Iterable[Citation] = ()) -> None:
        self._labels: dict[str, str] = {}
        self._last = 0
        for citation in known:
            self._labels.setdefault(citation.chunk_id, citation.label)
            self._last = max(self._last, label_number(citation.label))

    def register(self, citation: Citation) -> str:
        """The run-wide label of ``citation``'s chunk, assigned on first sight."""
        label = self._labels.get(citation.chunk_id)
        if label is None:
            self._last += 1
            label = f"S{self._last}"
            self._labels[citation.chunk_id] = label
        return label

    def adopt(
        self, output: str, citations: Iterable[Citation], inherited: Iterable[Citation] = ()
    ) -> tuple[str, list[Citation]]:
        """Move an agent's output and citations to run-wide labels.

        ``citations`` are the passages the agent used, with the labels it was
        given; ``inherited`` are the citations of the task results it
        received, already run-wide. Returns the rewritten output and the
        citations it actually cites. Agents must label new passages after the
        labels of their inputs (see :func:`next_label_number`).
        """
        citations = list(citations)
        mapping = {c.label: self.register(c) for c in citations}
        if mapping:
            output = rewrite_labels(output, mapping)
        pool = {c.label: c for c in inherited}
        for c in citations:
            pool[mapping[c.label]] = c.model_copy(update={"label": mapping[c.label]})
        used = [pool[label] for label in cited_labels(output) if label in pool]
        return output, sort_citations(used)


def next_label_number(citations: Iterable[Citation]) -> int:
    """First free label number after ``citations``."""
    return max((label_number(c.label) for c in citations), default=0) + 1
