"""Multimodal settings from the environment."""

import pytest
from pydantic import ValidationError

from app.core.llm.types import ModelRef
from app.multimodal import Modality, MultimodalSettings


def test_defaults():
    settings = MultimodalSettings.from_env({})
    assert settings.tmp_dir == "/tmp/koreai-media"  # noqa: S108
    assert (settings.max_active, settings.max_active_per_tenant) == (4, 2)
    assert settings.audio_max_bytes == 25_000_000
    assert settings.audio_formats == ("mp3", "wav", "ogg", "flac", "m4a")
    assert settings.stt_model is None and settings.speech_chain() == []
    limits = settings.audio_limits()
    assert limits.modality is Modality.AUDIO
    assert (limits.min_seconds, limits.max_seconds) == (0.5, 600)


def test_values_from_env(tmp_path):
    settings = MultimodalSettings.from_env(
        {
            "MEDIA_TMP_DIR": str(tmp_path),
            "MEDIA_TMP_MAX_AGE_SECONDS": "120",
            "MEDIA_MAX_ACTIVE": "8",
            "MEDIA_MAX_ACTIVE_PER_TENANT": "",
            "AUDIO_MAX_BYTES": "1000000",
            "AUDIO_MIN_SECONDS": "1",
            "AUDIO_MAX_SECONDS": "60",
            "AUDIO_FORMATS": "mp3, wav",
            "STT_MODEL": "openai/gpt-transcribe",
            "STT_FALLBACK_MODELS": "deepgram/nova-3, local/whisper",
            "STT_TIMEOUT_SECONDS": "30",
            "STT_REGION": "eu",
        }
    )
    assert settings.max_active_per_tenant is None
    assert settings.audio_formats == ("mp3", "wav")
    assert settings.speech_chain() == [
        ModelRef.parse("openai/gpt-transcribe"),
        ModelRef.parse("deepgram/nova-3"),
        ModelRef.parse("local/whisper"),
    ]
    assert settings.audio_limits().formats == frozenset({"mp3", "wav"})
    assert settings.stt_region == "eu"


@pytest.mark.parametrize(
    "env, message",
    [
        ({"MEDIA_TMP_DIR": "relative"}, "absolute"),
        ({"AUDIO_FORMATS": "mp3,webm"}, "unknown formats: webm"),
        ({"AUDIO_FORMATS": " , "}, "at least one format"),
        ({"AUDIO_MIN_SECONDS": "10", "AUDIO_MAX_SECONDS": "5"}, "AUDIO_MIN_SECONDS"),
        ({"STT_FALLBACK_MODELS": "a/b"}, "requires STT_MODEL"),
        ({"STT_MODEL": "a/b", "STT_FALLBACK_MODELS": "a/b"}, "must not repeat"),
        ({"STT_MODEL": "no-slash"}, "expected '<provider>/<model>'"),
        ({"MEDIA_TMP_MAX_AGE_SECONDS": "5"}, "greater than or equal"),
        ({"AUDIO_MAX_BYTES": "0"}, "greater than or equal"),
        ({"STT_TIMEOUT_SECONDS": "0"}, "greater than"),
    ],
)
def test_invalid_values_are_refused(env, message):
    with pytest.raises((ValidationError, ValueError), match=message):
        MultimodalSettings.from_env(env)
