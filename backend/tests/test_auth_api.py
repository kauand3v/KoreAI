"""Phase 5 over HTTP: per-user API keys bound to tenants, the audit API, run traces,
per-tenant limits and request ids. SQLite is a temp file; agents, tools and the LLM
are fakes, so nothing calls a model or the network."""

import asyncio
import time

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.agents import AgentRegistry
from app.core.config import Settings
from app.core.db import SQLiteDatabase
from app.core.llm.pricing import ModelPrice, PriceTable
from app.main import Services, create_app
from app.observability.metrics import Metrics
from app.observability.usage import SQLiteUsageStore, UsageMeter
from app.orchestration import OrchestrationSettings, Orchestrator, Planner
from app.security import APIKeyStore, AuditLog, SQLiteAuditStore
from app.tools import ApprovalService, SQLiteApprovalStore, ToolAccess, Tooling
from tests.runtime.conftest import FakeAgent, ScriptedClient, sleeping
from tests.tools.conftest import EchoTool, call, context, make_executor


def settings(**overrides) -> Settings:
    values = {
        "environment": "test",
        "runs_api_enabled": True,
        "auth_mode": "api_keys",
        "tools_enabled": True,
    }
    return Settings(_env_file=None, **(values | overrides))


class World:
    def __init__(self, tmp_path, agent=None):
        self.db = SQLiteDatabase(tmp_path / "koreai.db")
        self.keys = APIKeyStore(self.db)
        self.audit = AuditLog(SQLiteAuditStore(self.db))
        self.metrics = Metrics()
        self.usage = UsageMeter(
            PriceTable({"openai/*": ModelPrice(input=1, output=2)}), SQLiteUsageStore(self.db)
        )
        self.approvals = ApprovalService(SQLiteApprovalStore(self.db), audit=self.audit)
        self.send = EchoTool("crm.send", access=ToolAccess.WRITE)
        self.executor = make_executor([self.send], {"analyst": ["crm.*"]}, approvals=self.approvals)
        self.executor.audit = self.audit
        self.orchestrator = Orchestrator(
            AgentRegistry([agent or FakeAgent("analyst")]),
            Planner(ScriptedClient()),
            settings=OrchestrationSettings(review_results=False),
            audit=self.audit,
            metrics=self.metrics,
        )
        # Admin keys: these tests are about tenants; roles are in test_rbac_api.py.
        self.alice = self.keys.create("acme", "alice", role="admin")
        self.bob = self.keys.create("globex", "bob", role="admin")

    def factory(self, _settings):
        async def close():
            await self.orchestrator.aclose()

        return Services(
            orchestrator=self.orchestrator,
            close=close,
            tooling=Tooling(executor=self.executor, approvals=self.approvals),
            api_keys=self.keys,
            audit=self.audit,
            usage=self.usage,
        )

    def client(self, **overrides) -> TestClient:
        return TestClient(
            create_app(settings(**overrides), services_factory=self.factory, metrics=self.metrics)
        )


def bearer(issued) -> dict[str, str]:
    return {"Authorization": f"Bearer {issued.token}"}


def wait(client, run_id, headers):
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        body = client.get(f"/api/v1/runs/{run_id}", headers=headers).json()
        if body["status"] in ("completed", "failed"):
            return body
        time.sleep(0.01)
    raise AssertionError("run did not finish")


@pytest.fixture
def world(tmp_path):
    w = World(tmp_path)
    yield w
    w.db.close()


def test_a_key_acts_for_its_own_tenant_only(world):
    with world.client() as c:
        run = c.post(
            "/api/v1/runs", json={"objective": "o", "agent": "analyst"}, headers=bearer(world.alice)
        ).json()
        body = wait(c, run["id"], bearer(world.alice))
        assert body["tenant_id"] == "acme"
        assert body["created_by"] == f"key:{world.alice.key.id}"

        # Bob's key acts for globex: Alice's run does not exist for him.
        assert c.get(f"/api/v1/runs/{run['id']}", headers=bearer(world.bob)).status_code == 404
        assert c.get("/api/v1/runs", headers=bearer(world.bob)).json() == []
        listed = c.get("/api/v1/runs", headers=bearer(world.alice)).json()
        assert [r["id"] for r in listed] == [run["id"]]


def test_both_header_styles_work(world):
    with world.client() as c:
        assert c.get("/api/v1/runs", headers={"X-API-Key": world.alice.token}).status_code == 200
        assert c.get("/api/v1/runs", headers=bearer(world.alice)).status_code == 200


def test_naming_another_tenant_is_forbidden_and_audited(world):
    with world.client() as c:
        response = c.get("/api/v1/runs", headers={**bearer(world.alice), "X-Tenant-ID": "globex"})
        assert response.status_code == 403
        same = c.get("/api/v1/runs", headers={**bearer(world.alice), "X-Tenant-ID": "acme"})
        assert same.status_code == 200
    (event,) = world.audit.list(tenant_id="acme", action="auth.failed")
    assert event.actor == f"key:{world.alice.key.id}"
    assert event.details["reason"] == "tenant_mismatch"
    assert event.details["requested_tenant"] == "globex"


@pytest.mark.parametrize("header", [None, "Bearer nope", "Bearer " + "k" * 40])
def test_requests_without_a_valid_key_are_refused(world, header):
    headers = {"Authorization": header} if header else {}
    with world.client() as c:
        response = c.get("/api/v1/runs", headers=headers)
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    (event,) = world.audit.list(tenant_id=None, action="auth.failed")
    assert event.actor == "anonymous"
    assert event.details["reason"] in ("missing_key", "invalid_key")
    failures = world.metrics.registry.get_sample_value(
        "koreai_auth_failures_total", {"reason": event.details["reason"]}
    )
    assert failures == 1


def test_a_revoked_key_stops_working_at_once(world):
    with world.client() as c:
        assert c.get("/api/v1/runs", headers=bearer(world.alice)).status_code == 200
        world.keys.revoke(world.alice.key.id)
        assert c.get("/api/v1/runs", headers=bearer(world.alice)).status_code == 401
    (event,) = world.audit.list(tenant_id=None, action="auth.failed")
    assert event.details["reason"] == "revoked_key"
    assert event.actor == f"key:{world.alice.key.id}"


def test_approvals_are_tenant_scoped_and_record_the_deciding_key(world):
    record = asyncio.run(
        world.executor.call(call("crm__send", text="hi"), context(tenant_id="acme"))
    )
    approval_id = record.approval_id
    with world.client() as c:
        assert (
            c.get(f"/api/v1/approvals/{approval_id}", headers=bearer(world.bob)).status_code == 404
        )
        assert (
            c.post(
                f"/api/v1/approvals/{approval_id}/approve", headers=bearer(world.bob)
            ).status_code
            == 404
        )
        body = c.post(
            f"/api/v1/approvals/{approval_id}/approve", headers=bearer(world.alice)
        ).json()
    assert body["status"] == "executed"
    assert body["decided_by"] == f"key:{world.alice.key.id}"
    actions = [(e.action, e.actor) for e in world.audit.list(tenant_id="acme")]
    assert ("approval.approved", f"key:{world.alice.key.id}") in actions
    # The approved call ran on behalf of the person who approved it.
    assert ("tool.called", f"key:{world.alice.key.id}") in actions
    assert ("tool.called", "agent:analyst") in actions


def test_the_audit_api_shows_the_tenants_own_events(world):
    with world.client() as c:
        c.post(
            "/api/v1/runs", json={"objective": "o", "agent": "analyst"}, headers=bearer(world.alice)
        )
        c.post(
            "/api/v1/runs", json={"objective": "o", "agent": "analyst"}, headers=bearer(world.bob)
        )
        mine = c.get("/api/v1/audit", headers=bearer(world.alice)).json()
        runs_only = c.get(
            "/api/v1/audit", params={"action": "run."}, headers=bearer(world.alice)
        ).json()
        assert (
            c.get(
                "/api/v1/audit", params={"action": "DROP TABLE"}, headers=bearer(world.alice)
            ).status_code
            == 422
        )
        assert c.get("/api/v1/audit").status_code == 401

    assert {e["tenant_id"] for e in mine} == {"acme"}
    assert [e["action"] for e in runs_only] == ["run.created"]
    assert runs_only[0]["actor"] == f"key:{world.alice.key.id}"
    assert runs_only[0]["request_id"]


def test_the_run_trace_has_its_own_endpoint(world):
    with world.client() as c:
        run = c.post(
            "/api/v1/runs", json={"objective": "o", "agent": "analyst"}, headers=bearer(world.alice)
        ).json()
        assert "trace" not in run
        wait(c, run["id"], bearer(world.alice))
        trace = c.get(f"/api/v1/runs/{run['id']}/trace", headers=bearer(world.alice)).json()
        hidden = c.get(f"/api/v1/runs/{run['id']}/trace", headers=bearer(world.bob))
    assert hidden.status_code == 404
    assert trace["run_id"] == run["id"] and trace["trace_id"] == run["trace_id"]
    assert [s["name"] for s in trace["spans"]] == ["run", "plan", "task"]
    assert all(s["duration_ms"] is not None for s in trace["spans"])


def test_runs_in_flight_are_capped_per_tenant(tmp_path):
    world = World(tmp_path, agent=FakeAgent("analyst", sleeping(30)))
    body = {"objective": "o", "agent": "analyst"}
    with world.client(runs_max_active_per_tenant=1) as c:
        assert c.post("/api/v1/runs", json=body, headers=bearer(world.alice)).status_code == 202
        second = c.post("/api/v1/runs", json=body, headers=bearer(world.alice))
        other = c.post("/api/v1/runs", json=body, headers=bearer(world.bob))
    assert second.status_code == 429 and "this tenant" in second.json()["detail"]
    assert other.status_code == 202
    world.db.close()


def test_every_response_carries_a_request_id(world):
    with world.client() as c:
        generated = c.get("/health")
        echoed = c.get("/health", headers={"X-Request-ID": "gw-123"})
        refused = c.get("/health", headers={"X-Request-ID": "bad id\nwith newline"})
    assert len(generated.headers["x-request-id"]) == 32
    assert echoed.headers["x-request-id"] == "gw-123"
    assert refused.headers["x-request-id"] != "bad id\nwith newline"


def test_api_keys_mode_needs_no_shared_key_and_ignores_it(world):
    with world.client(runs_api_key="k" * 40) as c:
        assert c.get("/api/v1/runs", headers={"X-API-Key": "k" * 40}).status_code == 401


def test_the_shared_key_is_refused_in_production():
    with pytest.raises(ValidationError, match="AUTH_MODE=api_keys"):
        Settings(
            _env_file=None,
            environment="production",
            runs_api_enabled=True,
            runs_api_key="k" * 40,
        )
    production = Settings(
        _env_file=None, environment="production", runs_api_enabled=True, auth_mode="api_keys"
    )
    assert production.runs_api_key is None


def test_api_keys_mode_needs_a_key_store():
    def factory(_settings):
        async def close():
            return None

        return Services(orchestrator=object(), close=close)

    with (
        pytest.raises(ValueError, match="key store"),
        TestClient(create_app(settings(tools_enabled=False), services_factory=factory)),
    ):
        pass
