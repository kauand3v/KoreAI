"""Planner: turns an objective into an executable :class:`Plan`.

The Planner asks the LLM for a JSON plan, then validates it against the
registered agents and the execution limits. If the answer is not a valid plan
it asks once more, quoting the error, before giving up.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence

from app.agents import (
    ChatClient,
    HistoryMessage,
    StructuredOutputError,
    forget_answer,
    parse_json_object,
)
from app.agents.llm_agent import render_history
from app.core.llm import ChatRequest, LLMError, Message, ModelRef, Usage

from .plan import Plan, PlanValidationError

logger = logging.getLogger(__name__)

PLANNER_PROMPT = """\
You are the Planner agent of KoreAI. You break a user's objective into tasks \
for specialised agents. You do not perform the tasks yourself.

Available agents:
{agents}

Rules:
- Use as few tasks as the objective needs. A simple objective is one task for one agent.
- Use at most {max_tasks} tasks.
- Each task has a short unique "id", one "agent" from the list above, a precise \
"instruction", and "depends_on": the ids of tasks whose results it needs.
- Tasks without dependencies between them run in parallel.
- The result of the tasks that nothing depends on is the final answer to the user, \
so make sure those tasks produce it.
- If earlier messages of the conversation are given, the objective may refer to \
them: write instructions that are complete on their own.

Answer with one JSON object and nothing else:
{{"tasks": [{{"id": "...", "agent": "...", "instruction": "...", "depends_on": []}}]}}\
"""


class PlanningError(Exception):
    """No valid plan could be produced for the objective.

    ``usage`` holds the tokens spent on the failed attempts.
    """

    def __init__(self, message: str, usage: Usage | None = None):
        super().__init__(message)
        self.usage = usage or Usage()


class Planner:
    name = "planner"

    def __init__(
        self,
        client: ChatClient,
        *,
        model: ModelRef | str | None = None,
        max_attempts: int = 2,
    ):
        if max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")
        self._client = client
        self._model = model
        self._max_attempts = max_attempts

    async def plan(
        self,
        objective: str,
        agents: Sequence[tuple[str, str]],
        *,
        max_tasks: int,
        history: Sequence[HistoryMessage] = (),
    ) -> tuple[Plan, Usage]:
        """Plan ``objective`` using ``agents`` (``(name, description)`` pairs).

        ``history`` holds earlier messages of the conversation, oldest first.

        Returns the plan and the tokens spent on it, all attempts included.
        Usage is returned per call, not stored, so concurrent runs sharing one
        planner never mix their counts.
        """
        if not agents:
            raise PlanningError("no agents are available to plan with")
        names = [name for name, _ in agents]
        system = PLANNER_PROMPT.format(
            agents="\n".join(f"- {name}: {description}" for name, description in agents),
            max_tasks=max_tasks,
        )
        user = f"Objective:\n{objective}"
        if history:
            user = f"{render_history(list(history))}\n\n{user}"
        messages = [
            Message(role="system", content=system),
            Message(role="user", content=user),
        ]
        usage = Usage()
        last_error = ""
        for attempt in range(1, self._max_attempts + 1):
            request = ChatRequest(messages=messages, temperature=0.0)
            try:
                response = await self._client.chat(request, self._model)
            except LLMError as exc:
                raise PlanningError(f"LLM call failed: {exc}", usage + exc.usage) from exc
            usage = Usage(
                prompt_tokens=usage.prompt_tokens + response.usage.prompt_tokens,
                completion_tokens=usage.completion_tokens + response.usage.completion_tokens,
            )
            try:
                plan = parse_json_object(response.content, Plan)
                plan.validate_for(names, max_tasks=max_tasks)
            except (StructuredOutputError, PlanValidationError) as exc:
                await forget_answer(self._client, request, self._model)
                last_error = str(exc)
                logger.warning("invalid plan attempt=%d error=%s", attempt, last_error)
                messages = [
                    *messages,
                    Message(role="assistant", content=response.content),
                    Message(
                        role="user",
                        content=f"That plan is invalid: {last_error}\n"
                        "Answer again with a corrected JSON plan only.",
                    ),
                ]
                continue
            logger.info("plan ready tasks=%d attempt=%d", len(plan.tasks), attempt)
            return plan, usage
        raise PlanningError(
            f"no valid plan after {self._max_attempts} attempt(s): {last_error}", usage
        )
