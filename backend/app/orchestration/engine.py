"""Orchestration engine: plan, dispatch, track state, aggregate, verify.

Lifecycle of one :meth:`Orchestrator.run` call:

1. **Plan.** With ``agent=`` the objective goes straight to that agent as a
   one-task plan (single-agent execution). Otherwise the :class:`Planner`
   produces a validated multi-task plan.
2. **Dispatch.** Each task starts once every task it depends on has
   succeeded, and receives their outputs as inputs. Independent tasks run
   concurrently, at most ``max_parallel_agents`` at a time, each within
   ``task_timeout_seconds``. If a task fails, the tasks that depend on it are
   skipped and the run fails.
3. **Aggregate.** The outputs of the final tasks (those nothing depends on)
   form the result.
4. **Verify.** The :class:`ReviewerAgent` checks the result against the
   objective. A rejected result still completes, with the verdict attached;
   if the review itself cannot be done the run fails and keeps the output.

The :class:`GuardianAgent`, when configured, checks the objective before
step 1 (a blocked objective fails the run before any model is called) and
each task output in step 2, with the document passages it cites (a blocked
output fails its task and is not stored, passed on or returned).

Knowledge and memory (Phase 3):

- A run may belong to a **tenant**. Agents that search documents (the
  Researcher with a retriever) search only that tenant's documents, and the
  tenant comes from the run, never from a plan or an instruction.
- **Citations.** Agents cite document passages with labels like ``[S1]``.
  When a task finishes, its labels are moved to run-wide numbering (one label
  per passage across the run), so results combined by later tasks stay
  consistent. Task inputs carry the citations of the results they quote, the
  run's result lists the passages it cites (``run.citations``), and the
  Reviewer receives them to check the cited claims.
- **Conversation memory.** A run in a conversation gives the planner and
  every agent the conversation's earlier messages, and a completed run adds
  its objective and result to the conversation.
- **Task memory.** The run store records every run with its tasks, outputs
  and citations; with the SQLite store they outlive the process.

Tools (Phase 4): agents granted tools call them through the tool executor
during their task. Each task records its tool calls (``TaskState.tool_calls``)
as they happen, also when the task fails or times out. Calls that need
human approval are not run: they are recorded as ``pending_approval`` and
``run.approval_requests`` lists their approvals; the run never waits for a
decision.

Security and observability (Phase 5):

- **Execution boundaries.** Each run has a time limit
  (``RUN_TIMEOUT_SECONDS``) and an optional token budget
  (``RUN_MAX_TOKENS``), and :meth:`Orchestrator.active_runs_for` lets callers
  cap the runs in flight per tenant. A run stopped by a limit fails with the
  limit in its error, and the stop is audited and counted.
- **Traces.** Every run records a trace (``run.trace``): spans for the run,
  planning, each task, each LLM call, each tool call, document searches and
  the review (see :mod:`app.observability.tracing`).
- **Audit and metrics.** With an audit log, starting a run is audited with
  who started it (``run.created_by``); with metrics, runs, tasks, Guardian
  blocks and limits are counted.
- **Token consumption and cost.** With a ``usage_meter``, every model call
  of a run (planning, tasks, review, document searches) is recorded with the
  run, its task and its tenant, and ``run.cost`` adds up its cost (see
  :mod:`app.observability.usage`).
- **Tenant permissions.** With ``tenant_permissions``
  (:mod:`app.security.tenants`), a run only uses the agents its tenant may
  use: the planner sees only those (with only the tools the tenant may use),
  and a run that names another agent fails at planning.

Failure recovery and execution controls (Phase 5):

- **Task retries.** A task that failed because the model providers were
  unavailable or rate limited is run again, up to ``AGENT_TASK_RETRIES``
  times with a growing wait (see :mod:`.config`). A task that already ran a
  tool, or asked for an approval, is never run again, so no action is done
  twice. The tokens of failed attempts count in the task's usage.
- **Cancel.** :meth:`Orchestrator.cancel` stops a background run: its tasks
  are stopped, the run ends ``cancelled`` with who cancelled it, and the
  cancellation is audited.
- **Resume.** :meth:`Orchestrator.resume` starts a new run from a failed or
  cancelled one: same objective, tenant, conversation and plan, the tasks
  that succeeded are reused as they are and the others run again (the
  Guardian checks the objective again and the plan's agents are checked
  against the tenant's permissions again). The new run records the one it
  resumes (``run.resumed_from``) and is audited.

:meth:`Orchestrator.run` executes a run and waits for it;
:meth:`Orchestrator.submit` starts it in the background and returns the run
at once, so callers such as the HTTP API can poll its state.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Protocol

from app.agents import (
    AgentError,
    AgentRegistry,
    AgentResult,
    AgentTask,
    BrowserAgent,
    BrowserSettings,
    ChatClient,
    ChunkRetriever,
    GuardianAgent,
    GuardianPolicy,
    HistoryMessage,
    ReviewerAgent,
    SafeFetcher,
    TaskInput,
    build_specialists,
)
from app.agents.guardian import describe as describe_findings
from app.core.lifecycle import ShuttingDownError
from app.core.llm import Usage, is_transient
from app.core.tenancy import validate_tenant_id
from app.knowledge.citations import Citation, CitationRegistry
from app.observability.metrics import Metrics
from app.observability.tracing import Trace, span, use_trace
from app.observability.usage import UsageMeter, use_usage_scope
from app.security.audit import AuditLog, AuditOutcome
from app.security.tenants import TenantPermissions, allowed_agents
from app.tools import ToolCallStatus, ToolExecutor

from .config import OrchestrationSettings
from .plan import Plan, PlanValidationError
from .planner import Planner, PlanningError
from .state import InMemoryRunStore, Run, RunStatus, RunStore, TaskState, TaskStatus

logger = logging.getLogger(__name__)

#: Called with the finished run by :meth:`Orchestrator.submit`.
RunCallback = Callable[[Run], Awaitable[None]]

#: Model routes of the Planner and the Reviewer (agents use their own name).
PLANNER_ROUTE = "planner"
REVIEWER_ROUTE = "reviewer"


class ConversationMemory(Protocol):
    """What the orchestrator needs from conversation memory
    (:class:`app.memory.ConversationStore` implements it)."""

    def exists(self, tenant_id: str, conversation_id: str) -> bool: ...

    def history(self, tenant_id: str, conversation_id: str) -> list[HistoryMessage]: ...

    def record_turn(
        self,
        tenant_id: str,
        conversation_id: str,
        *,
        run_id: str,
        objective: str,
        output: str,
        citations: list[Citation],
    ) -> None: ...


class Orchestrator:
    def __init__(
        self,
        agents: AgentRegistry,
        planner: Planner,
        *,
        reviewer: ReviewerAgent | None = None,
        guardian: GuardianAgent | None = None,
        settings: OrchestrationSettings | None = None,
        store: RunStore | None = None,
        memory: ConversationMemory | None = None,
        audit: AuditLog | None = None,
        metrics: Metrics | None = None,
        tenant_permissions: TenantPermissions | None = None,
        usage_meter: UsageMeter | None = None,
    ):
        self.agents = agents
        self.planner = planner
        self.tenant_permissions = tenant_permissions
        self.usage_meter = usage_meter
        self.guardian = guardian
        self.memory = memory
        self.audit = audit
        self.metrics = metrics
        #: Background runs started by submit() or resume(), by their asyncio task.
        self._background: dict[asyncio.Task[Run], Run] = {}
        #: Who asked to cancel each run being cancelled, by run id.
        self._cancel_requests: dict[str, str] = {}
        #: False once :meth:`drain` started: no new run is accepted.
        self.accepting = True
        self.settings = settings or OrchestrationSettings()
        self.reviewer = reviewer if self.settings.review_results else None
        self.store: RunStore = store or InMemoryRunStore()
        # MAX_PARALLEL_AGENTS bounds the tasks of all runs in flight on this
        # orchestrator, not of each run separately. asyncio primitives belong
        # to one event loop, so the semaphore is recreated if the loop changes
        # (e.g. successive asyncio.run() calls).
        self._slots: asyncio.Semaphore | None = None
        self._slots_loop: asyncio.AbstractEventLoop | None = None

    def _semaphore(self) -> asyncio.Semaphore:
        loop = asyncio.get_running_loop()
        if self._slots is None or self._slots_loop is not loop:
            self._slots = asyncio.Semaphore(self.settings.max_parallel_agents)
            self._slots_loop = loop
        return self._slots

    def create_run(
        self,
        objective: str,
        *,
        tenant_id: str | None = None,
        conversation_id: str | None = None,
        actor: str | None = None,
    ) -> Run:
        """Create and store a run, after the Guardian's objective checks.

        A blocked objective gives a run that is already ``failed``. Raises
        ``ValueError`` for an empty objective, an invalid tenant, or a
        conversation without memory or without a tenant, and ``LookupError``
        for a conversation the tenant does not have.
        """
        objective = objective.strip()
        if not objective:
            raise ValueError("objective must not be empty")
        if tenant_id is not None:
            validate_tenant_id(tenant_id)
        if conversation_id is not None:
            if self.memory is None:
                raise ValueError("conversation memory is not enabled")
            if tenant_id is None:
                raise ValueError("a conversation needs a tenant")
            if not self.memory.exists(tenant_id, conversation_id):
                raise LookupError("conversation not found")
        run = Run(
            objective=objective,
            tenant_id=tenant_id,
            conversation_id=conversation_id,
            created_by=actor,
        )
        if self.guardian is not None:
            findings = self.guardian.check_objective(objective)
            if findings:
                run.guardian_findings.extend(findings)
                run.fail(f"blocked by guardian: {describe_findings(findings)}")
                logger.warning("run blocked run_id=%s stage=objective", run.id)
                if self.metrics is not None:
                    self.metrics.guardian_block("objective")
                    self.metrics.run_finished("failed", 0.0, 0, 0)
        self.store.save(run)
        if self.audit is not None:
            self.audit.record(
                "run.created",
                actor=actor or "system",
                tenant_id=tenant_id,
                outcome=AuditOutcome.FAILURE if run.finished else AuditOutcome.SUCCESS,
                target_type="run",
                target_id=run.id,
                details={
                    "conversation_id": conversation_id,
                    "blocked_by_guardian": run.finished,
                },
            )
        return run

    async def run(
        self,
        objective: str,
        *,
        agent: str | None = None,
        tenant_id: str | None = None,
        conversation_id: str | None = None,
        actor: str | None = None,
    ) -> Run:
        """Execute ``objective`` and return the finished run.

        Errors from planning, agents or the review are recorded on the run
        (``status == "failed"``), not raised. If the call is cancelled, or an
        unexpected error escapes, every task worker has stopped and the stored
        run and its unfinished tasks are marked failed before the exception
        propagates, so no run is left in an active state.
        """
        run = self.create_run(
            objective, tenant_id=tenant_id, conversation_id=conversation_id, actor=actor
        )
        return await self.execute(run, agent=agent)

    def submit(
        self,
        objective: str,
        *,
        agent: str | None = None,
        tenant_id: str | None = None,
        conversation_id: str | None = None,
        on_finish: RunCallback | None = None,
        actor: str | None = None,
    ) -> Run:
        """Start a run in the background and return it immediately.

        Must be called from a running event loop. Follow the run through
        :attr:`store`; :meth:`aclose` cancels runs still in flight.
        ``on_finish`` is awaited with the run once it completes or fails (not
        when it is cancelled at shutdown, nor for a run the Guardian blocked
        before it started, which is returned already failed); its errors are
        logged. Raises :class:`~app.core.lifecycle.ShuttingDownError` once
        :meth:`drain` has started.
        """
        self._check_accepting()
        run = self.create_run(
            objective, tenant_id=tenant_id, conversation_id=conversation_id, actor=actor
        )
        if not run.finished:
            self._start_background(run, agent, on_finish)
        return run

    def _check_accepting(self) -> None:
        if not self.accepting:
            raise ShuttingDownError("runs")

    def resume(
        self,
        source: Run,
        *,
        actor: str | None = None,
        on_finish: RunCallback | None = None,
    ) -> Run:
        """Start, in the background, a new run that picks up ``source``.

        ``source`` must be failed or cancelled after planning
        (``source.resumable``). The new run has the same objective, tenant,
        conversation and plan; the tasks that succeeded in ``source`` are
        reused and the others run again. Like :meth:`submit` it is checked by
        the Guardian first (a blocked objective gives a run that is already
        failed and is not started) and returned at once. Raises
        ``ValueError`` when ``source`` cannot be resumed, and the errors of
        :meth:`create_run` (e.g. ``LookupError`` when its conversation was
        deleted), and :class:`~app.core.lifecycle.ShuttingDownError` once
        :meth:`drain` has started.
        """
        self._check_accepting()
        source.check_resumable()
        run = self.create_run(
            source.objective,
            tenant_id=source.tenant_id,
            conversation_id=source.conversation_id,
            actor=actor,
        )
        if run.finished:  # blocked by the Guardian: not started
            run.resumed_from = source.id
            self._persist(run)
            return run
        run.resume_from(source)
        self.store.update(run)
        if self.audit is not None:
            self.audit.record(
                "run.resumed",
                actor=actor or "system",
                tenant_id=run.tenant_id,
                outcome=AuditOutcome.SUCCESS,
                target_type="run",
                target_id=run.id,
                details={
                    "resumed_from": source.id,
                    "reused_tasks": ",".join(t.id for t in run.tasks if t.reused),
                },
            )
        logger.info("run resumed run_id=%s resumed_from=%s", run.id, source.id)
        self._start_background(run, None, on_finish)
        return run

    def _start_background(self, run: Run, agent: str | None, on_finish: RunCallback | None) -> None:
        work = (
            self.execute(run, agent=agent)
            if on_finish is None
            else self._execute_then(run, agent, on_finish)
        )
        task = asyncio.create_task(work, name=f"run-{run.id}")
        self._background[task] = run
        task.add_done_callback(self._forget)

    async def cancel(
        self, run_id: str, *, actor: str | None = None, wait: float = 5.0
    ) -> Run | None:
        """Cancel a background run (started by :meth:`submit` or :meth:`resume`).

        The run's tasks are stopped (a tool call already sent may still take
        effect), and the run ends ``cancelled``, with ``cancelled by <actor>``
        as its error; the cancellation is audited. Waits up to ``wait``
        seconds for the run to stop and returns it, normally cancelled by
        then. Returns ``None`` when the run is not in progress here: unknown,
        already finished, or started with :meth:`run`.
        """
        found = next(((t, r) for t, r in self._background.items() if r.id == run_id), None)
        if found is None:
            return None
        task, run = found
        if task.done() or run.finished:
            return None
        self._cancel_requests[run_id] = actor or "system"
        task.cancel()
        await asyncio.wait({task}, timeout=wait)
        return run

    def _cancelled(self, run: Run, actor: str) -> None:
        """Record that ``run`` was cancelled on ``actor``'s request."""
        if run.finished:
            return
        run.cancel(f"cancelled by {actor}")
        logger.warning("run cancelled run_id=%s by=%s", run.id, actor)
        if self.audit is not None:
            self.audit.record(
                "run.cancelled",
                actor=actor,
                tenant_id=run.tenant_id,
                outcome=AuditOutcome.SUCCESS,
                target_type="run",
                target_id=run.id,
                details={
                    "tasks_succeeded": sum(
                        1 for t in run.tasks if t.status is TaskStatus.SUCCEEDED
                    ),
                    "tasks": len(run.tasks),
                },
            )

    async def _execute_then(self, run: Run, agent: str | None, on_finish: RunCallback) -> Run:
        try:
            await self.execute(run, agent=agent)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: S110 - execute() logged it and recorded it on the run
            pass
        try:
            await on_finish(run)
        except Exception:
            logger.exception("run callback failed run_id=%s", run.id)
        return run

    def _forget(self, task: asyncio.Task[Run]) -> None:
        run = self._background.pop(task, None)
        if task.cancelled():
            if run is not None and not run.finished:
                # Cancelled before execute() started, so nothing recorded it.
                actor = self._cancel_requests.pop(run.id, None)
                if actor is None:
                    run.abort("cancelled")
                else:
                    self._cancelled(run, actor)
                self._persist(run)
        else:
            # The error is already logged and recorded on the run by execute().
            task.exception()
        if run is not None:
            self._cancel_requests.pop(run.id, None)

    def model_routes(self) -> list[str]:
        """The routes ``MODEL_ROUTES`` may name: every agent, the Planner and the Reviewer."""
        return sorted({*self.agents.names(), PLANNER_ROUTE, REVIEWER_ROUTE})

    def agents_for(self, tenant_id: str | None) -> list[str]:
        """The agents runs of ``tenant_id`` may use."""
        return allowed_agents(self.tenant_permissions, tenant_id, self.agents.names())

    @property
    def active_runs(self) -> int:
        """Background runs started by :meth:`submit` that have not finished."""
        return len(self._background)

    def active_runs_for(self, tenant_id: str | None) -> int:
        """Background runs of ``tenant_id`` (``None``: runs without a tenant) not finished."""
        return sum(1 for run in self._background.values() if run.tenant_id == tenant_id)

    async def execute(self, run: Run, *, agent: str | None = None) -> Run:
        """Execute a run made by :meth:`create_run` (or prepared by :meth:`resume`)."""
        if run.finished:
            return run
        mode = "resumed" if run.resumed_from else "single" if agent else "planned"
        logger.info("run started run_id=%s mode=%s", run.id, mode)
        trace = Trace(run.trace_id, run.trace, max_spans=self.settings.trace_max_spans)
        if self.usage_meter is not None and run.cost is None:
            run.cost = self.usage_meter.new_run_cost()
        if self.metrics is not None:
            self.metrics.runs_active.inc()
        try:
            with (
                use_usage_scope(
                    tenant_id=run.tenant_id, run_id=run.id, task_id=None, cost=run.cost
                ),
                use_trace(trace),
                span("run", mode=mode) as root,
            ):
                limit = self.settings.run_timeout_seconds
                try:
                    async with asyncio.timeout(limit) as deadline:
                        await self._drive(run, agent)
                except TimeoutError:
                    if not deadline.expired():
                        raise
                    run.abort(f"timed out after {limit:g}s (RUN_TIMEOUT_SECONDS)")
                    self._limit_hit(run, "run_timeout", limit)
                root.set(status=run.status.value, tasks=len(run.tasks))
                if run.status is RunStatus.FAILED:
                    root.fail(run.error or "failed")
            return run
        except asyncio.CancelledError:
            actor = self._cancel_requests.pop(run.id, None)
            if actor is None:
                # Shutdown, or the caller of run() was cancelled.
                run.abort("cancelled")
                logger.warning("run cancelled run_id=%s", run.id)
                raise
            # Cancelled on request (cancel()): the run ends here, normally.
            self._cancelled(run, actor)
            current = asyncio.current_task()
            if current is not None:
                current.uncancel()
            return run
        except Exception as exc:
            run.abort(f"internal error: {type(exc).__name__}")
            logger.exception("run crashed run_id=%s", run.id)
            raise
        finally:
            if trace.dropped_spans:
                logger.warning(
                    "trace spans dropped run_id=%s count=%d", run.id, trace.dropped_spans
                )
            if self.metrics is not None:
                self.metrics.runs_active.dec()
                usage = run.usage
                elapsed = (
                    (run.finished_at - run.created_at).total_seconds() if run.finished_at else None
                )
                self.metrics.run_finished(
                    run.status.value, elapsed, usage.prompt_tokens, usage.completion_tokens
                )
            self._persist(run)

    def _limit_hit(self, run: Run, limit: str, value: float | int) -> None:
        logger.warning("run stopped by a limit run_id=%s limit=%s value=%s", run.id, limit, value)
        if self.metrics is not None:
            self.metrics.limit_hit(limit)
        if self.audit is not None:
            self.audit.record(
                "run.limit_exceeded",
                actor="system",
                tenant_id=run.tenant_id,
                outcome=AuditOutcome.FAILURE,
                target_type="run",
                target_id=run.id,
                details={"limit": limit, "value": value, "tokens": run.usage.total_tokens},
            )

    def _over_budget(self, run: Run) -> bool:
        budget = self.settings.run_max_tokens
        return budget is not None and run.usage.total_tokens >= budget

    def _stop_over_budget(self, run: Run, *, output: str | None = None) -> None:
        budget = self.settings.run_max_tokens
        run.fail(
            f"token budget exceeded: used {run.usage.total_tokens} of {budget} tokens "
            "(RUN_MAX_TOKENS)",
            output=output,
        )
        self._limit_hit(run, "run_max_tokens", budget or 0)

    def _persist(self, run: Run) -> None:
        try:
            self.store.update(run)
        except Exception:
            # The run already holds its result; losing the record is logged,
            # not turned into a failure.
            logger.exception("run could not be stored run_id=%s", run.id)

    async def drain(self, grace_seconds: float) -> int:
        """Stop accepting runs and wait up to ``grace_seconds`` for the
        background runs in progress to finish. Returns how many are still
        running (:meth:`aclose` cancels them)."""
        self.accepting = False
        tasks = set(self._background)
        if tasks:
            logger.info(
                "waiting for runs in progress count=%d grace_s=%.0f", len(tasks), grace_seconds
            )
            if grace_seconds > 0:
                await asyncio.wait(tasks, timeout=grace_seconds)
        left = sum(1 for task in tasks if not task.done())
        if left:
            logger.warning("runs still in progress at shutdown will be cancelled count=%d", left)
        return left

    async def aclose(self) -> None:
        """Cancel background runs and release agents' resources."""
        tasks = list(self._background)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for agent in self.agents:
            if close := getattr(agent, "aclose", None):
                await close()

    def _history(self, run: Run) -> list[HistoryMessage]:
        if self.memory is None or run.tenant_id is None or run.conversation_id is None:
            return []
        return self.memory.history(run.tenant_id, run.conversation_id)

    def _record_turn(self, run: Run) -> None:
        if self.memory is None or run.tenant_id is None or run.conversation_id is None:
            return
        try:
            self.memory.record_turn(
                run.tenant_id,
                run.conversation_id,
                run_id=run.id,
                objective=run.objective,
                output=run.output or "",
                citations=run.citations,
            )
        except Exception:
            logger.exception("conversation turn not recorded run_id=%s", run.id)

    async def _drive(self, run: Run, agent: str | None) -> Run:
        objective = run.objective
        history = self._history(run)
        if run.resumed_from is not None:
            if not self._check_resumed_plan(run):
                return run
            run.start_resumed()
            return await self._finish(run, objective, history)
        plan: Plan | None = None
        with span("plan", mode="single" if agent else "planned") as plan_span:
            try:
                plan = await self._plan(run, agent, history)
            except (PlanningError, PlanValidationError) as exc:
                if isinstance(exc, PlanningError):
                    run.planning_usage = exc.usage
                plan_span.fail(str(exc))
                run.fail(f"planning failed: {exc}")
                logger.warning("run failed run_id=%s stage=planning error=%s", run.id, exc)
            plan_span.set(
                tasks=len(plan.tasks) if plan else 0,
                prompt_tokens=run.planning_usage.prompt_tokens,
                completion_tokens=run.planning_usage.completion_tokens,
            )
        if plan is None:
            return run
        if self._over_budget(run):
            self._stop_over_budget(run)
            return run

        run.start(plan)
        return await self._finish(run, objective, history)

    def _check_resumed_plan(self, run: Run) -> bool:
        """Check a resumed run's plan against the agents its tenant may use now."""
        plan = run.plan
        if plan is None:  # Run.resume_from always sets it
            raise RuntimeError(f"resumed run {run.id} has no plan")
        allowed = self.agents_for(run.tenant_id)
        with span("plan", mode="resumed", tasks=len(plan.tasks)) as plan_span:
            try:
                for task in plan.tasks:
                    if task.agent in self.agents and task.agent not in allowed:
                        raise PlanValidationError(
                            f"agent {task.agent!r} is not available for this tenant"
                        )
                plan.validate_for(allowed, max_tasks=len(plan.tasks))
            except PlanValidationError as exc:
                plan_span.fail(str(exc))
                run.fail(f"planning failed: {exc}")
                logger.warning("run failed run_id=%s stage=planning error=%s", run.id, exc)
                return False
        return True

    async def _finish(self, run: Run, objective: str, history: list[HistoryMessage]) -> Run:
        """Run the tasks, then aggregate and review the result."""
        await self._execute(run, history)

        failed = [t for t in run.tasks if t.status is not TaskStatus.SUCCEEDED]
        if self._over_budget(run):
            self._stop_over_budget(run, output=None if failed else aggregate(run))
            return run
        if failed:
            detail = "; ".join(f"{t.id} {t.status}: {t.error}" for t in failed)
            run.fail(f"tasks did not succeed: {detail}")
            logger.warning("run failed run_id=%s stage=execution", run.id)
            return run

        output = aggregate(run)
        if self.reviewer is None:
            run.complete(output)
        else:
            run.start_review()
            with span("review") as review_span:
                try:
                    run.review = await self.reviewer.review(objective, output, run.citations)
                    run.review_usage = run.review.usage
                except AgentError as exc:
                    run.review_usage = exc.usage
                    review_span.fail(str(exc))
                    run.fail(f"review failed: {exc}", output=output)
                    logger.warning("run failed run_id=%s stage=review error=%s", run.id, exc)
                    return run
                finally:
                    review_span.set(
                        prompt_tokens=run.review_usage.prompt_tokens,
                        completion_tokens=run.review_usage.completion_tokens,
                    )
                review_span.set(approved=run.review.verdict.approved)
            run.complete(output)

        self._record_turn(run)
        usage = run.usage
        logger.info(
            "run completed run_id=%s tasks=%d approved=%s citations=%d "
            "prompt_tokens=%d completion_tokens=%d",
            run.id,
            len(run.tasks),
            run.review.verdict.approved if run.review else None,
            len(run.citations),
            usage.prompt_tokens,
            usage.completion_tokens,
        )
        return run

    async def _plan(self, run: Run, agent: str | None, history: list[HistoryMessage]) -> Plan:
        allowed = self.agents_for(run.tenant_id)
        if agent is not None:
            if agent in self.agents and agent not in allowed:
                raise PlanValidationError(f"agent {agent!r} is not available for this tenant")
            plan = Plan.single(agent, run.objective)
            plan.validate_for(allowed, max_tasks=self.settings.max_plan_tasks)
            return plan
        if not allowed:
            raise PlanValidationError("no agents are available for this tenant")
        plan, run.planning_usage = await self.planner.plan(
            run.objective,
            self.agents.describe(allowed, tenant_id=run.tenant_id),
            max_tasks=self.settings.max_plan_tasks,
            history=history,
        )
        return plan

    async def _execute(self, run: Run, history: list[HistoryMessage]) -> None:
        done = {task.id: asyncio.Event() for task in run.tasks}
        slots = self._semaphore()
        # Results reused from a resumed run keep their labels.
        citations = CitationRegistry(c for t in run.tasks if t.reused for c in t.citations)

        async def execute(state: TaskState) -> None:
            try:
                if state.reused:
                    return
                for dep in state.depends_on:
                    await done[dep].wait()
                blocked = [
                    d for d in state.depends_on if run.task(d).status is not TaskStatus.SUCCEEDED
                ]
                if blocked:
                    state.skip(f"dependencies did not succeed: {', '.join(blocked)}")
                    return
                async with slots:
                    if self._over_budget(run):
                        state.skip(
                            f"token budget of {self.settings.run_max_tokens} tokens used up "
                            "(RUN_MAX_TOKENS)"
                        )
                        return
                    await self._run_task(run, state, history, citations)
            finally:
                done[state.id].set()

        workers = [asyncio.create_task(execute(state)) for state in run.tasks]
        try:
            await asyncio.gather(*workers)
        except BaseException:
            # gather() does not stop the other workers when one raises or when
            # it is cancelled: stop and await them all before the caller
            # finalises the run.
            for worker in workers:
                # Cancelling twice would interrupt a worker's own cleanup
                # (wait_for waiting for the agent to stop), so skip workers
                # gather() already cancelled.
                if not worker.done() and not worker.cancelling():
                    worker.cancel()
            await asyncio.gather(*workers, return_exceptions=True)
            raise

    async def _run_task(
        self,
        run: Run,
        state: TaskState,
        history: list[HistoryMessage],
        citations: CitationRegistry,
    ) -> None:
        agent = self.agents.get(state.agent)
        inputs = [
            TaskInput(
                task_id=dep.id,
                agent=dep.agent,
                instruction=dep.instruction,
                output=dep.output or "",
                citations=dep.citations,
            )
            for dep in (run.task(d) for d in state.depends_on)
        ]
        task = AgentTask(
            task_id=state.id,
            objective=run.objective,
            instruction=state.instruction,
            inputs=inputs,
            tenant_id=run.tenant_id,
            history=history,
            run_id=run.id,
        )
        # The agent appends tool calls to this list as they happen, so they are
        # part of the task (and visible while it runs) whatever its outcome.
        # Retries reuse the same task, so the list keeps every attempt's calls.
        state.tool_calls = task.tool_calls
        state.start()
        logger.info("task started run_id=%s task=%s agent=%s", run.id, state.id, state.agent)
        timeout = self.settings.task_timeout_seconds
        with (
            use_usage_scope(task_id=state.id),
            span("task", task_id=state.id, agent=state.agent) as task_span,
        ):
            spent = Usage()  # tokens of the attempts that failed
            while True:
                state.attempts += 1
                error: AgentError | None = None
                try:
                    result = await asyncio.wait_for(agent.run(task), timeout=timeout)
                except TimeoutError:
                    state.fail(f"timed out after {timeout:g}s", usage=spent)
                except AgentError as exc:
                    error = exc
                except Exception as exc:
                    # A bug in an agent must not leave the run stuck in "running".
                    logger.exception("task crashed run_id=%s task=%s", run.id, state.id)
                    state.fail(f"unexpected error: {type(exc).__name__}: {exc}", usage=spent)
                else:
                    self._finish_task(run, state, result, inputs, citations, spent)
                if error is None:
                    break
                spent += error.usage
                if not self._should_retry(run, state, error, spent):
                    state.fail(str(error), usage=spent)
                    break
                await self._before_retry(run, state, error)
            task_span.set(
                status=state.status.value,
                model=state.model,
                attempts=state.attempts,
                prompt_tokens=state.usage.prompt_tokens,
                completion_tokens=state.usage.completion_tokens,
                tool_calls=len(state.tool_calls),
            )
            if state.status is not TaskStatus.SUCCEEDED:
                task_span.fail(state.error or state.status.value)
        if self.metrics is not None:
            latency = state.latency_ms
            self.metrics.task_finished(
                state.agent, state.status.value, latency / 1000 if latency is not None else None
            )
        logger.info(
            "task finished run_id=%s task=%s status=%s latency_ms=%.0f",
            run.id,
            state.id,
            state.status,
            state.latency_ms or 0,
        )

    def _should_retry(self, run: Run, state: TaskState, error: AgentError, spent: Usage) -> bool:
        """Whether a failed attempt is worth another one (AGENT_TASK_RETRIES).

        Only for transient provider failures, and never once the task ran a
        tool or asked for an approval (calls refused before running do not
        count), nor when the run's token budget is used up.
        """
        if state.attempts > self.settings.task_retries or not is_transient(error):
            return False
        if any(call.status is not ToolCallStatus.DENIED for call in state.tool_calls):
            return False
        budget = self.settings.run_max_tokens
        return budget is None or run.usage.total_tokens + spent.total_tokens < budget

    async def _before_retry(self, run: Run, state: TaskState, error: AgentError) -> None:
        state.retry_errors.append(str(error))
        delay = self.settings.task_retry_backoff_seconds * 2 ** (state.attempts - 1)
        logger.warning(
            "task retried run_id=%s task=%s attempt=%d delay_s=%g error=%s",
            run.id,
            state.id,
            state.attempts + 1,
            delay,
            error,
        )
        if self.metrics is not None:
            self.metrics.task_retried(state.agent)
        await asyncio.sleep(delay)

    def _finish_task(
        self,
        run: Run,
        state: TaskState,
        result: AgentResult,
        inputs: list[TaskInput],
        citations: CitationRegistry,
        spent: Usage,
    ) -> None:
        output, cited = citations.adopt(
            result.output,
            result.citations,
            inherited=(c for item in inputs for c in item.citations),
        )
        # Cited passages are returned and stored with the output, so the
        # Guardian checks them too.
        checked = "\n\n".join([output, *(c.excerpt for c in cited)])
        findings = (
            self.guardian.check_output(checked, task_id=state.id)
            if self.guardian is not None
            else []
        )
        if findings:
            # The output is dropped: it is not stored, passed on or returned.
            run.guardian_findings.extend(findings)
            state.fail(
                f"blocked by guardian: {describe_findings(findings)}", usage=spent + result.usage
            )
            if self.metrics is not None:
                self.metrics.guardian_block("output")
        else:
            state.succeed(output, model=result.model, usage=spent + result.usage, citations=cited)


def aggregate(run: Run) -> str:
    """Combine the outputs of the plan's final tasks into the run's result."""
    if run.plan is None:
        raise ValueError("run has no plan")
    final = [run.task(task_id) for task_id in run.plan.final_task_ids()]
    if len(final) == 1:
        return final[0].output or ""
    return "\n\n".join(f"## {t.id} ({t.agent})\n\n{t.output or ''}" for t in final)


def build_orchestrator(
    client: ChatClient,
    settings: OrchestrationSettings | None = None,
    *,
    guardian_policy: GuardianPolicy | None = None,
    browser_settings: BrowserSettings | None = None,
    fetcher: SafeFetcher | None = None,
    retriever: ChunkRetriever | None = None,
    memory: ConversationMemory | None = None,
    store: RunStore | None = None,
    tools: ToolExecutor | None = None,
    guardian: GuardianAgent | None = None,
    audit: AuditLog | None = None,
    metrics: Metrics | None = None,
    tenant_permissions: TenantPermissions | None = None,
    usage_meter: UsageMeter | None = None,
) -> Orchestrator:
    """An orchestrator with the built-in agents on ``client``.

    Always: the specialists, Planner, Reviewer and Guardian. The Browser agent
    only when ``browser_settings`` allows at least one domain (or a
    ``fetcher`` is given). With ``retriever`` the Researcher searches the
    tenant's documents; with ``memory`` runs can belong to conversations;
    ``store`` replaces the in-memory run store (e.g. with task memory); with
    ``tools`` the specialists get the tools granted to them. ``guardian``
    replaces the one built from ``guardian_policy`` (pass the same instance
    the tool executor uses). ``audit`` and ``metrics`` record runs (Phase 5);
    ``tenant_permissions`` limits the agents each tenant's runs may use;
    ``usage_meter`` records the tokens and cost of every run.

    Model routes (Phase 6): when ``client`` can route (a
    :class:`~app.core.llm.ModelRouter`, which has ``for_route``), each agent,
    the Planner and the Reviewer get a client bound to their own route (the
    agent's name, ``planner``, ``reviewer``), so ``MODEL_ROUTES`` can give
    them different models.
    """
    for_route = getattr(client, "for_route", None)

    def routed(route: str) -> ChatClient:
        return for_route(route) if callable(for_route) else client

    specialists = build_specialists(client, retriever=retriever, tools=tools, client_for=routed)
    if tools is not None:
        tools.check_agents([agent.name for agent in specialists])
    agents = AgentRegistry(specialists)
    if fetcher is None and browser_settings is not None and browser_settings.enabled:
        fetcher = SafeFetcher(browser_settings)
    if fetcher is not None:
        agents.register(BrowserAgent(routed("browser"), fetcher))
    return Orchestrator(
        agents,
        Planner(routed(PLANNER_ROUTE)),
        reviewer=ReviewerAgent(routed(REVIEWER_ROUTE)),
        guardian=guardian or GuardianAgent(guardian_policy),
        settings=settings,
        store=store,
        memory=memory,
        audit=audit,
        metrics=metrics,
        tenant_permissions=tenant_permissions,
        usage_meter=usage_meter,
    )
