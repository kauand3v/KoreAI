"""Tools configuration: environment variables and the tools file.

Environment variables (limits and where the file is):

- ``TOOLS_CONFIG_PATH``: the tools file (JSON). Default ``tools.json``.
- ``TOOL_TIMEOUT_SECONDS``, ``TOOL_MAX_CALLS_PER_TASK``,
  ``TOOL_MAX_RESULT_CHARS``: see :class:`~app.tools.executor.ToolLimits`.
- ``TOOL_APPROVAL_TTL_SECONDS``: how long an approval request stays open.

The tools file declares connectors, grants and approval overrides. It holds
no secrets (a file containing something shaped like a credential is refused):
connectors name the environment variable of their credentials::

    {
      "connectors": [{"name": "crm", "base_url": "https://crm.example.com/api",
                      "auth": {"type": "bearer", "secret_env": "CRM_API_TOKEN"},
                      "operations": [...]}],
      "permissions": {"analyst": ["crm.find_contact"], "creative": ["slack.*"]},
      "requires_approval": {"crm.find_contact": true}
    }
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from app.security.secrets import SECRET_PATTERNS

from .executor import ToolLimits
from .rest import RestConnectorConfig


class ToolsConfigError(ValueError):
    """The tools file is missing or invalid."""


class ToolsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    connectors: list[RestConnectorConfig] = Field(default_factory=list)
    #: Agent name -> tool names or ``<connector>.*``.
    permissions: dict[str, list[str]] = Field(default_factory=dict)
    #: Tool name -> whether calls need human approval (default: write tools do).
    requires_approval: dict[str, bool] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _unique_connectors(self) -> ToolsConfig:
        names = [c.name for c in self.connectors]
        if duplicates := sorted({n for n in names if names.count(n) > 1}):
            raise ValueError(f"duplicate connector names: {duplicates}")
        return self

    @classmethod
    def load(cls, path: str | Path) -> ToolsConfig:
        path = Path(path)
        try:
            text = path.read_text(encoding="utf-8")
            data = json.loads(text)
        except FileNotFoundError:
            raise ToolsConfigError(f"tools file not found: {path}") from None
        except (OSError, ValueError) as exc:
            raise ToolsConfigError(f"tools file {path} is not readable JSON: {exc}") from None
        for label, pattern in SECRET_PATTERNS.items():
            if pattern.search(text):
                raise ToolsConfigError(
                    f"tools file {path} contains what looks like a {label}: the file must not "
                    "hold credentials; name an environment variable in auth.secret_env instead"
                )
        try:
            return cls.model_validate(data)
        except ValidationError as exc:
            problems = "; ".join(
                f"{'.'.join(str(p) for p in e['loc']) or '<root>'}: {e['msg']}"
                for e in exc.errors(include_input=False, include_url=False)
            )
            raise ToolsConfigError(f"tools file {path} is invalid: {problems}") from None


class ToolsSettings(BaseModel):
    config_path: str = "tools.json"
    approval_ttl_seconds: float = Field(default=86_400, gt=0)
    limits: ToolLimits = Field(default_factory=ToolLimits)

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> ToolsSettings:
        env = os.environ if env is None else env
        values: dict[str, object] = {"limits": ToolLimits.from_env(env)}
        if raw := env.get("TOOLS_CONFIG_PATH", "").strip():
            values["config_path"] = raw
        if raw := env.get("TOOL_APPROVAL_TTL_SECONDS", "").strip():
            values["approval_ttl_seconds"] = raw
        return cls.model_validate(values)
