"""Speech-to-text adapters (Phase 7.1) and the registry that builds them.

Each adapter implements :class:`app.multimodal.speech.SpeechToTextProvider`
and raises the provider errors of the LLM layer. Only the adapters that
``STT_MODEL`` and ``STT_FALLBACK_MODELS`` name are built, so an unused
provider needs no credentials.
"""

from __future__ import annotations

from app.core.llm.config import LLMSettings

from ..config import MultimodalSettings
from ..speech import SpeechToTextProvider
from .openai import OpenAISpeechProvider

__all__ = ["OpenAISpeechProvider", "build_speech_providers"]


def build_speech_providers(
    llm: LLMSettings, settings: MultimodalSettings
) -> dict[str, SpeechToTextProvider]:
    """The adapters the speech chain uses, by provider name. A provider the
    chain names without an adapter is left out (the speech router then
    refuses the configuration, naming the adapters available)."""
    names = {ref.provider for ref in settings.speech_chain()}
    providers: dict[str, SpeechToTextProvider] = {}
    if "openai" in names:
        if llm.openai_api_key is None:
            raise ValueError("STT_MODEL uses an openai model: set OPENAI_API_KEY")
        providers["openai"] = OpenAISpeechProvider(
            llm.openai_api_key.get_secret_value(),
            settings.openai_stt_base_url or llm.openai_base_url,
            # The router's per-attempt limit (STT_TIMEOUT_SECONDS) is the one
            # that applies; the HTTP timeout is only a backstop.
            timeout=settings.stt_timeout_seconds + 5,
        )
    return providers
