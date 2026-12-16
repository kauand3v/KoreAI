"""Execution plans: a set of tasks, each assigned to one agent, with dependencies."""

from __future__ import annotations

from collections.abc import Collection

from pydantic import BaseModel, Field, field_validator


class PlanValidationError(ValueError):
    """The plan cannot be executed as written."""


class PlannedTask(BaseModel):
    id: str = Field(min_length=1, max_length=64)
    agent: str = Field(min_length=1)
    instruction: str = Field(min_length=1)
    depends_on: list[str] = Field(default_factory=list)

    @field_validator("id", "agent", "instruction")
    @classmethod
    def _strip(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("must not be blank")
        return value


class Plan(BaseModel):
    tasks: list[PlannedTask] = Field(min_length=1)

    @classmethod
    def single(cls, agent: str, instruction: str, task_id: str = "task-1") -> Plan:
        """A one-task plan, used for single-agent execution."""
        return cls(tasks=[PlannedTask(id=task_id, agent=agent, instruction=instruction)])

    def task(self, task_id: str) -> PlannedTask:
        for task in self.tasks:
            if task.id == task_id:
                return task
        raise KeyError(task_id)

    def final_task_ids(self) -> list[str]:
        """Tasks no other task depends on: their outputs form the final result."""
        needed = {dep for task in self.tasks for dep in task.depends_on}
        return [task.id for task in self.tasks if task.id not in needed]

    def validate_for(self, agents: Collection[str], *, max_tasks: int) -> None:
        """Check the plan can run with ``agents`` within ``max_tasks``.

        Rejects: too many tasks, duplicate ids, unknown agents, dependencies on
        missing tasks or on the task itself, and dependency cycles.
        """
        if len(self.tasks) > max_tasks:
            raise PlanValidationError(f"plan has {len(self.tasks)} tasks, the limit is {max_tasks}")
        ids = [task.id for task in self.tasks]
        if duplicates := sorted({i for i in ids if ids.count(i) > 1}):
            raise PlanValidationError(f"duplicate task ids: {', '.join(duplicates)}")
        known = set(ids)
        for task in self.tasks:
            if task.agent not in agents:
                raise PlanValidationError(
                    f"task {task.id!r} uses unknown agent {task.agent!r} "
                    f"(available: {', '.join(sorted(agents))})"
                )
            for dep in task.depends_on:
                if dep == task.id:
                    raise PlanValidationError(f"task {task.id!r} depends on itself")
                if dep not in known:
                    raise PlanValidationError(f"task {task.id!r} depends on unknown task {dep!r}")
        self._check_acyclic()

    def _check_acyclic(self) -> None:
        # Kahn's algorithm: if some tasks never reach zero pending dependencies,
        # they are part of a cycle.
        pending = {task.id: set(task.depends_on) for task in self.tasks}
        ready = [task_id for task_id, deps in pending.items() if not deps]
        done = 0
        while ready:
            current = ready.pop()
            done += 1
            for task_id, deps in pending.items():
                if current in deps:
                    deps.remove(current)
                    if not deps:
                        ready.append(task_id)
        if done != len(self.tasks):
            stuck = sorted(task_id for task_id, deps in pending.items() if deps)
            raise PlanValidationError(f"dependency cycle between tasks: {', '.join(stuck)}")
