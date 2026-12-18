"""Phase 7.2a over HTTP: image attachments (ATTACHMENTS_ENABLED).

Images are uploaded as multipart, sanitised, kept for a limited time and
served back only to their tenant. Nothing calls a model or the network."""

import io
import sqlite3
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from pydantic import ValidationError

from app.main import create_app, default_services
from app.multimodal import (
    AttachmentFiles,
    AttachmentRegistry,
    AttachmentService,
    MultimodalSettings,
    build_multimodal_runtime,
)
from app.security.tenants import TenantPermissions
from tests.multimodal.samples import sample
from tests.test_auth_api import World, bearer, settings

URL = "/api/v1/attachments"
MARKER = b"EXIF-MARKER-93ab"


def jpeg_with_exif(size=(800, 600)) -> bytes:
    exif = Image.Exif()
    exif[0x010F] = MARKER.decode()
    exif.get_ifd(0x8825)[2] = (1.0, 2.0, 3.0)
    buffer = io.BytesIO()
    Image.new("RGB", size, (120, 60, 30)).save(buffer, format="JPEG", exif=exif.tobytes())
    return buffer.getvalue()


def png(size=(64, 48)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGBA", size, (0, 0, 0, 0)).save(buffer, format="PNG")
    return buffer.getvalue()


class Clock:
    def __init__(self, start):
        self.now = start

    def __call__(self):
        return self.now


class AttachmentWorld(World):
    def __init__(self, tmp_path, *, tenant_permissions=None, max_per_tenant=50, **values):
        super().__init__(tmp_path)
        self.root = tmp_path / "attachments"
        mm = MultimodalSettings(tmp_dir=str(tmp_path / "media"), image_max_bytes=200_000, **values)
        self.runtime = build_multimodal_runtime(
            mm, db=self.db, audit=self.audit, tenant_permissions=tenant_permissions
        )
        files = AttachmentFiles(self.root)
        files.prepare()
        self.purges = []
        from datetime import UTC, datetime

        self.clock = Clock(datetime(2026, 12, 18, 12, 0, tzinfo=UTC))
        self.runtime.attachments = AttachmentService(
            AttachmentRegistry(self.db),
            files,
            limits=mm.image_limits(),
            retention=timedelta(days=7),
            max_per_tenant=max_per_tenant,
            clock=self.clock,
            on_purge=lambda count: self.audit.record(
                "attachment.expired", actor="system", details={"count": count}
            ),
        )
        self.member = self.keys.create("acme", "mia", role="member")
        self.viewer = self.keys.create("acme", "vic", role="viewer")

    def factory(self, _settings):
        services = super().factory(_settings)
        close = services.close

        async def close_all():
            await self.runtime.aclose()
            await close()

        services.close = close_all
        services.multimodal = self.runtime
        return services

    def client(self, **overrides) -> TestClient:
        flags = {"multimodal_enabled": True, "attachments_enabled": True} | overrides
        return super().client(**flags)

    def events(self, action, tenant="acme"):
        return self.audit.list(tenant_id=tenant, action=action)


@pytest.fixture
def world(tmp_path):
    w = AttachmentWorld(tmp_path)
    yield w
    w.db.close()


def upload(c, key, data=None, *, filename="photo.jpg", ctype="image/jpeg"):
    files = {"file": (filename, jpeg_with_exif() if data is None else data, ctype)}
    return c.post(URL, files=files, headers=bearer(key))


def test_upload_read_and_delete(world):
    source = jpeg_with_exif((3000, 2000))
    with world.client() as c:
        created = upload(c, world.alice, source, filename="viagem/praia.jpg")
        body = created.json()
        listed = c.get(URL, headers=bearer(world.alice)).json()
        one = c.get(f"{URL}/{body['id']}", headers=bearer(world.alice)).json()
        content = c.get(f"{URL}/{body['id']}/content", headers=bearer(world.alice))
        deleted = c.delete(f"{URL}/{body['id']}", headers=bearer(world.alice))
        after = c.get(f"{URL}/{body['id']}", headers=bearer(world.alice))
        content_after = c.get(f"{URL}/{body['id']}/content", headers=bearer(world.alice))

    assert created.status_code == 201, created.text
    assert body["filename"] == "praia.jpg" and body["kind"] == "image"
    assert (body["format"], body["mime_type"]) == ("jpeg", "image/jpeg")
    assert (body["width"], body["height"]) == (1568, 1045)
    assert body["expires_at"] > body["created_at"]
    assert "tenant_id" not in body and "created_by" not in body
    assert listed == [body] and one == body

    assert content.status_code == 200
    assert content.headers["content-type"] == "image/jpeg"
    assert content.headers["x-content-type-options"] == "nosniff"
    assert "sandbox" in content.headers["content-security-policy"]
    assert content.headers["cache-control"] == "private, no-store"
    assert MARKER not in content.content and content.content != source
    assert Image.open(io.BytesIO(content.content)).size == (1568, 1045)

    assert deleted.status_code == 204
    assert after.status_code == 404 and after.json()["code"] == "attachment_not_found"
    assert content_after.status_code == 404
    assert list((world.root / "acme").iterdir()) == []

    (uploaded,) = world.events("attachment.uploaded")
    assert uploaded.target_type == "attachment" and uploaded.target_id == body["id"]
    assert uploaded.details == {
        "format": "jpeg",
        "bytes": body["size_bytes"],
        "width": 1568,
        "height": 1045,
        "source_format": "jpeg",
        "source_bytes": len(source),
        "source_width": 3000,
        "source_height": 2000,
    }
    (removed,) = world.events("attachment.deleted")
    assert removed.target_id == body["id"]


def test_the_original_and_its_metadata_are_never_kept(world, tmp_path):
    source = jpeg_with_exif()
    with world.client() as c:
        assert upload(c, world.alice, source, filename="ana-silva-exame.jpg").status_code == 201
    stored = b"".join(p.read_bytes() for p in world.root.rglob("*") if p.is_file())
    assert MARKER not in stored and source not in stored
    world.db.close()
    with sqlite3.connect(tmp_path / "koreai.db") as conn:
        dump = "\n".join(conn.iterdump())
    assert MARKER.decode() not in dump
    # The display name is kept with the attachment, never in the audit log.
    audit_rows = dump.split('INSERT INTO "audit_events"')[1:]
    assert not any("ana-silva" in row for row in audit_rows)


def test_other_tenants_get_404(world):
    with world.client() as c:
        mine = upload(c, world.alice).json()
        theirs = [
            c.get(f"{URL}/{mine['id']}", headers=bearer(world.bob)),
            c.get(f"{URL}/{mine['id']}/content", headers=bearer(world.bob)),
            c.delete(f"{URL}/{mine['id']}", headers=bearer(world.bob)),
        ]
        listed = c.get(URL, headers=bearer(world.bob)).json()
        still = c.get(f"{URL}/{mine['id']}", headers=bearer(world.alice))
    assert [r.status_code for r in theirs] == [404, 404, 404]
    assert listed == [] and still.status_code == 200


@pytest.mark.parametrize("bad", ["x", "../../etc/passwd", "A" * 32, "%2e%2e%2fsecret"])
def test_malformed_ids_are_not_found(world, bad):
    with world.client() as c:
        answer = c.get(f"{URL}/{bad}", headers=bearer(world.alice))
    assert answer.status_code == 404


def test_roles(world):
    with world.client() as c:
        made = upload(c, world.member)
        attachment_id = made.json()["id"]
        viewer_reads = [
            c.get(URL, headers=bearer(world.viewer)),
            c.get(f"{URL}/{attachment_id}", headers=bearer(world.viewer)),
            c.get(f"{URL}/{attachment_id}/content", headers=bearer(world.viewer)),
        ]
        viewer_upload = upload(c, world.viewer)
        viewer_delete = c.delete(f"{URL}/{attachment_id}", headers=bearer(world.viewer))
        anonymous = c.get(URL)
        member_delete = c.delete(f"{URL}/{attachment_id}", headers=bearer(world.member))
    assert made.status_code == 201
    assert [r.status_code for r in viewer_reads] == [200, 200, 200]
    assert viewer_upload.status_code == 403 and viewer_delete.status_code == 403
    assert anonymous.status_code == 401
    assert member_delete.status_code == 204
    denied = {(e.details["permission"], e.details["method"]) for e in world.events("access.denied")}
    assert denied == {("attachments:write", "POST"), ("attachments:write", "DELETE")}


def test_a_tenant_without_images_cannot_upload(tmp_path):
    permissions = TenantPermissions.model_validate({"tenants": {"acme": {"modalities": ["audio"]}}})
    world = AttachmentWorld(tmp_path, tenant_permissions=permissions)
    try:
        with world.client() as c:
            refused = upload(c, world.alice)
            allowed = upload(c, world.bob)
        assert refused.status_code == 403 and refused.json()["code"] == "modality_not_allowed"
        assert allowed.status_code == 201
        (event,) = world.events("attachment.rejected")
        assert event.outcome == "denied" and event.details == {"code": "modality_not_allowed"}
    finally:
        world.db.close()


@pytest.mark.parametrize(
    ("data", "filename", "ctype", "status", "code"),
    [
        (b"\xff\xd8\xff" + b"\x00" * 300_000, "a.jpg", "image/jpeg", 413, "media_too_large"),
        (sample("pdf"), "a.pdf", "application/pdf", 415, "unsupported_media_type"),
        (png(), "a.jpg", "image/jpeg", 415, "unsupported_media_type"),
        (b"\x89PNG\r\n\x1a\n" + b"\x00" * 100, "a.png", "image/png", 422, "image_unreadable"),
        (b"", "a.png", "image/png", 422, "media_empty"),
    ],
    ids=["too-large", "pdf", "type-mismatch", "unreadable", "empty"],
)
def test_invalid_images_are_refused_and_nothing_is_stored(
    world, data, filename, ctype, status, code
):
    with world.client() as c:
        answer = upload(c, world.alice, data, filename=filename, ctype=ctype)
    assert answer.status_code == status, answer.text
    assert answer.json()["code"] == code
    assert not (world.root / "acme").exists() or list((world.root / "acme").iterdir()) == []
    (event,) = world.events("attachment.rejected")
    assert event.details == {"code": code}


def test_too_many_pixels_are_refused(tmp_path):
    world = AttachmentWorld(tmp_path, image_max_pixels=1000)
    try:
        with world.client() as c:
            answer = upload(c, world.alice, png((100, 100)), filename="a.png", ctype="image/png")
        assert answer.status_code == 422 and answer.json()["code"] == "image_too_large"
    finally:
        world.db.close()


def test_malformed_forms_are_refused(world):
    with world.client() as c:
        wrong_field = c.post(
            URL, files={"image": ("a.png", png(), "image/png")}, headers=bearer(world.alice)
        )
        extra_field = c.post(
            URL,
            files={"file": ("a.png", png(), "image/png")},
            data={"note": "x"},
            headers=bearer(world.alice),
        )
        json_body = c.post(URL, json={"file": "x"}, headers=bearer(world.alice))
    assert wrong_field.status_code == 422 and wrong_field.json()["code"] == "malformed_upload"
    assert extra_field.status_code == 422
    assert json_body.status_code == 415


def test_the_quota_answers_409(tmp_path):
    world = AttachmentWorld(tmp_path, max_per_tenant=2)
    try:
        with world.client() as c:
            codes = [upload(c, world.alice).status_code for _ in range(3)]
            other = upload(c, world.bob)
            refused = upload(c, world.alice)
        assert codes == [201, 201, 409] and other.status_code == 201
        assert refused.json()["code"] == "attachment_quota_exceeded"
    finally:
        world.db.close()


def test_attachments_expire_and_are_purged(world):
    with world.client() as c:
        made = upload(c, world.alice).json()
        world.clock.now += timedelta(days=7, seconds=1)
        gone = c.get(f"{URL}/{made['id']}", headers=bearer(world.alice))
        listed = c.get(URL, headers=bearer(world.alice)).json()
        removed = world.runtime.attachments.purge()
    assert gone.status_code == 404 and listed == []
    assert removed == 1
    assert list((world.root / "acme").iterdir()) == []
    (event,) = world.audit.list(tenant_id=None, action="attachment.expired")
    assert event.actor == "system" and event.details == {"count": 1}


def test_the_purge_runs_in_the_background(world):
    with world.client():
        task = world.runtime._purger
        assert task is not None and not task.done()
    assert task.done()


def test_png_with_transparency_stays_png(world):
    with world.client() as c:
        body = upload(c, world.alice, png(), filename="logo.png", ctype="image/png").json()
    assert (body["format"], body["width"], body["height"]) == ("png", 64, 48)


# The flag ----------------------------------------------------------------


def test_the_routes_exist_only_with_attachments_enabled(world):
    with world.client(attachments_enabled=False) as c:
        missing = c.get(URL, headers=bearer(world.alice))
        paths = c.get("/openapi.json").json()["paths"]
    assert missing.status_code == 404
    assert not any(path.startswith(URL) for path in paths)


def test_the_openapi_documents_the_routes(world):
    with world.client() as c:
        paths = c.get("/openapi.json").json()["paths"]
    assert set(paths) >= {URL, f"{URL}/{{attachment_id}}", f"{URL}/{{attachment_id}}/content"}
    schema = paths[URL]["post"]["requestBody"]["content"]["multipart/form-data"]["schema"]
    assert schema["required"] == ["file"]


def test_attachments_need_multimodal():
    with pytest.raises(ValidationError, match="ATTACHMENTS_ENABLED requires MULTIMODAL_ENABLED"):
        settings(attachments_enabled=True)


def test_default_services_keep_attachments_next_to_the_database(tmp_path, monkeypatch):
    for key in ("STT_MODEL", "ATTACHMENTS_DIR", "TENANT_PERMISSIONS_PATH"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("MEDIA_TMP_DIR", str(tmp_path / "media"))
    flags = settings(
        auth_mode="shared_key",
        runs_api_key="k" * 40,
        sqlite_path=str(tmp_path / "data" / "koreai.db"),
        tools_enabled=False,
        multimodal_enabled=True,
        attachments_enabled=True,
    )
    with TestClient(create_app(flags)) as c:
        headers = {"Authorization": f"Bearer {'k' * 40}", "X-Tenant-ID": "acme"}
        made = c.post(URL, files={"file": ("a.png", png(), "image/png")}, headers=headers)
    assert made.status_code == 201
    stored = tmp_path / "data" / "attachments" / "acme" / made.json()["id"]
    assert stored.is_file()


def test_attachments_are_off_unless_enabled(tmp_path, monkeypatch):
    monkeypatch.setenv("MEDIA_TMP_DIR", str(tmp_path / "media"))
    monkeypatch.delenv("STT_MODEL", raising=False)
    flags = settings(
        auth_mode="shared_key",
        runs_api_key="k" * 40,
        sqlite_path=str(tmp_path / "koreai.db"),
        tools_enabled=False,
        multimodal_enabled=True,
    )
    services = default_services(flags)
    try:
        assert services.multimodal.attachments is None
        assert not (tmp_path / "attachments").exists()
    finally:
        import asyncio

        asyncio.run(services.close())
