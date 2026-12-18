"""Tenant permissions narrow media modalities (Phase 7.0), as they narrow
agents and tools: everything by default, a list per tenant, typos refused."""

import json

import pytest

from app.security.tenants import TenantAllowance, TenantPermissions


def test_every_modality_is_allowed_by_default():
    permissions = TenantPermissions()
    for modality in ("audio", "image", "document"):
        assert permissions.allows_modality("acme", modality)
        assert permissions.allows_modality(None, modality)


def test_a_tenant_list_narrows_and_an_empty_list_denies():
    permissions = TenantPermissions.model_validate(
        {
            "default": {"modalities": ["audio"]},
            "tenants": {"acme": {"modalities": ["audio", "image"]}, "globex": {"modalities": []}},
        }
    )
    assert permissions.allows_modality("acme", "image")
    assert not permissions.allows_modality("acme", "document")
    assert not permissions.allows_modality("globex", "audio")
    assert permissions.allows_modality("initech", "audio")  # default
    assert not permissions.allows_modality(None, "image")


def test_unknown_modalities_are_refused():
    with pytest.raises(ValueError):
        TenantAllowance.model_validate({"modalities": ["video"]})


def test_files_without_modalities_keep_their_meaning(tmp_path):
    path = tmp_path / "tenants.json"
    path.write_text(json.dumps({"tenants": {"acme": {"agents": ["researcher"], "tools": []}}}))
    permissions = TenantPermissions.load(path)
    assert permissions.allows_agent("acme", "researcher")
    assert not permissions.allows_agent("acme", "analyst")
    assert permissions.allows_modality("acme", "audio")


def test_modalities_in_a_file_are_checked_at_load(tmp_path):
    path = tmp_path / "tenants.json"
    path.write_text(json.dumps({"tenants": {"acme": {"modalities": ["audio", "smell"]}}}))
    with pytest.raises(ValueError, match="is invalid"):
        TenantPermissions.load(path)
