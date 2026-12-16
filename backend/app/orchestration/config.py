"""Orchestration limits, read from environment variables.

- ``MAX_PARALLEL_AGENTS``: tasks that may run at the same time (spec default 5).
- ``MAX_PLAN_TASKS``: most tasks a plan may contain.
- ``AGENT_TASK_TIMEOUT_SECONDS``: time limit for one task.
- ``REVIEW_RESULTS``: run the Reviewer on each result (``true``/``false``).

Execution boundaries per run (Phase 5):

- ``RUN_TIMEOUT_SECONDS``: time limit for a whole run (planning, every task
  and the review). A run that reaches it fails, and its unfinished tasks are
  stopped. Default 600.
- ``RUN_MAX_TOKENS``: token budget of a run (prompt and completion tokens of
  planning, tasks and review). Checked between steps: once the run has used
  the budget, no further task or review starts and the run fails. Tasks
  already running finish, so a run can end slightly over budget. Empty: no
  budget.
- ``TRACE_MAX_SPANS``: most trace spans kept per run.

Failure recovery (Phase 5):

- ``AGENT_TASK_RETRIES``: extra attempts for a task that failed because the
  model providers were unavailable or rate limited (every model in the
  fallback chain). Other failures, such as a timeout, an unusable answer or
  a blocked output, are not retried, and neither is a task that already ran
  a tool or asked for an approval, so an action is never done twice.
  Default 1; 0 turns retries off.
- ``AGENT_TASK_RETRY_BACKOFF_SECONDS``: wait before the first retry, doubled
  for each further retry. Default 2.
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
    run_timeout_seconds: float = Field(default=600.0, gt=0)
    run_max_tokens: int | None = Field(default=None, ge=1)
    trace_max_spans: int = Field(default=500, ge=10, le=10_000)
    task_retries: int = Field(default=1, ge=0, le=5)
    task_retry_backoff_seconds: float = Field(default=2.0, ge=0, le=60)

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> OrchestrationSettings:
        env = os.environ if env is None else env
        keys = {
            "max_parallel_agents": "MAX_PARALLEL_AGENTS",
            "max_plan_tasks": "MAX_PLAN_TASKS",
            "task_timeout_seconds": "AGENT_TASK_TIMEOUT_SECONDS",
            "review_results": "REVIEW_RESULTS",
            "run_timeout_seconds": "RUN_TIMEOUT_SECONDS",
            "run_max_tokens": "RUN_MAX_TOKENS",
            "trace_max_spans": "TRACE_MAX_SPANS",
            "task_retries": "AGENT_TASK_RETRIES",
            "task_retry_backoff_seconds": "AGENT_TASK_RETRY_BACKOFF_SECONDS",
        }
        values = {
            field: value for field, key in keys.items() if (value := env.get(key, "").strip())
        }
        return cls.model_validate(values)
