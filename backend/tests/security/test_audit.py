"""The audit log: stored events, the log stream, filters and what is never recorded."""

import json
import logging
from datetime import timedelta

import pytest

from app.observability.context import reset_request_id, set_request_id
from app.security import AuditLog, AuditOutcome, InMemoryAuditStore, SQLiteAuditStore


@pytest.fixture(params=["sqlite", "memory"])
def store(request, db):
    return SQLiteAuditStore(db) if request.param == "sqlite" else InMemoryAuditStore()


def test_an_event_is_stored_and_written_to_the_log_stream(store, clock, caplog):
    audit = AuditLog(store, clock=clock)
    token = set_request_id("req-1")
    try:
        with caplog.at_level(logging.INFO, logger="koreai.audit"):
            event = audit.record(
                "document.deleted",
                actor="key:abc",
                tenant_id="acme",
                target_type="document",
                target_id="d1",
            )
    finally:
        reset_request_id(token)

    (stored,) = audit.list(tenant_id="acme")
    assert stored == event
    assert (stored.actor, stored.action, stored.outcome) == (
        "key:abc",
        "document.deleted",
        AuditOutcome.SUCCESS,
    )
    assert stored.request_id == "req-1" and stored.occurred_at == clock.now
    (line,) = [r.getMessage() for r in caplog.records if r.name == "koreai.audit"]
    assert json.loads(line)["id"] == event.id


def test_details_are_short_scalars_with_secrets_redacted(store):
    audit = AuditLog(store)
    event = audit.record(
        "tool.called",
        actor="agent:analyst",
        details={
            "count": 3,
            "ok": True,
            "none": None,
            "long": "x" * 500,
            "nested": {"a": 1},
            "leak": "sk-" + "a" * 40,
        },
    )
    assert event.details["count"] == 3 and event.details["ok"] is True
    assert event.details["none"] is None
    assert len(event.details["long"]) == 200
    assert event.details["nested"] == "{'a': 1}"
    assert event.details["leak"] == "[REDACTED]"


def test_events_are_listed_per_tenant_newest_first_with_filters(store, clock):
    audit = AuditLog(store, clock=clock)
    audit.record("approval.approved", actor="key:a", tenant_id="acme")
    clock.advance(seconds=1)
    audit.record("approval.rejected", actor="key:a", tenant_id="acme")
    clock.advance(seconds=1)
    audit.record("run.created", actor="key:a", tenant_id="acme")
    audit.record("run.created", actor="key:b", tenant_id="globex")
    audit.record("auth.failed", actor="anonymous", outcome=AuditOutcome.DENIED)

    assert [e.action for e in audit.list(tenant_id="acme")] == [
        "run.created",
        "approval.rejected",
        "approval.approved",
    ]
    assert [e.action for e in audit.list(tenant_id="acme", action="approval.")] == [
        "approval.rejected",
        "approval.approved",
    ]
    assert [e.action for e in audit.list(tenant_id="acme", action="run.created")] == ["run.created"]
    since = clock.now - timedelta(seconds=1)
    assert len(audit.list(tenant_id="acme", since=since)) == 2
    assert len(audit.list(tenant_id="acme", limit=1)) == 1
    assert [e.actor for e in audit.list(tenant_id="globex")] == ["key:b"]
    assert [e.action for e in audit.list(tenant_id=None)] == ["auth.failed"]


def test_a_failing_store_never_breaks_the_action(caplog):
    class Broken:
        def add(self, event):
            raise OSError("disk full")

    with caplog.at_level(logging.INFO, logger="koreai.audit"):
        event = AuditLog(Broken()).record("run.created", actor="x")
    assert event.action == "run.created"
    assert "audit event not stored" in caplog.text
    assert json.loads(caplog.records[0].getMessage())["action"] == "run.created"


def test_without_a_store_events_only_go_to_the_log():
    audit = AuditLog()
    audit.record("run.created", actor="x", tenant_id="acme")
    assert audit.list(tenant_id="acme") == []


def test_the_table_has_no_update_or_delete_path(db):
    store = SQLiteAuditStore(db)
    assert not any(name in dir(store) for name in ("update", "delete", "remove", "clear"))
