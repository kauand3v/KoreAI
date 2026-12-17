"""Phase 7.0 wiring: the multimodal foundation is built only with
MULTIMODAL_ENABLED, joins the service lifecycle, and changes no API."""

import asyncio

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.core.config import Settings
from app.main import create_app, default_services
from app.multimodal import Modality, MultimodalRuntime

KEY = "k" * 40

ENV = (
    "MEDIA_TMP_DIR",
    "STT_MODEL",
    "STT_FALLBACK_MODELS",
    "MEDIA_PRICES",
    "TENANT_PERMISSIONS_PATH",
    "LLM_CIRCUIT_FAILURES",
    "OPENAI_API_KEY",
    "DEFAULT_MODEL",
    "FALLBACK_MODEL",
    "MODEL_ROUTES",
    "CACHE_BACKEND",
    "SLACK_BOT_TOKEN",
)


@pytest.fixture(autouse=True)
def clean_env(monkeypatch, tmp_path):
    for key in ENV:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("MEDIA_TMP_DIR", str(tmp_path / "media"))


def settings(tmp_path, **flags) -> Settings:
    return Settings(
        _env_file=None,
        environment="test",
        runs_api_enabled=True,
        runs_api_key=KEY,
        sqlite_path=str(tmp_path / "koreai.db"),
        **flags,
    )


def test_off_by_default(tmp_path):
    services = default_services(settings(tmp_path))
    try:
        assert services.multimodal is None
        assert "media_storage" not in services.checks
        assert not (tmp_path / "media").exists()
    finally:
        asyncio.run(services.close())


def test_needs_the_runs_api():
    with pytest.raises(ValidationError, match="MULTIMODAL_ENABLED requires RUNS_API_ENABLED"):
        Settings(_env_file=None, multimodal_enabled=True)


def test_enabled_builds_the_runtime_and_joins_the_lifecycle(tmp_path):
    services = default_services(settings(tmp_path, multimodal_enabled=True))
    runtime = services.multimodal
    assert isinstance(runtime, MultimodalRuntime)
    assert runtime.speech is None
    assert (tmp_path / "media").is_dir()
    check = services.checks["media_storage"]
    assert check.required is False
    asyncio.run(check.check())
    services.stop_accepting()
    assert runtime.accepting is False
    asyncio.run(services.drain(0))
    (tmp_path / "media" / "req-stray").write_bytes(b"x")
    asyncio.run(services.close())
    assert list((tmp_path / "media").iterdir()) == []


def test_enabled_creates_only_new_tables(tmp_path):
    import sqlite3

    off = default_services(settings(tmp_path / "off"))
    asyncio.run(off.close())
    on = default_services(settings(tmp_path / "on", multimodal_enabled=True))
    asyncio.run(on.close())

    def names(path):
        with sqlite3.connect(path) as conn:
            rows = conn.execute("SELECT name FROM sqlite_master").fetchall()
        return {name for (name,) in rows if not name.startswith("sqlite_autoindex_")}

    added = names(tmp_path / "on" / "koreai.db") - names(tmp_path / "off" / "koreai.db")
    assert added == {"media_consents", "media_usage", "ix_media_usage_tenant"}


def test_tenant_permissions_reach_the_runtime(tmp_path, monkeypatch):
    path = tmp_path / "tenants.json"
    path.write_text('{"tenants": {"acme": {"modalities": []}}}')
    monkeypatch.setenv("TENANT_PERMISSIONS_PATH", str(path))
    services = default_services(settings(tmp_path, multimodal_enabled=True))
    try:
        assert not services.multimodal.allows("acme", Modality.AUDIO)
        assert services.multimodal.allows("globex", Modality.AUDIO)
    finally:
        asyncio.run(services.close())


def test_a_speech_model_without_an_adapter_stops_startup(tmp_path, monkeypatch):
    # Phase 7.1 ships the OpenAI adapter only.
    monkeypatch.setenv("STT_MODEL", "anthropic/some-model")
    with pytest.raises(ValueError, match="no speech-to-text adapter"):
        default_services(settings(tmp_path, multimodal_enabled=True))


def test_an_openai_speech_model_needs_its_key(tmp_path, monkeypatch):
    monkeypatch.setenv("STT_MODEL", "openai/gpt-transcribe")
    with pytest.raises(ValueError, match="set OPENAI_API_KEY"):
        default_services(settings(tmp_path, multimodal_enabled=True))


def test_an_openai_speech_model_builds_the_adapter(tmp_path, monkeypatch):
    from app.multimodal.providers import OpenAISpeechProvider

    monkeypatch.setenv("STT_MODEL", "openai/gpt-transcribe")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    services = default_services(settings(tmp_path, multimodal_enabled=True))
    try:
        speech = services.multimodal.speech
        assert isinstance(speech.providers["openai"], OpenAISpeechProvider)
        assert services.multimodal.audio_notice is not None
        assert services.multimodal.guardian is not None
    finally:
        asyncio.run(services.close())


def test_the_api_is_the_same_with_the_flag_on(tmp_path):
    off = create_app(settings(tmp_path)).openapi()
    on = create_app(settings(tmp_path, multimodal_enabled=True)).openapi()
    assert on == off


def test_the_app_starts_with_the_flag_on_and_reports_readiness(tmp_path):
    app = create_app(settings(tmp_path, multimodal_enabled=True))
    with TestClient(app) as client:
        assert isinstance(app.state.multimodal, MultimodalRuntime)
        assert app.state.multimodal.sweeping
        ready = client.get("/ready")
    assert ready.status_code == 200
    assert ready.json()["checks"]["media_storage"] == "ok"
    assert not app.state.multimodal.sweeping


def test_the_app_starts_without_media_storage_and_reports_it(tmp_path, monkeypatch):
    mount = tmp_path / "mount"
    mount.write_text("not mounted yet")
    monkeypatch.setenv("MEDIA_TMP_DIR", str(mount / "media"))
    app = create_app(settings(tmp_path, multimodal_enabled=True))
    with TestClient(app) as client:
        degraded = client.get("/ready")
        mount.unlink()
        mount.mkdir()  # the mount appears
        recovered = client.get("/ready")
    assert degraded.status_code == 200
    assert degraded.json()["status"] == "degraded"
    assert degraded.json()["checks"]["media_storage"] == "error"
    assert recovered.json()["checks"]["media_storage"] == "ok"


def test_a_shared_media_directory_stops_startup(tmp_path, monkeypatch):
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(0o1777)
    monkeypatch.setenv("MEDIA_TMP_DIR", str(shared))
    with pytest.raises(ValueError, match="directory of its own"):
        default_services(settings(tmp_path, multimodal_enabled=True))
