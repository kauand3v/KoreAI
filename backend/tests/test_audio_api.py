"""Phase 7.1 over HTTP: audio upload and transcription (VOICE_ENABLED).

The speech provider is a fake that sees the temporary file the route wrote;
nothing calls a real provider or the network. These tests pin the contract
the user asked for: consent before any audio leaves, validation of format,
size and duration, no audio or transcript kept, metadata-only audit and
usage, tenant and role checks, and no change to the API with the flag off.
"""

import asyncio
import logging
import sqlite3

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.agents import GuardianAgent, GuardianPolicy
from app.api.routes.audio import _unless_disconnected
from app.core.llm.errors import AuthenticationError, InvalidRequestError, ProviderUnavailableError
from app.main import Services, create_app, default_services
from app.multimodal import (
    ClientDisconnectedError,
    MediaPrice,
    MediaPriceTable,
    MultimodalSettings,
    SpeechToTextProvider,
    Transcript,
    TranscriptionRequest,
    build_multimodal_runtime,
)
from app.security.tenants import TenantPermissions
from tests.multimodal.samples import flac_bytes, mp3_bytes, sample, wav_bytes
from tests.test_auth_api import World, bearer, settings

TRANSCRIPT = "olá, reunião de quinta 9c1e"
AUDIO_URL = "/api/v1/audio/transcriptions"


class FakeSpeech(SpeechToTextProvider):
    name = "fake"

    def __init__(self) -> None:
        self.answer = TRANSCRIPT
        self.duration: float | None = None
        self.error: Exception | None = None
        self.delay = 0.0
        self.calls: list[TranscriptionRequest] = []
        self.received: list[bytes] = []

    async def transcribe(self, model: str, request: TranscriptionRequest) -> Transcript:
        self.calls.append(request)
        self.received.append(request.path.read_bytes())
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error is not None:
            raise self.error
        return Transcript(
            text=self.answer,
            language=request.language or "pt",
            duration_seconds=self.duration,
            provider=self.name,
            model=model,
        )


class AudioWorld(World):
    def __init__(self, tmp_path, *, tenant_permissions=None, **limits):
        super().__init__(tmp_path)
        self.media_root = tmp_path / "media"
        self.speech = FakeSpeech()
        values = {
            "tmp_dir": str(self.media_root),
            "stt_model": "fake/model-a",
            "audio_max_bytes": 40_000,
            "audio_max_seconds": 120.0,
            "stt_timeout_seconds": 5,
        }
        self.runtime = build_multimodal_runtime(
            MultimodalSettings(**(values | limits)),
            db=self.db,
            audit=self.audit,
            tenant_permissions=tenant_permissions,
            speech_providers={"fake": self.speech},
            prices=MediaPriceTable({"fake/*": MediaPrice(per_minute=0.6)}),
            guardian=GuardianAgent(GuardianPolicy(blocked_patterns=["confidential-[0-9]+"])),
        )
        self.member = self.keys.create("acme", "mia", role="member")
        self.viewer = self.keys.create("acme", "vic", role="viewer")

    def factory(self, _settings):
        services = super().factory(_settings)
        close = services.close

        async def close_all():
            await self.runtime.aclose()
            await close()

        services.close = close_all
        services.multimodal = self.runtime
        return services

    def client(self, **overrides) -> TestClient:
        flags = {"multimodal_enabled": True, "voice_enabled": True} | overrides
        return super().client(**flags)

    def consent(self, c, key) -> str:
        version = c.get("/api/v1/audio/notice", headers=bearer(key)).json()["version"]
        answer = c.post(
            "/api/v1/audio/consent", json={"notice_version": version}, headers=bearer(key)
        )
        assert answer.status_code == 200, answer.text
        return version

    def events(self, action):
        return self.audit.list(tenant_id="acme", action=action)


@pytest.fixture
def world(tmp_path):
    w = AudioWorld(tmp_path)
    yield w
    w.db.close()


def upload(c, key, data=None, *, filename="memo.wav", ctype="audio/wav", **fields):
    files = {"file": (filename, wav_bytes(1.0) if data is None else data, ctype)}
    return c.post(AUDIO_URL, files=files, data=fields, headers=bearer(key))


def test_notice_then_consent_then_transcription(world, caplog):
    audio = wav_bytes(1.0)
    with world.client() as c, caplog.at_level(logging.DEBUG):
        notice = c.get("/api/v1/audio/notice", headers=bearer(world.alice))
        before = upload(c, world.alice, audio)
        version = world.consent(c, world.alice)
        accepted = c.get("/api/v1/audio/notice", headers=bearer(world.alice)).json()
        done = upload(c, world.alice, audio, language="PT")

    assert notice.status_code == 200
    body = notice.json()
    assert body["providers"] == ["fake/model-a"] and body["modality"] == "audio"
    assert body["accepted"] is False and accepted["accepted"] is True
    assert "does not store the transcript" in body["text"]
    assert "provider's own data retention terms" in body["text"]

    assert before.status_code == 428
    assert before.json() == {
        "detail": before.json()["detail"],
        "code": "consent_required",
    }
    assert done.status_code == 200, done.text
    assert done.json() == {
        "text": TRANSCRIPT,
        "language": "pt",
        "duration_seconds": 1.0,
        "provider": "fake",
        "model": "model-a",
        "notice_version": version,
        "format": "wav",
        "size_bytes": len(audio),
    }
    # Only the request after consent reached the provider, with the exact
    # bytes, from a file named by the server (not by the client).
    assert world.speech.received == [audio]
    (call,) = world.speech.calls
    assert call.path.suffix == ".wav" and "memo" not in str(call.path)
    assert call.language == "pt"
    # The temporary copy is gone once the request ended.
    assert not call.path.exists()
    assert list(world.media_root.iterdir()) == []
    # Audit: metadata only.
    (rejected,) = world.events("audio.rejected")
    assert rejected.outcome == "denied" and rejected.details == {"code": "consent_required"}
    (transcribed,) = world.events("audio.transcribed")
    assert transcribed.outcome == "success"
    assert transcribed.target_type == "notice" and transcribed.target_id == version
    assert transcribed.details == {
        "bytes": len(audio),
        "format": "wav",
        "seconds": 1.0,
        "provider": "fake",
        "model": "model-a",
    }
    # The transcript is nowhere in the logs.
    assert TRANSCRIPT not in caplog.text and "memo.wav" not in caplog.text


def marked_wav() -> bytes:
    """A 1-second WAV whose samples spell a marker (to look for it later)."""
    silent = wav_bytes(1.0)
    samples = (b"AUDIO-MARKER-5d2b" * 1000)[: len(silent) - 44]
    return silent[:44] + samples


def test_nothing_is_kept_in_the_database(world, tmp_path):
    with world.client() as c:
        world.consent(c, world.alice)
        done = upload(c, world.alice, marked_wav(), filename="private-memo.wav", language="pt")
        runs = c.get("/api/v1/runs", headers=bearer(world.alice))
    assert done.status_code == 200 and done.json()["text"] == TRANSCRIPT
    # No run is created from the transcript: that is the caller's choice.
    assert runs.status_code == 200 and runs.json() == []
    world.db.close()
    dump = b"".join(path.read_bytes() for path in tmp_path.glob("koreai.db*"))
    with sqlite3.connect(tmp_path / "koreai.db") as conn:
        dump += "\n".join(conn.iterdump()).encode()
    assert TRANSCRIPT.encode() not in dump
    assert b"AUDIO-MARKER" not in dump
    assert b"private-memo" not in dump
    assert list(world.media_root.iterdir()) == []


def test_an_outdated_notice_is_refused_and_withdrawal_needs_consent_again(world):
    with world.client() as c:
        stale = c.post(
            "/api/v1/audio/consent", json={"notice_version": "0" * 16}, headers=bearer(world.alice)
        )
        world.consent(c, world.alice)
        assert upload(c, world.alice).status_code == 200
        withdrawn = c.delete("/api/v1/audio/consent", headers=bearer(world.alice))
        after = upload(c, world.alice)
    assert stale.status_code == 409 and stale.json()["code"] == "notice_outdated"
    assert withdrawn.status_code == 204
    assert after.status_code == 428
    assert len(world.speech.calls) == 1
    assert [e.action for e in world.audit.list(tenant_id="acme", action="consent.revoked")] == [
        "consent.revoked"
    ]


def test_consent_is_per_key_and_per_tenant(world):
    with world.client() as c:
        world.consent(c, world.alice)
        other_tenant = upload(c, world.bob)
        same_tenant_other_key = upload(c, world.member)
    assert other_tenant.status_code == 428
    assert same_tenant_other_key.status_code == 428
    assert world.speech.calls == []


def test_roles(world):
    with world.client() as c:
        read = c.get("/api/v1/audio/notice", headers=bearer(world.viewer))
        version = read.json()["version"]
        consent = c.post(
            "/api/v1/audio/consent", json={"notice_version": version}, headers=bearer(world.viewer)
        )
        transcribe = upload(c, world.viewer)
        usage_member = c.get("/api/v1/audio/usage", headers=bearer(world.member))
        usage_admin = c.get("/api/v1/audio/usage", headers=bearer(world.alice))
        anonymous = c.post(AUDIO_URL, files={"file": ("a.wav", wav_bytes(1.0), "audio/wav")})
        world.consent(c, world.member)
        by_member = upload(c, world.member)
    assert read.status_code == 200
    assert consent.status_code == 403 and transcribe.status_code == 403
    assert usage_member.status_code == 403 and usage_admin.status_code == 200
    assert anonymous.status_code == 401
    assert by_member.status_code == 200
    denied = {e.details["path"] for e in world.events("access.denied")}
    assert {"/api/v1/audio/consent", AUDIO_URL, "/api/v1/audio/usage"} <= denied


def test_a_tenant_without_the_audio_modality_is_refused(tmp_path):
    permissions = TenantPermissions.model_validate({"tenants": {"acme": {"modalities": []}}})
    world = AudioWorld(tmp_path, tenant_permissions=permissions)
    try:
        with world.client() as c:
            world.consent(c, world.alice)
            refused = upload(c, world.alice)
            world.consent(c, world.bob)
            allowed = upload(c, world.bob)
        assert refused.status_code == 403 and refused.json()["code"] == "modality_not_allowed"
        assert allowed.status_code == 200
        (event,) = world.events("audio.rejected")
        assert event.outcome == "denied" and event.details == {"code": "modality_not_allowed"}
    finally:
        world.db.close()


@pytest.mark.parametrize(
    ("data", "filename", "ctype", "status", "code"),
    [
        (wav_bytes(3.0), "a.wav", "audio/wav", 413, "media_too_large"),
        (sample("png"), "a.png", "image/png", 415, "unsupported_media_type"),
        (wav_bytes(1.0), "a.mp3", "audio/mpeg", 415, "unsupported_media_type"),
        (b"", "a.wav", "audio/wav", 422, "media_empty"),
        (flac_bytes(600.0), "a.flac", "audio/flac", 422, "duration_too_long"),
        (wav_bytes(0.1), "a.wav", "audio/wav", 422, "duration_too_short"),
        (sample("mp3"), "a.mp3", "audio/mpeg", 422, "duration_unreadable"),
    ],
    ids=["too-large", "image", "type-mismatch", "empty", "too-long", "too-short", "unreadable"],
)
def test_invalid_audio_never_reaches_the_provider(world, data, filename, ctype, status, code):
    with world.client() as c:
        world.consent(c, world.alice)
        answer = upload(c, world.alice, data, filename=filename, ctype=ctype)
    assert answer.status_code == status, answer.text
    assert answer.json()["code"] == code
    assert world.speech.calls == []
    assert list(world.media_root.iterdir()) == []
    (event,) = world.events("audio.rejected")
    assert event.outcome == "denied" and event.details["code"] == code


def test_other_accepted_formats_are_transcribed(world):
    with world.client() as c:
        world.consent(c, world.alice)
        mp3 = upload(c, world.alice, mp3_bytes(2.0), filename="a.mp3", ctype="audio/mpeg")
        flac = upload(c, world.alice, flac_bytes(2.0), filename="a.flac", ctype="audio/flac")
    assert mp3.json()["format"] == "mp3" and mp3.json()["duration_seconds"] == pytest.approx(
        2.0, abs=0.05
    )
    assert flac.json()["format"] == "flac" and flac.json()["duration_seconds"] == 2.0


@pytest.mark.parametrize(
    ("kwargs", "status", "code"),
    [
        (
            {"content": b'{"file": "x"}', "headers_extra": {"Content-Type": "application/json"}},
            415,
            "unsupported_media_type",
        ),
        ({"files": {"audio": ("a.wav", b"x", "audio/wav")}}, 422, "malformed_upload"),
        (
            {"data": {"language": "pt"}, "files": {"other": ("a", b"", "text/plain")}},
            422,
            "malformed_upload",
        ),
    ],
    ids=["json-body", "wrong-field", "no-file"],
)
def test_malformed_requests(world, kwargs, status, code):
    headers_extra = kwargs.pop("headers_extra", {})
    with world.client() as c:
        world.consent(c, world.alice)
        answer = c.post(AUDIO_URL, headers=bearer(world.alice) | headers_extra, **kwargs)
    assert answer.status_code == status, answer.text
    assert answer.json()["code"] == code


@pytest.mark.parametrize("language", ["portuguese", "pt_BR", "x" * 13, "1"])
def test_a_bad_language_hint_is_refused(world, language):
    with world.client() as c:
        world.consent(c, world.alice)
        answer = upload(c, world.alice, language=language)
    assert answer.status_code == 422 and answer.json()["code"] == "invalid_language"
    assert world.speech.calls == []


def test_usage_is_billed_per_minute_and_reported(world):
    world.speech.duration = 3.0  # the provider says it processed more than the headers claim
    with world.client() as c:
        world.consent(c, world.alice)
        assert upload(c, world.alice).status_code == 200
        usage = c.get("/api/v1/audio/usage", headers=bearer(world.alice)).json()
        other = c.get("/api/v1/audio/usage", headers=bearer(world.bob)).json()
    assert usage["currency"] == "USD"
    (total,) = usage["totals"]
    assert (total["provider"], total["model"], total["items"]) == ("fake", "model-a", 1)
    assert total["seconds"] == 3.0  # the larger of the two
    assert total["cost"] == pytest.approx(0.03)
    assert other["totals"] == []
    (event,) = world.events("audio.transcribed")
    assert event.details["seconds"] == 1.0 and event.details["provider_seconds"] == 3.0


def test_an_empty_transcript_is_billed_and_reported(world):
    world.speech.answer = "   "
    with world.client() as c:
        world.consent(c, world.alice)
        answer = upload(c, world.alice)
        usage = c.get("/api/v1/audio/usage", headers=bearer(world.alice)).json()
    assert answer.status_code == 422 and answer.json()["code"] == "no_speech_detected"
    assert usage["totals"][0]["items"] == 1
    (event,) = world.events("audio.transcribed")
    assert event.outcome == "failure"
    assert event.details["code"] == "no_speech_detected" and event.details["provider"] == "fake"


@pytest.mark.parametrize(
    ("text", "rule"),
    [
        ("the key is sk-" + "a" * 40, "secret_detected"),
        ("project confidential-42 starts monday", "blocked_pattern"),
    ],
)
def test_the_guardian_withholds_transcripts(world, text, rule, caplog):
    world.speech.answer = text
    with world.client() as c, caplog.at_level(logging.DEBUG):
        world.consent(c, world.alice)
        answer = upload(c, world.alice)
    assert answer.status_code == 422
    assert answer.json()["code"] == "transcript_rejected"
    assert text not in answer.text and text not in caplog.text
    (event,) = world.events("audio.transcribed")
    assert event.outcome == "failure" and rule in event.details["rules"]
    assert text not in str(event.details)


@pytest.mark.parametrize(
    ("error", "status", "code"),
    [
        (AuthenticationError("fake", f"401 {TRANSCRIPT}"), 502, "provider_misconfigured"),
        (ProviderUnavailableError("fake", f"503 {TRANSCRIPT}"), 503, "media_unavailable"),
        (InvalidRequestError("fake", f"400 {TRANSCRIPT}"), 422, "media_unprocessable"),
        (RuntimeError(TRANSCRIPT), 502, "provider_error"),
    ],
)
def test_provider_failures_are_sanitized(world, error, status, code, caplog):
    world.speech.error = error
    with world.client() as c, caplog.at_level(logging.DEBUG):
        world.consent(c, world.alice)
        answer = upload(c, world.alice)
    assert answer.status_code == status and answer.json()["code"] == code
    assert TRANSCRIPT not in answer.text and TRANSCRIPT not in caplog.text
    (event,) = world.events("audio.transcribed")
    assert event.outcome == "failure" and event.details["code"] == code
    assert list(world.media_root.iterdir()) == []


def test_a_slow_provider_times_out(tmp_path):
    world = AudioWorld(tmp_path, stt_timeout_seconds=0.2)
    world.speech.delay = 5
    try:
        with world.client() as c:
            world.consent(c, world.alice)
            answer = upload(c, world.alice)
        assert answer.status_code == 504 and answer.json()["code"] == "provider_timeout"
        assert list(world.media_root.iterdir()) == []
    finally:
        world.db.close()


def test_busy_and_shutting_down(tmp_path):
    world = AudioWorld(tmp_path, max_active=1, max_active_per_tenant=None)
    try:
        with world.client() as c:
            world.consent(c, world.alice)
            with world.runtime.slots.acquire("globex"):
                busy = upload(c, world.alice)
            world.runtime.stop_accepting()
            closing = upload(c, world.alice)
        assert busy.status_code == 429 and busy.headers["Retry-After"] == "1"
        assert busy.json()["code"] == "too_many_media_requests"
        assert closing.status_code == 503
        assert world.speech.calls == []
    finally:
        world.db.close()


def test_a_slow_upload_times_out_and_frees_its_slot(tmp_path):
    # TestClient sends whole bodies, so the request is driven at the ASGI level.
    world = AudioWorld(tmp_path, upload_timeout_seconds=0.2)
    boundary = "slowboundary"
    head = (
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="file"; filename="a.wav"\r\n'
        "Content-Type: audio/wav\r\n\r\n"
    ).encode() + wav_bytes(1.0)[:100]
    sent = []

    async def call(app):
        chunks = [head]

        async def receive():
            if chunks:
                return {"type": "http.request", "body": chunks.pop(), "more_body": True}
            await asyncio.sleep(5)  # the rest never comes
            return {"type": "http.disconnect"}

        async def send(message):
            sent.append(message)

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": AUDIO_URL,
            "raw_path": AUDIO_URL.encode(),
            "query_string": b"",
            "root_path": "",
            "headers": [
                (b"host", b"testserver"),
                (b"authorization", f"Bearer {world.alice.token}".encode()),
                (b"content-type", f"multipart/form-data; boundary={boundary}".encode()),
            ],
            "client": ("testclient", 50000),
            "server": ("testserver", 80),
        }
        await app(scope, receive, send)

    try:
        with world.client() as c:
            world.consent(c, world.alice)
            c.portal.call(call, c.app)
            assert world.runtime.slots.active == 0
        start = next(m for m in sent if m["type"] == "http.response.start")
        body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
        assert start["status"] == 408 and b'"upload_timeout"' in body
        assert world.speech.calls == []
        assert list(world.media_root.iterdir()) == []
        (event,) = world.events("audio.rejected")
        assert event.details == {"code": "upload_timeout"}
    finally:
        world.db.close()


def test_a_declared_length_over_the_limit_is_refused(world):
    with world.client() as c:
        world.consent(c, world.alice)
        answer = c.post(
            AUDIO_URL,
            content=b"x" * 10,
            headers=bearer(world.alice)
            | {
                "Content-Type": "multipart/form-data; boundary=abc",
                "Content-Length": str(10_000_000),
            },
        )
    assert answer.status_code == 413


# The flag ----------------------------------------------------------------


def test_the_routes_exist_only_with_voice_enabled(world):
    with world.client(voice_enabled=False) as c:
        missing = c.get("/api/v1/audio/notice", headers=bearer(world.alice))
        paths = c.get("/openapi.json").json()["paths"]
    assert missing.status_code == 404
    assert not any(path.startswith("/api/v1/audio") for path in paths)


def test_the_openapi_documents_the_upload(world):
    with world.client() as c:
        spec = c.get("/openapi.json").json()
    post = spec["paths"][AUDIO_URL]["post"]
    schema = post["requestBody"]["content"]["multipart/form-data"]["schema"]
    assert schema["required"] == ["file"] and schema["properties"]["file"]["format"] == "binary"
    assert {"413", "415", "422", "428", "502", "504"} <= set(post["responses"])


def test_voice_needs_multimodal():
    with pytest.raises(ValidationError, match="VOICE_ENABLED requires MULTIMODAL_ENABLED"):
        settings(voice_enabled=True)


def test_voice_needs_a_speech_model(tmp_path, monkeypatch):
    monkeypatch.delenv("STT_MODEL", raising=False)
    monkeypatch.setenv("MEDIA_TMP_DIR", str(tmp_path / "media"))
    flags = settings(
        auth_mode="shared_key",
        runs_api_key="k" * 40,
        sqlite_path=str(tmp_path / "koreai.db"),
        tools_enabled=False,
        multimodal_enabled=True,
        voice_enabled=True,
    )
    with pytest.raises(ValueError, match="VOICE_ENABLED requires STT_MODEL"):
        default_services(flags)


def test_default_services_serve_voice_with_the_openai_adapter(tmp_path, monkeypatch):
    for key in ("STT_FALLBACK_MODELS", "TENANT_PERMISSIONS_PATH", "MODEL_ROUTES"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("MEDIA_TMP_DIR", str(tmp_path / "media"))
    monkeypatch.setenv("STT_MODEL", "openai/gpt-transcribe")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    flags = settings(
        auth_mode="shared_key",
        runs_api_key="k" * 40,
        sqlite_path=str(tmp_path / "koreai.db"),
        tools_enabled=False,
        multimodal_enabled=True,
        voice_enabled=True,
    )
    with TestClient(create_app(flags)) as c:
        headers = {"Authorization": f"Bearer {'k' * 40}", "X-Tenant-ID": "acme"}
        notice = c.get("/api/v1/audio/notice", headers=headers)
    assert notice.status_code == 200
    assert notice.json()["providers"] == ["openai/gpt-transcribe"]


# Disconnects -------------------------------------------------------------


class FakeRequest:
    def __init__(self, disconnect_after: float | None):
        self.disconnect_after = disconnect_after

    async def receive(self):
        if self.disconnect_after is None:
            await asyncio.Event().wait()
        await asyncio.sleep(self.disconnect_after)
        return {"type": "http.disconnect"}


def test_a_disconnect_cancels_the_provider_call():
    cancelled = []

    async def slow():
        try:
            await asyncio.sleep(5)
        except asyncio.CancelledError:
            cancelled.append(True)
            raise
        return "never"

    async def scenario():
        await _unless_disconnected(FakeRequest(0.01), slow())

    with pytest.raises(ClientDisconnectedError):
        asyncio.run(scenario())
    assert cancelled == [True]


def test_work_that_finishes_first_is_returned():
    async def quick():
        return "text"

    assert asyncio.run(_unless_disconnected(FakeRequest(None), quick())) == "text"


def test_errors_of_the_work_propagate():
    async def failing():
        raise ProviderUnavailableError("fake", "down")

    with pytest.raises(ProviderUnavailableError):
        asyncio.run(_unless_disconnected(FakeRequest(None), failing()))


def test_services_factory_shape_is_unchanged():
    # The audio routes read the runtime from Services.multimodal (Phase 7.0).
    assert "multimodal" in Services.__dataclass_fields__
