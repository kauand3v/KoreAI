"""Model selection and fallback across registered providers."""

from __future__ import annotations

import logging
import time
from collections.abc import Iterable, Sequence

from .base import LLMProvider
from .errors import AllModelsFailedError, ConfigurationError, ProviderError
from .types import ChatRequest, ChatResponse, ModelRef

logger = logging.getLogger(__name__)


class ProviderRegistry:
    """Holds the provider adapters available to the platform, by name."""

    def __init__(self, providers: Iterable[LLMProvider] = ()):
        self._providers: dict[str, LLMProvider] = {}
        for provider in providers:
            self.register(provider)

    def register(self, provider: LLMProvider) -> None:
        if provider.name in self._providers:
            raise ConfigurationError(f"provider {provider.name!r} is already registered")
        self._providers[provider.name] = provider

    def get(self, name: str) -> LLMProvider:
        try:
            return self._providers[name]
        except KeyError:
            available = ", ".join(sorted(self._providers)) or "none"
            raise ConfigurationError(
                f"provider {name!r} is not configured (available: {available})"
            ) from None

    def names(self) -> list[str]:
        return sorted(self._providers)

    async def aclose(self) -> None:
        for provider in self._providers.values():
            await provider.aclose()


class ModelRouter:
    """Selects the model for a request and falls back when a provider fails.

    The chain is: the model asked for (or the default), then each fallback
    model in order, skipping duplicates. A retryable ``ProviderError`` moves to
    the next model; a non-retryable one (e.g. invalid request) is raised as is.
    """

    def __init__(
        self,
        registry: ProviderRegistry,
        default_model: ModelRef | str,
        fallback_models: Sequence[ModelRef | str] = (),
    ):
        self.registry = registry
        self.default_model = _as_ref(default_model)
        self.fallback_models = [_as_ref(m) for m in fallback_models]
        # Fail at startup, not on the first request, if the config names a
        # provider that is not available.
        for ref in (self.default_model, *self.fallback_models):
            registry.get(ref.provider)

    def chain(self, model: ModelRef | str | None = None) -> list[ModelRef]:
        primary = _as_ref(model) if model is not None else self.default_model
        chain: list[ModelRef] = []
        for ref in (primary, *self.fallback_models):
            if ref not in chain:
                chain.append(ref)
        return chain

    async def chat(self, request: ChatRequest, model: ModelRef | str | None = None) -> ChatResponse:
        errors: list[tuple[str, ProviderError]] = []
        for ref in self.chain(model):
            provider = self.registry.get(ref.provider)
            started = time.perf_counter()
            try:
                response = await provider.chat(request, ref.model)
            except ProviderError as exc:
                elapsed_ms = (time.perf_counter() - started) * 1000
                logger.warning(
                    "llm call failed model=%s latency_ms=%.0f retryable=%s error=%s",
                    ref,
                    elapsed_ms,
                    exc.retryable,
                    exc,
                )
                if not exc.retryable:
                    raise
                errors.append((str(ref), exc))
                continue

            elapsed_ms = (time.perf_counter() - started) * 1000
            logger.info(
                "llm call ok model=%s latency_ms=%.0f prompt_tokens=%d "
                "completion_tokens=%d fallback=%s",
                ref,
                elapsed_ms,
                response.usage.prompt_tokens,
                response.usage.completion_tokens,
                bool(errors),
            )
            return response

        raise AllModelsFailedError(errors)


def _as_ref(model: ModelRef | str) -> ModelRef:
    if isinstance(model, ModelRef):
        return model
    try:
        return ModelRef.parse(model)
    except ValueError as exc:
        raise ConfigurationError(str(exc)) from exc
