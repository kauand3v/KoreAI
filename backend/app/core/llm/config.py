"""LLM settings, read from environment variables.

Variables (see ``.env.example``):

- ``DEFAULT_MODEL``: primary model as ``<provider>/<model>``.
- ``FALLBACK_MODEL``: fallback model(s), comma-separated, tried in order.
- ``OPENAI_API_KEY`` (or ``OPENAI_API_KEY_FILE``) / ``OPENAI_BASE_URL``: enable the
  OpenAI adapter.
- ``OLLAMA_BASE_URL``: Ollama server address.
- ``LLM_TIMEOUT_SECONDS``: per-request timeout for every provider.
"""

from __future__ import annotations

import os
from collections.abc import Mapping

from pydantic import BaseModel, Field, SecretStr

from app.security.secrets import read_secret

from .providers.ollama import DEFAULT_OLLAMA_URL
from .providers.openai import DEFAULT_OPENAI_URL
from .types import ModelRef

DEFAULT_MODEL = "ollama/llama3.1"


class LLMSettings(BaseModel):
    default_model: ModelRef = Field(default_factory=lambda: ModelRef.parse(DEFAULT_MODEL))
    fallback_models: list[ModelRef] = Field(default_factory=list)
    openai_api_key: SecretStr | None = None
    openai_base_url: str = DEFAULT_OPENAI_URL
    ollama_base_url: str = DEFAULT_OLLAMA_URL
    timeout_seconds: float = Field(default=60.0, gt=0)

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
        return cls(**values)
