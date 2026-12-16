"""Phase 5 at the tool boundary: tenant-owned tools, audit events and metrics."""

import asyncio

from app.security import AuditLog, AuditOutcome, InMemoryAuditStore
from app.tools import (
    ApprovalPolicy,
    ApprovalService,
    InMemoryApprovalStore,
    ToolAccess,
    ToolCallStatus,
    ToolExecutor,
    ToolPermissions,
    ToolRegistry,
)

from .conftest import Clock, EchoTool, call, context, guardian


class RecordingMetrics:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def tool_call(self, tool: str, status: str, seconds: float) -> None:
        assert seconds >= 0
        self.calls.append((tool, status))


def executor_with(tools, grants, *, audit=None, metrics=None, approvals=None) -> ToolExecutor:
    return ToolExecutor(
        ToolRegistry(tools),
        ToolPermissions(grants),
        ApprovalPolicy(),
        guard=guardian(),
        approvals=approvals,
        audit=audit,
        metrics=metrics,
    )


def owned_tool(name="acme.lookup", tenant="acme", access=ToolAccess.READ) -> EchoTool:
    tool = EchoTool(name, access=access)
    tool.tenant_id = tenant
    return tool


def test_a_tool_owned_by_a_tenant_serves_only_that_tenant():
    tool = owned_tool()
    executor = executor_with([tool], {"analyst": ["acme.lookup"]})

    own = asyncio.run(executor.call(call("acme__lookup", text="hi"), context(tenant_id="acme")))
    other = asyncio.run(executor.call(call("acme__lookup", text="hi"), context(tenant_id="globex")))
    none = asyncio.run(executor.call(call("acme__lookup", text="hi"), context()))

    assert own.status is ToolCallStatus.EXECUTED
    assert other.status is none.status is ToolCallStatus.DENIED
    assert "not available for this tenant" in other.error
    assert tool.calls == [{"text": "hi"}]


def test_the_model_only_sees_tools_of_the_runs_tenant():
    shared, owned = EchoTool(), owned_tool()
    executor = executor_with([shared, owned], {"analyst": ["demo.echo", "acme.lookup"]})
    toolbox = executor.toolbox("analyst")

    assert sorted(d.name for d in toolbox.definitions("acme")) == ["acme__lookup", "demo__echo"]
    assert [d.name for d in toolbox.definitions("globex")] == ["demo__echo"]
    assert [d.name for d in toolbox.definitions()] == ["demo__echo"]


def test_every_call_is_audited_and_counted():
    audit, metrics = AuditLog(InMemoryAuditStore()), RecordingMetrics()
    executor = executor_with([EchoTool()], {"analyst": ["demo.echo"]}, audit=audit, metrics=metrics)

    asyncio.run(executor.call(call(text="hi"), context(tenant_id="acme")))
    asyncio.run(executor.call(call("demo__missing", text="hi"), context(tenant_id="acme")))

    executed, denied = reversed(audit.list(tenant_id="acme", action="tool.called"))
    assert (executed.actor, executed.outcome, executed.target_id) == (
        "agent:analyst",
        AuditOutcome.SUCCESS,
        "demo.echo",
    )
    assert executed.details["run_id"] == "run-1" and executed.details["status"] == "executed"
    assert denied.outcome is AuditOutcome.DENIED
    assert metrics.calls == [("demo.echo", "executed"), (denied.target_id, "denied")]
    # Arguments and results never reach the audit log.
    assert "hi" not in str(executed.details)


def test_an_approved_call_is_audited_with_the_approver():
    audit = AuditLog(InMemoryAuditStore())
    approvals = ApprovalService(InMemoryApprovalStore(), ttl_seconds=600, clock=Clock())
    tool = EchoTool("demo.send", access=ToolAccess.WRITE)
    executor = executor_with([tool], {"analyst": ["demo.send"]}, audit=audit, approvals=approvals)

    held = asyncio.run(executor.call(call("demo__send", text="hi"), context(tenant_id="acme")))
    asyncio.run(approvals.approve(held.approval_id, decided_by="key:k1", tenant_id="acme"))

    events = audit.list(tenant_id="acme", action="tool.called")
    assert [(e.actor, e.details["status"]) for e in reversed(events)] == [
        ("agent:analyst", "pending_approval"),
        ("key:k1", "executed"),
    ]
    assert tool.calls == [{"text": "hi"}]


def test_metrics_failures_do_not_break_a_call():
    class Broken:
        def tool_call(self, *args):
            raise RuntimeError("registry gone")

    executor = executor_with([EchoTool()], {"analyst": ["demo.echo"]}, metrics=Broken())

    record = asyncio.run(executor.call(call(text="hi"), context()))

    assert record.status is ToolCallStatus.EXECUTED
