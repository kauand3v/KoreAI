"""Knowledge layer settings, read from environment variables.

- ``QDRANT_URL`` / ``QDRANT_API_KEY`` / ``QDRANT_COLLECTION``: vector database.
- ``EMBEDDING_MODEL``: ``<provider>/<model>`` used to embed chunks and queries.
- ``EMBEDDING_BATCH_SIZE``: texts per embedding request.
- ``KNOWLEDGE_CHUNK_SIZE`` / ``KNOWLEDGE_CHUNK_OVERLAP``: chunk length and
  overlap, in characters.
- ``KNOWLEDGE_MAX_UPLOAD_BYTES`` / ``KNOWLEDGE_MAX_PAGES`` /
  ``KNOWLEDGE_MAX_CHUNKS``: limits per document.
- ``KNOWLEDGE_MAX_ACTIVE_INGESTIONS``: documents processed at the same time.
- ``KNOWLEDGE_TOP_K`` / ``KNOWLEDGE_MIN_SCORE``: passages retrieved per query
  and the lowest similarity score kept (none by default).
"""

from __future__ import annotations

import os
from collections.abc import Mapping

from pydantic import BaseModel, Field, SecretStr, field_validator, model_validator

from app.core.llm import ModelRef
from app.security.secrets import read_secret

DEFAULT_EMBEDDING_MODEL = "ollama/nomic-embed-text"


class KnowledgeSettings(BaseModel):
    qdrant_url: str = "http://localhost:6333"
    qdrant_api_key: SecretStr | None = None
    qdrant_collection: str = Field(default="koreai_chunks", pattern=r"^[A-Za-z0-9_-]{1,64}$")
    qdrant_timeout_seconds: float = Field(default=10.0, gt=0)
    embedding_model: ModelRef = Field(
        default_factory=lambda: ModelRef.parse(DEFAULT_EMBEDDING_MODEL)
    )
    embedding_batch_size: int = Field(default=32, ge=1, le=512)
    chunk_size: int = Field(default=1000, ge=200, le=8000)
    chunk_overlap: int = Field(default=150, ge=0)
    max_upload_bytes: int = Field(default=20 * 1024 * 1024, gt=0)
    max_pages: int = Field(default=500, ge=1)
    max_chunks: int = Field(default=5000, ge=1)
    max_active_ingestions: int = Field(default=2, ge=1)
    top_k: int = Field(default=5, ge=1, le=20)
    min_score: float | None = None

    @field_validator("embedding_model", mode="before")
    @classmethod
    def _parse_model(cls, value: object) -> object:
        return ModelRef.parse(value) if isinstance(value, str) else value

    @model_validator(mode="after")
    def _overlap_below_size(self) -> KnowledgeSettings:
        if self.chunk_overlap >= self.chunk_size:
            raise ValueError("KNOWLEDGE_CHUNK_OVERLAP must be smaller than KNOWLEDGE_CHUNK_SIZE")
        return self

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> KnowledgeSettings:
        env = os.environ if env is None else env
        keys = {
            "qdrant_url": "QDRANT_URL",
            "qdrant_collection": "QDRANT_COLLECTION",
            "qdrant_timeout_seconds": "QDRANT_TIMEOUT_SECONDS",
            "embedding_model": "EMBEDDING_MODEL",
            "embedding_batch_size": "EMBEDDING_BATCH_SIZE",
            "chunk_size": "KNOWLEDGE_CHUNK_SIZE",
            "chunk_overlap": "KNOWLEDGE_CHUNK_OVERLAP",
            "max_upload_bytes": "KNOWLEDGE_MAX_UPLOAD_BYTES",
            "max_pages": "KNOWLEDGE_MAX_PAGES",
            "max_chunks": "KNOWLEDGE_MAX_CHUNKS",
            "max_active_ingestions": "KNOWLEDGE_MAX_ACTIVE_INGESTIONS",
            "top_k": "KNOWLEDGE_TOP_K",
            "min_score": "KNOWLEDGE_MIN_SCORE",
        }
        values: dict[str, object] = {
            field: value for field, key in keys.items() if (value := env.get(key, "").strip())
        }
        if secret := read_secret("QDRANT_API_KEY", env):
            values["qdrant_api_key"] = secret
        return cls.model_validate(values)
