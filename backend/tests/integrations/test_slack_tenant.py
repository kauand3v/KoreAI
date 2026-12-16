"""SLACK_TENANT_ID: the workspace serves one tenant (Phase 5 tenant isolation)."""

import asyncio

from app.integrations.slack import SlackApprovalNotifier, SlackInteractionHandler, slack_tools
from app.integrations.slack.messages import APPROVE_ACTION
from app.tools import ApprovalService, ApprovalStatus, InMemoryApprovalStore, ToolAccess
from tests.tools.conftest import Clock, EchoTool, call, context, make_executor

from .conftest import FakeSlack, slack_settings


def world(tenant_id="acme"):
    slack = FakeSlack()
    client = slack.client()
    settings = slack_settings(
        approvals_channel="C0APPROVE", approver_ids=["U0ALICE"], tenant_id=tenant_id
    )
    notifier = SlackApprovalNotifier(client, "C0APPROVE", tenant_id=tenant_id)
    service = ApprovalService(
        InMemoryApprovalStore(), ttl_seconds=600, clock=Clock(), notifier=notifier
    )
    tool = EchoTool("demo.send", access=ToolAccess.WRITE)
    executor = make_executor([tool], {"analyst": ["demo.send"]}, approvals=service)
    handler = SlackInteractionHandler(settings, client, service, notifier)
    return slack, service, executor, tool, handler


def request(executor, tenant_id):
    record = asyncio.run(executor.call(call("demo__send", text="hi"), context(tenant_id=tenant_id)))
    return record.approval_id


def press(handler, approval_id):
    payload = {
        "type": "block_actions",
        "user": {"id": "U0ALICE"},
        "channel": {"id": "C0APPROVE"},
        "actions": [{"action_id": APPROVE_ACTION, "value": approval_id}],
    }
    asyncio.run(handler.process(payload))


def test_only_the_workspace_tenants_requests_are_posted():
    slack, service, executor, *_ = world()

    own = request(executor, "acme")
    other = request(executor, "globex")

    (message,) = slack.sent("chat.postMessage")
    assert "tenant `acme`" in message["blocks"][0]["text"]["text"]
    assert service.get(own, any_tenant=True).notification is not None
    assert service.get(other, any_tenant=True).notification is None


def test_requests_of_other_tenants_cannot_be_decided_from_slack():
    slack, service, executor, tool, handler = world()
    other = request(executor, "globex")

    press(handler, other)

    assert tool.calls == []
    assert service.get(other, any_tenant=True).status is ApprovalStatus.PENDING
    assert "no longer exists" in slack.sent("chat.postEphemeral")[0]["text"]


def test_the_workspace_tenants_requests_are_decided_as_before():
    _, service, executor, tool, handler = world()
    own = request(executor, "acme")

    press(handler, own)

    assert tool.calls == [{"text": "hi"}]
    assert service.get(own, tenant_id="acme").status is ApprovalStatus.EXECUTED


def test_without_a_tenant_the_notifier_posts_every_request():
    slack, _, executor, *_ = world(tenant_id=None)

    request(executor, "acme")
    request(executor, "globex")

    assert len(slack.sent("chat.postMessage")) == 2


def test_slack_tools_belong_to_the_workspace_tenant():
    slack = FakeSlack()
    tools = slack_tools(slack_settings(tenant_id="acme"), slack.client())
    assert {tool.tenant_id for tool in tools} == {"acme"}
    assert {tool.tenant_id for tool in slack_tools(slack_settings(), slack.client())} == {None}

    executor = make_executor(tools, {"analyst": ["slack.read_messages"]})
    record = asyncio.run(
        executor.call(call("slack__read_messages", channel="sales"), context(tenant_id="globex"))
    )

    assert record.status.value == "denied"
    assert "not available for this tenant" in record.error
    assert slack.calls == []
