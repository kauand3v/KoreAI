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
            "UNRELATED": "x",
        }
    )
    assert settings.max_parallel_agents == 2
    assert settings.max_plan_tasks == 4
    assert settings.task_timeout_seconds == 30
    assert settings.review_results is False


@pytest.mark.parametrize(
    "env", [{"MAX_PARALLEL_AGENTS": "0"}, {"AGENT_TASK_TIMEOUT_SECONDS": "-1"}]
)
def test_rejects_invalid_limits(env):
    with pytest.raises(ValidationError):
        OrchestrationSettings.from_env(env)
