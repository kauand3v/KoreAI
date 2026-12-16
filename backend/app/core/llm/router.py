"""Model selection and fallback across registered providers."""

from __future__ import annotations

import logging
import time
from collections.abc import Iterable, Sequence
from typing import Protocol

from app.observability.tracing import span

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


class LLMCallObserver(Protocol):
    """Receives one report per model attempt (:class:`app.observability.Metrics`)."""

    def llm_call(
        self,
        provider: str,
        model: str,
        *,
        ok: bool,
        seconds: float,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
    ) -> None: ...


class UsageRecorder(Protocol):
    """Records successful calls for cost tracking (:class:`app.observability.usage.UsageMeter`)."""

    def record(
        self,
        kind: str,
        provider: str,
        model: str,
        *,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
    ) -> float | None: ...


class ModelRouter:
    """Selects the model for a request and falls back when a provider fails.

    The chain is: the model asked for (or the default), then each fallback
    model in order, skipping duplicates. A retryable ``ProviderError`` moves to
    the next model; a non-retryable one (e.g. invalid request) is raised as is.

    Every attempt is an ``llm.chat`` span in the current run's trace (so
    fallbacks show as several spans) and is reported to ``metrics``. Every
    successful call is recorded by ``usage`` (tokens and cost, per tenant and
    run).
    """

    def __init__(
        self,
        registry: ProviderRegistry,
        default_model: ModelRef | str,
        fallback_models: Sequence[ModelRef | str] = (),
        *,
        metrics: LLMCallObserver | None = None,
        usage: UsageRecorder | None = None,
    ):
        self.registry = registry
        self.metrics = metrics
        self.usage = usage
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
        for attempt, ref in enumerate(self.chain(model), start=1):
            provider = self.registry.get(ref.provider)
            with span(
                "llm.chat",
                provider=ref.provider,
                model=ref.model,
                attempt=attempt,
                fallback=bool(errors),
                tools=len(request.tools),
            ) as attempt_span:
                started = time.perf_counter()
                try:
                    response = await provider.chat(request, ref.model)
                except ProviderError as exc:
                    elapsed = time.perf_counter() - started
                    attempt_span.fail(str(exc))
                    attempt_span.set(retryable=exc.retryable)
                    self._observe(ref, ok=False, seconds=elapsed)
                    logger.warning(
                        "llm call failed model=%s latency_ms=%.0f retryable=%s error=%s",
                        ref,
                        elapsed * 1000,
                        exc.retryable,
                        exc,
                    )
                    if not exc.retryable:
                        raise
                    errors.append((str(ref), exc))
                    continue

                elapsed = time.perf_counter() - started
                usage = response.usage
                attempt_span.set(
                    prompt_tokens=usage.prompt_tokens,
                    completion_tokens=usage.completion_tokens,
                    finish_reason=response.finish_reason,
                    tool_calls=len(response.tool_calls),
                )
                self._observe(
                    ref,
                    ok=True,
                    seconds=elapsed,
                    prompt_tokens=usage.prompt_tokens,
                    completion_tokens=usage.completion_tokens,
                )
                cost = self._record_usage(ref, usage.prompt_tokens, usage.completion_tokens)
                if cost is not None:
                    attempt_span.set(cost=cost)
                logger.info(
                    "llm call ok model=%s latency_ms=%.0f prompt_tokens=%d "
                    "completion_tokens=%d fallback=%s",
                    ref,
                    elapsed * 1000,
                    usage.prompt_tokens,
                    usage.completion_tokens,
                    bool(errors),
                )
                return response

        raise AllModelsFailedError(errors)

    def _record_usage(
        self, ref: ModelRef, prompt_tokens: int, completion_tokens: int
    ) -> float | None:
        if self.usage is None:
            return None
        try:
            return self.usage.record(
                "chat",
                ref.provider,
                ref.model,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
            )
        except Exception:
            logger.exception("usage recording failed")
            return None

    def _observe(
        self,
        ref: ModelRef,
        *,
        ok: bool,
        seconds: float,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
    ) -> None:
        if self.metrics is None:
            return
        try:
            self.metrics.llm_call(
                ref.provider,
                ref.model,
                ok=ok,
                seconds=seconds,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
            )
        except Exception:
            logger.exception("llm metrics failed")


def _as_ref(model: ModelRef | str) -> ModelRef:
    if isinstance(model, ModelRef):
        return model
    try:
        return ModelRef.parse(model)
    except ValueError as exc:
        raise ConfigurationError(str(exc)) from exc
