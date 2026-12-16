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

    def describe(self) -> list[tuple[str, str]]:
        """``(name, description)`` pairs, sorted by name, for the planner prompt."""
        return [(name, self._agents[name].description) for name in self.names()]
