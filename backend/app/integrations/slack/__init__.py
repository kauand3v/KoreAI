"""Slack integration (Phase 4).

- **Tools** (:mod:`.tools`): ``slack.post_message`` (write: needs approval by
  default) and ``slack.read_messages`` (read), limited to
  ``SLACK_ALLOWED_CHANNELS``.
- **Entry point** (:mod:`.events`): mention the app in an allowed channel and
  the rest of the message becomes a run; the result is posted in the thread.
- **Approvals** (:mod:`.approvals`): approval requests posted with Approve /
  Reject buttons that only ``SLACK_APPROVER_IDS`` can press.

Requests from Slack are authenticated with the app's signing secret
(:mod:`.signature`). The Slack app itself is described by the manifest in
``integrations/slack/`` at the repository root.
"""

from __future__ import annotations

from dataclasses import dataclass

from .approvals import SlackApprovalNotifier, SlackInteractionHandler
from .client import SlackClient, SlackError, escape
from .config import SlackChannel, SlackSettings
from .events import SlackEventHandler
from .signature import sign, verify
from .tools import SlackPostMessageTool, SlackReadMessagesTool, slack_tools


@dataclass
class SlackIntegration:
    """What the HTTP routes need: the signing secret and the active handlers."""

    settings: SlackSettings
    client: SlackClient
    events: SlackEventHandler | None = None
    interactions: SlackInteractionHandler | None = None

    @property
    def signing_secret(self) -> str:
        secret = self.settings.signing_secret
        return secret.get_secret_value() if secret else ""


__all__ = [
    "SlackApprovalNotifier",
    "SlackChannel",
    "SlackClient",
    "SlackError",
    "SlackEventHandler",
    "SlackIntegration",
    "SlackInteractionHandler",
    "SlackPostMessageTool",
    "SlackReadMessagesTool",
    "SlackSettings",
    "escape",
    "sign",
    "slack_tools",
    "verify",
]
