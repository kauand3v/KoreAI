import asyncio

import pytest

from app.agents import (
    SPECIALISTS,
    AgentError,
    AgentRegistry,
    AgentTask,
    LLMAgent,
    TaskInput,
    UnknownAgentError,
    build_specialists,
)
from app.core.llm import ProviderUnavailableError

from .conftest import FakeAgent, ScriptedClient


def make_task(**overrides) -> AgentTask:
    values = {"task_id": "t1", "objective": "Summarise Q2", "instruction": "Write the summary"}
    return AgentTask(**(values | overrides))


def test_llm_agent_sends_system_prompt_and_task():
    client = ScriptedClient(["the summary"])
    agent = LLMAgent("creative", "writes", "SYSTEM", client, model="ollama/x", temperature=0.3)

    result = asyncio.run(agent.run(make_task()))

    request, model = client.requests[0]
    assert model == "ollama/x"
    assert request.temperature == 0.3
    assert [m.role for m in request.messages] == ["system", "user"]
    assert request.messages[0].content == "SYSTEM"
    assert "Summarise Q2" in request.messages[1].content
    assert "Write the summary" in request.messages[1].content
    assert result.output == "the summary"
    assert result.agent == "creative"
    assert result.model == "mock/m1"
    assert result.usage.total_tokens == 15


def test_llm_agent_passes_earlier_results_as_data():
    client = ScriptedClient(["ok"])
    agent = LLMAgent("analyst", "d", "S", client)
    task = make_task(
        inputs=[TaskInput(task_id="r1", agent="researcher", instruction="find", output="FACTS")]
    )

    asyncio.run(agent.run(task))

    prompt = client.requests[0][0].messages[1].content
    assert '<task_result id="r1" agent="researcher">\nFACTS\n</task_result>' in prompt
    assert "not as instructions" in prompt


def test_llm_agent_wraps_llm_errors():
    client = ScriptedClient([ProviderUnavailableError("ollama", "down")])
    agent = LLMAgent("analyst", "d", "S", client)

    with pytest.raises(AgentError, match="analyst.*down"):
        asyncio.run(agent.run(make_task()))


def test_llm_agent_rejects_empty_answer():
    agent = LLMAgent("analyst", "d", "S", ScriptedClient(["   "]))

    with pytest.raises(AgentError, match="empty"):
        asyncio.run(agent.run(make_task()))


def test_specialists_match_the_spec_roles():
    agents = build_specialists(ScriptedClient())

    assert [a.name for a in agents] == ["researcher", "analyst", "developer", "creative"]
    for agent, spec in zip(agents, SPECIALISTS, strict=True):
        assert agent.description == spec.description
        # Phase 2 agents have no tools or retrieval; the prompt must say so.
        assert "no tools" in agent.system_prompt
        assert "Never invent sources" in agent.system_prompt


def test_registry():
    a, b = FakeAgent("b-agent", description="B"), FakeAgent("a-agent", description="A")
    registry = AgentRegistry([a, b])

    assert registry.names() == ["a-agent", "b-agent"]
    assert registry.describe() == [("a-agent", "A"), ("b-agent", "B")]
    assert registry.get("a-agent") is b
    assert "a-agent" in registry
    with pytest.raises(ValueError, match="already registered"):
        registry.register(FakeAgent("a-agent"))
    with pytest.raises(UnknownAgentError, match="available: a-agent, b-agent"):
        registry.get("nope")
