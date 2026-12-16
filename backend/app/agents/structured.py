"""Parsing of structured (JSON) answers from LLMs.

Models often wrap JSON in Markdown fences or add a sentence around it. This
module extracts the first JSON object and validates it with a Pydantic model,
so callers get either a typed value or a clear error.
"""

from __future__ import annotations

import json
import re
from typing import TypeVar

from pydantic import BaseModel, ValidationError

T = TypeVar("T", bound=BaseModel)

# One Markdown fence around the whole answer. Greedy, so fences inside JSON
# strings are kept.
_OUTER_FENCE = re.compile(r"```(?:json)?\s*(.*)```", re.DOTALL | re.IGNORECASE)
# How many "{" positions to try when the object is surrounded by prose.
_MAX_OBJECT_STARTS = 20


class StructuredOutputError(ValueError):
    """The model's answer is not the JSON object that was asked for."""


def parse_json_object(text: str, model: type[T]) -> T:
    """Extract a JSON object from ``text`` and validate it as ``model``.

    Tries, in order: the whole answer, the content of one outer Markdown
    fence, then the first complete JSON object found in surrounding prose.
    Error messages name fields and problems only, never the answer's values,
    so they can be logged without leaking user content.
    """
    data = _decode(text)
    if not isinstance(data, dict):
        raise StructuredOutputError("answer JSON is not an object")
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(str(part) for part in error['loc']) or '<root>'}: {error['msg']}"
            for error in exc.errors(include_input=False, include_url=False)
        )
        raise StructuredOutputError(f"answer does not match the schema: {problems}") from None


def _decode(text: str) -> object:
    stripped = text.strip()
    # ValueError covers JSONDecodeError and the integer digit limit of
    # Python 3.11+ (an oversized number in the answer).
    try:
        return json.loads(stripped)
    except ValueError:
        pass
    if match := _OUTER_FENCE.fullmatch(stripped):
        try:
            return json.loads(match.group(1).strip())
        except ValueError:
            pass
    decoder = json.JSONDecoder()
    start = text.find("{")
    for _ in range(_MAX_OBJECT_STARTS):
        if start == -1:
            break
        try:
            return decoder.raw_decode(text, start)[0]
        except ValueError:
            start = text.find("{", start + 1)
    raise StructuredOutputError("answer is not valid JSON")
