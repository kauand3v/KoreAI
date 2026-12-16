"""Approval requests in Slack: buttons, approvers, outcome shown in the message."""

import asyncio

import pytest

from app.integrations.slack import SlackApprovalNotifier, SlackInteractionHandler
from app.integrations.slack.messages import APPROVE_ACTION, REJECT_ACTION
from app.tools import ApprovalService, ApprovalStatus, InMemoryApprovalStore, ToolAccess
from tests.tools.conftest import Clock, EchoTool, call, context, make_executor

from .conftest import FakeSlack, slack_settings


@pytest.fixture
def world():
    slack = FakeSlack()
    client = slack.client()
    settings = slack_settings(approvals_channel="C0APPROVE", approver_ids=["U0ALICE"])
    notifier = SlackApprovalNotifier(client, "C0APPROVE")
    clock = Clock()
    service = ApprovalService(
        InMemoryApprovalStore(), ttl_seconds=600, clock=clock, notifier=notifier
    )
    tool = EchoTool("demo.send", access=ToolAccess.WRITE)
    executor = make_executor([tool], {"analyst": ["demo.send"]}, approvals=service)
    handler = SlackInteractionHandler(settings, client, service, notifier)
    return slack, service, executor, tool, handler, clock


def request(executor):
    record = asyncio.run(
        executor.call(call("demo__send", text="<!channel> hi"), context(tenant_id="acme"))
    )
    return record.approval_id


def press(handler, approval_id, action=APPROVE_ACTION, user="U0ALICE", channel="C0APPROVE"):
    payload = {
        "type": "block_actions",
        "user": {"id": user},
        "channel": {"id": channel},
        "actions": [{"action_id": action, "value": approval_id}],
    }
    asyncio.run(handler.process(payload))


def test_a_request_is_posted_with_buttons(world):
    slack, service, executor, *_ = world
    approval_id = request(executor)

    (message,) = slack.sent("chat.postMessage")
    assert message["channel"] == "C0APPROVE"
    header, arguments, actions = message["blocks"]
    assert "`demo.send` (write) requested by agent *analyst*" in header["text"]["text"]
    assert "tenant `acme`" in header["text"]["text"]
    assert "&lt;!channel&gt; hi" in arguments["text"]["text"]
    assert [e["action_id"] for e in actions["elements"]] == [APPROVE_ACTION, REJECT_ACTION]
    assert {e["value"] for e in actions["elements"]} == {approval_id}
    assert service.get(approval_id, any_tenant=True).notification == {
        "channel": "C0APPROVE",
        "ts": "100.1",
    }


def test_an_approver_approves_and_the_message_shows_the_outcome(world):
    slack, service, executor, tool, handler, _ = world
    approval_id = request(executor)

    press(handler, approval_id)

    assert tool.calls == [{"text": "<!channel> hi"}]
    approval = service.get(approval_id, any_tenant=True)
    assert approval.status is ApprovalStatus.EXECUTED and approval.decided_by == "slack:U0ALICE"
    (update,) = slack.sent("chat.update")
    assert (update["channel"], update["ts"]) == ("C0APPROVE", "100.1")
    assert "Approved by <@U0ALICE> and executed" in update["blocks"][-1]["elements"][0]["text"]
    assert all(block["type"] != "actions" for block in update["blocks"])


def test_reject(world):
    slack, service, executor, tool, handler, _ = world
    approval_id = request(executor)

    press(handler, approval_id, REJECT_ACTION)

    assert tool.calls == []
    assert service.get(approval_id, any_tenant=True).status is ApprovalStatus.REJECTED
    assert (
        "Rejected by <@U0ALICE>"
        in slack.sent("chat.update")[0]["blocks"][-1]["elements"][0]["text"]
    )


def test_only_approvers_can_decide(world):
    slack, service, executor, tool, handler, _ = world
    approval_id = request(executor)

    press(handler, approval_id, user="U0MALLORY")

    assert tool.calls == []
    assert service.get(approval_id, any_tenant=True).status is ApprovalStatus.PENDING
    (ephemeral,) = slack.sent("chat.postEphemeral")
    assert ephemeral["user"] == "U0MALLORY" and "not allowed" in ephemeral["text"]


def test_presses_outside_the_approvals_channel_are_ignored(world):
    slack, service, executor, tool, handler, _ = world
    approval_id = request(executor)

    press(handler, approval_id, channel="C0SALES")

    assert tool.calls == [] and slack.sent("chat.update") == []


def test_a_decided_or_expired_request_is_not_run_again(world):
    slack, service, executor, tool, handler, clock = world
    approval_id = request(executor)
    press(handler, approval_id)
    press(handler, approval_id)
    assert len(tool.calls) == 1
    assert "Nothing done" in slack.sent("chat.postEphemeral")[0]["text"]

    expired_id = request(executor)
    clock.advance(601)
    press(handler, expired_id)
    assert len(tool.calls) == 1
    assert (
        "Expired without a decision"
        in slack.sent("chat.update")[-1]["blocks"][-1]["elements"][0]["text"]
    )


def test_unknown_requests_and_other_actions(world):
    slack, _, _, tool, handler, _ = world
    press(handler, "missing")
    assert "no longer exists" in slack.sent("chat.postEphemeral")[0]["text"]
    asyncio.run(handler.process({"type": "block_actions", "actions": [{"action_id": "other"}]}))
    asyncio.run(handler.process({"type": "view_submission"}))
    assert tool.calls == []
