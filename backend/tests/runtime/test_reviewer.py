import asyncio

import pytest

from app.agents import AgentError, ReviewerAgent
from app.core.llm import AllModelsFailedError, RateLimitError, Usage

from .conftest import ScriptedClient


def test_approved_verdict():
    client = ScriptedClient(['{"approved": true, "summary": "Complete.", "issues": []}'])

    review = asyncio.run(ReviewerAgent(client).review("Do X", "X done"))

    assert review.verdict.approved is True
    assert review.verdict.summary == "Complete."
    assert review.model == "mock/m1"
    request = client.requests[0][0]
    assert request.temperature == 0.0
    assert "Do X" in request.messages[1].content
    assert "<result>\nX done\n</result>" in request.messages[1].content


def test_rejected_verdict_keeps_issues():
    client = ScriptedClient(
        ['```json\n{"approved": false, "issues": ["missing deadline", "invented figure"]}\n```']
    )

    review = asyncio.run(ReviewerAgent(client).review("o", "r"))

    assert review.verdict.approved is False
    assert review.verdict.issues == ["missing deadline", "invented figure"]


def test_unparseable_verdict_is_an_agent_error():
    with pytest.raises(AgentError, match="invalid verdict"):
        asyncio.run(ReviewerAgent(ScriptedClient(["looks good to me"])).review("o", "r"))


def test_llm_failure_is_an_agent_error():
    client = ScriptedClient([RateLimitError("openai", "slow down")])
    with pytest.raises(AgentError, match="reviewer"):
        asyncio.run(ReviewerAgent(client).review("o", "r"))


def test_tokens_of_failed_empty_answers_are_kept_by_the_reviewer():
    client = ScriptedClient([AllModelsFailedError([], usage=Usage(completion_tokens=3))])
    with pytest.raises(AgentError) as info:
        asyncio.run(ReviewerAgent(client).review("o", "r"))
    assert info.value.usage.completion_tokens == 3
