import asyncio
import json

import pytest

from app.core.llm import AllModelsFailedError, ProviderUnavailableError, Usage
from app.orchestration import Planner, PlanningError

from .conftest import ScriptedClient

AGENTS = [("analyst", "Analyses data."), ("creative", "Writes text.")]

VALID = json.dumps(
    {
        "tasks": [
            {"id": "analyse", "agent": "analyst", "instruction": "Analyse", "depends_on": []},
            {"id": "write", "agent": "creative", "instruction": "Write", "depends_on": ["analyse"]},
        ]
    }
)


def test_returns_validated_plan_and_prompts_with_agents():
    client = ScriptedClient([VALID])
    planner = Planner(client, model="openai/gpt-4o-mini")

    plan, usage = asyncio.run(planner.plan("Report on Q2", AGENTS, max_tasks=4))

    assert [t.id for t in plan.tasks] == ["analyse", "write"]
    request, model = client.requests[0]
    assert model == "openai/gpt-4o-mini"
    system = request.messages[0].content
    assert "- analyst: Analyses data." in system
    assert "- creative: Writes text." in system
    assert "at most 4 tasks" in system
    assert "Report on Q2" in request.messages[1].content
    assert usage.total_tokens == 15


def test_retries_once_with_the_validation_error():
    bad = json.dumps({"tasks": [{"id": "x", "agent": "browser", "instruction": "Scrape"}]})
    client = ScriptedClient([bad, VALID])
    planner = Planner(client)

    plan, usage = asyncio.run(planner.plan("o", AGENTS, max_tasks=4))

    assert len(plan.tasks) == 2
    retry = client.requests[1][0].messages
    assert retry[-2].role == "assistant" and retry[-2].content == bad
    assert "unknown agent 'browser'" in retry[-1].content
    assert usage.total_tokens == 30  # both attempts are counted


def test_gives_up_after_max_attempts():
    client = ScriptedClient(["not json", "still not json"])

    with pytest.raises(PlanningError, match="after 2 attempt") as info:
        asyncio.run(Planner(client).plan("o", AGENTS, max_tasks=4))
    assert len(client.requests) == 2
    assert info.value.usage.total_tokens == 30


def test_llm_failure_is_planning_error():
    client = ScriptedClient([ProviderUnavailableError("ollama", "down")])
    with pytest.raises(PlanningError, match="down"):
        asyncio.run(Planner(client).plan("o", AGENTS, max_tasks=4))


def test_tokens_of_failed_empty_answers_count_in_the_planning_error():
    client = ScriptedClient(
        ["not json", AllModelsFailedError([], usage=Usage(prompt_tokens=7, completion_tokens=3))]
    )
    with pytest.raises(PlanningError) as info:
        asyncio.run(Planner(client).plan("o", AGENTS, max_tasks=4))
    # 15 for the invalid plan, 10 for the empty answers before the failure.
    assert info.value.usage.total_tokens == 25


def test_needs_agents_and_attempts():
    with pytest.raises(PlanningError, match="no agents"):
        asyncio.run(Planner(ScriptedClient()).plan("o", [], max_tasks=4))
    with pytest.raises(ValueError):
        Planner(ScriptedClient(), max_attempts=0)
