import asyncio

import pytest

from app.core.llm import ConfigurationError, LLMSettings, build_registry, build_router


def test_defaults_without_env():
    settings = LLMSettings.from_env({})
    assert str(settings.default_model) == "ollama/llama3.1"
    assert settings.fallback_models == []
    assert settings.openai_api_key is None


def test_reads_env():
    settings = LLMSettings.from_env(
        {
            "DEFAULT_MODEL": "openai/gpt-4o-mini",
            "FALLBACK_MODEL": "ollama/llama3.1, openai/gpt-4o",
            "OPENAI_API_KEY": "sk-test",
            "OLLAMA_BASE_URL": "http://ollama:11434",
            "LLM_TIMEOUT_SECONDS": "15",
        }
    )
    assert str(settings.default_model) == "openai/gpt-4o-mini"
    assert [str(m) for m in settings.fallback_models] == ["ollama/llama3.1", "openai/gpt-4o"]
    assert settings.openai_api_key.get_secret_value() == "sk-test"
    assert "sk-test" not in repr(settings)  # secrets never leak into logs
    assert settings.ollama_base_url == "http://ollama:11434"
    assert settings.timeout_seconds == 15


def test_openai_registered_only_with_key():
    registry = build_registry(LLMSettings.from_env({}))
    assert registry.names() == ["ollama"]
    asyncio.run(registry.aclose())

    registry = build_registry(LLMSettings.from_env({"OPENAI_API_KEY": "sk-test"}))
    assert registry.names() == ["ollama", "openai"]
    asyncio.run(registry.aclose())


def test_router_refuses_openai_model_without_key():
    with pytest.raises(ConfigurationError, match="openai"):
        build_router(LLMSettings.from_env({"DEFAULT_MODEL": "openai/gpt-4o-mini"}))


def test_build_router_from_env():
    router = build_router(
        LLMSettings.from_env(
            {
                "OPENAI_API_KEY": "sk-test",
                "FALLBACK_MODEL": "openai/gpt-4o-mini",
            }
        )
    )
    assert [str(r) for r in router.chain()] == ["ollama/llama3.1", "openai/gpt-4o-mini"]
    asyncio.run(router.registry.aclose())
