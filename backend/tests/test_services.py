"""Wiring of the default services from environment variables (no network)."""

import asyncio

import pytest

from app.agents import KnowledgeAgent
from app.core.config import Settings
from app.knowledge import QdrantVectorStore
from app.main import default_services
from app.memory import SQLiteRunStore

KEY = "k" * 40


def settings(tmp_path, **flags) -> Settings:
    return Settings(
        _env_file=None,
        runs_api_enabled=True,
        runs_api_key=KEY,
        sqlite_path=str(tmp_path / "data" / "koreai.db"),
        **flags,
    )


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for key in (
        "DEFAULT_MODEL",
        "FALLBACK_MODEL",
        "OPENAI_API_KEY",
        "EMBEDDING_MODEL",
        "BROWSER_ALLOWED_DOMAINS",
        "QDRANT_URL",
        "QDRANT_COLLECTION",
    ):
        monkeypatch.delenv(key, raising=False)


def test_phase_2_services_by_default(tmp_path):
    services = default_services(settings(tmp_path))

    assert services.knowledge is None and services.conversations is None
    assert not isinstance(services.orchestrator.agents.get("researcher"), KnowledgeAgent)
    assert not isinstance(services.orchestrator.store, SQLiteRunStore)
    assert not (tmp_path / "data").exists()
    asyncio.run(services.close())


def test_memory_and_knowledge_are_wired_from_env(tmp_path, monkeypatch):
    monkeypatch.setenv("QDRANT_URL", "http://qdrant.internal:6333")
    monkeypatch.setenv("QDRANT_COLLECTION", "docs")
    services = default_services(settings(tmp_path, memory_enabled=True, knowledge_enabled=True))

    orchestrator = services.orchestrator
    assert isinstance(orchestrator.agents.get("researcher"), KnowledgeAgent)
    assert isinstance(orchestrator.store, SQLiteRunStore)
    assert orchestrator.memory is services.conversations
    assert isinstance(services.knowledge.store, QdrantVectorStore)
    assert services.knowledge.store.collection == "docs"
    assert services.knowledge.embedder.model_ref == "ollama/nomic-embed-text"
    assert (tmp_path / "data" / "koreai.db").exists()
    asyncio.run(services.close())


def test_an_embedding_model_without_its_provider_fails_at_startup(tmp_path, monkeypatch):
    from app.core.llm import ConfigurationError

    monkeypatch.setenv("EMBEDDING_MODEL", "openai/text-embedding-3-small")
    with pytest.raises(ConfigurationError, match="openai"):
        default_services(settings(tmp_path, knowledge_enabled=True))
