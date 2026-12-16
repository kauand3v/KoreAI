import asyncio

import pytest

from app.core.llm import (
    AllModelsFailedError,
    ConfigurationError,
    InvalidRequestError,
    ModelRef,
    ModelRouter,
    ProviderRegistry,
    ProviderUnavailableError,
)

from .conftest import FakeProvider


def test_uses_default_model(request_):
    ollama = FakeProvider("ollama")
    router = ModelRouter(ProviderRegistry([ollama]), "ollama/llama3.1")

    response = asyncio.run(router.chat(request_))

    assert response.content == "ollama:llama3.1"
    assert ollama.calls == ["llama3.1"]


def test_explicit_model_overrides_default(request_):
    ollama, openai = FakeProvider("ollama"), FakeProvider("openai")
    router = ModelRouter(ProviderRegistry([ollama, openai]), "ollama/llama3.1")

    response = asyncio.run(router.chat(request_, model="openai/gpt-4o-mini"))

    assert response.provider == "openai"
    assert ollama.calls == []


def test_falls_back_in_order_on_retryable_error(request_):
    down = FakeProvider("ollama", error=ProviderUnavailableError("ollama", "down"))
    openai = FakeProvider("openai")
    router = ModelRouter(
        ProviderRegistry([down, openai]),
        "ollama/llama3.1",
        ["ollama/llama3.1", "openai/gpt-4o-mini", "openai/gpt-4o"],
    )

    response = asyncio.run(router.chat(request_))

    assert response.content == "openai:gpt-4o-mini"
    assert down.calls == ["llama3.1"]  # duplicate fallback entry is skipped
    assert openai.calls == ["gpt-4o-mini"]


def test_non_retryable_error_is_raised_without_fallback(request_):
    bad = FakeProvider("ollama", error=InvalidRequestError("ollama", "bad input", status_code=400))
    openai = FakeProvider("openai")
    router = ModelRouter(ProviderRegistry([bad, openai]), "ollama/m", ["openai/m"])

    with pytest.raises(InvalidRequestError):
        asyncio.run(router.chat(request_))
    assert openai.calls == []


def test_all_models_failed_reports_each_error(request_):
    a = FakeProvider("ollama", error=ProviderUnavailableError("ollama", "down"))
    b = FakeProvider("openai", error=ProviderUnavailableError("openai", "down"))
    router = ModelRouter(ProviderRegistry([a, b]), "ollama/m", ["openai/m"])

    with pytest.raises(AllModelsFailedError) as info:
        asyncio.run(router.chat(request_))
    assert [model for model, _ in info.value.errors] == ["ollama/m", "openai/m"]


def test_unknown_provider_fails_at_startup():
    with pytest.raises(ConfigurationError, match="openai"):
        ModelRouter(ProviderRegistry([FakeProvider("ollama")]), "ollama/m", ["openai/m"])


def test_invalid_model_reference_is_configuration_error():
    with pytest.raises(ConfigurationError):
        ModelRouter(ProviderRegistry([FakeProvider("ollama")]), "llama3")


def test_chain_accepts_model_refs():
    router = ModelRouter(
        ProviderRegistry([FakeProvider("ollama")]), ModelRef.parse("ollama/a"), ["ollama/b"]
    )
    assert [str(r) for r in router.chain()] == ["ollama/a", "ollama/b"]


def test_registry_rejects_duplicates_and_closes_providers():
    provider = FakeProvider("ollama")
    registry = ProviderRegistry([provider])
    with pytest.raises(ConfigurationError):
        registry.register(FakeProvider("ollama"))
    asyncio.run(registry.aclose())
    assert provider.closed
