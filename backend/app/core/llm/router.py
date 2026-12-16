"""Model selection, routing, fallback and response caching across registered providers."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Protocol

from app.core.cache import Cache, cache_key
from app.observability.tracing import span
from app.observability.usage import current_scope

from .base import LLMProvider
from .circuit import CircuitBreakers, CircuitState
from .errors import (
    AllModelsFailedError,
    ConfigurationError,
    ProviderError,
    ProviderResponseError,
    ProviderUnavailableError,
)
from .types import ChatRequest, ChatResponse, ModelRef, Usage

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


class CircuitOpenError(ProviderUnavailableError):
    """The model was skipped: its circuit breaker is open (see :mod:`.circuit`)."""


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
    """Selects the model chain for a request and falls back when a model fails.

    **Chains.** A request on route ``route`` (an agent name, ``planner`` or
    ``reviewer``) uses that route's chain when ``routes`` has one, else the
    default chain: ``default_model`` then ``fallback_models``. A pinned
    ``model`` replaces the chain's first model. Duplicates are skipped.

    **Fallback.** A retryable ``ProviderError`` moves to the next model; a
    non-retryable one (e.g. invalid request) is raised as is. With
    ``breakers`` (:class:`~.circuit.CircuitBreakers`), a model whose breaker
    is open is skipped without being called; if every model of the chain is
    skipped or fails, :class:`~.errors.AllModelsFailedError` is raised (a
    transient failure: the orchestrator may retry the task later).

    **Cache.** With ``cache`` (:class:`app.core.cache.Cache`), a final answer
    (no tool calls, not cut short) is stored under the tenant, the chain and
    the whole request, and the same request of the same tenant gets it back
    without calling a model: no tokens are used, so the answer's usage is 0.

    Every attempt is an ``llm.chat`` span in the current run's trace (so
    fallbacks show as several spans; skipped models and cache hits show as
    attributes) and is reported to ``metrics``. Every successful call is
    recorded by ``usage`` (tokens and cost, per tenant and run).
    """

    def __init__(
        self,
        registry: ProviderRegistry,
        default_model: ModelRef | str,
        fallback_models: Sequence[ModelRef | str] = (),
        *,
        routes: Mapping[str, Sequence[ModelRef | str]] | None = None,
        breakers: CircuitBreakers | None = None,
        cache: Cache | None = None,
        metrics: LLMCallObserver | None = None,
        usage: UsageRecorder | None = None,
        may_cache: Callable[[str], bool] | None = None,
    ):
        self.registry = registry
        self.metrics = metrics
        self.usage = usage
        self.breakers = breakers
        self.cache = cache
        #: A last check on an answer's text before it is stored (the app
        #: passes the Guardian's output rules, so blocked text is never cached).
        self.may_cache = may_cache
        self.default_model = _as_ref(default_model)
        self.fallback_models = [_as_ref(m) for m in fallback_models]
        self.routes: dict[str, list[ModelRef]] = {}
        for route, models in (routes or {}).items():
            chain = [_as_ref(m) for m in models]
            if not chain:
                raise ConfigurationError(f"route {route!r} has no model")
            self.routes[route] = chain
        # Fail at startup, not on the first request, if the config names a
        # provider that is not available.
        for ref in (self.default_model, *self.fallback_models):
            registry.get(ref.provider)
        for chain in self.routes.values():
            for ref in chain:
                registry.get(ref.provider)

    def chain(
        self, model: ModelRef | str | None = None, *, route: str | None = None
    ) -> list[ModelRef]:
        configured = self.routes.get(route) if route is not None else None
        if configured is None:
            configured = [self.default_model, *self.fallback_models]
        primary = _as_ref(model) if model is not None else configured[0]
        chain: list[ModelRef] = []
        for ref in (primary, *configured[1:]):
            if ref not in chain:
                chain.append(ref)
        return chain

    def for_route(self, route: str) -> RoutedClient:
        """A chat client whose requests use ``route``'s chain (given to each agent)."""
        return RoutedClient(self, route)

    async def chat(
        self,
        request: ChatRequest,
        model: ModelRef | str | None = None,
        *,
        route: str | None = None,
    ) -> ChatResponse:
        chain = self.chain(model, route=route)
        key = self._cache_key(request, chain)
        if key is not None:
            cached = await self._cached(key, route)
            if cached is not None:
                return cached
        response = await self._call_chain(request, chain, route)
        if (
            key is not None
            and _cacheable(response)
            and (self.may_cache is None or self.may_cache(response.content))
        ):
            await self.cache.set(key, response.model_dump(mode="json"))  # type: ignore[union-attr]
        return response

    async def forget(
        self,
        request: ChatRequest,
        model: ModelRef | str | None = None,
        *,
        route: str | None = None,
    ) -> None:
        """Drop the cached answer to ``request``, if any: the caller found it
        unusable (e.g. not valid JSON), so the same request must ask a model
        again instead of replaying it."""
        key = self._cache_key(request, self.chain(model, route=route))
        if key is not None:
            await self.cache.delete(key)  # type: ignore[union-attr]

    async def _call_chain(
        self, request: ChatRequest, chain: list[ModelRef], route: str | None
    ) -> ChatResponse:
        errors: list[tuple[str, ProviderError]] = []
        skipped: list[str] = []
        attempt = 0
        # Tokens of empty answers: billed, so added to the usage the caller sees.
        wasted = Usage()
        for ref in chain:
            ticket = self.breakers.acquire(ref) if self.breakers is not None else None
            if self.breakers is not None and ticket is None:
                wait = self.breakers.retry_in(ref)
                skipped.append(str(ref))
                errors.append(
                    (
                        str(ref),
                        CircuitOpenError(
                            ref.provider,
                            f"circuit open for {ref}: skipped (next probe in {wait:.0f}s)",
                        ),
                    )
                )
                self._skipped(ref)
                logger.info("llm model skipped model=%s reason=circuit_open", ref)
                continue
            attempt += 1
            provider = self.registry.get(ref.provider)
            with span(
                "llm.chat",
                provider=ref.provider,
                model=ref.model,
                attempt=attempt,
                fallback=bool(errors),
                tools=len(request.tools),
                route=route,
                skipped=",".join(skipped) or None,
            ) as attempt_span:
                started = time.perf_counter()
                try:
                    response = await provider.chat(request, ref.model)
                    if not response.tool_calls and not response.content.strip():
                        # No text and no tool call: this model failed the
                        # request (refusals are raised by the adapters), and
                        # the next model is tried.
                        empty = ProviderResponseError(
                            ref.provider,
                            f"empty answer from {ref} (finish reason {response.finish_reason})",
                        )
                        empty.usage = response.usage
                        raise empty
                except ProviderError as exc:
                    if exc.usage.total_tokens:
                        # Billed although unusable (an empty answer, a refusal).
                        self._record_usage(
                            ref, exc.usage.prompt_tokens, exc.usage.completion_tokens
                        )
                        wasted = wasted + exc.usage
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
                    if self.breakers is not None:
                        if exc.retryable:
                            self.breakers.failure(ref, ticket)
                        else:
                            self.breakers.release(ref, ticket)
                    if not exc.retryable:
                        exc.usage = wasted
                        raise
                    errors.append((str(ref), exc))
                    continue
                except BaseException:
                    # Cancelled, or an adapter bug: says nothing about the model.
                    if self.breakers is not None:
                        self.breakers.release(ref, ticket)
                    raise

                if self.breakers is not None:
                    self.breakers.success(ref, ticket)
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
                if wasted.total_tokens:
                    # Recorded per call above; the caller's total includes both.
                    response = response.model_copy(update={"usage": usage + wasted})
                return response

        raise AllModelsFailedError(errors, usage=wasted)

    def _cache_key(self, request: ChatRequest, chain: list[ModelRef]) -> str | None:
        if self.cache is None:
            return None
        return cache_key(
            "chat",
            1,
            current_scope().tenant_id,
            [str(ref) for ref in chain],
            request.model_dump(mode="json"),
        )

    async def _cached(self, key: str, route: str | None) -> ChatResponse | None:
        data = await self.cache.get(key)  # type: ignore[union-attr]
        if data is None:
            return None
        try:
            cached = ChatResponse.model_validate(data)
        except ValueError:
            logger.warning("unusable cached llm answer ignored")
            return None
        # Nothing was spent: the answer's usage is 0, and no usage is recorded.
        response = cached.model_copy(update={"usage": Usage()})
        with span(
            "llm.chat",
            provider=response.provider,
            model=response.model,
            route=route,
            cache_hit=True,
        ):
            logger.info("llm answer from cache model=%s/%s", response.provider, response.model)
        return response

    def _skipped(self, ref: ModelRef) -> None:
        if self.metrics is None:
            return
        hook = getattr(self.metrics, "llm_skipped", None)
        if hook is None:
            return
        try:
            hook(ref.provider, ref.model)
        except Exception:
            logger.exception("llm metrics failed")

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


class RoutedClient:
    """A :class:`ModelRouter` bound to one route; what an agent is given."""

    def __init__(self, router: ModelRouter, route: str):
        self.router = router
        self.route = route

    async def chat(self, request: ChatRequest, model: ModelRef | str | None = None) -> ChatResponse:
        return await self.router.chat(request, model, route=self.route)

    async def forget(self, request: ChatRequest, model: ModelRef | str | None = None) -> None:
        await self.router.forget(request, model, route=self.route)


#: Finish reasons that mean the answer was cut short: never cached.
_TRUNCATED = {"length", "max_tokens", "MAX_TOKENS"}


def _cacheable(response: ChatResponse) -> bool:
    return (
        not response.tool_calls
        and bool(response.content.strip())
        and response.finish_reason not in _TRUNCATED
    )


def circuit_logger(ref: ModelRef, state: CircuitState) -> None:
    """Default ``on_change`` of the app's breakers: log every state change."""
    level = logging.WARNING if state is CircuitState.OPEN else logging.INFO
    logger.log(level, "llm circuit %s model=%s", state.value, ref)


def _as_ref(model: ModelRef | str) -> ModelRef:
    if isinstance(model, ModelRef):
        return model
    try:
        return ModelRef.parse(model)
    except ValueError as exc:
        raise ConfigurationError(str(exc)) from exc
