"""Adapter for the Google Gemini API (``generateContent``; Phase 6, "Expand provider routing").

Translation from the provider-neutral types:

- ``system`` messages become ``systemInstruction`` (joined in order).
- ``assistant`` messages are ``model`` turns; a tool call is a
  ``functionCall`` part, and each ``tool`` message a ``functionResponse``
  part in a ``user`` turn (consecutive results share one turn).
- Tool schemas are sent as ``parametersJsonSchema`` (full JSON Schema).
- Gemini returns a *thought signature* with function calls that must be
  sent back with them; it is kept on :attr:`ToolCall.signature`. Calls made
  by another model (after a fallback) have none, and are sent with the
  placeholder Google documents for calls the API did not generate.

Embeddings are not implemented for this provider.
"""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import quote

import httpx

from ..base import HTTPProvider, refusal, token_count, usage_object
from ..errors import (
    AuthenticationError,
    ConfigurationError,
    InvalidRequestError,
    ProviderError,
    ProviderResponseError,
)
from ..types import ChatRequest, ChatResponse, Message, ToolCall, Usage

DEFAULT_GOOGLE_URL = "https://generativelanguage.googleapis.com/v1beta"
#: Documented by Google for function calls the API did not generate itself.
FOREIGN_CALL_SIGNATURE = "skip_thought_signature_validator"

#: Finish reasons that mean the content of this request was refused (Gemini
#: API FinishReason). An empty answer for one of them is the request's problem,
#: so it is not retried with another model nor counted by the circuit breaker.
REFUSAL_REASONS = frozenset(
    {
        "SAFETY",
        "RECITATION",
        "LANGUAGE",
        "BLOCKLIST",
        "PROHIBITED_CONTENT",
        "SPII",
        "IMAGE_SAFETY",
        "IMAGE_PROHIBITED_CONTENT",
        "IMAGE_RECITATION",
        "ESCALATION",
    }
)


class GoogleProvider(HTTPProvider):
    name = "google"

    def __init__(
        self,
        api_key: str,
        base_url: str = DEFAULT_GOOGLE_URL,
        *,
        timeout: float = 60.0,
        client: httpx.AsyncClient | None = None,
    ):
        if not api_key:
            raise ConfigurationError("GoogleProvider requires an API key (GOOGLE_API_KEY)")
        super().__init__(
            base_url, headers={"x-goog-api-key": api_key}, timeout=timeout, client=client
        )

    def _status_error(self, status_code: int, body: str) -> ProviderError:
        # Gemini rejects an invalid API key with HTTP 400 (INVALID_ARGUMENT,
        # reason API_KEY_INVALID), not 401: a credential problem of this
        # provider, so the router falls back and the circuit breaker counts it.
        if status_code == 400 and "API_KEY_INVALID" in _error_reasons(body):
            return AuthenticationError(
                self.name, f"HTTP {status_code}: {body[:500]}", status_code=status_code
            )
        return super()._status_error(status_code, body)

    async def chat(self, request: ChatRequest, model: str) -> ChatResponse:
        system, contents = _wire_contents(request.messages)
        if not contents:
            raise InvalidRequestError(self.name, "the request has no user or assistant message")
        payload: dict[str, Any] = {"contents": contents}
        if system:
            payload["systemInstruction"] = {"parts": [{"text": system}]}
        config: dict[str, Any] = {}
        if request.temperature is not None:
            config["temperature"] = request.temperature
        if request.max_tokens is not None:
            config["maxOutputTokens"] = request.max_tokens
        if config:
            payload["generationConfig"] = config
        if request.tools:
            payload["tools"] = [
                {
                    "functionDeclarations": [
                        {
                            "name": tool.name,
                            "description": tool.description,
                            "parametersJsonSchema": tool.parameters,
                        }
                        for tool in request.tools
                    ]
                }
            ]

        name = model.removeprefix("models/")
        data = await self._post_json(f"/models/{quote(name, safe='-._')}:generateContent", payload)

        counts = usage_object(self.name, data.get("usageMetadata"))
        usage = Usage(
            prompt_tokens=token_count(self.name, counts.get("promptTokenCount")),
            # Thinking tokens are billed as output tokens.
            completion_tokens=token_count(self.name, counts.get("candidatesTokenCount"))
            + token_count(self.name, counts.get("thoughtsTokenCount")),
        )
        candidates = data.get("candidates")
        if not isinstance(candidates, list) or not candidates:
            feedback = data.get("promptFeedback") or {}
            reason = feedback.get("blockReason") if isinstance(feedback, dict) else None
            if reason:
                # A refusal of this prompt, not a sign that the model is down:
                # not retried elsewhere and not counted by its circuit breaker.
                raise refusal(self.name, f"prompt blocked: {reason}", usage)
            raise ProviderResponseError(self.name, "response has no candidates")
        candidate = candidates[0]
        if not isinstance(candidate, dict):
            raise ProviderResponseError(self.name, "candidate is not an object")
        content = candidate.get("content") or {}
        parts = content.get("parts") if isinstance(content, dict) else None
        if parts is None:
            parts = []
        if not isinstance(parts, list):
            raise ProviderResponseError(self.name, "candidate content has no parts list")
        texts: list[str] = []
        calls: list[ToolCall] = []
        for part in parts:
            if not isinstance(part, dict):
                raise ProviderResponseError(self.name, "content part is not an object")
            if part.get("thought") is True:
                continue  # a thought summary, not part of the answer
            if "functionCall" in part:
                call = part["functionCall"]
                try:
                    calls.append(
                        ToolCall.from_wire(
                            call.get("id"),
                            call["name"],
                            call.get("args"),
                            signature=part.get("thoughtSignature"),
                            provider=self.name,
                        )
                    )
                except (KeyError, TypeError, AttributeError, ValueError) as exc:
                    raise ProviderResponseError(self.name, "malformed functionCall part") from exc
            elif isinstance(part.get("text"), str):
                texts.append(part["text"])
        # Unusable metadata: the router tries the next model and still counts
        # the tokens this answer was billed.
        finish = candidate.get("finishReason")
        if finish is not None and not isinstance(finish, str):
            raise _unusable(self.name, "finishReason is not text", usage)
        if not texts and not calls and finish in REFUSAL_REASONS:
            raise refusal(self.name, f"no answer (finish reason {finish})", usage)
        # Any other empty answer is returned as is: the router counts it as
        # this model failing and tries the next one. The model name is checked
        # after the refusal, so a refusal stays final whatever the name.
        version = data.get("modelVersion")
        if version is not None and not isinstance(version, str):
            raise _unusable(self.name, "modelVersion is not text", usage)

        return ChatResponse(
            content="".join(texts),
            tool_calls=calls,
            provider=self.name,
            model=version or name,
            usage=usage,
            finish_reason=finish,
        )


def _error_reasons(body: str) -> set[str]:
    """The ``ErrorInfo`` reasons of a Google API error body (none if it is not one)."""
    try:
        error = json.loads(body).get("error")
        details = error.get("details") if isinstance(error, dict) else None
    except (ValueError, AttributeError):
        return set()
    if not isinstance(details, list):
        return set()
    return {
        detail["reason"]
        for detail in details
        if isinstance(detail, dict) and isinstance(detail.get("reason"), str)
    }


def _wire_contents(messages: list[Message]) -> tuple[str, list[dict[str, Any]]]:
    """Neutral messages as Gemini ``systemInstruction`` text and ``contents``."""
    system: list[str] = []
    contents: list[dict[str, Any]] = []
    # Gemini wants its call ids back on the calls and their results (to match
    # parallel calls). Only ids Gemini issued are sent: a call's own issuer
    # decides, and a result is matched against the Gemini ids of the turn it
    # answers, so an id another provider made (after a fallback) is left out
    # even if it equals a Gemini id from another turn.
    turn_ids: set[str] = set()
    for message in messages:
        if message.role == "system":
            system.append(message.content)
            continue
        if message.role == "tool":
            response: dict[str, Any] = {
                "name": message.name or "",
                "response": {"result": message.content},
            }
            if message.tool_call_id in turn_ids:
                response["id"] = message.tool_call_id
            part = {"functionResponse": response}
            last = contents[-1] if contents else None
            if last is not None and last["role"] == "user" and _only_responses(last):
                last["parts"].append(part)
            else:
                contents.append({"role": "user", "parts": [part]})
            continue
        role = "model" if message.role == "assistant" else "user"
        if role == "model":
            turn_ids = {
                call.id for call in message.tool_calls if call.issued_by == GoogleProvider.name
            }
        parts: list[dict[str, Any]] = []
        if message.content:
            parts.append({"text": message.content})
        for index, call in enumerate(message.tool_calls if role == "model" else ()):
            function_call: dict[str, Any] = {"name": call.name, "args": call.arguments}
            if call.issued_by == GoogleProvider.name:
                function_call["id"] = call.id
            part: dict[str, Any] = {"functionCall": function_call}
            if call.signature:
                part["thoughtSignature"] = call.signature
            elif index == 0 and not any(c.signature for c in message.tool_calls):
                # Calls made by another model: the first call of a turn carries
                # the signature, so it gets the documented placeholder.
                part["thoughtSignature"] = FOREIGN_CALL_SIGNATURE
            parts.append(part)
        if not parts:
            parts.append({"text": ""})
        contents.append({"role": role, "parts": parts})
    return "\n\n".join(system), contents


def _unusable(provider: str, message: str, usage: Usage) -> ProviderResponseError:
    """A retryable error for an answer that cannot be used, with its billed tokens."""
    error = ProviderResponseError(provider, message)
    error.usage = usage
    return error


def _only_responses(content: dict[str, Any]) -> bool:
    return all("functionResponse" in part for part in content["parts"])
