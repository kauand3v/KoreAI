"""Processing notices are versioned; consent is per tenant, principal and modality."""

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from app.core.db import SQLiteDatabase
from app.core.tenancy import InvalidTenantError
from app.multimodal import (
    ConsentRecord,
    ConsentRegistry,
    ConsentRequiredError,
    InMemoryConsentStore,
    Modality,
    ProcessingNotice,
    SQLiteConsentStore,
)
from app.security import AuditLog, InMemoryAuditStore

NOTICE = ProcessingNotice(
    modality=Modality.AUDIO,
    providers=("openai/gpt-transcribe",),
    region="us",
    text="Your audio is sent to OpenAI for transcription and deleted here afterwards.",
)


def test_version_is_stable_and_changes_with_any_part():
    assert NOTICE.version == ProcessingNotice(**NOTICE.model_dump()).version
    assert len(NOTICE.version) == 16 and int(NOTICE.version, 16) >= 0
    changes = [
        {"text": NOTICE.text + " "},
        {"providers": ("openai/gpt-transcribe", "deepgram/nova-3")},
        {"region": "eu"},
        {"region": None},
        {"modality": Modality.IMAGE},
    ]
    versions = {ProcessingNotice(**{**NOTICE.model_dump(), **c}).version for c in changes}
    assert NOTICE.version not in versions and len(versions) == len(changes)


def test_a_notice_needs_providers_and_text():
    with pytest.raises(ValidationError):
        ProcessingNotice(modality=Modality.AUDIO, providers=(), text="x")
    with pytest.raises(ValidationError):
        ProcessingNotice(modality=Modality.AUDIO, providers=("a/b",), text="")


@pytest.fixture(params=["memory", "sqlite"])
def store(request, tmp_path):
    if request.param == "memory":
        return InMemoryConsentStore()
    return SQLiteConsentStore(SQLiteDatabase(tmp_path / "consent.db"))


def make_registry(store):
    audit = AuditLog(InMemoryAuditStore())
    at = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)
    return ConsentRegistry(store, audit=audit, clock=lambda: at), audit


def test_consent_is_required_until_accepted(store):
    registry, audit = make_registry(store)
    with pytest.raises(ConsentRequiredError) as err:
        registry.require(tenant_id="acme", principal_id="key:1", notice=NOTICE)
    assert err.value.status_code == 428 and err.value.notice_version == NOTICE.version
    record = registry.accept(tenant_id="acme", principal_id="key:1", notice=NOTICE)
    assert record.notice_version == NOTICE.version and record.modality is Modality.AUDIO
    registry.require(tenant_id="acme", principal_id="key:1", notice=NOTICE)
    [event] = audit.list(tenant_id="acme")
    assert (event.action, event.actor, event.target_id) == (
        "consent.accepted",
        "key:1",
        NOTICE.version,
    )
    assert event.details == {"modality": "audio"}
    assert NOTICE.text not in event.model_dump_json()


def test_consent_does_not_cross_tenants_principals_versions_or_modalities(store):
    registry, _ = make_registry(store)
    registry.accept(tenant_id="acme", principal_id="key:1", notice=NOTICE)
    other_version = ProcessingNotice(**{**NOTICE.model_dump(), "region": "eu"})
    other_modality = ProcessingNotice(**{**NOTICE.model_dump(), "modality": Modality.IMAGE})
    for tenant, principal, notice in [
        ("globex", "key:1", NOTICE),
        ("acme", "key:2", NOTICE),
        ("acme", "key:1", other_version),
        ("acme", "key:1", other_modality),
    ]:
        assert not registry.has_accepted(tenant_id=tenant, principal_id=principal, notice=notice)


def test_accepting_twice_keeps_one_record_and_revoke_removes_it(store):
    registry, audit = make_registry(store)
    registry.accept(tenant_id="acme", principal_id="key:1", notice=NOTICE)
    registry.accept(tenant_id="acme", principal_id="key:1", notice=NOTICE)
    assert registry.revoke(tenant_id="acme", principal_id="key:1", modality=Modality.AUDIO) == 1
    assert not registry.has_accepted(tenant_id="acme", principal_id="key:1", notice=NOTICE)
    revoked = audit.list(tenant_id="acme", action="consent.revoked")
    assert revoked[0].details == {"records": 1}


def test_revoke_only_touches_its_own_modality(store):
    registry, _ = make_registry(store)
    image = ProcessingNotice(**{**NOTICE.model_dump(), "modality": Modality.IMAGE})
    registry.accept(tenant_id="acme", principal_id="key:1", notice=NOTICE)
    registry.accept(tenant_id="acme", principal_id="key:1", notice=image)
    assert registry.revoke(tenant_id="acme", principal_id="key:1", modality=Modality.AUDIO) == 1
    assert registry.has_accepted(tenant_id="acme", principal_id="key:1", notice=image)


def test_invalid_tenant_ids_are_refused(store):
    registry, _ = make_registry(store)
    with pytest.raises(InvalidTenantError):
        registry.accept(tenant_id="../acme", principal_id="key:1", notice=NOTICE)


def test_sqlite_consent_survives_a_restart(tmp_path):
    path = tmp_path / "consent.db"
    registry, _ = make_registry(SQLiteConsentStore(SQLiteDatabase(path)))
    registry.accept(tenant_id="acme", principal_id="key:1", notice=NOTICE)
    reopened, _ = make_registry(SQLiteConsentStore(SQLiteDatabase(path)))
    assert reopened.has_accepted(tenant_id="acme", principal_id="key:1", notice=NOTICE)


def test_registry_works_without_an_audit_log():
    registry = ConsentRegistry(InMemoryConsentStore())
    registry.accept(tenant_id="acme", principal_id="key:1", notice=NOTICE)
    assert registry.revoke(tenant_id="acme", principal_id="key:1", modality=Modality.AUDIO) == 1


def test_overlapping_accept_and_revoke_are_audited_in_the_order_they_happened():
    added = threading.Event()

    class SlowStore(InMemoryConsentStore):
        def add(self, record):
            super().add(record)
            added.set()
            time.sleep(0.2)  # the accept is stored, its audit entry not written yet

    registry, audit = make_registry(SlowStore())
    accepting = threading.Thread(
        target=lambda: registry.accept(tenant_id="acme", principal_id="key:1", notice=NOTICE)
    )
    accepting.start()
    assert added.wait(5)
    registry.revoke(tenant_id="acme", principal_id="key:1", modality=Modality.AUDIO)
    accepting.join(5)
    assert not registry.has_accepted(tenant_id="acme", principal_id="key:1", notice=NOTICE)
    actions = [event.action for event in reversed(audit.list(tenant_id="acme"))]
    assert actions == ["consent.accepted", "consent.revoked"]


def test_the_in_memory_store_is_safe_across_threads():
    store = InMemoryConsentStore()
    at = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)

    def churn(worker: int) -> None:
        for n in range(300):
            store.add(
                ConsentRecord(
                    tenant_id="acme",
                    principal_id="key:1",
                    modality=Modality.AUDIO,
                    notice_version=f"v{worker}-{n}",
                    accepted_at=at,
                )
            )
            store.remove("acme", "key:1", Modality.AUDIO)

    with ThreadPoolExecutor(max_workers=8) as pool:
        for future in [pool.submit(churn, worker) for worker in range(8)]:
            future.result()
    assert store.remove("acme", "key:1", Modality.AUDIO) == 0
