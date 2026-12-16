"""HTTP access to the agent runtime. The orchestrator uses fake agents and a
scripted LLM: no model or network is called."""

import asyncio
import time

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.agents import AgentRegistry, AgentTask, GuardianAgent, GuardianPolicy, ReviewerAgent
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
