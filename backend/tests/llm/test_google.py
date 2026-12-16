"""Google Gemini (generateContent) adapter (mocked HTTP, no network)."""

import asyncio

import httpx
import pytest

from app.core.llm import (
    AuthenticationError,
    ChatRequest,
    ConfigurationError,
    GoogleProvider,
    InvalidRequestError,
    Message,
    ModelRouter,
    ProviderRegistry,
    ProviderResponseError,
    ProviderUnavailableError,
    RateLimitError,
    ToolCall,
    ToolDefinition,
)
from app.core.llm.providers.google import FOREIGN_CALL_SIGNATURE

from .conftest import FakeProvider, json_body, mock_client

SCHEMA = {
    "type": "object",
    "properties": {"q": {"type": "string"}},
    "required": ["q"],
    "additionalProperties": False,
}
CALL_X = {"name": "crm__find", "args": {"q": "x"}}


def answer(parts, finish="STOP", **extra):
    return {
        "candidates": [{"content": {"role": "model", "parts": parts}, "finishReason": finish}],
        "usageMetadata": {
            "promptTokenCount": 9,
            "candidatesTokenCount": 4,
            "thoughtsTokenCount": 2,
        },
        "modelVersion": "gemini-test-001",
        **extra,
    }


def provider(handler) -> GoogleProvider:
    return GoogleProvider("g-key", client=mock_client(handler))


def ask(text="q") -> ChatRequest:
    return ChatRequest(messages=[Message(role="user", content=text)])


def test_requires_an_api_key():
    with pytest.raises(ConfigurationError, match="GOOGLE_API_KEY"):
        GoogleProvider("")


def test_sends_contents_system_and_config():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["headers"] = request.headers
        seen["body"] = json_body(request)
        return httpx.Response(200, json=answer([{"text": "po"}, {"text": "ng"}]))

    request = ChatRequest(
        messages=[
            Message(role="system", content="Be brief."),
            Message(role="user", content="ping"),
            Message(role="assistant", content="pong?"),
            Message(role="user", content="again"),
        ],
        temperature=0.2,
        max_tokens=64,
    )
    response = asyncio.run(provider(handler).chat(request, "gemini-x"))

    assert seen["url"] == (
        "https://generativelanguage.googleapis.com/v1beta/models/gemini-x:generateContent"
    )
    assert seen["headers"]["x-goog-api-key"] == "g-key"
    body = seen["body"]
    assert body["systemInstruction"] == {"parts": [{"text": "Be brief."}]}
    assert body["contents"] == [
        {"role": "user", "parts": [{"text": "ping"}]},
        {"role": "model", "parts": [{"text": "pong?"}]},
        {"role": "user", "parts": [{"text": "again"}]},
    ]
    assert body["generationConfig"] == {"temperature": 0.2, "maxOutputTokens": 64}
    assert response.content == "pong"
    assert response.provider == "google"
    assert response.model == "gemini-test-001"
    assert response.usage.prompt_tokens == 9
    assert response.usage.completion_tokens == 6  # answer + thinking tokens
    assert response.finish_reason == "STOP"


def test_model_names_are_path_encoded_and_models_prefix_is_accepted():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.raw_path.decode())
        return httpx.Response(200, json=answer([{"text": "ok"}]))

    asyncio.run(provider(handler).chat(ask(), "models/gemini-x"))
    asyncio.run(provider(handler).chat(ask(), "a/../b"))
    assert seen[0] == "/v1beta/models/gemini-x:generateContent"
    assert "/../" not in seen[1]


def test_tools_function_calls_and_signatures():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json_body(request)
        return httpx.Response(
            200,
            json=answer(
                [
                    {"text": "thinking out loud", "thought": True},
                    {"functionCall": CALL_X, "thoughtSignature": "sig-A"},
                    {"functionCall": {"name": "crm__find", "args": {"q": "y"}}},
                ]
            ),
        )

    request = ChatRequest(
        messages=[Message(role="user", content="find")],
        tools=[ToolDefinition(name="crm__find", description="Find contacts", parameters=SCHEMA)],
    )
    response = asyncio.run(provider(handler).chat(request, "m"))

    assert seen["body"]["tools"] == [
        {
            "functionDeclarations": [
                {
                    "name": "crm__find",
                    "description": "Find contacts",
                    "parametersJsonSchema": SCHEMA,
                }
            ]
        }
    ]
    assert response.content == ""  # thoughts are not part of the answer
    assert [c.arguments for c in response.tool_calls] == [{"q": "x"}, {"q": "y"}]
    assert [c.signature for c in response.tool_calls] == ["sig-A", None]
    assert all(c.id.startswith("call_") for c in response.tool_calls)


def test_signatures_and_results_are_sent_back():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json_body(request)
        return httpx.Response(200, json=answer([{"text": "found"}]))

    calls = [
        ToolCall(id="c1", name="crm__find", arguments={"q": "x"}, signature="sig-A"),
        ToolCall(id="c2", name="crm__find", arguments={"q": "y"}),
    ]
    request = ChatRequest(
        messages=[
            Message(role="user", content="find"),
            Message(role="assistant", content="", tool_calls=calls),
            Message(role="tool", content="x: 1", tool_call_id="c1", name="crm__find"),
            Message(role="tool", content="y: 2", tool_call_id="c2", name="crm__find"),
        ]
    )
    asyncio.run(provider(handler).chat(request, "m"))

    contents = seen["body"]["contents"]
    assert contents[1] == {
        "role": "model",
        "parts": [
            {"functionCall": CALL_X, "thoughtSignature": "sig-A"},
            {"functionCall": {"name": "crm__find", "args": {"q": "y"}}},
        ],
    }
    assert contents[2] == {
        "role": "user",
        "parts": [
            {"functionResponse": {"name": "crm__find", "response": {"result": "x: 1"}}},
            {"functionResponse": {"name": "crm__find", "response": {"result": "y: 2"}}},
        ],
    }
    assert len(contents) == 3


def test_gemini_call_ids_are_kept_and_marked_as_gemini_ids():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json=answer(
                [
                    {"functionCall": {"id": "g-1", **CALL_X}, "thoughtSignature": "sig-A"},
                    {"functionCall": {"name": "crm__find", "args": {"q": "y"}}},
                ]
            ),
        )

    response = asyncio.run(provider(handler).chat(ask(), "m"))
    first, second = response.tool_calls
    assert (first.id, first.issued_by) == ("g-1", "google")
    # No id from Gemini: one is made up here, and it is not sent to Gemini.
    assert second.id.startswith("call_") and second.issued_by is None


def test_gemini_call_ids_are_sent_back_on_the_calls_and_their_results():
    # Gemini 3 gives every functionCall an id and wants it back on the call
    # and on its functionResponse, which is how it matches parallel calls to
    # the same function.
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json_body(request)
        return httpx.Response(200, json=answer([{"text": "found"}]))

    calls = [
        ToolCall(
            id="g-1",
            name="crm__find",
            arguments={"q": "x"},
            signature="sig-A",
            issued_by="google",
        ),
        ToolCall(id="g-2", name="crm__find", arguments={"q": "y"}, issued_by="google"),
    ]
    request = ChatRequest(
        messages=[
            Message(role="user", content="find"),
            Message(role="assistant", content="", tool_calls=calls),
            Message(role="tool", content="y: 2", tool_call_id="g-2", name="crm__find"),
            Message(role="tool", content="x: 1", tool_call_id="g-1", name="crm__find"),
        ]
    )
    asyncio.run(provider(handler).chat(request, "m"))

    contents = seen["body"]["contents"]
    assert contents[1]["parts"] == [
        {"functionCall": {"id": "g-1", **CALL_X}, "thoughtSignature": "sig-A"},
        {"functionCall": {"id": "g-2", "name": "crm__find", "args": {"q": "y"}}},
    ]
    assert contents[2]["parts"] == [
        {"functionResponse": {"id": "g-2", "name": "crm__find", "response": {"result": "y: 2"}}},
        {"functionResponse": {"id": "g-1", "name": "crm__find", "response": {"result": "x: 1"}}},
    ]


def test_call_ids_from_another_provider_are_not_sent_to_gemini():
    # After a fallback, the history can hold calls another provider made: their
    # ids are not Gemini's, so only Gemini's own ids go back.
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json_body(request)
        return httpx.Response(200, json=answer([{"text": "ok"}]))

    request = ChatRequest(
        messages=[
            Message(role="user", content="go"),
            Message(
                role="assistant",
                content="",
                tool_calls=[ToolCall(id="toolu_1", name="a", arguments={}, issued_by="anthropic")],
            ),
            Message(role="tool", content="1", tool_call_id="toolu_1", name="a"),
            Message(
                role="assistant",
                content="",
                tool_calls=[ToolCall(id="g-9", name="b", arguments={}, issued_by="google")],
            ),
            Message(role="tool", content="2", tool_call_id="g-9", name="b"),
        ]
    )
    asyncio.run(provider(handler).chat(request, "m"))

    contents = seen["body"]["contents"]
    assert "id" not in contents[1]["parts"][0]["functionCall"]
    assert "id" not in contents[2]["parts"][0]["functionResponse"]
    assert contents[3]["parts"][0]["functionCall"]["id"] == "g-9"
    assert contents[4]["parts"][0]["functionResponse"]["id"] == "g-9"


def test_a_foreign_id_equal_to_a_gemini_id_from_another_turn_is_not_sent():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json_body(request)
        return httpx.Response(200, json=answer([{"text": "ok"}]))

    request = ChatRequest(
        messages=[
            Message(role="user", content="go"),
            Message(
                role="assistant",
                content="",
                tool_calls=[ToolCall(id="dup", name="a", arguments={}, issued_by="openai")],
            ),
            Message(role="tool", content="1", tool_call_id="dup", name="a"),
            Message(
                role="assistant",
                content="",
                tool_calls=[ToolCall(id="dup", name="b", arguments={}, issued_by="google")],
            ),
            Message(role="tool", content="2", tool_call_id="dup", name="b"),
        ]
    )
    asyncio.run(provider(handler).chat(request, "m"))

    contents = seen["body"]["contents"]
    assert "id" not in contents[1]["parts"][0]["functionCall"]
    assert "id" not in contents[2]["parts"][0]["functionResponse"]
    assert contents[3]["parts"][0]["functionCall"]["id"] == "dup"
    assert contents[4]["parts"][0]["functionResponse"]["id"] == "dup"


def test_calls_made_by_another_model_get_the_documented_placeholder():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json_body(request)
        return httpx.Response(200, json=answer([{"text": "ok"}]))

    calls = [
        ToolCall(id="call_1", name="a", arguments={}),
        ToolCall(id="call_2", name="b", arguments={}),
    ]
    request = ChatRequest(
        messages=[
            Message(role="user", content="go"),
            Message(role="assistant", content="", tool_calls=calls),
            Message(role="tool", content="1", tool_call_id="call_1", name="a"),
            Message(role="tool", content="2", tool_call_id="call_2", name="b"),
        ]
    )
    asyncio.run(provider(handler).chat(request, "m"))
    parts = seen["body"]["contents"][1]["parts"]
    assert parts[0]["thoughtSignature"] == FOREIGN_CALL_SIGNATURE
    assert "thoughtSignature" not in parts[1]


@pytest.mark.parametrize(
    ("status", "error"),
    [
        (400, InvalidRequestError),
        (403, AuthenticationError),
        (429, RateLimitError),
        (503, ProviderUnavailableError),
    ],
)
def test_http_errors_map_to_provider_errors(status, error):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json={"error": {"message": "nope"}})

    with pytest.raises(error):
        asyncio.run(provider(handler).chat(ask(), "m"))


def test_an_invalid_api_key_is_an_authentication_error_despite_http_400():
    # The body Google documents for a bad key: HTTP 400, not 401. Another
    # provider's model can still answer, so the router must fall back.
    body = {
        "error": {
            "code": 400,
            "message": "API key not valid. Please pass a valid API key.",
            "status": "INVALID_ARGUMENT",
            "details": [
                {
                    "@type": "type.googleapis.com/google.rpc.ErrorInfo",
                    "reason": "API_KEY_INVALID",
                    "domain": "googleapis.com",
                    "metadata": {"service": "generativelanguage.googleapis.com"},
                },
                {
                    "@type": "type.googleapis.com/google.rpc.LocalizedMessage",
                    "locale": "en-US",
                    "message": "API key not valid. Please pass a valid API key.",
                },
            ],
        }
    }

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json=body)

    with pytest.raises(AuthenticationError, match="HTTP 400") as caught:
        asyncio.run(provider(handler).chat(ask(), "m"))
    assert caught.value.retryable
    assert caught.value.status_code == 400


@pytest.mark.parametrize(
    "body",
    [
        {"error": {"code": 400, "status": "INVALID_ARGUMENT", "details": [{"reason": "OTHER"}]}},
        {"error": {"code": 400, "message": "API_KEY_INVALID mentioned only in text"}},
        {"error": "API_KEY_INVALID"},
        ["API_KEY_INVALID"],
    ],
)
def test_other_http_400_answers_stay_invalid_requests(body):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json=body)

    with pytest.raises(InvalidRequestError) as caught:
        asyncio.run(provider(handler).chat(ask(), "m"))
    assert not caught.value.retryable


def test_a_blocked_prompt_is_refused_as_an_invalid_request():
    # A refusal of this prompt says nothing about the model's health: no
    # fallback, and the circuit breaker does not count it.
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"promptFeedback": {"blockReason": "SAFETY"}})

    with pytest.raises(InvalidRequestError, match="prompt blocked: SAFETY") as caught:
        asyncio.run(provider(handler).chat(ask(), "m"))
    assert not caught.value.retryable
    assert caught.value.usage.prompt_tokens == 0  # no usage reported here


def test_no_candidates_without_a_block_reason_is_a_response_error():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"candidates": []})

    with pytest.raises(ProviderResponseError, match="no candidates"):
        asyncio.run(provider(handler).chat(ask(), "m"))


@pytest.mark.parametrize("finish", ["SAFETY", "RECITATION", "PROHIBITED_CONTENT", "SPII"])
def test_an_empty_answer_refused_for_its_content_is_an_invalid_request(finish):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=answer([], finish=finish))

    with pytest.raises(InvalidRequestError, match=finish) as caught:
        asyncio.run(provider(handler).chat(ask(), "m"))
    # Billed (9 prompt, 4 answer and 2 thinking tokens): counted by the router.
    assert caught.value.usage.total_tokens == 15


@pytest.mark.parametrize("finish", ["STOP", None, "MAX_TOKENS", "OTHER", "MALFORMED_FUNCTION_CALL"])
def test_an_empty_answer_stopped_for_another_reason_is_returned_for_the_router(finish):
    # Not a refusal: the adapter returns it as is, and the router counts it as
    # the model failing (see the next test).
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=answer([{"thought": True, "text": "hmm"}], finish=finish))

    response = asyncio.run(provider(handler).chat(ask(), "m"))
    assert response.content == "" and response.tool_calls == []
    assert response.finish_reason == finish
    assert response.usage.completion_tokens == 6


def test_an_empty_gemini_answer_falls_back_to_the_next_model():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=answer([], finish="STOP"))

    backup = FakeProvider("openai")
    router = ModelRouter(
        ProviderRegistry([provider(handler), backup]), "google/m", ["openai/backup"]
    )
    response = asyncio.run(router.chat(ask()))
    assert response.content == "openai:backup"


@pytest.mark.parametrize(
    "payload",
    [
        {"candidates": ["x"]},
        {"candidates": [{"content": {"parts": "x"}}]},
        {"candidates": [{"content": {"parts": ["x"]}}]},
        {"candidates": [{"content": {"parts": [{"functionCall": {"args": {}}}]}}]},
        # Usage that is not an object: an unusable answer, so the router falls back.
        answer([{"text": "hi"}], usageMetadata=[9, 4]),
        answer([{"text": "hi"}], usageMetadata={"promptTokenCount": "9"}),
        answer([{"text": "hi"}], usageMetadata={"thoughtsTokenCount": True}),
        # Metadata that is not text: an unusable answer too, not a crash.
        answer([{"text": "hi"}], finish=["STOP"]),
        answer([{"text": "hi"}], modelVersion=7),
    ],
)
def test_malformed_answers_are_response_errors(payload):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    with pytest.raises(ProviderResponseError):
        asyncio.run(provider(handler).chat(ask(), "m"))


@pytest.mark.parametrize(
    "payload",
    [
        answer([{"text": "hi"}], finish={"reason": "STOP"}),
        answer([{"text": "hi"}], modelVersion=["gemini-test-001"]),
    ],
)
def test_malformed_gemini_metadata_falls_back_to_the_next_model(payload):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    with pytest.raises(ProviderResponseError) as caught:
        asyncio.run(provider(handler).chat(ask(), "m"))
    # Billed (9 prompt, 4 answer and 2 thinking tokens) although unusable.
    assert caught.value.usage.total_tokens == 15

    backup = FakeProvider("openai")
    router = ModelRouter(
        ProviderRegistry([provider(handler), backup]), "google/m", ["openai/backup"]
    )
    response = asyncio.run(router.chat(ask()))
    assert response.content == "openai:backup"
    assert response.usage.total_tokens == 15  # the backup's own usage is 0


def test_a_refusal_stays_final_whatever_the_model_name():
    # The model name is checked after the refusal: an empty safety refusal
    # with a malformed modelVersion is still a refusal, not retried elsewhere.
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=answer([], finish="SAFETY", modelVersion=7))

    backup = FakeProvider("openai")
    router = ModelRouter(
        ProviderRegistry([provider(handler), backup]), "google/m", ["openai/backup"]
    )
    with pytest.raises(InvalidRequestError, match="SAFETY") as caught:
        asyncio.run(router.chat(ask()))
    assert caught.value.usage.total_tokens == 15
    assert backup.calls == []
