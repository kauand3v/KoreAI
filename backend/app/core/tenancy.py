"""Tenant identifiers.

Every knowledge and memory record belongs to exactly one tenant, and every
read, search and delete is scoped to one tenant. In Phase 3 the tenant is
named by the caller (``X-Tenant-ID``); binding it to an authenticated
identity is part of Phase 5 (authentication and tenant isolation).
"""

from __future__ import annotations

import re

TENANT_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$"
_TENANT_ID = re.compile(TENANT_ID_PATTERN)


class InvalidTenantError(ValueError):
    pass


def validate_tenant_id(tenant_id: str) -> str:
    """Return ``tenant_id`` if it is a valid identifier, else raise.

    Valid: 1 to 64 characters, letters, digits, ``_``, ``.`` and ``-``,
    starting with a letter or digit.
    """
    if not isinstance(tenant_id, str) or not _TENANT_ID.fullmatch(tenant_id):
        raise InvalidTenantError(
            "tenant id must be 1-64 characters: letters, digits, '_', '.' or '-', "
            "starting with a letter or digit"
        )
    return tenant_id
