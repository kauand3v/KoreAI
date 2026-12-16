"""Slack message texts and blocks: run results and approval requests."""

from __future__ import annotations

import json
from typing import Any

from app.orchestration import Run, RunStatus
from app.tools import Approval, ApprovalStatus

from .client import escape

APPROVE_ACTION = "koreai_approve"
REJECT_ACTION = "koreai_reject"
MAX_OUTPUT_CHARS = 3_500
MAX_ARGUMENTS_CHARS = 2_500
MAX_ERROR_CHARS = 500


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def run_reply(run: Run) -> str:
    """The thread reply when a run started from Slack finishes."""
    if run.status is RunStatus.COMPLETED:
        lines = [escape(_cut(run.output or "", MAX_OUTPUT_CHARS))]
        if run.citations:
            sources = ", ".join(
                f"[{c.label}] {escape(c.filename)} p.{c.page}" for c in run.citations
            )
            lines.append(f"_Sources: {sources}_")
        if run.review is not None and not run.review.verdict.approved:
            lines.append(
                f"_Reviewer: not approved. {escape(_cut(run.review.verdict.summary, 300))}_"
            )
    elif run.status is RunStatus.CANCELLED:
        lines = [f"Run stopped: {escape(_cut(run.error or 'cancelled', MAX_ERROR_CHARS))}"]
    else:
        lines = [f"Run failed: {escape(_cut(run.error or 'unknown error', MAX_ERROR_CHARS))}"]
    if run.approval_requests:
        count = len(run.approval_requests)
        lines.append(
            f"_{count} action{'s' if count > 1 else ''} awaiting human approval (not done yet)._"
        )
    lines.append(f"_Run `{run.id}`_")
    return "\n".join(lines)


def _arguments(approval: Approval) -> str:
    text = json.dumps(approval.arguments, ensure_ascii=False, indent=2)
    return "```" + escape(_cut(text, MAX_ARGUMENTS_CHARS)) + "```"


def _header(approval: Approval) -> str:
    parts = [f"run `{approval.run_id}`" if approval.run_id else "no run"]
    if approval.tenant_id:
        parts.append(f"tenant `{approval.tenant_id}`")
    parts.append(f"expires {approval.expires_at:%Y-%m-%d %H:%M} UTC")
    return (
        f"*Approval needed:* `{approval.tool}` ({approval.access.value}) requested by agent "
        f"*{escape(approval.agent)}*\n" + " · ".join(parts)
    )


def approval_request(approval: Approval) -> tuple[str, list[dict[str, Any]]]:
    """Text and blocks of the message that asks for a decision."""
    text = f"Approval needed: {approval.tool} requested by {approval.agent}"
    blocks: list[dict[str, Any]] = [
        {"type": "section", "text": {"type": "mrkdwn", "text": _header(approval)}},
        {"type": "section", "text": {"type": "mrkdwn", "text": _arguments(approval)}},
        {
            "type": "actions",
            "block_id": "koreai_approval",
            "elements": [
                {
                    "type": "button",
                    "action_id": APPROVE_ACTION,
                    "text": {"type": "plain_text", "text": "Approve"},
                    "style": "primary",
                    "value": approval.id,
                },
                {
                    "type": "button",
                    "action_id": REJECT_ACTION,
                    "text": {"type": "plain_text", "text": "Reject"},
                    "style": "danger",
                    "value": approval.id,
                },
            ],
        },
    ]
    return text, blocks


def _decider(approval: Approval) -> str:
    who = approval.decided_by or ""
    if who.startswith("slack:"):
        return f"<@{who.removeprefix('slack:')}>"
    return "the API" if who == "api" else (escape(who) or "someone")


def approval_outcome(approval: Approval) -> str:
    status = approval.status
    if status is ApprovalStatus.EXECUTED:
        return f":white_check_mark: Approved by {_decider(approval)} and executed."
    if status is ApprovalStatus.FAILED:
        error = escape(_cut(approval.error or "unknown error", MAX_ERROR_CHARS))
        return f":warning: Approved by {_decider(approval)}, but the call failed: {error}"
    if status is ApprovalStatus.REJECTED:
        reason = f" Reason: {escape(_cut(approval.reason, 300))}" if approval.reason else ""
        return f":no_entry_sign: Rejected by {_decider(approval)}.{reason}"
    if status is ApprovalStatus.EXPIRED:
        return ":hourglass: Expired without a decision. Nothing was done."
    if status is ApprovalStatus.APPROVED:
        return f":hourglass_flowing_sand: Approved by {_decider(approval)}; running."
    return "Pending."


def approval_decided(approval: Approval) -> tuple[str, list[dict[str, Any]]]:
    """Text and blocks that replace the request once it is decided (no buttons)."""
    outcome = approval_outcome(approval)
    text = f"{approval.tool}: {approval.status.value}"
    blocks: list[dict[str, Any]] = [
        {"type": "section", "text": {"type": "mrkdwn", "text": _header(approval)}},
        {"type": "section", "text": {"type": "mrkdwn", "text": _arguments(approval)}},
        {"type": "context", "elements": [{"type": "mrkdwn", "text": outcome}]},
    ]
    return text, blocks
