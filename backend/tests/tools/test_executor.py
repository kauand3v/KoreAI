"""The execution boundary: permissions, schema, Guardian, approval, timeout, result size."""

import asyncio
import json

import pytest

from app.core.llm import ToolCall
from app.tools import ApprovalStatus, ToolAccess, ToolCallStatus, ToolError, ToolLimits

from .conftest import EchoTool, call, context, make_executor

SLACK_TOKEN = "xoxb-" + "1" * 12 + "-abcdefghijkl"


def run(coro):
    return asyncio.run(coro)


def test_a_granted_read_tool_runs_and_its_result_goes_to_the_model():
    tool = EchoTool()
    executor = make_executor([tool], {"analyst": ["demo.echo"]})

    record = run(executor.call(call(text="hi"), context()))

    assert record.status is ToolCallStatus.EXECUTED
    assert tool.calls == [{"text": "hi"}]
    assert json.loads(record.result) == {"echo": {"text": "hi"}}
    assert json.loads(record.for_model())["status"] == "executed"
    assert record.tool == "demo.echo"


@pytest.mark.parametrize(
    ("agent", "name"),
    [("creative", "demo__echo"), ("analyst", "demo__other"), ("analyst", "unknown__tool")],
)
def test_tools_not_granted_to_the_agent_are_denied(agent, name):
    tool, other = EchoTool(), EchoTool("demo.other")
    executor = make_executor([tool, other], {"analyst": ["demo.echo"], "creative": []})

    record = run(executor.call(call(name, text="hi"), context(agent)))

    assert record.status is ToolCallStatus.DENIED
    assert "not available to this agent" in record.error
    assert tool.calls == other.calls == []


def test_invalid_arguments_are_denied_with_the_problem():
    tool = EchoTool()
    executor = make_executor([tool], {"analyst": ["demo.echo"]})

    missing = run(executor.call(call(), context()))
    extra = run(executor.call(call(text="hi", admin=True), context()))
    not_object = run(
        executor.call(ToolCall(id="c", name="demo__echo", invalid_arguments="{x"), context())
    )

    assert (
        missing.status is ToolCallStatus.DENIED and "'text' is a required property" in missing.error
    )
    assert "Additional properties" in extra.error
    assert not_object.error == "arguments are not a JSON object"
    assert tool.calls == []


def test_guardian_blocks_secrets_in_arguments_and_does_not_store_them():
    tool = EchoTool()
    executor = make_executor([tool], {"analyst": ["demo.echo"]})

    record = run(executor.call(call(text=f"token {SLACK_TOKEN}"), context()))

    assert record.status is ToolCallStatus.DENIED
    assert record.error.startswith("blocked by guardian: tool call contains what looks like")
    assert record.arguments == {} and record.arguments_withheld
    assert SLACK_TOKEN not in record.model_dump_json()
    assert tool.calls == []


def test_guardian_withholds_results_with_secrets_or_blocked_patterns():
    async def leak(arguments):
        return {"text": f"key {SLACK_TOKEN}"}

    async def forbidden(arguments):
        return "this is forbidden content"

    executor = make_executor(
        [EchoTool(behaviour=leak), EchoTool("demo.other", behaviour=forbidden)],
        {"analyst": ["demo.*"]},
    )

    leaked = run(executor.call(call(text="x"), context()))
    blocked = run(executor.call(call("demo__other", text="x"), context()))

    for record in (leaked, blocked):
        assert record.status is ToolCallStatus.EXECUTED  # the action happened...
        assert record.result is None and record.result_withheld  # ...the model does not see it
        assert record.error.startswith("result withheld by guardian")
    assert SLACK_TOKEN not in leaked.model_dump_json()


def test_tool_errors_and_crashes_are_failures_not_exceptions():
    async def refuse(arguments):
        raise ToolError("HTTP 404 from crm: not found")

    async def crash(arguments):
        raise KeyError("bug")

    async def leak_in_error(arguments):
        raise ToolError(f"HTTP 500: {SLACK_TOKEN}")

    executor = make_executor(
        [
            EchoTool("demo.refuse", behaviour=refuse),
            EchoTool("demo.crash", behaviour=crash),
            EchoTool("demo.leak", behaviour=leak_in_error),
        ],
        {"analyst": ["demo.*"]},
    )

    refused = run(executor.call(call("demo__refuse", text="x"), context()))
    crashed = run(executor.call(call("demo__crash", text="x"), context()))
    leaked = run(executor.call(call("demo__leak", text="x"), context()))

    assert (
        refused.status is ToolCallStatus.FAILED and refused.error == "HTTP 404 from crm: not found"
    )
    assert crashed.status is ToolCallStatus.FAILED and crashed.error == "unexpected error: KeyError"
    assert leaked.error.startswith("error withheld by guardian")


def test_tool_calls_have_a_time_limit():
    async def hang(arguments):
        await asyncio.sleep(10)

    executor = make_executor(
        [EchoTool(behaviour=hang)],
        {"analyst": ["demo.echo"]},
        limits=ToolLimits(timeout_seconds=0.01),
    )

    record = run(executor.call(call(text="x"), context()))

    assert record.status is ToolCallStatus.FAILED
    assert "timed out" in record.error and "may or may not have happened" in record.error


def test_long_results_are_truncated():
    async def big(arguments):
        return "x" * 5000

    executor = make_executor(
        [EchoTool(behaviour=big)],
        {"analyst": ["demo.echo"]},
        limits=ToolLimits(max_result_chars=300),
    )

    record = run(executor.call(call(text="x"), context()))

    assert record.result.startswith('"xxx')
    assert record.result.endswith("[truncated: result had 5002 characters]")


def test_write_tools_are_held_for_approval_and_not_run():
    tool = EchoTool("demo.send", access=ToolAccess.WRITE)
    executor = make_executor([tool], {"analyst": ["demo.send"]})

    record = run(executor.call(call("demo__send", text="hello"), context(tenant_id="acme")))

    assert record.status is ToolCallStatus.PENDING_APPROVAL
    assert tool.calls == []
    approval = executor.approvals.get(record.approval_id, tenant_id="acme")
    assert approval.status is ApprovalStatus.PENDING
    assert (approval.tool, approval.arguments, approval.agent) == (
        "demo.send",
        {"text": "hello"},
        "analyst",
    )
    assert (approval.run_id, approval.task_id) == ("run-1", "task-1")
    payload = json.loads(record.for_model())
    assert payload["status"] == "pending_approval" and "NOT been done" in payload["note"]


def test_approval_overrides_apply_both_ways():
    read, write = EchoTool("demo.read"), EchoTool("demo.write", access=ToolAccess.WRITE)
    executor = make_executor(
        [read, write],
        {"analyst": ["demo.*"]},
        overrides={"demo.read": True, "demo.write": False},
    )

    held = run(executor.call(call("demo__read", text="x"), context()))
    direct = run(executor.call(call("demo__write", text="x"), context()))

    assert held.status is ToolCallStatus.PENDING_APPROVAL and read.calls == []
    assert direct.status is ToolCallStatus.EXECUTED and write.calls == [{"text": "x"}]


def test_without_an_approval_service_tools_that_need_approval_are_denied():
    tool = EchoTool("demo.send", access=ToolAccess.WRITE)
    executor = make_executor([tool], {"analyst": ["demo.send"]}, with_approvals=False)

    record = run(executor.call(call("demo__send", text="x"), context()))

    assert record.status is ToolCallStatus.DENIED and "approvals are not configured" in record.error


def test_agents_named_in_permissions_must_exist():
    executor = make_executor([EchoTool()], {"planner": ["demo.echo"]})
    with pytest.raises(ValueError, match="'planner', which cannot use tools"):
        executor.check_agents(["analyst", "researcher"])


def test_toolbox_lists_only_granted_tools_for_the_model_and_the_planner():
    tools = [EchoTool("demo.echo"), EchoTool("demo.send", access=ToolAccess.WRITE), EchoTool("x.y")]
    executor = make_executor(tools, {"analyst": ["demo.*"]})

    toolbox = executor.toolbox("analyst")

    assert executor.toolbox("creative") is None
    definitions = toolbox.definitions()
    assert [d.name for d in definitions] == ["demo__echo", "demo__send"]
    assert "Needs human approval" in definitions[1].description
    assert toolbox.summary() == (
        "Tools: demo.echo (read: Echo the text back.); "
        "demo.send (write, needs approval: Echo the text back.)."
    )
