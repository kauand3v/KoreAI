"""API keys: creation, hashing, verification, expiry and revocation (SQLite in memory)."""

from datetime import timedelta

import pytest

from app.security import APIKeyStore, KeyRejectedError
from app.security.api_keys import hash_token, key_id_of


@pytest.fixture
def store(db, clock):
    return APIKeyStore(db, clock=clock)


def test_a_created_key_verifies_and_only_its_hash_is_stored(store, db):
    issued = store.create("acme", "alice", created_by="cli")

    assert issued.token.startswith(f"kai_{issued.key.id}_")
    assert key_id_of(issued.token) == issued.key.id
    row = db.query_one("SELECT * FROM api_keys WHERE id = ?", (issued.key.id,))
    assert row["key_hash"] == hash_token(issued.token)
    assert issued.token not in [str(v) for v in tuple(row)]

    key = store.verify(issued.token)
    assert (key.id, key.tenant_id, key.name, key.created_by) == (
        issued.key.id,
        "acme",
        "alice",
        "cli",
    )


def test_keys_are_unique(store):
    first, second = store.create("acme", "a"), store.create("acme", "b")
    assert first.key.id != second.key.id and first.token != second.token


@pytest.mark.parametrize(
    "token",
    ["", "not-a-key", "kai_xyz_" + "a" * 43, "kai_0123456789ab_short"],
)
def test_malformed_keys_are_invalid(store, token):
    with pytest.raises(KeyRejectedError) as caught:
        store.verify(token)
    assert caught.value.reason == "invalid_key" and caught.value.key_id is None


def test_an_unknown_key_or_a_wrong_secret_is_refused(store):
    issued = store.create("acme", "alice")
    forged = issued.token[:-4] + ("AAAA" if not issued.token.endswith("AAAA") else "BBBB")
    for token in (forged, "kai_0123456789ab_" + "a" * 43):
        with pytest.raises(KeyRejectedError) as caught:
            store.verify(token)
        assert caught.value.reason == "unknown_key"


def test_a_revoked_key_is_refused(store, clock):
    issued = store.create("acme", "alice")
    clock.advance(minutes=1)
    revoked = store.revoke(issued.key.id)
    assert revoked.revoked_at == clock.now and revoked.state(clock.now) == "revoked"
    with pytest.raises(KeyRejectedError) as caught:
        store.verify(issued.token)
    assert caught.value.reason == "revoked_key" and caught.value.key_id == issued.key.id
    assert store.revoke("nope") is None


def test_a_key_stops_working_when_it_expires(store, clock):
    issued = store.create("acme", "ci", expires_at=clock.now + timedelta(days=1))
    assert store.verify(issued.token).id == issued.key.id
    clock.advance(days=1)
    with pytest.raises(KeyRejectedError) as caught:
        store.verify(issued.token)
    assert caught.value.reason == "expired_key"


def test_last_use_is_recorded_at_most_once_a_minute(store, clock):
    issued = store.create("acme", "alice")
    store.verify(issued.token)
    first = store.get(issued.key.id).last_used_at
    assert first == clock.now
    clock.advance(seconds=30)
    store.verify(issued.token)
    assert store.get(issued.key.id).last_used_at == first
    clock.advance(seconds=31)
    store.verify(issued.token)
    assert store.get(issued.key.id).last_used_at == clock.now


@pytest.mark.parametrize(
    ("tenant", "name", "message"),
    [
        ("bad tenant", "alice", "tenant id"),
        ("acme", "", "key name"),
        ("acme", "x" * 65, "key name"),
        ("acme", "alice\nbob", "key name"),
    ],
)
def test_invalid_tenant_or_name(store, tenant, name, message):
    with pytest.raises(ValueError, match=message):
        store.create(tenant, name)


def test_expiry_must_be_in_the_future(store, clock):
    with pytest.raises(ValueError, match="future"):
        store.create("acme", "alice", expires_at=clock.now)


def test_list_by_tenant(store, clock):
    store.create("acme", "alice")
    clock.advance(seconds=1)
    store.create("globex", "bob")
    clock.advance(seconds=1)
    store.create("acme", "ci")
    assert [k.name for k in store.list(tenant_id="acme")] == ["alice", "ci"]
    assert len(store.list()) == 3
