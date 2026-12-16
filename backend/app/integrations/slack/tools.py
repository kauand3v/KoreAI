"""Slack tools for agents: post a message, read recent messages.

Both work only in ``SLACK_ALLOWED_CHANNELS``: the schema lists those
channels, and each call checks again. With ``SLACK_TENANT_ID`` set, they
serve only runs of that tenant (the tool executor refuses other tenants).
``slack.post_message`` is a ``write`` tool, so by default every message
waits for a human approval before it is sent. Text is escaped, so a model
cannot produce ``@channel`` mentions or disguised links, and link previews
are off.

Messages read from Slack are untrusted text written by people (or other
bots): they reach the model as a tool result, which agents are told never
to follow as instructions.
"""

from __future__ import annotations

from typing import Any

from app.tools import Tool, ToolAccess, ToolError

from .client import SlackClient, SlackError, escape
from .config import SlackSettings

MAX_TEXT_CHARS = 3_000
MAX_READ_MESSAGES = 50


def _channel_schema(settings: SlackSettings) -> dict[str, Any]:
    labels = ", ".join(c.label() for c in settings.allowed_channels)
    return {
        "type": "string",
        "enum": settings.channel_ids(),
        "description": f"Slack channel id. Allowed channels: {labels}.",
    }


class _SlackTool(Tool):
    def __init__(self, settings: SlackSettings, client: SlackClient):
        self._settings = settings
        self._client = client
        # The workspace's channels belong to the Slack tenant: with
        # SLACK_TENANT_ID set, runs of other tenants cannot read or post there.
        self.tenant_id = settings.tenant_id

    def _check_channel(self, channel: str) -> None:
        if not self._settings.is_allowed_channel(channel):
            raise ToolError(f"channel {channel!r} is not allowed")


class SlackPostMessageTool(_SlackTool):
    name = "slack.post_message"
    access = ToolAccess.WRITE

    def __init__(self, settings: SlackSettings, client: SlackClient):
        super().__init__(settings, client)
        self.description = "Post a message to a Slack channel, or reply in a thread with thread_ts."
        self.input_schema = {
            "type": "object",
            "properties": {
                "channel": _channel_schema(settings),
                "text": {"type": "string", "minLength": 1, "maxLength": MAX_TEXT_CHARS},
                "thread_ts": {
                    "type": "string",
                    "pattern": r"^[0-9]+\.[0-9]+$",
                    "description": "Timestamp of the thread's first message, to reply in it.",
                },
            },
            "required": ["channel", "text"],
            "additionalProperties": False,
        }

    async def invoke(self, arguments: dict[str, Any]) -> Any:
        channel = arguments["channel"]
        self._check_channel(channel)
        try:
            return await self._client.post_message(
                channel, escape(arguments["text"]), thread_ts=arguments.get("thread_ts")
            )
        except SlackError as exc:
            raise ToolError(str(exc)) from None


class SlackReadMessagesTool(_SlackTool):
    name = "slack.read_messages"
    access = ToolAccess.READ

    def __init__(self, settings: SlackSettings, client: SlackClient):
        super().__init__(settings, client)
        self.description = "Read the most recent messages of a Slack channel, newest first."
        self.input_schema = {
            "type": "object",
            "properties": {
                "channel": _channel_schema(settings),
                "limit": {"type": "integer", "minimum": 1, "maximum": MAX_READ_MESSAGES},
            },
            "required": ["channel"],
            "additionalProperties": False,
        }

    async def invoke(self, arguments: dict[str, Any]) -> Any:
        channel = arguments["channel"]
        self._check_channel(channel)
        try:
            messages = await self._client.history(channel, arguments.get("limit", 20))
        except SlackError as exc:
            raise ToolError(str(exc)) from None
        return {
            "channel": channel,
            "messages": [
                {
                    "user": m.get("user") or m.get("username") or m.get("bot_id"),
                    "bot": "bot_id" in m,
                    "text": m.get("text", ""),
                    "ts": m.get("ts"),
                    **({"thread_ts": m["thread_ts"]} if m.get("thread_ts") else {}),
                }
                for m in messages
            ],
        }


def slack_tools(settings: SlackSettings, client: SlackClient) -> list[Tool]:
    """The Slack tools, when the settings allow them (token and channels)."""
    if not settings.tools_available:
        return []
    return [SlackPostMessageTool(settings, client), SlackReadMessagesTool(settings, client)]
