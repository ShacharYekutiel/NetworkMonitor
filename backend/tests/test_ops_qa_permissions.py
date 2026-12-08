"""[ops] QA (architecture § 18.12 "Permissions"): a user sees only their own operations.

- another user's id answers exactly like an unknown id (`404 not_found`) on every `{id}`
  endpoint: GET, failures, cancel, rerun, file; seen / dismiss ignore foreign ids and a
  foreign `finished_before` never touches other users' rows;
- viewer: may start / download its own `export.ports_csv`, `403` on admin kinds (no row left);
- an admin demoted to viewer: rows still listed, `result.available: false` /
  `reason: "forbidden"`, download / cancel / rerun `403`;
- API tokens: the operation belongs to the token's user (same panel), a viewer-role token of an
  admin acts as a viewer, assistant kinds need a session (`403`);
- feature OFF: `409 feature_disabled` on start and on download.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.operations import registry
from netmon.runtime import Runtime
from tests.conftest import default_group_id, make_device, make_sensor, requires_db

pytestmark = requires_db

ID_ENDPOINTS = (
    ("get", "/api/operations/{id}"),
    ("get", "/api/operations/{id}/failures"),
    ("get", "/api/operations/{id}/results"),
    ("post", "/api/operations/{id}/cancel"),
    ("post", "/api/operations/{id}/rerun"),
    ("get", "/api/operations/{id}/file"),
)


# ---------------------------------------------------------------------------- helpers
def landed(*kinds: str) -> bool:
    """The kinds' handlers (or "Run again" adapters / hooks) are importable in this checkout."""
    for name in kinds:
        k = registry.KINDS[name]
        obj = registry.handler_of(k) if k.api else registry.resolve(k.rerun_handler)
        if obj is None:
            return False
    return True


def needs(*kinds: str) -> pytest.MarkDecorator:
    """Skip (clearly marked) while a kind this test drives has not landed in the tree."""
    return pytest.mark.skipif(not landed(*kinds), reason=f"[ops] not landed yet: {kinds}")


def _client(app: Any, **headers: str) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver", headers=headers
    )


async def _user(admin: httpx.AsyncClient, name: str, role: str) -> int:
    r = await admin.post(
        "/api/users", json={"username": name, "password": f"{name}-pass-1", "role": role}
    )
    assert r.status_code == 201, r.text
    return int(r.json()["id"])


async def _login(c: httpx.AsyncClient, name: str) -> None:
    r = await c.post("/api/auth/login", json={"username": name, "password": f"{name}-pass-1"})
    assert r.status_code == 200, r.text


@pytest.fixture
async def other(app: Any, admin: httpx.AsyncClient) -> AsyncIterator[httpx.AsyncClient]:
    """A second ADMIN (same role as the owner: ownership, not the role, hides the rows)."""
    await _user(admin, "admin2", "admin")
    async with _client(app) as c:
        await _login(c, "admin2")
        yield c


@pytest.fixture
async def fast(rt: Runtime) -> AsyncIterator[None]:
    svc = rt.operations
    saved = (svc.flush_interval_s, svc.frame_interval_s)
    svc.flush_interval_s, svc.frame_interval_s = 0.2, 0.05
    yield
    await rt.drain()
    for h in svc.live_handles():
        await h.finish("failed")
    svc.flush_interval_s, svc.frame_interval_s = saved


async def start(c: httpx.AsyncClient, kind: str, **params: Any) -> httpx.Response:
    return await c.post(
        "/api/operations", json={"kind": kind, "request_id": str(uuid.uuid4()), "params": params}
    )


async def wait_done(c: httpx.AsyncClient, op_id: int, timeout: float = 30.0) -> dict[str, Any]:
    end = asyncio.get_running_loop().time() + timeout
    while True:
        r = await c.get(f"/api/operations/{op_id}")
        assert r.status_code == 200, r.text
        op = r.json()
        if op["state"] not in ("queued", "running"):
            return op
        assert asyncio.get_running_loop().time() < end, op
        await asyncio.sleep(0.05)


async def op_count(rt: Runtime) -> int:
    async with rt.sessionmaker() as s:
        return int((await s.execute(text("SELECT count(*) FROM operations"))).scalar_one())


async def raw(rt: Runtime, op_id: int) -> Any:
    async with rt.sessionmaker() as s:
        return (await s.execute(text("SELECT * FROM operations WHERE id = :i"), {"i": op_id})).one()


async def _configs(rt: Runtime, admin: httpx.AsyncClient, n: int) -> None:
    async with rt.sessionmaker() as s:
        for i in range(n):
            d = await make_device(admin, name=f"cfg{i}", host=f"127.0.40.{i + 1}")
            await s.execute(
                text(
                    "INSERT INTO config_versions (device_id, collected_at, trigger, driver, "
                    "sha256, content, masked, size_bytes, lines, initial, is_latest) VALUES "
                    "(:d, now(), 'manual', 'cisco_ios', :h, 'hostname x\n', false, 10, 1, "
                    "true, true)"
                ),
                {"d": d["id"], "h": f"{i:064d}"},
            )
        await s.commit()


async def _assert_all_404(c: httpx.AsyncClient, op_id: int, unknown: int) -> None:
    """Every `{id}` endpoint answers the foreign id exactly like an unknown id."""
    for method, path in ID_ENDPOINTS:
        r = await getattr(c, method)(path.format(id=op_id))
        u = await getattr(c, method)(path.format(id=unknown))
        assert r.status_code == 404, (path, r.status_code, r.text)
        assert r.json()["error"]["code"] == "not_found", (path, r.text)
        assert r.json() == u.json(), (path, r.text, u.text)


# ---------------------------------------------------------------------------- foreign ids
@needs("sensors.bulk_impact", "export.ports_csv", "discovery.scan")
async def test_foreign_ids_are_404_on_every_endpoint_in_every_state(
    rt: Runtime,
    admin: httpx.AsyncClient,
    other: httpx.AsyncClient,
    viewer: httpx.AsyncClient,
    fast: None,
) -> None:
    dev = await make_device(admin, name="sw-perm", host="127.0.41.1")
    sids = [(await make_sensor(admin, dev["id"], "ping", name=f"p{i}"))["id"] for i in range(3)]
    # finished, rerun offered
    r = await start(admin, "sensors.bulk_impact", sensor_ids=sids, impact="warning")
    assert r.status_code == 202, r.text
    bulk = await wait_done(admin, r.json()["operation"]["id"])
    assert bulk["state"] == "succeeded" and bulk["rerun"] is True
    # finished export with a ready file (any role kind)
    r = await start(admin, "export.ports_csv", device_id=dev["id"])
    assert r.status_code == 202, r.text
    exp = await wait_done(admin, r.json()["operation"]["id"])
    assert exp["file"]["state"] == "ready"
    # running and cancellable: a profile scan over a /24 to a closed port
    gid = await default_group_id(admin)
    p = await admin.post(
        "/api/discovery/profiles",
        json={
            "name": "perm-lab",
            "targets": ["127.0.42.0/24"],
            "group_id": gid,
            "options": {"ping": False, "tcp": False, "snmp_port": 1},
        },
    )
    assert p.status_code == 201, p.text
    r = await admin.post(f"/api/discovery/profiles/{p.json()['id']}/run")
    assert r.status_code == 202, r.text
    scan_op = r.json()["operation_id"]
    assert isinstance(scan_op, int)
    unknown = 10_000_000
    try:
        for op_id in (bulk["id"], exp["id"], scan_op):
            for c in (other, viewer):
                await _assert_all_404(c, op_id, unknown)
        # the owner still sees them all (and the foreign cancel did nothing)
        for op_id in (bulk["id"], exp["id"], scan_op):
            assert (await admin.get(f"/api/operations/{op_id}")).status_code == 200
        assert (await admin.get(f"/api/operations/{scan_op}")).json()["cancel_requested"] is False
        assert (await admin.get(f"/api/operations/{exp['id']}/file")).status_code == 200
        # lists / history / summary of the other users: nothing of the owner's
        for c in (other, viewer):
            for path in (
                "/api/operations",
                "/api/operations?view=finished",
                "/api/operations/history",
                "/api/operations/history?dismissed=only",
            ):
                body = (await c.get(path)).json()
                assert body["items"] == [] and body["total"] == 0, (path, body)
            s = (await c.get("/api/operations/summary")).json()
            assert s == {
                "running": 0,
                "queued": 0,
                "unseen": 0,
                "unseen_failed": 0,
                "unseen_partial": 0,
            }
        # seen / dismiss with foreign ids or a foreign finished_before: ignored
        ids = [bulk["id"], exp["id"], scan_op]
        r = await other.post("/api/operations/seen", json={"ids": ids})
        assert r.status_code == 200 and r.json()["summary"]["unseen"] == 0
        r = await other.post("/api/operations/dismiss", json={"ids": ids})
        assert r.status_code == 200 and r.json()["dismissed"] == 0
        r = await other.post(
            "/api/operations/dismiss", json={"finished_before": "2999-01-01T00:00:00.000Z"}
        )
        assert r.status_code == 200 and r.json()["dismissed"] == 0
        for op_id in (bulk["id"], exp["id"]):
            row = await raw(rt, op_id)
            assert row.seen_at is None and row.dismissed_at is None
        assert (await admin.get("/api/operations/summary")).json()["unseen"] == 2
    finally:
        h = rt.operations.get(scan_op)
        if h is not None:
            await rt.operations.request_cancel(h)
        await rt.discovery.wait()


# ---------------------------------------------------------------------------- roles
@needs("sensors.bulk_impact", "export.ports_csv", "export.config_zip")
async def test_viewer_kinds(
    rt: Runtime, admin: httpx.AsyncClient, viewer: httpx.AsyncClient, fast: None, feats: Any
) -> None:
    feats(config_backup=True, audit=True)
    dev = await make_device(admin, name="sw-view", host="127.0.43.1")
    sid = (await make_sensor(admin, dev["id"], "ping", name="p"))["id"]
    n0 = await op_count(rt)
    gid = await default_group_id(admin)
    for kind, params in (
        ("sensors.bulk_impact", {"sensor_ids": [sid], "impact": "warning"}),
        ("sensors.bulk_severity", {"sensor_ids": [sid], "severity_down": None}),
        ("sensors.bulk_event_noise", {"sensor_ids": [sid], "event_noise": {"flap": "off"}}),
        ("sensors.bulk_delete", {"sensor_ids": [sid]}),
        ("tree.move", {"device_ids": [dev["id"]], "target_group_id": gid}),
        ("export.config_zip", {"group_id": None}),
        ("event_rules.enable_many", {"rule_ids": [1], "enabled": True}),
    ):
        if registry.handler_of(registry.KINDS[kind]) is None:
            continue  # not built yet
        r = await start(viewer, kind, **params)
        assert r.status_code == 403, (kind, r.text)
        assert r.json()["error"]["code"] == "forbidden"
    est = await viewer.post(
        "/api/operations/estimate", json={"kind": "export.config_zip", "params": {}}
    )
    assert est.status_code == 403
    assert await op_count(rt) == n0  # a refused start leaves no row
    # its own any-role export works end to end
    r = await start(viewer, "export.ports_csv", device_id=dev["id"])
    assert r.status_code == 202, r.text
    op = await wait_done(viewer, r.json()["operation"]["id"])
    assert op["state"] == "succeeded" and op["rerun"] is True
    assert (await viewer.get(f"/api/operations/{op['id']}/file")).status_code == 200
    r = await viewer.post(f"/api/operations/{op['id']}/rerun")
    assert r.status_code == 202, r.text
    # limits: usage only for admins
    lim = (await viewer.get("/api/operations/limits")).json()
    assert lim["exports"]["usage"] is None
    assert (await admin.get("/api/operations/limits")).json()["exports"]["usage"] is not None


@needs("tree.move", "export.config_zip", "discovery.scan")
async def test_demoted_admin(
    rt: Runtime, app: Any, admin: httpx.AsyncClient, fast: None, feats: Any
) -> None:
    feats(config_backup=True)
    uid = await _user(admin, "boss", "admin")
    root = await default_group_id(admin)
    tgt = (await admin.post("/api/groups", json={"name": "T", "parent_id": root})).json()["id"]
    dev = await make_device(admin, name="sw-dem", host="127.0.44.1")
    await _configs(rt, admin, 2)
    gid = root
    p = await admin.post(
        "/api/discovery/profiles",
        json={
            "name": "dem-lab",
            "targets": ["127.0.45.0/24"],
            "group_id": gid,
            "options": {"ping": False, "tcp": False, "snmp_port": 1},
        },
    )
    assert p.status_code == 201, p.text
    async with _client(app) as boss:
        await _login(boss, "boss")
        r = await start(boss, "tree.move", device_ids=[dev["id"]], target_group_id=tgt)
        assert r.status_code == 202, r.text
        move = await wait_done(boss, r.json()["operation"]["id"])
        assert move["state"] == "succeeded" and move["result"]["available"] is True
        assert move["rerun"] is True
        r = await start(boss, "export.config_zip", group_id=None)
        assert r.status_code == 202, r.text
        zip_op = await wait_done(boss, r.json()["operation"]["id"])
        assert zip_op["file"]["state"] == "ready"
        r = await boss.post(f"/api/discovery/profiles/{p.json()['id']}/run")
        assert r.status_code == 202, r.text
        scan_op = r.json()["operation_id"]
        try:
            r = await admin.patch(f"/api/users/{uid}", json={"role": "viewer"})
            assert r.status_code == 200, r.text
            await _login(boss, "boss")  # the role change ended the session
            listed = (await boss.get("/api/operations/history")).json()
            assert {i["id"] for i in listed["items"]} == {move["id"], zip_op["id"], scan_op}
            m = (await boss.get(f"/api/operations/{move['id']}")).json()
            assert m["result"]["available"] is False and m["result"]["reason"] == "forbidden"
            assert m["rerun"] is False
            r = await boss.post(f"/api/operations/{move['id']}/rerun")
            assert r.status_code == 403, r.text
            r = await boss.get(f"/api/operations/{zip_op['id']}/file")
            assert r.status_code == 403 and r.json()["error"]["code"] == "forbidden"
            s = (await boss.get(f"/api/operations/{scan_op}")).json()
            assert s["state"] == "running" and s["cancellable"] is False
            assert s["result"]["reason"] == "forbidden"
            r = await boss.post(f"/api/operations/{scan_op}/cancel")
            assert r.status_code == 403, r.text
            # seen / dismiss are UI state: still allowed on own rows
            r = await boss.post("/api/operations/dismiss", json={"ids": [move["id"]]})
            assert r.json()["dismissed"] == 1
        finally:
            h = rt.operations.get(scan_op)
            if h is not None:
                await rt.operations.request_cancel(h)
            await rt.discovery.wait()


# ---------------------------------------------------------------------------- API tokens
@needs("sensors.bulk_impact", "export.ports_csv")
async def test_api_tokens(
    rt: Runtime, app: Any, admin: httpx.AsyncClient, fast: None, feats: Any
) -> None:
    feats(assistant=True)
    dev = await make_device(admin, name="sw-tok", host="127.0.46.1")
    sids = [(await make_sensor(admin, dev["id"], "ping", name=f"p{i}"))["id"] for i in range(2)]
    tok_admin = (
        await admin.post("/api/tokens", json={"name": "ops-admin", "role": "admin"})
    ).json()["token"]
    tok_view = (
        await admin.post("/api/tokens", json={"name": "ops-view", "role": "viewer"})
    ).json()["token"]
    # an operation started in the browser session can be read with the token
    r = await start(admin, "export.ports_csv", device_id=dev["id"])
    sess_op = await wait_done(admin, r.json()["operation"]["id"])
    async with (
        _client(app, Authorization=f"Bearer {tok_admin}") as ta,
        _client(app, Authorization=f"Bearer {tok_view}") as tv,
    ):
        assert (await ta.get(f"/api/operations/{sess_op['id']}")).status_code == 200
        assert (await ta.get(f"/api/operations/{sess_op['id']}/file")).status_code == 200
        # started with the token: belongs to the token's user, in the session's panel
        r = await start(ta, "sensors.bulk_impact", sensor_ids=sids, impact="warning")
        assert r.status_code == 202, r.text
        tok_op = await wait_done(ta, r.json()["operation"]["id"])
        assert tok_op["state"] == "succeeded"
        hist = (await admin.get("/api/operations/history")).json()
        assert tok_op["id"] in {i["id"] for i in hist["items"]}
        # the viewer-role token of an admin acts as a viewer
        r = await start(tv, "sensors.bulk_impact", sensor_ids=sids, impact="none")
        assert r.status_code == 403, r.text
        v = (await tv.get(f"/api/operations/{tok_op['id']}")).json()
        assert v["rerun"] is False
        assert (await tv.post(f"/api/operations/{tok_op['id']}/rerun")).status_code == 403
        r = await start(tv, "export.ports_csv", device_id=dev["id"])
        assert r.status_code == 202, r.text
        # assistant kinds need an interactive session
        kind = registry.KINDS["export.assistant_table"]
        if registry.handler_of(kind) is not None:
            r = await start(
                ta, "export.assistant_table", source="data", message_id=1, seq=1, format="csv"
            )
            assert r.status_code == 403, r.text
            r = await ta.post(
                "/api/operations/estimate",
                json={
                    "kind": "export.assistant_table",
                    "params": {"source": "data", "message_id": 1, "seq": 1, "format": "csv"},
                },
            )
            assert r.status_code == 403, r.text


# ---------------------------------------------------------------------------- features
@needs("export.config_zip")
async def test_feature_off_on_start_download_and_rerun(
    rt: Runtime, admin: httpx.AsyncClient, fast: None, feats: Any
) -> None:
    await _configs(rt, admin, 1)
    n0 = await op_count(rt)
    r = await start(admin, "export.config_zip", group_id=None)
    assert r.status_code == 409 and r.json()["error"]["code"] == "feature_disabled", r.text
    assert r.json()["error"]["details"] == [{"feature": "config_backup"}]
    assert await op_count(rt) == n0
    feats(config_backup=True)
    r = await start(admin, "export.config_zip", group_id=None)
    assert r.status_code == 202, r.text
    op = await wait_done(admin, r.json()["operation"]["id"])
    assert op["file"]["state"] == "ready" and op["rerun"] is True
    feats(config_backup=False)
    r = await admin.get(f"/api/operations/{op['id']}/file")
    assert r.status_code == 409 and r.json()["error"]["code"] == "feature_disabled"
    o = (await admin.get(f"/api/operations/{op['id']}")).json()
    assert o["rerun"] is False
    r = await admin.post(f"/api/operations/{op['id']}/rerun")
    assert r.status_code == 409 and r.json()["error"]["code"] == "feature_disabled"
