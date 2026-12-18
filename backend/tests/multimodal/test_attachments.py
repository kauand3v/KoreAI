"""Phase 7.2a: attachment rows and files, tenant isolation, expiry and the
purge of expired attachments and stray files."""

import asyncio
import io
import os
import stat
from datetime import UTC, datetime, timedelta

import pytest
from PIL import Image

from app.core.db import SQLiteDatabase
from app.multimodal import (
    AttachmentFiles,
    AttachmentNotFoundError,
    AttachmentQuotaError,
    AttachmentRegistry,
    AttachmentService,
    ImageLimits,
    MediaRejectedError,
    MediaUnavailableError,
)
from app.multimodal.attachments import ORPHAN_GRACE_SECONDS, display_name
from app.multimodal.formats import Modality
from app.multimodal.validation import MediaLimits

LIMITS = ImageLimits(
    media=MediaLimits(
        modality=Modality.IMAGE, formats=frozenset({"png", "jpeg"}), max_bytes=1_000_000
    ),
    max_pixels=1_000_000,
    max_side=256,
)


def png(size=(40, 30), color=(10, 20, 30)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, format="PNG")
    return buffer.getvalue()


class Clock:
    def __init__(self):
        self.now = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)

    def __call__(self):
        return self.now


@pytest.fixture
def db(tmp_path):
    database = SQLiteDatabase(tmp_path / "koreai.db")
    yield database
    database.close()


@pytest.fixture
def root(tmp_path):
    return tmp_path / "attachments"


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def service(db, root, clock):
    files = AttachmentFiles(root)
    files.prepare()
    purged = []
    svc = AttachmentService(
        AttachmentRegistry(db),
        files,
        limits=LIMITS,
        retention=timedelta(days=7),
        max_per_tenant=3,
        clock=clock,
        on_purge=purged.append,
    )
    svc.purged = purged
    return svc


def upload(service, tenant="acme", data=None, filename="photo.png"):
    return asyncio.run(
        service.upload(
            tenant_id=tenant,
            principal_id="key:abc",
            data=png() if data is None else data,
            filename=filename,
            content_type="image/png",
        )
    )


# Files --------------------------------------------------------------------


def test_files_are_private(root, service):
    record, image = upload(service)
    tenant_dir = root / "acme"
    path = tenant_dir / record.id
    assert stat.S_IMODE(root.stat().st_mode) == 0o700
    assert stat.S_IMODE(tenant_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert path.read_bytes() == image.data
    assert [p.name for p in tenant_dir.iterdir()] == [record.id]  # no partial file left


def test_the_root_must_be_absolute_private_and_not_a_link(tmp_path):
    with pytest.raises(ValueError, match="absolute"):
        AttachmentFiles("relative/attachments")
    target = tmp_path / "elsewhere"
    target.mkdir()
    link = tmp_path / "link"
    link.symlink_to(target)
    with pytest.raises(ValueError, match="symbolic link"):
        AttachmentFiles(link).prepare()
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(0o1777)
    with pytest.raises(ValueError, match="of its own"):
        AttachmentFiles(shared).prepare()
    loose = tmp_path / "loose"
    loose.mkdir(mode=0o755)
    AttachmentFiles(loose).prepare()
    assert stat.S_IMODE(loose.stat().st_mode) == 0o700


def test_links_under_the_root_are_not_followed(tmp_path, root):
    files = AttachmentFiles(root)
    files.prepare()
    outside = tmp_path / "outside"
    outside.mkdir()
    (root / "acme").symlink_to(outside)
    with pytest.raises(OSError):
        files.write("acme", "a" * 32, b"data")
    assert list(outside.iterdir()) == []
    (root / "globex").mkdir(mode=0o700)
    (outside / "secret").write_bytes(b"outside")
    (root / "globex" / ("b" * 32)).symlink_to(outside / "secret")
    with pytest.raises(OSError):
        files.read("globex", "b" * 32)


@pytest.mark.parametrize("bad", ["../x", "a" * 31, "A" * 32, "a" * 31 + "/", ""])
def test_ids_and_tenants_are_checked(root, bad):
    files = AttachmentFiles(root)
    files.prepare()
    with pytest.raises(ValueError):
        files.write("acme", bad, b"x")
    with pytest.raises(ValueError):
        files.write("../acme", "a" * 32, b"x")


# Service ------------------------------------------------------------------


def test_upload_get_read_and_delete(service, root):
    record, image = upload(service, filename="C:\\Users\\ana\\férias\x07.png")
    assert record.filename == "férias.png"
    assert (record.width, record.height, record.format) == (40, 30, "png")
    assert record.expires_at - record.created_at == timedelta(days=7)
    assert record.created_by == "key:abc"
    assert service.get("acme", record.id) == record
    assert service.list("acme") == [record]
    _, data = asyncio.run(service.read("acme", record.id))
    assert data == image.data
    asyncio.run(service.delete("acme", record.id))
    assert not (root / "acme" / record.id).exists()
    with pytest.raises(AttachmentNotFoundError):
        service.get("acme", record.id)


def test_other_tenants_and_bad_ids_are_not_found(service):
    record, _ = upload(service)
    for tenant, attachment_id in (
        ("globex", record.id),
        ("acme", "../" + record.id),
        ("acme", "x"),
    ):
        with pytest.raises(AttachmentNotFoundError):
            service.get(tenant, attachment_id)
        with pytest.raises(AttachmentNotFoundError):
            asyncio.run(service.read(tenant, attachment_id))
        with pytest.raises(AttachmentNotFoundError):
            asyncio.run(service.delete(tenant, attachment_id))
    assert service.list("globex") == []
    assert service.get("acme", record.id) == record


def test_the_quota_counts_live_attachments(service, clock):
    for _ in range(3):
        upload(service)
    with pytest.raises(AttachmentQuotaError) as refused:
        upload(service)
    assert refused.value.status_code == 409
    upload(service, tenant="globex")  # per tenant
    clock.now += timedelta(days=8)
    upload(service)  # the expired ones no longer count


def test_an_invalid_image_stores_nothing(service, root, db):
    with pytest.raises(MediaRejectedError):
        upload(service, data=b"\x89PNG\r\n\x1a\n" + b"\x00" * 50)
    assert not (root / "acme").exists()
    assert db.query("SELECT * FROM attachments") == []


def test_a_storage_failure_answers_503_and_stores_no_row(service, db, monkeypatch):
    def broken(*args):
        raise PermissionError(13, "denied")

    monkeypatch.setattr(service.files, "write", broken)
    with pytest.raises(MediaUnavailableError) as refused:
        upload(service)
    assert refused.value.code == "attachment_storage_unavailable"
    assert db.query("SELECT * FROM attachments") == []


def test_a_failed_row_insert_removes_the_file(service, root, monkeypatch):
    def broken(record):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(service.registry, "add", broken)
    with pytest.raises(RuntimeError):
        upload(service)
    assert list((root / "acme").iterdir()) == []


def test_a_missing_file_is_not_found(service, root):
    record, _ = upload(service)
    (root / "acme" / record.id).unlink()
    with pytest.raises(AttachmentNotFoundError):
        asyncio.run(service.read("acme", record.id))


# Expiry and purge ---------------------------------------------------------


def test_expired_attachments_disappear_at_once_and_are_purged(service, root, clock, db):
    old, _ = upload(service)
    clock.now += timedelta(days=6)
    young, _ = upload(service)
    clock.now += timedelta(days=1, seconds=1)
    with pytest.raises(AttachmentNotFoundError):
        service.get("acme", old.id)
    assert [r.id for r in service.list("acme")] == [young.id]
    assert (root / "acme" / old.id).exists()  # until the purge
    assert service.purge() == 1
    assert not (root / "acme" / old.id).exists()
    assert (root / "acme" / young.id).exists()
    assert [row["id"] for row in db.query("SELECT id FROM attachments")] == [young.id]
    assert service.purged == [1]
    assert service.purge() == 0 and service.purged == [1]


def test_the_purge_removes_old_stray_files_only(service, root, clock):
    record, _ = upload(service)
    tenant = root / "acme"
    stray = tenant / ("c" * 32)
    partial = tenant / ".dead.part"
    fresh = tenant / ("d" * 32)
    for path in (stray, partial, fresh):
        path.write_bytes(b"x")
    old = clock.now.timestamp() - ORPHAN_GRACE_SECONDS - 10
    for path in (stray, partial, tenant / record.id):
        os.utime(path, (old, old))
    (root / "loose-file").write_bytes(b"not in a tenant directory")
    assert service.purge() == 2
    assert sorted(p.name for p in tenant.iterdir()) == sorted([record.id, fresh.name])
    assert (root / "loose-file").exists()  # only tenant directories are looked at


def test_purge_survives_a_missing_root(db, tmp_path, clock):
    files = AttachmentFiles(tmp_path / "never-created")
    service = AttachmentService(
        AttachmentRegistry(db),
        files,
        limits=LIMITS,
        retention=timedelta(days=1),
        max_per_tenant=5,
        clock=clock,
    )
    assert service.purge() == 0


def test_settings_are_checked(db, root):
    files = AttachmentFiles(root)
    with pytest.raises(ValueError):
        AttachmentService(
            AttachmentRegistry(db), files, limits=LIMITS, retention=timedelta(0), max_per_tenant=1
        )
    with pytest.raises(ValueError):
        AttachmentService(
            AttachmentRegistry(db), files, limits=LIMITS, retention=timedelta(1), max_per_tenant=0
        )


@pytest.mark.parametrize(
    ("raw", "shown"),
    [
        (None, None),
        ("", None),
        ("../../etc/passwd", "passwd"),
        ("dir/sub/photo.jpg", "photo.jpg"),
        ("a\x00b\nc.png", "abc.png"),
        ("x" * 300 + ".png", "x" * 255),
        ("/", None),
    ],
)
def test_display_names(raw, shown):
    assert display_name(raw) == shown
