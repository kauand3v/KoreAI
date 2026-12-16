"""Command line for operators: manage API keys.

Run from ``backend/`` (or inside the backend container), with the same
``SQLITE_PATH`` as the server::

    python -m app.security keys create --tenant acme --name alice [--role member]
        [--expires-in-days 90]
    python -m app.security keys list [--tenant acme]
    python -m app.security keys revoke <key id>

``create`` prints the new key once; only its hash is stored. ``--role`` is
one of ``viewer``, ``member`` (the default), ``approver`` or ``admin`` (see
:mod:`app.security.rbac`); to change a key's role, create a new key and
revoke the old one. Every change is
recorded in the audit log with the actor ``cli``. Keys are managed here, not
over HTTP, so that a leaked API key can never mint or revoke keys.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import TextIO

from app.core.db import SQLiteDatabase

from .api_keys import APIKey, APIKeyStore
from .audit import AuditLog, SQLiteAuditStore
from .rbac import DEFAULT_ROLE, Role

ACTOR = "cli"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.security", description=__doc__.split("\n")[0]
    )
    parser.add_argument("--db", help="SQLite file (default: SQLITE_PATH or data/koreai.db)")
    groups = parser.add_subparsers(dest="group", required=True)
    keys = groups.add_parser("keys", help="manage API keys").add_subparsers(
        dest="command", required=True
    )
    create = keys.add_parser("create", help="create a key and print it once")
    create.add_argument("--tenant", required=True, help="tenant the key acts for")
    create.add_argument("--name", required=True, help="who or what uses the key")
    create.add_argument(
        "--role",
        choices=[role.value for role in Role],
        default=DEFAULT_ROLE.value,
        help=f"what the key may do in its tenant (default: {DEFAULT_ROLE.value})",
    )
    create.add_argument("--expires-in-days", type=int, help="days until the key stops working")
    listing = keys.add_parser("list", help="list keys (never their secret)")
    listing.add_argument("--tenant", help="only the keys of this tenant")
    revoke = keys.add_parser("revoke", help="revoke a key; it stops working at once")
    revoke.add_argument("key_id")
    return parser


def _row(key: APIKey, now: datetime) -> str:
    def day(value: datetime | None) -> str:
        return value.strftime("%Y-%m-%d %H:%M") if value else "-"

    return (
        f"{key.id}  {key.tenant_id:<20} {key.role.value:<9}{key.state(now):<8} "
        f"{day(key.created_at):<17} "
        f"{day(key.expires_at):<17} {day(key.last_used_at):<17} {key.name}"
    )


def run(argv: Sequence[str] | None = None, *, out: TextIO = sys.stdout) -> int:
    args = _parser().parse_args(argv)
    if args.db is None:
        from app.core.config import Settings

        args.db = Settings().sqlite_path
    db = SQLiteDatabase(args.db)
    try:
        store = APIKeyStore(db)
        audit = AuditLog(SQLiteAuditStore(db))
        now = datetime.now(UTC)
        if args.command == "create":
            expires = None
            if args.expires_in_days is not None:
                if args.expires_in_days < 1:
                    print("error: --expires-in-days must be at least 1", file=sys.stderr)
                    return 2
                expires = now + timedelta(days=args.expires_in_days)
            try:
                issued = store.create(
                    args.tenant, args.name, role=args.role, expires_at=expires, created_by=ACTOR
                )
            except ValueError as exc:
                print(f"error: {exc}", file=sys.stderr)
                return 2
            audit.record(
                "api_key.created",
                actor=ACTOR,
                tenant_id=issued.key.tenant_id,
                target_type="api_key",
                target_id=issued.key.id,
                details={
                    "name": issued.key.name,
                    "role": issued.key.role.value,
                    "expires_at": str(expires) if expires else None,
                },
            )
            print(
                f"Created {issued.key.role.value} key {issued.key.id} "
                f"for tenant {issued.key.tenant_id}.",
                file=out,
            )
            print("Store it now: it is not shown again.", file=out)
            print(issued.token, file=out)
            return 0
        if args.command == "list":
            print(
                f"{'id':<12}  {'tenant':<20} {'role':<9}{'state':<8} {'created':<17} "
                f"{'expires':<17} "
                f"{'last used':<17} name",
                file=out,
            )
            for key in store.list(tenant_id=args.tenant):
                print(_row(key, now), file=out)
            return 0
        before = store.get(args.key_id)
        if before is None:
            print(f"error: no key {args.key_id!r}", file=sys.stderr)
            return 1
        if before.revoked_at is not None:
            print(f"Key {before.id} was already revoked.", file=out)
            return 0
        key = store.revoke(args.key_id) or before
        audit.record(
            "api_key.revoked",
            actor=ACTOR,
            tenant_id=key.tenant_id,
            target_type="api_key",
            target_id=key.id,
            details={"name": key.name},
        )
        print(f"Revoked key {key.id} ({key.name}, tenant {key.tenant_id}).", file=out)
        return 0
    finally:
        db.close()
