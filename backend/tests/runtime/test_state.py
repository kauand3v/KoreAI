import pytest

from app.agents import Review, ReviewVerdict
from app.core.llm import Usage
from app.orchestration import (
    InMemoryRunStore,
    InvalidTransitionError,
    Plan,
    Run,
    RunStatus,
    TaskState,
    TaskStatus,
)


def test_task_lifecycle_records_result_and_timing():
    task = TaskState(id="t", agent="analyst", instruction="x")
    assert task.latency_ms is None

    task.start()
    task.succeed("out", model="mock/m1", usage=Usage(prompt_tokens=3))

    assert task.status is TaskStatus.SUCCEEDED
    assert task.output == "out"
    assert task.latency_ms is not None and task.latency_ms >= 0


@pytest.mark.parametrize(
    ("steps", "bad"),
    [
        ([], "succeed"),  # pending -> succeeded skips running
        (["start"], "skip"),  # running tasks cannot be skipped
        (["start", "fail"], "start"),  # failed is final
        (["skip"], "start"),  # skipped is final
    ],
)
def test_task_rejects_invalid_transitions(steps, bad):
    task = TaskState(id="t", agent="a", instruction="x")
    calls = {
        "start": task.start,
        "fail": lambda: task.fail("e"),
        "skip": lambda: task.skip("r"),
        "succeed": lambda: task.succeed("o", model=None, usage=Usage()),
    }
    for step in steps:
        calls[step]()
    with pytest.raises(InvalidTransitionError):
        calls[bad]()


def test_run_lifecycle_and_usage_totals():
    run = Run(objective="o", planning_usage=Usage(prompt_tokens=1, completion_tokens=1))
    run.start(Plan.single("analyst", "o"))
    assert run.status is RunStatus.RUNNING
    assert [t.status for t in run.tasks] == [TaskStatus.PENDING]

    run.task("task-1").start()
    run.task("task-1").succeed(
        "out", model=None, usage=Usage(prompt_tokens=10, completion_tokens=5)
    )
    run.start_review()
    run.review = Review(verdict=ReviewVerdict(approved=True), usage=Usage(prompt_tokens=2))
    run.review_usage = run.review.usage
    run.complete("out")

    assert run.status is RunStatus.COMPLETED
    assert run.finished_at is not None
    assert (run.usage.prompt_tokens, run.usage.completion_tokens) == (13, 6)
    with pytest.raises(InvalidTransitionError):
        run.fail("too late")


def test_run_cannot_complete_before_running():
    with pytest.raises(InvalidTransitionError):
        Run(objective="o").complete("x")


def test_failed_run_can_keep_output():
    run = Run(objective="o")
    run.start(Plan.single("analyst", "o"))
    run.fail("review failed", output="draft")
    assert (run.status, run.error, run.output) == (RunStatus.FAILED, "review failed", "draft")


def test_store_lists_recent_first_and_evicts_oldest():
    store = InMemoryRunStore(max_runs=2)
    runs = [Run(objective=str(i)) for i in range(3)]
    for run in runs:
        store.save(run)

    assert store.get(runs[0].id) is None
    assert store.list() == [runs[2], runs[1]]
    store.save(runs[1])  # saving again makes it the most recent
    assert store.list() == [runs[1], runs[2]]
    with pytest.raises(ValueError):
        InMemoryRunStore(max_runs=0)


def test_abort_finishes_unfinished_work_and_ignores_finished_runs():
    run = Run(objective="o")
    run.start(
        Plan(
            tasks=[
                {"id": "a", "agent": "x", "instruction": "i"},
                {"id": "b", "agent": "x", "instruction": "i"},
            ]
        )
    )
    run.task("a").start()

    run.abort("cancelled")

    assert run.status is RunStatus.FAILED and run.error == "cancelled"
    assert run.task("a").status is TaskStatus.FAILED
    assert run.task("b").status is TaskStatus.SKIPPED
    run.abort("again")  # already finished: no change
    assert run.error == "cancelled"


def two_tasks() -> Plan:
    return Plan(
        tasks=[
            {"id": "a", "agent": "x", "instruction": "i"},
            {"id": "b", "agent": "y", "instruction": "j", "depends_on": ["a"]},
        ]
    )


def test_cancel_ends_the_run_and_its_unfinished_tasks():
    run = Run(objective="o")
    run.start(two_tasks())
    run.task("a").start()

    run.cancel("cancelled by key:k")

    assert run.status is RunStatus.CANCELLED and run.finished and run.finished_at
    assert run.error == "cancelled by key:k"
    assert run.task("a").status is TaskStatus.FAILED
    assert run.task("b").status is TaskStatus.SKIPPED
    with pytest.raises(InvalidTransitionError):
        run.cancel("twice")
    run.abort("ignored")  # finished: no change
    assert run.status is RunStatus.CANCELLED


def test_a_planning_run_can_be_cancelled_but_not_a_finished_one():
    planning = Run(objective="o")
    planning.cancel("stop")
    assert planning.status is RunStatus.CANCELLED

    done = Run(objective="o")
    done.start(Plan.single("x", "o"))
    done.complete("out")
    with pytest.raises(InvalidTransitionError):
        done.cancel("too late")


def test_resume_from_reuses_succeeded_tasks_and_resets_the_others():
    source = Run(objective="o")
    source.start(two_tasks())
    source.task("a").start()
    source.task("a").succeed("out-a", model="m", usage=Usage(prompt_tokens=7))
    source.task("b").start()
    source.cancel("stop")
    assert source.resumable

    run = Run(objective="o")
    run.resume_from(source)

    assert run.status is RunStatus.PLANNING and run.resumed_from == source.id
    a, b = run.tasks
    assert (a.status, a.output, a.model, a.reused) == (TaskStatus.SUCCEEDED, "out-a", "m", True)
    assert a.usage == Usage() and run.usage == Usage()
    assert (b.status, b.error, b.reused, b.depends_on) == (TaskStatus.PENDING, None, False, ["a"])
    assert source.task("a").usage == Usage(prompt_tokens=7)  # the source is untouched
    run.start_resumed()
    assert run.status is RunStatus.RUNNING and run.tasks == [a, b]


def test_resume_from_rejects_runs_that_cannot_be_resumed():
    completed = Run(objective="o")
    completed.start(Plan.single("x", "o"))
    completed.complete("out")
    unplanned = Run(objective="o")
    unplanned.fail("planning failed")
    for source in (completed, unplanned):
        assert not source.resumable
        with pytest.raises(ValueError):
            Run(objective="o").resume_from(source)

    started = Run(objective="o")
    started.start(Plan.single("x", "o"))
    failed = Run(objective="o")
    failed.start(Plan.single("x", "o"))
    failed.fail("x")
    with pytest.raises(InvalidTransitionError):
        started.resume_from(failed)
    with pytest.raises(InvalidTransitionError):
        Run(objective="o").start_resumed()
