"""Builds the tool registry, executor and approval service from configuration."""

from __future__ import annotations

import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

from app.core.net import Resolver, system_resolver
from app.security.audit import AuditLog

from .approvals import ApprovalNotifier, ApprovalService, ApprovalStore, InMemoryApprovalStore
from .base import Tool
from .config import ToolsConfig, ToolsSettings
from .executor import ToolCallObserver, ToolExecutor, ToolGuard
from .registry import ApprovalPolicy, ToolPermissions, ToolRegistry
from .rest import RestConnector


@dataclass
class Tooling:
    """Everything the agent runtime and the API need for tools."""

    executor: ToolExecutor
    approvals: ApprovalService
    connectors: list[RestConnector] = field(default_factory=list)

    @property
    def registry(self) -> ToolRegistry:
        return self.executor.registry

    async def aclose(self) -> None:
        for connector in self.connectors:
            await connector.aclose()


def build_tooling(
    config: ToolsConfig,
    settings: ToolsSettings | None = None,
    *,
    store: ApprovalStore | None = None,
    extra_tools: Iterable[Tool] = (),
    guard: ToolGuard | None = None,
    notifier: ApprovalNotifier | None = None,
    env: Mapping[str, str] | None = None,
    resolver: Resolver = system_resolver,
    audit: AuditLog | None = None,
    metrics: ToolCallObserver | None = None,
) -> Tooling:
    """Connectors from ``config`` plus ``extra_tools`` (built-in integrations).

    Fails at startup on a missing credential, a grant that matches no tool or
    an approval override for an unknown tool.
    """
    settings = settings or ToolsSettings()
    env = os.environ if env is None else env
    connectors = [RestConnector.from_env(c, env, resolver=resolver) for c in config.connectors]
    registry = ToolRegistry([t for c in connectors for t in c.tools()])
    for tool in extra_tools:
        registry.register(tool)
    approvals = ApprovalService(
        store or InMemoryApprovalStore(),
        ttl_seconds=settings.approval_ttl_seconds,
        notifier=notifier,
        audit=audit,
    )
    executor = ToolExecutor(
        registry,
        ToolPermissions(config.permissions),
        ApprovalPolicy(config.requires_approval),
        limits=settings.limits,
        guard=guard,
        approvals=approvals,
        audit=audit,
        metrics=metrics,
    )
    return Tooling(executor=executor, approvals=approvals, connectors=connectors)
