import asyncio
import json

import pytest

from app.agents import AgentRegistry, AgentTask, ReviewerAgent
from app.orchestration import (
    OrchestrationSettings,
    Orchestrator,
    Plan,
    Planner,
    RunStatus,
    TaskStatus,
    build_orchestrator,
)

from .conftest import FakeAgent, ScriptedClient, failing, sleeping

APPROVED = '{"approved": true, "summary": "ok", "issues": []}'


def plan_json(*tasks: tuple[str, str, list[str]]) -> str:
    return json.dumps(
        {
            "tasks": [
                {"id": i, "agent": a, "instruction": f"{i} instruction", "depends_on": d}
                for i, a, d in tasks
            ]
        }
    )


def orchestrator(
    agents,
    planner_replies=(),
    review_replies=(APPROVED,),
    **settings,
) -> Orchestrator:
    return Orchestrator(
        AgentRegistry(agents),
        Planner(ScriptedClient(list(planner_replies))),
        reviewer=ReviewerAgent(ScriptedClient(list(review_replies))),
        settings=OrchestrationSettings(**settings),
    )


def test_single_agent_execution_skips_the_planner():
    analyst = FakeAgent("analyst")
    orch = orchestrator([analyst])  # the planner has no replies: any call would fail

    run = asyncio.run(orch.run("  Analyse Q2  ", agent="analyst"))

    assert run.status is RunStatus.COMPLETED
    assert run.objective == "Analyse Q2"
    assert run.output == "analyst done"
    assert analyst.tasks[0].instruction == "Analyse Q2"
    assert run.review is not None and run.review.verdict.approved
    assert orch.store.get(run.id) is run


def test_single_agent_with_unknown_agent_fails_the_run():
    run = asyncio.run(orchestrator([FakeAgent("analyst")]).run("o", agent="hacker"))

    assert run.status is RunStatus.FAILED
    assert "unknown agent 'hacker'" in run.error


def test_empty_objective_is_rejected():
    with pytest.raises(ValueError):
        asyncio.run(orchestrator([FakeAgent("analyst")]).run("   "))


def test_multi_agent_plan_runs_in_dependency_order_with_parallelism():
    both_started = asyncio.Event()
    started: list[str] = []

    async def parallel(task: AgentTask) -> str:
        started.append(task.task_id)
        if len(started) == 2:
            both_started.set()
        # Each branch waits until the other one started: proves they overlap.
        await asyncio.wait_for(both_started.wait(), timeout=1)
        return f"{task.task_id} result"

    async def write(task: AgentTask) -> str:
        return "report from " + ", ".join(i.output for i in task.inputs)

    researcher = FakeAgent("researcher", parallel)
    analyst = FakeAgent("analyst", parallel)
    creative = FakeAgent("creative", write)
    orch = orchestrator(
        [researcher, analyst, creative],
        planner_replies=[
            plan_json(
                ("research", "researcher", []),
                ("analyse", "analyst", []),
                ("write", "creative", ["research", "analyse"]),
            )
        ],
    )

    run = asyncio.run(orch.run("Q2 report"))

    assert run.status is RunStatus.COMPLETED, run.error
    assert sorted(started) == ["analyse", "research"]
    assert run.output == "report from research result, analyse result"
    inputs = creative.tasks[0].inputs
    assert [(i.task_id, i.agent) for i in inputs] == [
        ("research", "researcher"),
        ("analyse", "analyst"),
    ]
    assert all(t.status is TaskStatus.SUCCEEDED for t in run.tasks)
    # planner 15 + reviewer 15 tokens from ScriptedClient, 3 per fake task
    assert run.usage.total_tokens == 15 + 15 + 3 * 3


def test_max_parallel_agents_bounds_concurrency():
    running = 0
    peak = 0

    async def track(task: AgentTask) -> str:
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        await asyncio.sleep(0.01)
        running -= 1
        return "x"

    orch = orchestrator(
        [FakeAgent("analyst", track)],
        planner_replies=[plan_json(*[(f"t{i}", "analyst", []) for i in range(4)])],
        max_parallel_agents=2,
    )

    run = asyncio.run(orch.run("o"))

    assert run.status is RunStatus.COMPLETED
    assert peak == 2


def test_failed_task_skips_dependents_and_fails_the_run():
    reviewer_client = ScriptedClient()
    orch = Orchestrator(
        AgentRegistry(
            [FakeAgent("researcher", failing), FakeAgent("analyst"), FakeAgent("creative")]
        ),
        Planner(
            ScriptedClient(
                [
                    plan_json(
                        ("research", "researcher", []),
                        ("side", "analyst", []),
                        ("write", "creative", ["research", "side"]),
                    )
                ]
            )
        ),
        reviewer=ReviewerAgent(reviewer_client),
    )

    run = asyncio.run(orch.run("o"))

    assert run.status is RunStatus.FAILED
    assert run.task("research").status is TaskStatus.FAILED
    assert "cannot do it" in run.task("research").error
    assert run.task("side").status is TaskStatus.SUCCEEDED
    assert run.task("write").status is TaskStatus.SKIPPED
    assert "research" in run.task("write").error
    assert run.output is None
    assert reviewer_client.requests == []  # nothing to review


def test_task_timeout():
    orch = orchestrator([FakeAgent("analyst", sleeping(1))], task_timeout_seconds=0.02)

    run = asyncio.run(orch.run("o", agent="analyst"))

    assert run.status is RunStatus.FAILED
    assert run.task("task-1").error == "timed out after 0.02s"


def test_unexpected_agent_crash_fails_the_task_not_the_process():
    async def crash(task: AgentTask) -> str:
        raise RuntimeError("bug")

    run = asyncio.run(orchestrator([FakeAgent("analyst", crash)]).run("o", agent="analyst"))

    assert run.status is RunStatus.FAILED
    assert run.task("task-1").error == "unexpected error: RuntimeError: bug"


def test_rejected_review_completes_with_the_verdict():
    rejected = '{"approved": false, "summary": "incomplete", "issues": ["no deadline"]}'
    orch = orchestrator([FakeAgent("analyst")], review_replies=[rejected])

    run = asyncio.run(orch.run("o", agent="analyst"))

    assert run.status is RunStatus.COMPLETED
    assert run.review.verdict.approved is False
    assert run.review.verdict.issues == ["no deadline"]


def test_review_failure_fails_the_run_and_keeps_the_output():
    orch = orchestrator([FakeAgent("analyst")], review_replies=["no verdict"])

    run = asyncio.run(orch.run("o", agent="analyst"))

    assert run.status is RunStatus.FAILED
    assert run.error.startswith("review failed")
    assert run.output == "analyst done"


def test_review_can_be_disabled():
    orch = orchestrator([FakeAgent("analyst")], review_replies=[], review_results=False)

    run = asyncio.run(orch.run("o", agent="analyst"))

    assert run.status is RunStatus.COMPLETED
    assert orch.reviewer is None and run.review is None


def test_several_final_tasks_are_combined():
    orch = orchestrator(
        [FakeAgent("analyst"), FakeAgent("creative")],
        planner_replies=[plan_json(("a", "analyst", []), ("c", "creative", []))],
    )

    run = asyncio.run(orch.run("o"))

    assert run.output == "## a (analyst)\n\nanalyst done\n\n## c (creative)\n\ncreative done"


def test_planning_failure_fails_the_run_and_records_usage():
    orch = orchestrator([FakeAgent("analyst")], planner_replies=["nope", "nope"])

    run = asyncio.run(orch.run("o"))

    assert run.status is RunStatus.FAILED
    assert run.error.startswith("planning failed")
    assert run.tasks == []
    assert run.planning_usage.total_tokens == 30


def test_end_to_end_with_built_in_agents_and_mocked_llm():
    """Planner, two specialists and the Reviewer on one mocked LLM client."""

    def answer(request) -> str:
        system = request.messages[0].content
        if system.startswith("You are the Planner"):
            return plan_json(
                ("analyse", "analyst", []),
                ("write", "creative", ["analyse"]),
            )
        if system.startswith("You are the Reviewer"):
            return APPROVED
        if "Your role: analyst" in system:
            return "Revenue grew 10%."
        if "Your role: creative" in system:
            assert "Revenue grew 10%." in request.messages[1].content
            return "Q2 summary: revenue grew 10%."
        raise AssertionError(system)

    client = ScriptedClient(handler=answer)
    orch = build_orchestrator(client)

    run = asyncio.run(orch.run("Summarise Q2"))

    assert run.status is RunStatus.COMPLETED, run.error
    assert run.output == "Q2 summary: revenue grew 10%."
    assert run.review.verdict.approved
    assert len(client.requests) == 4
    assert orch.agents.names() == ["analyst", "creative", "developer", "researcher"]


def test_concurrency_limit_is_shared_by_concurrent_runs():
    running = 0
    peak = 0

    async def track(task: AgentTask) -> str:
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        await asyncio.sleep(0.01)
        running -= 1
        return "x"

    orch = orchestrator([FakeAgent("analyst", track)], review_results=False, max_parallel_agents=2)

    async def main():
        return await asyncio.gather(*(orch.run(f"o{i}", agent="analyst") for i in range(4)))

    runs = asyncio.run(main())

    assert all(r.status is RunStatus.COMPLETED for r in runs)
    assert peak == 2


def test_concurrent_runs_keep_their_own_planning_usage():
    from app.core.llm import Usage

    class SlowPlanner(Planner):
        async def plan(self, objective, agents, *, max_tasks, history=()):
            await asyncio.sleep(0.01 if objective == "first" else 0)
            tokens = 100 if objective == "first" else 1
            return Plan.single("analyst", objective), Usage(prompt_tokens=tokens)

    orch = Orchestrator(
        AgentRegistry([FakeAgent("analyst")]),
        SlowPlanner(ScriptedClient()),
        settings=OrchestrationSettings(review_results=False),
    )

    async def main():
        return await asyncio.gather(orch.run("first"), orch.run("second"))

    first, second = asyncio.run(main())

    assert first.planning_usage.prompt_tokens == 100
    assert second.planning_usage.prompt_tokens == 1


def test_cancelled_run_is_marked_failed_in_the_store():
    started = asyncio.Event()

    async def hang(task: AgentTask) -> str:
        started.set()
        await asyncio.sleep(10)
        return "never"

    orch = orchestrator(
        [FakeAgent("analyst", hang), FakeAgent("creative")],
        planner_replies=[plan_json(("a", "analyst", []), ("c", "creative", ["a"]))],
    )

    async def main():
        job = asyncio.create_task(orch.run("o"))
        await started.wait()
        job.cancel()
        with pytest.raises(asyncio.CancelledError):
            await job

    asyncio.run(main())

    (run,) = orch.store.list()
    assert run.status is RunStatus.FAILED
    assert run.error == "cancelled"
    assert run.task("a").status is TaskStatus.FAILED
    assert run.task("c").status is TaskStatus.SKIPPED


def test_orchestrator_can_be_reused_across_event_loops():
    orch = orchestrator(
        [FakeAgent("analyst", sleeping(0.001, "x"))],
        review_results=False,
        max_parallel_agents=1,
        planner_replies=[plan_json(("a", "analyst", []), ("b", "analyst", []))] * 2,
    )

    first = asyncio.run(orch.run("o"))
    second = asyncio.run(orch.run("o"))

    assert first.status is RunStatus.COMPLETED
    assert second.status is RunStatus.COMPLETED, second.error


def test_cancellation_waits_for_every_worker_before_finalising():
    started = asyncio.Event()

    async def stubborn(task: AgentTask) -> str:
        started.set()
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            await asyncio.sleep(0.01)  # still finishing after the cancel
            raise
        return "never"

    async def hang(task: AgentTask) -> str:
        await asyncio.sleep(10)
        return "never"

    orch = orchestrator(
        [FakeAgent("analyst", stubborn), FakeAgent("creative", hang)],
        planner_replies=[plan_json(("a", "analyst", []), ("c", "creative", []))],
    )

    async def main():
        job = asyncio.create_task(orch.run("o"))
        await started.wait()
        job.cancel()
        with pytest.raises(asyncio.CancelledError):
            await job
        # Nothing is still running in the background.
        assert [t for t in asyncio.all_tasks() if t is not asyncio.current_task()] == []

    asyncio.run(main())

    (run,) = orch.store.list()
    assert run.status is RunStatus.FAILED and run.error == "cancelled"
    assert {t.status for t in run.tasks} == {TaskStatus.FAILED}


def test_unexpected_error_outside_tasks_fails_the_run_and_propagates():
    class BrokenReviewer(ReviewerAgent):
        async def review(self, objective, result, sources=()):
            raise RuntimeError("bug")

    orch = Orchestrator(
        AgentRegistry([FakeAgent("analyst")]),
        Planner(ScriptedClient()),
        reviewer=BrokenReviewer(ScriptedClient()),
    )

    with pytest.raises(RuntimeError):
        asyncio.run(orch.run("o", agent="analyst"))

    (run,) = orch.store.list()
    assert run.status is RunStatus.FAILED
    assert run.error == "internal error: RuntimeError"


def test_tokens_of_unusable_answers_are_counted():
    from app.agents import LLMAgent

    orch = Orchestrator(
        AgentRegistry([LLMAgent("analyst", "d", "S", ScriptedClient(["  "]))]),
        Planner(ScriptedClient()),
    )
    run = asyncio.run(orch.run("o", agent="analyst"))
    assert run.task("task-1").status is TaskStatus.FAILED
    assert run.usage.total_tokens == 15

    orch = orchestrator([FakeAgent("analyst")], review_replies=["no verdict"])
    run = asyncio.run(orch.run("o", agent="analyst"))
    assert run.status is RunStatus.FAILED
    assert run.usage.total_tokens == 3 + 15  # task + failed review
