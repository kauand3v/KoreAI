import pytest
from pydantic import ValidationError

from app.orchestration import OrchestrationSettings


def test_defaults():
    settings = OrchestrationSettings.from_env({})
    assert settings == OrchestrationSettings()
    assert settings.max_parallel_agents == 5  # spec default for MAX_PARALLEL_AGENTS


def test_reads_env():
    settings = OrchestrationSettings.from_env(
        {
            "MAX_PARALLEL_AGENTS": "2",
            "MAX_PLAN_TASKS": "4",
            "AGENT_TASK_TIMEOUT_SECONDS": "30",
            "REVIEW_RESULTS": "false",
            "AGENT_TASK_RETRIES": "3",
            "AGENT_TASK_RETRY_BACKOFF_SECONDS": "0.5",
            "UNRELATED": "x",
        }
    )
    assert settings.max_parallel_agents == 2
    assert settings.max_plan_tasks == 4
    assert settings.task_timeout_seconds == 30
    assert settings.review_results is False
    assert settings.task_retries == 3
    assert settings.task_retry_backoff_seconds == 0.5


def test_task_retries_default_to_one_and_can_be_turned_off():
    assert OrchestrationSettings().task_retries == 1
    assert OrchestrationSettings.from_env({"AGENT_TASK_RETRIES": "0"}).task_retries == 0


@pytest.mark.parametrize(
    "env",
    [
        {"MAX_PARALLEL_AGENTS": "0"},
        {"AGENT_TASK_TIMEOUT_SECONDS": "-1"},
        {"AGENT_TASK_RETRIES": "-1"},
        {"AGENT_TASK_RETRIES": "6"},
        {"AGENT_TASK_RETRY_BACKOFF_SECONDS": "-1"},
    ],
)
def test_rejects_invalid_limits(env):
    with pytest.raises(ValidationError):
        OrchestrationSettings.from_env(env)
