"""Phase 6 model routing and fallback: routes, circuit breakers, settings."""

import asyncio

import pytest

from app.core.llm import (
    AllModelsFailedError,
    AnthropicProvider,
    AuthenticationError,
    ChatRequest,
    ChatResponse,
    CircuitBreakers,
    CircuitOpenError,
    CircuitState,
    ConfigurationError,
    GoogleProvider,
    InvalidRequestError,
    LLMProvider,
    LLMSettings,
    ModelRef,
    ModelRouter,
    ProviderRegistry,
    ProviderResponseError,
    ProviderUnavailableError,
    ToolCall,
    Usage,
    build_registry,
    build_router,
    is_transient,
)
from app.observability.metrics import Metrics
from app.observability.tracing import Trace, use_trace

from .conftest import FakeProvider


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class Flaky(LLMProvider):
    """Fails while ``down`` is true; records the models it was called with."""

    def __init__(self, name: str, *, down: bool = True, error=None):
        self.name = name
        self.down = down
        self.error = error or ProviderUnavailableError(name, "down")
        self.calls: list[str] = []

    async def chat(self, request: ChatRequest, model: str) -> ChatResponse:
        self.calls.append(model)
        if self.down:
            raise self.error
        return ChatResponse(content=f"{self.name}:{model}", provider=self.name, model=model)


def ref(text: str) -> ModelRef:
    return ModelRef.parse(text)


# Routes


def test_routes_have_their_own_chain_and_others_use_the_default(request_):
    ollama, openai = FakeProvider("ollama"), FakeProvider("openai")
    router = ModelRouter(
        ProviderRegistry([ollama, openai]),
        "ollama/llama3.1",
        ["openai/gpt-4o-mini"],
        routes={"planner": ["openai/small"], "developer": ["openai/big", "ollama/coder"]},
    )

    assert router.chain(route="planner") == [ref("openai/small")]
    assert router.chain(route="developer") == [ref("openai/big"), ref("ollama/coder")]
    assert router.chain(route="analyst") == [ref("ollama/llama3.1"), ref("openai/gpt-4o-mini")]
    assert router.chain() == router.chain(route="analyst")
    # A pinned model replaces the route's primary and keeps its fallbacks.
    assert router.chain("ollama/other", route="developer") == [
        ref("ollama/other"),
        ref("ollama/coder"),
    ]

    response = asyncio.run(router.for_route("planner").chat(request_))
    assert response.content == "openai:small"
    assert ollama.calls == []


def test_a_route_falls_back_along_its_own_chain(request_):
    down = Flaky("openai")
    ollama = FakeProvider("ollama")
    router = ModelRouter(
        ProviderRegistry([down, ollama]),
        "ollama/default",
        routes={"developer": ["openai/big", "ollama/coder"]},
    )
    response = asyncio.run(router.chat(request_, route="developer"))
    assert response.content == "ollama:coder"
    assert down.calls == ["big"]


def test_routes_naming_unknown_providers_fail_at_startup():
    with pytest.raises(ConfigurationError, match="anthropic"):
        ModelRouter(
            ProviderRegistry([FakeProvider("ollama")]),
            "ollama/m",
            routes={"planner": ["anthropic/claude"]},
        )
    with pytest.raises(ConfigurationError, match="no model"):
        ModelRouter(ProviderRegistry([FakeProvider("ollama")]), "ollama/m", routes={"planner": []})


def test_route_attribute_is_in_the_trace(request_):
    router = ModelRouter(ProviderRegistry([FakeProvider("ollama")]), "ollama/m")
    trace = Trace("t")
    with use_trace(trace):
        asyncio.run(router.chat(request_, route="reviewer"))
    assert trace.spans[0].attributes["route"] == "reviewer"


# Circuit breakers


def test_breaker_opens_after_consecutive_failures_and_probes_after_cooldown():
    clock = Clock()
    changes = []
    breakers = CircuitBreakers(2, 30, clock=clock, on_change=lambda r, s: changes.append(s))
    model = ref("openai/m")

    assert breakers.acquire(model)
    breakers.failure(model)
    assert breakers.state(model) is CircuitState.CLOSED
    breakers.failure(model)
    assert breakers.state(model) is CircuitState.OPEN
    assert not breakers.acquire(model)
    assert breakers.retry_in(model) == 30

    clock.now += 30
    assert breakers.state(model) is CircuitState.HALF_OPEN
    assert breakers.acquire(model)  # the probe
    assert not breakers.acquire(model)  # only one probe at a time
    breakers.success(model)
    assert breakers.state(model) is CircuitState.CLOSED
    assert breakers.acquire(model)
    assert changes == [CircuitState.OPEN, CircuitState.HALF_OPEN, CircuitState.CLOSED]


def test_a_failed_probe_opens_the_breaker_again():
    clock = Clock()
    breakers = CircuitBreakers(1, 10, clock=clock)
    model = ref("openai/m")
    breakers.failure(model)
    clock.now += 10
    assert breakers.acquire(model)
    breakers.failure(model)
    assert breakers.state(model) is CircuitState.OPEN
    assert breakers.retry_in(model) == 10


def test_a_released_probe_lets_the_next_call_probe():
    clock = Clock()
    breakers = CircuitBreakers(1, 10, clock=clock)
    model = ref("openai/m")
    breakers.failure(model)
    clock.now += 10
    assert breakers.acquire(model)
    breakers.release(model)
    assert breakers.acquire(model)


def test_calls_in_flight_before_the_breaker_opened_do_not_touch_the_probe():
    # A provider timeout (60 s by default) can outlast the cooldown: calls let
    # through while the breaker was closed may end while it is half open.
    clock = Clock()
    changes = []
    breakers = CircuitBreakers(1, 10, clock=clock, on_change=lambda r, s: changes.append(s))
    model = ref("openai/m")
    slow_ok, slow_failing, slow_cancelled = (breakers.acquire(model) for _ in range(3))
    breakers.failure(model, breakers.acquire(model))
    clock.now += 10
    probe = breakers.acquire(model)
    assert probe.probe and not slow_ok.probe

    breakers.release(model, slow_cancelled)  # must not free the probe slot
    assert breakers.acquire(model) is None
    breakers.failure(model, slow_failing)  # must not reopen the breaker
    breakers.success(model, slow_ok)  # must not close it either
    assert breakers.state(model) is CircuitState.HALF_OPEN
    assert breakers.retry_in(model) == 0

    breakers.success(model, probe)
    assert breakers.state(model) is CircuitState.CLOSED
    assert changes == [CircuitState.OPEN, CircuitState.HALF_OPEN, CircuitState.CLOSED]


def test_a_stale_failure_does_not_count_after_the_breaker_closed_again():
    clock = Clock()
    breakers = CircuitBreakers(1, 10, clock=clock)
    model = ref("openai/m")
    old = breakers.acquire(model)
    breakers.failure(model, breakers.acquire(model))
    clock.now += 10
    breakers.success(model, breakers.acquire(model))
    breakers.failure(model, old)  # from before the breaker opened
    assert breakers.state(model) is CircuitState.CLOSED


def test_the_router_reports_outcomes_with_the_ticket_of_the_call():
    clock = Clock()
    breakers = CircuitBreakers(1, 10, clock=clock)
    primary = Flaky("openai")
    router = ModelRouter(
        ProviderRegistry([primary, Flaky("ollama", down=False)]),
        "openai/m",
        ["ollama/m"],
        breakers=breakers,
    )
    request = ChatRequest(messages=[{"role": "user", "content": "hi"}])
    asyncio.run(router.chat(request))
    assert breakers.state(ref("openai/m")) is CircuitState.OPEN
    clock.now += 10
    primary.down = False
    assert asyncio.run(router.chat(request)).provider == "openai"  # the probe
    assert breakers.state(ref("openai/m")) is CircuitState.CLOSED


def test_a_success_resets_the_failure_count():
    breakers = CircuitBreakers(2, 10, clock=Clock())
    model = ref("openai/m")
    breakers.failure(model)
    breakers.success(model)
    breakers.failure(model)
    assert breakers.state(model) is CircuitState.CLOSED


@pytest.mark.parametrize(("threshold", "cooldown"), [(0, 10), (1, 0)])
def test_breaker_settings_are_checked(threshold, cooldown):
    with pytest.raises(ValueError):
        CircuitBreakers(threshold, cooldown)


def test_router_skips_open_models_and_probes_after_the_cooldown(request_):
    clock = Clock()
    primary, backup = Flaky("openai"), FakeProvider("ollama")
    metrics = Metrics()
    router = ModelRouter(
        ProviderRegistry([primary, backup]),
        "openai/big",
        ["ollama/small"],
        breakers=CircuitBreakers(2, 30, clock=clock),
        metrics=metrics,
    )

    for _ in range(2):
        assert asyncio.run(router.chat(request_)).provider == "ollama"
    assert primary.calls == ["big", "big"]

    # Open: the primary is not called any more, the fallback answers at once.
    trace = Trace("t")
    with use_trace(trace):
        assert asyncio.run(router.chat(request_)).provider == "ollama"
    assert primary.calls == ["big", "big"]
    assert trace.spans[0].attributes["skipped"] == "openai/big"
    assert trace.spans[0].attributes["attempt"] == 1
    assert metrics.llm_skips.labels("openai", "big")._value.get() == 1

    # After the cooldown one call probes the primary, which has recovered.
    clock.now += 30
    primary.down = False
    assert asyncio.run(router.chat(request_)).provider == "openai"
    assert router.breakers.state(ref("openai/big")) is CircuitState.CLOSED


def test_when_every_model_is_open_the_call_fails_fast_and_is_transient(request_):
    clock = Clock()
    a, b = Flaky("openai"), Flaky("ollama")
    router = ModelRouter(
        ProviderRegistry([a, b]),
        "openai/m",
        ["ollama/m"],
        breakers=CircuitBreakers(1, 60, clock=clock),
    )
    with pytest.raises(AllModelsFailedError):
        asyncio.run(router.chat(request_))
    with pytest.raises(AllModelsFailedError) as caught:
        asyncio.run(router.chat(request_))
    assert a.calls == ["m"] and b.calls == ["m"]  # nothing called the second time
    assert all(isinstance(e, CircuitOpenError) for _, e in caught.value.errors)
    assert is_transient(caught.value)  # the orchestrator may retry the task later


def test_request_errors_do_not_count_against_the_model(request_):
    bad = Flaky("openai", error=InvalidRequestError("openai", "bad", status_code=400))
    router = ModelRouter(
        ProviderRegistry([bad]), "openai/m", breakers=CircuitBreakers(1, 60, clock=Clock())
    )
    for _ in range(3):
        with pytest.raises(InvalidRequestError):
            asyncio.run(router.chat(request_))
    assert len(bad.calls) == 3
    assert router.breakers.state(ref("openai/m")) is CircuitState.CLOSED


def test_rejected_credentials_open_the_breaker(request_):
    locked = Flaky("openai", error=AuthenticationError("openai", "401", status_code=401))
    router = ModelRouter(
        ProviderRegistry([locked, FakeProvider("ollama")]),
        "openai/m",
        ["ollama/m"],
        breakers=CircuitBreakers(1, 60, clock=Clock()),
    )
    asyncio.run(router.chat(request_))
    asyncio.run(router.chat(request_))
    assert locked.calls == ["m"]


class Empty(LLMProvider):
    """Answers with ``content`` and no tool call, billing a few tokens."""

    def __init__(self, name: str, content: str = "", calls: list[ToolCall] | None = None):
        self.name = name
        self.content = content
        self.tool_calls = calls or []

    async def chat(self, request: ChatRequest, model: str) -> ChatResponse:
        return ChatResponse(
            content=self.content,
            tool_calls=self.tool_calls,
            provider=self.name,
            model=model,
            usage=Usage(prompt_tokens=7, completion_tokens=3),
            finish_reason="stop",
        )


class Meter:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, int, int]] = []

    def record(self, kind, provider, model, *, prompt_tokens=0, completion_tokens=0):
        self.calls.append((provider, model, prompt_tokens, completion_tokens))
        return None


@pytest.mark.parametrize("content", ["", "  \n"])
def test_an_empty_answer_falls_back_and_counts_against_the_model(request_, content):
    meter = Meter()
    router = ModelRouter(
        ProviderRegistry([Empty("openai", content), FakeProvider("ollama")]),
        "openai/m",
        ["ollama/m"],
        breakers=CircuitBreakers(1, 60, clock=Clock()),
        usage=meter,
    )
    assert asyncio.run(router.chat(request_)).content == "ollama:m"
    assert router.breakers.state(ref("openai/m")) is CircuitState.OPEN
    # The empty answer was billed: its tokens are recorded with the answer's.
    assert meter.calls[0] == ("openai", "m", 7, 3)


def test_when_every_model_answers_empty_the_call_fails(request_):
    router = ModelRouter(
        ProviderRegistry([Empty("openai"), Empty("ollama")]), "openai/m", ["ollama/m"]
    )
    with pytest.raises(AllModelsFailedError) as caught:
        asyncio.run(router.chat(request_))
    assert [type(e) for _, e in caught.value.errors] == [ProviderResponseError] * 2
    assert "empty answer from openai/m (finish reason stop)" in str(caught.value)
    # Both empty answers were billed: the error carries their tokens.
    assert caught.value.usage == Usage(prompt_tokens=14, completion_tokens=6)


def test_tokens_of_an_empty_answer_count_in_the_answer_used(request_):
    meter = Meter()
    router = ModelRouter(
        ProviderRegistry([Empty("openai"), Empty("ollama", "fine")]),
        "openai/m",
        ["ollama/m"],
        usage=meter,
    )
    response = asyncio.run(router.chat(request_))
    assert response.content == "fine"
    # Runs add up ChatResponse.usage, so it includes the empty answer's tokens;
    # the usage ledger has one record per call, none counted twice.
    assert response.usage == Usage(prompt_tokens=14, completion_tokens=6)
    assert meter.calls == [("openai", "m", 7, 3), ("ollama", "m", 7, 3)]


def test_tokens_billed_for_a_refusal_are_recorded_and_kept(request_):
    refused = InvalidRequestError("openai", "refused")
    refused.usage = Usage(prompt_tokens=5)
    meter = Meter()
    router = ModelRouter(
        ProviderRegistry([Empty("ollama"), Flaky("openai", error=refused)]),
        "ollama/m",
        ["openai/m"],
        usage=meter,
    )
    with pytest.raises(InvalidRequestError) as caught:
        asyncio.run(router.chat(request_))
    assert meter.calls == [("ollama", "m", 7, 3), ("openai", "m", 5, 0)]
    assert caught.value.usage == Usage(prompt_tokens=12, completion_tokens=3)


def test_an_error_after_an_empty_answer_carries_its_tokens(request_):
    refusing = Flaky("ollama", error=InvalidRequestError("ollama", "refused"))
    router = ModelRouter(ProviderRegistry([Empty("openai"), refusing]), "openai/m", ["ollama/m"])
    with pytest.raises(InvalidRequestError) as caught:
        asyncio.run(router.chat(request_))
    assert caught.value.usage == Usage(prompt_tokens=7, completion_tokens=3)


def test_an_answer_with_only_tool_calls_is_not_empty(request_):
    call = ToolCall(id="c1", name="crm__find", arguments={"q": "x"})
    router = ModelRouter(
        ProviderRegistry([Empty("openai", calls=[call]), FakeProvider("ollama")]),
        "openai/m",
        ["ollama/m"],
    )
    assert asyncio.run(router.chat(request_)).tool_calls == [call]


def test_a_cancelled_probe_does_not_block_the_model(request_):
    class Hanging(LLMProvider):
        name = "openai"

        async def chat(self, request, model):
            await asyncio.sleep(10)

    clock = Clock()
    breakers = CircuitBreakers(1, 5, clock=clock)
    breakers.failure(ref("openai/m"))
    clock.now += 5
    router = ModelRouter(ProviderRegistry([Hanging()]), "openai/m", breakers=breakers)

    async def scenario():
        task = asyncio.create_task(router.chat(request_))
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())
    assert breakers.acquire(ref("openai/m"))


# Settings and wiring


def test_settings_read_routes_providers_and_breaker_options():
    env = {
        "ANTHROPIC_API_KEY": "a-key",
        "ANTHROPIC_MAX_TOKENS": "1000",
        "GOOGLE_API_KEY": "g-key",
        "GOOGLE_BASE_URL": "https://gemini.example/v1beta",
        "MODEL_ROUTES": (
            '{"planner": "anthropic/claude-x", "developer": ["google/gemini-x", "ollama/m"]}'
        ),
        "LLM_CIRCUIT_FAILURES": "3",
        "LLM_CIRCUIT_COOLDOWN_SECONDS": "12.5",
    }
    settings = LLMSettings.from_env(env)
    assert settings.anthropic_api_key.get_secret_value() == "a-key"
    assert settings.anthropic_max_tokens == 1000
    assert settings.google_base_url == "https://gemini.example/v1beta"
    assert settings.routes == {
        "planner": [ref("anthropic/claude-x")],
        "developer": [ref("google/gemini-x"), ref("ollama/m")],
    }
    assert settings.circuit_failures == 3
    assert settings.circuit_cooldown_seconds == 12.5

    registry = build_registry(settings)
    assert registry.names() == ["anthropic", "google", "ollama"]
    assert isinstance(registry.get("anthropic"), AnthropicProvider)
    assert isinstance(registry.get("google"), GoogleProvider)
    assert registry.get("anthropic").default_max_tokens == 1000

    router = build_router(settings)
    assert router.chain(route="planner") == [ref("anthropic/claude-x")]
    assert router.breakers.failure_threshold == 3
    asyncio.run(registry.aclose())
    asyncio.run(router.registry.aclose())


def test_api_keys_can_come_from_files(tmp_path):
    path = tmp_path / "anthropic"
    path.write_text("from-file\n")
    settings = LLMSettings.from_env({"ANTHROPIC_API_KEY_FILE": str(path)})
    assert settings.anthropic_api_key.get_secret_value() == "from-file"


def test_breakers_can_be_turned_off():
    router = build_router(LLMSettings.from_env({"LLM_CIRCUIT_FAILURES": "0"}))
    assert router.breakers is None
    asyncio.run(router.registry.aclose())


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        ("not json", "not valid JSON"),
        ('["planner"]', "JSON object"),
        ('{"planner": []}', "non-empty list"),
        ('{"planner": 3}', "non-empty list"),
        ('{"planner": "no-slash"}', "provider"),
        ('{"Planner!": "ollama/m"}', "route name"),
    ],
)
def test_invalid_routes_are_refused(raw, message):
    with pytest.raises(ValueError, match=message):
        LLMSettings.from_env({"MODEL_ROUTES": raw})


def test_routes_unknown_to_the_registry_fail_when_the_router_is_built():
    settings = LLMSettings.from_env({"MODEL_ROUTES": '{"planner": "anthropic/claude-x"}'})
    with pytest.raises(ConfigurationError, match="anthropic"):
        build_router(settings)


def test_metrics_record_circuit_state():
    metrics = Metrics()
    metrics.llm_circuit("openai", "m", "open")
    assert metrics.llm_circuits.labels("openai", "m")._value.get() == 2
    metrics.llm_circuit("openai", "m", "half_open")
    assert metrics.llm_circuits.labels("openai", "m")._value.get() == 1
