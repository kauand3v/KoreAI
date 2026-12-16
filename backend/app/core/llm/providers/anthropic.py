"""Adapter for the Anthropic Messages API (Phase 6, "Expand provider routing").

Translation from the provider-neutral types:

- ``system`` messages become the top-level ``system`` text (joined in order).
- An ``assistant`` message with tool calls becomes ``text`` and ``tool_use``
  blocks; each ``tool`` message becomes a ``tool_result`` block in a ``user``
  turn, and consecutive results share one turn, as the API expects.
- ``max_tokens`` is required by the API: requests without one use
  ``default_max_tokens`` (``ANTHROPIC_MAX_TOKENS``).

Anthropic has no embeddings endpoint, so this adapter only does chat.
"""

from __future__ import annotations

from typing import Any

import httpx

from ..base import HTTPProvider, refusal, token_count, usage_object
from ..errors import ConfigurationError, InvalidRequestError, ProviderResponseError
from ..types import ChatRequest, ChatResponse, Message, ToolCall, Usage

DEFAULT_ANTHROPIC_URL = "https://api.anthropic.com/v1"
#: Version of the Messages API this adapter speaks (``anthropic-version`` header).
ANTHROPIC_API_VERSION = "2023-06-01"
DEFAULT_MAX_TOKENS = 4096


class AnthropicProvider(HTTPProvider):
    name = "anthropic"

    def __init__(
        self,
        api_key: str,
        base_url: str = DEFAULT_ANTHROPIC_URL,
        *,
        timeout: float = 60.0,
        default_max_tokens: int = DEFAULT_MAX_TOKENS,
        client: httpx.AsyncClient | None = None,
    ):
        if not api_key:
            raise ConfigurationError("AnthropicProvider requires an API key (ANTHROPIC_API_KEY)")
        if default_max_tokens < 1:
            raise ConfigurationError("ANTHROPIC_MAX_TOKENS must be at least 1")
        super().__init__(
            base_url,
            headers={"x-api-key": api_key, "anthropic-version": ANTHROPIC_API_VERSION},
            timeout=timeout,
            client=client,
        )
        self.default_max_tokens = default_max_tokens

    async def chat(self, request: ChatRequest, model: str) -> ChatResponse:
        system, messages = _wire_messages(request.messages)
        if not messages:
            raise InvalidRequestError(self.name, "the request has no user or assistant message")
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "max_tokens": request.max_tokens or self.default_max_tokens,
        }
        if system:
            payload["system"] = system
        if request.temperature is not None:
            # The Messages API accepts 0 to 1.
            payload["temperature"] = min(request.temperature, 1.0)
        if request.tools:
            payload["tools"] = [
                {
                    "name": tool.name,
                    "description": tool.description,
                    "input_schema": tool.parameters,
                }
                for tool in request.tools
            ]

        data = await self._post_json("/messages", payload)

        counts = usage_object(self.name, data.get("usage"))
        usage = Usage(
            prompt_tokens=token_count(self.name, counts.get("input_tokens")),
            completion_tokens=token_count(self.name, counts.get("output_tokens")),
        )
        if data.get("stop_reason") == "refusal":
            # Declined for its content (any text is partial, not an answer):
            # the request's problem, so not retried with another model nor
            # counted by the circuit breaker, as for Gemini's refusals.
            details = data.get("stop_details")
            category = details.get("category") if isinstance(details, dict) else None
            raise refusal(self.name, f"request refused (category {category})", usage)

        blocks = data.get("content")
        if not isinstance(blocks, list):
            raise ProviderResponseError(self.name, "response has no content list")
        texts: list[str] = []
        calls: list[ToolCall] = []
        for block in blocks:
            if not isinstance(block, dict):
                raise ProviderResponseError(self.name, "content block is not an object")
            kind = block.get("type")
            if kind == "text":
                if not isinstance(block.get("text"), str):
                    raise ProviderResponseError(self.name, "text block has no text")
                texts.append(block["text"])
            elif kind == "tool_use":
                try:
                    calls.append(ToolCall.from_wire(block.get("id"), block["name"], block["input"]))
                except (KeyError, ValueError) as exc:
                    raise ProviderResponseError(self.name, "malformed tool_use block") from exc
            # Other block types (e.g. thinking) carry nothing the platform uses.

        return ChatResponse(
            content="".join(texts),
            tool_calls=calls,
            provider=self.name,
            model=data.get("model") or model,
            usage=usage,
            finish_reason=data.get("stop_reason"),
        )


def _wire_messages(messages: list[Message]) -> tuple[str, list[dict[str, Any]]]:
    """Neutral messages as the Messages API ``system`` text and ``messages`` list."""
    system: list[str] = []
    wire: list[dict[str, Any]] = []
    for message in messages:
        if message.role == "system":
            system.append(message.content)
            continue
        if message.role == "tool":
            block = {
                "type": "tool_result",
                "tool_use_id": message.tool_call_id or "",
                "content": message.content,
            }
            last = wire[-1] if wire else None
            if last is not None and last["role"] == "user" and _only_tool_results(last):
                last["content"].append(block)
            else:
                wire.append({"role": "user", "content": [block]})
            continue
        if message.role == "assistant" and message.tool_calls:
            content: list[dict[str, Any]] = []
            if message.content:
                # The API refuses empty text blocks.
                content.append({"type": "text", "text": message.content})
            content.extend(
                # Arguments the model got wrong are replayed as an empty object:
                # the tool result that follows explains the problem.
                {"type": "tool_use", "id": call.id, "name": call.name, "input": call.arguments}
                for call in message.tool_calls
            )
            wire.append({"role": "assistant", "content": content})
            continue
        wire.append({"role": message.role, "content": message.content})
    return "\n\n".join(system), wire


def _only_tool_results(message: dict[str, Any]) -> bool:
    content = message["content"]
    return isinstance(content, list) and all(b.get("type") == "tool_result" for b in content)
