"""The runtime: admission (shutdown, tenant modality, concurrency), workspaces,
drain, build from settings, and no media left in storage or logs."""

import asyncio
import logging
import os

import pytest

from app.core.db import SQLiteDatabase
from app.multimodal import (
    FORMATS_BY_NAME,
    MediaBusyError,
    MediaSlots,
    MediaUnavailableError,
    Modality,
    ModalityNotAllowedError,
    MultimodalSettings,
    ProcessingNotice,
    SpeechToTextProvider,
    Transcript,
    TranscriptionRequest,
    build_multimodal_runtime,
    check_duration,
    identify,
)
from app.security import AuditLog, InMemoryAuditStore
from app.security.tenants import TenantPermissions
from tests.multimodal.samples import wav_bytes

SENTINEL_TEXT = "sentinel transcript 7f3a"


def settings_for(root, **values) -> MultimodalSettings:
    return MultimodalSettings(tmp_dir=str(root), **values)


def test_slots_cap_in_total_and_per_tenant():
    slots = MediaSlots(3, 2)
    with slots.acquire("acme"), slots.acquire("acme"):
        with pytest.raises(MediaBusyError, match="for this tenant") as err:
            with slots.acquire("acme"):
                pass
        assert err.value.headers() == {"Retry-After": "1"}
        with slots.acquire("globex"):
            assert (slots.active, slots.active_for("acme")) == (3, 2)
            with pytest.raises(MediaBusyError, match="in progress"):
                with slots.acquire("initech"):
                    pass
    assert slots.active == 0 and slots.active_for("acme") == 0


def test_slots_are_released_after_an_error():
    slots = MediaSlots(1)
    with pytest.raises(RuntimeError):
        with slots.acquire(None):
            raise RuntimeError("boom")
    with slots.acquire(None):
        assert slots.active == 1


def test_slots_check_their_limits():
    with pytest.raises(ValueError):
        MediaSlots(0)
    with pytest.raises(ValueError):
        MediaSlots(1, 0)


def test_processing_gives_a_workspace_and_removes_it(media_root):
    runtime = build_multimodal_runtime(settings_for(media_root))

    async def scenario():
        async with runtime.processing("acme", Modality.AUDIO) as workspace:
            path = await workspace.write(b"x", suffix=".wav")
            assert path.exists() and runtime.slots.active == 1
        return path

    path = asyncio.run(scenario())
    assert not path.exists() and runtime.slots.active == 0
    assert list(media_root.iterdir()) == []


def test_tenant_permissions_narrow_modalities(media_root):
    permissions = TenantPermissions.model_validate(
        {"tenants": {"acme": {"modalities": ["image"]}, "globex": {"modalities": []}}}
    )
    runtime = build_multimodal_runtime(settings_for(media_root), tenant_permissions=permissions)

    async def use(tenant):
        async with runtime.processing(tenant, Modality.AUDIO):
            pass

    for tenant in ("acme", "globex"):
        with pytest.raises(ModalityNotAllowedError) as err:
            asyncio.run(use(tenant))
        assert err.value.status_code == 403
    asyncio.run(use("initech"))  # default: everything
    assert runtime.allows("acme", Modality.IMAGE)


def test_concurrency_limit_answers_busy(media_root):
    runtime = build_multimodal_runtime(
        settings_for(media_root, max_active=1, max_active_per_tenant=None)
    )

    async def scenario():
        async with runtime.processing("acme", Modality.AUDIO):
            with pytest.raises(MediaBusyError):
                async with runtime.processing("globex", Modality.AUDIO):
                    pass

    asyncio.run(scenario())


def test_shutdown_refuses_new_work_and_drain_waits_for_work_in_progress(media_root):
    runtime = build_multimodal_runtime(settings_for(media_root))
    finished = []

    async def request(started):
        async with runtime.processing("acme", Modality.AUDIO):
            started.set()
            await asyncio.sleep(0.05)
            finished.append(True)

    async def scenario():
        started = asyncio.Event()
        task = asyncio.create_task(request(started))
        await started.wait()
        assert await runtime.drain(5) == 0
        assert finished == [True]
        with pytest.raises(MediaUnavailableError) as err:
            async with runtime.processing("acme", Modality.AUDIO):
                pass
        assert err.value.code == "shutting_down"
        await task

    asyncio.run(scenario())


def test_drain_gives_up_after_the_grace_period(media_root, caplog):
    runtime = build_multimodal_runtime(settings_for(media_root))

    async def scenario():
        started = asyncio.Event()

        async def request():
            async with runtime.processing("acme", Modality.AUDIO):
                started.set()
                await asyncio.sleep(3600)

        task = asyncio.create_task(request())
        await started.wait()
        assert await runtime.drain(0.01) == 1
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())
    assert "media requests still in progress at shutdown count=1" in caplog.text
    assert list(media_root.iterdir()) == []


def test_drain_with_nothing_in_progress_returns_at_once(media_root):
    runtime = build_multimodal_runtime(settings_for(media_root))
    assert asyncio.run(runtime.drain(60)) == 0
    assert not runtime.accepting


def test_a_speech_model_needs_an_adapter(media_root):
    with pytest.raises(ValueError, match=r"provider\(s\) openai \(available: none\)"):
        build_multimodal_runtime(settings_for(media_root, stt_model="openai/gpt-transcribe"))


class EchoProvider(SpeechToTextProvider):
    name = "fake"

    def __init__(self):
        self.closed = False

    async def transcribe(self, model, request):
        return Transcript(text=SENTINEL_TEXT, provider=self.name, model=model, language="en")

    async def aclose(self):
        self.closed = True


def test_build_prepares_the_directory_and_audits_the_sweep(media_root):
    media_root.mkdir(mode=0o700)
    leftover = media_root / "req-crashed"
    leftover.mkdir()
    os.utime(leftover, (1, 1))
    audit = AuditLog(InMemoryAuditStore())
    build_multimodal_runtime(settings_for(media_root), audit=audit)
    [event] = audit.list(tenant_id=None, action="media.temp_swept")
    assert (event.actor, event.details) == ("system", {"count": 1})
    assert not leftover.exists()


def test_aclose_closes_speech_and_clears_the_directory(media_root):
    provider = EchoProvider()
    runtime = build_multimodal_runtime(
        settings_for(media_root, stt_model="fake/model"), speech_providers={"fake": provider}
    )
    (media_root / "stray").write_bytes(b"x")
    asyncio.run(runtime.check_ready())
    asyncio.run(runtime.aclose())
    assert provider.closed and list(media_root.iterdir()) == []


def test_the_pieces_together_leave_no_media_in_storage_or_logs(media_root, tmp_path, caplog):
    """Audio goes through validation, a workspace and the speech router;
    consent and usage are recorded. The database and the logs never hold
    the audio or the transcribed text, and no file is left behind."""
    caplog.set_level(logging.DEBUG)
    db_path = tmp_path / "koreai.db"
    db = SQLiteDatabase(db_path)
    audit = AuditLog(InMemoryAuditStore())
    runtime = build_multimodal_runtime(
        settings_for(media_root, stt_model="fake/model"),
        db=db,
        audit=audit,
        speech_providers={"fake": EchoProvider()},
    )
    audio = wav_bytes(1.0) + b"SENTINEL-AUDIO-BYTES"
    notice = ProcessingNotice(modality=Modality.AUDIO, providers=("fake/model",), text="notice")

    async def scenario():
        limits = runtime.settings.audio_limits()
        runtime.consents.accept(tenant_id="acme", principal_id="key:1", notice=notice)
        runtime.consents.require(tenant_id="acme", principal_id="key:1", notice=notice)
        descriptor = identify(audio, limits, content_type="audio/wav", filename="memo.wav")
        seconds = check_duration(1.0, limits)
        async with runtime.processing("acme", Modality.AUDIO) as workspace:
            path = await workspace.write(audio, suffix=FORMATS_BY_NAME["wav"].extension)
            request = TranscriptionRequest(path=path, format=FORMATS_BY_NAME["wav"])
            transcript = await runtime.speech.transcribe(request)
        runtime.usage.record(
            "transcription",
            provider=transcript.provider,
            model=transcript.model,
            seconds=seconds,
            size_bytes=descriptor.size_bytes,
            tenant_id="acme",
        )
        return transcript

    transcript = asyncio.run(scenario())
    asyncio.run(runtime.aclose())
    db.close()
    assert transcript.text == SENTINEL_TEXT
    stored = b"".join(p.read_bytes() for p in tmp_path.glob("koreai.db*"))
    assert b"SENTINEL-AUDIO-BYTES" not in stored and SENTINEL_TEXT.encode() not in stored
    assert b"media_consents" in stored and b"media_usage" in stored
    assert SENTINEL_TEXT not in caplog.text and "SENTINEL-AUDIO" not in caplog.text
    assert SENTINEL_TEXT not in "".join(e.model_dump_json() for e in audit.list(tenant_id="acme"))
    assert list(media_root.iterdir()) == []
