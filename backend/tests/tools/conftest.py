"""Helpers for tool tests. No test makes a network call."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from app.agents import GuardianAgent, GuardianPolicy
from app.core.llm import ToolCall
from app.tools import (
    ApprovalPolicy,
    ApprovalService,
    InMemoryApprovalStore,
    Tool,
    ToolAccess,
    ToolContext,
    ToolExecutor,
    ToolLimits,
    ToolPermissions,
    ToolRegistry,
)

SCHEMA = {
    "type": "object",
    "properties": {"text": {"type": "string", "maxLength": 100}},
    "required": ["text"],
    "additionalProperties": False,
}


class EchoTool(Tool):
    """A tool that records its calls and echoes its arguments (or runs ``behaviour``)."""

    def __init__(
        self,
        name: str = "demo.echo",
        access: ToolAccess = ToolAccess.READ,
        behaviour: Callable[[dict[str, Any]], Awaitable[Any]] | None = None,
        schema: dict[str, Any] | None = None,
        description: str = "Echo the text back.",
    ):
        self.name = name
        self.access = access
        self.description = description
        self.input_schema = schema or SCHEMA
        self.behaviour = behaviour
        self.calls: list[dict[str, Any]] = []

    async def invoke(self, arguments: dict[str, Any]) -> Any:
        self.calls.append(arguments)
        if self.behaviour is not None:
            return await self.behaviour(arguments)
        return {"echo": arguments}


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


class RecordingNotifier:
    def __init__(self, fail: bool = False):
        self.created_ids: list[str] = []
        self.decisions: list[Any] = []
        self.fail = fail

    async def created(self, approval):
        if self.fail:
            raise RuntimeError("slack down")
        self.created_ids.append(approval.id)
        return {"channel": "C1", "ts": "1.2"}

    async def decided(self, approval):
        if self.fail:
            raise RuntimeError("slack down")
        self.decisions.append(approval)


def guardian() -> GuardianAgent:
    return GuardianAgent(GuardianPolicy(blocked_patterns=["forbidden"]))


def make_executor(
    tools: list[Tool],
    grants: dict[str, list[str]],
    *,
    overrides: dict[str, bool] | None = None,
    limits: ToolLimits | None = None,
    approvals: ApprovalService | None = None,
    with_approvals: bool = True,
    clock: Clock | None = None,
    notifier=None,
) -> ToolExecutor:
    if approvals is None and with_approvals:
        approvals = ApprovalService(
            InMemoryApprovalStore(), ttl_seconds=3600, clock=clock or Clock(), notifier=notifier
        )
    return ToolExecutor(
        ToolRegistry(tools),
        ToolPermissions(grants),
        ApprovalPolicy(overrides),
        limits=limits,
        guard=guardian(),
        approvals=approvals,
    )


def context(agent: str = "analyst", **values) -> ToolContext:
    return ToolContext(agent=agent, run_id="run-1", task_id="task-1", **values)


def call(name: str = "demo__echo", **arguments) -> ToolCall:
    return ToolCall(id="call-1", name=name, arguments=arguments)
