"""Slack settings, read from environment variables.

- ``SLACK_BOT_TOKEN``: bot token (``xoxb-...``) of the Slack app.
- ``SLACK_SIGNING_SECRET``: verifies that requests to the events and
  interactions endpoints come from Slack.
- ``SLACK_ALLOWED_CHANNELS``: comma-separated channel ids, optionally with a
  name (``C0123ABCD:sales``). The only channels the Slack tools may read or
  post to, and the only channels where mentions start runs. Empty: no tools,
  no mentions.
- ``SLACK_EVENTS_ENABLED``: answer mentions of the app with a run.
- ``SLACK_TENANT_ID``: tenant the runs started from Slack work for.
- ``SLACK_APPROVALS_CHANNEL``: channel where approval requests are posted
  with Approve / Reject buttons.
- ``SLACK_APPROVER_IDS``: comma-separated Slack user ids allowed to press
  them. Required with ``SLACK_APPROVALS_CHANNEL``.
- ``SLACK_TIMEOUT_SECONDS``: per-request timeout to the Slack Web API.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping

from pydantic import BaseModel, Field, SecretStr, field_validator, model_validator

from app.core.tenancy import validate_tenant_id
from app.security.secrets import read_secret

_CHANNEL_ID = re.compile(r"^[CGD][A-Z0-9]{2,30}$")
_USER_ID = re.compile(r"^[UW][A-Z0-9]{2,30}$")
_CHANNEL_NAME = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,79}$")


class SlackChannel(BaseModel):
    id: str
    name: str | None = None

    def label(self) -> str:
        return f"{self.id} (#{self.name})" if self.name else self.id


class SlackSettings(BaseModel):
    bot_token: SecretStr | None = None
    signing_secret: SecretStr | None = None
    allowed_channels: list[SlackChannel] = Field(default_factory=list)
    events_enabled: bool = False
    tenant_id: str | None = None
    approvals_channel: str | None = None
    approver_ids: list[str] = Field(default_factory=list)
    timeout_seconds: float = Field(default=10.0, gt=0, le=60)

    @field_validator("bot_token")
    @classmethod
    def _bot_token(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and not value.get_secret_value().startswith("xoxb-"):
            raise ValueError("SLACK_BOT_TOKEN must be a bot token (xoxb-...)")
        return value

    @field_validator("allowed_channels")
    @classmethod
    def _channels(cls, channels: list[SlackChannel]) -> list[SlackChannel]:
        for channel in channels:
            if not _CHANNEL_ID.fullmatch(channel.id):
                raise ValueError(f"invalid Slack channel id {channel.id!r}")
            if channel.name is not None and not _CHANNEL_NAME.fullmatch(channel.name):
                raise ValueError(f"invalid Slack channel name {channel.name!r}")
        return channels

    @field_validator("approvals_channel")
    @classmethod
    def _approvals_channel(cls, value: str | None) -> str | None:
        if value is not None and not _CHANNEL_ID.fullmatch(value):
            raise ValueError(f"invalid Slack channel id {value!r}")
        return value

    @field_validator("approver_ids")
    @classmethod
    def _approvers(cls, ids: list[str]) -> list[str]:
        for user_id in ids:
            if not _USER_ID.fullmatch(user_id):
                raise ValueError(f"invalid Slack user id {user_id!r}")
        return ids

    @field_validator("tenant_id")
    @classmethod
    def _tenant(cls, value: str | None) -> str | None:
        return validate_tenant_id(value) if value is not None else None

    @model_validator(mode="after")
    def _requirements(self) -> SlackSettings:
        if self.events_enabled:
            missing = [
                name
                for name, value in (
                    ("SLACK_BOT_TOKEN", self.bot_token),
                    ("SLACK_SIGNING_SECRET", self.signing_secret),
                    ("SLACK_ALLOWED_CHANNELS", self.allowed_channels),
                )
                if not value
            ]
            if missing:
                raise ValueError(f"SLACK_EVENTS_ENABLED requires {', '.join(missing)}")
        if self.approvals_channel is not None:
            missing = [
                name
                for name, value in (
                    ("SLACK_BOT_TOKEN", self.bot_token),
                    ("SLACK_SIGNING_SECRET", self.signing_secret),
                    ("SLACK_APPROVER_IDS", self.approver_ids),
                )
                if not value
            ]
            if missing:
                raise ValueError(f"SLACK_APPROVALS_CHANNEL requires {', '.join(missing)}")
        return self

    @property
    def tools_available(self) -> bool:
        """The Slack tools can be registered: a token and at least one channel."""
        return self.bot_token is not None and bool(self.allowed_channels)

    def channel_ids(self) -> list[str]:
        return [c.id for c in self.allowed_channels]

    def is_allowed_channel(self, channel_id: str) -> bool:
        return channel_id in self.channel_ids()

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> SlackSettings:
        env = os.environ if env is None else env
        values: dict[str, object] = {}
        for field, key in (
            ("bot_token", "SLACK_BOT_TOKEN"),
            ("signing_secret", "SLACK_SIGNING_SECRET"),
        ):
            if secret := read_secret(key, env):
                values[field] = secret
        for field, key in (
            ("events_enabled", "SLACK_EVENTS_ENABLED"),
            ("tenant_id", "SLACK_TENANT_ID"),
            ("approvals_channel", "SLACK_APPROVALS_CHANNEL"),
            ("timeout_seconds", "SLACK_TIMEOUT_SECONDS"),
        ):
            if raw := env.get(key, "").strip():
                values[field] = raw
        if raw := env.get("SLACK_ALLOWED_CHANNELS", "").strip():
            channels = []
            for entry in raw.split(","):
                if entry.strip():
                    channel_id, _, name = entry.strip().partition(":")
                    channels.append({"id": channel_id.strip(), "name": name.strip() or None})
            values["allowed_channels"] = channels
        if raw := env.get("SLACK_APPROVER_IDS", "").strip():
            values["approver_ids"] = [u.strip() for u in raw.split(",") if u.strip()]
        return cls.model_validate(values)
