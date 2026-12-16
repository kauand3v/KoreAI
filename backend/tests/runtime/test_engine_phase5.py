"""Phase 5 in the orchestration engine: execution limits, traces, audit and metrics.
Agents are fakes and the LLM is scripted: nothing calls a model."""

import asyncio
import json

from app.agents import AgentRegistry, GuardianAgent, GuardianPolicy, ReviewerAgent
from app.core.db import SQLiteDatabase
from app.core.llm import ChatResponse, ModelRouter, ProviderRegistry, Usage
from app.core.llm.base import LLMProvider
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
from app.security import AuditLog, AuditOutcome, InMemoryAuditStore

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


def orchestrator(agents, planner_replies=(), review_replies=(APPROVED,), store=None, **settings):
    audit = AuditLog(InMemoryAuditStore())
    metrics = Metrics()
    orch = Orchestrator(
        AgentRegistry(agents),
        Planner(ScriptedClient(list(planner_replies))),
        reviewer=ReviewerAgent(ScriptedClient(list(review_replies))),
        guardian=GuardianAgent(GuardianPolicy(blocked_patterns=["forbidden"])),
        settings=OrchestrationSettings(**settings),
        store=store,
        audit=audit,
        metrics=metrics,
    )
    return orch, audit, metrics


def events(audit, tenant=None):
    return [(e.action, e.outcome) for e in audit.list(tenant_id=tenant)]


def test_a_run_past_its_time_limit_fails_and_stops_its_tasks():
    slow = FakeAgent("analyst", sleeping(10))
    orch, audit, metrics = orchestrator([slow], run_timeout_seconds=0.05)

    run = asyncio.run(orch.run("o", agent="analyst", tenant_id="acme"))

    assert run.status is RunStatus.FAILED
    assert run.error == "timed out after 0.05s (RUN_TIMEOUT_SECONDS)"
    assert run.tasks[0].status is TaskStatus.FAILED
    assert ("run.limit_exceeded", AuditOutcome.FAILURE) in events(audit, "acme")
    limit = metrics.registry.get_sample_value(
        "koreai_execution_limits_hit_total", {"limit": "run_timeout"}
    )
    assert limit == 1
    root = next(s for s in run.trace if s.name == "run")
    assert root.status == "error" and "RUN_TIMEOUT_SECONDS" in root.error


def test_a_task_timeout_is_not_mistaken_for_the_run_timeout():
    orch, _, _ = orchestrator(
        [FakeAgent("analyst", sleeping(10))], task_timeout_seconds=0.02, run_timeout_seconds=5
    )
    run = asyncio.run(orch.run("o", agent="analyst"))
    assert run.status is RunStatus.FAILED
    assert "task-1 failed: timed out after 0.02s" in run.error


def test_the_token_budget_stops_a_run_after_planning():
    analyst = FakeAgent("analyst")
    # The scripted planner reports 15 tokens per call.
    orch, audit, _ = orchestrator(
        [analyst], planner_replies=[plan_json(("t1", "analyst", []))], run_max_tokens=10
    )
    run = asyncio.run(orch.run("o"))

    assert run.status is RunStatus.FAILED
    assert run.error == "token budget exceeded: used 15 of 10 tokens (RUN_MAX_TOKENS)"
    assert analyst.tasks == []
    assert ("run.limit_exceeded", AuditOutcome.FAILURE) in events(audit)


def test_the_token_budget_skips_the_tasks_that_have_not_started():
    analyst, creative = FakeAgent("analyst"), FakeAgent("creative")
    orch, _, _ = orchestrator(
        [analyst, creative],
        planner_replies=[plan_json(("t1", "analyst", []), ("t2", "creative", ["t1"]))],
        run_max_tokens=17,  # planning 15 + t1 3 = 18
    )
    run = asyncio.run(orch.run("o"))

    assert run.status is RunStatus.FAILED
    assert run.error.startswith("token budget exceeded: used 18 of 17")
    assert run.task("t1").status is TaskStatus.SUCCEEDED
    assert run.task("t2").status is TaskStatus.SKIPPED
    assert "RUN_MAX_TOKENS" in run.task("t2").error
    assert creative.tasks == [] and run.output is None


def test_the_token_budget_keeps_the_result_but_skips_the_review():
    orch, _, _ = orchestrator([FakeAgent("analyst")], review_replies=(), run_max_tokens=3)
    run = asyncio.run(orch.run("o", agent="analyst"))

    assert run.status is RunStatus.FAILED and run.error.startswith("token budget exceeded")
    assert run.output == "analyst done" and run.review is None


def test_runs_record_who_started_them_and_are_audited():
    orch, audit, metrics = orchestrator([FakeAgent("analyst")])
    run = asyncio.run(orch.run("o", agent="analyst", tenant_id="acme", actor="key:abc"))
    blocked = orch.create_run("a forbidden thing", tenant_id="acme", actor="key:abc")

    assert run.created_by == "key:abc" and blocked.status is RunStatus.FAILED
    created = audit.list(tenant_id="acme", action="run.created")
    assert [(e.target_id, e.outcome, e.actor) for e in created] == [
        (blocked.id, AuditOutcome.FAILURE, "key:abc"),
        (run.id, AuditOutcome.SUCCESS, "key:abc"),
    ]
    assert created[0].details["blocked_by_guardian"] is True
    value = metrics.registry.get_sample_value
    assert value("koreai_runs_total", {"status": "completed"}) == 1
    assert value("koreai_runs_total", {"status": "failed"}) == 1
    assert value("koreai_guardian_blocks_total", {"target": "objective"}) == 1
    assert value("koreai_tasks_total", {"agent": "analyst", "status": "succeeded"}) == 1
    assert value("koreai_runs_active") == 0
    assert value("koreai_run_tokens_total", {"type": "prompt"}) > 0


def test_a_run_records_its_trace():
    orch, _, _ = orchestrator(
        [FakeAgent("analyst"), FakeAgent("creative")],
        planner_replies=[plan_json(("t1", "analyst", []), ("t2", "creative", ["t1"]))],
    )
    run = asyncio.run(orch.run("o"))

    names = [s.name for s in run.trace]
    assert names == ["run", "plan", "task", "task", "review"]
    root = run.trace[0]
    assert all(s.parent_id == root.span_id for s in run.trace[1:])
    assert root.attributes["status"] == "completed"
    plan = run.trace[1]
    assert plan.attributes == {
        "mode": "planned",
        "tasks": 2,
        "prompt_tokens": 10,
        "completion_tokens": 5,
    }
    task = run.trace[2]
    assert task.attributes["task_id"] == "t1" and task.attributes["status"] == "succeeded"
    assert run.trace[4].attributes["approved"] is True
    assert len({run.trace_id, *(s.span_id for s in run.trace)}) == 6


class QueueProvider(LLMProvider):
    name = "mock"

    def __init__(self, replies):
        self.replies = list(replies)

    async def chat(self, request, model):
        return ChatResponse(
            content=self.replies.pop(0),
            provider="mock",
            model=model,
            usage=Usage(prompt_tokens=4, completion_tokens=2),
        )


def test_llm_calls_are_traced_under_their_task():
    router = ModelRouter(ProviderRegistry([QueueProvider(["analysis", APPROVED])]), "mock/m1")
    orch = build_orchestrator(router)
    run = asyncio.run(orch.run("Analyse Q2", agent="analyst"))

    assert run.status is RunStatus.COMPLETED
    task = next(s for s in run.trace if s.name == "task")
    review = next(s for s in run.trace if s.name == "review")
    llm = [s for s in run.trace if s.name == "llm.chat"]
    assert [s.parent_id for s in llm] == [task.span_id, review.span_id]
    assert llm[0].attributes["model"] == "m1" and llm[0].attributes["prompt_tokens"] == 4


def test_the_trace_is_kept_with_the_run_in_task_memory(tmp_path):
    db = SQLiteDatabase(tmp_path / "k.db")
    orch, _, _ = orchestrator([FakeAgent("analyst")], store=SQLiteRunStore(db))
    run = asyncio.run(orch.run("o", agent="analyst"))

    stored = SQLiteRunStore(db).get(run.id)
    assert stored.trace_id == run.trace_id
    assert [s.name for s in stored.trace] == ["run", "plan", "task", "review"]
    db.close()


def test_active_runs_are_counted_per_tenant():
    orch, _, _ = orchestrator([FakeAgent("analyst", sleeping(10))])

    async def scenario():
        for tenant in ("acme", "acme", "globex"):
            orch.submit("o", agent="analyst", tenant_id=tenant)
        counts = (orch.active_runs_for("acme"), orch.active_runs_for("globex"))
        await orch.aclose()
        return counts, orch.active_runs_for("acme")

    (counts, after) = asyncio.run(scenario())
    assert counts == (2, 1) and after == 0
