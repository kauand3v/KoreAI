"""Built-in specialised agents from the KoreAI spec ("Specialized AI Agents").

Researcher, Analyst, Developer and Creative are :class:`LLMAgent` instances
that differ only by their system prompt. In Phase 2 none of them has tools,
document retrieval or code execution: they work from the objective and the
results of earlier tasks only, and their prompts tell them so. Retrieval
(Phase 3) and tools (Phase 4) will extend them.

The Planner lives in :mod:`app.orchestration.planner` and the Reviewer in
:mod:`app.agents.reviewer`, because they return structured data instead of
free text.
"""

from __future__ import annotations

from dataclasses import dataclass

from .base import ChatClient
from .llm_agent import LLMAgent

_COMMON = (
    "You are one agent in KoreAI, a platform where several specialised agents work "
    "together on a user's objective. Do only your task. You have no tools, no web "
    "access and no document retrieval: work from the objective and the task results "
    "you are given. If information you need is missing, say exactly what is missing "
    "instead of inventing it. Never invent sources, citations, numbers or quotes."
)


@dataclass(frozen=True)
class AgentSpec:
    name: str
    description: str
    instructions: str

    def system_prompt(self) -> str:
        return f"{_COMMON}\n\nYour role: {self.name}. {self.instructions}"


SPECIALISTS: tuple[AgentSpec, ...] = (
    AgentSpec(
        name="researcher",
        description="Investigates a question and gathers the relevant information "
        "available in the objective and earlier results.",
        instructions="Identify what is known, what is uncertain and what still needs "
        "to be found. Organise the relevant facts clearly.",
    ),
    AgentSpec(
        name="analyst",
        description="Analyses data and information, identifies patterns, risks and conclusions.",
        instructions="Reason step by step over the data you are given, state your "
        "assumptions, and separate findings from interpretation.",
    ),
    AgentSpec(
        name="developer",
        description="Assists with code-related tasks: writes, explains and reviews code.",
        instructions="Produce correct, minimal code with a short explanation. Your code "
        "is never executed by the platform; do not claim to have run it.",
    ),
    AgentSpec(
        name="creative",
        description="Produces written and creative outputs: drafts, summaries, reports.",
        instructions="Write clear, well-structured text that fits the requested "
        "audience and format.",
    ),
)


def build_specialists(client: ChatClient) -> list[LLMAgent]:
    """Create the built-in specialised agents, all using ``client``."""
    return [
        LLMAgent(spec.name, spec.description, spec.system_prompt(), client) for spec in SPECIALISTS
    ]
