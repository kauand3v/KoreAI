"""Roles over HTTP: each route needs a permission, and a key's role decides."""

import asyncio
import importlib
import pkgutil

import pytest
from fastapi.routing import APIRoute

from app.api import routes as routes_package
from tests.test_auth_api import World, bearer, wait
from tests.tools.conftest import call, context


@pytest.fixture
def world(tmp_path):
    w = World(tmp_path)
    w.viewer = w.keys.create("acme", "vic", role="viewer")
    w.member = w.keys.create("acme", "mia", role="member")
    w.approver = w.keys.create("acme", "april", role="approver")
    yield w
    w.db.close()


def start(c, key):
    return c.post("/api/v1/runs", json={"objective": "o", "agent": "analyst"}, headers=bearer(key))


def test_a_viewer_reads_but_cannot_start_runs(world):
    with world.client() as c:
        run = start(c, world.member).json()
        wait(c, run["id"], bearer(world.member))

        assert c.get(f"/api/v1/runs/{run['id']}", headers=bearer(world.viewer)).status_code == 200
        assert c.get("/api/v1/tools", headers=bearer(world.viewer)).status_code == 200
        refused = start(c, world.viewer)

    assert refused.status_code == 403
    assert refused.json()["detail"] == "the viewer role does not allow runs:write"
    (event,) = world.audit.list(tenant_id="acme", action="access.denied")
    assert event.actor == f"key:{world.viewer.key.id}"
    assert event.details == {
        "permission": "runs:write",
        "role": "viewer",
        "method": "POST",
        "path": "/api/v1/runs",
    }
    forbidden = world.metrics.registry.get_sample_value(
        "koreai_auth_failures_total", {"reason": "forbidden"}
    )
    assert forbidden == 1


def test_viewers_cannot_cancel_or_resume_runs_but_members_can(world):
    with world.client() as c:
        run = start(c, world.member).json()
        wait(c, run["id"], bearer(world.member))
        cancel = c.post(f"/api/v1/runs/{run['id']}/cancel", headers=bearer(world.viewer))
        resume = c.post(f"/api/v1/runs/{run['id']}/resume", headers=bearer(world.viewer))
        by_member = c.post(f"/api/v1/runs/{run['id']}/resume", headers=bearer(world.member))

    assert cancel.status_code == 403 and resume.status_code == 403
    assert by_member.status_code == 409  # allowed, but a completed run cannot be resumed


def test_only_approvers_and_admins_decide_approvals(world):
    def held():
        record = asyncio.run(
            world.executor.call(call("crm__send", text="hi"), context(tenant_id="acme"))
        )
        return record.approval_id

    first, second = held(), held()
    with world.client() as c:
        by_member = c.post(f"/api/v1/approvals/{first}/approve", headers=bearer(world.member))
        by_approver = c.post(f"/api/v1/approvals/{first}/approve", headers=bearer(world.approver))
        by_admin = c.post(
            f"/api/v1/approvals/{second}/reject", json={}, headers=bearer(world.alice)
        )

    assert by_member.status_code == 403
    assert by_approver.json()["decided_by"] == f"key:{world.approver.key.id}"
    assert by_admin.json()["status"] == "rejected"


def test_the_audit_log_is_for_admins(world):
    with world.client() as c:
        assert c.get("/api/v1/audit", headers=bearer(world.approver)).status_code == 403
        assert c.get("/api/v1/audit", headers=bearer(world.alice)).status_code == 200


def test_the_shared_key_is_not_limited(world):
    key = "s" * 40
    with world.client(auth_mode="shared_key", runs_api_key=key) as c:
        headers = {"X-API-Key": key, "X-Tenant-ID": "acme"}
        assert c.get("/api/v1/audit", headers=headers).status_code == 200
        assert (
            c.post(
                "/api/v1/runs", json={"objective": "o", "agent": "analyst"}, headers=headers
            ).status_code
            == 202
        )


def test_every_api_route_declares_a_permission():
    # Every router module, so that a new one cannot be forgotten. Health and
    # metrics are not tenant data; Slack requests carry Slack's signature.
    exempt = {"health", "metrics", "slack"}
    unguarded, checked = [], 0
    for info in pkgutil.iter_modules(routes_package.__path__):
        if info.name in exempt:
            continue
        module = importlib.import_module(f"{routes_package.__name__}.{info.name}")
        for route in module.router.routes:
            if not isinstance(route, APIRoute):
                continue
            checked += 1
            permissions = [
                getattr(dep.call, "permission", None) for dep in route.dependant.dependencies
            ]
            if not any(permissions):
                unguarded.append(f"{sorted(route.methods)} {route.path}")
    assert unguarded == []
    assert checked >= 22  # runs, audit, usage, conversations, knowledge, tools, approvals


def test_tenant_permissions_apply_to_the_api(world):
    from app.security.tenants import TenantPermissions

    policy = TenantPermissions.model_validate({"tenants": {"globex": {"agents": [], "tools": []}}})
    world.orchestrator.tenant_permissions = policy
    world.executor.tenant_permissions = policy
    with world.client() as c:
        refused = start(c, world.bob)
        bobs_tools = c.get("/api/v1/tools", headers=bearer(world.bob)).json()
        alices_tools = c.get("/api/v1/tools", headers=bearer(world.alice)).json()

    assert refused.status_code == 403
    assert refused.json()["detail"] == "agent 'analyst' is not available for this tenant"
    assert bobs_tools == []
    assert [(t["name"], t["agents"]) for t in alices_tools] == [("crm.send", ["analyst"])]


def test_usage_and_cost_are_for_admins_of_the_tenant(world):
    from app.observability.usage import use_usage_scope

    with use_usage_scope(tenant_id="acme", run_id="r1"):
        world.usage.record("chat", "openai", "gpt-x", prompt_tokens=1_000_000)
    with use_usage_scope(tenant_id="globex", run_id="r2"):
        world.usage.record("chat", "openai", "gpt-x", prompt_tokens=5)
    with world.client() as c:
        mine = c.get("/api/v1/usage", headers=bearer(world.alice)).json()
        by_run = c.get(
            "/api/v1/usage", params={"group_by": "run"}, headers=bearer(world.alice)
        ).json()
        refused = c.get("/api/v1/usage", headers=bearer(world.approver))
        bad_range = c.get(
            "/api/v1/usage",
            params={"since": "2026-12-17T00:00:00Z", "until": "2026-12-16T00:00:00Z"},
            headers=bearer(world.alice),
        )

    assert mine["tenant_id"] == "acme" and mine["currency"] == "USD"
    assert mine["total"]["calls"] == 1 and mine["total"]["cost"] == 1.0
    assert [g["key"] for g in mine["groups"]] == ["openai/gpt-x"]
    assert [g["key"] for g in by_run["groups"]] == ["r1"]
    assert refused.status_code == 403
    assert bad_range.status_code == 422
