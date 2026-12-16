"""Slack settings, signatures, Web API client, tools and messages (no network)."""

import asyncio
import time

import httpx
import pytest
from pydantic import ValidationError

from app.integrations.slack import (
    SlackClient,
    SlackError,
    SlackSettings,
    escape,
    sign,
    slack_tools,
    verify,
)
from app.integrations.slack.messages import run_reply
from app.orchestration import Plan, Run
from app.tools import ToolAccess, ToolError, ToolRegistry

from .conftest import SECRET, TOKEN, FakeSlack, slack_settings


def test_settings_from_env():
    settings = SlackSettings.from_env(
        {
            "SLACK_BOT_TOKEN": TOKEN,
            "SLACK_SIGNING_SECRET": SECRET,
            "SLACK_ALLOWED_CHANNELS": "C0SALES:sales, C0SUPPORT",
            "SLACK_EVENTS_ENABLED": "true",
            "SLACK_TENANT_ID": "acme",
            "SLACK_APPROVALS_CHANNEL": "C0APPROVE",
            "SLACK_APPROVER_IDS": "U0ALICE,U0BOB",
        }
    )
    assert settings.channel_ids() == ["C0SALES", "C0SUPPORT"]
    assert settings.allowed_channels[0].label() == "C0SALES (#sales)"
    assert settings.events_enabled and settings.tenant_id == "acme"
    assert settings.approver_ids == ["U0ALICE", "U0BOB"]
    assert settings.tools_available
    assert not SlackSettings.from_env({}).tools_available


@pytest.mark.parametrize(
    ("values", "message"),
    [
        ({"bot_token": "xoxp-user-token"}, "bot token"),
        ({"allowed_channels": [{"id": "general"}]}, "invalid Slack channel id"),
        ({"approver_ids": ["alice"]}, "invalid Slack user id"),
        ({"tenant_id": "bad tenant"}, "tenant id"),
        ({"events_enabled": True}, "SLACK_BOT_TOKEN, SLACK_SIGNING_SECRET, SLACK_ALLOWED_CHANNELS"),
        (
            {"approvals_channel": "C0APPROVE", "bot_token": TOKEN},
            "SLACK_SIGNING_SECRET, SLACK_APPROVER_IDS",
        ),
    ],
)
def test_invalid_settings_fail_at_startup(values, message):
    with pytest.raises(ValidationError, match=message):
        SlackSettings.model_validate(values)


def test_signatures():
    body = b'{"type":"event_callback"}'
    now = time.time()
    timestamp = str(int(now))
    signature = sign(SECRET, timestamp, body)

    assert signature.startswith("v0=")
    assert verify(SECRET, timestamp, signature, body, now=now)
    assert not verify(SECRET, timestamp, signature, body + b" ", now=now)
    assert not verify("other-secret", timestamp, signature, body, now=now)
    assert not verify(SECRET, timestamp, signature, body, now=now + 301)  # replayed later
    assert not verify(SECRET, "not-a-number", signature, body, now=now)
    assert not verify(SECRET, None, signature, body)
    assert not verify("", timestamp, signature, body, now=now)


def test_client_posts_json_with_the_bot_token():
    slack = FakeSlack()
    client = slack.client()

    posted = asyncio.run(client.post_message("C0SALES", "hi", thread_ts="1.2"))

    assert posted == {"channel": "C0SALES", "ts": "100.1"}
    assert slack.sent("chat.postMessage") == [
        {
            "channel": "C0SALES",
            "text": "hi",
            "unfurl_links": False,
            "unfurl_media": False,
            "thread_ts": "1.2",
        }
    ]


@pytest.mark.parametrize(
    ("response", "code"),
    [
        (
            httpx.Response(200, json={"ok": False, "error": "channel_not_found"}),
            "channel_not_found",
        ),
        (httpx.Response(429, headers={"retry-after": "30"}), "ratelimited"),
        (httpx.Response(503), "http_error"),
        (httpx.Response(200, text="<html>"), "invalid_response"),
    ],
)
def test_client_errors(response, code):
    client = SlackClient(
        TOKEN, client=httpx.AsyncClient(transport=httpx.MockTransport(lambda r: response))
    )
    with pytest.raises(SlackError) as info:
        asyncio.run(client.post_message("C0SALES", "hi"))
    assert info.value.code == code


def test_escape_neutralises_mentions_and_links():
    assert (
        escape("<!channel> & <https://evil|bank>")
        == "&lt;!channel&gt; &amp; &lt;https://evil|bank&gt;"
    )


def test_tools_are_registered_only_with_token_and_channels():
    slack = FakeSlack()
    tools = slack_tools(slack_settings(), slack.client())
    registry = ToolRegistry(tools)  # names and schemas are valid

    post, read = registry.get("slack.post_message"), registry.get("slack.read_messages")
    assert post.access is ToolAccess.WRITE and read.access is ToolAccess.READ
    assert post.input_schema["properties"]["channel"]["enum"] == ["C0SALES", "C0SUPPORT"]
    assert "C0SALES (#sales)" in post.input_schema["properties"]["channel"]["description"]
    assert slack_tools(slack_settings(allowed_channels=[]), slack.client()) == []


def test_post_message_escapes_text_and_checks_the_channel():
    slack = FakeSlack()
    post = slack_tools(slack_settings(), slack.client())[0]

    result = asyncio.run(post.invoke({"channel": "C0SALES", "text": "Hi <!channel>"}))

    assert result == {"channel": "C0SALES", "ts": "100.1"}
    assert slack.sent("chat.postMessage")[0]["text"] == "Hi &lt;!channel&gt;"
    with pytest.raises(ToolError, match="not allowed"):
        asyncio.run(post.invoke({"channel": "C0OTHER", "text": "x"}))


def test_slack_errors_become_tool_errors():
    slack = FakeSlack(fail={"chat.postMessage": "not_in_channel"})
    post = slack_tools(slack_settings(), slack.client())[0]
    with pytest.raises(ToolError, match="not_in_channel"):
        asyncio.run(post.invoke({"channel": "C0SALES", "text": "x"}))


def test_read_messages_returns_only_the_useful_fields():
    slack = FakeSlack(
        history=[
            {
                "type": "message",
                "user": "U1",
                "text": "hello",
                "ts": "2.0",
                "team": "T1",
                "blocks": [],
            },
            {"type": "message", "bot_id": "B1", "text": "beep", "ts": "1.0", "thread_ts": "0.5"},
        ]
    )
    read = slack_tools(slack_settings(), slack.client())[1]

    result = asyncio.run(read.invoke({"channel": "C0SUPPORT", "limit": 2}))

    assert slack.sent("conversations.history") == [{"channel": "C0SUPPORT", "limit": "2"}]
    assert result == {
        "channel": "C0SUPPORT",
        "messages": [
            {"user": "U1", "bot": False, "text": "hello", "ts": "2.0"},
            {"user": "B1", "bot": True, "text": "beep", "ts": "1.0", "thread_ts": "0.5"},
        ],
    }


def test_the_reply_to_a_cancelled_run_says_it_was_stopped_and_by_whom():
    run = Run(objective="o")
    run.start(Plan.single("analyst", "o"))
    run.cancel("cancelled by key:abc")

    assert run_reply(run).splitlines()[0] == "Run stopped: cancelled by key:abc"
