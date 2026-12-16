"""HTTP access to the agent runtime. The orchestrator uses fake agents and a
scripted LLM: no model or network is called."""

import asyncio
import time

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.agents import (
    AgentError,
    AgentRegistry,
    AgentTask,
    GuardianAgent,
    GuardianPolicy,
    ReviewerAgent,
)
from app.core.config import Settings
from app.main import Services, create_app
from app.orchestration import OrchestrationSettings, Orchestrator, Planner
from tests.runtime.conftest import FakeAgent, ScriptedClient

KEY = "k" * 40
HEADERS = {"X-API-Key": KEY}
APPROVED = '{"approved": true, "summary": "ok", "issues": []}'


def api_settings(**overrides) -> Settings:
    values = {"environment": "test", "runs_api_enabled": True, "runs_api_key": KEY}
    return Settings(_env_file=None, **(values | overrides))


def make_client(agents, settings=None, closed=None, reviews=(APPROVED,) * 10):
    def factory(_settings):
        orch = Orchestrator(
            AgentRegistry(agents),
            Planner(ScriptedClient()),
            reviewer=ReviewerAgent(ScriptedClient(list(reviews))),
            guardian=GuardianAgent(GuardianPolicy(blocked_patterns=["forbidden"])),
            settings=OrchestrationSettings(),
        )

        async def close():
            await orch.aclose()
            if closed is not None:
                closed.append(orch)

        return Services(orchestrator=orch, close=close)

    return TestClient(create_app(settings or api_settings(), services_factory=factory))


def wait_for(client, run_id, statuses=("completed", "failed"), timeout=2.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        body = client.get(f"/api/v1/runs/{run_id}", headers=HEADERS).json()
        if body["status"] in statuses:
            return body
        time.sleep(0.01)
    raise AssertionError(f"run {run_id} did not finish: {body['status']}")


def test_disabled_by_default(client):
    assert client.post("/api/v1/runs", json={"objective": "x"}).status_code == 404
    assert client.get("/health").status_code == 200


@pytest.mark.parametrize("key", [None, "short"])
def test_enabling_requires_a_strong_key(key):
    with pytest.raises(ValidationError, match="RUNS_API_KEY"):
        Settings(_env_file=None, runs_api_enabled=True, runs_api_key=key)


@pytest.mark.parametrize("headers", [{}, {"X-API-Key": "wrong"}, {"X-API-Key": KEY + "x"}])
def test_requests_without_the_key_are_rejected(headers):
    with make_client([FakeAgent("analyst")]) as client:
        assert client.get("/api/v1/runs", headers=headers).status_code == 401
        assert (
            client.post("/api/v1/runs", json={"objective": "o"}, headers=headers).status_code == 401
        )


def test_start_and_poll_a_run():
    with make_client([FakeAgent("analyst")]) as client:
        response = client.post(
            "/api/v1/runs", json={"objective": "Analyse Q2", "agent": "analyst"}, headers=HEADERS
        )
        assert response.status_code == 202
        run_id = response.json()["id"]
        assert response.json()["status"] == "planning"

        body = wait_for(client, run_id)

        assert body["status"] == "completed"
        assert body["output"] == "analyst done"
        assert body["review"]["verdict"]["approved"] is True
        assert body["tasks"][0]["status"] == "succeeded"
        assert body["tasks"][0]["latency_ms"] >= 0
        assert body["usage"] == {"prompt_tokens": 11, "completion_tokens": 7}

        listed = client.get("/api/v1/runs", headers=HEADERS).json()
        assert [r["id"] for r in listed] == [run_id]
        assert listed[0]["status"] == "completed"


def test_guardian_blocks_before_anything_runs():
    analyst = FakeAgent("analyst")
    with make_client([analyst]) as client:
        body = client.post(
            "/api/v1/runs", json={"objective": "a forbidden request"}, headers=HEADERS
        ).json()
    assert body["status"] == "failed"
    assert body["error"].startswith("blocked by guardian")
    assert analyst.tasks == []


@pytest.mark.parametrize(
    ("payload", "detail"),
    [
        ({"objective": "o", "agent": "hacker"}, "unknown agent 'hacker'"),
        ({"objective": "   "}, "objective must not be empty"),
    ],
)
def test_invalid_requests(payload, detail):
    with make_client([FakeAgent("analyst")]) as client:
        response = client.post("/api/v1/runs", json=payload, headers=HEADERS)
    assert response.status_code == 422
    assert detail in response.json()["detail"]


def test_missing_run_is_404():
    with make_client([FakeAgent("analyst")]) as client:
        assert client.get("/api/v1/runs/nope", headers=HEADERS).status_code == 404


async def hang(task: AgentTask) -> str:
    await asyncio.sleep(30)
    return "never"


def test_runs_in_flight_are_capped():
    with make_client([FakeAgent("analyst", hang)], api_settings(runs_api_max_active=1)) as client:
        first = client.post(
            "/api/v1/runs", json={"objective": "o", "agent": "analyst"}, headers=HEADERS
        )
        second = client.post(
            "/api/v1/runs", json={"objective": "o", "agent": "analyst"}, headers=HEADERS
        )
    assert first.status_code == 202
    assert second.status_code == 429


def test_shutdown_cancels_runs_in_flight():
    closed = []
    with make_client([FakeAgent("analyst", hang)], closed=closed) as client:
        run_id = client.post(
            "/api/v1/runs", json={"objective": "o", "agent": "analyst"}, headers=HEADERS
        ).json()["id"]
        wait_for(client, run_id, statuses=("running",))

    (orch,) = closed
    run = orch.store.get(run_id)
    assert run.status == "failed" and run.error == "cancelled"
    assert orch.active_runs == 0


# --- execution controls: cancel and resume ------------------------------------------


def start(client, objective="o", headers=HEADERS):
    response = client.post(
        "/api/v1/runs", json={"objective": objective, "agent": "analyst"}, headers=headers
    )
    assert response.status_code == 202, response.text
    return response.json()["id"]


def test_cancel_a_run_in_progress():
    with make_client([FakeAgent("analyst", hang)]) as client:
        run_id = start(client)
        wait_for(client, run_id, statuses=("running",))

        response = client.post(f"/api/v1/runs/{run_id}/cancel", headers=HEADERS)
        again = client.post(f"/api/v1/runs/{run_id}/cancel", headers=HEADERS)
        stored = client.get(f"/api/v1/runs/{run_id}", headers=HEADERS).json()

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "cancelled" and body["error"] == "cancelled by shared-key"
    assert body["tasks"][0]["status"] == "failed" and "trace" not in body
    assert again.status_code == 409 and again.json()["detail"] == "run already cancelled"
    assert stored["status"] == "cancelled"


def test_cancel_only_reaches_runs_of_the_same_tenant():
    with make_client([FakeAgent("analyst", hang)]) as client:
        run_id = start(client, headers=HEADERS | {"X-Tenant-ID": "acme"})
        other = client.post(
            f"/api/v1/runs/{run_id}/cancel", headers=HEADERS | {"X-Tenant-ID": "globex"}
        )
        missing = client.post("/api/v1/runs/nope/cancel", headers=HEADERS)
        status = client.get(
            f"/api/v1/runs/{run_id}", headers=HEADERS | {"X-Tenant-ID": "acme"}
        ).json()["status"]
    assert other.status_code == 404 and missing.status_code == 404
    assert status in ("planning", "running")


def flaky_once():
    calls = {"n": 0}

    async def behaviour(task: AgentTask) -> str:
        calls["n"] += 1
        if calls["n"] == 1:
            raise AgentError("analyst", "cannot do it")
        return "second time lucky"

    return behaviour


def test_resume_a_failed_run():
    with make_client([FakeAgent("analyst", flaky_once())]) as client:
        run_id = start(client)
        assert wait_for(client, run_id)["status"] == "failed"

        response = client.post(f"/api/v1/runs/{run_id}/resume", headers=HEADERS)
        assert response.status_code == 202, response.text
        resumed = response.json()
        done = wait_for(client, resumed["id"])
        listed = client.get("/api/v1/runs", headers=HEADERS).json()
        original = client.get(f"/api/v1/runs/{run_id}", headers=HEADERS).json()

    assert resumed["resumed_from"] == run_id and resumed["id"] != run_id
    assert resumed["created_by"] == "shared-key" and "trace" not in resumed
    assert done["status"] == "completed" and done["output"] == "second time lucky"
    assert listed[0]["id"] == resumed["id"] and listed[0]["resumed_from"] == run_id
    assert original["status"] == "failed"


def test_resume_a_cancelled_run():
    agent = FakeAgent("analyst", hang)
    with make_client([agent]) as client:
        run_id = start(client)
        wait_for(client, run_id, statuses=("running",))
        client.post(f"/api/v1/runs/{run_id}/cancel", headers=HEADERS)
        agent.behaviour = None  # answers at once from now on

        response = client.post(f"/api/v1/runs/{run_id}/resume", headers=HEADERS)
        done = wait_for(client, response.json()["id"])
    assert response.status_code == 202 and done["status"] == "completed"


def test_runs_that_cannot_be_resumed_are_refused():
    with make_client([FakeAgent("analyst")]) as client:
        completed = start(client)
        wait_for(client, completed)
        blocked = start(client, objective="something forbidden")  # failed before planning

        refused_completed = client.post(f"/api/v1/runs/{completed}/resume", headers=HEADERS)
        refused_blocked = client.post(f"/api/v1/runs/{blocked}/resume", headers=HEADERS)
        missing = client.post("/api/v1/runs/nope/resume", headers=HEADERS)

    assert refused_completed.status_code == 409
    assert refused_completed.json()["detail"] == (
        "only failed or cancelled runs can be resumed (status completed)"
    )
    assert refused_blocked.status_code == 409
    assert "before it had a plan" in refused_blocked.json()["detail"]
    assert missing.status_code == 404


def test_resuming_counts_against_the_run_limits():
    agent = FakeAgent("analyst", flaky_once())
    with make_client([agent], api_settings(runs_api_max_active=1)) as client:
        failed = start(client)
        wait_for(client, failed)
        agent.behaviour = hang
        start(client)  # takes the only slot

        response = client.post(f"/api/v1/runs/{failed}/resume", headers=HEADERS)
    assert response.status_code == 429
