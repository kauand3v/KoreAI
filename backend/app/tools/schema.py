"""JSON Schema checks for tool arguments.

Every tool declares the arguments it accepts as a JSON Schema object (draft
2020-12). Schemas are checked once, when tools are configured, and every call
is validated before the tool runs, so a tool only ever receives arguments of
the declared shape. ``$ref`` to remote documents is not resolved.
"""

from __future__ import annotations

from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError

#: Schema of a tool that takes no arguments.
EMPTY_OBJECT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {},
    "additionalProperties": False,
}

_MAX_ERRORS = 5


def check_schema(schema: dict[str, Any]) -> None:
    """Raise ``ValueError`` unless ``schema`` is a valid JSON Schema for an object."""
    if not isinstance(schema, dict) or schema.get("type") != "object":
        raise ValueError('input schema must be a JSON Schema with "type": "object"')
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError as exc:
        raise ValueError(f"invalid input schema: {exc.message}") from None


def argument_errors(schema: dict[str, Any], arguments: dict[str, Any]) -> list[str]:
    """Problems with ``arguments`` for ``schema``, each as ``<path>: <message>``."""
    validator = Draft202012Validator(schema)
    errors = sorted(validator.iter_errors(arguments), key=lambda e: list(e.absolute_path))
    problems = []
    for error in errors[:_MAX_ERRORS]:
        path = ".".join(str(part) for part in error.absolute_path) or "<arguments>"
        problems.append(f"{path}: {error.message}")
    return problems
