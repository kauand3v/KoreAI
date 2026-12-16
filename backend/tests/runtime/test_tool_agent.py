"""Agents with tools: the tool loop, limits, approvals, records on runs. LLM and tools mocked."""

import asyncio
import json

import pytest

from app.agents import AgentError, AgentRegistry, AgentTask, KnowledgeAgent, LLMAgent
from app.agents.llm_agent import TOOLS_NOTICE
from app.core.llm import (
    AllModelsFailedError,
    ChatResponse,
    ProviderUnavailableError,
    ToolCall,
    Usage,
)
from app.orchestration import (
    OrchestrationSettings,
    Orchestrator,
    Planner,
    RunStatus,
    TaskStatus,
    build_orchestrator,
)
from app.tools import ToolAccess, ToolCallStatus, ToolLimits
from tests.tools.conftest import EchoTool, make_executor

from .conftest import ScriptedClient

APPROVED = '{"approved": true, "summary": "ok", "issues": []}'


def tool_reply(*calls: tuple[str, dict], content: str = "") -> ChatResponse:
    return ChatResponse(
        content=content,
        provider="mock",
        model="m1",
        usage=Usage(prompt_tokens=10, completion_tokens=5),
        tool_calls=[ToolCall(id=f"c{i}", name=n, arguments=a) for i, (n, a) in enumerate(calls)],
    )


def task(**values) -> AgentTask:
    return AgentTask(task_id="t1", objective="o", instruction="i", run_id="run-1", **values)


def agent_with(tools, grants, client, **limits):
    executor = make_executor(tools, grants, limits=ToolLimits(**limits) if limits else None)
    return LLMAgent(
        "analyst", "d", f"prompt\n{TOOLS_NOTICE}", client, toolbox=executor.toolbox("analyst")
    )


def test_the_agent_calls_tools_and_answers_with_their_results():
    tool = EchoTool()
    client = ScriptedClient([tool_reply(("demo__echo", {"text": "hi"})), "final answer"])
    agent = agent_with([tool], {"analyst": ["demo.echo"]}, client)
    t = task(tenant_id="acme")

    result = asyncio.run(agent.run(t))

    assert result.output == "final answer"
    assert result.usage == Usage(prompt_tokens=20, completion_tokens=10)
    assert tool.calls == [{"text": "hi"}]
    (record,) = t.tool_calls
    assert record.status is ToolCallStatus.EXECUTED and record.tool == "demo.echo"

    first, second = (request for request, _ in client.requests)
    assert [d.name for d in first.tools] == ["demo__echo"]
    assistant, tool_message = second.messages[-2:]
    assert assistant.role == "assistant" and assistant.tool_calls[0].name == "demo__echo"
    assert tool_message.role == "tool" and tool_message.tool_call_id == "c0"
    assert json.loads(tool_message.content)["status"] == "executed"


def test_calls_beyond_the_limit_are_refused_and_the_loop_ends():
    tool = EchoTool()
    keep_calling = [tool_reply(("demo__echo", {"text": "x"}), ("demo__echo", {"text": "y"}))] * 10
    client = ScriptedClient(keep_calling)
    agent = agent_with([tool], {"analyst": ["demo.echo"]}, client, max_calls_per_task=3)
    t = task()

    with pytest.raises(AgentError, match="no final answer after 3 tool calls") as info:
        asyncio.run(agent.run(t))

    assert len(tool.calls) == 3
    denied = [r for r in t.tool_calls if r.status is ToolCallStatus.DENIED]
    assert denied and all("limit reached" in r.error for r in denied)
    assert denied[0].tool == "demo.echo"
    assert info.value.usage.prompt_tokens == 50  # 5 rounds counted


def test_a_held_action_is_reported_as_awaiting_approval():
    send = EchoTool("demo.send", access=ToolAccess.WRITE)
    client = ScriptedClient(
        [tool_reply(("demo__send", {"text": "hello"})), "The message awaits approval."]
    )
    agent = agent_with([send], {"analyst": ["demo.send"]}, client)
    t = task()

    asyncio.run(agent.run(t))

    assert send.calls == []
    assert t.tool_calls[0].status is ToolCallStatus.PENDING_APPROVAL
    tool_message = client.requests[1][0].messages[-1]
    assert "NOT been done" in tool_message.content


def test_llm_errors_in_the_loop_keep_usage_and_records():
    tool = EchoTool()
    client = ScriptedClient(
        [tool_reply(("demo__echo", {"text": "x"})), ProviderUnavailableError("mock", "down")]
    )
    agent = agent_with([tool], {"analyst": ["demo.echo"]}, client)
    t = task()

    with pytest.raises(AgentError, match="LLM call failed") as info:
        asyncio.run(agent.run(t))

    assert info.value.usage.prompt_tokens == 10
    assert len(t.tool_calls) == 1


def test_tokens_of_failed_empty_answers_are_kept():
    # Every model answered empty: the router's error carries the billed tokens.
    client = ScriptedClient([AllModelsFailedError([], usage=Usage(prompt_tokens=7))])
    agent = LLMAgent("analyst", "d", "prompt", client)

    with pytest.raises(AgentError, match="LLM call failed") as info:
        asyncio.run(agent.run(task()))

    assert info.value.usage.prompt_tokens == 7


def test_agents_without_tools_make_one_plain_call():
    client = ScriptedClient(["answer"])
    agent = LLMAgent("analyst", "d", "prompt", client)

    asyncio.run(agent.run(task()))

    ((request, _),) = client.requests
    assert request.tools == []


def runtime(executor, client, **settings):
    return build_orchestrator(
        client, OrchestrationSettings(review_results=False, **settings), tools=executor
    )


def test_build_orchestrator_gives_each_agent_its_granted_tools():
    tools = [EchoTool("crm.find"), EchoTool("slack.post", access=ToolAccess.WRITE)]
    executor = make_executor(tools, {"analyst": ["crm.*"], "creative": ["slack.post"]})
    orch = runtime(executor, ScriptedClient())

    analyst, creative, developer = (
        orch.agents.get(n) for n in ("analyst", "creative", "developer")
    )
    assert [t.name for t in analyst.toolbox.tools] == ["crm.find"]
    assert [t.name for t in creative.toolbox.tools] == ["slack.post"]
    assert developer.toolbox is None
    assert "Tools: crm.find (read: Echo the text back.)" in analyst.description
    assert "needs approval" in creative.description
    assert (
        TOOLS_NOTICE in analyst.system_prompt and "You have no tools" not in analyst.system_prompt
    )
    assert (
        TOOLS_NOTICE not in developer.system_prompt
        and "You have no tools" in developer.system_prompt
    )


def test_grants_to_agents_that_cannot_use_tools_fail_at_startup():
    executor = make_executor([EchoTool()], {"browser": ["demo.echo"]})
    with pytest.raises(ValueError, match="'browser', which cannot use tools"):
        runtime(executor, ScriptedClient())


def test_the_researcher_with_documents_can_also_have_tools():
    class NoDocs:
        async def retrieve(self, tenant_id, query, *, top_k=None):
            return []

    tool = EchoTool()
    executor = make_executor([tool], {"researcher": ["demo.echo"]})
    client = ScriptedClient([tool_reply(("demo__echo", {"text": "q"})), "found it"])
    orch = build_orchestrator(
        client, OrchestrationSettings(review_results=False), tools=executor, retriever=NoDocs()
    )
    researcher = orch.agents.get("researcher")
    assert isinstance(researcher, KnowledgeAgent)
    assert TOOLS_NOTICE in researcher.system_prompt
    assert "You have no tools" not in researcher.system_prompt

    run = asyncio.run(orch.run("Look it up", agent="researcher", tenant_id="acme"))

    assert run.status is RunStatus.COMPLETED and run.output == "found it"
    assert tool.calls == [{"text": "q"}]


def test_the_planner_sees_which_agent_has_which_tools():
    executor = make_executor([EchoTool("crm.find")], {"analyst": ["crm.find"]})
    planner_client = ScriptedClient(["not json", "still not json"])
    orch = runtime(executor, planner_client)

    asyncio.run(orch.run("Who is the contact at Acme?"))

    prompt = "\n".join(m.content for m in planner_client.requests[0][0].messages)
    assert "- analyst: " in prompt and "Tools: crm.find (read" in prompt


def test_runs_record_tool_calls_and_approval_requests():
    find, send = EchoTool("crm.find"), EchoTool("crm.send", access=ToolAccess.WRITE)
    executor = make_executor([find, send], {"analyst": ["crm.*"]})
    client = ScriptedClient(
        [
            tool_reply(("crm__find", {"text": "acme"}), ("crm__send", {"text": "hello"})),
            "Found Acme; the e-mail awaits approval.",
        ]
    )
    orch = runtime(executor, client)

    run = asyncio.run(orch.run("Find Acme and e-mail them", agent="analyst", tenant_id="acme"))

    assert run.status is RunStatus.COMPLETED
    calls = run.tasks[0].tool_calls
    assert [c.status for c in calls] == [ToolCallStatus.EXECUTED, ToolCallStatus.PENDING_APPROVAL]
    assert run.approval_requests == [calls[1].approval_id]
    approval = executor.approvals.get(calls[1].approval_id, tenant_id="acme")
    assert (approval.run_id, approval.task_id, approval.agent) == (run.id, "task-1", "analyst")
    assert run.model_dump(mode="json")["approval_requests"] == run.approval_requests


def test_tool_calls_are_kept_when_the_task_times_out():
    async def hang(arguments):
        await asyncio.sleep(10)

    fast, slow = EchoTool("demo.fast"), EchoTool("demo.slow", behaviour=hang)
    executor = make_executor([fast, slow], {"analyst": ["demo.*"]})
    client = ScriptedClient(
        [tool_reply(("demo__fast", {"text": "a"})), tool_reply(("demo__slow", {"text": "b"}))]
    )
    orch = Orchestrator(
        AgentRegistry([LLMAgent("analyst", "d", "p", client, toolbox=executor.toolbox("analyst"))]),
        Planner(ScriptedClient()),
        settings=OrchestrationSettings(task_timeout_seconds=0.2, review_results=False),
    )

    run = asyncio.run(orch.run("o", agent="analyst"))

    state = run.tasks[0]
    assert state.status is TaskStatus.FAILED and "timed out" in state.error
    assert [c.tool for c in state.tool_calls] == ["demo.fast"]
    assert state.tool_calls[0].status is ToolCallStatus.EXECUTED


def test_guardian_blocked_output_keeps_the_record_of_actions():
    tool = EchoTool()
    executor = make_executor([tool], {"analyst": ["demo.echo"]})
    client = ScriptedClient([tool_reply(("demo__echo", {"text": "x"})), "this is forbidden"])
    orch = build_orchestrator(
        client,
        OrchestrationSettings(review_results=False),
        tools=executor,
        guardian=executor.guard,
    )

    run = asyncio.run(orch.run("o", agent="analyst"))

    assert run.status is RunStatus.FAILED and "blocked by guardian" in run.error
    assert len(run.tasks[0].tool_calls) == 1
