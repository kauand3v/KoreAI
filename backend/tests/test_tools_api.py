"""Tools, approvals and Slack endpoints over HTTP. Tools, LLM and Slack are fakes."""

import asyncio
import json
import time
from urllib.parse import urlencode

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.agents import AgentRegistry
from app.core.config import Settings
from app.integrations.slack import (
    SlackApprovalNotifier,
    SlackEventHandler,
    SlackIntegration,
    SlackInteractionHandler,
    sign,
)
from app.main import Services, create_app
from app.orchestration import OrchestrationSettings, Orchestrator, Planner
from app.tools import ApprovalService, InMemoryApprovalStore, ToolAccess, Tooling
from tests.integrations.conftest import SECRET, FakeSlack, slack_settings
from tests.runtime.conftest import FakeAgent, ScriptedClient
from tests.tools.conftest import EchoTool, call, context, make_executor

KEY = "k" * 40
HEADERS = {"X-API-Key": KEY}
PLAN = json.dumps({"tasks": [{"id": "t1", "agent": "analyst", "instruction": "do it"}]})


def api_settings(**overrides) -> Settings:
    values = {"environment": "test", "runs_api_enabled": True, "runs_api_key": KEY}
    return Settings(_env_file=None, **(values | {"tools_enabled": True} | overrides))


class World:
    def __init__(self, *, events=True, approvals_in_slack=True):
        self.slack = FakeSlack()
        client = self.slack.client()
        settings = slack_settings(
            events_enabled=events, approvals_channel="C0APPROVE", approver_ids=["U0ALICE"]
        )
        notifier = SlackApprovalNotifier(client, "C0APPROVE")
        self.service = ApprovalService(InMemoryApprovalStore(), notifier=notifier)
        self.find = EchoTool("crm.find")
        self.send = EchoTool("crm.send", access=ToolAccess.WRITE)
        self.executor = make_executor(
            [self.find, self.send], {"analyst": ["crm.*"]}, approvals=self.service
        )
        self.agent = FakeAgent("analyst")
        self.orchestrator = Orchestrator(
            AgentRegistry([self.agent]),
            Planner(ScriptedClient(handler=lambda request: PLAN)),
            settings=OrchestrationSettings(review_results=False),
        )
        self.integration = SlackIntegration(
            settings=settings,
            client=client,
            events=SlackEventHandler(settings, client, self.orchestrator, max_active_runs=5)
            if events
            else None,
            interactions=SlackInteractionHandler(settings, client, self.service, notifier)
            if approvals_in_slack
            else None,
        )

    def factory(self, _settings):
        async def close():
            await self.orchestrator.aclose()

        return Services(
            orchestrator=self.orchestrator,
            close=close,
            tooling=Tooling(executor=self.executor, approvals=self.service),
            slack=self.integration,
        )

    def client(self, settings=None) -> TestClient:
        return TestClient(create_app(settings or api_settings(), services_factory=self.factory))

    def request_approval(self, tenant_id="acme", text="hello") -> str:
        record = asyncio.run(
            self.executor.call(call("crm__send", text=text), context(tenant_id=tenant_id))
        )
        return record.approval_id


def signed(body: bytes, *, secret=SECRET, age=0) -> dict:
    timestamp = str(int(time.time()) - age)
    return {
        "X-Slack-Request-Timestamp": timestamp,
        "X-Slack-Signature": sign(secret, timestamp, body),
    }


def test_tools_need_the_runs_api():
    with pytest.raises(ValidationError, match="TOOLS_ENABLED requires RUNS_API_ENABLED"):
        Settings(_env_file=None, tools_enabled=True)


def test_tools_endpoints_are_off_by_default(client):
    assert client.get("/api/v1/tools").status_code == 404
    world = World()
    with world.client(api_settings(tools_enabled=False)) as c:
        assert c.get("/api/v1/tools", headers=HEADERS).status_code == 404
        assert c.get("/api/v1/approvals", headers=HEADERS).status_code == 404


def test_tools_and_approvals_need_the_api_key():
    with World().client() as c:
        assert c.get("/api/v1/tools").status_code == 401
        assert c.get("/api/v1/approvals").status_code == 401
        assert c.post("/api/v1/approvals/x/approve").status_code == 401


def test_list_tools():
    with World().client() as c:
        tools = c.get("/api/v1/tools", headers=HEADERS).json()

    assert [t["name"] for t in tools] == ["crm.find", "crm.send"]
    send = tools[1]
    assert send["connector"] == "crm" and send["access"] == "write"
    assert send["requires_approval"] is True and send["agents"] == ["analyst"]
    assert send["input_schema"]["required"] == ["text"]


def test_approve_through_the_api_runs_the_tool():
    world = World(approvals_in_slack=False)
    with world.client() as c:
        approval_id = world.request_approval()
        tenant = {**HEADERS, "X-Tenant-ID": "acme"}

        listed = c.get("/api/v1/approvals?status=pending", headers=tenant).json()
        assert [a["id"] for a in listed] == [approval_id]
        assert (
            c.get(f"/api/v1/approvals/{approval_id}", headers=tenant).json()["status"] == "pending"
        )

        response = c.post(f"/api/v1/approvals/{approval_id}/approve", headers=tenant)
        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "executed" and body["decided_by"] == "shared-key"
        assert world.send.calls == [{"text": "hello"}]

        again = c.post(f"/api/v1/approvals/{approval_id}/approve", headers=tenant)
        assert again.status_code == 409
        assert len(world.send.calls) == 1


def test_reject_through_the_api():
    world = World(approvals_in_slack=False)
    with world.client() as c:
        approval_id = world.request_approval()
        tenant = {**HEADERS, "X-Tenant-ID": "acme"}

        response = c.post(
            f"/api/v1/approvals/{approval_id}/reject", headers=tenant, json={"reason": "no"}
        )

        assert response.json()["status"] == "rejected" and response.json()["reason"] == "no"
        assert c.post(f"/api/v1/approvals/{approval_id}/reject", headers=tenant).status_code == 409
    assert world.send.calls == []


def test_approvals_of_another_tenant_answer_404():
    world = World(approvals_in_slack=False)
    with world.client() as c:
        approval_id = world.request_approval(tenant_id="acme")
        for headers in (HEADERS, {**HEADERS, "X-Tenant-ID": "globex"}):
            assert c.get(f"/api/v1/approvals/{approval_id}", headers=headers).status_code == 404
            assert (
                c.post(f"/api/v1/approvals/{approval_id}/approve", headers=headers).status_code
                == 404
            )
            assert c.get("/api/v1/approvals", headers=headers).json() == []
    assert world.send.calls == []


def test_slack_endpoints_need_a_valid_signature():
    world = World()
    body = json.dumps({"type": "url_verification", "challenge": "abc"}).encode()
    with world.client() as c:
        assert c.post("/api/v1/integrations/slack/events", content=body).status_code == 401
        bad = signed(body, secret="wrong")  # noqa: S106 - fake
        assert (
            c.post("/api/v1/integrations/slack/events", content=body, headers=bad).status_code
            == 401
        )
        old = signed(body, age=600)
        assert (
            c.post("/api/v1/integrations/slack/events", content=body, headers=old).status_code
            == 401
        )
        ok = c.post("/api/v1/integrations/slack/events", content=body, headers=signed(body))
    assert ok.status_code == 200 and ok.json() == {"challenge": "abc"}


def test_slack_mention_over_http_starts_a_run():
    world = World()
    payload = {
        "type": "event_callback",
        "event_id": "Ev9",
        "authorizations": [{"user_id": "U0BOT", "is_bot": True}],
        "event": {
            "type": "app_mention",
            "user": "U0ALICE",
            "channel": "C0SALES",
            "text": "<@U0BOT> analyse",
            "ts": "1.1",
        },
    }
    body = json.dumps(payload).encode()
    with world.client() as c:
        response = c.post("/api/v1/integrations/slack/events", content=body, headers=signed(body))
        assert response.status_code == 200
        deadline = time.monotonic() + 2
        while len(world.slack.sent("chat.postMessage")) < 2 and time.monotonic() < deadline:
            time.sleep(0.01)
    assert world.agent.tasks[0].objective == "analyse"
    assert world.agent.tasks[0].instruction == "do it"
    assert world.slack.sent("chat.postMessage")[-1]["text"].startswith("analyst done")


def test_slack_button_over_http_approves():
    world = World()
    with world.client() as c:
        approval_id = world.request_approval()
        payload = {
            "type": "block_actions",
            "user": {"id": "U0ALICE"},
            "channel": {"id": "C0APPROVE"},
            "actions": [{"action_id": "koreai_approve", "value": approval_id}],
        }
        body = urlencode({"payload": json.dumps(payload)}).encode()
        headers = {**signed(body), "Content-Type": "application/x-www-form-urlencoded"}
        response = c.post("/api/v1/integrations/slack/interactions", content=body, headers=headers)
        assert response.status_code == 200
    assert world.send.calls == [{"text": "hello"}]
    assert world.service.get(approval_id, any_tenant=True).decided_by == "slack:U0ALICE"


def test_slack_endpoints_answer_404_when_not_configured():
    world = World(events=False, approvals_in_slack=False)
    body = b"{}"
    with world.client() as c:
        for path in ("events", "interactions"):
            r = c.post(f"/api/v1/integrations/slack/{path}", content=body, headers=signed(body))
            assert r.status_code == 404


def test_malformed_slack_bodies_are_400():
    world = World()
    with world.client() as c:
        body = b"not json"
        r = c.post("/api/v1/integrations/slack/events", content=body, headers=signed(body))
        assert r.status_code == 400
        body = b"payload=%7Bbroken"
        r = c.post("/api/v1/integrations/slack/interactions", content=body, headers=signed(body))
        assert r.status_code == 400
