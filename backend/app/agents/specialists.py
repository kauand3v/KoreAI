"""Built-in specialised agents from the KoreAI spec ("Specialized AI Agents").

Researcher, Analyst, Developer and Creative are :class:`LLMAgent` instances
that differ only by their system prompt. None of them has tools or code
execution (Phase 4 and later). When a retriever is configured (Phase 3), the
Researcher becomes a :class:`~app.agents.knowledge.KnowledgeAgent`: it
searches the run's tenant's documents and cites the passages it uses. The
others work from the objective, the conversation and the results of earlier
tasks, and their prompts say so.

The Planner lives in :mod:`app.orchestration.planner` and the Reviewer in
:mod:`app.agents.reviewer`, because they return structured data instead of
free text.
"""

from __future__ import annotations

from dataclasses import dataclass

from .base import ChatClient
from .knowledge import KNOWLEDGE_COMMON, ChunkRetriever, KnowledgeAgent
from .llm_agent import LLMAgent

_COMMON = (
    "You are one agent in KoreAI, a platform where several specialised agents work "
    "together on a user's objective. Do only your task. You have no tools, no web "
    "access and no document retrieval: work from the objective, the conversation and "
    "the task results you are given. If information you need is missing, say exactly "
    "what is missing instead of inventing it. Never invent sources, citations, numbers "
    "or quotes."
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


RESEARCHER_WITH_DOCUMENTS = AgentSpec(
    name="researcher",
    description="Searches the documents uploaded for this tenant and returns the relevant "
    "facts with citations to the document pages; use it for any question about those "
    "documents. Also organises information from the objective and earlier results.",
    instructions="Identify what the passages say about your task, what is uncertain and "
    "what is missing. Organise the relevant facts clearly, each with its citation.",
)


def build_specialists(
    client: ChatClient, *, retriever: ChunkRetriever | None = None
) -> list[LLMAgent]:
    """Create the built-in specialised agents, all using ``client``.

    With ``retriever``, the Researcher searches the tenant's documents.
    """
    agents: list[LLMAgent] = []
    for spec in SPECIALISTS:
        if spec.name == "researcher" and retriever is not None:
            knowledge = RESEARCHER_WITH_DOCUMENTS
            agents.append(
                KnowledgeAgent(
                    knowledge.name,
                    knowledge.description,
                    f"{KNOWLEDGE_COMMON}\n\nYour role: {knowledge.name}. {knowledge.instructions}",
                    client,
                    retriever,
                )
            )
        else:
            agents.append(LLMAgent(spec.name, spec.description, spec.system_prompt(), client))
    return agents
