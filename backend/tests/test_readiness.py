"""Phase 6 reliability: GET /ready and graceful shutdown (no network)."""

import asyncio
import signal
import threading

import httpx
import pytest
from fastapi.testclient import TestClient

from app.agents import AgentRegistry, ReviewerAgent
from app.core.config import Settings
from app.core.lifecycle import ReadinessCheck, ShuttingDownError, stop_accepting_on_signal
from app.main import Services, create_app
from app.orchestration import OrchestrationSettings, Orchestrator, Planner, RunStatus
from tests.runtime.conftest import FakeAgent, ScriptedClient, sleeping

KEY = "k" * 40
HEADERS = {"X-API-Key": KEY}


def api_settings(**overrides) -> Settings:
    values = {"environment": "test", "runs_api_enabled": True, "runs_api_key": KEY}
    return Settings(_env_file=None, **(values | overrides))


def orchestrator(*agents) -> Orchestrator:
    return Orchestrator(
        AgentRegistry(list(agents) or [FakeAgent("analyst")]),
        Planner(ScriptedClient()),
        reviewer=ReviewerAgent(ScriptedClient()),
        settings=OrchestrationSettings(review_results=False),
    )


async def ok() -> None:
    return None


async def fails() -> None:
    raise ConnectionError("down")


async def hangs() -> None:
    await asyncio.sleep(30)


def app_with(checks=None, orch=None, settings=None, drain=True):
    orch = orch or orchestrator()

    def factory(_settings):
        return Services(
            orchestrator=orch,
            close=orch.aclose,
            drain=orch.drain if drain else None,
            checks=checks or {},
        )

    return create_app(settings or api_settings(), services_factory=factory), orch


# GET /ready


def test_ready_without_the_runs_api(client):
    response = client.get("/ready")
    assert response.status_code == 200
    assert response.json()["status"] == "ready"
    assert response.json()["checks"] == {}


def test_ready_reports_every_check():
    app, _ = app_with({"database": ReadinessCheck(ok, required=True), "cache": ReadinessCheck(ok)})
    with TestClient(app) as client:
        body = client.get("/ready").json()
    assert body["status"] == "ready"
    assert body["checks"] == {"database": "ok", "cache": "ok"}


def test_an_optional_dependency_down_is_degraded_but_ready():
    app, _ = app_with(
        {"database": ReadinessCheck(ok, required=True), "vector_store": ReadinessCheck(fails)}
    )
    with TestClient(app) as client:
        response = client.get("/ready")
    assert response.status_code == 200
    assert response.json()["status"] == "degraded"
    assert response.json()["checks"] == {"database": "ok", "vector_store": "error"}
    assert "down" not in response.text  # no error details


def test_a_required_dependency_down_is_not_ready(monkeypatch):
    monkeypatch.setattr("app.api.routes.health.CHECK_TIMEOUT_SECONDS", 0.05)
    app, _ = app_with({"database": ReadinessCheck(hangs, required=True)})
    with TestClient(app) as client:
        response = client.get("/ready")
    assert response.status_code == 503
    assert response.json()["status"] == "not_ready"
    assert response.json()["checks"] == {"database": "error"}


def test_not_ready_before_startup_completes():
    app, _ = app_with()
    client = TestClient(app)  # lifespan not started
    response = client.get("/ready")
    assert response.status_code == 503
    assert response.json()["status"] == "starting"
    # Liveness does not depend on startup.
    assert client.get("/health").status_code == 200


def test_not_ready_while_draining():
    app, _ = app_with()
    with TestClient(app) as client:
        app.state.draining = True
        response = client.get("/ready")
    assert response.status_code == 503
    assert response.json()["status"] == "draining"


# Graceful shutdown


def test_runs_in_progress_finish_during_the_grace_period():
    orch = orchestrator(FakeAgent("analyst", sleeping(0.2, "done")))
    app, _ = app_with(orch=orch, settings=api_settings(shutdown_grace_seconds=5))
    with TestClient(app) as client:
        run_id = client.post(
            "/api/v1/runs", json={"objective": "o", "agent": "analyst"}, headers=HEADERS
        ).json()["id"]
    run = orch.store.get(run_id)
    assert run.status is RunStatus.COMPLETED
    assert run.output == "done"


def test_runs_still_running_after_the_grace_period_are_cancelled():
    orch = orchestrator(FakeAgent("analyst", sleeping(5)))
    app, _ = app_with(orch=orch, settings=api_settings(shutdown_grace_seconds=0.1))
    with TestClient(app) as client:
        run_id = client.post(
            "/api/v1/runs", json={"objective": "o", "agent": "analyst"}, headers=HEADERS
        ).json()["id"]
    run = orch.store.get(run_id)
    assert run.finished and run.status is not RunStatus.COMPLETED


def test_no_grace_period_cancels_at_once():
    orch = orchestrator(FakeAgent("analyst", sleeping(5)))
    app, _ = app_with(orch=orch, settings=api_settings(shutdown_grace_seconds=0))
    with TestClient(app) as client:
        client.post("/api/v1/runs", json={"objective": "o", "agent": "analyst"}, headers=HEADERS)
    assert orch.accepting  # drain was not called
    assert orch.active_runs == 0


def test_new_runs_are_refused_with_503_while_shutting_down():
    app, orch = app_with()
    with TestClient(app) as client:
        orch.accepting = False
        response = client.post("/api/v1/runs", json={"objective": "o"}, headers=HEADERS)
    assert response.status_code == 503
    assert "shutting down" in response.json()["detail"]


def test_drain_refuses_new_runs_and_resumes():
    orch = orchestrator(FakeAgent("analyst"))

    async def scenario():
        failed = orch.create_run("o")
        assert await orch.drain(1) == 0
        with pytest.raises(ShuttingDownError):
            orch.submit("again")
        with pytest.raises(ShuttingDownError):
            orch.resume(failed)

    asyncio.run(scenario())


def test_drain_reports_runs_left():
    orch = orchestrator(FakeAgent("analyst", sleeping(5)))

    async def scenario():
        orch.submit("o", agent="analyst")
        left = await orch.drain(0.05)
        await orch.aclose()
        return left

    assert asyncio.run(scenario()) == 1


def test_a_failing_drain_still_closes_the_services():
    orch = orchestrator()
    closed = []

    async def broken_drain(_grace):
        raise RuntimeError("boom")

    async def close():
        closed.append(True)
        await orch.aclose()

    def factory(_settings):
        return Services(orchestrator=orch, close=close, drain=broken_drain)

    with TestClient(create_app(api_settings(), services_factory=factory)):
        pass
    assert closed == [True]


# Shutdown signal: new work is refused before uvicorn closes its listeners


def test_sigterm_refuses_new_runs_at_once_then_lets_the_server_shut_down():
    orch = orchestrator()
    server_calls = []

    def factory(_settings):
        return Services(
            orchestrator=orch,
            close=orch.aclose,
            drain=orch.drain,
            stop_accepting=lambda: setattr(orch, "accepting", False),
        )

    def server_handler(signum, frame):  # stands for uvicorn's own handler
        server_calls.append(signum)

    app = create_app(api_settings(), services_factory=factory)
    previous = signal.signal(signal.SIGTERM, server_handler)
    try:

        async def scenario():
            transport = httpx.ASGITransport(app=app)
            async with (
                app.router.lifespan_context(app),
                httpx.AsyncClient(transport=transport, base_url="http://test") as client,
            ):
                assert (await client.get("/ready")).json()["status"] == "ready"
                signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)
                assert server_calls == [signal.SIGTERM]
                ready = await client.get("/ready")
                run = await client.post("/api/v1/runs", json={"objective": "o"}, headers=HEADERS)
                return ready, run

        ready, run = asyncio.run(scenario())
        assert (ready.status_code, ready.json()["status"]) == (503, "draining")
        assert run.status_code == 503
        assert signal.getsignal(signal.SIGTERM) is server_handler  # put back
    finally:
        signal.signal(signal.SIGTERM, previous)


def test_the_signal_hook_needs_a_python_handler_on_the_main_thread():
    stopped = []
    previous = signal.signal(signal.SIGTERM, signal.SIG_DFL)
    try:
        with stop_accepting_on_signal(lambda: stopped.append(True)):
            assert signal.getsignal(signal.SIGTERM) is signal.SIG_DFL  # nothing to chain to

        def handler(signum, frame):
            pass

        signal.signal(signal.SIGTERM, handler)
        seen = []

        def in_a_thread():
            with stop_accepting_on_signal(lambda: stopped.append(True)):
                seen.append(signal.getsignal(signal.SIGTERM))

        thread = threading.Thread(target=in_a_thread)
        thread.start()
        thread.join()
        assert seen == [handler]  # unchanged off the main thread
    finally:
        signal.signal(signal.SIGTERM, previous)
    assert stopped == []
