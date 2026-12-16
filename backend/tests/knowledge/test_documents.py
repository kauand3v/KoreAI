from app.knowledge import DocumentRecord, DocumentStatus, DocumentStore


def make(tenant="acme", **overrides) -> DocumentRecord:
    values = {
        "tenant_id": tenant,
        "filename": "notice.pdf",
        "content_type": "application/pdf",
        "size_bytes": 10,
        "sha256": "0" * 64,
        "embedding_model": "fake/hash",
    }
    return DocumentRecord(**(values | overrides))


def test_documents_are_scoped_by_tenant(db):
    store = DocumentStore(db)
    mine, theirs = make(), make("globex")
    store.add(mine)
    store.add(theirs)

    assert store.get("acme", mine.id) == mine
    assert store.get("globex", mine.id) is None
    assert [d.id for d in store.list("acme")] == [mine.id]
    assert store.delete("globex", mine.id) is False
    assert store.get("acme", mine.id) is not None


def test_status_changes_and_ready_ids(db):
    store = DocumentStore(db)
    ready, failed, other = make(), make(), make("globex")
    for record in (ready, failed, other):
        store.add(record)

    store.mark_ready("acme", ready.id, pages=3, chunks=7, embedding_tokens=40)
    store.mark_failed("acme", failed.id, "x" * 900)
    store.mark_ready("globex", other.id, pages=1, chunks=1, embedding_tokens=1)

    got = store.get("acme", ready.id)
    assert (got.status, got.pages, got.chunks, got.embedding_tokens) == ("ready", 3, 7, 40)
    assert len(store.get("acme", failed.id).error) == 500
    assert store.ready_ids("acme", {ready.id, failed.id, other.id}) == {ready.id}
    assert store.ready_ids("acme", set()) == set()


def test_interrupted_documents_are_marked_failed(db):
    store = DocumentStore(db)
    record = make()
    store.add(record)

    assert DocumentStore(db).fail_interrupted() == 1
    got = store.get("acme", record.id)
    assert got.status is DocumentStatus.FAILED and "interrupted" in got.error
