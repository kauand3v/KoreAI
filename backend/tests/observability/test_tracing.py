"""Execution traces: span nesting, errors, limits and the no-op outside a run."""

import asyncio

import pytest

from app.observability.tracing import Trace, current_trace, span, use_trace


def test_spans_nest_and_record_attributes():
    trace = Trace("t1")
    with use_trace(trace):
        with span("run", mode="planned") as root:
            with span("task", task_id="t1") as task:
                task.set(status="succeeded")
            root.set(tasks=1)
    run, task = trace.spans
    assert (run.name, run.parent_id, run.attributes) == (
        "run",
        None,
        {"mode": "planned", "tasks": 1},
    )
    assert (task.name, task.parent_id) == ("task", run.span_id)
    assert task.attributes == {"task_id": "t1", "status": "succeeded"}
    assert all(s.status == "ok" and s.duration_ms >= 0 for s in trace.spans)
    assert current_trace() is None


def test_outside_a_trace_spans_do_nothing():
    with span("llm.chat", model="m") as item:
        item.set(prompt_tokens=3)
        item.fail("ignored")
    assert current_trace() is None


def test_an_escaping_exception_marks_the_span_and_is_redacted():
    trace = Trace("t1")
    with use_trace(trace), pytest.raises(RuntimeError):
        with span("tool.call"):
            raise RuntimeError("bad token sk-" + "a" * 40)
    (item,) = trace.spans
    assert item.status == "error" and item.error == "RuntimeError: bad token [REDACTED]"
    assert item.finished_at is not None


def test_spans_follow_asyncio_tasks_and_record_cancellation():
    trace = Trace("t1")

    async def worker(name):
        with span("task", task_id=name):
            with span("llm.chat"):
                await asyncio.sleep(0)

    async def hang():
        with span("task", task_id="slow"):
            await asyncio.sleep(10)

    async def scenario():
        with use_trace(trace), span("run") as root:
            await asyncio.gather(worker("a"), worker("b"))
            task = asyncio.create_task(hang())
            await asyncio.sleep(0.01)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        return root

    root = asyncio.run(scenario())
    tasks = [s for s in trace.spans if s.name == "task"]
    assert {s.parent_id for s in tasks} == {root.span_id}
    for task in tasks[:2]:
        (llm,) = [s for s in trace.spans if s.parent_id == task.span_id]
        assert llm.name == "llm.chat"
    slow = tasks[2]
    assert slow.status == "error" and slow.error == "cancelled"


def test_spans_beyond_the_limit_are_dropped_and_counted():
    trace = Trace("t1", max_spans=3)
    with use_trace(trace):
        for _ in range(5):
            with span("llm.chat") as item:
                item.set(x=1)
    assert len(trace.spans) == 3 and trace.dropped_spans == 2
