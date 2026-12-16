"""Application settings loaded from environment variables.

Only settings that the current code uses live here. Other modules (for example
the model provider abstraction) may define their own settings classes.
"""

from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app import __version__


class Settings(BaseSettings):
    """Core backend settings. Each field maps to an upper-case env var."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "KoreAI"
    service_name: str = "koreai-backend"
    app_version: str = __version__
    environment: Literal["development", "test", "production"] = "development"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"

    # HTTP access to the agent runtime (/api/v1/runs). Off by default: every
    # request spends LLM tokens, and there is no user authentication before
    # Phase 5. When on, a shared API key is required on every request.
    runs_api_enabled: bool = False
    runs_api_key: SecretStr | None = None
    runs_api_max_active: int = Field(default=10, ge=1)

    # Phase 3. Both build on the runs API and use its key.
    # MEMORY_ENABLED: conversations (/api/v1/conversations) and task memory
    # (runs kept in SQLite). KNOWLEDGE_ENABLED: documents and search
    # (/api/v1/knowledge) and document retrieval for the Researcher; needs
    # Qdrant and an embedding model (see app.knowledge.config).
    memory_enabled: bool = False
    knowledge_enabled: bool = False
    # SQLite file for the document registry, conversations and runs.
    sqlite_path: str = "data/koreai.db"

    # Phase 4. TOOLS_ENABLED: agents may call the tools granted to them in the
    # tools file (app.tools.config), approval requests are kept in SQLite and
    # decided through /api/v1/approvals (same API key) or Slack. Builds on the
    # runs API.
    tools_enabled: bool = False

    @field_validator("log_level", mode="before")
    @classmethod
    def _normalize_log_level(cls, value: object) -> object:
        return value.upper() if isinstance(value, str) else value

    @model_validator(mode="after")
    def _runs_api_needs_key(self) -> "Settings":
        if self.runs_api_enabled:
            key = self.runs_api_key.get_secret_value() if self.runs_api_key else ""
            if len(key) < 32:
                raise ValueError(
                    "RUNS_API_ENABLED requires RUNS_API_KEY with at least 32 characters"
                )
        for flag, enabled in (
            ("MEMORY_ENABLED", self.memory_enabled),
            ("KNOWLEDGE_ENABLED", self.knowledge_enabled),
            ("TOOLS_ENABLED", self.tools_enabled),
        ):
            if enabled and not self.runs_api_enabled:
                raise ValueError(f"{flag} requires RUNS_API_ENABLED (it uses the same API key)")
        return self


@lru_cache
def get_settings() -> Settings:
    """Return the process-wide settings instance."""
    return Settings()
