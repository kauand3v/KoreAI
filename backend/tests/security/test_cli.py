"""Key management from the command line (``python -m app.security keys ...``)."""

import io

import pytest

from app.core.db import SQLiteDatabase
from app.security import APIKeyStore, SQLiteAuditStore
from app.security.cli import run


@pytest.fixture
def db_path(tmp_path):
    return str(tmp_path / "koreai.db")


def cli(db_path, *args):
    out = io.StringIO()
    code = run(["--db", db_path, "keys", *args], out=out)
    return code, out.getvalue()


def test_create_prints_the_key_once_and_audits(db_path):
    code, out = cli(db_path, "create", "--tenant", "acme", "--name", "alice")
    assert code == 0
    token = out.strip().splitlines()[-1]

    db = SQLiteDatabase(db_path)
    key = APIKeyStore(db).verify(token)
    assert (key.tenant_id, key.name, key.created_by) == ("acme", "alice", "cli")
    (event,) = SQLiteAuditStore(db).list(tenant_id="acme")
    assert (event.action, event.actor, event.target_id) == ("api_key.created", "cli", key.id)
    db.close()

    _, listing = cli(db_path, "list")
    assert key.id in listing and "alice" in listing and "active" in listing
    assert token not in listing


def test_revoke_stops_the_key_and_audits(db_path):
    _, out = cli(db_path, "create", "--tenant", "acme", "--name", "ci", "--expires-in-days", "30")
    token = out.strip().splitlines()[-1]
    key_id = token.split("_")[1]

    assert cli(db_path, "revoke", key_id)[0] == 0
    code, out = cli(db_path, "revoke", key_id)
    assert code == 0 and "already revoked" in out

    db = SQLiteDatabase(db_path)
    assert APIKeyStore(db).get(key_id).revoked_at is not None
    actions = [e.action for e in SQLiteAuditStore(db).list(tenant_id="acme")]
    assert actions == ["api_key.revoked", "api_key.created"]
    db.close()
    _, listing = cli(db_path, "list", "--tenant", "acme")
    assert "revoked" in listing


@pytest.mark.parametrize(
    "args",
    [
        ("create", "--tenant", "bad tenant", "--name", "alice"),
        ("create", "--tenant", "acme", "--name", "alice", "--expires-in-days", "0"),
        ("revoke", "000000000000"),
    ],
)
def test_errors_exit_non_zero(db_path, args):
    assert cli(db_path, *args)[0] != 0
