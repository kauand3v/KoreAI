"""QdrantVectorStore against a mocked Qdrant REST API: checks what is sent."""

import asyncio
import json

import httpx
import pytest

from app.knowledge import ChunkRecord, QdrantVectorStore, VectorStoreError, chunk_point_id


class FakeQdrant:
    """Records requests and answers them from a route table."""

    def __init__(self, routes=None):
        self.routes = routes or {}
        self.requests: list[tuple[str, str, dict, dict]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else {}
        self.requests.append((request.method, request.url.path, dict(request.url.params), body))
        handler = self.routes.get((request.method, request.url.path))
        if handler is None:
            return httpx.Response(200, json={"result": True, "status": "ok"})
        return handler(request) if callable(handler) else handler

    def store(self, **kwargs) -> QdrantVectorStore:
        client = httpx.AsyncClient(transport=httpx.MockTransport(self))
        return QdrantVectorStore("http://qdrant:6333", "chunks", client=client, **kwargs)


def collection_info(size: int) -> httpx.Response:
    return httpx.Response(
        200,
        json={"result": {"config": {"params": {"vectors": {"size": size, "distance": "Cosine"}}}}},
    )


def record(tenant="acme", document="d1", index=0) -> ChunkRecord:
    return ChunkRecord(
        id=chunk_point_id(tenant, document, index),
        vector=[0.1, 0.2, 0.3],
        tenant_id=tenant,
        document_id=document,
        filename="notice.pdf",
        page=2,
        chunk_index=index,
        text="Deadline: 12 March",
        embedding_model="fake/hash",
    )


def test_missing_collection_is_created_with_tenant_index():
    qdrant = FakeQdrant({("GET", "/collections/chunks"): httpx.Response(404, json={})})
    store = qdrant.store(api_key="qkey")

    asyncio.run(store.ensure_collection(768))
    asyncio.run(store.ensure_collection(768))  # cached: no new requests

    methods = [(m, p) for m, p, _, _ in qdrant.requests]
    assert methods == [
        ("GET", "/collections/chunks"),
        ("PUT", "/collections/chunks"),
        ("PUT", "/collections/chunks/index"),
        ("PUT", "/collections/chunks/index"),
    ]
    assert qdrant.requests[1][3] == {"vectors": {"size": 768, "distance": "Cosine"}}
    assert qdrant.requests[2][3] == {
        "field_name": "tenant_id",
        "field_schema": {"type": "keyword", "is_tenant": True},
    }
    assert qdrant.requests[3][3] == {"field_name": "document_id", "field_schema": "keyword"}


def test_api_key_header_is_sent():
    headers = []

    def handler(request):
        headers.append(request.headers.get("api-key"))
        return collection_info(3)

    qdrant = FakeQdrant({("GET", "/collections/chunks"): handler})
    asyncio.run(qdrant.store(api_key="qkey").ensure_collection(3))
    assert headers == ["qkey"]


def test_existing_collection_with_another_size_is_refused():
    qdrant = FakeQdrant({("GET", "/collections/chunks"): collection_info(1536)})
    with pytest.raises(VectorStoreError, match="size 1536.*produces 768"):
        asyncio.run(qdrant.store().ensure_collection(768))


def test_collection_created_concurrently_is_checked():
    calls = iter([httpx.Response(404, json={}), collection_info(768)])
    qdrant = FakeQdrant(
        {
            ("GET", "/collections/chunks"): lambda r: next(calls),
            ("PUT", "/collections/chunks"): httpx.Response(409, json={}),
        }
    )
    asyncio.run(qdrant.store().ensure_collection(768))


def test_upsert_sends_payload_and_waits():
    qdrant = FakeQdrant()
    asyncio.run(qdrant.store().upsert([record(index=i) for i in range(70)]))

    puts = [r for r in qdrant.requests if r[1] == "/collections/chunks/points"]
    assert [len(r[3]["points"]) for r in puts] == [64, 6]
    assert all(r[2] == {"wait": "true"} for r in puts)
    point = puts[0][3]["points"][0]
    assert point["id"] == chunk_point_id("acme", "d1", 0)
    assert point["payload"] == {
        "tenant_id": "acme",
        "document_id": "d1",
        "filename": "notice.pdf",
        "page": 2,
        "chunk_index": 0,
        "text": "Deadline: 12 March",
        "embedding_model": "fake/hash",
    }


def search_response(*payloads):
    points = [
        {"id": f"id-{i}", "version": 1, "score": 0.9 - i / 10, "payload": p}
        for i, p in enumerate(payloads)
    ]
    return httpx.Response(200, json={"result": {"points": points}, "status": "ok"})


def test_search_always_filters_on_tenant_and_embedding_model():
    payload = record().payload()
    qdrant = FakeQdrant({("POST", "/collections/chunks/points/query"): search_response(payload)})

    results = asyncio.run(
        qdrant.store().search(
            tenant_id="acme",
            vector=[0.1, 0.2, 0.3],
            embedding_model="fake/hash",
            limit=3,
            min_score=0.2,
        )
    )

    (request,) = qdrant.requests
    assert request[3] == {
        "query": [0.1, 0.2, 0.3],
        "filter": {
            "must": [
                {"key": "tenant_id", "match": {"value": "acme"}},
                {"key": "embedding_model", "match": {"value": "fake/hash"}},
            ]
        },
        "limit": 3,
        "with_payload": True,
        "score_threshold": 0.2,
    }
    assert [(r.id, r.document_id, r.page, r.text) for r in results] == [
        ("id-0", "d1", 2, "Deadline: 12 March")
    ]


def test_search_drops_points_of_other_tenants_and_incomplete_payloads():
    other = record(tenant="globex").payload()
    incomplete = {"tenant_id": "acme", "text": "x"}
    mine = record().payload()
    qdrant = FakeQdrant(
        {("POST", "/collections/chunks/points/query"): search_response(other, incomplete, mine)}
    )

    results = asyncio.run(
        qdrant.store().search(tenant_id="acme", vector=[1.0], embedding_model="fake/hash", limit=5)
    )
    assert [r.tenant_id for r in results] == ["acme"]
    assert [r.id for r in results] == ["id-2"]


def test_search_before_any_ingestion_returns_nothing():
    qdrant = FakeQdrant(
        {("POST", "/collections/chunks/points/query"): httpx.Response(404, json={})}
    )
    assert (
        asyncio.run(
            qdrant.store().search(tenant_id="acme", vector=[1.0], embedding_model="m", limit=5)
        )
        == []
    )


def test_delete_document_filters_on_tenant_and_document():
    qdrant = FakeQdrant()
    asyncio.run(qdrant.store().delete_document(tenant_id="acme", document_id="d1"))

    ((method, path, params, body),) = qdrant.requests
    assert (method, path, params) == ("POST", "/collections/chunks/points/delete", {"wait": "true"})
    assert body == {
        "filter": {
            "must": [
                {"key": "tenant_id", "match": {"value": "acme"}},
                {"key": "document_id", "match": {"value": "d1"}},
            ]
        }
    }


@pytest.mark.parametrize("tenant", ["", "../x", "a" * 65, "has space"])
def test_invalid_tenants_never_reach_qdrant(tenant):
    qdrant = FakeQdrant()
    store = qdrant.store()
    with pytest.raises(ValueError):
        asyncio.run(store.search(tenant_id=tenant, vector=[1.0], embedding_model="m", limit=1))
    with pytest.raises(ValueError):
        asyncio.run(store.delete_document(tenant_id=tenant, document_id="d"))
    assert qdrant.requests == []


def test_http_and_network_errors_become_vector_store_errors():
    qdrant = FakeQdrant(
        {
            ("POST", "/collections/chunks/points/query"): httpx.Response(
                400, json={"status": {"error": "Wrong input: bad vector"}}
            )
        }
    )
    with pytest.raises(VectorStoreError, match="HTTP 400: Wrong input"):
        asyncio.run(
            qdrant.store().search(tenant_id="a", vector=[1.0], embedding_model="m", limit=1)
        )

    def down(request):
        raise httpx.ConnectError("refused")

    store = QdrantVectorStore(
        "http://qdrant:6333",
        "chunks",
        client=httpx.AsyncClient(transport=httpx.MockTransport(down)),
    )
    with pytest.raises(VectorStoreError, match="unreachable"):
        asyncio.run(store.delete_document(tenant_id="a", document_id="d"))


def test_point_ids_are_stable_and_include_the_tenant():
    assert chunk_point_id("acme", "d1", 0) == chunk_point_id("acme", "d1", 0)
    assert chunk_point_id("acme", "d1", 0) != chunk_point_id("globex", "d1", 0)
    assert chunk_point_id("acme", "d1", 0) != chunk_point_id("acme", "d1", 1)


def test_ping_makes_an_authenticated_request():
    # Phase 6: the readiness check of the vector store. It must use the API
    # key, so that a missing or wrong key makes the check fail.
    keys = []

    def collections(request: httpx.Request) -> httpx.Response:
        keys.append(request.headers.get("api-key"))
        if request.headers.get("api-key") != "secret":
            return httpx.Response(401, text="Invalid api-key")
        return httpx.Response(200, json={"result": {"collections": []}, "status": "ok"})

    fake = FakeQdrant({("GET", "/collections"): collections})
    asyncio.run(fake.store(api_key="secret").ping())
    assert fake.requests[0][:2] == ("GET", "/collections")
    with pytest.raises(VectorStoreError, match="401"):
        asyncio.run(fake.store(api_key="stale").ping())
    assert keys == ["secret", "stale"]

    down = FakeQdrant({("GET", "/collections"): httpx.Response(503, text="not ready")})
    with pytest.raises(VectorStoreError, match="503"):
        asyncio.run(down.store().ping())
