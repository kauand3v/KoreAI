"""Model provider abstraction (KoreAI spec, "Model and Provider Abstraction").

Embeddings for document retrieval: :class:`EmbeddingProvider` (implemented by
the Ollama and OpenAI adapters) and :class:`Embedder` / :func:`build_embedder`.

Typical use::

    router = build_router(LLMSettings.from_env())
    response = await router.chat(ChatRequest(messages=[Message(role="user", content="Hi")]))
    await router.registry.aclose()
"""

from __future__ import annotations

from collections.abc import Callable

from app.core.cache import Cache

from .base import LLMProvider
from .circuit import CircuitBreakers, CircuitState, Ticket
from .config import LLMSettings
from .embeddings import (
    Embedder,
    EmbeddingProvider,
    EmbeddingResponse,
    EmbeddingResult,
    build_embedder,
)
from .errors import (
    AllModelsFailedError,
    AuthenticationError,
    ConfigurationError,
    InvalidRequestError,
    LLMError,
    ProviderError,
    ProviderResponseError,
    ProviderUnavailableError,
    RateLimitError,
    is_transient,
)
from .providers.anthropic import AnthropicProvider
from .providers.google import GoogleProvider
from .providers.ollama import OllamaProvider
from .providers.openai import OpenAIProvider
from .router import CircuitOpenError, ModelRouter, ProviderRegistry, RoutedClient, circuit_logger
from .types import (
    ChatRequest,
    ChatResponse,
    Message,
    ModelRef,
    ToolCall,
    ToolDefinition,
    Usage,
)


def build_registry(settings: LLMSettings) -> ProviderRegistry:
    """Register every provider the settings make usable.

    Ollama needs no credentials, so it is always registered; OpenAI,
    Anthropic and Google only when their API key is set.
    """
    registry = ProviderRegistry()
    registry.register(OllamaProvider(settings.ollama_base_url, timeout=settings.timeout_seconds))
    if settings.openai_api_key is not None:
        registry.register(
            OpenAIProvider(
                settings.openai_api_key.get_secret_value(),
                settings.openai_base_url,
                timeout=settings.timeout_seconds,
            )
        )
    if settings.anthropic_api_key is not None:
        registry.register(
            AnthropicProvider(
                settings.anthropic_api_key.get_secret_value(),
                settings.anthropic_base_url,
                timeout=settings.timeout_seconds,
                default_max_tokens=settings.anthropic_max_tokens,
            )
        )
    if settings.google_api_key is not None:
        registry.register(
            GoogleProvider(
                settings.google_api_key.get_secret_value(),
                settings.google_base_url,
                timeout=settings.timeout_seconds,
            )
        )
    return registry


def build_router(
    settings: LLMSettings,
    *,
    cache: Cache | None = None,
    may_cache: Callable[[str], bool] | None = None,
) -> ModelRouter:
    """The router for ``settings``: routes, fallback chain and circuit breakers
    (unless ``LLM_CIRCUIT_FAILURES=0``); ``cache`` caches final answers whose
    text ``may_cache`` accepts."""
    breakers = (
        CircuitBreakers(
            settings.circuit_failures,
            settings.circuit_cooldown_seconds,
            on_change=circuit_logger,
        )
        if settings.circuit_failures > 0
        else None
    )
    return ModelRouter(
        build_registry(settings),
        settings.default_model,
        settings.fallback_models,
        routes=settings.routes,
        breakers=breakers,
        cache=cache,
        may_cache=may_cache,
    )


__all__ = [
    "AllModelsFailedError",
    "AnthropicProvider",
    "AuthenticationError",
    "ChatRequest",
    "ChatResponse",
    "CircuitBreakers",
    "CircuitOpenError",
    "CircuitState",
    "ConfigurationError",
    "Embedder",
    "EmbeddingProvider",
    "EmbeddingResponse",
    "EmbeddingResult",
    "GoogleProvider",
    "InvalidRequestError",
    "LLMError",
    "LLMProvider",
    "LLMSettings",
    "Message",
    "ModelRef",
    "ModelRouter",
    "OllamaProvider",
    "OpenAIProvider",
    "ProviderError",
    "ProviderRegistry",
    "ProviderResponseError",
    "ProviderUnavailableError",
    "RateLimitError",
    "RoutedClient",
    "Ticket",
    "ToolCall",
    "ToolDefinition",
    "Usage",
    "build_embedder",
    "build_registry",
    "build_router",
    "circuit_logger",
    "is_transient",
]
