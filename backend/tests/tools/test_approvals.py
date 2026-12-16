"""Approval requests: approve runs the stored call once, reject, expiry, tenants, restarts."""

import asyncio

import pytest

from app.core.db import SQLiteDatabase
from app.tools import (
    ApprovalConflictError,
    ApprovalNotFoundError,
    ApprovalService,
    ApprovalStatus,
    InMemoryApprovalStore,
    SQLiteApprovalStore,
    ToolAccess,
    ToolCallStatus,
    ToolError,
)

from .conftest import Clock, EchoTool, RecordingNotifier, call, context, make_executor


@pytest.fixture(params=["memory", "sqlite"])
def store(request, tmp_path):
    if request.param == "memory":
        yield InMemoryApprovalStore()
    else:
        db = SQLiteDatabase(tmp_path / "approvals.db")
        yield SQLiteApprovalStore(db)
        db.close()


def setup(store, *, behaviour=None, notifier=None, clock=None):
    clock = clock or Clock()
    service = ApprovalService(store, ttl_seconds=600, clock=clock, notifier=notifier)
    tool = EchoTool("demo.send", access=ToolAccess.WRITE, behaviour=behaviour)
    executor = make_executor([tool], {"analyst": ["demo.send"]}, approvals=service)
    return service, executor, tool, clock


def request(executor, text="hello", tenant_id="acme"):
    record = asyncio.run(executor.call(call("demo__send", text=text), context(tenant_id=tenant_id)))
    assert record.status is ToolCallStatus.PENDING_APPROVAL
    return record.approval_id


def test_approve_runs_the_stored_call_and_records_the_outcome(store):
    service, executor, tool, _ = setup(store)
    approval_id = request(executor)

    approval = asyncio.run(service.approve(approval_id, decided_by="api", tenant_id="acme"))

    assert tool.calls == [{"text": "hello"}]
    assert approval.status is ApprovalStatus.EXECUTED
    assert approval.decided_by == "api" and approval.decided_at and approval.finished_at
    assert '"echo"' in approval.result
    assert service.get(approval_id, tenant_id="acme").status is ApprovalStatus.EXECUTED


def test_a_failing_call_ends_failed_with_the_error(store):
    async def refuse(arguments):
        raise ToolError("HTTP 403 from slack")

    service, executor, _, _ = setup(store, behaviour=refuse)
    approval_id = request(executor)

    approval = asyncio.run(service.approve(approval_id, decided_by="api", tenant_id="acme"))

    assert approval.status is ApprovalStatus.FAILED and approval.error == "HTTP 403 from slack"


def test_reject_runs_nothing(store):
    service, executor, tool, _ = setup(store)
    approval_id = request(executor)

    approval = asyncio.run(
        service.reject(approval_id, decided_by="slack:U1", reason="wrong channel", tenant_id="acme")
    )

    assert approval.status is ApprovalStatus.REJECTED and approval.reason == "wrong channel"
    assert tool.calls == []
    with pytest.raises(ApprovalConflictError, match="rejected, not pending"):
        asyncio.run(service.approve(approval_id, decided_by="api", tenant_id="acme"))


def test_the_tool_runs_once_when_two_people_approve_at_the_same_time(store):
    async def slow(arguments):
        await asyncio.sleep(0.01)
        return "sent"

    service, executor, tool, _ = setup(store, behaviour=slow)
    approval_id = request(executor)

    async def both():
        return await asyncio.gather(
            service.approve(approval_id, decided_by="api", tenant_id="acme"),
            service.approve(approval_id, decided_by="slack:U1", any_tenant=True),
            return_exceptions=True,
        )

    results = asyncio.run(both())

    assert len(tool.calls) == 1
    assert sum(isinstance(r, ApprovalConflictError) for r in results) == 1


def test_requests_expire_without_a_decision(store):
    service, executor, tool, clock = setup(store)
    approval_id = request(executor)
    clock.advance(601)

    assert [a.status for a in service.list(tenant_id="acme")] == [ApprovalStatus.EXPIRED]
    with pytest.raises(ApprovalConflictError, match="expired"):
        asyncio.run(service.approve(approval_id, decided_by="api", tenant_id="acme"))
    assert tool.calls == []


def test_approvals_belong_to_the_tenant_of_the_run(store):
    service, executor, _, _ = setup(store)
    approval_id = request(executor, tenant_id="acme")

    for tenant in ("globex", None):
        with pytest.raises(ApprovalNotFoundError):
            service.get(approval_id, tenant_id=tenant)
        with pytest.raises(ApprovalNotFoundError):
            asyncio.run(service.approve(approval_id, decided_by="api", tenant_id=tenant))
        assert service.list(tenant_id=tenant) == []
    assert service.get(approval_id, any_tenant=True).id == approval_id


def test_list_filters_by_status_and_run(store):
    service, executor, _, _ = setup(store)
    first, second = request(executor, "a"), request(executor, "b")
    asyncio.run(service.reject(first, decided_by="api", tenant_id="acme"))

    pending = service.list(tenant_id="acme", status=ApprovalStatus.PENDING)
    assert [a.id for a in pending] == [second]
    assert {a.id for a in service.list(tenant_id="acme", run_id="run-1")} == {first, second}
    assert service.list(tenant_id="acme", run_id="other") == []


def test_approval_rechecks_permissions_and_arguments(store):
    service, executor, tool, _ = setup(store)
    approval_id = request(executor)
    executor.permissions._grants["analyst"] = []  # the operator removed the grant

    approval = asyncio.run(service.approve(approval_id, decided_by="api", tenant_id="acme"))

    assert approval.status is ApprovalStatus.FAILED
    assert "may no longer use the tool" in approval.error
    assert tool.calls == []


def test_notifier_is_told_of_requests_and_decisions_and_its_failures_are_ignored(store):
    notifier = RecordingNotifier()
    service, executor, _, _ = setup(store, notifier=notifier)
    approval_id = request(executor)

    assert notifier.created_ids == [approval_id]
    assert service.get(approval_id, tenant_id="acme").notification == {"channel": "C1", "ts": "1.2"}
    decided = asyncio.run(service.approve(approval_id, decided_by="api", tenant_id="acme"))
    assert notifier.decisions[0].status is ApprovalStatus.EXECUTED
    assert decided.notification == {"channel": "C1", "ts": "1.2"}

    broken = RecordingNotifier(fail=True)
    service2, executor2, tool2, _ = setup(InMemoryApprovalStore(), notifier=broken)
    approval_id2 = request(executor2)
    asyncio.run(service2.approve(approval_id2, decided_by="api", tenant_id="acme"))
    assert tool2.calls == [{"text": "hello"}]


def test_calls_interrupted_by_a_restart_are_marked_failed(store):
    service, executor, _, _ = setup(store)
    approval_id = request(executor)
    pending = store.get(approval_id)
    running = pending.model_copy(update={"status": ApprovalStatus.APPROVED})
    assert store.replace_if(running, ApprovalStatus.PENDING)

    assert service.recover() == 1

    approval = service.get(approval_id, tenant_id="acme")
    assert approval.status is ApprovalStatus.FAILED
    assert "may or may not have happened" in approval.error


def test_sqlite_approvals_survive_a_restart(tmp_path):
    path = tmp_path / "koreai.db"
    db = SQLiteDatabase(path)
    service, executor, _, _ = setup(SQLiteApprovalStore(db))
    approval_id = request(executor)
    db.close()

    db = SQLiteDatabase(path)
    reopened = ApprovalService(SQLiteApprovalStore(db), ttl_seconds=600, clock=Clock())
    approval = reopened.get(approval_id, tenant_id="acme")
    assert approval.status is ApprovalStatus.PENDING
    assert approval.arguments == {"text": "hello"}
    db.close()


def test_approve_needs_a_bound_runner():
    service = ApprovalService(InMemoryApprovalStore())
    with pytest.raises(RuntimeError, match="no runner"):
        asyncio.run(service.approve("x", decided_by="api"))
