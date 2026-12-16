import pytest

from app.tools import (
    ApprovalPolicy,
    ToolAccess,
    ToolPermissions,
    ToolRegistry,
    model_name,
    tool_name,
)

from .conftest import EchoTool


def test_tool_names_are_connector_dot_operation():
    assert tool_name("crm", "find_contact") == "crm.find_contact"
    assert model_name("crm.find_contact") == "crm__find_contact"
    for connector, operation in [("CRM", "x"), ("crm", "find-contact"), ("1crm", "x"), ("c", "")]:
        with pytest.raises(ValueError, match="invalid"):
            tool_name(connector, operation)


@pytest.mark.parametrize(
    ("tool", "message"),
    [
        (EchoTool(name="echo"), "must be '<connector>.<operation>'"),
        (EchoTool(name="demo.Echo"), "invalid operation name"),
        (EchoTool(description="  "), "needs a description"),
        (EchoTool(schema={"type": "string"}), '"type": "object"'),
        (EchoTool(schema={"type": "object", "properties": {"a": {"type": "nope"}}}), "invalid"),
    ],
)
def test_registry_refuses_invalid_tools(tool, message):
    with pytest.raises(ValueError, match=message):
        ToolRegistry([tool])


def test_registry_refuses_duplicates_and_finds_tools_by_model_name():
    registry = ToolRegistry([EchoTool("demo.echo"), EchoTool("demo.shout")])
    with pytest.raises(ValueError, match="already registered"):
        registry.register(EchoTool("demo.echo"))
    assert registry.names() == ["demo.echo", "demo.shout"]
    assert registry.by_model_name("demo__shout").name == "demo.shout"
    assert registry.by_model_name("demo.shout") is None


def test_permissions_deny_by_default_and_support_connector_wildcards():
    registry = ToolRegistry([EchoTool("crm.find"), EchoTool("crm.add"), EchoTool("slack.post")])
    permissions = ToolPermissions({"analyst": ["crm.*"], "creative": ["slack.post"]})
    permissions.validate(registry)

    assert permissions.allowed("analyst", "crm.add")
    assert not permissions.allowed("analyst", "slack.post")
    assert not permissions.allowed("developer", "crm.find")
    assert [t.name for t in permissions.tools_for("analyst", registry)] == ["crm.add", "crm.find"]
    assert permissions.agents_for("crm.find") == ["analyst"]
    assert permissions.agents() == ["analyst", "creative"]


@pytest.mark.parametrize("pattern", ["crm.missing", "erp.*", "crm"])
def test_permissions_that_match_no_tool_fail_at_startup(pattern):
    registry = ToolRegistry([EchoTool("crm.find")])
    with pytest.raises(ValueError, match="matches no configured tool"):
        ToolPermissions({"analyst": [pattern]}).validate(registry)


def test_write_tools_need_approval_by_default_with_overrides():
    read, write = EchoTool("crm.find"), EchoTool("crm.add", access=ToolAccess.WRITE)
    registry = ToolRegistry([read, write])

    default = ApprovalPolicy()
    assert not default.requires_approval(read) and default.requires_approval(write)

    flipped = ApprovalPolicy({"crm.find": True, "crm.add": False})
    flipped.validate(registry)
    assert flipped.requires_approval(read) and not flipped.requires_approval(write)

    with pytest.raises(ValueError, match="unknown tool"):
        ApprovalPolicy({"crm.nope": True}).validate(registry)
