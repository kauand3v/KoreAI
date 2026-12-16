"""Agent execution interface.

An agent receives one :class:`AgentTask` and returns one :class:`AgentResult`.
The orchestration engine only talks to agents through this interface, so
LLM-backed agents, scripted agents in tests and future specialised agents
(for example ones that use tools in Phase 4) are interchangeable.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Protocol

from pydantic import BaseModel, Field

from app.core.llm import ChatRequest, ChatResponse, ModelRef, Usage


class ChatClient(Protocol):
    """What agents need from the LLM layer. :class:`~app.core.llm.ModelRouter` satisfies it."""

    async def chat(
        self, request: ChatRequest, model: ModelRef | str | None = None
    ) -> ChatResponse: ...


class TaskInput(BaseModel):
    """The result of an earlier task, handed to a task that depends on it."""

    task_id: str
    agent: str
    instruction: str
    output: str


class AgentTask(BaseModel):
    """One unit of work for one agent."""

    task_id: str
    objective: str = Field(description="The user's overall objective.")
    instruction: str = Field(description="What this agent must do for the objective.")
    inputs: list[TaskInput] = Field(default_factory=list)


class AgentResult(BaseModel):
    task_id: str
    agent: str
    output: str
    model: str | None = None
    usage: Usage = Field(default_factory=Usage)


class AgentError(Exception):
    """An agent could not complete its task.

    ``usage`` holds tokens already spent, e.g. on an answer that was unusable.
    """

    def __init__(self, agent: str, message: str, *, usage: Usage | None = None):
        self.agent = agent
        self.usage = usage or Usage()
        super().__init__(f"[{agent}] {message}")


class Agent(ABC):
    """Base class for every agent.

    Subclasses set :attr:`name` (unique in a registry) and :attr:`description`
    (shown to the planner so it can choose the right agent), and implement
    :meth:`run`. ``run`` must raise :class:`AgentError` on failure.
    """

    name: str
    description: str

    @abstractmethod
    async def run(self, task: AgentTask) -> AgentResult:
        """Execute ``task`` and return its result."""
