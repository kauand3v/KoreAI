"""Authentication logic, independent of HTTP."""

import pytest
from pydantic import SecretStr

from app.security import (
    APIKeyStore,
    AuthenticationError,
    Authenticator,
    TenantMismatchError,
)

SHARED = "s" * 40


def test_shared_key_mode_takes_the_tenant_from_the_header():
    auth = Authenticator("shared_key", shared_key=SecretStr(SHARED))
    principal = auth.authenticate(SHARED, tenant="acme")
    assert principal.model_dump() == {
        "id": "shared-key",
        "name": "api",
        "tenant_id": "acme",
        "method": "shared_key",
        "role": "admin",  # the shared key was never limited
    }
    assert auth.authenticate(SHARED).tenant_id is None


@pytest.mark.parametrize(
    ("token", "reason"), [(None, "missing_key"), ("", "missing_key"), ("wrong", "invalid_key")]
)
def test_shared_key_mode_refuses_other_keys(token, reason):
    auth = Authenticator("shared_key", shared_key=SecretStr(SHARED))
    with pytest.raises(AuthenticationError) as caught:
        auth.authenticate(token)
    assert caught.value.reason == reason


def test_api_keys_mode_binds_the_tenant_to_the_key(db):
    store = APIKeyStore(db)
    issued = store.create("acme", "alice")
    auth = Authenticator("api_keys", keys=store)

    principal = auth.authenticate(issued.token)
    assert principal.id == f"key:{issued.key.id}"
    assert (principal.name, principal.tenant_id, principal.method) == ("alice", "acme", "api_keys")
    assert auth.authenticate(issued.token, tenant="acme").tenant_id == "acme"

    with pytest.raises(TenantMismatchError) as caught:
        auth.authenticate(issued.token, tenant="globex")
    assert caught.value.principal.tenant_id == "acme" and caught.value.requested == "globex"


def test_api_keys_mode_does_not_accept_the_shared_key(db):
    auth = Authenticator("api_keys", shared_key=SecretStr(SHARED), keys=APIKeyStore(db))
    with pytest.raises(AuthenticationError) as caught:
        auth.authenticate(SHARED)
    assert caught.value.reason == "invalid_key"


def test_revoked_keys_report_their_id(db):
    store = APIKeyStore(db)
    issued = store.create("acme", "alice")
    store.revoke(issued.key.id)
    with pytest.raises(AuthenticationError) as caught:
        Authenticator("api_keys", keys=store).authenticate(issued.token)
    assert (caught.value.reason, caught.value.key_id) == ("revoked_key", issued.key.id)


def test_each_mode_needs_its_credentials():
    with pytest.raises(ValueError, match="RUNS_API_KEY"):
        Authenticator("shared_key")
    with pytest.raises(ValueError, match="key store"):
        Authenticator("api_keys")
