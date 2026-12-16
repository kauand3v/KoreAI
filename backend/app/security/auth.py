"""Authentication: who is calling, and which tenant they act for.

Two modes, chosen with ``AUTH_MODE``:

- ``api_keys``: every caller presents their own key (``Authorization: Bearer
  <key>`` or ``X-API-Key``), created by an operator for one tenant
  (:mod:`app.security.api_keys`). The tenant comes from the key: a request
  can only reach that tenant's runs, documents, conversations, approvals and
  audit events. An ``X-Tenant-ID`` header that names another tenant is
  refused with ``403``. Approvals and audit events record the key that acted.
- ``shared_key`` (the default, as in Phases 2-4): one shared ``RUNS_API_KEY``
  and a tenant named by the caller in ``X-Tenant-ID``. Anyone holding the key
  can act for any tenant, so this mode is refused when
  ``ENVIRONMENT=production``.

Authorization has two parts. The tenant boundary: once authenticated, a
principal can reach the data of its tenant and nothing else, because every
route that reads or changes tenant data takes the tenant from the principal.
And the role (:mod:`.rbac`): what the principal may do within its tenant.
An API key carries the role it was created with; the shared key is
``admin``.
"""

from __future__ import annotations

import hmac
from typing import Literal

from pydantic import BaseModel, SecretStr

from .api_keys import APIKeyStore, KeyRejectedError
from .rbac import Permission, Role, allows

AuthMode = Literal["shared_key", "api_keys"]


class Principal(BaseModel):
    """The authenticated caller."""

    #: Stable id recorded in approvals and audit events: ``key:<id>`` or ``shared-key``.
    id: str
    #: Human-readable label (the key's name).
    name: str
    #: Tenant the caller acts for. ``None`` only in shared-key mode without ``X-Tenant-ID``.
    tenant_id: str | None
    method: AuthMode
    #: What the principal may do in its tenant (see app.security.rbac).
    role: Role = Role.ADMIN

    def can(self, permission: Permission) -> bool:
        return allows(self.role, permission)


class AuthenticationError(Exception):
    """No valid credentials. ``reason``: ``missing_key``, ``invalid_key``,
    ``unknown_key``, ``revoked_key`` or ``expired_key``."""

    def __init__(self, reason: str, key_id: str | None = None):
        self.reason = reason
        self.key_id = key_id
        super().__init__(reason)


class TenantMismatchError(Exception):
    """Valid credentials, but ``X-Tenant-ID`` names a tenant the key cannot act for."""

    def __init__(self, principal: Principal, requested: str):
        self.principal = principal
        self.requested = requested
        super().__init__(f"this key acts for tenant {principal.tenant_id!r}, not {requested!r}")


class Authenticator:
    def __init__(
        self,
        mode: AuthMode,
        *,
        shared_key: SecretStr | None = None,
        keys: APIKeyStore | None = None,
    ):
        if mode == "shared_key" and (shared_key is None or not shared_key.get_secret_value()):
            raise ValueError("shared_key mode needs RUNS_API_KEY")
        if mode == "api_keys" and keys is None:
            raise ValueError("api_keys mode needs an API key store")
        self.mode = mode
        self._shared = shared_key.get_secret_value().encode() if shared_key else b""
        self._keys = keys

    def authenticate(self, token: str | None, *, tenant: str | None = None) -> Principal:
        """The principal for ``token``; ``tenant`` is the ``X-Tenant-ID`` header, if any.

        Raises :class:`AuthenticationError` or :class:`TenantMismatchError`.
        """
        if not token:
            raise AuthenticationError("missing_key")
        if self.mode == "shared_key":
            if not hmac.compare_digest(token.encode(), self._shared):
                raise AuthenticationError("invalid_key")
            return Principal(
                id="shared-key", name="api", tenant_id=tenant, method="shared_key", role=Role.ADMIN
            )

        assert self._keys is not None  # noqa: S101 - checked in __init__
        try:
            key = self._keys.verify(token)
        except KeyRejectedError as exc:
            raise AuthenticationError(exc.reason, exc.key_id) from None
        principal = Principal(
            id=f"key:{key.id}",
            name=key.name,
            tenant_id=key.tenant_id,
            method="api_keys",
            role=key.role,
        )
        if tenant is not None and tenant != key.tenant_id:
            raise TenantMismatchError(principal, tenant)
        return principal
