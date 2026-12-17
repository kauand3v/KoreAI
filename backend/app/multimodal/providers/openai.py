"""OpenAI speech-to-text: ``POST {base}/audio/transcriptions`` (Phase 7.1).

The audio is sent as ``multipart/form-data`` under the name ``audio.<ext>``:
the client's file name never leaves the server. Models:

- ``gpt-transcribe`` (the current one): ``json`` answers with ``text`` and
  the detected ``languages``; a language hint goes in ``languages[]``.
- ``whisper-1`` (legacy): asked for ``verbose_json``, which adds the
  detected ``language`` and the ``duration``.
- other models (``gpt-4o-transcribe``, ``gpt-4o-mini-transcribe``): ``json``
  with ``text``; a hint goes in ``language``.

A rate limit, a ``5xx`` answer or a network error is tried once more after a
short wait, then reported (the router falls back or answers ``503``).
``401``/``403`` and ``400`` are not retried. Nothing here logs the audio,
the transcript or the provider's answer.
"""

from __future__ import annotations

import asyncio
import json
import math
import re
from typing import Any

import httpx

from app.core.llm.errors import (
    ConfigurationError,
    ProviderResponseError,
    ProviderUnavailableError,
    RateLimitError,
    error_for_status,
)
from app.core.llm.providers.openai import DEFAULT_OPENAI_URL

from ..speech import SpeechToTextProvider, Transcript, TranscriptionRequest

# ISO 639-1 / 639-3 codes, optionally with a region (zh-tw): what the API takes.
_LANGUAGE_CODE = re.compile(r"^[a-z]{2,3}(-[a-z]{2,4})?$")


def is_language_code(value: str) -> bool:
    return bool(_LANGUAGE_CODE.fullmatch(value))


class OpenAISpeechProvider(SpeechToTextProvider):
    name = "openai"

    def __init__(
        self,
        api_key: str,
        base_url: str = DEFAULT_OPENAI_URL,
        *,
        timeout: float = 125.0,
        client: httpx.AsyncClient | None = None,
        retry_delay_seconds: float = 0.5,
    ):
        if not api_key:
            raise ConfigurationError("the OpenAI speech adapter requires OPENAI_API_KEY")
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=timeout)
        self._url = f"{base_url.rstrip('/')}/audio/transcriptions"
        self._headers = {"Authorization": f"Bearer {api_key}"}
        self._retry_delay = retry_delay_seconds

    async def transcribe(self, model: str, request: TranscriptionRequest) -> Transcript:
        audio = await asyncio.to_thread(request.path.read_bytes)
        try:
            return await self._send(model, request, audio)
        except (RateLimitError, ProviderUnavailableError):
            await asyncio.sleep(self._retry_delay)
            return await self._send(model, request, audio)

    async def _send(self, model: str, request: TranscriptionRequest, audio: bytes) -> Transcript:
        fields: dict[str, Any] = {"model": model, "response_format": _response_format(model)}
        if request.language:
            fields[_language_field(model)] = [request.language]
        files = {"file": (f"audio{request.format.extension}", audio, request.format.mime_type)}
        try:
            response = await self._client.post(
                self._url, data=fields, files=files, headers=self._headers
            )
        except httpx.TimeoutException as exc:
            raise ProviderUnavailableError(self.name, "timeout calling the API") from exc
        except httpx.HTTPError as exc:
            raise ProviderUnavailableError(
                self.name, f"network error calling the API: {type(exc).__name__}"
            ) from exc
        if response.status_code >= 400:
            raise error_for_status(self.name, response.status_code, response.text)
        return self._transcript(model, request, response)

    def _transcript(
        self, model: str, request: TranscriptionRequest, response: httpx.Response
    ) -> Transcript:
        try:
            data = response.json()
        except json.JSONDecodeError as exc:
            raise ProviderResponseError(self.name, "response is not valid JSON") from exc
        if not isinstance(data, dict) or not isinstance(data.get("text"), str):
            raise ProviderResponseError(self.name, "response has no text")
        return Transcript(
            text=data["text"],
            language=_detected_language(data) or request.language,
            duration_seconds=_duration(data),
            provider=self.name,
            model=model,
        )

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()


def _response_format(model: str) -> str:
    return "verbose_json" if model == "whisper-1" else "json"


def _language_field(model: str) -> str:
    return "languages[]" if model.startswith("gpt-transcribe") else "language"


def _detected_language(data: dict[str, Any]) -> str | None:
    languages = data.get("languages")
    if isinstance(languages, list):
        for item in languages:
            code = item.get("code") if isinstance(item, dict) else None
            if isinstance(code, str) and is_language_code(code.lower()):
                return code.lower()
    language = data.get("language")
    # whisper-1 names the language ("portuguese"): only codes are passed on.
    if isinstance(language, str) and is_language_code(language.lower()):
        return language.lower()
    return None


def _duration(data: dict[str, Any]) -> float | None:
    usage = data.get("usage")
    seconds = usage.get("seconds") if isinstance(usage, dict) else None
    for value in (data.get("duration"), seconds):
        if (
            isinstance(value, int | float)
            and not isinstance(value, bool)
            and math.isfinite(value)
            and value >= 0
        ):
            return float(value)
    return None
