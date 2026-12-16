import asyncio

import pytest

from app.knowledge import ChunkRecord, InMemoryVectorStore, VectorStoreError, chunk_point_id


def record(tenant, document, index, vector, model="m") -> ChunkRecord:
    return ChunkRecord(
        id=chunk_point_id(tenant, document, index),
        vector=vector,
        tenant_id=tenant,
        document_id=document,
        filename=f"{document}.pdf",
        page=1,
        chunk_index=index,
        text=f"{tenant} {document} {index}",
        embedding_model=model,
    )


def test_search_is_scoped_to_tenant_and_model_and_ranked():
    store = InMemoryVectorStore()

    async def scenario():
        await store.ensure_collection(2)
        await store.upsert(
            [
                record("acme", "d1", 0, [1.0, 0.0]),
                record("acme", "d1", 1, [0.6, 0.8]),
                record("acme", "d2", 0, [1.0, 0.0], model="old"),
                record("globex", "d3", 0, [1.0, 0.0]),
            ]
        )
        found = await store.search(
            tenant_id="acme", vector=[1.0, 0.0], embedding_model="m", limit=5
        )
        assert [(r.document_id, r.chunk_index) for r in found] == [("d1", 0), ("d1", 1)]
        assert found[0].score == pytest.approx(1.0) and found[1].score == pytest.approx(0.6)
        assert (
            len(
                await store.search(
                    tenant_id="acme", vector=[1.0, 0.0], embedding_model="m", limit=5, min_score=0.9
                )
            )
            == 1
        )
        await store.delete_document(tenant_id="globex", document_id="d1")  # not globex's
        assert len(store.records) == 4
        await store.delete_document(tenant_id="acme", document_id="d1")
        assert {r.document_id for r in store.records.values()} == {"d2", "d3"}

    asyncio.run(scenario())


def test_dimension_is_enforced():
    store = InMemoryVectorStore()

    async def scenario():
        await store.ensure_collection(2)
        with pytest.raises(VectorStoreError):
            await store.ensure_collection(3)
        with pytest.raises(VectorStoreError):
            await store.upsert([record("acme", "d", 0, [1.0, 0.0, 0.0])])

    asyncio.run(scenario())
