import pytest
from pydantic import ValidationError

from app.knowledge import KnowledgeSettings


def test_defaults():
    settings = KnowledgeSettings.from_env({})
    assert str(settings.embedding_model) == "ollama/nomic-embed-text"
    assert settings.qdrant_url == "http://localhost:6333"
    assert (settings.chunk_size, settings.chunk_overlap, settings.top_k) == (1000, 150, 5)
    assert settings.min_score is None and settings.qdrant_api_key is None


def test_from_env():
    settings = KnowledgeSettings.from_env(
        {
            "QDRANT_URL": "http://qdrant:6333",
            "QDRANT_API_KEY": "secret",
            "QDRANT_COLLECTION": "tenant_docs",
            "EMBEDDING_MODEL": "openai/text-embedding-3-small",
            "KNOWLEDGE_CHUNK_SIZE": "800",
            "KNOWLEDGE_CHUNK_OVERLAP": "100",
            "KNOWLEDGE_TOP_K": "8",
            "KNOWLEDGE_MIN_SCORE": "0.3",
            "KNOWLEDGE_MAX_UPLOAD_BYTES": "1000",
            "KNOWLEDGE_MAX_ACTIVE_INGESTIONS": "1",
        }
    )
    assert settings.embedding_model.provider == "openai"
    assert settings.qdrant_api_key.get_secret_value() == "secret"
    assert (settings.chunk_size, settings.chunk_overlap, settings.top_k) == (800, 100, 8)
    assert settings.min_score == 0.3 and settings.max_upload_bytes == 1000


@pytest.mark.parametrize(
    "env",
    [
        {"KNOWLEDGE_CHUNK_SIZE": "300", "KNOWLEDGE_CHUNK_OVERLAP": "300"},
        {"QDRANT_COLLECTION": "bad/name"},
        {"KNOWLEDGE_TOP_K": "0"},
        {"EMBEDDING_MODEL": "no-provider"},
    ],
)
def test_invalid_values_are_rejected(env):
    with pytest.raises((ValidationError, ValueError)):
        KnowledgeSettings.from_env(env)
