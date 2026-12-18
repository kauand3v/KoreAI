"""Phase 7.1: the OpenAI speech-to-text adapter, against a mock transport.
No network: every request is answered by the test."""

import asyncio
import json

import httpx
import pytest
from python_multipart.multipart import parse_options_header

from app.core.llm.errors import (
    AuthenticationError,
    ConfigurationError,
    InvalidRequestError,
    ProviderResponseError,
    ProviderUnavailableError,
    RateLimitError,
)
from app.multimodal import FORMATS_BY_NAME, TranscriptionRequest
from app.multimodal.providers import OpenAISpeechProvider
from app.multimodal.providers.openai import is_language_code

from .samples import wav_bytes


class Recorder:
    """Answers with the queued responses, keeping what was sent."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        answer = self.responses.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def form(self, index: int = -1) -> dict[str, list[str]]:
        """The text fields of a sent multipart body, and the file's name and type."""
        request = self.requests[index]
        _, options = parse_options_header(request.headers["content-type"])
        boundary = b"--" + options[b"boundary"]
        fields: dict[str, list[str]] = {}
        for chunk in request.content.split(boundary)[1:-1]:
            head, _, value = chunk.strip(b"\r\n").partition(b"\r\n\r\n")
            _, opts = parse_options_header(head.split(b"\r\n")[0].split(b":", 1)[1])
            name = opts[b"name"].decode()
            if b"filename" in opts:
                fields.setdefault("__file__", []).append(opts[b"filename"].decode())
                fields.setdefault("__type__", []).append(
                    head.split(b"\r\n")[1].split(b":", 1)[1].strip().decode()
                )
                fields.setdefault("__size__", []).append(str(len(value)))
            else:
                fields.setdefault(name, []).append(value.decode())
        return fields


def ok(payload: dict) -> httpx.Response:
    return httpx.Response(200, json=payload)


def provider(recorder: Recorder, **kwargs) -> OpenAISpeechProvider:
    client = httpx.AsyncClient(transport=httpx.MockTransport(recorder))
    kwargs.setdefault("retry_delay_seconds", 0)
    return OpenAISpeechProvider("sk-test", "https://stt.example/v1/", client=client, **kwargs)


@pytest.fixture
def request_for(tmp_path):
    def make(language: str | None = None, name: str = "wav") -> TranscriptionRequest:
        path = tmp_path / f"req-1{FORMATS_BY_NAME[name].extension}"
        path.write_bytes(wav_bytes(1.0))
        return TranscriptionRequest(
            path=path, format=FORMATS_BY_NAME[name], duration_seconds=1.0, language=language
        )

    return make


def transcribe(adapter, model, request):
    return asyncio.run(adapter.transcribe(model, request))


def test_gpt_transcribe_sends_the_audio_and_reads_the_detected_language(request_for):
    recorder = Recorder(ok({"text": "olá mundo", "languages": [{"code": "PT"}]}))
    transcript = transcribe(provider(recorder), "gpt-transcribe", request_for())
    assert transcript.text == "olá mundo"
    assert transcript.language == "pt"
    assert (transcript.provider, transcript.model) == ("openai", "gpt-transcribe")
    sent = recorder.requests[0]
    assert str(sent.url) == "https://stt.example/v1/audio/transcriptions"
    assert sent.headers["authorization"] == "Bearer sk-test"
    form = recorder.form()
    assert form["model"] == ["gpt-transcribe"]
    assert form["response_format"] == ["json"]
    # The client's file name never leaves the server: only the extension.
    assert form["__file__"] == ["audio.wav"]
    assert form["__type__"] == ["audio/wav"]
    assert form["__size__"] == [str(len(wav_bytes(1.0)))]
    assert "languages[]" not in form and "language" not in form


def test_gpt_transcribe_sends_the_hint_as_languages(request_for):
    recorder = Recorder(ok({"text": "hello"}))
    transcript = transcribe(provider(recorder), "gpt-transcribe", request_for(language="en"))
    assert recorder.form()["languages[]"] == ["en"]
    # No detected language in the answer: the hint is reported.
    assert transcript.language == "en"


def test_other_models_send_the_hint_as_language(request_for):
    recorder = Recorder(ok({"text": "hello", "usage": {"type": "duration", "seconds": 3}}))
    transcript = transcribe(provider(recorder), "gpt-4o-mini-transcribe", request_for("pt"))
    form = recorder.form()
    assert form["language"] == ["pt"] and form["response_format"] == ["json"]
    assert transcript.duration_seconds == 3.0


def test_whisper_asks_for_verbose_json_and_keeps_only_language_codes(request_for):
    recorder = Recorder(
        ok({"text": "oi", "language": "portuguese", "duration": 1.25}),
        ok({"text": "oi", "language": "pt", "duration": 1.25}),
    )
    adapter = provider(recorder)
    named = transcribe(adapter, "whisper-1", request_for())
    coded = transcribe(adapter, "whisper-1", request_for())
    assert recorder.form(0)["response_format"] == ["verbose_json"]
    assert named.language is None  # "portuguese" is not a code
    assert coded.language == "pt"
    assert named.duration_seconds == 1.25


@pytest.mark.parametrize("duration", [-1, True, "2", float("inf")])
def test_unusable_durations_are_dropped(request_for, duration):
    content = json.dumps({"text": "x", "duration": duration}, allow_nan=True)
    recorder = Recorder(httpx.Response(200, content=content))
    assert transcribe(provider(recorder), "whisper-1", request_for()).duration_seconds is None


def test_rate_limits_and_outages_are_tried_once_more(request_for):
    recorder = Recorder(httpx.Response(429, text="slow down"), ok({"text": "done"}))
    assert transcribe(provider(recorder), "gpt-transcribe", request_for()).text == "done"
    recorder = Recorder(httpx.Response(503), ok({"text": "done"}))
    assert transcribe(provider(recorder), "gpt-transcribe", request_for()).text == "done"
    recorder = Recorder(httpx.ConnectError("refused"), ok({"text": "done"}))
    assert transcribe(provider(recorder), "gpt-transcribe", request_for()).text == "done"
    assert len(recorder.requests) == 2


def test_a_second_failure_is_reported(request_for):
    recorder = Recorder(httpx.Response(429), httpx.Response(429))
    with pytest.raises(RateLimitError):
        transcribe(provider(recorder), "gpt-transcribe", request_for())
    recorder = Recorder(httpx.ReadTimeout("slow"), httpx.ReadTimeout("slow"))
    with pytest.raises(ProviderUnavailableError, match="timeout"):
        transcribe(provider(recorder), "gpt-transcribe", request_for())


@pytest.mark.parametrize(
    ("status", "error"),
    [(401, AuthenticationError), (403, AuthenticationError), (400, InvalidRequestError)],
)
def test_credentials_and_invalid_audio_are_not_retried(request_for, status, error):
    recorder = Recorder(httpx.Response(status, json={"error": {"message": "nope"}}))
    with pytest.raises(error):
        transcribe(provider(recorder), "gpt-transcribe", request_for())
    assert len(recorder.requests) == 1


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, text="not json"),
        httpx.Response(200, json=["text"]),
        httpx.Response(200, json={"segments": []}),
        httpx.Response(200, json={"text": 3}),
    ],
)
def test_unusable_answers_are_provider_errors(request_for, response):
    with pytest.raises(ProviderResponseError):
        transcribe(provider(Recorder(response)), "gpt-transcribe", request_for())


def test_network_errors_do_not_quote_the_exception(request_for):
    recorder = Recorder(httpx.ConnectError("secret-host:1234"), httpx.ConnectError("x"))
    with pytest.raises(ProviderUnavailableError) as caught:
        transcribe(provider(recorder), "gpt-transcribe", request_for())
    assert "secret-host" not in str(caught.value)


def test_a_key_is_required():
    with pytest.raises(ConfigurationError):
        OpenAISpeechProvider("")


def test_closes_only_its_own_client():
    shared = httpx.AsyncClient()
    asyncio.run(OpenAISpeechProvider("k", client=shared).aclose())
    assert not shared.is_closed
    owned = OpenAISpeechProvider("k")
    asyncio.run(owned.aclose())
    assert owned._client.is_closed


@pytest.mark.parametrize("code", ["pt", "en", "yue", "zh-tw", "pt-br"])
def test_language_codes(code):
    assert is_language_code(code)


@pytest.mark.parametrize("value", ["", "p", "portuguese", "PT", "pt_br", "pt-", "1a", "en\n"])
def test_not_language_codes(value):
    assert not is_language_code(value)
