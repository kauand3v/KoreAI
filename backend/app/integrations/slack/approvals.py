"""Approval requests in Slack: a message with Approve / Reject buttons.

:class:`SlackApprovalNotifier` posts every new approval request to
``SLACK_APPROVALS_CHANNEL`` and, once decided (in Slack or through the API),
replaces the buttons with the outcome. With ``SLACK_TENANT_ID`` set, only
that tenant's requests are posted and can be decided from Slack: requests of
other tenants never reach the workspace.

:class:`SlackInteractionHandler` handles the button presses. Only users in
``SLACK_APPROVER_IDS`` can decide, only on messages in the approvals
channel; anyone else gets a private refusal. Slack identifies the user, so
``decided_by`` records who approved (``slack:<user id>``). Approving runs the
tool with the stored arguments (see :class:`~app.tools.ApprovalService`).
"""

from __future__ import annotations

import logging
from typing import Any

from app.tools import (
    Approval,
    ApprovalConflictError,
    ApprovalNotFoundError,
    ApprovalService,
)

from .client import SlackClient, SlackError
from .config import SlackSettings
from .messages import APPROVE_ACTION, REJECT_ACTION, approval_decided, approval_request

logger = logging.getLogger(__name__)


class SlackApprovalNotifier:
    def __init__(self, client: SlackClient, channel: str, *, tenant_id: str | None = None):
        self.client = client
        self.channel = channel
        self.tenant_id = tenant_id

    def serves(self, approval: Approval) -> bool:
        return self.tenant_id is None or approval.tenant_id == self.tenant_id

    async def created(self, approval: Approval) -> dict[str, str] | None:
        if not self.serves(approval):
            return None
        text, blocks = approval_request(approval)
        posted = await self.client.post_message(self.channel, text, blocks=blocks)
        if not posted.get("ts"):
            return None
        return {"channel": str(posted["channel"]), "ts": str(posted["ts"])}

    async def decided(self, approval: Approval) -> None:
        ref = approval.notification or {}
        if not ref.get("channel") or not ref.get("ts"):
            return
        text, blocks = approval_decided(approval)
        await self.client.update_message(ref["channel"], ref["ts"], text, blocks=blocks)


class SlackInteractionHandler:
    def __init__(
        self,
        settings: SlackSettings,
        client: SlackClient,
        approvals: ApprovalService,
        notifier: SlackApprovalNotifier,
    ):
        self.settings = settings
        self.client = client
        self.approvals = approvals
        self.notifier = notifier

    async def process(self, payload: dict[str, Any]) -> None:
        """Handle one ``block_actions`` payload (already verified)."""
        if payload.get("type") != "block_actions":
            return
        actions = payload.get("actions")
        action = actions[0] if isinstance(actions, list) and actions else None
        if not isinstance(action, dict) or action.get("action_id") not in (
            APPROVE_ACTION,
            REJECT_ACTION,
        ):
            return
        user = (payload.get("user") or {}).get("id")
        channel = (payload.get("channel") or {}).get("id") or (payload.get("container") or {}).get(
            "channel_id"
        )
        approval_id = str(action.get("value") or "")
        if channel != self.settings.approvals_channel:
            logger.warning("slack approval ignored: wrong channel channel=%s", channel)
            return
        if user not in self.settings.approver_ids:
            logger.warning("slack approval refused user=%s approval_id=%s", user, approval_id)
            await self._tell(channel, user, "You are not allowed to decide approval requests.")
            return

        decided_by = f"slack:{user}"
        # With SLACK_TENANT_ID, only that tenant's approvals can be decided here.
        scope = (
            {"tenant_id": self.settings.tenant_id}
            if self.settings.tenant_id is not None
            else {"any_tenant": True}
        )
        try:
            if action["action_id"] == APPROVE_ACTION:
                await self.approvals.approve(approval_id, decided_by=decided_by, **scope)
            else:
                await self.approvals.reject(approval_id, decided_by=decided_by, **scope)
        except ApprovalNotFoundError:
            await self._tell(channel, user, "This approval request no longer exists.")
        except ApprovalConflictError as exc:
            await self._tell(channel, user, f"Nothing done: {exc}.")
            # Show the current state instead of buttons that no longer work.
            current = self.approvals.get(approval_id, **scope)
            try:
                await self.notifier.decided(current)
            except SlackError as error:
                logger.warning("slack approval update failed error=%s", error.code)

    async def _tell(self, channel: str, user: str | None, text: str) -> None:
        if not user:
            return
        try:
            await self.client.post_ephemeral(channel, user, text)
        except SlackError as exc:
            logger.warning("slack ephemeral message failed error=%s", exc.code)
