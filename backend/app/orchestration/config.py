"""Orchestration limits, read from environment variables.

- ``MAX_PARALLEL_AGENTS``: tasks that may run at the same time (spec default 5).
- ``MAX_PLAN_TASKS``: most tasks a plan may contain.
- ``AGENT_TASK_TIMEOUT_SECONDS``: time limit for one task.
- ``REVIEW_RESULTS``: run the Reviewer on each result (``true``/``false``).
"""

from __future__ import annotations

import os
from collections.abc import Mapping

from pydantic import BaseModel, Field


class OrchestrationSettings(BaseModel):
    max_parallel_agents: int = Field(default=5, ge=1)
    max_plan_tasks: int = Field(default=8, ge=1)
    task_timeout_seconds: float = Field(default=120.0, gt=0)
    review_results: bool = True

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> OrchestrationSettings:
        env = os.environ if env is None else env
        keys = {
            "max_parallel_agents": "MAX_PARALLEL_AGENTS",
            "max_plan_tasks": "MAX_PLAN_TASKS",
            "task_timeout_seconds": "AGENT_TASK_TIMEOUT_SECONDS",
            "review_results": "REVIEW_RESULTS",
        }
        values = {
            field: value for field, key in keys.items() if (value := env.get(key, "").strip())
        }
        return cls.model_validate(values)
