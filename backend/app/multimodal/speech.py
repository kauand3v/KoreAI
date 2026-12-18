"""Speech-to-text behind a provider-neutral interface.

Consumers (the transcription endpoint, :mod:`app.api.routes.audio`) only
see :class:`SpeechRouter` and :class:`Transcript`. A provider adapter
implements :class:`SpeechToTextProvider` and raises the provider errors of
the LLM layer (:mod:`app.core.llm.errors`), so outages, rate limits,
rejected credentials and invalid requests mean the same thing for speech as
for chat. The adapters live in :mod:`app.multimodal.providers` (OpenAI since
Phase 7.1).

The router tries the models of ``STT_MODEL`` and ``STT_FALLBACK_MODELS`` in
order, each with ``STT_TIMEOUT_SECONDS``, behind a circuit breaker per model
(the same breaker as chat models). It falls back on outages, timeouts, rate
limits, rejected credentials and unusable answers; an invalid request
(the audio itself) is not retried elsewhere, and neither is an unexpected
error in an adapter (a bug), which answers ``provider_error`` (502). There is no cache: text
derived from audio is never written to Redis or memory caches.

Nothing here logs audio or transcribed text: failures are logged with the
provider, model and error type only.
"""

from __future__ import annotations

import asyncio
import logging
from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel, Field

from app.core.llm.circuit import CircuitBreakers, Ticket
from app.core.llm.errors import (
    AuthenticationError,
    ConfigurationError,
    InvalidRequestError,
    ProviderError,
)
from app.core.llm.types import ModelRef

from .errors import (
    MediaRejectedError,
    MediaUnavailableError,
    NoSpeechError,
    ProviderFailureError,
    ProviderMisconfiguredError,
    ProviderTimeoutError,
)
from .formats import MediaFormat

logger = logging.getLogger(__name__)


class Transcript(BaseModel):
    """What a provider returned. ``language`` is the detected (or requested)
    language as the provider reports it, when it does."""

    text: str
    language: str | None = None
    duration_seconds: float | None = Field(default=None, ge=0)
    provider: str
    model: str


@dataclass(frozen=True)
class TranscriptionRequest:
    """Audio to transcribe: a file in a temporary workspace (see
    :mod:`.tempfiles`), already validated."""

    path: Path
    format: MediaFormat
    duration_seconds: float | None = None
    #: Language hint (ISO 639-1, e.g. ``pt``), when the caller knows it.
    language: str | None = None

    def __repr__(self) -> str:  # never print paths of user media in logs
        return f"TranscriptionRequest(format={self.format.name!r}, language={self.language!r})"


class SpeechToTextProvider(ABC):
    """One provider's speech-to-text API."""

    #: The provider name used in ``<provider>/<model>`` references.
    name: str

    @abstractmethod
    async def transcribe(self, model: str, request: TranscriptionRequest) -> Transcript:
        """Transcribe ``request`` with ``model``. Raise the errors of
        :mod:`app.core.llm.errors` on failure."""

    async def aclose(self) -> None:  # noqa: B027 - optional hook
        """Release connections. Called once at shutdown."""


def _describe(exc: BaseException) -> str:
    status = getattr(exc, "status_code", None)
    return type(exc).__name__ + (f" status={status}" if status else "")


class SpeechRouter:
    def __init__(
        self,
        providers: Mapping[str, SpeechToTextProvider],
        chain: Sequence[ModelRef],
        *,
        timeout_seconds: float,
        breakers: CircuitBreakers | None = None,
    ):
        if not chain:
            raise ValueError("a speech model chain needs at least one model")
        missing = sorted({ref.provider for ref in chain} - providers.keys())
        if missing:
            available = ", ".join(sorted(providers)) or "none"
            raise ValueError(
                f"no speech-to-text adapter for provider(s) {', '.join(missing)} "
                f"(available: {available})"
            )
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        self.providers = dict(providers)
        self._chain = list(chain)
        self.timeout_seconds = timeout_seconds
        self.breakers = breakers

    def chain(self) -> list[ModelRef]:
        return list(self._chain)

    async def transcribe(self, request: TranscriptionRequest) -> Transcript:
        """The first usable transcript from the chain.

        Raises :class:`MediaRejectedError` (``media_unprocessable``) when a
        provider rejects the audio itself, ``no_speech_detected`` when the
        text is empty, and when every model failed:
        :class:`ProviderMisconfiguredError` if all refused the credentials,
        :class:`ProviderTimeoutError` if all timed out, otherwise
        :class:`MediaUnavailableError` (with ``Retry-After`` when a breaker
        says when to try again).
        """
        failures: list[str] = []
        retry_after: list[float] = []
        for ref in self._chain:
            provider = self.providers[ref.provider]
            ticket = None
            if self.breakers is not None:
                ticket = self.breakers.acquire(ref)
                if ticket is None:
                    failures.append("circuit_open")
                    retry_after.append(self.breakers.retry_in(ref))
                    continue
            try:
                async with asyncio.timeout(self.timeout_seconds):
                    transcript = await provider.transcribe(ref.model, request)
            except asyncio.CancelledError:
                if self.breakers is not None:
                    self.breakers.release(ref, ticket)
                raise
            except TimeoutError:
                self._failed(ref, ticket, "timeout")
                failures.append("timeout")
                continue
            except InvalidRequestError as exc:
                # The audio itself was refused: another model will not help,
                # and the model is not unhealthy.
                if self.breakers is not None:
                    self.breakers.release(ref, ticket)
                logger.warning(
                    "speech provider rejected the audio provider=%s model=%s error=%s",
                    ref.provider,
                    ref.model,
                    _describe(exc),
                )
                raise MediaRejectedError(
                    "the speech provider could not process this audio", code="media_unprocessable"
                ) from None
            except (AuthenticationError, ConfigurationError) as exc:
                self._failed(ref, ticket, _describe(exc))
                failures.append("auth")
                continue
            except ProviderError as exc:
                self._failed(ref, ticket, _describe(exc))
                failures.append("unavailable")
                continue
            except Exception as exc:
                # A bug in an adapter is not an outage: free the breaker's
                # probe slot and do not try another model. The original error
                # is dropped, not chained: it may quote the provider's answer
                # (the transcribed text), which must not reach logs or traces.
                if self.breakers is not None:
                    self.breakers.release(ref, ticket)
                logger.error(
                    "speech provider failed unexpectedly provider=%s model=%s error=%s",
                    ref.provider,
                    ref.model,
                    type(exc).__name__,
                )
                raise ProviderFailureError("the speech provider failed unexpectedly") from None
            if self.breakers is not None:
                self.breakers.success(ref, ticket)
            if not transcript.text.strip():
                raise NoSpeechError(
                    "no speech was detected in the audio",
                    provider=transcript.provider,
                    model=transcript.model,
                )
            return transcript
        if all(kind == "auth" for kind in failures):
            raise ProviderMisconfiguredError(
                "the speech provider refused the configured credentials"
            )
        if all(kind == "timeout" for kind in failures):
            raise ProviderTimeoutError("the speech provider did not answer in time")
        wait = min((seconds for seconds in retry_after if seconds > 0), default=None)
        raise MediaUnavailableError("no speech provider is available right now", retry_after=wait)

    def _failed(self, ref: ModelRef, ticket: Ticket | None, error: str) -> None:
        logger.warning(
            "speech provider failed provider=%s model=%s error=%s", ref.provider, ref.model, error
        )
        if self.breakers is not None:
            self.breakers.failure(ref, ticket)

    async def aclose(self) -> None:
        for provider in self.providers.values():
            try:
                await provider.aclose()
            except Exception as exc:
                logger.error(
                    "closing speech provider failed provider=%s error=%s",
                    provider.name,
                    type(exc).__name__,
                )
