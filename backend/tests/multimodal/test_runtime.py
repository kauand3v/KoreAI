"""The runtime: admission (shutdown, tenant modality, concurrency), workspaces,
drain, build from settings, and no media left in storage or logs."""

import asyncio
import logging
import os
import threading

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
    (media_root / "req-stray").write_bytes(b"x")
    asyncio.run(runtime.check_ready())
    asyncio.run(runtime.aclose())
    assert provider.closed and list(media_root.iterdir()) == []


def test_storage_unavailable_at_startup_does_not_stop_the_build(tmp_path, caplog):
    mount = tmp_path / "mount"
    mount.write_text("not mounted yet")
    runtime = build_multimodal_runtime(settings_for(mount / "media"))
    assert "temporary media storage is unavailable at startup" in caplog.text
    with pytest.raises(OSError):
        asyncio.run(runtime.check_ready())

    async def use():
        async with runtime.processing("acme", Modality.AUDIO):
            pass

    with pytest.raises(MediaUnavailableError) as err:
        asyncio.run(use())
    assert (err.value.status_code, err.value.code) == (503, "media_storage_unavailable")
    assert runtime.slots.active == 0


def test_a_shared_temporary_directory_stops_the_build(media_root):
    media_root.mkdir()
    os.chmod(media_root, 0o1777)  # noqa: S103 - a shared directory like /tmp
    with pytest.raises(ValueError, match="directory of its own"):
        build_multimodal_runtime(settings_for(media_root))


def test_the_background_sweep_runs_without_requests_and_stops_on_close(media_root):
    runtime = build_multimodal_runtime(settings_for(media_root))
    runtime.sweep_interval_seconds = 0.01
    crashed = media_root / "req-crashed"  # left by a process that died
    crashed.mkdir()
    os.utime(crashed, (1, 1))

    async def scenario():
        runtime.start()
        assert runtime.sweeping
        for _ in range(200):
            if not crashed.exists():
                break
            await asyncio.sleep(0.01)
        await runtime.aclose()

    asyncio.run(scenario())
    assert not crashed.exists() and not runtime.sweeping


def test_a_failing_background_sweep_is_logged_and_tried_again(media_root, caplog):
    runtime = build_multimodal_runtime(settings_for(media_root))
    runtime.sweep_interval_seconds = 0.01
    calls = []

    def sweep(*, max_age_seconds=None):
        if max_age_seconds is None:  # a periodic sweep, not the one at shutdown
            calls.append(1)
            if len(calls) == 1:
                raise PermissionError("denied")
        return 0

    runtime.temp.sweep = sweep

    async def scenario():
        runtime.start()
        for _ in range(200):
            if len(calls) >= 2:
                break
            await asyncio.sleep(0.01)
        await runtime.aclose()

    asyncio.run(scenario())
    assert len(calls) >= 2
    assert "temporary media sweep failed error=PermissionError" in caplog.text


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


def test_aclose_waits_for_a_sweep_in_progress_before_the_final_cleanup(media_root):
    runtime = build_multimodal_runtime(settings_for(media_root))
    runtime.sweep_interval_seconds = 0.01
    entered, release = threading.Event(), threading.Event()
    order = []

    def sweep(*, max_age_seconds=None):
        if max_age_seconds is None:  # the background round
            entered.set()
            release.wait(5)
            order.append("sweep")
        else:
            order.append("clear")
        return 0

    runtime.temp.sweep = sweep

    async def scenario():
        runtime.start()
        assert await asyncio.to_thread(entered.wait, 5)
        closing = asyncio.create_task(runtime.aclose())
        await asyncio.sleep(0.05)
        assert not closing.done()
        release.set()
        await closing

    asyncio.run(scenario())
    assert order == ["sweep", "clear"]


def test_aclose_finishes_when_the_directory_cannot_be_cleared(media_root, caplog):
    provider = EchoProvider()
    runtime = build_multimodal_runtime(
        settings_for(media_root, stt_model="fake/model"), speech_providers={"fake": provider}
    )

    def clear():
        raise PermissionError("denied")

    runtime.temp.clear = clear
    asyncio.run(runtime.aclose())
    assert provider.closed
    assert "temporary media could not be cleared at shutdown error=PermissionError" in caplog.text


def test_aclose_after_storage_was_never_available(tmp_path):
    mount = tmp_path / "mount"
    mount.write_text("not mounted yet")
    runtime = build_multimodal_runtime(settings_for(mount / "media"))
    asyncio.run(runtime.aclose())
