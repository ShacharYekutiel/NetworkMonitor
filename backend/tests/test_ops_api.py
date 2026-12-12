"""[ops] `/api/operations` (api.md § [ops]): lists, summary, history filters, ownership (404 for
another user's id on every endpoint), start with checks / idempotency, cancel, rerun, seen /
dismiss (also over 5 000 rows), failures, limits, estimate and the export file download."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from pydantic import BaseModel, Field
from sqlalchemy import text

from netmon.api.errors import validation_error
from netmon.operations import FileSpec, ResultRef, Target, registry
from netmon.operations.registry import Plan
from netmon.operations.service import OperationsService
from netmon.runtime import Runtime
from tests.conftest import requires_db
from tests.test_ops_service import user_id

pytestmark = requires_db


# ---------------------------------------------------------------------------- fakes
class BulkIn(BaseModel):
    sensor_ids: list[int] = Field(min_length=1)


class FakeBulk:
    model = BulkIn
    slot = None

    def __init__(self) -> None:
        self.gate = asyncio.Event()
        self.gate.set()
        self.runs = 0

    async def precheck(self, ctx: Any, data: BulkIn) -> Plan:
        if 0 in data.sensor_ids:
            raise validation_error(["body", "params", "sensor_ids"], "Unknown sensor ids: 0")
        return Plan(
            params={"sensors": len(data.sensor_ids), "secret": "x"}, total=len(data.sensor_ids)
        )

    async def run(self, ctx: Any, h: Any, plan: Plan) -> None:
        self.runs += 1
        ids = plan.total or 0
        for i in range(ids):
            if h.cancel_requested:
                h.progress(inc={"not_started": ids - i})
                await h.finish("cancelled")
                return
            h.progress(add=1, inc={"deleted": 1})
            if i == 0:
                await self.gate.wait()
        await h.finish("succeeded")


class PortsIn(BaseModel):
    device_id: int


class FakeExport:
    model = PortsIn
    slot = "exports"
    name = "ports-sw1.csv"

    async def precheck(self, ctx: Any, data: PortsIn) -> Plan:
        ctx.rt.operations.store.check_space()
        return Plan(
            target=Target("device", data.device_id, "sw1"),
            file=FileSpec(self.name, "text/csv; charset=utf-8", "csv"),
        )

    async def run(self, ctx: Any, h: Any, plan: Plan) -> None:
        with ctx.rt.operations.store.writer(h.id, "csv") as w:
            w.write(b"\xef\xbb\xbfname\r\nGi1/0/1\r\n")
            size = w.commit()
        h.progress(1, counters={"rows": 1})
        h.file_ready(size)
        await h.finish("succeeded")

    async def estimate(self, ctx: Any, data: PortsIn) -> dict[str, Any]:
        return {"rows": None, "direct_max": None, "direct": True}


@pytest.fixture
async def fakes(
    rt: Runtime, admin: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[dict[str, Any]]:
    bulk, export = FakeBulk(), FakeExport()
    monkeypatch.setitem(registry._resolved, registry.KINDS["sensors.bulk_delete"].handler, bulk)  # noqa: SLF001
    monkeypatch.setitem(registry._resolved, registry.KINDS["export.ports_csv"].handler, export)  # noqa: SLF001
    svc: OperationsService = rt.operations
    saved = (svc.flush_interval_s, svc.frame_interval_s)
    svc.flush_interval_s, svc.frame_interval_s = 0.2, 0.05
    yield {"bulk": bulk, "export": export}
    bulk.gate.set()
    await rt.drain()
    for h in svc.live_handles():
        await h.finish("failed")
    svc.flush_interval_s, svc.frame_interval_s = saved


def start_body(kind: str = "sensors.bulk_delete", **params: Any) -> dict[str, Any]:
    return {
        "kind": kind,
        "request_id": str(uuid.uuid4()),
        "params": params or {"sensor_ids": [1, 2, 3]},
    }


async def wait_state(c: httpx.AsyncClient, op_id: int, *states: str) -> dict[str, Any]:
    for _ in range(200):
        r = await c.get(f"/api/operations/{op_id}")
        if r.json()["state"] in states:
            return r.json()
        await asyncio.sleep(0.02)
    raise AssertionError(r.json())


# ---------------------------------------------------------------------------- tests
async def test_empty_lists_and_summary(admin: httpx.AsyncClient, viewer: httpx.AsyncClient) -> None:
    for c in (admin, viewer):
        r = await c.get("/api/operations")
        assert r.status_code == 200
        assert r.json() == {
            "items": [],
            "total": 0,
            "page": 1,
            "page_size": 100,
            "summary": {
                "running": 0,
                "queued": 0,
                "unseen": 0,
                "unseen_failed": 0,
                "unseen_partial": 0,
            },
        }
        assert (await c.get("/api/operations/summary")).json()["unseen"] == 0
        assert (await c.get("/api/operations?view=finished")).status_code == 200
        assert (await c.get("/api/operations?view=x")).status_code == 422


async def test_start_replay_conflict_and_checks(
    rt: Runtime, admin: httpx.AsyncClient, viewer: httpx.AsyncClient, fakes: dict[str, Any]
) -> None:
    body = start_body()
    r = await admin.post("/api/operations", json=body)
    assert r.status_code == 202, r.text
    op = r.json()["operation"]
    assert r.json()["replayed"] is False
    assert op["kind"] == "sensors.bulk_delete" and op["params"] == {"sensors": 3}
    assert op["progress"]["unit"] == "sensors" and op["progress"]["total"] == 3
    done = await wait_state(admin, op["id"], "succeeded")
    assert done["counters"] == {"deleted": 3} and done["rerun"] is True
    # replay: same kind and params -> the same operation, nothing new runs
    r = await admin.post("/api/operations", json=body)
    assert r.status_code == 202 and r.json()["replayed"] is True
    assert r.json()["operation"]["id"] == op["id"] and fakes["bulk"].runs == 1
    r = await admin.post("/api/operations", json={**body, "params": {"sensor_ids": [9]}})
    assert r.status_code == 409 and r.json()["error"]["code"] == "request_id_conflict"
    # checks before the row
    r = await admin.post("/api/operations", json=start_body(sensor_ids=[0, 1]))
    assert r.status_code == 422
    assert r.json()["error"]["details"][0]["loc"] == ["body", "params", "sensor_ids"]
    r = await admin.post("/api/operations", json=start_body(sensor_ids=[]))
    assert r.status_code == 422
    assert r.json()["error"]["details"][0]["loc"][:3] == ["body", "params", "sensor_ids"]
    r = await admin.post("/api/operations", json=start_body("no.kind"))
    assert r.status_code == 422 and r.json()["error"]["details"][0]["loc"] == ["body", "kind"]
    r = await admin.post("/api/operations", json=start_body("discovery.scan"))
    assert r.status_code == 422  # started by its own endpoint
    r = await viewer.post("/api/operations", json=start_body())
    assert r.status_code == 403
    r = await admin.post("/api/operations", json=start_body("export.audit_csv", since=None))
    assert r.status_code in (409, 422)  # audit OFF (or no handler in this build)
    async with rt.sessionmaker() as s:
        assert (await s.execute(text("SELECT count(*) FROM operations"))).scalar() == 1


async def test_cancel_rerun_and_foreign_ids(
    rt: Runtime, admin: httpx.AsyncClient, viewer: httpx.AsyncClient, fakes: dict[str, Any]
) -> None:
    fakes["bulk"].gate.clear()
    r = await admin.post("/api/operations", json=start_body(sensor_ids=list(range(1, 11))))
    op_id = r.json()["operation"]["id"]
    op = await wait_state(admin, op_id, "running")
    assert op["cancellable"] is True and op["rerun"] is False
    # another user: 404 everywhere, exactly like an unknown id
    for method, path in (
        ("get", f"/api/operations/{op_id}"),
        ("get", f"/api/operations/{op_id}/failures"),
        ("post", f"/api/operations/{op_id}/cancel"),
        ("post", f"/api/operations/{op_id}/rerun"),
        ("get", f"/api/operations/{op_id}/file"),
        ("get", "/api/operations/999999"),
    ):
        resp = await getattr(viewer, method)(path)
        assert resp.status_code == 404, (path, resp.text)
        assert resp.json()["error"]["code"] == "not_found"
    r = await admin.post(f"/api/operations/{op_id}/rerun")
    assert r.status_code == 409 and r.json()["error"]["code"] == "not_rerunnable"
    r = await admin.post(f"/api/operations/{op_id}/cancel")
    assert r.status_code == 202 and r.json()["cancel_requested"] is True
    assert (await admin.post(f"/api/operations/{op_id}/cancel")).status_code == 202
    fakes["bulk"].gate.set()
    op = await wait_state(admin, op_id, "cancelled")
    assert op["counters"] == {"deleted": 1, "not_started": 9}
    r = await admin.post(f"/api/operations/{op_id}/cancel")
    assert r.status_code == 202 and r.json()["state"] == "cancelled"
    # run again: a new operation from the stored input
    r = await admin.post(f"/api/operations/{op_id}/rerun")
    assert r.status_code == 202, r.text
    new_id = r.json()["operation"]["id"]
    assert new_id != op_id
    assert (await wait_state(admin, new_id, "succeeded"))["counters"] == {"deleted": 10}
    r = await admin.post(f"/api/operations/{new_id}/cancel")
    assert r.status_code == 409 and r.json()["error"]["code"] == "operation_finished"
    assert r.json()["error"]["details"] == [{"state": "succeeded"}]
    # a kind without cancel
    h = await rt.operations.start(user_id=await user_id(rt), kind="topology.refresh")
    r = await admin.post(f"/api/operations/{h.id}/cancel")
    assert r.status_code == 409 and r.json()["error"]["code"] == "not_cancellable"
    await h.finish("succeeded")


async def test_result_available_forbidden_and_failures(
    rt: Runtime, admin: httpx.AsyncClient, viewer: httpx.AsyncClient, fakes: dict[str, Any]
) -> None:
    uid = await user_id(rt)
    vid = await user_id(rt, "viewer")
    h = await rt.operations.start(
        user_id=uid, kind="discovery.scan", result=ResultRef("discovery_scan", 424242)
    )
    rt.operations.failure_details_max = 2
    try:
        for i in range(5):
            h.fail_item(name=f"10.0.0.{i}", code="timeout", item_type="host")
        await h.finish("failed")
    finally:
        rt.operations.failure_details_max = 1000
    op = (await admin.get(f"/api/operations/{h.id}")).json()
    assert op["result"] == {
        "type": "discovery_scan",
        "id": 424242,
        "key": None,
        "available": False,
        "reason": "gone",
    }
    assert (op["failures_total"], op["failures_stored"]) == (5, 2)
    f = (await admin.get(f"/api/operations/{h.id}/failures?page_size=1")).json()
    assert f["total"] == 2 and len(f["items"]) == 1
    assert f["items"][0] == {
        "seq": 1,
        "item": {"type": "host", "id": None, "name": "10.0.0.0"},
        "code": "timeout",
        "message": None,
    }
    # an operation of the viewer of an admin kind (a demoted admin): forbidden, still listed
    hv = await rt.operations.start(
        user_id=vid, kind="topology.refresh", result=ResultRef("topology")
    )
    await hv.finish("succeeded")
    items = (await viewer.get("/api/operations?view=finished")).json()["items"]
    assert [i["id"] for i in items] == [hv.id]
    assert items[0]["result"]["available"] is False and items[0]["result"]["reason"] == "forbidden"
    assert items[0]["rerun"] is False
    r = await viewer.post(f"/api/operations/{hv.id}/cancel")
    assert r.status_code == 403


async def test_seen_dismiss_history(
    rt: Runtime, admin: httpx.AsyncClient, fakes: dict[str, Any]
) -> None:
    uid = await user_id(rt)
    async with rt.sessionmaker() as s:
        await s.execute(
            text(
                "INSERT INTO operations (user_id, kind, state, finished_at, target_type, "
                "target_name, created_at) SELECT :u, 'topology.refresh', "
                "CASE WHEN g % 10 = 0 THEN 'failed' ELSE 'succeeded' END, "
                "now() - make_interval(secs => g), 'device', 'sw-' || g, "
                "now() - make_interval(secs => g) FROM generate_series(1, 5000) g"
            ),
            {"u": uid},
        )
        await s.commit()
    summ = (await admin.get("/api/operations/summary")).json()
    assert summ == {
        "running": 0,
        "queued": 0,
        "unseen": 5000,
        "unseen_failed": 500,
        "unseen_partial": 0,
    }
    page = (await admin.get("/api/operations?view=finished&page_size=20")).json()
    assert page["total"] == 5000 and len(page["items"]) == 20
    newest = page["items"][0]
    r = await admin.post("/api/operations/seen", json={"finished_before": newest["finished_at"]})
    assert r.status_code == 200 and r.json()["summary"]["unseen"] == 0
    r = await admin.post(
        "/api/operations/seen", json={"ids": [1], "finished_before": newest["finished_at"]}
    )
    assert r.status_code == 422
    r = await admin.post("/api/operations/dismiss", json={"ids": [newest["id"], 999999]})
    assert r.json()["dismissed"] == 1
    r = await admin.post("/api/operations/dismiss", json={"finished_before": newest["finished_at"]})
    assert r.json()["dismissed"] == 4999
    assert (await admin.get("/api/operations?view=finished")).json()["total"] == 0
    hist = (await admin.get("/api/operations/history?page_size=5")).json()
    assert hist["total"] == 5000 and hist["items"][0]["dismissed"] is True
    assert (await admin.get("/api/operations/history?state=failed")).json()["total"] == 500
    assert (await admin.get("/api/operations/history?q=sw-4999")).json()["total"] == 1
    assert (await admin.get("/api/operations/history?q=%25")).json()["total"] == 0
    assert (await admin.get("/api/operations/history?dismissed=exclude")).json()["total"] == 0
    assert (await admin.get("/api/operations/history?kind=topology.refresh,ports.refresh")).json()[
        "total"
    ] == 5000
    for bad in ("state=nope", "kind=x.y", "origin=bot", "from=yesterday", "dismissed=all"):
        r = await admin.get(f"/api/operations/history?{bad}")
        assert r.status_code == 422, bad
    r = await admin.get("/api/operations/history?from=2026-12-02T00:00:00Z&to=2026-12-01T00:00:00Z")
    assert r.status_code == 422 and r.json()["error"]["details"][0]["loc"] == ["query", "from"]


async def test_export_file_download(
    rt: Runtime, admin: httpx.AsyncClient, viewer: httpx.AsyncClient, fakes: dict[str, Any]
) -> None:
    fakes["export"].name = "פורטים sw1.csv"
    r = await viewer.post(
        "/api/operations/estimate", json={"kind": "export.ports_csv", "params": {"device_id": 1}}
    )
    assert r.status_code == 200 and r.json()["direct"] is True
    r = await viewer.post("/api/operations", json=start_body("export.ports_csv", device_id=1))
    assert r.status_code == 202, r.text
    op = r.json()["operation"]
    assert op["state"] in ("queued", "running", "succeeded")
    op = await wait_state(viewer, op["id"], "succeeded")
    assert op["file"]["state"] == "ready" and op["file"]["size"] == 18
    d = await viewer.get(f"/api/operations/{op['id']}/file")
    assert d.status_code == 200
    assert d.content == b"\xef\xbb\xbfname\r\nGi1/0/1\r\n"
    assert d.headers["cache-control"] == "no-store"
    assert d.headers["x-content-type-options"] == "nosniff"
    assert "filename*=UTF-8''" in d.headers["content-disposition"]
    path = rt.operations.store.root / f"{op['id']}.csv"
    assert path.stat().st_mode & 0o777 == 0o600
    assert (await admin.get(f"/api/operations/{op['id']}/file")).status_code == 404  # not the owner
    async with rt.sessionmaker() as s:
        await s.execute(
            text("UPDATE operations SET file_expires_at = now() - interval '1 s' WHERE id = :i"),
            {"i": op["id"]},
        )
        await s.commit()
    r = await viewer.get(f"/api/operations/{op['id']}/file")
    assert r.status_code == 410 and r.json()["error"]["code"] == "export_expired"
    assert (await viewer.get(f"/api/operations/{op['id']}")).json()["file"]["state"] == "expired"
    async with rt.sessionmaker() as s:
        await s.execute(
            text("UPDATE operations SET file_expires_at = now() + interval '1 h' WHERE id = :i"),
            {"i": op["id"]},
        )
        await s.commit()
    # a missing file (restored database, deleted by hand): 410, the row says `removed` (no
    # Download any more) and the owner's panels get the frame at once (review R8)
    q: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    rt.hub.listeners.append(q)
    path.unlink()
    r = await viewer.get(f"/api/operations/{op['id']}/file")
    assert r.status_code == 410 and r.json()["error"]["code"] == "export_missing"
    after = (await viewer.get(f"/api/operations/{op['id']}")).json()["file"]
    assert after["state"] == "removed" and after["size"] is None and after["expires_at"] is None
    frames = []
    while not q.empty():
        frames.append(q.get_nowait())
    upd = [m for m in frames if m["type"] == "operation.update"]
    assert upd and upd[-1]["data"]["operation"]["file"]["state"] == "removed"
    r = await viewer.get(f"/api/operations/{op['id']}/file")
    assert r.status_code == 410 and r.json()["error"]["code"] == "export_missing"
    # disk limits at start
    store = rt.operations.store
    saved = (store.max_total_mb, store.min_free_mb)
    store.min_free_mb = 10**9
    try:
        r = await viewer.post("/api/operations", json=start_body("export.ports_csv", device_id=1))
    finally:
        store.max_total_mb, store.min_free_mb = saved
    assert r.status_code == 409 and r.json()["error"]["code"] == "export_space"
    assert r.json()["error"]["details"][0]["limit"] == "min_free_mb"


async def test_limits(admin: httpx.AsyncClient, viewer: httpx.AsyncClient) -> None:
    a = (await admin.get("/api/operations/limits")).json()
    assert a["sync"] == {
        "sensor_bulk": 1000,
        "tree_move_devices": 5000,
        "tree_move_groups": 1000,
        "discovery_import": 256,
    }
    assert a["exports"]["direct_max_rows"] == {
        "export.audit_csv": 100000,
        "export.assistant_table": 5000,
        "export.flow_records_csv": 100000,  # [1.10.0 search]
        "export.flow_conversations_csv": 100000,  # [1.10.0 search, on-prem]
        "export.flow_exposure_csv": 100000,  # [1.10.0 search, exposure]
    }
    assert a["exports"]["direct_max_devices"] == {"export.config_zip": 2000}
    assert a["exports"]["retention_hours"] == 72
    assert set(a["exports"]["usage"]) == {"used_mb", "free_mb", "max_total_mb", "min_free_mb"}
    v = (await viewer.get("/api/operations/limits")).json()
    assert v["exports"]["usage"] is None


async def test_settings_keys(rt: Runtime, admin: httpx.AsyncClient) -> None:
    from netmon.schemas.operations import SETTINGS_RANGES

    s = (await admin.get("/api/settings")).json()
    for key, (default, _lo, _hi) in SETTINGS_RANGES.items():
        assert s[key] == default, key
    assert s["discovery_keep_scans"] == 200  # owner decision
    for key, (_d, lo, hi) in SETTINGS_RANGES.items():
        for bad in (lo - 1, hi + 1):
            r = await admin.put("/api/settings", json={key: bad})
            assert r.status_code == 422, (key, bad)
    r = await admin.put(
        "/api/settings",
        json={
            "operations_flush_interval_s": 5,
            "operations_frame_interval_ms": 1000,
            "exports_concurrency": 4,
            "exports_max_total_mb": 100,
        },
    )
    assert r.status_code == 200
    svc = rt.operations
    assert (svc.flush_interval_s, svc.frame_interval_s, svc.exports_concurrency) == (5, 1.0, 4)
    assert svc.store.max_total_mb == 100
    await admin.put(
        "/api/settings",
        json={
            "operations_flush_interval_s": 2,
            "operations_frame_interval_ms": 500,
            "exports_concurrency": 2,
            "exports_max_total_mb": 5120,
        },
    )


async def test_preferences(admin: httpx.AsyncClient) -> None:
    good = {
        "operations.toast": "failures",
        "operations.toast_own_screen": True,
        "exports.mode": "background",
        "operations.scheduled": True,
    }
    r = await admin.patch("/api/auth/me", json={"preferences": good})
    assert r.status_code == 200, r.text
    assert {k: r.json()["user"]["preferences"][k] for k in good} == good
    for bad in (
        {"operations.toast": "some"},
        {"operations.toast_own_screen": "yes"},
        {"exports.mode": "later"},
        {"operations.scheduled": 1},
    ):
        r = await admin.patch("/api/auth/me", json={"preferences": bad})
        assert r.status_code == 422, bad


async def test_results_endpoint(
    rt: Runtime, admin: httpx.AsyncClient, viewer: httpx.AsyncClient
) -> None:
    uid = await user_id(rt)
    h = await rt.operations.start(user_id=uid, kind="template.apply")
    for outcome, n in (("created", 3), ("skipped", 2)):
        for i in range(n):
            h.add_result(
                outcome=outcome,
                name=f"{outcome}{i}",
                item_type="sensor",
                item_id=None if outcome == "skipped" else i + 1,
                code="exists" if outcome == "skipped" else None,
                detail={"type": "snmp_interface", "x": 1},
            )
    await rt.operations.flush()
    # while running: what is stored so far
    r = await admin.get(f"/api/operations/{h.id}/results", params={"page_size": 2})
    assert r.status_code == 200 and r.json()["total"] == 5 and len(r.json()["items"]) == 2
    assert r.json()["items"][0] == {
        "seq": 1,
        "outcome": "created",
        "item": {"type": "sensor", "id": 1, "name": "created0"},
        "code": None,
        "message": None,
        "detail": {"type": "snmp_interface"},
    }
    r = await admin.get(f"/api/operations/{h.id}/results", params={"outcome": "skipped"})
    assert [x["name"] for x in (i["item"] for i in r.json()["items"])] == ["skipped0", "skipped1"]
    assert r.json()["items"][0]["code"] == "exists"
    r = await admin.get(f"/api/operations/{h.id}/results", params={"outcome": "failed"})
    assert r.status_code == 422 and r.json()["error"]["details"][0]["loc"] == ["query", "outcome"]
    assert (await viewer.get(f"/api/operations/{h.id}/results")).status_code == 404
    await h.finish("succeeded")
    op = (await admin.get(f"/api/operations/{h.id}")).json()
    assert (op["results_total"], op["results_stored"]) == (5, 5)
    t = await rt.operations.start(user_id=uid, kind="topology.refresh")
    await t.finish("succeeded")
    r = await admin.get(f"/api/operations/{t.id}/results")
    assert r.json() == {"items": [], "total": 0, "page": 1, "page_size": 100}
    assert (await admin.get(f"/api/operations/{t.id}")).json()["results_total"] == 0


# ---------------------------------------------------------------------------- R5: per-user limit
@pytest.fixture
async def limit2(rt: Runtime, admin: httpx.AsyncClient) -> AsyncIterator[None]:
    r = await admin.put("/api/settings", json={"operations_active_max_per_user": 2})
    assert r.status_code == 200, r.text
    assert rt.operations.active_max_per_user == 2
    yield
    await admin.put("/api/settings", json={"operations_active_max_per_user": 20})


async def _op_count(rt: Runtime) -> int:
    async with rt.sessionmaker() as s:
        return int((await s.execute(text("SELECT count(*) FROM operations"))).scalar() or 0)


async def test_active_limit_per_user(
    rt: Runtime, admin: httpx.AsyncClient, fakes: dict[str, Any], limit2: None
) -> None:
    from netmon.operations.service import TooManyOperations

    uid = await user_id(rt)
    fakes["bulk"].gate.clear()
    body = start_body(sensor_ids=[1, 2])
    r = await admin.post("/api/operations", json=body)
    assert r.status_code == 202, r.text
    other = await rt.operations.start(user_id=uid, kind="topology.refresh")
    # scheduled runs are neither counted nor refused
    sched = await rt.operations.start(user_id=uid, kind="discovery.scan", origin="schedule")
    n = await _op_count(rt)
    r = await admin.post("/api/operations", json=start_body(sensor_ids=[3]))
    assert r.status_code == 409, r.text  # admins are limited too
    err = r.json()["error"]
    assert err["code"] == "too_many_operations" and err["details"] == [{"max": 2, "active": 2}]
    assert await _op_count(rt) == n  # no row
    # a replay of an existing request_id is answered, never refused
    r = await admin.post("/api/operations", json=body)
    assert r.status_code == 202 and r.json()["replayed"] is True
    # a subsystem route is refused before it starts anything (no scan row)
    gid = (await admin.get("/api/groups", params={"parent_id": "root"})).json()["items"][0]["id"]
    r = await admin.post("/api/discovery/scans", json={"targets": ["192.0.2.1"], "group_id": gid})
    assert r.status_code == 409 and r.json()["error"]["code"] == "too_many_operations"
    async with rt.sessionmaker() as s:
        assert (await s.execute(text("SELECT count(*) FROM discovery_scans"))).scalar() == 0
    # the service refuses whatever `strict` says
    with pytest.raises(TooManyOperations):
        await rt.operations.start(user_id=uid, kind="ports.refresh")
    # 0 = off
    await admin.put("/api/settings", json={"operations_active_max_per_user": 0})
    extra = await rt.operations.start(user_id=uid, kind="ports.refresh")
    assert extra.id is not None
    for h in (other, sched, extra):
        await h.finish("succeeded")
    fakes["bulk"].gate.set()


async def test_active_limit_is_race_safe(
    rt: Runtime, admin: httpx.AsyncClient, limit2: None
) -> None:
    from netmon.operations.service import TooManyOperations

    uid = await user_id(rt)
    first = await rt.operations.start(user_id=uid, kind="topology.refresh")
    results = await asyncio.gather(
        *(rt.operations.start(user_id=uid, kind="ports.refresh") for _ in range(5)),
        return_exceptions=True,
    )
    ok = [x for x in results if not isinstance(x, BaseException)]
    refused = [x for x in results if isinstance(x, TooManyOperations)]
    assert len(ok) == 1 and len(refused) == 4
    for h in (first, *ok):
        await h.finish("succeeded")
