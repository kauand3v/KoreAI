"""Tenant-level permissions: which agents and tools each tenant's runs may use.

Optional. Without ``TENANT_PERMISSIONS_PATH`` every tenant may use every
agent and every tool granted to those agents (as before). With it, a JSON
file narrows that per tenant::

    {
      "default": {"agents": "*", "tools": "*"},
      "tenants": {
        "acme": {"agents": ["researcher", "analyst"], "tools": ["crm.*"]},
        "globex": {"agents": ["researcher"], "tools": []}
      }
    }

- ``agents``: the agents a tenant's runs may use, or ``"*"``. The planner
  only sees (and can only plan with) those agents, and a run that names
  another agent is refused. The Planner, Reviewer and Guardian are not
  agents in this sense: they always run.
- ``tools``: the tools a tenant's runs may call (names or ``<connector>.*``),
  or ``"*"``. This narrows the per-agent grants of the tools file, it never
  widens them: an agent calls a tool only if both its grant and its run's
  tenant allow it. Other tools are refused by the tool executor and not
  shown to the model or the planner.
- ``modalities`` (Phase 7): the kinds of media a tenant may send for
  processing, among ``"audio"``, ``"image"`` and ``"document"``, or ``"*"``
  (the default). Media features are also off for everyone until the
  operator turns them on (``MULTIMODAL_ENABLED``); this narrows them per
  tenant, for example ``"modalities": []`` to keep one tenant out.
- ``default`` applies to tenants not listed and to runs without a tenant.
  When omitted it allows everything; set it to ``{"agents": [], "tools":
  []}`` to allow only the tenants listed.

The file is checked at startup: unknown agents, tools that match nothing and
unknown keys stop the backend, so a typo cannot silently widen or narrow
access. It holds no secrets. Tools that belong to one tenant
(``Tool.tenant_id``) stay limited to that tenant whatever the file says.
"""

from __future__ import annotations

import json
import os
from collections.abc import Collection, Iterable, Mapping
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, ValidationError, field_validator

from app.core.tenancy import validate_tenant_id

ENV_PATH = "TENANT_PERMISSIONS_PATH"
ALL: Literal["*"] = "*"

#: Media modalities a tenant can be allowed (see :class:`app.multimodal.Modality`).
ModalityName = Literal["audio", "image", "document"]


def _matches(pattern: str, name: str) -> bool:
    # Same patterns as the tools file's grants: a tool name or "<connector>.*".
    if pattern.endswith(".*"):
        return name.partition(".")[0] == pattern[:-2]
    return pattern == name


class TenantAllowance(BaseModel):
    """What one tenant's runs may use."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    agents: Literal["*"] | tuple[str, ...] = ALL
    tools: Literal["*"] | tuple[str, ...] = ALL
    modalities: Literal["*"] | tuple[ModalityName, ...] = ALL

    def allows_agent(self, name: str) -> bool:
        return self.agents == ALL or name in self.agents

    def allows_tool(self, name: str) -> bool:
        return self.tools == ALL or any(_matches(pattern, name) for pattern in self.tools)

    def allows_modality(self, modality: str) -> bool:
        return self.modalities == ALL or modality in self.modalities


class TenantPermissions(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    default: TenantAllowance = TenantAllowance()
    tenants: dict[str, TenantAllowance] = {}

    @field_validator("tenants")
    @classmethod
    def _tenant_ids(cls, value: dict[str, TenantAllowance]) -> dict[str, TenantAllowance]:
        for tenant_id in value:
            validate_tenant_id(tenant_id)
        return value

    def for_tenant(self, tenant_id: str | None) -> TenantAllowance:
        if tenant_id is None:
            return self.default
        return self.tenants.get(tenant_id, self.default)

    def allows_agent(self, tenant_id: str | None, agent: str) -> bool:
        return self.for_tenant(tenant_id).allows_agent(agent)

    def allows_tool(self, tenant_id: str | None, tool: str) -> bool:
        return self.for_tenant(tenant_id).allows_tool(tool)

    def allows_modality(self, tenant_id: str | None, modality: str) -> bool:
        return self.for_tenant(tenant_id).allows_modality(modality)

    def validate_against(self, agents: Collection[str], tools: Collection[str] | None) -> None:
        """Fail on names that match nothing. ``tools`` is ``None`` when tools are off."""
        for label, allowance in [("default", self.default), *self.tenants.items()]:
            if allowance.agents != ALL:
                for agent in allowance.agents:
                    if agent not in agents:
                        raise ValueError(
                            f"tenant permissions for {label!r} name unknown agent {agent!r} "
                            f"(agents: {', '.join(sorted(agents))})"
                        )
            if allowance.tools == ALL or not allowance.tools:
                continue
            if tools is None:
                raise ValueError(
                    f"tenant permissions for {label!r} name tools, but TOOLS_ENABLED is false"
                )
            for pattern in allowance.tools:
                if not any(_matches(pattern, name) for name in tools):
                    raise ValueError(
                        f"tenant permissions for {label!r}: {pattern!r} matches no configured tool"
                    )

    @classmethod
    def load(cls, path: str | Path) -> TenantPermissions:
        file = Path(path)
        try:
            data = json.loads(file.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise ValueError(f"{ENV_PATH}: file not found: {file}") from None
        except json.JSONDecodeError as exc:
            raise ValueError(f"{ENV_PATH}: {file} is not valid JSON: {exc}") from None
        try:
            return cls.model_validate(data)
        except ValidationError as exc:
            raise ValueError(f"{ENV_PATH}: {file} is invalid: {exc}") from None

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> TenantPermissions | None:
        """The permissions in ``TENANT_PERMISSIONS_PATH``, or ``None`` when it is not set."""
        env = os.environ if env is None else env
        path = env.get(ENV_PATH, "").strip()
        return cls.load(path) if path else None


def allowed_agents(
    permissions: TenantPermissions | None, tenant_id: str | None, agents: Iterable[str]
) -> list[str]:
    """The names in ``agents`` that ``tenant_id``'s runs may use."""
    if permissions is None:
        return list(agents)
    allowance = permissions.for_tenant(tenant_id)
    return [name for name in agents if allowance.allows_agent(name)]
