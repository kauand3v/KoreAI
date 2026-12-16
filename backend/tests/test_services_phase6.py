"""Phase 6 wiring of the default services: routes, breakers, cache, readiness, drain."""

import asyncio
import threading

import pytest

from app.core.cache import MemoryCache
from app.core.config import Settings
from app.core.llm import RoutedClient
from app.main import default_services
from app.observability.metrics import Metrics

KEY = "k" * 40

PHASE6_ENV = (
    "MODEL_ROUTES",
    "ANTHROPIC_API_KEY",
    "GOOGLE_API_KEY",
    "LLM_CIRCUIT_FAILURES",
    "LLM_CIRCUIT_COOLDOWN_SECONDS",
    "CACHE_BACKEND",
    "REDIS_URL",
    "LLM_CACHE_TTL_SECONDS",
    "EMBEDDING_CACHE_TTL_SECONDS",
    "DEFAULT_MODEL",
    "FALLBACK_MODEL",
    "OPENAI_API_KEY",
    "EMBEDDING_MODEL",
    "BROWSER_ALLOWED_DOMAINS",
    "TENANT_PERMISSIONS_PATH",
    "SLACK_BOT_TOKEN",
    "SLACK_EVENTS_ENABLED",
    "SLACK_APPROVALS_CHANNEL",
)


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for key in PHASE6_ENV:
        monkeypatch.delenv(key, raising=False)


def settings(tmp_path, **flags) -> Settings:
    return Settings(
        _env_file=None,
        runs_api_enabled=True,
        runs_api_key=KEY,
        sqlite_path=str(tmp_path / "koreai.db"),
        **flags,
    )


def run_checks(services) -> dict[str, bool]:
    async def scenario():
        results = {}
        for name, check in services.checks.items():
            try:
                await check.check()
                results[name] = True
            except Exception:
                results[name] = False
        return results

    return asyncio.run(scenario())


def test_defaults_have_breakers_no_cache_and_a_database_check(tmp_path):
    services = default_services(settings(tmp_path))
    router = services.orchestrator.planner._client.router
    assert router.breakers is not None and router.breakers.failure_threshold == 5
    assert router.cache is None
    assert {name: c.required for name, c in services.checks.items()} == {"database": True}
    assert run_checks(services) == {"database": True}
    assert services.drain is not None
    asyncio.run(services.drain(0))
    assert not services.orchestrator.accepting
    asyncio.run(services.close())


def test_answers_the_guardian_blocks_are_never_cached(tmp_path, monkeypatch):
    monkeypatch.setenv("CACHE_BACKEND", "memory")
    monkeypatch.setenv("LLM_CACHE_TTL_SECONDS", "60")
    services = default_services(settings(tmp_path))
    router = services.orchestrator.planner._client.router
    assert router.cache is not None
    # The Guardian fails a task whose output holds a credential; such an
    # answer must not be stored in the cache either.
    assert router.may_cache("The summary is ready.")
    assert not router.may_cache("Use key AKIAIOSFODNN7EXAMPLE to deploy.")
    asyncio.run(services.close())


def test_the_database_check_reads_the_file_without_blocking_the_event_loop(tmp_path):
    services = default_services(settings(tmp_path))
    db = services.api_keys._db
    check = services.checks["database"].check
    held, release = threading.Event(), threading.Event()

    def hold_the_lock():
        with db._lock:  # e.g. a long write on another thread
            held.set()
            release.wait(5)

    async def scenario():
        holder = threading.Thread(target=hold_the_lock)
        holder.start()
        held.wait(5)
        task = asyncio.create_task(check())
        ticks = 0
        for _ in range(5):  # the loop keeps running while the check waits
            await asyncio.sleep(0.01)
            ticks += 1
        assert not task.done()
        release.set()
        await task
        holder.join()
        return ticks

    assert asyncio.run(scenario()) == 5
    asyncio.run(services.close())


def test_every_agent_planner_and_reviewer_get_their_route(tmp_path, monkeypatch):
    monkeypatch.setenv(
        "MODEL_ROUTES", '{"planner": "ollama/small", "developer": ["ollama/coder", "ollama/big"]}'
    )
    services = default_services(settings(tmp_path))
    orchestrator = services.orchestrator

    planner = orchestrator.planner._client
    assert isinstance(planner, RoutedClient) and planner.route == "planner"
    assert orchestrator.reviewer._client.route == "reviewer"
    for name in ("researcher", "analyst", "developer", "creative"):
        assert orchestrator.agents.get(name)._client.route == name
    router = planner.router
    assert [str(r) for r in router.chain(route="developer")] == ["ollama/coder", "ollama/big"]
    assert [str(r) for r in router.chain(route="planner")] == ["ollama/small"]
    assert orchestrator.model_routes() == [
        "analyst",
        "creative",
        "developer",
        "planner",
        "researcher",
        "reviewer",
    ]
    asyncio.run(services.close())


def test_a_route_naming_no_agent_stops_startup(tmp_path, monkeypatch):
    monkeypatch.setenv("MODEL_ROUTES", '{"browser": "ollama/small"}')  # browser is off
    with pytest.raises(ValueError, match="unknown routes: browser"):
        default_services(settings(tmp_path))


def test_a_route_on_a_provider_without_credentials_stops_startup(tmp_path, monkeypatch):
    from app.core.llm import ConfigurationError

    monkeypatch.setenv("MODEL_ROUTES", '{"planner": "anthropic/claude-x"}')
    with pytest.raises(ConfigurationError, match="anthropic"):
        default_services(settings(tmp_path))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    services = default_services(settings(tmp_path))
    assert "anthropic" in services.orchestrator.planner._client.router.registry.names()
    asyncio.run(services.close())


def test_memory_cache_for_answers_and_embeddings(tmp_path, monkeypatch):
    monkeypatch.setenv("CACHE_BACKEND", "memory")
    monkeypatch.setenv("LLM_CACHE_TTL_SECONDS", "120")
    metrics = Metrics()
    services = default_services(settings(tmp_path, knowledge_enabled=True), metrics)

    router = services.orchestrator.planner._client.router
    assert isinstance(router.cache.backend, MemoryCache)
    assert router.cache.ttl_seconds == 120 and router.cache.observer is metrics
    embedder = services.knowledge.embedder
    assert embedder.cache.backend is router.cache.backend
    assert embedder.cache.name == "embedding"
    assert set(services.checks) == {"database", "cache", "vector_store"}
    assert not services.checks["cache"].required
    assert not services.checks["vector_store"].required
    asyncio.run(services.close())


def test_answers_are_not_cached_unless_a_ttl_is_set(tmp_path, monkeypatch):
    monkeypatch.setenv("CACHE_BACKEND", "memory")
    services = default_services(settings(tmp_path))
    assert services.orchestrator.planner._client.router.cache is None
    assert "cache" in services.checks
    asyncio.run(services.close())


def test_breaker_changes_reach_the_metrics(tmp_path, monkeypatch):
    monkeypatch.setenv("LLM_CIRCUIT_FAILURES", "1")
    metrics = Metrics()
    services = default_services(settings(tmp_path), metrics)
    router = services.orchestrator.planner._client.router
    router.breakers.failure(router.default_model)
    assert metrics.llm_circuits.labels("ollama", "llama3.1")._value.get() == 2
    asyncio.run(services.close())


def test_breakers_off(tmp_path, monkeypatch):
    monkeypatch.setenv("LLM_CIRCUIT_FAILURES", "0")
    services = default_services(settings(tmp_path), Metrics())
    assert services.orchestrator.planner._client.router.breakers is None
    asyncio.run(services.close())
