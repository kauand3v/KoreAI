"""The speech router: fallback, breakers, error mapping, and nothing leaked."""

import asyncio
import logging
from pathlib import Path

import pytest

from app.core.llm.circuit import CircuitBreakers, CircuitState
from app.core.llm.errors import (
    AuthenticationError,
    ConfigurationError,
    InvalidRequestError,
    ProviderResponseError,
    ProviderUnavailableError,
    RateLimitError,
)
from app.core.llm.types import ModelRef
from app.multimodal import (
    FORMATS_BY_NAME,
    MediaRejectedError,
    MediaUnavailableError,
    ProviderFailureError,
    ProviderMisconfiguredError,
    ProviderTimeoutError,
    SpeechRouter,
    SpeechToTextProvider,
    Transcript,
    TranscriptionRequest,
)

SENSITIVE_TEXT = "the launch code is swordfish"
REQUEST = TranscriptionRequest(
    path=Path("/media-root/req-x/secret-name.mp3"),
    format=FORMATS_BY_NAME["mp3"],
    duration_seconds=3.0,
    language="pt",
)


class FakeProvider(SpeechToTextProvider):
    def __init__(self, name: str, outcomes: list):
        self.name = name
        self.outcomes = list(outcomes)
        self.calls: list[str] = []
        self.closed = False

    async def transcribe(self, model, request):
        self.calls.append(model)
        outcome = self.outcomes.pop(0)
        if outcome == "hang":
            await asyncio.sleep(3600)
        if isinstance(outcome, BaseException):
            raise outcome
        return Transcript(
            text=outcome, language="pt", duration_seconds=3.0, provider=self.name, model=model
        )

    async def aclose(self):
        self.closed = True


def refs(*names: str) -> list[ModelRef]:
    return [ModelRef.parse(name) for name in names]


def run(router: SpeechRouter, request: TranscriptionRequest = REQUEST):
    return asyncio.run(router.transcribe(request))


def test_first_model_answers():
    a = FakeProvider("a", [SENSITIVE_TEXT])
    router = SpeechRouter({"a": a}, refs("a/one"), timeout_seconds=5)
    transcript = run(router)
    assert (transcript.text, transcript.language, transcript.model) == (SENSITIVE_TEXT, "pt", "one")
    assert a.calls == ["one"]


@pytest.mark.parametrize(
    "error",
    [
        ProviderUnavailableError("a", "HTTP 503"),
        RateLimitError("a", "HTTP 429"),
        ProviderResponseError("a", "bad JSON"),
        AuthenticationError("a", "HTTP 401"),
    ],
)
def test_falls_back_to_the_next_model(error):
    a = FakeProvider("a", [error])
    b = FakeProvider("b", ["hello"])
    router = SpeechRouter({"a": a, "b": b}, refs("a/one", "b/two"), timeout_seconds=5)
    assert run(router).provider == "b"


def test_falls_back_after_a_timeout():
    a = FakeProvider("a", ["hang"])
    b = FakeProvider("b", ["hello"])
    router = SpeechRouter({"a": a, "b": b}, refs("a/one", "b/two"), timeout_seconds=0.05)
    assert run(router).provider == "b"


def test_audio_the_provider_rejects_is_not_tried_elsewhere():
    a = FakeProvider("a", [InvalidRequestError("a", "HTTP 400: invalid file")])
    b = FakeProvider("b", ["hello"])
    breakers = CircuitBreakers(failure_threshold=1)
    router = SpeechRouter(
        {"a": a, "b": b}, refs("a/one", "b/two"), timeout_seconds=5, breakers=breakers
    )
    with pytest.raises(MediaRejectedError) as err:
        run(router)
    assert (err.value.status_code, err.value.code) == (422, "media_unprocessable")
    assert b.calls == []
    assert breakers.state(ModelRef.parse("a/one")) is CircuitState.CLOSED


@pytest.mark.parametrize("text", ["", "   ", "\n\t"])
def test_empty_transcripts_are_no_speech_and_not_retried(text):
    a = FakeProvider("a", [text])
    b = FakeProvider("b", ["hello"])
    router = SpeechRouter({"a": a, "b": b}, refs("a/one", "b/two"), timeout_seconds=5)
    with pytest.raises(MediaRejectedError) as err:
        run(router)
    assert err.value.code == "no_speech_detected"
    assert b.calls == []


def test_all_refusing_credentials_is_a_misconfiguration():
    a = FakeProvider("a", [AuthenticationError("a", "HTTP 401")])
    b = FakeProvider("b", [ConfigurationError("missing key")])
    router = SpeechRouter({"a": a, "b": b}, refs("a/one", "b/two"), timeout_seconds=5)
    with pytest.raises(ProviderMisconfiguredError) as err:
        run(router)
    assert err.value.status_code == 502


def test_all_timing_out_is_a_timeout():
    a = FakeProvider("a", ["hang"])
    router = SpeechRouter({"a": a}, refs("a/one"), timeout_seconds=0.05)
    with pytest.raises(ProviderTimeoutError) as err:
        run(router)
    assert err.value.status_code == 504


def test_mixed_failures_are_unavailable():
    a = FakeProvider("a", ["hang"])
    b = FakeProvider("b", [ProviderUnavailableError("b", "HTTP 502")])
    router = SpeechRouter({"a": a, "b": b}, refs("a/one", "b/two"), timeout_seconds=0.05)
    with pytest.raises(MediaUnavailableError) as err:
        run(router)
    assert err.value.status_code == 503 and err.value.retry_after is None


def test_an_open_circuit_skips_the_model_and_says_when_to_retry():
    clock = [100.0]
    breakers = CircuitBreakers(failure_threshold=1, cooldown_seconds=30, clock=lambda: clock[0])
    a = FakeProvider("a", [ProviderUnavailableError("a", "down")])
    router = SpeechRouter({"a": a}, refs("a/one"), timeout_seconds=5, breakers=breakers)
    with pytest.raises(MediaUnavailableError):
        run(router)
    clock[0] += 10
    with pytest.raises(MediaUnavailableError) as err:
        run(router)
    assert a.calls == ["one"]  # the second request did not reach the provider
    assert err.value.headers() == {"Retry-After": "20"}


def test_success_closes_a_half_open_circuit():
    clock = [0.0]
    breakers = CircuitBreakers(failure_threshold=1, cooldown_seconds=5, clock=lambda: clock[0])
    a = FakeProvider("a", [ProviderUnavailableError("a", "down"), "hello"])
    router = SpeechRouter({"a": a}, refs("a/one"), timeout_seconds=5, breakers=breakers)
    with pytest.raises(MediaUnavailableError):
        run(router)
    clock[0] += 6
    assert run(router).text == "hello"
    assert breakers.state(ModelRef.parse("a/one")) is CircuitState.CLOSED


def test_cancellation_frees_the_probe_slot():
    clock = [0.0]
    breakers = CircuitBreakers(failure_threshold=1, cooldown_seconds=5, clock=lambda: clock[0])
    a = FakeProvider("a", [ProviderUnavailableError("a", "down"), "hang", "hello"])
    router = SpeechRouter({"a": a}, refs("a/one"), timeout_seconds=60, breakers=breakers)
    with pytest.raises(MediaUnavailableError):
        run(router)
    clock[0] += 6

    async def cancelled_probe():
        task = asyncio.create_task(router.transcribe(REQUEST))
        await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(cancelled_probe())
    assert run(router).text == "hello"  # the next call may probe


def test_an_adapter_bug_is_not_an_outage_and_is_not_retried():
    breakers = CircuitBreakers(failure_threshold=1)
    a = FakeProvider("a", [KeyError("bug"), "hello"])
    b = FakeProvider("b", ["never asked"])
    router = SpeechRouter(
        {"a": a, "b": b}, refs("a/one", "b/two"), timeout_seconds=5, breakers=breakers
    )
    with pytest.raises(ProviderFailureError) as err:
        run(router)
    assert (err.value.status_code, err.value.code) == (502, "provider_error")
    assert b.calls == []
    assert breakers.state(ModelRef.parse("a/one")) is CircuitState.CLOSED
    assert run(router).text == "hello"


def test_an_adapter_bug_does_not_carry_the_provider_answer(caplog):
    # e.g. a validation error that quotes the provider's response body.
    caplog.set_level(logging.DEBUG)
    a = FakeProvider("a", [ValueError(f"unexpected field text={SENSITIVE_TEXT!r}")])
    router = SpeechRouter({"a": a}, refs("a/one"), timeout_seconds=5)
    with pytest.raises(ProviderFailureError) as err:
        run(router)
    assert err.value.__cause__ is None and err.value.__suppress_context__
    assert "provider=a model=one error=ValueError" in caplog.text
    assert SENSITIVE_TEXT not in caplog.text and SENSITIVE_TEXT not in str(err.value)


def test_logs_hold_neither_text_nor_paths(caplog):
    caplog.set_level(logging.DEBUG)
    a = FakeProvider("a", [ProviderUnavailableError("a", f"HTTP 500: {SENSITIVE_TEXT}")])
    b = FakeProvider("b", [InvalidRequestError("b", f"HTTP 400: {SENSITIVE_TEXT}")])
    router = SpeechRouter({"a": a, "b": b}, refs("a/one", "b/two"), timeout_seconds=5)
    with pytest.raises(MediaRejectedError) as err:
        run(router)
    assert "speech provider failed provider=a model=one" in caplog.text
    assert SENSITIVE_TEXT not in caplog.text and "secret-name" not in caplog.text
    assert SENSITIVE_TEXT not in str(err.value)
    assert "secret-name" not in repr(REQUEST)


def test_router_checks_its_configuration():
    a = FakeProvider("a", [])
    with pytest.raises(ValueError, match="at least one model"):
        SpeechRouter({"a": a}, [], timeout_seconds=5)
    with pytest.raises(ValueError, match=r"provider\(s\) openai \(available: a\)"):
        SpeechRouter({"a": a}, refs("openai/gpt-transcribe"), timeout_seconds=5)
    with pytest.raises(ValueError, match=r"available: none"):
        SpeechRouter({}, refs("openai/gpt-transcribe"), timeout_seconds=5)
    with pytest.raises(ValueError, match="timeout"):
        SpeechRouter({"a": a}, refs("a/one"), timeout_seconds=0)


def test_aclose_closes_every_provider_even_if_one_fails(caplog):
    class Broken(FakeProvider):
        async def aclose(self):
            raise RuntimeError("boom")

    a, b = Broken("a", []), FakeProvider("b", [])
    router = SpeechRouter({"a": a, "b": b}, refs("a/one", "b/two"), timeout_seconds=5)
    asyncio.run(router.aclose())
    assert b.closed
    assert "closing speech provider failed provider=a error=RuntimeError" in caplog.text
    assert "boom" not in caplog.text
    assert router.chain() == refs("a/one", "b/two")
