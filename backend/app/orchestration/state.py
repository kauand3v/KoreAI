"""Execution state of a run and of each of its tasks.

State changes go through methods that check the transition is allowed, so a
run can never, for example, go from ``completed`` back to ``running``.
A run ends ``completed``, ``failed`` or ``cancelled`` (stopped on request).
A failed or cancelled run that had a plan can be resumed by a new run
(:meth:`Run.resume_from`), which keeps the tasks that succeeded and runs
the others again.
Runs are kept by a :class:`RunStore`: :class:`InMemoryRunStore` here, or the
SQLite-backed task memory (:class:`app.memory.SQLiteRunStore`), which keeps
finished runs across restarts.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from enum import StrEnum
from typing import Protocol

from pydantic import BaseModel, Field, computed_field

from app.agents import GuardianFinding, Review
from app.core.llm import Usage
from app.knowledge.citations import Citation, sort_citations
from app.observability.tracing import Span, new_trace_id
from app.observability.usage import RunCost
from app.tools import ToolCallRecord, ToolCallStatus

from .plan import Plan


class InvalidTransitionError(RuntimeError):
    pass


class TaskStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    SKIPPED = "skipped"  # a task it depends on did not succeed


class RunStatus(StrEnum):
    PLANNING = "planning"
    RUNNING = "running"
    REVIEWING = "reviewing"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"  # stopped on request (see Orchestrator.cancel)


#: Statuses a run ends in.
FINISHED = frozenset({RunStatus.COMPLETED, RunStatus.FAILED, RunStatus.CANCELLED})

_TASK_TRANSITIONS: dict[TaskStatus, set[TaskStatus]] = {
    TaskStatus.PENDING: {TaskStatus.RUNNING, TaskStatus.SKIPPED},
    TaskStatus.RUNNING: {TaskStatus.SUCCEEDED, TaskStatus.FAILED},
    TaskStatus.SUCCEEDED: set(),
    TaskStatus.FAILED: set(),
    TaskStatus.SKIPPED: set(),
}

_RUN_TRANSITIONS: dict[RunStatus, set[RunStatus]] = {
    RunStatus.PLANNING: {RunStatus.RUNNING, RunStatus.FAILED, RunStatus.CANCELLED},
    RunStatus.RUNNING: {
        RunStatus.REVIEWING,
        RunStatus.COMPLETED,
        RunStatus.FAILED,
        RunStatus.CANCELLED,
    },
    RunStatus.REVIEWING: {RunStatus.COMPLETED, RunStatus.FAILED, RunStatus.CANCELLED},
    RunStatus.COMPLETED: set(),
    RunStatus.FAILED: set(),
    RunStatus.CANCELLED: set(),
}


def _now() -> datetime:
    return datetime.now(UTC)


class TaskState(BaseModel):
    id: str
    agent: str
    instruction: str
    depends_on: list[str] = Field(default_factory=list)
    status: TaskStatus = TaskStatus.PENDING
    output: str | None = None
    error: str | None = None
    model: str | None = None
    usage: Usage = Field(default_factory=Usage)
    #: Document passages cited in ``output``, with run-wide labels.
    citations: list[Citation] = Field(default_factory=list)
    #: Tool calls the agent made, in order, whatever their outcome.
    tool_calls: list[ToolCallRecord] = Field(default_factory=list)
    #: Times the agent was run for this task (more than 1 after retries).
    attempts: int = 0
    #: Errors of the attempts that failed and were retried (AGENT_TASK_RETRIES).
    retry_errors: list[str] = Field(default_factory=list)
    #: Result taken over from the run this one resumes (see ``Run.resumed_from``):
    #: not run again, and its tokens are counted in that run, not this one.
    reused: bool = False
    started_at: datetime | None = None
    finished_at: datetime | None = None

    @computed_field
    @property
    def latency_ms(self) -> float | None:
        if self.started_at is None or self.finished_at is None:
            return None
        return (self.finished_at - self.started_at).total_seconds() * 1000

    def _move(self, status: TaskStatus) -> None:
        if status not in _TASK_TRANSITIONS[self.status]:
            raise InvalidTransitionError(f"task {self.id}: {self.status} -> {status}")
        self.status = status

    def start(self) -> None:
        self._move(TaskStatus.RUNNING)
        self.started_at = _now()

    def succeed(
        self,
        output: str,
        *,
        model: str | None,
        usage: Usage,
        citations: list[Citation] | None = None,
    ) -> None:
        self._move(TaskStatus.SUCCEEDED)
        self.output, self.model, self.usage = output, model, usage
        self.citations = list(citations or [])
        self.finished_at = _now()

    def fail(self, error: str, *, usage: Usage | None = None) -> None:
        self._move(TaskStatus.FAILED)
        self.error = error
        if usage is not None:
            self.usage = usage
        self.finished_at = _now()

    def skip(self, reason: str) -> None:
        self._move(TaskStatus.SKIPPED)
        self.error = reason
        self.finished_at = _now()


class Run(BaseModel):
    """One execution of an objective: plan, task states, result and review."""

    id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    objective: str
    #: Tenant the run works for: its documents and conversations. ``None``: no tenant.
    tenant_id: str | None = None
    #: Conversation the run belongs to (conversation memory), if any.
    conversation_id: str | None = None
    #: Who started the run: ``key:<id>``, ``shared-key``, ``slack:<user id>``...
    created_by: str | None = None
    #: The failed or cancelled run this one resumes (see :meth:`resume_from`).
    resumed_from: str | None = None
    status: RunStatus = RunStatus.PLANNING
    plan: Plan | None = None
    tasks: list[TaskState] = Field(default_factory=list)
    output: str | None = None
    error: str | None = None
    review: Review | None = None
    guardian_findings: list[GuardianFinding] = Field(default_factory=list)
    #: Tokens spent on the review, also when it failed to produce a verdict.
    review_usage: Usage = Field(default_factory=Usage)
    planning_usage: Usage = Field(default_factory=Usage)
    #: What the run's model calls cost, with LLM_PRICES (see app.observability.usage).
    #: ``None`` when cost tracking is off.
    cost: RunCost | None = None
    created_at: datetime = Field(default_factory=_now)
    finished_at: datetime | None = None
    #: Execution trace (see app.observability.tracing). Served by
    #: ``GET /api/v1/runs/{id}/trace``, not with the run.
    trace_id: str = Field(default_factory=new_trace_id)
    trace: list[Span] = Field(default_factory=list)

    def task(self, task_id: str) -> TaskState:
        for task in self.tasks:
            if task.id == task_id:
                return task
        raise KeyError(task_id)

    @computed_field
    @property
    def citations(self) -> list[Citation]:
        """Passages cited in the result: those of the plan's final tasks."""
        if self.plan is None or not self.tasks:
            return []
        final = set(self.plan.final_task_ids())
        return sort_citations(c for t in self.tasks if t.id in final for c in t.citations)

    @property
    def finished(self) -> bool:
        return self.status in FINISHED

    @property
    def resumable(self) -> bool:
        """Failed or cancelled after planning: a new run can pick it up."""
        return self.status in (RunStatus.FAILED, RunStatus.CANCELLED) and self.plan is not None

    def check_resumable(self) -> None:
        """Raise ``ValueError`` saying why this run cannot be resumed, if it cannot."""
        if self.status not in (RunStatus.FAILED, RunStatus.CANCELLED):
            raise ValueError(f"only failed or cancelled runs can be resumed (status {self.status})")
        if self.plan is None:
            raise ValueError("run stopped before it had a plan: start a new run instead")

    @computed_field
    @property
    def approval_requests(self) -> list[str]:
        """Ids of the approvals this run's tool calls asked for (see ``/api/v1/approvals``)."""
        return [
            call.approval_id
            for task in self.tasks
            for call in task.tool_calls
            if call.status is ToolCallStatus.PENDING_APPROVAL and call.approval_id
        ]

    @computed_field
    @property
    def usage(self) -> Usage:
        """Tokens used by planning, every task and the review."""
        parts = [self.planning_usage, *(t.usage for t in self.tasks), self.review_usage]
        return Usage(
            prompt_tokens=sum(u.prompt_tokens for u in parts),
            completion_tokens=sum(u.completion_tokens for u in parts),
        )

    def _move(self, status: RunStatus) -> None:
        if status not in _RUN_TRANSITIONS[self.status]:
            raise InvalidTransitionError(f"run {self.id}: {self.status} -> {status}")
        self.status = status

    def start(self, plan: Plan) -> None:
        self._move(RunStatus.RUNNING)
        self.plan = plan
        self.tasks = [
            TaskState(id=t.id, agent=t.agent, instruction=t.instruction, depends_on=t.depends_on)
            for t in plan.tasks
        ]

    def resume_from(self, source: Run) -> None:
        """Take over ``source``'s plan before this run starts.

        Tasks that succeeded in ``source`` keep their result, citations and
        model and are marked ``reused``: they are not run again and their
        tokens stay counted in ``source`` (their tool calls stay there too).
        Every other task starts over. Start the run with
        :meth:`start_resumed`.
        """
        if self.status is not RunStatus.PLANNING or self.plan is not None:
            raise InvalidTransitionError(f"run {self.id}: cannot resume once started")
        source.check_resumable()
        self.resumed_from = source.id
        self.plan = source.plan
        self.tasks = [
            task.model_copy(
                deep=True,
                update={"reused": True, "usage": Usage(), "tool_calls": [], "retry_errors": []},
            )
            if task.status is TaskStatus.SUCCEEDED
            else TaskState(
                id=task.id,
                agent=task.agent,
                instruction=task.instruction,
                depends_on=list(task.depends_on),
            )
            for task in source.tasks
        ]

    def start_resumed(self) -> None:
        """Start running a run prepared by :meth:`resume_from`."""
        if self.plan is None or self.resumed_from is None:
            raise InvalidTransitionError(f"run {self.id}: not prepared by resume_from")
        self._move(RunStatus.RUNNING)

    def start_review(self) -> None:
        self._move(RunStatus.REVIEWING)

    def complete(self, output: str) -> None:
        self._move(RunStatus.COMPLETED)
        self.output = output
        self.finished_at = _now()

    def fail(self, error: str, *, output: str | None = None) -> None:
        """Mark the run failed. ``output`` keeps a result that failed review."""
        self._move(RunStatus.FAILED)
        self.error = error
        if output is not None:
            self.output = output
        self.finished_at = _now()

    def cancel(self, reason: str) -> None:
        """End an unfinished run as ``cancelled``: its running tasks fail and
        its pending ones are skipped, with ``reason``."""
        self._move(RunStatus.CANCELLED)
        self._stop_tasks(reason)
        self.error = reason
        self.finished_at = _now()

    def abort(self, reason: str) -> None:
        """Fail an unfinished run and its unfinished tasks with ``reason``.

        Does nothing on a run that already finished.
        """
        if self.finished:
            return
        self._stop_tasks(reason)
        self.fail(reason)

    def _stop_tasks(self, reason: str) -> None:
        for task in self.tasks:
            if task.status is TaskStatus.RUNNING:
                task.fail(reason)
            elif task.status is TaskStatus.PENDING:
                task.skip(reason)


class RunStore(Protocol):
    """Where the orchestrator keeps runs.

    ``save`` adds a new run; ``update`` records the new state of a run that
    was saved before (the orchestrator calls it when the run finishes).
    ``list`` returns the runs of one tenant (``None``: runs without a
    tenant), most recent first.
    """

    def save(self, run: Run) -> None: ...

    def update(self, run: Run) -> None: ...

    def get(self, run_id: str) -> Run | None: ...

    def list(self, *, tenant_id: str | None = None, limit: int | None = None) -> list[Run]: ...


class InMemoryRunStore:
    """Keeps runs in process memory, dropping the oldest beyond ``max_runs``."""

    def __init__(self, max_runs: int = 1000):
        if max_runs < 1:
            raise ValueError("max_runs must be at least 1")
        self._max_runs = max_runs
        self._runs: dict[str, Run] = {}

    def save(self, run: Run) -> None:
        self._runs.pop(run.id, None)
        self._runs[run.id] = run
        while len(self._runs) > self._max_runs:
            del self._runs[next(iter(self._runs))]

    def update(self, run: Run) -> None:
        # Runs are held by reference, so their state is already current.
        if run.id not in self._runs:
            self.save(run)

    def get(self, run_id: str) -> Run | None:
        return self._runs.get(run_id)

    def list(self, *, tenant_id: str | None = None, limit: int | None = None) -> list[Run]:
        """Runs of ``tenant_id`` (``None``: runs without a tenant), most recent first."""
        runs = [r for r in reversed(self._runs.values()) if r.tenant_id == tenant_id]
        return runs[:limit] if limit is not None else runs
