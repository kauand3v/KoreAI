"""LLM settings, read from environment variables.

Variables (see ``.env.example``):

- ``DEFAULT_MODEL``: primary model as ``<provider>/<model>``.
- ``FALLBACK_MODEL``: fallback model(s), comma-separated, tried in order.
- ``OPENAI_API_KEY`` (or ``OPENAI_API_KEY_FILE``) / ``OPENAI_BASE_URL``: enable the
  OpenAI adapter.
- ``OLLAMA_BASE_URL``: Ollama server address.
- ``LLM_TIMEOUT_SECONDS``: per-request timeout for every provider.

Phase 6, provider routing and fallback:

- ``ANTHROPIC_API_KEY`` (or ``ANTHROPIC_API_KEY_FILE``) / ``ANTHROPIC_BASE_URL``:
  enable the Anthropic adapter; ``ANTHROPIC_MAX_TOKENS`` is the answer limit
  of requests that set none (the API requires one; default 4096).
- ``GOOGLE_API_KEY`` (or ``GOOGLE_API_KEY_FILE``) / ``GOOGLE_BASE_URL``: enable
  the Google Gemini adapter.
- ``MODEL_ROUTES``: a JSON object from a route (an agent name, ``planner`` or
  ``reviewer``) to its model chain, a ``<provider>/<model>`` string or a list
  of them (primary first, then its fallbacks), e.g.
  ``{"planner": "openai/gpt-4o-mini", "developer": ["anthropic/claude-sonnet-4-5",
  "openai/gpt-4o"]}``. Routes not listed use ``DEFAULT_MODEL`` and
  ``FALLBACK_MODEL``.
- ``LLM_CIRCUIT_FAILURES``: consecutive failures (outage, timeout, rate limit,
  rejected credentials, unusable answer) after which a model is skipped for
  ``LLM_CIRCUIT_COOLDOWN_SECONDS``; then one call probes it again. Defaults 5
  and 30; ``LLM_CIRCUIT_FAILURES=0`` turns the circuit breaker off.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping

from pydantic import BaseModel, Field, SecretStr, field_validator

from app.security.secrets import read_secret

from .providers.anthropic import DEFAULT_ANTHROPIC_URL
from .providers.anthropic import DEFAULT_MAX_TOKENS as DEFAULT_ANTHROPIC_MAX_TOKENS
from .providers.google import DEFAULT_GOOGLE_URL
from .providers.ollama import DEFAULT_OLLAMA_URL
from .providers.openai import DEFAULT_OPENAI_URL
from .types import ModelRef

DEFAULT_MODEL = "ollama/llama3.1"
ROUTE_PATTERN = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")


def parse_routes(raw: str) -> dict[str, list[ModelRef]]:
    """``MODEL_ROUTES``: a JSON object from route name to a model or a list of models."""
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"MODEL_ROUTES is not valid JSON: {exc}") from None
    if not isinstance(data, dict):
        raise ValueError("MODEL_ROUTES must be a JSON object")
    routes: dict[str, list[ModelRef]] = {}
    for route, models in data.items():
        refs = [models] if isinstance(models, str) else models
        if not isinstance(refs, list) or not refs or not all(isinstance(m, str) for m in refs):
            raise ValueError(
                f"MODEL_ROUTES[{route!r}] must be a model reference or a non-empty list of them"
            )
        routes[route] = [ModelRef.parse(ref) for ref in refs]
    return routes


class LLMSettings(BaseModel):
    default_model: ModelRef = Field(default_factory=lambda: ModelRef.parse(DEFAULT_MODEL))
    fallback_models: list[ModelRef] = Field(default_factory=list)
    openai_api_key: SecretStr | None = None
    openai_base_url: str = DEFAULT_OPENAI_URL
    ollama_base_url: str = DEFAULT_OLLAMA_URL
    timeout_seconds: float = Field(default=60.0, gt=0)
    anthropic_api_key: SecretStr | None = None
    anthropic_base_url: str = DEFAULT_ANTHROPIC_URL
    anthropic_max_tokens: int = Field(default=DEFAULT_ANTHROPIC_MAX_TOKENS, ge=1)
    google_api_key: SecretStr | None = None
    google_base_url: str = DEFAULT_GOOGLE_URL
    routes: dict[str, list[ModelRef]] = Field(default_factory=dict)
    circuit_failures: int = Field(default=5, ge=0)
    circuit_cooldown_seconds: float = Field(default=30.0, gt=0)

    @field_validator("routes")
    @classmethod
    def _check_routes(cls, routes: dict[str, list[ModelRef]]) -> dict[str, list[ModelRef]]:
        for route, chain in routes.items():
            if not ROUTE_PATTERN.fullmatch(route):
                raise ValueError(
                    f"route name {route!r} must be lower case letters, digits, '_' or '-'"
                )
            if not chain:
                raise ValueError(f"route {route!r} has no model")
        return routes

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> LLMSettings:
        env = os.environ if env is None else env

        def get(key: str) -> str | None:
            value = env.get(key, "").strip()
            return value or None

        values: dict[str, object] = {}
        if model := get("DEFAULT_MODEL"):
            values["default_model"] = ModelRef.parse(model)
        if fallbacks := get("FALLBACK_MODEL"):
            values["fallback_models"] = [
                ModelRef.parse(ref) for ref in fallbacks.split(",") if ref.strip()
            ]
        if key := read_secret("OPENAI_API_KEY", env):
            values["openai_api_key"] = SecretStr(key)
        if url := get("OPENAI_BASE_URL"):
            values["openai_base_url"] = url
        if url := get("OLLAMA_BASE_URL"):
            values["ollama_base_url"] = url
        if timeout := get("LLM_TIMEOUT_SECONDS"):
            values["timeout_seconds"] = float(timeout)
        if key := read_secret("ANTHROPIC_API_KEY", env):
            values["anthropic_api_key"] = SecretStr(key)
        if url := get("ANTHROPIC_BASE_URL"):
            values["anthropic_base_url"] = url
        if max_tokens := get("ANTHROPIC_MAX_TOKENS"):
            values["anthropic_max_tokens"] = int(max_tokens)
        if key := read_secret("GOOGLE_API_KEY", env):
            values["google_api_key"] = SecretStr(key)
        if url := get("GOOGLE_BASE_URL"):
            values["google_base_url"] = url
        if routes := get("MODEL_ROUTES"):
            values["routes"] = parse_routes(routes)
        if failures := get("LLM_CIRCUIT_FAILURES"):
            values["circuit_failures"] = int(failures)
        if cooldown := get("LLM_CIRCUIT_COOLDOWN_SECONDS"):
            values["circuit_cooldown_seconds"] = float(cooldown)
        return cls(**values)
