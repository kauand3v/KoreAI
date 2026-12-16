"""Caching of chat answers (model router) and embeddings (embedder)."""

import asyncio
import json
from collections.abc import Sequence

import pytest

from app.agents import AgentError, ReviewerAgent
from app.core.cache import Cache, CacheBackend, CacheError, MemoryCache
from app.core.llm import (
    AllModelsFailedError,
    ChatRequest,
    ChatResponse,
    Embedder,
    EmbeddingProvider,
    EmbeddingResponse,
    LLMProvider,
    Message,
    ModelRouter,
    ProviderRegistry,
    ToolCall,
    Usage,
)
from app.observability.tracing import Trace, use_trace
from app.observability.usage import use_usage_scope
from app.orchestration import Planner, PlanningError


class Counting(LLMProvider):
    name = "ollama"

    def __init__(self, response: ChatResponse | None = None):
        self.calls = 0
        self.response = response

    async def chat(self, request: ChatRequest, model: str) -> ChatResponse:
        self.calls += 1
        if self.response is not None:
            return self.response
        return ChatResponse(
            content=f"answer {self.calls}",
            provider="ollama",
            model=model,
            usage=Usage(prompt_tokens=10, completion_tokens=3),
            finish_reason="stop",
        )


class Recorder:
    def __init__(self):
        self.records = []

    def record(self, kind, provider, model, *, prompt_tokens=0, completion_tokens=0):
        self.records.append((kind, model, prompt_tokens, completion_tokens))
        return None


def ask(text: str = "What is KoreAI?") -> ChatRequest:
    return ChatRequest(messages=[Message(role="user", content=text)])


def router_with(provider, cache, **options) -> ModelRouter:
    return ModelRouter(ProviderRegistry([provider]), "ollama/m", cache=cache, **options)


def memory_cache(name: str = "llm") -> Cache:
    return Cache(MemoryCache(), name, 600)


def test_same_request_of_same_tenant_is_answered_from_the_cache():
    provider, usage = Counting(), Recorder()
    router = router_with(provider, memory_cache(), usage=usage)

    async def scenario():
        with use_usage_scope(tenant_id="acme"):
            first = await router.chat(ask())
            trace = Trace("t")
            with use_trace(trace):
                second = await router.chat(ask())
        return first, second, trace

    first, second, trace = asyncio.run(scenario())
    assert provider.calls == 1
    assert second.content == first.content == "answer 1"
    assert first.usage.total_tokens == 13
    assert second.usage.total_tokens == 0  # nothing was spent
    assert len(usage.records) == 1  # and nothing is charged
    assert trace.spans[0].attributes["cache_hit"] is True


def test_tenants_never_share_answers():
    provider = Counting()
    router = router_with(provider, memory_cache())

    async def scenario():
        with use_usage_scope(tenant_id="acme"):
            a = await router.chat(ask())
        with use_usage_scope(tenant_id="globex"):
            b = await router.chat(ask())
        return a, b

    a, b = asyncio.run(scenario())
    assert (a.content, b.content) == ("answer 1", "answer 2")


def test_any_difference_in_the_request_or_route_is_a_different_entry():
    provider = Counting()
    router = router_with(provider, memory_cache(), routes={"planner": ["ollama/planner"]})

    async def scenario():
        await router.chat(ask())
        await router.chat(ask("Something else?"))
        await router.chat(ChatRequest(messages=ask().messages, temperature=0.1))
        await router.chat(ask(), route="planner")
        await router.chat(ask())  # cached

    asyncio.run(scenario())
    assert provider.calls == 4


@pytest.mark.parametrize(
    "response",
    [
        ChatResponse(
            content="",
            provider="ollama",
            model="m",
            tool_calls=[ToolCall(id="c", name="crm__find", arguments={})],
        ),
        ChatResponse(content="cut sho", provider="ollama", model="m", finish_reason="length"),
    ],
)
def test_tool_calls_and_truncated_answers_are_not_cached(response):
    provider = Counting(response)
    router = router_with(provider, memory_cache())

    async def scenario():
        await router.chat(ask())
        await router.chat(ask())

    asyncio.run(scenario())
    assert provider.calls == 2


def test_an_empty_answer_fails_and_is_not_cached():
    provider = Counting(ChatResponse(content="   ", provider="ollama", model="m"))
    router = router_with(provider, memory_cache())

    async def scenario():
        for _ in range(2):
            with pytest.raises(AllModelsFailedError, match="empty answer"):
                await router.chat(ask())

    asyncio.run(scenario())
    assert provider.calls == 2


def test_without_a_cache_every_request_calls_the_model():
    provider = Counting()
    router = router_with(provider, None)

    async def scenario():
        await router.chat(ask())
        await router.chat(ask())

    asyncio.run(scenario())
    assert provider.calls == 2


class DownBackend(CacheBackend):
    name = "down"

    async def get_many(self, keys):
        raise CacheError("connection refused")

    async def set_many(self, items, ttl_seconds):
        raise CacheError("connection refused")

    async def delete_many(self, keys):
        raise CacheError("connection refused")

    async def ping(self):
        raise CacheError("connection refused")


def test_a_cache_outage_does_not_fail_requests():
    provider = Counting()
    router = router_with(provider, Cache(DownBackend(), "llm", 60))
    response = asyncio.run(router.chat(ask()))
    assert response.content == "answer 1"


def test_an_unusable_cached_answer_is_ignored():
    backend = MemoryCache()
    cache = Cache(backend, "llm", 60)
    provider = Counting()
    router = router_with(provider, cache)
    key = router._cache_key(ask(), router.chain())
    asyncio.run(cache.set(key, {"unexpected": True}))
    assert asyncio.run(router.chat(ask())).content == "answer 1"


# Embeddings


class Embeddings(EmbeddingProvider):
    name = "ollama"

    def __init__(self):
        self.batches: list[list[str]] = []

    async def embed(self, texts: Sequence[str], model: str) -> EmbeddingResponse:
        self.batches.append(list(texts))
        return EmbeddingResponse(
            vectors=[[float(len(t)), 1.0] for t in texts],
            provider="ollama",
            model=model,
            usage=Usage(prompt_tokens=len(texts)),
        )


def test_embedder_sends_only_texts_not_in_the_cache():
    provider, usage = Embeddings(), Recorder()
    cache = memory_cache("embedding")
    embedder = Embedder(provider, "embed", batch_size=2, usage=usage, cache=cache)

    async def scenario():
        with use_usage_scope(tenant_id="acme"):
            first = await embedder.embed(["a", "bb", "ccc"])
            second = await embedder.embed(["bb", "dddd", "a"])
        return first, second

    first, second = asyncio.run(scenario())
    assert provider.batches == [["a", "bb"], ["ccc"], ["dddd"]]
    assert first.vectors == [[1.0, 1.0], [2.0, 1.0], [3.0, 1.0]]
    assert second.vectors == [[2.0, 1.0], [4.0, 1.0], [1.0, 1.0]]  # input order kept
    assert second.usage.prompt_tokens == 1  # only "dddd" was embedded
    assert [r[2] for r in usage.records] == [2, 1, 1]


def test_embedding_cache_is_per_tenant_and_per_model():
    provider = Embeddings()
    cache = memory_cache("embedding")
    small = Embedder(provider, "small", cache=cache)
    large = Embedder(provider, "large", cache=cache)

    async def scenario():
        with use_usage_scope(tenant_id="acme"):
            await small.embed(["x"])
            await large.embed(["x"])
        with use_usage_scope(tenant_id="globex"):
            await small.embed(["x"])
        with use_usage_scope(tenant_id="acme"):
            await small.embed_query("x")  # cached

    asyncio.run(scenario())
    assert len(provider.batches) == 3


def test_corrupt_cached_vectors_are_embedded_again():
    provider = Embeddings()
    cache = memory_cache("embedding")
    embedder = Embedder(provider, "m", cache=cache)
    asyncio.run(embedder.embed(["x"]))
    for key in list(cache.backend._entries):
        cache.backend._entries[key] = (float("inf"), b'["oops", true]')
    result = asyncio.run(embedder.embed(["x"]))
    assert result.vectors == [[1.0, 1.0]]
    assert len(provider.batches) == 2


def test_embedder_works_when_the_cache_is_down():
    provider = Embeddings()
    embedder = Embedder(provider, "m", cache=Cache(DownBackend(), "embedding", 60))
    assert asyncio.run(embedder.embed(["x", "yy"])).vectors == [[1.0, 1.0], [2.0, 1.0]]


# Answers found unusable are forgotten


class Scripted(LLMProvider):
    name = "ollama"

    def __init__(self, *replies: str):
        self.replies = list(replies)
        self.calls = 0

    async def chat(self, request: ChatRequest, model: str) -> ChatResponse:
        self.calls += 1
        return ChatResponse(
            content=self.replies.pop(0), provider="ollama", model=model, finish_reason="stop"
        )


def test_a_forgotten_answer_is_asked_again():
    provider = Counting()
    router = router_with(provider, memory_cache(), routes={"planner": ["ollama/m"]})
    planner = router.for_route("planner")

    async def scenario():
        await planner.chat(ask())
        await planner.chat(ask())  # cached
        await planner.forget(ask())
        await planner.chat(ask())

    asyncio.run(scenario())
    assert provider.calls == 2


def test_forgetting_without_a_cache_does_nothing():
    asyncio.run(router_with(Counting(), None).forget(ask()))


def test_an_invalid_plan_is_not_replayed_from_the_cache():
    plan = json.dumps(
        {"tasks": [{"id": "a", "agent": "analyst", "instruction": "Analyse", "depends_on": []}]}
    )
    provider = Scripted("not json", "still not json", plan, plan)
    planner = Planner(router_with(provider, memory_cache()))
    agents = [("analyst", "Analyses data.")]

    with pytest.raises(PlanningError):
        asyncio.run(planner.plan("o", agents, max_tasks=4))
    # The same objective asks the model again instead of replaying both
    # invalid answers.
    result, _ = asyncio.run(planner.plan("o", agents, max_tasks=4))
    assert [task.id for task in result.tasks] == ["a"]
    assert provider.calls == 3


def test_an_invalid_verdict_is_not_replayed_from_the_cache():
    verdict = json.dumps({"approved": True, "summary": "Complete.", "issues": []})
    provider = Scripted("looks good to me", verdict)
    reviewer = ReviewerAgent(router_with(provider, memory_cache()))

    with pytest.raises(AgentError, match="invalid verdict"):
        asyncio.run(reviewer.review("o", "r"))
    assert asyncio.run(reviewer.review("o", "r")).verdict.approved
    assert provider.calls == 2


def test_answers_refused_by_the_cache_guard_are_not_stored():
    provider = Counting()
    router = router_with(provider, memory_cache(), may_cache=lambda text: "answer" not in text)

    async def scenario():
        await router.chat(ask())
        await router.chat(ask())

    asyncio.run(scenario())
    assert provider.calls == 2
