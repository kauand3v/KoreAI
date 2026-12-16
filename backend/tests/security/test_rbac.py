"""Roles of API keys: what each role allows, how keys store their role, the CLI."""

import io

import pytest

from app.core.db import SQLiteDatabase
from app.security import APIKeyStore, Authenticator, Permission, Role
from app.security.cli import run
from app.security.rbac import DEFAULT_ROLE, ROLE_PERMISSIONS, allows


def test_each_role_adds_to_the_previous_one():
    viewer, member, approver, admin = (ROLE_PERMISSIONS[r] for r in Role)
    assert viewer < member < approver < admin
    assert admin == set(Permission)


@pytest.mark.parametrize(
    ("role", "allowed", "refused"),
    [
        (Role.VIEWER, Permission.RUNS_READ, Permission.RUNS_WRITE),
        (Role.MEMBER, Permission.DOCUMENTS_WRITE, Permission.APPROVALS_DECIDE),
        (Role.APPROVER, Permission.APPROVALS_DECIDE, Permission.AUDIT_READ),
        (Role.ADMIN, Permission.USAGE_READ, None),
    ],
)
def test_what_a_role_allows(role, allowed, refused):
    assert allows(role, allowed)
    if refused is not None:
        assert not allows(role, refused)


def test_new_keys_are_members_unless_a_role_is_chosen(db):
    store = APIKeyStore(db)
    default = store.create("acme", "alice")
    approver = store.create("acme", "carol", role="approver")

    assert DEFAULT_ROLE is Role.MEMBER and default.key.role is Role.MEMBER
    assert store.verify(approver.token).role is Role.APPROVER
    assert [key.role for key in store.list(tenant_id="acme")] == [Role.MEMBER, Role.APPROVER]


def test_an_unknown_role_is_refused(db):
    with pytest.raises(ValueError, match="unknown role 'owner'"):
        APIKeyStore(db).create("acme", "alice", role="owner")


def test_the_principal_carries_the_keys_role(db):
    store = APIKeyStore(db)
    issued = store.create("acme", "vic", role="viewer")
    principal = Authenticator("api_keys", keys=store).authenticate(issued.token)

    assert principal.role is Role.VIEWER
    assert principal.can(Permission.RUNS_READ) and not principal.can(Permission.RUNS_WRITE)


def test_keys_from_before_roles_become_admins(tmp_path):
    db = SQLiteDatabase(tmp_path / "koreai.db")
    # The Phase 5 table, without the role column.
    db.executescript(
        "CREATE TABLE api_keys (id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, name TEXT NOT NULL,"
        " key_hash TEXT NOT NULL, created_at TEXT NOT NULL, created_by TEXT, expires_at TEXT,"
        " revoked_at TEXT, last_used_at TEXT)"
    )
    db.execute(
        "INSERT INTO api_keys (id, tenant_id, name, key_hash, created_at) VALUES (?, ?, ?, ?, ?)",
        ("0123456789ab", "acme", "old", "x" * 64, "2026-12-16T12:00:00+00:00"),
    )

    store = APIKeyStore(db)

    assert store.get("0123456789ab").role is Role.ADMIN
    assert store.create("acme", "new").key.role is Role.MEMBER
    db.close()


def test_the_cli_creates_keys_with_a_role_and_lists_it(tmp_path):
    path = str(tmp_path / "koreai.db")
    out = io.StringIO()
    code = run(
        ["--db", path, "keys", "create", "--tenant", "acme", "--name", "ops", "--role", "admin"],
        out=out,
    )
    assert code == 0 and "Created admin key" in out.getvalue()

    listing = io.StringIO()
    run(["--db", path, "keys", "list"], out=listing)
    header, row = listing.getvalue().splitlines()
    assert "role" in header and "admin" in row

    with pytest.raises(SystemExit):
        run(["--db", path, "keys", "create", "--tenant", "acme", "--name", "x", "--role", "root"])
