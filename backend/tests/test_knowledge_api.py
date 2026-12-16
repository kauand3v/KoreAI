"""Knowledge, conversations and tenant-scoped runs over HTTP.

Embeddings are local (hashing), vectors in memory, SQLite in a temp file and
the agents scripted: no model, Qdrant or network is called."""

import time

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.agents import AgentRegistry, KnowledgeAgent, ReviewerAgent
from app.core.config import Settings
from app.core.db import SQLiteDatabase
from app.core.llm import Embedder
from app.knowledge import DocumentStore, InMemoryVectorStore, KnowledgeService, KnowledgeSettings
from app.main import Services, create_app
from app.memory import ConversationStore, SQLiteRunStore
from app.orchestration import Orchestrator, Planner
from tests.knowledge.conftest import HashingEmbeddingProvider
from tests.knowledge.pdfs import make_pdf
from tests.runtime.conftest import FakeAgent, ScriptedClient

KEY = "k" * 40
APPROVED = '{"approved": true, "summary": "ok", "issues": []}'
NOTICE = make_pdf(["Notice 42.", "The submission deadline is 12 March 2026."])


def headers(tenant: str | None = "acme") -> dict[str, str]:
    values = {"X-API-Key": KEY}
    if tenant is not None:
        values["X-Tenant-ID"] = tenant
    return values


def settings(**overrides) -> Settings:
    values = {
        "environment": "test",
        "runs_api_enabled": True,
        "runs_api_key": KEY,
        "memory_enabled": True,
        "knowledge_enabled": True,
    }
    return Settings(_env_file=None, **(values | overrides))


@pytest.fixture
def app_client(tmp_path):
    db = SQLiteDatabase(tmp_path / "koreai.db")
    knowledge = KnowledgeService(
        DocumentStore(db),
        InMemoryVectorStore(),
        Embedder(HashingEmbeddingProvider(), "hash"),
        KnowledgeSettings(chunk_size=200, chunk_overlap=0, max_upload_bytes=50_000),
    )
    conversations = ConversationStore(db)

    def answer(request):
        prompt = request.messages[1].content
        return "The deadline is 12 March 2026 [S1]." if '<source id="S1"' in prompt else "none"

    researcher = KnowledgeAgent(
        "researcher", "d", "SYS", ScriptedClient(handler=answer), knowledge.retriever
    )

    def factory(_settings):
        orch = Orchestrator(
            AgentRegistry([researcher, FakeAgent("analyst")]),
            Planner(ScriptedClient()),
            reviewer=ReviewerAgent(ScriptedClient(handler=lambda r: APPROVED)),
            store=SQLiteRunStore(db),
            memory=conversations,
        )

        async def close():
            await orch.aclose()
            await knowledge.aclose()

        return Services(
            orchestrator=orch, close=close, conversations=conversations, knowledge=knowledge
        )

    with TestClient(create_app(settings(), services_factory=factory)) as client:
        yield client
    db.close()


def wait(client, path, tenant="acme", done=("ready", "failed", "completed")):
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        body = client.get(path, headers=headers(tenant)).json()
        if body["status"] in done:
            return body
        time.sleep(0.01)
    raise AssertionError(f"{path} did not finish: {body}")


def upload(client, data=NOTICE, tenant="acme", name="notice.pdf", content_type="application/pdf"):
    return client.post(
        "/api/v1/knowledge/documents",
        params={"filename": name},
        content=data,
        headers=headers(tenant) | {"Content-Type": content_type},
    )


def test_upload_poll_list_search_delete(app_client):
    response = upload(app_client)
    assert response.status_code == 202
    doc = response.json()
    assert doc["status"] == "processing" and doc["filename"] == "notice.pdf"

    ready = wait(app_client, f"/api/v1/knowledge/documents/{doc['id']}")
    assert (ready["status"], ready["pages"], ready["chunks"]) == ("ready", 2, 2)

    listed = app_client.get("/api/v1/knowledge/documents", headers=headers()).json()
    assert [d["id"] for d in listed] == [doc["id"]]

    found = app_client.post(
        "/api/v1/knowledge/search",
        json={"query": "submission deadline", "top_k": 1},
        headers=headers(),
    ).json()["results"]
    assert [(r["document_id"], r["page"]) for r in found] == [(doc["id"], 2)]

    deleted = app_client.delete(f"/api/v1/knowledge/documents/{doc['id']}", headers=headers())
    assert deleted.status_code == 204
    assert (
        app_client.get(f"/api/v1/knowledge/documents/{doc['id']}", headers=headers()).status_code
        == 404
    )
    assert app_client.post(
        "/api/v1/knowledge/search", json={"query": "deadline"}, headers=headers()
    ).json() == {"results": []}


def test_documents_are_invisible_to_other_tenants(app_client):
    doc = upload(app_client).json()
    wait(app_client, f"/api/v1/knowledge/documents/{doc['id']}")
    path = f"/api/v1/knowledge/documents/{doc['id']}"

    assert app_client.get(path, headers=headers("globex")).status_code == 404
    assert app_client.delete(path, headers=headers("globex")).status_code == 404
    assert app_client.get("/api/v1/knowledge/documents", headers=headers("globex")).json() == []
    assert app_client.post(
        "/api/v1/knowledge/search", json={"query": "deadline"}, headers=headers("globex")
    ).json() == {"results": []}
    assert app_client.get(path, headers=headers()).status_code == 200


@pytest.mark.parametrize(
    ("kwargs", "status"),
    [
        ({"content_type": "text/plain"}, 415),
        ({"data": b"not a pdf at all"}, 422),
        ({"data": b"%PDF-" + b"x" * 60_000}, 413),
        ({"name": "../"}, 422),
    ],
)
def test_bad_uploads_are_refused(app_client, kwargs, status):
    assert upload(app_client, **kwargs).status_code == status
    assert app_client.get("/api/v1/knowledge/documents", headers=headers()).json() == []


def test_a_failed_document_reports_why(app_client):
    doc = upload(app_client, data=make_pdf(["", ""])).json()
    failed = wait(app_client, f"/api/v1/knowledge/documents/{doc['id']}")
    assert failed["status"] == "failed" and "no extractable text" in failed["error"]


@pytest.mark.parametrize(
    "request_headers",
    [{"X-API-Key": KEY}, {"X-API-Key": KEY, "X-Tenant-ID": "bad tenant"}, {"X-Tenant-ID": "acme"}],
)
def test_key_and_tenant_are_required(app_client, request_headers):
    for method, path in [
        ("get", "/api/v1/knowledge/documents"),
        ("post", "/api/v1/conversations"),
        ("get", "/api/v1/conversations"),
    ]:
        status = getattr(app_client, method)(path, headers=request_headers).status_code
        assert status == (401 if "X-API-Key" not in request_headers else 422)


def test_conversations_crud_and_isolation(app_client):
    created = app_client.post("/api/v1/conversations", headers=headers())
    assert created.status_code == 201
    conversation = created.json()
    path = f"/api/v1/conversations/{conversation['id']}"

    assert app_client.get(path, headers=headers()).json()["messages"] == []
    assert [c["id"] for c in app_client.get("/api/v1/conversations", headers=headers()).json()] == [
        conversation["id"]
    ]
    assert app_client.get(path, headers=headers("globex")).status_code == 404
    assert app_client.delete(path, headers=headers("globex")).status_code == 404
    assert app_client.delete(path, headers=headers()).status_code == 204
    assert app_client.get(path, headers=headers()).status_code == 404


def test_rag_run_in_a_conversation_end_to_end(app_client):
    doc = upload(app_client).json()
    wait(app_client, f"/api/v1/knowledge/documents/{doc['id']}")
    conversation = app_client.post("/api/v1/conversations", headers=headers()).json()

    started = app_client.post(
        "/api/v1/runs",
        json={
            "objective": "When is the submission deadline?",
            "agent": "researcher",
            "conversation_id": conversation["id"],
        },
        headers=headers(),
    )
    assert started.status_code == 202
    run = wait(app_client, f"/api/v1/runs/{started.json()['id']}")

    assert run["status"] == "completed"
    assert run["output"] == "The deadline is 12 March 2026 [S1]."
    assert run["tenant_id"] == "acme" and run["conversation_id"] == conversation["id"]
    (citation,) = run["citations"]
    assert (citation["label"], citation["document_id"], citation["page"]) == ("S1", doc["id"], 2)
    assert citation["filename"] == "notice.pdf" and "12 March" in citation["excerpt"]

    messages = app_client.get(
        f"/api/v1/conversations/{conversation['id']}", headers=headers()
    ).json()["messages"]
    assert [m["role"] for m in messages] == ["user", "assistant"]
    assert messages[1]["citations"][0]["page"] == 2

    # The run is part of acme's task memory only.
    run_path = f"/api/v1/runs/{run['id']}"
    assert app_client.get(run_path, headers=headers("globex")).status_code == 404
    assert app_client.get(run_path, headers=headers(None)).status_code == 404
    assert [r["id"] for r in app_client.get("/api/v1/runs", headers=headers()).json()] == [
        run["id"]
    ]
    assert app_client.get("/api/v1/runs", headers=headers("globex")).json() == []


def test_another_tenant_does_not_get_acmes_passages(app_client):
    doc = upload(app_client).json()
    wait(app_client, f"/api/v1/knowledge/documents/{doc['id']}")

    run_id = app_client.post(
        "/api/v1/runs",
        json={"objective": "When is the submission deadline?", "agent": "researcher"},
        headers=headers("globex"),
    ).json()["id"]
    run = wait(app_client, f"/api/v1/runs/{run_id}", tenant="globex")

    assert run["output"] == "none" and run["citations"] == []


@pytest.mark.parametrize(
    ("tenant", "conversation", "status"),
    [("globex", "own-later", 404), (None, "any", 422), ("acme", "missing", 404)],
)
def test_runs_with_an_invalid_conversation_are_refused(app_client, tenant, conversation, status):
    acme_conversation = app_client.post("/api/v1/conversations", headers=headers()).json()["id"]
    conversation_id = acme_conversation if conversation == "own-later" else conversation
    response = app_client.post(
        "/api/v1/runs",
        json={"objective": "o", "agent": "analyst", "conversation_id": conversation_id},
        headers=headers(tenant),
    )
    assert response.status_code == status


def test_routes_are_mounted_only_when_enabled():
    with TestClient(
        create_app(
            settings(memory_enabled=False, knowledge_enabled=False),
            services_factory=lambda s: Services(
                orchestrator=Orchestrator(AgentRegistry(), Planner(ScriptedClient())), close=_noop
            ),
        )
    ) as client:
        assert client.get("/api/v1/knowledge/documents", headers=headers()).status_code == 404
        assert client.get("/api/v1/conversations", headers=headers()).status_code == 404
        assert client.get("/api/v1/runs", headers=headers()).status_code == 200


async def _noop():
    return None


@pytest.mark.parametrize("flag", ["memory_enabled", "knowledge_enabled"])
def test_memory_and_knowledge_need_the_runs_api(flag):
    with pytest.raises(ValidationError, match="requires RUNS_API_ENABLED"):
        Settings(_env_file=None, **{flag: True})
