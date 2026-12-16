"""Registry of the agents the orchestrator may dispatch tasks to."""

from __future__ import annotations

from collections.abc import Iterable, Iterator

from .base import Agent


class UnknownAgentError(LookupError):
    pass


class AgentRegistry:
    def __init__(self, agents: Iterable[Agent] = ()):
        self._agents: dict[str, Agent] = {}
        for agent in agents:
            self.register(agent)

    def register(self, agent: Agent) -> None:
        if not getattr(agent, "name", None):
            raise ValueError("agent must have a non-empty name")
        if agent.name in self._agents:
            raise ValueError(f"agent {agent.name!r} is already registered")
        self._agents[agent.name] = agent

    def get(self, name: str) -> Agent:
        try:
            return self._agents[name]
        except KeyError:
            available = ", ".join(self.names()) or "none"
            raise UnknownAgentError(
                f"agent {name!r} is not registered (available: {available})"
            ) from None

    def __contains__(self, name: object) -> bool:
        return name in self._agents

    def __iter__(self) -> Iterator[Agent]:
        return iter(self._agents.values())

    def names(self) -> list[str]:
        return sorted(self._agents)

    def describe(
        self, names: Iterable[str] | None = None, *, tenant_id: str | None = None
    ) -> list[tuple[str, str]]:
        """``(name, description)`` pairs, sorted by name, for the planner prompt.

        ``names`` limits the agents described; agents that can describe
        themselves per tenant (``describe_for``) list only the tools runs of
        ``tenant_id`` may use.
        """
        wanted = self.names() if names is None else sorted(set(names) & set(self._agents))
        pairs = []
        for name in wanted:
            agent = self._agents[name]
            describe_for = getattr(agent, "describe_for", None)
            pairs.append((name, describe_for(tenant_id) if describe_for else agent.description))
        return pairs
