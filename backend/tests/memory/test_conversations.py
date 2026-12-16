import pytest
from pydantic import ValidationError

from app.knowledge import Citation
from app.memory import ConversationStore, MemorySettings


def cite(label="S1") -> Citation:
    return Citation(
        label=label, document_id="d", filename="f.pdf", page=2, chunk_id="c", excerpt="text"
    )


def test_conversations_are_scoped_by_tenant(db):
    store = ConversationStore(db)
    mine = store.create("acme")
    store.create("globex")

    assert store.get("acme", mine.id) == mine
    assert store.get("globex", mine.id) is None
    assert store.exists("acme", mine.id) and not store.exists("globex", mine.id)
    assert [c.id for c in store.list("acme")] == [mine.id]
    assert store.delete("globex", mine.id) is False
    store.record_turn("globex", mine.id, run_id="r", objective="o", output="x", citations=[])
    assert store.messages("acme", mine.id) == []
    assert store.messages("globex", mine.id) == []


def test_turns_are_recorded_with_citations_and_survive_a_reopen(db, tmp_path):
    store = ConversationStore(db)
    conversation = store.create("acme")
    store.record_turn(
        "acme",
        conversation.id,
        run_id="r1",
        objective="Deadline?",
        output="12 March [S1].",
        citations=[cite()],
    )

    from app.core.db import SQLiteDatabase

    reopened = SQLiteDatabase(db.path)
    messages = ConversationStore(reopened).messages("acme", conversation.id)
    reopened.close()

    assert [(m.role, m.content, m.run_id) for m in messages] == [
        ("user", "Deadline?", "r1"),
        ("assistant", "12 March [S1].", "r1"),
    ]
    assert messages[1].citations == [cite()] and messages[0].citations == []
    assert store.get("acme", conversation.id).updated_at > conversation.updated_at


def test_delete_removes_messages(db):
    store = ConversationStore(db)
    conversation = store.create("acme")
    store.record_turn("acme", conversation.id, run_id="r", objective="o", output="x", citations=[])

    assert store.delete("acme", conversation.id) is True
    assert store.get("acme", conversation.id) is None
    assert store.messages("acme", conversation.id) == []
    # A run that finishes after the delete does not bring the conversation back.
    store.record_turn("acme", conversation.id, run_id="r2", objective="o", output="x", citations=[])
    assert store.messages("acme", conversation.id) == []


def test_history_window_budget_and_markers(db):
    store = ConversationStore(db, MemorySettings(history_messages=3, history_max_chars=500))
    conversation = store.create("acme")
    for i in range(3):
        store.record_turn(
            "acme",
            conversation.id,
            run_id=f"r{i}",
            objective=f"question {i}",
            output=f"answer {i} [S1, S2]",
            citations=[],
        )

    history = store.history("acme", conversation.id)
    assert [(m.role, m.content) for m in history] == [
        ("assistant", "answer 1"),
        ("user", "question 2"),
        ("assistant", "answer 2"),
    ]

    store.record_turn(
        "acme", conversation.id, run_id="big", objective="q", output="y" * 2000, citations=[]
    )
    history = store.history("acme", conversation.id)
    assert [(m.role, len(m.content)) for m in history] == [("assistant", 500)]


def test_history_can_be_turned_off(db):
    store = ConversationStore(db, MemorySettings(history_messages=0))
    conversation = store.create("acme")
    store.record_turn("acme", conversation.id, run_id="r", objective="o", output="x", citations=[])
    assert store.history("acme", conversation.id) == []


def test_settings_from_env():
    assert MemorySettings.from_env({}).history_messages == 10
    settings = MemorySettings.from_env(
        {"MEMORY_HISTORY_MESSAGES": "4", "MEMORY_HISTORY_MAX_CHARS": "2000"}
    )
    assert (settings.history_messages, settings.history_max_chars) == (4, 2000)
    with pytest.raises(ValidationError):
        MemorySettings.from_env({"MEMORY_HISTORY_MESSAGES": "-1"})


def test_invalid_tenant_is_rejected(db):
    with pytest.raises(ValueError):
        ConversationStore(db).create("no spaces allowed")
