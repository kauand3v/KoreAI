"""Tool registry, per-agent tool permissions and the approval policy.

- :class:`ToolRegistry` holds the tools the platform can run. Each tool is
  checked when it is registered: name format, unique name, valid JSON Schema.
- :class:`ToolPermissions` says which agents may call which tools. An agent
  with no grant has no tools at all (deny by default). Grants name a tool
  (``crm.find_contact``) or every tool of a connector (``crm.*``).
- :class:`ApprovalPolicy` says which calls a human must approve: by default
  every ``write`` tool and no ``read`` tool, with per-tool overrides.

Permissions are the same for every tenant (tenant-level permissions are not
implemented). A tool can belong to one tenant (``Tool.tenant_id``, e.g. the
Slack tools with ``SLACK_TENANT_ID``): the executor refuses it to runs of
other tenants.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping

from .base import Tool, ToolAccess, model_name, tool_name
from .schema import check_schema


class UnknownToolError(LookupError):
    pass


class ToolRegistry:
    def __init__(self, tools: Iterable[Tool] = ()):
        self._tools: dict[str, Tool] = {}
        self._by_model_name: dict[str, Tool] = {}
        for tool in tools:
            self.register(tool)

    def register(self, tool: Tool) -> None:
        connector, dot, operation = getattr(tool, "name", "").partition(".")
        if not dot:
            raise ValueError(f"tool name {tool.name!r} must be '<connector>.<operation>'")
        tool_name(connector, operation)  # validates both parts
        if tool.access not in (ToolAccess.READ, ToolAccess.WRITE):
            raise ValueError(f"tool {tool.name!r} has an invalid access level")
        if not tool.description.strip():
            raise ValueError(f"tool {tool.name!r} needs a description")
        try:
            check_schema(tool.input_schema)
        except ValueError as exc:
            raise ValueError(f"tool {tool.name!r}: {exc}") from None
        if tool.name in self._tools:
            raise ValueError(f"tool {tool.name!r} is already registered")
        if model_name(tool.name) in self._by_model_name:
            raise ValueError(f"tool {tool.name!r} collides with another tool's model name")
        self._tools[tool.name] = tool
        self._by_model_name[model_name(tool.name)] = tool

    def get(self, name: str) -> Tool:
        try:
            return self._tools[name]
        except KeyError:
            raise UnknownToolError(f"tool {name!r} is not registered") from None

    def by_model_name(self, name: str) -> Tool | None:
        return self._by_model_name.get(name)

    def __contains__(self, name: object) -> bool:
        return name in self._tools

    def __iter__(self) -> Iterator[Tool]:
        return iter(sorted(self._tools.values(), key=lambda t: t.name))

    def __len__(self) -> int:
        return len(self._tools)

    def names(self) -> list[str]:
        return sorted(self._tools)


def _matches(pattern: str, name: str) -> bool:
    if pattern.endswith(".*"):
        return name.partition(".")[0] == pattern[:-2]
    return pattern == name


class ToolPermissions:
    """Grants of tools to agents: ``{"analyst": ["crm.find_contact", "slack.*"]}``."""

    def __init__(self, grants: Mapping[str, Iterable[str]] | None = None):
        self._grants: dict[str, list[str]] = {
            agent: list(dict.fromkeys(patterns)) for agent, patterns in (grants or {}).items()
        }

    def validate(self, registry: ToolRegistry) -> None:
        """Fail on grants that match no registered tool (typos, missing connectors)."""
        for agent, patterns in self._grants.items():
            for pattern in patterns:
                if not any(_matches(pattern, name) for name in registry.names()):
                    raise ValueError(
                        f"permission {pattern!r} for agent {agent!r} matches no configured tool"
                    )

    def agents(self) -> list[str]:
        """Agents with at least one grant."""
        return sorted(agent for agent, patterns in self._grants.items() if patterns)

    def allowed(self, agent: str, name: str) -> bool:
        return any(_matches(pattern, name) for pattern in self._grants.get(agent, ()))

    def tools_for(self, agent: str, registry: ToolRegistry) -> list[Tool]:
        return [tool for tool in registry if self.allowed(agent, tool.name)]

    def agents_for(self, name: str) -> list[str]:
        return sorted(agent for agent in self._grants if self.allowed(agent, name))


class ApprovalPolicy:
    """Which tool calls need a human approval before they run.

    Default: ``write`` tools do, ``read`` tools do not. ``overrides`` maps a
    tool name to ``True`` (always ask, e.g. a read of sensitive data) or
    ``False`` (never ask, an explicit operator decision).
    """

    def __init__(self, overrides: Mapping[str, bool] | None = None):
        self._overrides = dict(overrides or {})

    def validate(self, registry: ToolRegistry) -> None:
        for name in self._overrides:
            if name not in registry:
                raise ValueError(f"requires_approval names unknown tool {name!r}")

    def requires_approval(self, tool: Tool) -> bool:
        return self._overrides.get(tool.name, tool.access is ToolAccess.WRITE)
