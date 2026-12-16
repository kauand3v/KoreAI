"""Failure recovery and execution controls in the engine (Phase 5): task retries
after transient provider failures, cancelling runs and resuming them.
Agents are fakes and the LLM is scripted: nothing calls a model."""

import asyncio
import json
import logging

import pytest

from app.agents import (
    Agent,
    AgentError,
    AgentRegistry,
    AgentResult,
    AgentTask,
    GuardianAgent,
    GuardianPolicy,
    ReviewerAgent,
)
from app.core.db import SQLiteDatabase
from app.core.llm import (
    AllModelsFailedError,
    AuthenticationError,
    InvalidRequestError,
    ProviderUnavailableError,
    RateLimitError,
    Usage,
)
from app.knowledge import Citation
from app.memory import SQLiteRunStore
from app.observability.metrics import Metrics
from app.orchestration import (
    OrchestrationSettings,
    Orchestrator,
    Planner,
    RunStatus,
    TaskStatus,
    build_orchestrator,
)
from app.security import AuditLog, InMemoryAuditStore
from app.security.tenants import TenantAllowance, TenantPermissions
from app.tools import ToolCallRecord, ToolCallStatus

from .conftest import FakeAgent, ScriptedClient, sleeping

APPROVED = '{"approved": true, "summary": "ok", "issues": []}'


def plan_json(*tasks):
    return json.dumps(
        {
            "tasks": [
                {"id": i, "agent": a, "instruction": f"{i} instruction", "depends_on": d}
                for i, a, d in tasks
            ]
        }
    )


def orchestrator(agents, planner_replies=(), review_replies=None, store=None, **settings):
    settings.setdefault("task_retry_backoff_seconds", 0)
    settings.setdefault("review_results", review_replies is not None)
    audit = AuditLog(InMemoryAuditStore())
    metrics = Metrics()
    orch = Orchestrator(
        AgentRegistry(agents),
        Planner(ScriptedClient(list(planner_replies))),
        reviewer=ReviewerAgent(ScriptedClient(list(review_replies or ()))),
        guardian=GuardianAgent(GuardianPolicy(blocked_patterns=["forbidden"])),
        settings=OrchestrationSettings(**settings),
        store=store,
        audit=audit,
        metrics=metrics,
    )
    return orch, audit, metrics


def outage(*errors):
    """An agent error caused by every model of the chain failing with ``errors``."""
    errors = errors or (ProviderUnavailableError("mock", "HTTP 503"),)
    try:
        raise AllModelsFailedError([(f"mock/m{i}", e) for i, e in enumerate(errors)])
    except AllModelsFailedError as exc:
        error = AgentError("analyst", f"LLM call failed: {exc}", usage=Usage(prompt_tokens=4))
        error.__cause__ = exc
        return error


def failing_first(times, error_factory=outage, output="recovered"):
    """Behaviour that fails ``times`` times with ``error_factory()``, then answers."""
    calls = {"n": 0}

    async def behaviour(task: AgentTask) -> str:
        calls["n"] += 1
        if calls["n"] <= times:
            raise error_factory()
        return output

    return behaviour


def tool_call(status):
    return ToolCallRecord(tool="crm.update", arguments={}, status=status)


# --- task retries ---------------------------------------------------------------


def test_a_task_that_hit_a_provider_outage_is_retried_and_succeeds():
    analyst = FakeAgent("analyst", failing_first(1))
    orch, _, metrics = orchestrator([analyst])

    run = asyncio.run(orch.run("o", agent="analyst"))

    task = run.tasks[0]
    assert run.status is RunStatus.COMPLETED and run.output == "recovered"
    assert task.attempts == 2 and len(analyst.tasks) == 2
    assert len(task.retry_errors) == 1 and "HTTP 503" in task.retry_errors[0]
    # The failed attempt's tokens count: 4 prompt tokens, then 1 + 2 for the answer.
    assert task.usage == Usage(prompt_tokens=5, completion_tokens=2)
    assert metrics.registry.get_sample_value("koreai_task_retries_total", {"agent": "analyst"}) == 1
    task_span = next(s for s in run.trace if s.name == "task")
    assert task_span.attributes["attempts"] == 2 and task_span.status == "ok"


def test_rate_limits_are_retried_too():
    error = lambda: outage(RateLimitError("mock", "HTTP 429"))  # noqa: E731
    orch, _, _ = orchestrator([FakeAgent("analyst", failing_first(1, error))])
    run = asyncio.run(orch.run("o", agent="analyst"))
    assert run.status is RunStatus.COMPLETED and run.tasks[0].attempts == 2


@pytest.mark.parametrize(
    "error",
    [
        lambda: outage(InvalidRequestError("mock", "HTTP 400")),
        # One model was down but another rejected the credentials: needs a fix, not a retry.
        lambda: outage(
            ProviderUnavailableError("mock", "HTTP 503"), AuthenticationError("mock", "HTTP 401")
        ),
        lambda: AgentError("analyst", "LLM returned an empty answer"),
    ],
    ids=["invalid-request", "auth-in-chain", "unusable-answer"],
)
def test_other_failures_are_not_retried(error):
    analyst = FakeAgent("analyst", failing_first(1, error))
    orch, _, _ = orchestrator([analyst])

    run = asyncio.run(orch.run("o", agent="analyst"))

    assert run.status is RunStatus.FAILED
    assert run.tasks[0].attempts == 1 and run.tasks[0].retry_errors == []
    assert len(analyst.tasks) == 1


def test_a_timed_out_task_is_not_retried():
    analyst = FakeAgent("analyst", sleeping(10))
    orch, _, _ = orchestrator([analyst], task_timeout_seconds=0.02)
    run = asyncio.run(orch.run("o", agent="analyst"))
    assert run.tasks[0].attempts == 1 and "timed out" in run.tasks[0].error


def test_retries_stop_after_agent_task_retries():
    analyst = FakeAgent("analyst", failing_first(10))
    orch, _, _ = orchestrator([analyst], task_retries=2)

    run = asyncio.run(orch.run("o", agent="analyst"))

    task = run.tasks[0]
    assert run.status is RunStatus.FAILED
    assert task.attempts == 3 and len(task.retry_errors) == 2
    assert "HTTP 503" in task.error
    assert task.usage.prompt_tokens == 12  # the three failed attempts


def test_retries_can_be_turned_off():
    analyst = FakeAgent("analyst", failing_first(1))
    orch, _, _ = orchestrator([analyst], task_retries=0)
    run = asyncio.run(orch.run("o", agent="analyst"))
    assert run.status is RunStatus.FAILED and run.tasks[0].attempts == 1


@pytest.mark.parametrize(
    "status", [ToolCallStatus.EXECUTED, ToolCallStatus.FAILED, ToolCallStatus.PENDING_APPROVAL]
)
def test_a_task_that_already_used_a_tool_is_never_retried(status):
    async def acts_then_fails(task: AgentTask) -> str:
        task.tool_calls.append(tool_call(status))
        raise outage()

    analyst = FakeAgent("analyst", acts_then_fails)
    orch, _, _ = orchestrator([analyst])

    run = asyncio.run(orch.run("o", agent="analyst"))

    assert run.status is RunStatus.FAILED
    assert run.tasks[0].attempts == 1 and len(analyst.tasks) == 1
    assert [c.status for c in run.tasks[0].tool_calls] == [status]


def test_refused_tool_calls_do_not_prevent_a_retry_and_stay_recorded():
    calls = {"n": 0}

    async def refused_then_ok(task: AgentTask) -> str:
        calls["n"] += 1
        if calls["n"] == 1:
            task.tool_calls.append(tool_call(ToolCallStatus.DENIED))
            raise outage()
        return "done"

    orch, _, _ = orchestrator([FakeAgent("analyst", refused_then_ok)])
    run = asyncio.run(orch.run("o", agent="analyst"))

    assert run.status is RunStatus.COMPLETED and run.tasks[0].attempts == 2
    assert [c.status for c in run.tasks[0].tool_calls] == [ToolCallStatus.DENIED]


def test_no_retry_once_the_token_budget_is_used_up():
    # Planning is skipped (single agent); the failed attempt used 4 tokens.
    analyst = FakeAgent("analyst", failing_first(1))
    orch, _, _ = orchestrator([analyst], run_max_tokens=4)
    run = asyncio.run(orch.run("o", agent="analyst"))
    assert run.status is RunStatus.FAILED and run.tasks[0].attempts == 1


def test_the_wait_between_retries_doubles(caplog):
    analyst = FakeAgent("analyst", failing_first(2))
    orch, _, _ = orchestrator([analyst], task_retries=2, task_retry_backoff_seconds=0.01)

    with caplog.at_level(logging.WARNING, logger="app.orchestration.engine"):
        run = asyncio.run(orch.run("o", agent="analyst"))

    assert run.status is RunStatus.COMPLETED and run.tasks[0].attempts == 3
    delays = [r.getMessage().split("delay_s=")[1].split()[0] for r in caplog.records]
    assert delays == ["0.01", "0.02"]


def test_a_real_agent_retries_when_the_provider_is_down():
    client = ScriptedClient([ProviderUnavailableError("mock", "connection refused"), "answer"])
    orch = build_orchestrator(
        client,
        OrchestrationSettings(review_results=False, task_retry_backoff_seconds=0),
    )
    run = asyncio.run(orch.run("o", agent="analyst"))
    assert run.status is RunStatus.COMPLETED and run.output == "answer"
    assert run.tasks[0].attempts == 2


# --- cancel ---------------------------------------------------------------------


def test_cancelling_a_background_run_stops_it_and_audits_who_did():
    db = SQLiteDatabase(":memory:")
    store = SQLiteRunStore(db)
    finished = []

    async def on_finish(run):
        finished.append(run.status)

    orch, audit, metrics = orchestrator([FakeAgent("analyst", sleeping(10))], store=store)

    async def scenario():
        run = orch.submit("o", agent="analyst", tenant_id="acme", on_finish=on_finish)
        await asyncio.sleep(0.02)
        assert run.tasks[0].status is TaskStatus.RUNNING
        cancelled = await orch.cancel(run.id, actor="key:abc")
        await asyncio.sleep(0)
        return run, cancelled

    run, cancelled = asyncio.run(scenario())

    assert cancelled is run
    assert run.status is RunStatus.CANCELLED and run.error == "cancelled by key:abc"
    assert run.finished_at is not None
    assert run.tasks[0].status is TaskStatus.FAILED and run.tasks[0].error == run.error
    assert finished == [RunStatus.CANCELLED]
    assert orch.active_runs == 0
    events = audit.list(tenant_id="acme", action="run.cancelled")
    assert [(e.actor, e.target_id) for e in events] == [("key:abc", run.id)]
    assert metrics.registry.get_sample_value("koreai_runs_total", {"status": "cancelled"}) == 1
    root = next(s for s in run.trace if s.name == "run")
    assert root.status == "error" and root.error == "cancelled"
    stored = SQLiteRunStore(db).get(run.id)
    assert stored.status is RunStatus.CANCELLED and stored.error == "cancelled by key:abc"


def test_a_run_cancelled_before_it_started_is_still_recorded():
    orch, audit, _ = orchestrator([FakeAgent("analyst", sleeping(10))])

    async def scenario():
        run = orch.submit("o", agent="analyst")
        await orch.cancel(run.id, actor="key:abc")  # no await in between: not started yet
        return run

    run = asyncio.run(scenario())

    assert run.status is RunStatus.CANCELLED and run.error == "cancelled by key:abc"
    assert len(audit.list(tenant_id=None, action="run.cancelled")) == 1


def test_cancel_returns_none_for_runs_not_in_progress():
    orch, audit, _ = orchestrator([FakeAgent("analyst")])

    async def scenario():
        done = await orch.run("o", agent="analyst")
        return await orch.cancel(done.id, actor="a"), await orch.cancel("nope", actor="a")

    assert asyncio.run(scenario()) == (None, None)
    assert audit.list(tenant_id=None, action="run.cancelled") == []


def test_shutdown_still_fails_runs_instead_of_cancelling_them():
    orch, audit, _ = orchestrator([FakeAgent("analyst", sleeping(10))])

    async def scenario():
        run = orch.submit("o", agent="analyst")
        await asyncio.sleep(0.01)
        await orch.aclose()
        return run

    run = asyncio.run(scenario())
    assert run.status is RunStatus.FAILED and run.error == "cancelled"
    assert audit.list(tenant_id=None, action="run.cancelled") == []


# --- resume ---------------------------------------------------------------------


class CitingAgent(Agent):
    """Answers with fixed citations (labels as the agent was given them)."""

    def __init__(self, name, output, citations):
        self.name, self.description = name, "cites"
        self.output, self.citations = output, citations
        self.tasks = []

    async def run(self, task: AgentTask) -> AgentResult:
        self.tasks.append(task)
        return AgentResult(
            task_id=task.task_id,
            agent=self.name,
            output=self.output,
            usage=Usage(prompt_tokens=1),
            citations=self.citations,
        )


async def resume_and_wait(orch, source, **kwargs):
    """Resume ``source`` and wait until the new run finishes."""
    finished = asyncio.Event()

    async def on_finish(run):
        finished.set()

    run = orch.resume(source, on_finish=on_finish, **kwargs)
    await asyncio.wait_for(finished.wait(), timeout=2)
    return run


def citation(label, chunk):
    return Citation(
        label=label, document_id="d", filename="f.pdf", page=1, chunk_id=chunk, excerpt=chunk
    )


def two_step(creative_behaviour, **settings):
    analyst = FakeAgent("analyst")
    creative = FakeAgent("creative", creative_behaviour)
    plan = plan_json(("t1", "analyst", []), ("t2", "creative", ["t1"]))
    # One planner reply only: a resumed run must not plan again.
    orch, audit, metrics = orchestrator([analyst, creative], planner_replies=[plan], **settings)
    return orch, audit, analyst, creative


def test_resuming_a_failed_run_reuses_the_tasks_that_succeeded():
    calls = {"n": 0}

    async def fails_once(task):
        calls["n"] += 1
        if calls["n"] == 1:
            raise AgentError("creative", "cannot do it")
        return f"built on: {task.inputs[0].output}"

    orch, audit, analyst, creative = two_step(fails_once)

    async def scenario():
        first = await orch.run("o", tenant_id="acme", actor="key:a")
        resumed = await resume_and_wait(orch, first, actor="key:b")
        return first, resumed

    first, resumed = asyncio.run(scenario())

    assert first.status is RunStatus.FAILED
    assert resumed.status is RunStatus.COMPLETED and resumed.output == "built on: analyst done"
    assert resumed.resumed_from == first.id and resumed.id != first.id
    assert resumed.created_by == "key:b" and resumed.tenant_id == "acme"
    assert resumed.plan == first.plan
    t1, t2 = resumed.tasks
    assert t1.reused and t1.status is TaskStatus.SUCCEEDED and t1.output == "analyst done"
    assert t1.usage == Usage() and not t2.reused
    assert len(analyst.tasks) == 1 and len(creative.tasks) == 2
    # Only the re-run task's tokens count in the new run (no planning).
    assert resumed.usage == Usage(prompt_tokens=1, completion_tokens=2)
    event = audit.list(tenant_id="acme", action="run.resumed")[0]
    assert (event.actor, event.target_id) == ("key:b", resumed.id)
    assert event.details == {"resumed_from": first.id, "reused_tasks": "t1"}
    assert orch.store.get(first.id).status is RunStatus.FAILED  # the original is unchanged
    plan_span = next(s for s in resumed.trace if s.name == "plan")
    assert plan_span.attributes["mode"] == "resumed"


def test_a_cancelled_run_can_be_resumed():
    started = None

    async def hangs(task):
        started.set()
        await asyncio.sleep(10)
        return "never"

    orch, _, analyst, creative = two_step(hangs)

    async def scenario():
        nonlocal started
        started = asyncio.Event()
        first = orch.submit("o")
        await asyncio.wait_for(started.wait(), timeout=2)  # t2 is running
        await orch.cancel(first.id, actor="key:a")
        creative.behaviour = None  # answers at once from now on
        resumed = await resume_and_wait(orch, first, actor="key:a")
        return first, resumed

    first, resumed = asyncio.run(scenario())

    assert first.status is RunStatus.CANCELLED
    assert resumed.status is RunStatus.COMPLETED and resumed.output == "creative done"
    assert [t.reused for t in resumed.tasks] == [True, False]


def test_only_failed_or_cancelled_runs_with_a_plan_can_be_resumed():
    orch, _, _ = orchestrator([FakeAgent("analyst")], planner_replies=["not json", "not json"])

    async def scenario():
        completed = await orch.run("o", agent="analyst")
        unplanned = await orch.run("o")
        return completed, unplanned

    completed, unplanned = asyncio.run(scenario())

    assert not completed.resumable and not unplanned.resumable
    with pytest.raises(ValueError, match="only failed or cancelled runs"):
        orch.resume(completed)
    with pytest.raises(ValueError, match="before it had a plan"):
        orch.resume(unplanned)


def test_a_resumed_run_is_checked_by_the_guardian_again():
    orch, audit, _, creative = two_step(failing_first(1, lambda: AgentError("creative", "x")))
    first = asyncio.run(orch.run("publish the secret report", tenant_id="acme"))
    assert first.status is RunStatus.FAILED and first.resumable
    # The objective passed when it was first run; the policy blocks it now.
    orch.guardian = GuardianAgent(GuardianPolicy(blocked_patterns=["secret"]))

    resumed = orch.resume(first, actor="key:a")

    assert resumed.status is RunStatus.FAILED and resumed.error.startswith("blocked by guardian")
    assert resumed.resumed_from == first.id and resumed.tasks == []
    assert orch.active_runs == 0 and len(creative.tasks) == 1
    assert audit.list(tenant_id="acme", action="run.resumed") == []
    assert orch.store.get(resumed.id).resumed_from == first.id


def test_a_resumed_run_only_uses_agents_its_tenant_may_still_use():
    orch, _, _, creative = two_step(failing_first(1, lambda: AgentError("creative", "x")))

    async def scenario():
        first = await orch.run("o", tenant_id="acme")
        orch.tenant_permissions = TenantPermissions(
            tenants={"acme": TenantAllowance(agents=("analyst",))}
        )
        return await resume_and_wait(orch, first)

    resumed = asyncio.run(scenario())

    assert resumed.status is RunStatus.FAILED
    assert resumed.error == "planning failed: agent 'creative' is not available for this tenant"
    assert len(creative.tasks) == 1


def test_reused_citations_keep_their_labels():
    researcher = CitingAgent("researcher", "Deadline [S1].", [citation("S1", "deadline")])
    writer = CitingAgent("creative", "Deadline [S1], penalty [S2].", [citation("S2", "penalty")])
    writer_calls = {"n": 0}
    original_run = writer.run

    async def writer_fails_once(task):
        writer_calls["n"] += 1
        if writer_calls["n"] == 1:
            raise AgentError("creative", "cannot do it")
        return await original_run(task)

    writer.run = writer_fails_once
    plan = plan_json(("t1", "researcher", []), ("t2", "creative", ["t1"]))
    orch, _, _ = orchestrator([researcher, writer], planner_replies=[plan])

    async def scenario():
        first = await orch.run("o")
        return await resume_and_wait(orch, first)

    resumed = asyncio.run(scenario())

    assert resumed.status is RunStatus.COMPLETED
    assert resumed.output == "Deadline [S1], penalty [S2]."
    assert [(c.label, c.chunk_id) for c in resumed.citations] == [
        ("S1", "deadline"),
        ("S2", "penalty"),
    ]
