"""Base interface every LLM provider adapter implements."""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from typing import Any

import httpx

from .errors import (
    InvalidRequestError,
    ProviderError,
    ProviderResponseError,
    ProviderUnavailableError,
    error_for_status,
)
from .types import ChatRequest, ChatResponse, Usage


def usage_object(provider: str, value: Any) -> dict[str, Any]:
    """A provider's token usage object, ``{}`` when the answer has none.

    Anything else than an object is an unusable answer, so the router tries
    the next model instead of failing on it.
    """
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ProviderResponseError(provider, "usage is not an object")
    return value


def token_count(provider: str, value: Any) -> int:
    """A token count from a usage object: 0 when missing; anything else than
    a non-negative integer is an unusable answer (the router falls back)."""
    if value is None:
        return 0
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ProviderResponseError(provider, "a token count is not a non-negative integer")
    return value


def refusal(provider: str, message: str, usage: Usage) -> InvalidRequestError:
    """The error for a request refused for its content: final (no fallback,
    not counted by the circuit breaker), with the tokens it was billed."""
    error = InvalidRequestError(provider, message)
    error.usage = usage
    return error


class LLMProvider(ABC):
    """A backend able to run chat completions for one or more models.

    Adapters must raise :class:`~app.core.llm.errors.ProviderError` subclasses
    (never raw ``httpx`` exceptions) so the router can decide on fallback.
    """

    #: Name used in model references, e.g. ``ollama`` in ``ollama/llama3.1``.
    name: str

    @abstractmethod
    async def chat(self, request: ChatRequest, model: str) -> ChatResponse:
        """Run a chat completion with ``model`` on this provider."""

    async def aclose(self) -> None:
        """Release network resources. Default: nothing to release."""
        return None


class HTTPProvider(LLMProvider):
    """Shared plumbing for adapters that talk JSON over HTTP."""

    def __init__(
        self,
        base_url: str,
        *,
        headers: dict[str, str] | None = None,
        timeout: float = 60.0,
        client: httpx.AsyncClient | None = None,
    ):
        # A caller-supplied client (e.g. with a mock transport in tests) is used as is.
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=timeout)
        self._base_url = base_url.rstrip("/")
        self._headers = headers or {}

    async def _post_json(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        url = f"{self._base_url}{path}"
        try:
            response = await self._client.post(url, json=payload, headers=self._headers)
        except httpx.TimeoutException as exc:
            raise ProviderUnavailableError(self.name, f"timeout calling {url}") from exc
        except httpx.HTTPError as exc:
            raise ProviderUnavailableError(
                self.name, f"network error calling {url}: {exc}"
            ) from exc

        if response.status_code >= 400:
            raise self._status_error(response.status_code, response.text)

        try:
            data = response.json()
        except json.JSONDecodeError as exc:
            raise ProviderResponseError(self.name, "response is not valid JSON") from exc
        if not isinstance(data, dict):
            raise ProviderResponseError(self.name, "response JSON is not an object")
        return data

    def _status_error(self, status_code: int, body: str) -> ProviderError:
        """The error for an HTTP error answer; adapters refine it for their API."""
        return error_for_status(self.name, status_code, body)

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()
