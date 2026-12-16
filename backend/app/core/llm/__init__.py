"""Model provider abstraction (KoreAI spec, "Model and Provider Abstraction").

Embeddings for document retrieval: :class:`EmbeddingProvider` (implemented by
the Ollama and OpenAI adapters) and :class:`Embedder` / :func:`build_embedder`.

Typical use::

    router = build_router(LLMSettings.from_env())
    response = await router.chat(ChatRequest(messages=[Message(role="user", content="Hi")]))
    await router.registry.aclose()
"""

from __future__ import annotations

from .base import LLMProvider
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
from .providers.ollama import OllamaProvider
from .providers.openai import OpenAIProvider
from .router import ModelRouter, ProviderRegistry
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

    Ollama needs no credentials, so it is always registered; OpenAI only when
    an API key is set.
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
    return registry


def build_router(settings: LLMSettings) -> ModelRouter:
    return ModelRouter(build_registry(settings), settings.default_model, settings.fallback_models)


__all__ = [
    "AllModelsFailedError",
    "AuthenticationError",
    "ChatRequest",
    "ChatResponse",
    "ConfigurationError",
    "Embedder",
    "EmbeddingProvider",
    "EmbeddingResponse",
    "EmbeddingResult",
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
    "ToolCall",
    "ToolDefinition",
    "Usage",
    "build_embedder",
    "build_registry",
    "build_router",
    "is_transient",
]
