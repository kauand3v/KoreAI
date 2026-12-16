"""Orchestration with document retrieval, citations and memory (Phase 3).

LLMs and retrieval are scripted; SQLite runs in memory."""

import asyncio
import json

import pytest

from app.agents import (
    AgentRegistry,
    AgentResult,
    AgentTask,
    GuardianAgent,
    KnowledgeAgent,
    ReviewerAgent,
)
from app.core.db import SQLiteDatabase
from app.knowledge import Citation, RetrievedChunk
from app.memory import ConversationStore, MemorySettings, SQLiteRunStore
from app.orchestration import Orchestrator, Planner, RunStatus, TaskStatus

from .conftest import FakeAgent, ScriptedClient

APPROVED = '{"approved": true, "summary": "ok", "issues": []}'


def chunk(chunk_id: str, text: str, page: int) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=chunk_id,
        document_id="doc-1",
        filename="notice.pdf",
        page=page,
        chunk_index=page,
        text=text,
        score=0.9,
    )


DEADLINE = chunk("c-deadline", "Bids are due on 12 March 2026.", 3)
FEE = chunk("c-fee", "The bid guarantee is 5% of the value.", 4)
PENALTY = chunk("c-penalty", "Late delivery costs 1% per day.", 7)


class QueryRetriever:
    """Returns passages by keyword of the query; records tenants searched."""

    def __init__(self, by_keyword):
        self.by_keyword = by_keyword
        self.tenants = []

    async def retrieve(self, tenant_id, query, *, top_k=None):
        self.tenants.append(tenant_id)
        return [c for key, chunks in self.by_keyword.items() if key in query for c in chunks]


def researcher(replies, retriever) -> KnowledgeAgent:
    return KnowledgeAgent(
        "researcher", "searches documents", "SYS", ScriptedClient(replies), retriever
    )


def plan_json(*tasks):
    return json.dumps(
        {
            "tasks": [
                {"id": i, "agent": a, "instruction": instr, "depends_on": d}
                for i, a, instr, d in tasks
            ]
        }
    )


def make_orchestrator(agents, planner_replies=(), reviewer_client=None, **kwargs) -> Orchestrator:
    return Orchestrator(
        AgentRegistry(agents),
        Planner(ScriptedClient(list(planner_replies))),
        reviewer=ReviewerAgent(reviewer_client or ScriptedClient([APPROVED])),
        guardian=GuardianAgent(),
        **kwargs,
    )


def test_single_researcher_run_carries_citations_to_the_run_and_the_reviewer():
    retriever = QueryRetriever({"deadline": [DEADLINE, FEE]})
    reviewer_client = ScriptedClient([APPROVED])
    orch = make_orchestrator(
        [researcher(["Bids are due on 12 March 2026 [S1]."], retriever)],
        reviewer_client=reviewer_client,
    )

    run = asyncio.run(orch.run("What is the deadline?", agent="researcher", tenant_id="acme"))

    assert run.status is RunStatus.COMPLETED
    assert retriever.tenants == ["acme"]
    assert [(c.label, c.page, c.filename) for c in run.citations] == [("S1", 3, "notice.pdf")]
    assert run.task("task-1").citations == run.citations
    review_prompt = reviewer_client.requests[0][0]
    assert "supported by that passage" in review_prompt.messages[0].content
    assert '<source id="S1" document="notice.pdf" page="3">' in review_prompt.messages[1].content
    dumped = run.model_dump(mode="json")
    assert dumped["tenant_id"] == "acme" and dumped["citations"][0]["chunk_id"] == "c-deadline"


def test_parallel_researchers_get_consistent_run_wide_labels():
    # Both researchers number their own passages from S1, at the same time.
    retriever = QueryRetriever({"deadline": [DEADLINE, FEE], "penalties": [PENALTY, DEADLINE]})

    def answer(request):
        prompt = request.messages[1].content
        if "Find the deadline" in prompt:
            return "Due 12 March [S1]; guarantee 5% [S2]."
        return "Late delivery 1%/day [S1], due 12 March [S2]."

    research = KnowledgeAgent("researcher", "d", "SYS", ScriptedClient(handler=answer), retriever)

    async def write(task: AgentTask) -> str:
        # The writer keeps the labels of the facts it reuses.
        return "Report: " + " ".join(item.output for item in task.inputs)

    writer = FakeAgent("creative", write)
    orch = make_orchestrator(
        [research, writer],
        planner_replies=[
            plan_json(
                ("r1", "researcher", "Find the deadline", []),
                ("r2", "researcher", "Find penalties", []),
                ("w", "creative", "Write the report", ["r1", "r2"]),
            )
        ],
    )

    run = asyncio.run(orch.run("Summarise the notice", tenant_id="acme"))

    assert run.status is RunStatus.COMPLETED
    by_chunk = {c.chunk_id: c.label for t in run.tasks for c in t.citations}
    assert len(set(by_chunk.values())) == 3  # one label per passage across the run
    for state in run.tasks[:2]:
        for c in state.citations:
            assert f"[{c.label}" in state.output or f", {c.label}" in state.output
    assert {c.chunk_id for c in run.citations} == {"c-deadline", "c-fee", "c-penalty"}
    # The deadline passage has the same label wherever it is cited, although
    # each researcher called it differently (S1 and S2).
    deadline_label = by_chunk["c-deadline"]
    assert run.output.count(f"12 March [{deadline_label}]") == 2
    # The writer received the citations of its inputs.
    assert {c.chunk_id for i in writer.tasks[0].inputs for c in i.citations} == set(by_chunk)


def test_guardian_checks_cited_passages():
    leaked = chunk("c-key", "Use key AKIAABCDEFGHIJKLMNOP for the portal.", 2)
    retriever = QueryRetriever({"portal": [leaked]})
    orch = make_orchestrator([researcher(["The portal key is in the notice [S1]."], retriever)])

    run = asyncio.run(orch.run("How do I access the portal?", agent="researcher", tenant_id="acme"))

    assert run.status is RunStatus.FAILED
    assert run.task("task-1").status is TaskStatus.FAILED
    assert run.task("task-1").output is None and run.task("task-1").citations == []
    assert run.guardian_findings[0].rule == "secret_detected"
    assert "AKIA" not in run.model_dump_json()


@pytest.fixture
def db():
    database = SQLiteDatabase(":memory:")
    yield database
    database.close()


def test_conversation_history_reaches_planner_and_agents_and_turns_are_recorded(db):
    memory = ConversationStore(db, MemorySettings(history_messages=4))
    conversation = memory.create("acme")
    planner_client = ScriptedClient([plan_json(("a", "analyst", "Answer the follow-up", []))] * 2)
    seen: list[AgentTask] = []

    async def analyse(task: AgentTask) -> str:
        seen.append(task)
        return f"answer {len(seen)}"

    orch = Orchestrator(
        AgentRegistry([FakeAgent("analyst", analyse)]),
        Planner(planner_client),
        memory=memory,
    )

    first = asyncio.run(
        orch.run("What is the deadline?", tenant_id="acme", conversation_id=conversation.id)
    )
    second = asyncio.run(
        orch.run("And the guarantee?", tenant_id="acme", conversation_id=conversation.id)
    )

    assert first.status is second.status is RunStatus.COMPLETED
    assert seen[0].history == []
    assert [(m.role, m.content) for m in seen[1].history] == [
        ("user", "What is the deadline?"),
        ("assistant", "answer 1"),
    ]
    assert "What is the deadline?" in planner_client.requests[1][0].messages[1].content
    messages = memory.messages("acme", conversation.id)
    assert [(m.role, m.content, m.run_id) for m in messages] == [
        ("user", "What is the deadline?", first.id),
        ("assistant", "answer 1", first.id),
        ("user", "And the guarantee?", second.id),
        ("assistant", "answer 2", second.id),
    ]


def test_failed_runs_are_not_added_to_the_conversation(db):
    memory = ConversationStore(db)
    conversation = memory.create("acme")

    async def boom(task):
        from app.agents import AgentError

        raise AgentError("analyst", "cannot")

    orch = Orchestrator(
        AgentRegistry([FakeAgent("analyst", boom)]), Planner(ScriptedClient()), memory=memory
    )
    run = asyncio.run(
        orch.run("o", agent="analyst", tenant_id="acme", conversation_id=conversation.id)
    )

    assert run.status is RunStatus.FAILED
    assert memory.messages("acme", conversation.id) == []


def test_conversation_rules(db):
    memory = ConversationStore(db)
    theirs = memory.create("globex")
    no_memory = make_orchestrator([FakeAgent("analyst")])
    with_memory = make_orchestrator([FakeAgent("analyst")], memory=memory)

    with pytest.raises(ValueError, match="not enabled"):
        no_memory.create_run("o", tenant_id="acme", conversation_id="x")
    with pytest.raises(ValueError, match="needs a tenant"):
        with_memory.create_run("o", conversation_id=theirs.id)
    with pytest.raises(LookupError):
        with_memory.create_run("o", tenant_id="acme", conversation_id=theirs.id)
    with pytest.raises(ValueError):
        with_memory.create_run("o", tenant_id="not valid")


def test_finished_runs_are_written_to_task_memory(db):
    store = SQLiteRunStore(db)
    retriever = QueryRetriever({"deadline": [DEADLINE]})
    orch = make_orchestrator([researcher(["Due [S1]."], retriever)], store=store)

    run = asyncio.run(orch.run("deadline?", agent="researcher", tenant_id="acme"))

    reopened = SQLiteRunStore(db).get(run.id)  # a new store reads from SQLite
    assert reopened.status is RunStatus.COMPLETED
    assert reopened.output == "Due [S1]."
    assert reopened.citations[0].chunk_id == "c-deadline"
    assert reopened.review.verdict.approved is True
    assert reopened.usage == run.usage


class CitingAgent(FakeAgent):
    """Returns a citation it was never given a label for in inputs."""

    async def run(self, task):
        result = await super().run(task)
        cite = Citation(
            label="S1", document_id="d", filename="f", page=1, chunk_id="c", excerpt="e"
        )
        return AgentResult(**(result.model_dump() | {"output": "x [S1]", "citations": [cite]}))


def test_custom_agents_can_return_citations():
    run = asyncio.run(make_orchestrator([CitingAgent("analyst")]).run("o", agent="analyst"))
    assert [c.label for c in run.citations] == ["S1"]
