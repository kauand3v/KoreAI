"""Controlled tool registry (Phase 4 — Tools and Integrations).

- :class:`Tool`: one action on an external system, with a JSON Schema for
  its arguments and an access level (``read`` or ``write``).
- :class:`ToolRegistry`, :class:`ToolPermissions`, :class:`ApprovalPolicy`:
  which tools exist, which agent may call which tool (deny by default) and
  which calls need a human approval (``write`` tools, by default).
- :class:`ToolExecutor`: the execution boundary every call goes through
  (permission, schema, Guardian, approval, timeout, result size).
- :class:`ApprovalService`: approval requests, decisions and their outcome,
  kept in SQLite (:class:`SQLiteApprovalStore`).
- REST API tools and business application connectors (:mod:`app.tools.rest`),
  declared in the tools file (:mod:`app.tools.config`).

Built-in integrations (Slack) live in :mod:`app.integrations` and register
their tools here.
"""

from .approvals import (
    Approval,
    ApprovalConflictError,
    ApprovalNotFoundError,
    ApprovalNotifier,
    ApprovalService,
    ApprovalStatus,
    ApprovalStore,
    InMemoryApprovalStore,
    SQLiteApprovalStore,
)
from .base import (
    Tool,
    ToolAccess,
    ToolCallRecord,
    ToolCallStatus,
    ToolContext,
    ToolError,
    model_name,
    tool_name,
)
from .config import ToolsConfig, ToolsConfigError, ToolsSettings
from .executor import AgentToolbox, ToolCallObserver, ToolExecutor, ToolGuard, ToolLimits
from .factory import Tooling, build_tooling
from .registry import ApprovalPolicy, ToolPermissions, ToolRegistry, UnknownToolError
from .rest import RestAuth, RestConnector, RestConnectorConfig, RestOperation, RestOperationTool

__all__ = [
    "AgentToolbox",
    "Approval",
    "ApprovalConflictError",
    "ApprovalNotFoundError",
    "ApprovalNotifier",
    "ApprovalPolicy",
    "ApprovalService",
    "ApprovalStatus",
    "ApprovalStore",
    "InMemoryApprovalStore",
    "RestAuth",
    "RestConnector",
    "RestConnectorConfig",
    "RestOperation",
    "RestOperationTool",
    "SQLiteApprovalStore",
    "Tool",
    "ToolAccess",
    "ToolCallObserver",
    "ToolCallRecord",
    "ToolCallStatus",
    "ToolContext",
    "ToolError",
    "ToolExecutor",
    "ToolGuard",
    "ToolLimits",
    "ToolPermissions",
    "ToolRegistry",
    "Tooling",
    "ToolsConfig",
    "ToolsConfigError",
    "ToolsSettings",
    "UnknownToolError",
    "build_tooling",
    "model_name",
    "tool_name",
]
