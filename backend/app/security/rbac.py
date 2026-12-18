"""Role-based access control: what an API key may do within its tenant.

Authentication says who is calling and which tenant they act for
(:mod:`.auth`); the role of their key says which operations they may
perform there. Roles are fixed and ordered, each one adding to the previous:

- ``viewer``: read runs and their traces, conversations, documents (and
  search them), tools, approval requests and image attachments.
- ``member``: viewer, plus start, cancel and resume runs, create and delete
  conversations, upload and delete documents and image attachments.
- ``approver``: member, plus approve or reject tool calls held for approval.
- ``admin``: approver, plus read the tenant's audit log and its token usage
  and cost.

A key has one role, chosen when an operator creates it
(``python -m app.security keys create --role ...``). Keys created before
roles existed are ``admin``, which keeps the access they had. The shared key
(``AUTH_MODE=shared_key``) is ``admin``: it was never limited.

Every API route declares the permission it needs (see
:func:`app.api.deps.require`); a principal without it gets ``403``, which is
audited as ``access.denied``. Roles never cross tenants: an ``admin`` of one
tenant sees nothing of another. Managing keys is not a role: it is only done
on the command line.
"""

from __future__ import annotations

from enum import StrEnum


class Permission(StrEnum):
    RUNS_READ = "runs:read"
    RUNS_WRITE = "runs:write"
    CONVERSATIONS_READ = "conversations:read"
    CONVERSATIONS_WRITE = "conversations:write"
    DOCUMENTS_READ = "documents:read"
    DOCUMENTS_WRITE = "documents:write"
    TOOLS_READ = "tools:read"
    APPROVALS_DECIDE = "approvals:decide"
    AUDIT_READ = "audit:read"
    USAGE_READ = "usage:read"
    #: Phase 7.2a: image attachments.
    ATTACHMENTS_READ = "attachments:read"
    ATTACHMENTS_WRITE = "attachments:write"


class Role(StrEnum):
    VIEWER = "viewer"
    MEMBER = "member"
    APPROVER = "approver"
    ADMIN = "admin"


_VIEWER = frozenset(
    {
        Permission.RUNS_READ,
        Permission.CONVERSATIONS_READ,
        Permission.DOCUMENTS_READ,
        Permission.TOOLS_READ,
        Permission.ATTACHMENTS_READ,
    }
)
_MEMBER = _VIEWER | {
    Permission.RUNS_WRITE,
    Permission.CONVERSATIONS_WRITE,
    Permission.DOCUMENTS_WRITE,
    Permission.ATTACHMENTS_WRITE,
}
_APPROVER = _MEMBER | {Permission.APPROVALS_DECIDE}
_ADMIN = _APPROVER | {Permission.AUDIT_READ, Permission.USAGE_READ}

ROLE_PERMISSIONS: dict[Role, frozenset[Permission]] = {
    Role.VIEWER: _VIEWER,
    Role.MEMBER: frozenset(_MEMBER),
    Role.APPROVER: frozenset(_APPROVER),
    Role.ADMIN: frozenset(_ADMIN),
}

#: Role of new keys when the operator does not choose one.
DEFAULT_ROLE = Role.MEMBER


def allows(role: Role, permission: Permission) -> bool:
    return permission in ROLE_PERMISSIONS[role]
