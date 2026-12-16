"""Specialized AI agents (Phase 2 — Agent Runtime).

- :class:`Agent`: the execution interface (``run(AgentTask) -> AgentResult``).
- :class:`LLMAgent`: an agent that completes its task with one LLM call.
- Built-in specialists (:func:`build_specialists`): researcher, analyst,
  developer, creative.
- :class:`ReviewerAgent`: validates a result against the objective.
- :class:`GuardianAgent`: rule-based policy and security checks.
- :class:`BrowserAgent`: fetches allowed web pages and extracts data.
- :class:`KnowledgeAgent`: answers from the tenant's documents with citations
  (the Researcher, when document retrieval is configured).
- :class:`AgentRegistry`: the agents the orchestrator may dispatch to.

The Planner is part of :mod:`app.orchestration`.
"""

from .base import (
    Agent,
    AgentError,
    AgentResult,
    AgentTask,
    ChatClient,
    HistoryMessage,
    TaskInput,
    forget_answer,
)
from .browser import BrowserAgent, BrowserError, BrowserSettings, Page, SafeFetcher
from .guardian import GuardianAgent, GuardianFinding, GuardianPolicy
from .knowledge import ChunkRetriever, KnowledgeAgent
from .llm_agent import LLMAgent, render_task
from .registry import AgentRegistry, UnknownAgentError
from .reviewer import Review, ReviewerAgent, ReviewVerdict
from .specialists import RESEARCHER_WITH_DOCUMENTS, SPECIALISTS, AgentSpec, build_specialists
from .structured import StructuredOutputError, parse_json_object

__all__ = [
    "BrowserAgent",
    "BrowserError",
    "BrowserSettings",
    "GuardianAgent",
    "GuardianFinding",
    "GuardianPolicy",
    "Page",
    "SafeFetcher",
    "SPECIALISTS",
    "Agent",
    "AgentError",
    "AgentRegistry",
    "AgentResult",
    "AgentSpec",
    "AgentTask",
    "ChatClient",
    "ChunkRetriever",
    "HistoryMessage",
    "KnowledgeAgent",
    "RESEARCHER_WITH_DOCUMENTS",
    "LLMAgent",
    "Review",
    "ReviewVerdict",
    "ReviewerAgent",
    "StructuredOutputError",
    "forget_answer",
    "TaskInput",
    "UnknownAgentError",
    "build_specialists",
    "parse_json_object",
    "render_task",
]
