"""Application settings loaded from environment variables.

Only settings that the current code uses live here. Other modules (for example
the model provider abstraction) may define their own settings classes.
"""

import os
from functools import lru_cache
from typing import Any, Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic.fields import FieldInfo
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)

from app import __version__
from app.security.secrets import FILE_SUFFIX, SecretError, read_secret_file, remember

#: Settings fields that are secrets: each can also be read from ``<NAME>_FILE``.
SECRET_FIELDS = ("runs_api_key", "metrics_token")


class _SecretFilesSource(PydanticBaseSettingsSource):
    """``RUNS_API_KEY_FILE`` and ``METRICS_TOKEN_FILE``: secrets read from files."""

    def get_field_value(self, field: FieldInfo, field_name: str) -> tuple[Any, str, bool]:
        return None, field_name, False

    def __call__(self) -> dict[str, Any]:
        values: dict[str, Any] = {}
        for field in SECRET_FIELDS:
            name = field.upper()
            path = os.environ.get(name + FILE_SUFFIX, "").strip()
            if not path:
                continue
            if os.environ.get(name, "").strip():
                raise SecretError(f"set {name} or {name}{FILE_SUFFIX}, not both")
            values[field] = read_secret_file(path, name=name)
        return values


class Settings(BaseSettings):
    """Core backend settings. Each field maps to an upper-case env var."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "KoreAI"
    service_name: str = "koreai-backend"
    app_version: str = __version__
    environment: Literal["development", "test", "production"] = "development"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"

    # HTTP access to the agent runtime (/api/v1/runs) and the APIs built on it.
    # Off by default: every run spends LLM tokens.
    runs_api_enabled: bool = False
    runs_api_max_active: int = Field(default=10, ge=1)
    # Execution boundary per tenant: runs one tenant may have in flight
    # (empty: only RUNS_API_MAX_ACTIVE applies).
    runs_max_active_per_tenant: int | None = Field(default=None, ge=1)

    # Phase 5. AUTH_MODE: "api_keys" (one key per user or service, bound to a
    # tenant; see app.security) or "shared_key" (one RUNS_API_KEY, tenant named
    # by the caller; refused in production). RUNS_API_KEY can also be read from
    # RUNS_API_KEY_FILE.
    auth_mode: Literal["shared_key", "api_keys"] = "shared_key"
    runs_api_key: SecretStr | None = None

    # Phase 5. GET /metrics in the Prometheus format, behind METRICS_TOKEN
    # (Authorization: Bearer; at least 32 characters; or METRICS_TOKEN_FILE).
    metrics_enabled: bool = False
    metrics_token: SecretStr | None = None

    # Phase 3. Both build on the runs API and use its authentication.
    # MEMORY_ENABLED: conversations (/api/v1/conversations) and task memory
    # (runs kept in SQLite). KNOWLEDGE_ENABLED: documents and search
    # (/api/v1/knowledge) and document retrieval for the Researcher; needs
    # Qdrant and an embedding model (see app.knowledge.config).
    memory_enabled: bool = False
    knowledge_enabled: bool = False
    # SQLite file for API keys, the audit log, documents, conversations, runs
    # and approvals.
    sqlite_path: str = "data/koreai.db"

    # Phase 6. When the server stops, runs and document ingestions in progress
    # get SHUTDOWN_GRACE_SECONDS to finish before they are cancelled (0: cancel
    # at once). Keep it below the platform's stop timeout (Kubernetes
    # terminationGracePeriodSeconds, Compose stop_grace_period).
    shutdown_grace_seconds: float = Field(default=20.0, ge=0, le=3600)

    # Phase 4. TOOLS_ENABLED: agents may call the tools granted to them in the
    # tools file (app.tools.config), approval requests are kept in SQLite and
    # decided through /api/v1/approvals or Slack. Builds on the runs API.
    tools_enabled: bool = False

    # Phase 7.0. MULTIMODAL_ENABLED: build the multimodal foundation
    # (app.multimodal: temporary media storage, consent records, media usage,
    # speech-to-text interface). It adds no route by itself. Builds on the
    # runs API (same authentication).
    multimodal_enabled: bool = False

    # Phase 7.1. VOICE_ENABLED: audio upload and transcription under
    # /api/v1/audio (app.api.routes.audio). Needs MULTIMODAL_ENABLED and a
    # speech model (STT_MODEL).
    voice_enabled: bool = False

    # Phase 7.2a. ATTACHMENTS_ENABLED: image attachments under
    # /api/v1/attachments (app.api.routes.attachments): upload, sanitise,
    # keep for ATTACHMENTS_RETENTION_DAYS. Needs MULTIMODAL_ENABLED.
    attachments_enabled: bool = False

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        # The file source comes before the environment: compose passes unset
        # variables as empty strings, which must not hide <NAME>_FILE (both
        # set to a value is refused by the source).
        return (
            init_settings,
            _SecretFilesSource(settings_cls),
            env_settings,
            dotenv_settings,
            file_secret_settings,
        )

    @field_validator("runs_max_active_per_tenant", mode="before")
    @classmethod
    def _blank_is_unset(cls, value: object) -> object:
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("log_level", mode="before")
    @classmethod
    def _normalize_log_level(cls, value: object) -> object:
        return value.upper() if isinstance(value, str) else value

    @model_validator(mode="after")
    def _check(self) -> "Settings":
        for secret in (self.runs_api_key, self.metrics_token):
            remember(secret.get_secret_value() if secret else None)
        if self.runs_api_enabled and self.auth_mode == "shared_key":
            key = self.runs_api_key.get_secret_value() if self.runs_api_key else ""
            if len(key) < 32:
                raise ValueError(
                    "RUNS_API_ENABLED with AUTH_MODE=shared_key requires RUNS_API_KEY with at "
                    "least 32 characters"
                )
            if self.environment == "production":
                raise ValueError(
                    "AUTH_MODE=shared_key lets any key holder act for any tenant and is not "
                    "allowed with ENVIRONMENT=production: use AUTH_MODE=api_keys"
                )
        if self.metrics_enabled:
            token = self.metrics_token.get_secret_value() if self.metrics_token else ""
            if len(token) < 32:
                raise ValueError(
                    "METRICS_ENABLED requires METRICS_TOKEN with at least 32 characters"
                )
        for flag, enabled in (
            ("MEMORY_ENABLED", self.memory_enabled),
            ("KNOWLEDGE_ENABLED", self.knowledge_enabled),
            ("TOOLS_ENABLED", self.tools_enabled),
            ("MULTIMODAL_ENABLED", self.multimodal_enabled),
        ):
            if enabled and not self.runs_api_enabled:
                raise ValueError(
                    f"{flag} requires RUNS_API_ENABLED (it uses the same authentication)"
                )
        if self.voice_enabled and not self.multimodal_enabled:
            raise ValueError("VOICE_ENABLED requires MULTIMODAL_ENABLED")
        if self.attachments_enabled and not self.multimodal_enabled:
            raise ValueError("ATTACHMENTS_ENABLED requires MULTIMODAL_ENABLED")
        return self


@lru_cache
def get_settings() -> Settings:
    """Return the process-wide settings instance."""
    return Settings()
