"""Security and governance (Phase 5).

- :mod:`.auth`: authentication (per-user API keys bound to a tenant, or the
  shared key of Phases 2-4) and the tenant boundary used for authorization.
- :mod:`.rbac`: roles of API keys and the permissions each role grants.
- :mod:`.api_keys`: API keys, stored hashed in SQLite, managed with the
  command line (:mod:`.cli`, ``python -m app.security keys ...``).
- :mod:`.secrets`: secrets from environment variables or ``*_FILE`` files,
  and redaction of secrets from logs.
- :mod:`.audit`: the append-only audit log.
- :mod:`.sandbox`: isolated code execution in gVisor containers.

Execution limits live with what they limit (:mod:`app.orchestration.config`,
:mod:`app.tools.executor`); tracing and metrics in :mod:`app.observability`.
"""

from .api_keys import APIKey, APIKeyStore, IssuedKey, KeyRejectedError
from .audit import AuditEvent, AuditLog, AuditOutcome, InMemoryAuditStore, SQLiteAuditStore
from .auth import (
    AuthenticationError,
    Authenticator,
    AuthMode,
    Principal,
    TenantMismatchError,
)
from .rbac import Permission, Role
from .sandbox import DockerSandbox, SandboxError, SandboxResult, SandboxSettings
from .secrets import SecretError, read_secret

__all__ = [
    "APIKey",
    "APIKeyStore",
    "AuditEvent",
    "AuditLog",
    "AuditOutcome",
    "AuthMode",
    "AuthenticationError",
    "Authenticator",
    "DockerSandbox",
    "InMemoryAuditStore",
    "IssuedKey",
    "KeyRejectedError",
    "Permission",
    "Principal",
    "Role",
    "SQLiteAuditStore",
    "SandboxError",
    "SandboxResult",
    "SandboxSettings",
    "SecretError",
    "TenantMismatchError",
    "read_secret",
]
