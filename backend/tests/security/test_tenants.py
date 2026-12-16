"""Tenant-level tool and agent permissions: the file, the planner, the tool executor."""

import asyncio
import json

import pytest

from app.agents import AgentRegistry, LLMAgent
from app.orchestration import OrchestrationSettings, Orchestrator, Planner
from app.security.tenants import TenantPermissions, allowed_agents
from app.tools import ToolAccess, ToolCallStatus
from tests.runtime.conftest import FakeAgent, ScriptedClient
from tests.tools.conftest import EchoTool, call, context, make_executor

POLICY = {
    "default": {"agents": ["researcher"], "tools": []},
    "tenants": {
        "acme": {"agents": "*", "tools": ["crm.*"]},
        "globex": {"agents": ["analyst"], "tools": ["crm.find"]},
    },
}


def write(tmp_path, data) -> str:
    path = tmp_path / "tenants.json"
    path.write_text(json.dumps(data) if not isinstance(data, str) else data)
    return str(path)


@pytest.fixture
def policy() -> TenantPermissions:
    return TenantPermissions.model_validate(POLICY)


def test_the_file_allows_per_tenant_with_a_default(tmp_path, policy):
    loaded = TenantPermissions.load(write(tmp_path, POLICY))
    assert loaded == policy

    assert policy.allows_agent("acme", "creative") and policy.allows_tool("acme", "crm.add_note")
    assert policy.allows_agent("globex", "analyst") and not policy.allows_agent(
        "globex", "creative"
    )
    assert policy.allows_tool("globex", "crm.find") and not policy.allows_tool("globex", "crm.add")
    # Tenants not listed, and runs without a tenant, get the default.
    for tenant in ("initech", None):
        assert policy.allows_agent(tenant, "researcher")
        assert not policy.allows_agent(tenant, "analyst")
        assert not policy.allows_tool(tenant, "crm.find")


def test_without_a_file_everything_is_allowed():
    assert TenantPermissions.from_env({}) is None
    assert allowed_agents(None, "acme", ["a", "b"]) == ["a", "b"]
    assert TenantPermissions().allows_tool("acme", "anything.at_all")


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ("{nope", "not valid JSON"),
        ({"tenants": {"acme": {"agents": "researcher"}}}, "invalid"),
        ({"tenants": {"acme": {"tool": ["x.y"]}}}, "invalid"),
        ({"tenants": {"bad tenant!": {}}}, "invalid"),
        ({"admins": []}, "invalid"),
    ],
)
def test_malformed_files_are_refused(tmp_path, data, message):
    with pytest.raises(ValueError, match=message):
        TenantPermissions.load(write(tmp_path, data))


def test_a_missing_file_is_refused(tmp_path):
    with pytest.raises(ValueError, match="file not found"):
        TenantPermissions.from_env({"TENANT_PERMISSIONS_PATH": str(tmp_path / "nope.json")})


def test_names_are_checked_against_the_configuration(policy):
    policy.validate_against(["researcher", "analyst", "creative"], ["crm.find", "crm.add"])

    with pytest.raises(ValueError, match="unknown agent 'analyst'"):
        policy.validate_against(["researcher"], ["crm.find"])
    with pytest.raises(ValueError, match="'crm.\\*' matches no configured tool"):
        policy.validate_against(["researcher", "analyst"], ["slack.post"])
    with pytest.raises(ValueError, match="TOOLS_ENABLED is false"):
        policy.validate_against(["researcher", "analyst"], None)
    # "*" and [] need no tools.
    TenantPermissions.model_validate({"default": {"tools": []}}).validate_against(["a"], None)


# The planner and the orchestrator.


def orchestrator(policy, planner_client=None):
    agents = AgentRegistry([FakeAgent("researcher"), FakeAgent("analyst"), FakeAgent("creative")])
    return Orchestrator(
        agents,
        Planner(planner_client or ScriptedClient()),
        settings=OrchestrationSettings(review_results=False),
        tenant_permissions=policy,
    )


def test_the_planner_only_sees_the_tenants_agents(policy):
    plan = '{"tasks": [{"id": "t1", "agent": "analyst", "instruction": "do"}]}'
    client = ScriptedClient([plan])
    orch = orchestrator(policy, client)

    run = asyncio.run(orch.run("objective", tenant_id="globex"))

    assert run.status == "completed"
    system = client.requests[0][0].messages[0].content
    assert "- analyst:" in system
    assert "- researcher:" not in system and "- creative:" not in system
    assert orch.agents_for("globex") == ["analyst"]
    assert orch.agents_for("acme") == ["analyst", "creative", "researcher"]


def test_a_plan_with_another_agent_is_refused(policy):
    bad = '{"tasks": [{"id": "t1", "agent": "creative", "instruction": "do"}]}'
    run = asyncio.run(orchestrator(policy, ScriptedClient([bad, bad])).run("o", tenant_id="globex"))
    assert run.status == "failed" and "unknown agent 'creative'" in run.error


def test_naming_an_agent_the_tenant_may_not_use_fails_the_run(policy):
    run = asyncio.run(orchestrator(policy).run("o", agent="creative", tenant_id="globex"))
    assert run.status == "failed"
    assert run.error == "planning failed: agent 'creative' is not available for this tenant"


def test_a_tenant_without_agents_cannot_run(policy):
    closed = TenantPermissions.model_validate({"default": {"agents": []}})
    run = asyncio.run(orchestrator(closed).run("o", tenant_id="initech"))
    assert run.error == "planning failed: no agents are available for this tenant"


# The tool executor.


def tools_world(policy):
    find, add = EchoTool("crm.find"), EchoTool("crm.add", access=ToolAccess.WRITE)
    executor = make_executor([find, add], {"analyst": ["crm.*"]})
    executor.tenant_permissions = policy
    return executor, find, add


def test_the_executor_refuses_tools_the_tenant_may_not_use(policy):
    executor, find, add = tools_world(policy)

    allowed = asyncio.run(executor.call(call("crm__find", text="x"), context(tenant_id="globex")))
    refused = asyncio.run(executor.call(call("crm__add", text="x"), context(tenant_id="globex")))
    default = asyncio.run(executor.call(call("crm__find", text="x"), context(tenant_id="initech")))

    assert allowed.status is ToolCallStatus.EXECUTED
    assert refused.status is default.status is ToolCallStatus.DENIED
    assert refused.error == "tool 'crm.add' is not available for this tenant"
    assert find.calls == [{"text": "x"}] and add.calls == []


def test_the_model_and_the_planner_see_only_the_tenants_tools(policy):
    executor, *_ = tools_world(policy)
    toolbox = executor.toolbox("analyst")

    assert [d.name for d in toolbox.definitions("globex")] == ["crm__find"]
    assert sorted(d.name for d in toolbox.definitions("acme")) == ["crm__add", "crm__find"]
    assert toolbox.definitions("initech") == []

    agent = LLMAgent(
        "analyst",
        "Analyst. Tools: everything.",
        "prompt",
        ScriptedClient(),
        toolbox=toolbox,
        planner_description="Analyst.",
    )
    assert "crm.find" in agent.describe_for("globex")
    assert "crm.add" not in agent.describe_for("globex")
    assert agent.describe_for("initech") == "Analyst. No tools."
    registry = AgentRegistry([agent, FakeAgent("creative", description="Creative.")])
    assert registry.describe(["analyst"], tenant_id="initech") == [
        ("analyst", "Analyst. No tools.")
    ]


def test_an_approval_is_checked_again_against_the_tenant(policy):
    executor, _, add = tools_world(TenantPermissions())
    held = asyncio.run(executor.call(call("crm__add", text="x"), context(tenant_id="globex")))
    assert held.status is ToolCallStatus.PENDING_APPROVAL

    # The operator narrows globex's tools before someone approves.
    executor.tenant_permissions = policy
    record = asyncio.run(
        executor.approvals.approve(held.approval_id, decided_by="key:k", tenant_id="globex")
    )

    assert record.status == "failed" and add.calls == []
