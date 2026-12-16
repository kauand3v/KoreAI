"""Helpers for agent runtime tests. The LLM is always mocked: no network calls."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

from app.agents import Agent, AgentError, AgentResult, AgentTask
from app.core.llm import ChatRequest, ChatResponse, LLMError, ModelRef, Usage

Reply = str | LLMError | ChatResponse | Callable[[ChatRequest], str]


class ScriptedClient:
    """Stands in for ``ModelRouter``: answers from a queue or from a handler.

    ``replies`` are consumed in order; each is a string, an ``LLMError`` to
    raise, a ready ``ChatResponse`` (e.g. with tool calls), or a function of
    the request. ``handler`` answers when the queue is
    empty. Every request is recorded in ``requests``.
    """

    def __init__(
        self,
        replies: list[Reply] | None = None,
        handler: Callable[[ChatRequest], str] | None = None,
        usage: Usage | None = None,
    ):
        self.replies = list(replies or [])
        self.handler = handler
        self.usage = usage or Usage(prompt_tokens=10, completion_tokens=5)
        self.requests: list[tuple[ChatRequest, ModelRef | str | None]] = []

    async def chat(self, request: ChatRequest, model: ModelRef | str | None = None) -> ChatResponse:
        self.requests.append((request, model))
        if self.replies:
            reply = self.replies.pop(0)
        elif self.handler is not None:
            reply = self.handler
        else:
            raise AssertionError("unexpected LLM call")
        if isinstance(reply, LLMError):
            raise reply
        if isinstance(reply, ChatResponse):
            return reply
        content = reply(request) if callable(reply) else reply
        return ChatResponse(content=content, provider="mock", model="m1", usage=self.usage)


class FakeAgent(Agent):
    """Agent whose behaviour is a coroutine function of the task."""

    def __init__(
        self,
        name: str,
        behaviour: Callable[[AgentTask], Awaitable[str]] | None = None,
        description: str = "fake agent",
    ):
        self.name = name
        self.description = description
        self.behaviour = behaviour
        self.tasks: list[AgentTask] = []

    async def run(self, task: AgentTask) -> AgentResult:
        self.tasks.append(task)
        output = await self.behaviour(task) if self.behaviour else f"{self.name} done"
        return AgentResult(
            task_id=task.task_id,
            agent=self.name,
            output=output,
            model="mock/m1",
            usage=Usage(prompt_tokens=1, completion_tokens=2),
        )


async def failing(task: AgentTask) -> str:
    raise AgentError("broken", "cannot do it")


def sleeping(seconds: float, output: str = "late") -> Callable[[AgentTask], Awaitable[str]]:
    async def behaviour(task: AgentTask) -> str:
        await asyncio.sleep(seconds)
        return output

    return behaviour
