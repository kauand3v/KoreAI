"""Agent execution interface.

An agent receives one :class:`AgentTask` and returns one :class:`AgentResult`.
The orchestration engine only talks to agents through this interface, so
LLM-backed agents (with or without tools), scripted agents in tests and
custom agents are interchangeable.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Literal, Protocol

from pydantic import BaseModel, Field

from app.core.llm import ChatRequest, ChatResponse, ModelRef, Usage
from app.knowledge.citations import Citation
from app.tools.base import ToolCallRecord


class ChatClient(Protocol):
    """What agents need from the LLM layer. :class:`~app.core.llm.ModelRouter` satisfies it."""

    async def chat(
        self, request: ChatRequest, model: ModelRef | str | None = None
    ) -> ChatResponse: ...


async def forget_answer(
    client: ChatClient, request: ChatRequest, model: ModelRef | str | None = None
) -> None:
    """Tell ``client`` its answer to ``request`` was unusable, so that a cached
    copy is not replayed (the router drops it; clients without a cache have
    nothing to forget and need no ``forget`` method)."""
    forget = getattr(client, "forget", None)
    if forget is not None:
        await forget(request, model)


class TaskInput(BaseModel):
    """The result of an earlier task, handed to a task that depends on it."""

    task_id: str
    agent: str
    instruction: str
    output: str
    #: Sources cited in ``output``, with run-wide labels.
    citations: list[Citation] = Field(default_factory=list)


class HistoryMessage(BaseModel):
    """One earlier message of the conversation a run belongs to."""

    role: Literal["user", "assistant"]
    content: str


class AgentTask(BaseModel):
    """One unit of work for one agent."""

    task_id: str
    objective: str = Field(description="The user's overall objective.")
    instruction: str = Field(description="What this agent must do for the objective.")
    inputs: list[TaskInput] = Field(default_factory=list)
    #: Tenant whose documents the agent may search; ``None``: no documents.
    tenant_id: str | None = None
    #: Earlier messages of the conversation, oldest first (conversation memory).
    history: list[HistoryMessage] = Field(default_factory=list)
    #: Run the task belongs to; recorded with tool calls and approval requests.
    run_id: str | None = None
    #: Filled by the agent as it calls tools, so every call is recorded with
    #: the task even when the task fails or times out after a call ran.
    tool_calls: list[ToolCallRecord] = Field(default_factory=list)


class AgentResult(BaseModel):
    task_id: str
    agent: str
    output: str
    model: str | None = None
    usage: Usage = Field(default_factory=Usage)
    #: Passages the output cites, with the labels the agent was given.
    citations: list[Citation] = Field(default_factory=list)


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
