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
"""

from __future__ import annotations

import asyncio
import logging

from app.agents import (
    AgentError,
    AgentRegistry,
    AgentTask,
    ChatClient,
    ReviewerAgent,
    TaskInput,
    build_specialists,
)

from .config import OrchestrationSettings
from .plan import Plan, PlanValidationError
from .planner import Planner, PlanningError
from .state import InMemoryRunStore, Run, TaskState, TaskStatus

logger = logging.getLogger(__name__)


class Orchestrator:
    def __init__(
        self,
        agents: AgentRegistry,
        planner: Planner,
        *,
        reviewer: ReviewerAgent | None = None,
        settings: OrchestrationSettings | None = None,
        store: InMemoryRunStore | None = None,
    ):
        self.agents = agents
        self.planner = planner
        self.settings = settings or OrchestrationSettings()
        self.reviewer = reviewer if self.settings.review_results else None
        self.store = store or InMemoryRunStore()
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

    async def run(self, objective: str, *, agent: str | None = None) -> Run:
        """Execute ``objective`` and return the finished run.

        Errors from planning, agents or the review are recorded on the run
        (``status == "failed"``), not raised. If the call is cancelled, or an
        unexpected error escapes, every task worker has stopped and the stored
        run and its unfinished tasks are marked failed before the exception
        propagates, so no run is left in an active state.
        """
        objective = objective.strip()
        if not objective:
            raise ValueError("objective must not be empty")
        run = Run(objective=objective)
        self.store.save(run)
        logger.info("run started run_id=%s mode=%s", run.id, "single" if agent else "planned")
        try:
            return await self._drive(run, agent)
        except asyncio.CancelledError:
            run.abort("cancelled")
            logger.warning("run cancelled run_id=%s", run.id)
            raise
        except Exception as exc:
            run.abort(f"internal error: {type(exc).__name__}")
            logger.exception("run crashed run_id=%s", run.id)
            raise

    async def _drive(self, run: Run, agent: str | None) -> Run:
        objective = run.objective
        try:
            plan = await self._plan(run, agent)
        except (PlanningError, PlanValidationError) as exc:
            if isinstance(exc, PlanningError):
                run.planning_usage = exc.usage
            run.fail(f"planning failed: {exc}")
            logger.warning("run failed run_id=%s stage=planning error=%s", run.id, exc)
            return run

        run.start(plan)
        await self._execute(run)

        failed = [t for t in run.tasks if t.status is not TaskStatus.SUCCEEDED]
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
            try:
                run.review = await self.reviewer.review(objective, output)
                run.review_usage = run.review.usage
            except AgentError as exc:
                run.review_usage = exc.usage
                run.fail(f"review failed: {exc}", output=output)
                logger.warning("run failed run_id=%s stage=review error=%s", run.id, exc)
                return run
            run.complete(output)

        usage = run.usage
        logger.info(
            "run completed run_id=%s tasks=%d approved=%s prompt_tokens=%d completion_tokens=%d",
            run.id,
            len(run.tasks),
            run.review.verdict.approved if run.review else None,
            usage.prompt_tokens,
            usage.completion_tokens,
        )
        return run

    async def _plan(self, run: Run, agent: str | None) -> Plan:
        if agent is not None:
            plan = Plan.single(agent, run.objective)
            plan.validate_for(self.agents.names(), max_tasks=self.settings.max_plan_tasks)
            return plan
        plan, run.planning_usage = await self.planner.plan(
            run.objective, self.agents.describe(), max_tasks=self.settings.max_plan_tasks
        )
        return plan

    async def _execute(self, run: Run) -> None:
        done = {task.id: asyncio.Event() for task in run.tasks}
        slots = self._semaphore()

        async def execute(state: TaskState) -> None:
            try:
                for dep in state.depends_on:
                    await done[dep].wait()
                blocked = [
                    d for d in state.depends_on if run.task(d).status is not TaskStatus.SUCCEEDED
                ]
                if blocked:
                    state.skip(f"dependencies did not succeed: {', '.join(blocked)}")
                    return
                async with slots:
                    await self._run_task(run, state)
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

    async def _run_task(self, run: Run, state: TaskState) -> None:
        agent = self.agents.get(state.agent)
        task = AgentTask(
            task_id=state.id,
            objective=run.objective,
            instruction=state.instruction,
            inputs=[
                TaskInput(
                    task_id=dep.id,
                    agent=dep.agent,
                    instruction=dep.instruction,
                    output=dep.output or "",
                )
                for dep in (run.task(d) for d in state.depends_on)
            ],
        )
        state.start()
        logger.info("task started run_id=%s task=%s agent=%s", run.id, state.id, state.agent)
        timeout = self.settings.task_timeout_seconds
        try:
            result = await asyncio.wait_for(agent.run(task), timeout=timeout)
        except TimeoutError:
            state.fail(f"timed out after {timeout:g}s")
        except AgentError as exc:
            state.fail(str(exc), usage=exc.usage)
        except Exception as exc:
            # A bug in an agent must not leave the run stuck in "running".
            logger.exception("task crashed run_id=%s task=%s", run.id, state.id)
            state.fail(f"unexpected error: {type(exc).__name__}: {exc}")
        else:
            state.succeed(result.output, model=result.model, usage=result.usage)
        logger.info(
            "task finished run_id=%s task=%s status=%s latency_ms=%.0f",
            run.id,
            state.id,
            state.status,
            state.latency_ms or 0,
        )


def aggregate(run: Run) -> str:
    """Combine the outputs of the plan's final tasks into the run's result."""
    if run.plan is None:
        raise ValueError("run has no plan")
    final = [run.task(task_id) for task_id in run.plan.final_task_ids()]
    if len(final) == 1:
        return final[0].output or ""
    return "\n\n".join(f"## {t.id} ({t.agent})\n\n{t.output or ''}" for t in final)


def build_orchestrator(
    client: ChatClient, settings: OrchestrationSettings | None = None
) -> Orchestrator:
    """An orchestrator with the built-in specialists, Planner and Reviewer on ``client``."""
    return Orchestrator(
        AgentRegistry(build_specialists(client)),
        Planner(client),
        reviewer=ReviewerAgent(client),
        settings=settings,
    )
