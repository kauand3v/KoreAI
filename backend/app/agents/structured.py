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

_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)


class StructuredOutputError(ValueError):
    """The model's answer is not the JSON object that was asked for."""


def parse_json_object(text: str, model: type[T]) -> T:
    """Extract a JSON object from ``text`` and validate it as ``model``."""
    try:
        # A plain JSON answer is parsed as is, so fences or braces inside its
        # strings are not mistaken for wrappers.
        data = json.loads(text.strip())
    except json.JSONDecodeError:
        try:
            data = json.loads(_extract(text))
        except json.JSONDecodeError as exc:
            raise StructuredOutputError(f"answer is not valid JSON: {exc.msg}") from exc
    if not isinstance(data, dict):
        raise StructuredOutputError("answer JSON is not an object")
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        raise StructuredOutputError(f"answer does not match the schema: {exc}") from exc


def _extract(text: str) -> str:
    if match := _FENCE.search(text):
        return match.group(1).strip()
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        return text[start : end + 1]
    return text.strip()
