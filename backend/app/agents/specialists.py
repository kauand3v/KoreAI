"""Built-in specialised agents from the KoreAI spec ("Specialized AI Agents").

Researcher, Analyst, Developer and Creative are :class:`LLMAgent` instances
that differ only by their system prompt. When a retriever is configured
(Phase 3), the Researcher becomes a
:class:`~app.agents.knowledge.KnowledgeAgent`: it searches the run's
tenant's documents and cites the passages it uses. An agent granted tools in
the tools file (Phase 4) can call them; its prompt and its description for
the planner say which. Agents without a grant have no tools, and their
prompts say so. None of them executes code.

The Planner lives in :mod:`app.orchestration.planner` and the Reviewer in
:mod:`app.agents.reviewer`, because they return structured data instead of
free text.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from app.tools import ToolExecutor

from .base import ChatClient
from .knowledge import ChunkRetriever, KnowledgeAgent, knowledge_prompt
from .llm_agent import TOOLS_NOTICE, LLMAgent

_COMMON = (
    "You are one agent in KoreAI, a platform where several specialised agents work "
    "together on a user's objective. Do only your task. You have no tools, no web "
    "access and no document retrieval: work from the objective, the conversation and "
    "the task results you are given. If information you need is missing, say exactly "
    "what is missing instead of inventing it. Never invent sources, citations, numbers "
    "or quotes."
)
_COMMON_WITH_TOOLS = _COMMON.replace(
    "You have no tools, no web access and no document retrieval: work from the objective, "
    "the conversation and the task results you are given.",
    "You have no web access and no document retrieval; the only tools you have are those "
    "provided with this request. Work from the objective, the conversation, the task "
    "results you are given and your tool results.",
)


@dataclass(frozen=True)
class AgentSpec:
    name: str
    description: str
    instructions: str

    def system_prompt(self, *, tools: bool = False) -> str:
        role = f"Your role: {self.name}. {self.instructions}"
        if tools:
            return f"{_COMMON_WITH_TOOLS}\n{TOOLS_NOTICE}\n\n{role}"
        return f"{_COMMON}\n\n{role}"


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
    client: ChatClient,
    *,
    retriever: ChunkRetriever | None = None,
    tools: ToolExecutor | None = None,
    client_for: Callable[[str], ChatClient] | None = None,
) -> list[LLMAgent]:
    """Create the built-in specialised agents, all using ``client``.

    With ``retriever``, the Researcher searches the tenant's documents. With
    ``tools``, each agent gets the tools granted to it, and its description
    lists them so the planner can route tasks that need them. With
    ``client_for``, each agent uses ``client_for(<agent name>)`` instead of
    ``client`` (its model route, Phase 6).
    """
    agents: list[LLMAgent] = []
    for spec in SPECIALISTS:
        agent_client = client_for(spec.name) if client_for is not None else client
        toolbox = tools.toolbox(spec.name) if tools is not None else None
        if spec.name == "researcher" and retriever is not None:
            spec = RESEARCHER_WITH_DOCUMENTS
            prompt = (
                f"{knowledge_prompt(tools=toolbox is not None)}\n\n"
                f"Your role: {spec.name}. {spec.instructions}"
            )
        else:
            prompt = spec.system_prompt(tools=toolbox is not None)
        description = spec.description
        if toolbox is not None:
            description = f"{description} {toolbox.summary()}"
        options = {"toolbox": toolbox, "planner_description": spec.description}
        if spec is RESEARCHER_WITH_DOCUMENTS:
            agents.append(
                KnowledgeAgent(spec.name, description, prompt, agent_client, retriever, **options)
            )
        else:
            agents.append(LLMAgent(spec.name, description, prompt, agent_client, **options))
    return agents
