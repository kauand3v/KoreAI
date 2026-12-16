"""Token consumption and cost: prices, the meter, the ledger, the router and runs."""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from app.agents import AgentRegistry, LLMAgent
from app.core.db import SQLiteDatabase
from app.core.llm import ChatRequest, ChatResponse, Message, ModelRouter, ProviderRegistry, Usage
from app.core.llm.embeddings import Embedder, EmbeddingProvider, EmbeddingResponse
from app.core.llm.pricing import ModelPrice, PriceTable
from app.observability.metrics import Metrics
from app.observability.tracing import Trace, use_trace
from app.observability.usage import (
    InMemoryUsageStore,
    RunCost,
    SQLiteUsageStore,
    UsageMeter,
    current_scope,
    use_usage_scope,
)
from app.orchestration import OrchestrationSettings, Orchestrator, Planner
from tests.llm.conftest import FakeProvider

PRICES = PriceTable(
    {
        "openai/gpt-4o-mini": ModelPrice(input=0.15, output=0.60),
        "ollama/*": ModelPrice(input=0),
    }
)


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


# Prices.


def test_prices_per_million_tokens_with_provider_wildcards():
    assert PRICES.cost("openai", "gpt-4o-mini", 1_000_000, 500_000) == pytest.approx(0.45)
    assert PRICES.cost("ollama", "llama3.1", 123, 456) == 0
    assert PRICES.cost("openai", "gpt-5", 10, 10) is None


def test_prices_come_from_the_environment():
    table = PriceTable.from_env(
        {
            "LLM_PRICES": '{"openai/gpt-4o-mini": {"input": 0.15, "output": 0.6}}',
            "LLM_PRICE_CURRENCY": "EUR",
        }
    )
    assert table.currency == "EUR"
    assert table.price_for("openai", "gpt-4o-mini") == ModelPrice(input=0.15, output=0.6)
    assert PriceTable.from_env({}).prices == {} and PriceTable.from_env({}).currency == "USD"


@pytest.mark.parametrize(
    ("env", "message"),
    [
        ({"LLM_PRICES": "{x"}, "not valid JSON"),
        ({"LLM_PRICES": "[1]"}, "must be a JSON object"),
        ({"LLM_PRICES": '{"gpt-4o": {"input": 1}}'}, "must be '<provider>/<model>'"),
        ({"LLM_PRICES": '{"openai/x": {"input": -1}}'}, "invalid"),
        ({"LLM_PRICES": '{"openai/x": {"input": 1, "cached": 2}}'}, "invalid"),
        ({"LLM_PRICE_CURRENCY": "dollars"}, "three-letter code"),
    ],
)
def test_invalid_prices_stop_startup(env, message):
    with pytest.raises(ValueError, match=message):
        PriceTable.from_env(env)


# The meter and the ledger.


def test_calls_are_recorded_for_the_current_scope():
    metrics = Metrics()
    meter = UsageMeter(PRICES, metrics=metrics, clock=Clock())
    cost = RunCost(currency="USD")

    with use_usage_scope(tenant_id="acme", run_id="r1", cost=cost):
        with use_usage_scope(task_id="t1"):
            meter.record("chat", "openai", "gpt-4o-mini", prompt_tokens=1000, completion_tokens=500)
            assert current_scope().run_id == "r1"
        meter.record("chat", "openai", "gpt-5", prompt_tokens=10)
    meter.record("embedding", "ollama", "nomic", prompt_tokens=50)

    first, second, third = meter.store.records(tenant_id="acme", since=None, until=None) + (
        meter.store.records(tenant_id=None, since=None, until=None)
    )
    assert (first.tenant_id, first.run_id, first.task_id) == ("acme", "r1", "t1")
    assert first.cost == pytest.approx(0.00045)
    assert (second.task_id, second.cost) == (None, None)
    assert (third.kind, third.tenant_id, third.cost) == ("embedding", None, 0)
    assert cost.amount == pytest.approx(0.00045)
    assert (cost.priced_calls, cost.unpriced_calls) == (1, 1)
    sample = metrics.registry.get_sample_value(
        "koreai_llm_cost_total", {"provider": "openai", "model": "gpt-4o-mini"}
    )
    assert sample == pytest.approx(0.00045)


def test_a_ledger_failure_does_not_break_the_call(caplog):
    class Broken(InMemoryUsageStore):
        def add(self, record):
            raise RuntimeError("disk full")

    meter = UsageMeter(PRICES, Broken())
    assert meter.record("chat", "ollama", "llama3.1", prompt_tokens=5) == 0
    assert "usage record not stored" in caplog.text


@pytest.fixture
def ledger():
    db = SQLiteDatabase(":memory:")
    clock = Clock()
    meter = UsageMeter(PRICES, SQLiteUsageStore(db), clock=clock)
    yield meter, clock
    db.close()


def test_summaries_by_model_day_and_run(ledger):
    meter, clock = ledger
    with use_usage_scope(tenant_id="acme", run_id="r1"):
        meter.record("chat", "openai", "gpt-4o-mini", prompt_tokens=1_000_000)
        meter.record("chat", "ollama", "llama3.1", prompt_tokens=100, completion_tokens=10)
    clock.now += timedelta(days=1)
    with use_usage_scope(tenant_id="acme", run_id="r2"):
        meter.record("chat", "openai", "gpt-5", prompt_tokens=7, completion_tokens=3)
    with use_usage_scope(tenant_id="globex", run_id="r3"):
        meter.record("chat", "openai", "gpt-4o-mini", prompt_tokens=1_000_000)

    by_model = meter.summary("acme")
    assert by_model.currency == "USD"
    assert by_model.total.model_dump() == {
        "calls": 3,
        "prompt_tokens": 1_000_107,
        "completion_tokens": 13,
        "cost": pytest.approx(0.15),
        "unpriced_calls": 1,
    }
    assert [g.key for g in by_model.groups] == [
        "openai/gpt-4o-mini",
        "ollama/llama3.1",
        "openai/gpt-5",
    ]
    by_day = meter.summary("acme", group_by="day")
    assert [(g.key, g.calls) for g in by_day.groups] == [("2026-12-16", 2), ("2026-12-17", 1)]
    by_run = meter.summary("acme", group_by="run")
    assert {g.key for g in by_run.groups} == {"r1", "r2"}

    # Time filters; times without a zone are UTC.
    later = meter.summary("acme", since=datetime(2026, 12, 17))
    assert later.total.calls == 1
    earlier = meter.summary("acme", until=datetime(2026, 12, 17, tzinfo=UTC))
    assert earlier.total.calls == 2
    assert meter.summary("initech").total.calls == 0


# The router, the embedder and runs.


def test_the_router_records_each_successful_call_and_its_cost():
    class Answering(FakeProvider):
        async def chat(self, request, model):
            response = await super().chat(request, model)
            return response.model_copy(
                update={"usage": Usage(prompt_tokens=2000, completion_tokens=1000)}
            )

    meter = UsageMeter(PRICES)
    router = ModelRouter(ProviderRegistry([Answering("openai")]), "openai/gpt-4o-mini", usage=meter)
    trace = Trace("t", [])
    with use_trace(trace):
        asyncio.run(router.chat(ChatRequest(messages=[Message(role="user", content="hi")])))

    (record,) = meter.store.records(tenant_id=None, since=None, until=None)
    assert (record.kind, record.prompt_tokens, record.completion_tokens) == ("chat", 2000, 1000)
    assert trace.spans[0].attributes["cost"] == pytest.approx(0.0009)


def test_the_embedder_records_embedding_tokens():
    class Embedding(EmbeddingProvider):
        name = "ollama"

        async def embed(self, texts, model):
            return EmbeddingResponse(
                vectors=[[1.0] for _ in texts],
                provider=self.name,
                model=model,
                usage=Usage(prompt_tokens=4),
            )

    meter = UsageMeter(PRICES)
    embedder = Embedder(Embedding(), "nomic", batch_size=2, usage=meter)
    with use_usage_scope(tenant_id="acme"):
        asyncio.run(embedder.embed(["a", "b", "c"]))

    records = meter.store.records(tenant_id="acme", since=None, until=None)
    assert [(r.kind, r.model, r.prompt_tokens) for r in records] == [
        ("embedding", "nomic", 4),
        ("embedding", "nomic", 4),
    ]


def test_a_run_adds_up_its_cost_and_attributes_every_call():
    class Priced(FakeProvider):
        async def chat(self, request, model):
            system = request.messages[0].content
            content = (
                '{"tasks": [{"id": "t1", "agent": "analyst", "instruction": "do"}]}'
                if "planner" in system.lower()
                else "done"
            )
            return ChatResponse(
                content=content,
                provider=self.name,
                model=model,
                usage=Usage(prompt_tokens=1_000_000, completion_tokens=0),
            )

    meter = UsageMeter(PRICES)
    router = ModelRouter(ProviderRegistry([Priced("openai")]), "openai/gpt-4o-mini", usage=meter)
    orchestrator = Orchestrator(
        AgentRegistry([LLMAgent("analyst", "Analyst.", "You analyse.", router)]),
        Planner(router),
        settings=OrchestrationSettings(review_results=False),
        usage_meter=meter,
    )

    run = asyncio.run(orchestrator.run("objective", tenant_id="acme"))

    assert run.status == "completed", run.error
    assert run.cost.model_dump() == {
        "currency": "USD",
        "amount": pytest.approx(0.30),
        "priced_calls": 2,
        "unpriced_calls": 0,
    }
    planning, task = meter.store.records(tenant_id="acme", since=None, until=None)
    assert (planning.run_id, planning.task_id) == (run.id, None)
    assert (task.run_id, task.task_id) == (run.id, "t1")
