"""[dash-D1] D1-B8: kiosk screens with dashboard rotations (api.md § [dash-D1] Kiosk screens):
the rotation keys of `KioskScreen` (write, validation, audit, feature OFF -> 409), `KioskView`
with no rows (today's view plus two null keys) and with rows (`rotation` modulo, `dashboard`
with the kiosk principal: scope -> not_found / outside_scope, no addresses without
`show_addresses`, fixed keys null), feature OFF -> fixed widgets even with rows, a deleted
dashboard shortens the rotation, `kiosk.refresh` on a dashboard change and on the toggle."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest

from netmon import kiosk
from netmon.runtime import Runtime
from tests.conftest import requires_db
from tests.test_dash_api import _create, _put, _user, mounted  # noqa: F401 - fixture
from tests.test_dash_api import on as _on_fixture  # noqa: F401 - the `on` fixture
from tests.test_dash_data import W, _inventory, _set, _sql
from tests.test_infra_off import make_screen

pytestmark = requires_db

FIXED = ("summary", "down_devices", "problems", "recent_alerts", "group_tiles", "map")


@pytest.fixture
async def on(
    rt: Runtime,
    app: Any,
    _on_fixture: httpx.AsyncClient,  # noqa: F811
) -> AsyncIterator[httpx.AsyncClient]:
    """Feature `dashboards` ON (tests/test_dash_api.py) and `noc` ON."""
    if getattr(app.state, "kiosk_limiter", None) is not None:
        app.state.kiosk_limiter.clear()
    await rt.features.apply({"noc": True})
    yield _on_fixture
    await rt.features.apply({"noc": False})


async def _view(
    app: Any, token: str, step: int | None = None, viewport: str | None = None
) -> dict[str, Any]:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as c:
        params: dict[str, Any] = {"step": step} if step is not None else {}
        if viewport is not None:
            params["viewport"] = viewport
        r = await c.get("/api/kiosk/view", headers={kiosk.HEADER: token}, params=params)
        assert r.status_code == 200, r.text
        return r.json()


async def test_rotation_api_and_view(rt: Runtime, app: Any, on: httpx.AsyncClient) -> None:
    admin = on
    inv = await _inventory(admin, rt)
    s1, s3 = inv["s"][0]["id"], inv["s"][2]["id"]
    scr = await make_screen(admin, name="Wall", scope_group_id=inv["core"])
    sid, token = scr["item"]["id"], scr["token"]
    assert scr["item"]["dashboards"] == [] and scr["item"]["rotation_s"] == 30
    # no rows: today's view plus the two null keys
    v = await _view(app, token)
    assert v["rotation"] is None and v["dashboard"] is None
    assert v["summary"] is not None and v["problems"] is not None
    items = (await admin.get("/api/dashboards")).json()["items"]
    overview = next(i["id"] for i in items if i["owner"]["kind"] == "builtin")
    d = await _create(
        admin,
        "Wall board",
        definition={
            "schema": 1,
            "widgets": [
                W("in", "value", {"sensor": {"sensor_id": s1}}, 0),
                W("out", "value", {"sensor": {"sensor_id": s3}}, 2),
                W("devs", "status_grid", {"selector": {"of": "devices"}}, 4),
                W(
                    "tbl",
                    "table",
                    {"selector": {"of": "devices"}},
                    6,
                    columns=["name", "address"],
                ),
                W("txt", "text", None, 8, markdown="[x](https://example.org)"),
            ],
        },
    )
    await rt.features.apply({"audit": True})
    r = await admin.patch(
        f"/api/kiosk-screens/{sid}",
        json={
            "dashboards": [{"dashboard_id": overview}, {"dashboard_id": d["id"], "dwell_s": 15}],
            "rotation_s": 20,
        },
    )
    assert r.status_code == 200, r.text
    item = r.json()
    assert item["rotation_s"] == 20
    assert item["dashboards"] == [
        {"dashboard_id": overview, "name": "Overview", "dwell_s": None, "exists": True},
        {"dashboard_id": d["id"], "name": "Wall board", "dwell_s": 15, "exists": True},
    ]
    listed = (await admin.get("/api/kiosk-screens")).json()["items"][0]
    assert listed["dashboards"] == item["dashboards"]
    rows = await _sql(
        rt,
        "SELECT changes::text AS c FROM audit_log WHERE action = 'kiosk_screen.update' "
        "ORDER BY id DESC",
    )
    changes = __import__("json").loads(rows[0]["c"])
    assert changes["dashboards"] == [[], ["Overview", "Wall board"]]
    assert changes["rotation_s"] == [30, 20]
    # step 0: the Overview with the kiosk principal; fixed keys null
    v = await _view(app, token)
    assert v["rotation"] == {"count": 2, "step": 0, "dwell_s": 20, "next_step": 1, "display": "fit"}
    assert all(v[k] is None for k in FIXED)
    assert v["screen"]["widgets"]  # the stored fixed widgets are still named
    dash = v["dashboard"]
    assert dash["id"] == overview and dash["name"] == "Overview" and dash["revision"] >= 1
    w = dash["data"]["widgets"]
    assert w["quick_actions"]["data"] is None and w["screens_nav"]["data"] is None
    assert w["status_counts"]["data"]["device_counts"]["total"] == 2  # the screen's scope
    # step 3 -> 3 mod 2 = 1: the board, its own dwell
    v = await _view(app, token, step=3)
    assert v["rotation"] == {"count": 2, "step": 1, "dwell_s": 15, "next_step": 0, "display": "fit"}
    w = v["dashboard"]["data"]["widgets"]
    assert w["in"]["state"] == "ok" and w["out"]["state"] == "not_found"  # outside the scope
    assert w["devs"]["data"]["total"] == 2 and w["devs"]["outside_scope"] == 1
    assert {r["address"] for r in w["tbl"]["data"]["rows"]} == {None}  # no show_addresses
    assert v["dashboard"]["data"]["variables"] == {}
    # show_addresses: hosts shown
    await admin.patch(f"/api/kiosk-screens/{sid}", json={"show_addresses": True})
    v = await _view(app, token, step=1)
    assert {r["address"] for r in v["dashboard"]["data"]["widgets"]["tbl"]["data"]["rows"]} == {
        "127.0.0.1",
        "127.0.0.2",
    }
    # a deleted dashboard: the rotation is shorter
    r = await admin.delete(f"/api/dashboards/{d['id']}", params={"confirm_kiosk": "true"})
    assert r.status_code == 204
    v = await _view(app, token, step=1)
    assert v["rotation"] == {"count": 1, "step": 0, "dwell_s": 20, "next_step": 0, "display": "fit"}
    # feature OFF: the fixed widgets even with rows; the rotation keys -> 409
    await rt.features.apply({"dashboards": False})
    v = await _view(app, token)
    assert v["rotation"] is None and v["dashboard"] is None and v["summary"] is not None
    for body in ({"rotation_s": 30}, {"dashboards": []}):
        r = await admin.patch(f"/api/kiosk-screens/{sid}", json=body)
        assert r.status_code == 409 and r.json()["error"]["code"] == "feature_disabled"
    r = await admin.patch(f"/api/kiosk-screens/{sid}", json={"name": "Wall 2"})
    assert r.status_code == 200 and r.json()["dashboards"][0]["dashboard_id"] == overview


async def test_rotation_validation(rt: Runtime, app: Any, on: httpx.AsyncClient) -> None:
    admin = on
    vera = await _user(app, admin, "vera")
    try:
        r = await vera.post("/api/dashboards", json={"name": "Hers"})
        hers = r.json()["id"]
        scr = await make_screen(admin, name="W")
        sid = scr["item"]["id"]
        for body, loc in (
            ({"dashboards": [{"dashboard_id": 999999}]}, ["body", "dashboards", 0, "dashboard_id"]),
            ({"dashboards": [{"dashboard_id": hers}]}, ["body", "dashboards", 0, "dashboard_id"]),
        ):
            r = await admin.patch(f"/api/kiosk-screens/{sid}", json=body)
            assert r.status_code == 422, body
            assert r.json()["error"]["details"][0]["loc"] == loc
        for body in ({"rotation_s": 5}, {"dashboards": [{"dashboard_id": 1, "dwell_s": 4000}]}):
            assert (await admin.patch(f"/api/kiosk-screens/{sid}", json=body)).status_code == 422
        mine = await _create(admin, "Mine")
        await _set(rt, "kiosk_rotation_max", 1)
        r = await admin.patch(
            f"/api/kiosk-screens/{sid}",
            json={"dashboards": [{"dashboard_id": mine["id"]}] * 2},
        )
        assert r.status_code == 422 and "kiosk_rotation_max" in r.json()["error"]["message"]
        # create with a rotation
        r = await admin.post(
            "/api/kiosk-screens",
            json={
                "name": "W2",
                "allowed_sources": ["127.0.0.0/8"],
                "dashboards": [{"dashboard_id": mine["id"]}],
                "rotation_s": 45,
            },
        )
        assert r.status_code == 201, r.text
        assert r.json()["item"]["rotation_s"] == 45
        assert [x["dashboard_id"] for x in r.json()["item"]["dashboards"]] == [mine["id"]]
        # a viewer manages no kiosk screens
        r = await vera.patch(f"/api/kiosk-screens/{sid}", json={"rotation_s": 60})
        assert r.status_code == 403
    finally:
        await vera.aclose()


async def test_display_and_viewport(rt: Runtime, app: Any, on: httpx.AsyncClient) -> None:
    """[dash-D1] owner decision 2026-12-03: `display` (fit, the default | scroll) on the screen,
    in `KioskView.rotation` and in `Dashboard.kiosk_screens`; the viewport the kiosk reports is
    kept (rotation rows and the feature ON only; bad values ignored, never an error)."""
    admin = on
    await rt.features.apply({"audit": True})
    d = await _create(admin, "Tall")
    scr = await make_screen(admin, name="Wall")
    sid, token = scr["item"]["id"], scr["token"]
    assert scr["item"]["display"] == "fit" and scr["item"]["viewport"] is None
    # without rotation rows the kiosk's size is not recorded (today's view)
    await _view(app, token, viewport="1920x1080")
    assert (await admin.get("/api/kiosk-screens")).json()["items"][0]["viewport"] is None
    r = await admin.patch(
        f"/api/kiosk-screens/{sid}",
        json={"dashboards": [{"dashboard_id": d["id"]}], "display": "scroll"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["display"] == "scroll"
    rows = await _sql(
        rt,
        "SELECT changes::text AS c FROM audit_log WHERE action = 'kiosk_screen.update' "
        "ORDER BY id DESC",
    )
    assert __import__("json").loads(rows[0]["c"])["display"] == ["fit", "scroll"]
    assert (
        await admin.patch(f"/api/kiosk-screens/{sid}", json={"display": "zoom"})
    ).status_code == 422
    v = await _view(app, token, viewport="1920x1080")
    assert v["rotation"]["display"] == "scroll"
    item = (await admin.get("/api/kiosk-screens")).json()["items"][0]
    assert item["viewport"] == {"w": 1920, "h": 1080}
    for bad in ("1920", "99x99", "1920x99999", "abcxdef", ""):
        await _view(app, token, viewport=bad)  # ignored, the view still answers
    await _view(app, token)  # no viewport: kept
    assert (await admin.get("/api/kiosk-screens")).json()["items"][0]["viewport"] == {
        "w": 1920,
        "h": 1080,
    }
    await _view(app, token, viewport="1280x1024")
    got = (await admin.get(f"/api/dashboards/{d['id']}")).json()["kiosk_screens"]
    assert got == [
        {"id": sid, "name": "Wall", "display": "scroll", "viewport": {"w": 1280, "h": 1024}}
    ]
    # create with a display; the feature OFF refuses the key (the other fields as today)
    r = await admin.post(
        "/api/kiosk-screens",
        json={"name": "W2", "allowed_sources": ["127.0.0.0/8"], "display": "scroll"},
    )
    assert r.status_code == 201 and r.json()["item"]["display"] == "scroll"
    await rt.features.apply({"dashboards": False})
    try:
        r = await admin.patch(f"/api/kiosk-screens/{sid}", json={"display": "fit"})
        assert r.status_code == 409 and r.json()["error"]["code"] == "feature_disabled"
        r = await admin.patch(f"/api/kiosk-screens/{sid}", json={"refresh_s": 60})
        assert r.status_code == 200 and r.json()["display"] == "scroll"  # data kept
        await _view(app, token, viewport="800x600")  # OFF: not recorded
        item = next(
            i for i in (await admin.get("/api/kiosk-screens")).json()["items"] if i["id"] == sid
        )
        assert item["viewport"] == {"w": 1280, "h": 1024}
    finally:
        await rt.features.apply({"dashboards": True})


async def test_display_change_audit(rt: Runtime, app: Any, on: httpx.AsyncClient) -> None:
    """[dash-D1] open item 6.1: `PATCH /api/kiosk-screens/{id}` changing only `display` records one
    `kiosk_screen.update` whose changes are exactly `{"display": [old, new]}` (both directions,
    read back through `GET /api/audit`); the same value again records nothing; a viewport report
    by the wall records nothing; no audit row of the screen carries its token or token hash."""
    admin = on
    await rt.features.apply({"audit": True})
    d = await _create(admin, "Tall")
    scr = await make_screen(admin, name="Audited wall")
    sid, token = scr["item"]["id"], scr["token"]
    r = await admin.patch(
        f"/api/kiosk-screens/{sid}", json={"dashboards": [{"dashboard_id": d["id"]}]}
    )
    assert r.status_code == 200, r.text

    async def updates() -> list[dict[str, Any]]:
        res = await admin.get("/api/audit", params={"action": "kiosk_screen.update"})
        assert res.status_code == 200, res.text
        return [i for i in res.json()["items"] if i.get("entity_id") == sid]

    n0 = len(await updates())
    r = await admin.patch(f"/api/kiosk-screens/{sid}", json={"display": "scroll"})
    assert r.status_code == 200 and r.json()["display"] == "scroll", r.text
    got = await updates()
    assert len(got) == n0 + 1
    newest = got[0]
    assert newest["entity_type"] == "kiosk_screen" and newest["entity_name"] == "Audited wall"
    assert newest["changes"] == {"display": ["fit", "scroll"]}

    # the same value again (alone, and next to an unchanged field): no change, no row
    for body in ({"display": "scroll"}, {"display": "scroll", "name": "Audited wall"}):
        r = await admin.patch(f"/api/kiosk-screens/{sid}", json=body)
        assert r.status_code == 200, r.text
    assert len(await updates()) == n0 + 1

    # back to fit, together with another field: both keys, old and new
    r = await admin.patch(f"/api/kiosk-screens/{sid}", json={"display": "fit", "refresh_s": 45})
    assert r.status_code == 200 and r.json()["display"] == "fit", r.text
    got = await updates()
    assert len(got) == n0 + 2
    assert got[0]["changes"]["display"] == ["scroll", "fit"]
    assert set(got[0]["changes"]) == {"display", "refresh_s"}

    # the wall reporting its size is not an admin change: no audit row
    await _view(app, token, viewport="1600x900")
    assert len(await updates()) == n0 + 2

    # nothing secret in any audit row of this screen (DB, all actions)
    rows = await _sql(
        rt,
        "SELECT action, changes::text AS c FROM audit_log "
        "WHERE entity_type = 'kiosk_screen' AND entity_id = $1",
        sid,
    )
    assert rows
    for row in rows:
        assert token not in row["c"], row["action"]
        assert kiosk.token_hash(token) not in row["c"], row["action"]
        assert "token_hash" not in row["c"], row["action"]


async def test_create_audit_carries_display_and_rotation(
    rt: Runtime, app: Any, on: httpx.AsyncClient
) -> None:
    """[dash-D1] `kiosk_screen.create` records `display` / `rotation_s` / `dashboards` (names) when
    they were sent; a screen created without them records exactly the keys it did before."""
    admin = on
    await rt.features.apply({"audit": True})
    d = await _create(admin, "Rotated")
    with_rot = await make_screen(
        admin,
        name="Created wall",
        dashboards=[{"dashboard_id": d["id"]}],
        rotation_s=45,
        display="scroll",
    )
    plain = await make_screen(admin, name="Plain wall")
    res = await admin.get("/api/audit", params={"action": "kiosk_screen.create"})
    assert res.status_code == 200, res.text
    by_id = {i["entity_id"]: i for i in res.json()["items"]}
    ch = by_id[with_rot["item"]["id"]]["changes"]
    assert ch["display"] == [None, "scroll"]
    assert ch["rotation_s"] == [None, 45]
    assert ch["dashboards"] == [None, ["Rotated"]]
    plain_keys = set(by_id[plain["item"]["id"]]["changes"])
    assert not {"display", "rotation_s", "dashboards"} & plain_keys
    for item in (by_id[with_rot["item"]["id"]], by_id[plain["item"]["id"]]):
        assert with_rot["token"] not in str(item) and "token_hash" not in str(item)


async def _hub_settled(hub: Any, timeout_s: float = 10.0) -> None:
    """Wait until the kiosk hub has no queued message and no pending debounce timer, observed on
    two consecutive checks 0.1 s apart."""
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout_s
    quiet = 0
    while quiet < 2:
        assert loop.time() < end, "kiosk hub did not settle"
        await asyncio.sleep(0.1)
        queue_empty = hub._queue is None or hub._queue.empty()
        idle = queue_empty and hub._pending is None and hub._screens_timer is None
        quiet = quiet + 1 if idle else 0


class _FakeWs:
    def __init__(self) -> None:
        self.sent: list[str] = []

    async def send_text(self, msg: str) -> None:
        self.sent.append(msg)


async def test_kiosk_refresh_on_dashboard_change_and_toggle(
    rt: Runtime, app: Any, on: httpx.AsyncClient
) -> None:
    admin = on
    hub = rt.kiosk
    d = await _create(admin, "Shown")
    other = await _create(admin, "Not shown")
    scr = await make_screen(admin, name="W")
    sid = scr["item"]["id"]
    r = await admin.patch(
        f"/api/kiosk-screens/{sid}", json={"dashboards": [{"dashboard_id": d["id"]}]}
    )
    assert r.status_code == 200
    ws = _FakeWs()
    old = hub.debounce_s
    hub.debounce_s = 0.05
    hub.add(sid, ws)
    try:
        # The PATCH above queued a `config.changed` that the hub's consumer task may handle only
        # after `hub.add` (a slow runner): wait until the hub is quiet (queue empty, no debounce
        # timer) twice in a row, so that refresh cannot land after the clear below.
        await _hub_settled(hub)
        ws.sent.clear()
        assert (await _put(admin, other, name="Other 2")).status_code == 200
        await asyncio.sleep(0.2)
        assert ws.sent == []  # not in the rotation
        assert (await _put(admin, d, name="Shown 2")).status_code == 200
        await asyncio.sleep(0.2)
        assert ws.sent == ['{"type": "kiosk.refresh"}']
        ws.sent.clear()
        await rt.features.apply({"dashboards": False})
        await asyncio.sleep(0.2)
        assert ws.sent == ['{"type": "kiosk.refresh"}']
    finally:
        hub.remove(sid, ws)
        hub.debounce_s = old
