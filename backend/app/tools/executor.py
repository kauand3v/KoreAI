"""The execution boundary every tool call goes through.

For each call an agent makes, :class:`ToolExecutor`, in this order:

1. resolves the tool among the tools **granted to that agent** (anything
   else, including a registered tool the agent was not granted, is denied);
2. checks the arguments are a JSON object that matches the tool's schema;
3. asks the Guardian to check the arguments (credentials, blocked patterns),
   so an agent cannot send a secret it saw to an external system;
4. if the approval policy says so, stores an approval request and returns
   ``pending_approval`` without running anything;
5. otherwise runs the tool within ``TOOL_TIMEOUT_SECONDS``;
6. asks the Guardian to check the result before the model sees it, and caps
   it at ``TOOL_MAX_RESULT_CHARS``.

Every outcome is a :class:`~app.tools.base.ToolCallRecord`; nothing raises
to the agent except cancellation. Calls are logged with tool, agent, run,
status and latency, never with arguments or results.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any, Protocol

from pydantic import BaseModel, Field

from app.core.llm import ToolCall, ToolDefinition

from .approvals import Approval, ApprovalService
from .base import (
    Tool,
    ToolCallRecord,
    ToolCallStatus,
    ToolContext,
    ToolError,
    model_name,
)
from .registry import ApprovalPolicy, ToolPermissions, ToolRegistry
from .schema import argument_errors

logger = logging.getLogger(__name__)

_DESCRIPTION_FOR_PLANNER = 120


class ToolLimits(BaseModel):
    """Execution limits for tools.

    - ``TOOL_TIMEOUT_SECONDS``: time limit for one tool call.
    - ``TOOL_MAX_CALLS_PER_TASK``: most tool calls one agent task may make.
    - ``TOOL_MAX_RESULT_CHARS``: longest tool result given to the model.
    """

    timeout_seconds: float = Field(default=30.0, gt=0)
    max_calls_per_task: int = Field(default=5, ge=1, le=50)
    max_result_chars: int = Field(default=8_000, ge=200)

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> ToolLimits:
        env = os.environ if env is None else env
        keys = {
            "timeout_seconds": "TOOL_TIMEOUT_SECONDS",
            "max_calls_per_task": "TOOL_MAX_CALLS_PER_TASK",
            "max_result_chars": "TOOL_MAX_RESULT_CHARS",
        }
        values = {
            field: value for field, key in keys.items() if (value := env.get(key, "").strip())
        }
        return cls.model_validate(values)


class Finding(Protocol):
    detail: str


class ToolGuard(Protocol):
    """What the executor needs from the Guardian (:class:`app.agents.GuardianAgent`)."""

    def check_tool_data(
        self, text: str, *, target: str, task_id: str | None = None
    ) -> list[Finding]: ...


def _now() -> datetime:
    return datetime.now(UTC)


class ToolExecutor:
    def __init__(
        self,
        registry: ToolRegistry,
        permissions: ToolPermissions,
        policy: ApprovalPolicy | None = None,
        *,
        limits: ToolLimits | None = None,
        guard: ToolGuard | None = None,
        approvals: ApprovalService | None = None,
    ):
        permissions.validate(registry)
        policy = policy or ApprovalPolicy()
        policy.validate(registry)
        self.registry = registry
        self.permissions = permissions
        self.policy = policy
        self.limits = limits or ToolLimits()
        self.guard = guard
        self.approvals = approvals
        if approvals is not None:
            approvals.bind(self.run_approved)

    def toolbox(self, agent: str) -> AgentToolbox | None:
        """The tools granted to ``agent``, or ``None`` when it has none."""
        tools = self.permissions.tools_for(agent, self.registry)
        return AgentToolbox(self, agent, tools) if tools else None

    def check_agents(self, agents: list[str]) -> None:
        """Fail on grants to agents that do not exist or cannot use tools."""
        for agent in self.permissions.agents():
            if agent not in agents:
                raise ValueError(
                    f"tool permissions name agent {agent!r}, which cannot use tools "
                    f"(agents with tools: {', '.join(sorted(agents))})"
                )

    async def call(self, call: ToolCall, context: ToolContext) -> ToolCallRecord:
        """Run (or hold for approval) one tool call made by ``context.agent``."""
        started = time.perf_counter()
        tool = self.registry.by_model_name(call.name) or (
            self.registry.get(call.name) if call.name in self.registry else None
        )
        if tool is None or not self.permissions.allowed(context.agent, tool.name):
            record = _denied(call.name, f"tool {call.name!r} is not available to this agent")
        elif call.invalid_arguments is not None:
            record = _denied(tool.name, "arguments are not a JSON object")
        else:
            record = self._precheck(tool, call.arguments, context)
            if record is None:
                if self.policy.requires_approval(tool):
                    record = await self._hold(tool, call.arguments, context)
                else:
                    record = await self._invoke(tool, call.arguments, context)
        self._log(record, context, started)
        return record

    async def run_approved(self, approval: Approval) -> ToolCallRecord:
        """Run a call a human approved, after checking it again."""
        started = time.perf_counter()
        context = ToolContext(
            agent=approval.agent,
            run_id=approval.run_id,
            task_id=approval.task_id,
            tenant_id=approval.tenant_id,
        )
        if approval.tool not in self.registry:
            record = _denied(approval.tool, "tool is no longer configured")
        else:
            tool = self.registry.get(approval.tool)
            if not self.permissions.allowed(approval.agent, tool.name):
                record = _denied(tool.name, f"agent {approval.agent!r} may no longer use the tool")
            else:
                record = self._precheck(tool, approval.arguments, context) or await self._invoke(
                    tool, approval.arguments, context
                )
        record.approval_id = approval.id
        self._log(record, context, started)
        return record

    def _precheck(
        self, tool: Tool, arguments: dict[str, Any], context: ToolContext
    ) -> ToolCallRecord | None:
        """A denial record if the arguments are invalid or blocked, else ``None``."""
        if problems := argument_errors(tool.input_schema, arguments):
            return _denied(tool.name, "invalid arguments: " + "; ".join(problems), arguments)
        if self.guard is not None:
            text = json.dumps(arguments, ensure_ascii=False)
            findings = self.guard.check_tool_data(
                text, target="tool_arguments", task_id=context.task_id
            )
            if findings:
                record = _denied(
                    tool.name, "blocked by guardian: " + "; ".join(f.detail for f in findings)
                )
                record.arguments_withheld = True
                return record
        return None

    async def _hold(
        self, tool: Tool, arguments: dict[str, Any], context: ToolContext
    ) -> ToolCallRecord:
        if self.approvals is None:
            return _denied(
                tool.name, "this tool needs human approval, but approvals are not configured"
            )
        approval = await self.approvals.request(tool, arguments, context)
        return ToolCallRecord(
            tool=tool.name,
            arguments=arguments,
            status=ToolCallStatus.PENDING_APPROVAL,
            approval_id=approval.id,
            finished_at=_now(),
        )

    async def _invoke(
        self, tool: Tool, arguments: dict[str, Any], context: ToolContext
    ) -> ToolCallRecord:
        record = ToolCallRecord(tool=tool.name, arguments=arguments, status=ToolCallStatus.FAILED)
        timeout = self.limits.timeout_seconds
        try:
            result = await asyncio.wait_for(tool.invoke(arguments), timeout=timeout)
        except TimeoutError:
            record.error = f"timed out after {timeout:g}s; the action may or may not have happened"
        except ToolError as exc:
            record.error = self._screen_error(str(exc), context)
        except Exception as exc:
            logger.exception("tool crashed tool=%s run_id=%s", tool.name, context.run_id)
            record.error = f"unexpected error: {type(exc).__name__}"
        else:
            record.status = ToolCallStatus.EXECUTED
            text = json.dumps(result, ensure_ascii=False, default=str)
            findings = (
                self.guard.check_tool_data(text, target="tool_result", task_id=context.task_id)
                if self.guard is not None
                else []
            )
            if findings:
                record.result_withheld = True
                record.error = "result withheld by guardian: " + "; ".join(
                    f.detail for f in findings
                )
            else:
                limit = self.limits.max_result_chars
                if len(text) > limit:
                    text = text[:limit] + f" ... [truncated: result had {len(text)} characters]"
                record.result = text
        record.finished_at = _now()
        return record

    def _screen_error(self, error: str, context: ToolContext) -> str:
        """Tool errors can quote the external system's response: check them too."""
        if self.guard is None:
            return error
        findings = self.guard.check_tool_data(error, target="tool_result", task_id=context.task_id)
        if findings:
            return "error withheld by guardian: " + "; ".join(f.detail for f in findings)
        return error

    def _log(self, record: ToolCallRecord, context: ToolContext, started: float) -> None:
        logger.info(
            "tool call tool=%s agent=%s run_id=%s task=%s status=%s latency_ms=%.0f",
            record.tool,
            context.agent,
            context.run_id,
            context.task_id,
            record.status,
            (time.perf_counter() - started) * 1000,
        )


def _denied(tool: str, error: str, arguments: dict[str, Any] | None = None) -> ToolCallRecord:
    return ToolCallRecord(
        tool=tool,
        arguments=arguments or {},
        status=ToolCallStatus.DENIED,
        error=error,
        finished_at=_now(),
    )


class AgentToolbox:
    """The tools granted to one agent, as handed to that agent."""

    def __init__(self, executor: ToolExecutor, agent: str, tools: list[Tool]):
        self.executor = executor
        self.agent = agent
        self.tools = tools

    @property
    def max_calls(self) -> int:
        return self.executor.limits.max_calls_per_task

    def definitions(self) -> list[ToolDefinition]:
        """Tool definitions for the model, with whether a call needs approval."""
        definitions = []
        for tool in self.tools:
            description = tool.description.strip()
            if self.executor.policy.requires_approval(tool):
                description += " (Needs human approval: the call is held, not run.)"
            definitions.append(
                ToolDefinition(
                    name=model_name(tool.name),
                    description=description,
                    parameters=tool.input_schema,
                )
            )
        return definitions

    def summary(self) -> str:
        """One line for the planner: which tools this agent can use."""
        parts = []
        for tool in self.tools:
            description = " ".join(tool.description.split())
            if len(description) > _DESCRIPTION_FOR_PLANNER:
                description = description[: _DESCRIPTION_FOR_PLANNER - 3] + "..."
            note = ", needs approval" if self.executor.policy.requires_approval(tool) else ""
            parts.append(f"{tool.name} ({tool.access.value}{note}: {description})")
        return "Tools: " + "; ".join(parts) + "."

    def resolve_name(self, name: str) -> str:
        """The tool name for a name the model used (``crm__find`` -> ``crm.find``)."""
        tool = self.executor.registry.by_model_name(name)
        return tool.name if tool is not None else name

    async def call(self, call: ToolCall, context: ToolContext) -> ToolCallRecord:
        return await self.executor.call(call, context.model_copy(update={"agent": self.agent}))
