"""[dash-D1] D1-B4: the batch data engine, part 1 (api.md § [dash-D1] Batch data): payload shapes
of `value`, `gauge`, `status_grid`, `status_list`, `text`, `builtin` (session), `not_found` for
deleted targets, `misconfigured` reasons, variables (set, unset, invalid), selector truncation,
budget -> pending (slow widget injected), size cap -> too_large, cache hit / revision change /
variables change, request errors."""

from __future__ import annotations

import asyncio
from typing import Any

import asyncpg
import httpx
import pytest

from netmon.dashboards.data import engine
from netmon.runtime import Runtime
from netmon.services import settings as settings_svc
from tests.conftest import _plain, default_group_id, make_device, make_sensor, requires_db
from tests.test_dash_api import (
    _create,
    _put,
    mounted,  # noqa: F401 - fixture used by `on`
)
from tests.test_dash_api import on as _on_fixture  # noqa: F401 - the `on` fixture

pytestmark = requires_db


@pytest.fixture
async def on(_on_fixture: httpx.AsyncClient) -> httpx.AsyncClient:  # noqa: F811
    """The admin client with the feature ON (tests/test_dash_api.py `on`)."""
    return _on_fixture


def W(wid: str, wtype: str, bind: Any, y: int, **options: Any) -> dict[str, Any]:
    return {
        "id": wid,
        "type": wtype,
        "x": 0,
        "y": y,
        "w": 6,
        "h": 2,
        "bind": bind,
        "options": options,
    }


async def _sql(rt: Runtime, sql: str, *args: Any) -> Any:
    conn = await asyncpg.connect(_plain(rt.settings.database_url))
    try:
        return await conn.fetch(sql, *args)
    finally:
        await conn.close()


async def _set(rt: Runtime, key: str, value: Any) -> None:
    async with rt.sessionmaker() as s:
        await settings_svc.put(s, key, value)
        await s.commit()


async def _data(c: httpx.AsyncClient, did: int, **body: Any) -> dict[str, Any]:
    r = await c.post(f"/api/dashboards/{did}/data", json=body)
    assert r.status_code == 200, r.text
    return r.json()


@pytest.fixture(autouse=True)
def _fresh_cache(rt: Runtime) -> None:
    engine.cache_of(rt).clear()


async def _inventory(admin: httpx.AsyncClient, rt: Runtime) -> dict[str, Any]:
    gid = await default_group_id(admin)
    r = await admin.post("/api/groups", json={"name": "Core", "parent_id": gid})
    assert r.status_code == 201, r.text
    core = r.json()["id"]
    d1 = await make_device(admin, name="sw-1", group_id=core)
    d2 = await make_device(admin, name="sw-2", group_id=core, host="127.0.0.2")
    d3 = await make_device(admin, name="edge", group_id=gid, host="127.0.0.3")
    s1 = await make_sensor(admin, d1["id"], "ping", name="Ping 1")
    s2 = await make_sensor(admin, d2["id"], "ping", name="Ping 2")
    s3 = await make_sensor(admin, d3["id"], "ping", name="Ping 3")
    await _sql(
        rt,
        "UPDATE sensors SET status = 'down', status_message = 'timeout', "
        "last_status_change_at = now() - interval '2 hours' WHERE id = $1",
        s1["id"],
    )
    await _sql(
        rt,
        "UPDATE sensors SET status = 'warning', status_message = 'slow', "
        "last_status_change_at = now() - interval '1 hour', ack_at = now(), ack_by = 'admin' "
        "WHERE id = $1",
        s2["id"],
    )
    await _sql(rt, "UPDATE sensors SET status = 'up' WHERE id = $1", s3["id"])
    await _sql(
        rt,
        "UPDATE sensor_channels SET last_value = 12.5, status = 'up' WHERE sensor_id = $1 "
        "AND key = 'latency_ms'",
        s1["id"],
    )
    await _sql(
        rt,
        "UPDATE sensor_channels SET last_value = 40 WHERE sensor_id = $1 "
        "AND key = 'packet_loss_pct'",
        s1["id"],
    )
    for minutes, v in ((50, 10.0), (20, 14.0), (5, 12.0), (90, 99.0)):  # 90 min: outside 1 h
        await _sql(
            rt,
            "INSERT INTO measurements (time, sensor_id, channel, value) "
            "VALUES (now() - make_interval(mins => $1), $2, 'latency_ms', $3)",
            minutes,
            s1["id"],
            v,
        )
    return {"root": gid, "core": core, "d": [d1, d2, d3], "s": [s1, s2, s3]}


# ------------------------------------------------------------------ value / gauge
async def test_value_and_gauge(rt: Runtime, app: Any, on: httpx.AsyncClient) -> None:
    admin = on
    inv = await _inventory(admin, rt)
    s1, s2 = inv["s"][0]["id"], inv["s"][1]["id"]
    d = await _create(
        admin,
        "Values",
        definition={
            "schema": 1,
            "widgets": [
                W("v", "value", {"sensor": {"sensor_id": s1}}, 0, decimals=1),
                W("nospark", "value", {"sensor": {"sensor_id": s1}}, 2, sparkline=False),
                W("loss", "gauge", {"sensor": {"sensor_id": s1, "channel": "packet_loss_pct"}}, 4),
                W("lat", "gauge", {"sensor": {"sensor_id": s1}}, 6),
                W("nochan", "value", {"sensor": {"sensor_id": s1, "channel": "nope"}}, 8),
                W("gone", "value", {"sensor": {"sensor_id": 999999}}, 10),
                W("unresolved", "gauge", {"sensor": {"sensor_id": 0}}, 12),
                W("nomax", "gauge", {"sensor": {"sensor_id": s2}}, 14),
            ],
        },
    )
    await _sql(
        rt,
        "UPDATE sensor_channels SET warning_max = NULL, down_max = NULL, unit = 'ms' "
        "WHERE sensor_id = $1",
        s2,
    )
    out = await _data(admin, d["id"])
    assert out["dashboard_id"] == d["id"] and out["revision"] == 1
    assert out["definition_changed"] is False and out["pending"] == []
    assert out["retry_after_ms"] is None and out["variables"] == {}
    w = out["widgets"]
    assert list(w) == ["v", "nospark", "loss", "lat", "nochan", "gone", "unresolved", "nomax"]
    v = w["v"]
    assert v["state"] == "ok" and v["reason"] is None and v["truncated"] is False
    assert v["deps"] == {"sensor_ids": [s1], "device_ids": [], "binding_ids": []}
    assert v["data"]["sensor"] == {
        "id": s1,
        "name": "Ping 1",
        "type": "ping",
        "device_id": inv["d"][0]["id"],
        "device_name": "sw-1",
        "status": "down",
        "status_message": "timeout",
        "acknowledged": False,
        "in_maintenance": False,
    }
    assert v["data"]["channel"] == {
        "key": "latency_ms",
        "name": "latency_ms",
        "unit": "ms",
        "value": 12.5,
        "status": "up",
        "warning_min": None,
        "warning_max": 100.0,
        "down_min": None,
        "down_max": 500.0,
    }
    spark = v["data"]["sparkline"]
    assert [p[1] for p in spark] == [10.0, 14.0, 12.0]  # last hour only, oldest first
    assert all(isinstance(p[0], str) and p[0].endswith("Z") for p in spark)
    assert w["nospark"]["data"]["sparkline"] is None
    loss = w["loss"]["data"]
    assert (loss["min"], loss["max"]) == (0.0, 100.0)  # a % channel
    assert loss["bands"] == [
        {"from": 10.0, "to": 50.0, "status": "warning"},
        {"from": 50.0, "to": 100.0, "status": "down"},
    ]
    assert "sparkline" not in loss
    lat = w["lat"]["data"]
    assert (lat["min"], lat["max"]) == (0.0, 500.0)  # the highest maximum threshold
    assert lat["bands"] == [{"from": 100.0, "to": 500.0, "status": "warning"}]
    assert w["nochan"]["state"] == "misconfigured"
    assert w["nochan"]["reason"] == "channel_not_found" and w["nochan"]["data"] is None
    assert w["gone"]["state"] == "not_found" and w["unresolved"]["state"] == "not_found"
    assert w["nomax"]["state"] == "misconfigured" and w["nomax"]["reason"] == "gauge_needs_max"
    assert out["subscribe"] == {"sensor_ids": [s1, s2], "device_ids": [], "binding_ids": []}
    # deleting the sensor turns the widgets into not_found (never an error for the call; the
    # cached results live dashboards_cache_s seconds)
    r = await admin.delete(f"/api/sensors/{s1}")
    assert r.status_code == 204, r.text
    engine.cache_of(rt).clear()
    out = await _data(admin, d["id"], revision=1, widgets=["v", "loss"])
    assert {k: x["state"] for k, x in out["widgets"].items()} == {
        "v": "not_found",
        "loss": "not_found",
    }


def test_gauge_scale_and_bands_units() -> None:
    from netmon.dashboards.data.gauge import bands, scale

    ch = {"unit": "V", "down_min": 10.0, "warning_min": 11.0, "warning_max": 13.0, "down_max": 14.0}
    assert scale({"min": None, "max": None}, ch) == (0.0, 14.0)
    assert scale({"min": 5, "max": 20}, ch) == (5.0, 20.0)
    assert scale({"min": 50, "max": None}, ch) is None  # min above the derived max
    assert bands(5.0, 20.0, ch) == [
        {"from": 5.0, "to": 10.0, "status": "down"},
        {"from": 10.0, "to": 11.0, "status": "warning"},
        {"from": 13.0, "to": 14.0, "status": "warning"},
        {"from": 14.0, "to": 20.0, "status": "down"},
    ]
    none = {
        "unit": "%",
        "down_min": None,
        "warning_min": None,
        "warning_max": None,
        "down_max": None,
    }
    assert scale({"min": None, "max": None}, none) == (0.0, 100.0)
    assert bands(0.0, 100.0, none) == []


# ------------------------------------------------------------------ selectors
async def test_status_grid_and_list(rt: Runtime, app: Any, on: httpx.AsyncClient) -> None:
    admin = on
    inv = await _inventory(admin, rt)
    core = inv["core"]
    s1, s2, s3 = (s["id"] for s in inv["s"])
    d1, d2, d3 = (d["id"] for d in inv["d"])
    d = await _create(
        admin,
        "Grid",
        definition={
            "schema": 1,
            "widgets": [
                W(
                    "devs",
                    "status_grid",
                    {"selector": {"of": "devices", "scope": {"group_id": core}}},
                    0,
                ),
                W(
                    "sens",
                    "status_grid",
                    {"selector": {"of": "sensors", "name_regex": "^ping [12]$"}},
                    2,
                    group_by="device",
                    show_counts=False,
                ),
                W("grps", "status_grid", {"selector": {"of": "groups"}}, 4, group_by="group"),
                W("probs", "status_list", {"selector": {"of": "sensors"}}, 6),
                W(
                    "noack",
                    "status_list",
                    {"selector": {"of": "sensors", "status": ["down", "warning"]}},
                    8,
                    include_acknowledged=False,
                ),
                W(
                    "byname",
                    "status_list",
                    {"selector": {"of": "devices"}},
                    10,
                    sort="name",
                    limit=2,
                ),
                W(
                    "ghost",
                    "status_list",
                    {"selector": {"of": "devices", "scope": {"group_id": 999999}}},
                    12,
                ),
                W(
                    "types",
                    "status_grid",
                    {"selector": {"of": "sensors", "sensor_types": ["http"]}},
                    14,
                ),
            ],
        },
    )
    w = (await _data(admin, d["id"]))["widgets"]
    devs = w["devs"]
    assert devs["state"] == "ok" and devs["truncated"] is False and devs["outside_scope"] == 0
    assert devs["deps"]["device_ids"] == [d1, d2] and devs["deps"]["sensor_ids"] == []
    assert devs["data"]["of"] == "devices" and devs["data"]["groups"] is None
    assert devs["data"]["total"] == 2 and devs["data"]["shown"] == 2
    first = devs["data"]["items"][0]
    assert first["id"] == d1 and first["name"] == "sw-1" and first["group_name"] == "Core"
    assert first["counts"]["down"] == 1 and first["counts"]["total"] == 1
    sens = w["sens"]["data"]
    assert [i["id"] for i in sens["items"]] == [s1, s2]
    assert all(i["counts"] is None for i in sens["items"])
    assert sens["groups"] == [
        {"key": f"d{d1}", "name": "sw-1", "item_ids": [s1]},
        {"key": f"d{d2}", "name": "sw-2", "item_ids": [s2]},
    ]
    assert w["sens"]["deps"]["sensor_ids"] == [s1, s2]
    assert [i["acknowledged"] for i in sens["items"]] == [False, True]
    grps = w["grps"]["data"]
    assert {i["name"] for i in grps["items"]} >= {"Core"}
    assert w["grps"]["deps"] == {"sensor_ids": [], "device_ids": [], "binding_ids": []}
    probs = w["probs"]["data"]
    assert [r["id"] for r in probs["rows"]] == [s1, s2, s3]  # down, warning, up
    assert probs["rows"][0]["message"] == "timeout" and probs["rows"][0]["since"].endswith("Z")
    assert probs["rows"][0]["device_name"] == "sw-1" and probs["total"] == 3
    assert [r["id"] for r in w["noack"]["data"]["rows"]] == [s1]
    byname = w["byname"]["data"]
    assert [r["name"] for r in byname["rows"]] == ["edge", "sw-1"] and byname["total"] == 3
    assert byname["rows"][0]["message"] is None and byname["rows"][0]["since"] is None
    assert w["ghost"]["state"] == "not_found"
    assert w["types"]["state"] == "ok" and w["types"]["data"]["items"] == []


async def test_status_list_problems_only(rt: Runtime, app: Any, on: httpx.AsyncClient) -> None:
    """[dash-D1] owner decision 2026-12-03: `show: "problems"` lists only down / unreachable /
    warning items; every list carries `problems` (the count for its title); `show` absent = all
    (definitions stored before the key keep showing every item); every candidate is a dependency
    (a sensor that turns into a problem refetches the list)."""
    admin = on
    inv = await _inventory(admin, rt)
    s1, s2, s3 = (s["id"] for s in inv["s"])
    d1, d2, d3 = (d["id"] for d in inv["d"])
    sel = {"selector": {"of": "sensors"}}
    d = await _create(
        admin,
        "Problems",
        definition={
            "schema": 1,
            "widgets": [
                W("pr", "status_list", sel, 0, show="problems"),
                W("legacy", "status_list", sel, 2),
                W("pr1", "status_list", sel, 4, show="problems", limit=1),
                W("noack", "status_list", sel, 6, show="problems", include_acknowledged=False),
                W(
                    "calm",
                    "status_list",
                    {"selector": {"of": "sensors", "name_regex": "^ping 3$"}},
                    8,
                    show="problems",
                ),
                W("devs", "status_list", {"selector": {"of": "devices"}}, 10, show="problems"),
            ],
        },
    )
    got = await admin.get(f"/api/dashboards/{d['id']}")
    opts = {w["id"]: w["options"]["show"] for w in got.json()["definition"]["widgets"]}
    assert opts == {
        "pr": "problems",
        "legacy": "all",
        "pr1": "problems",
        "noack": "problems",
        "calm": "problems",
        "devs": "problems",
    }
    w = (await _data(admin, d["id"]))["widgets"]
    pr = w["pr"]["data"]
    assert [r["id"] for r in pr["rows"]] == [s1, s2] and pr["total"] == 2 and pr["problems"] == 2
    assert sorted(w["pr"]["deps"]["sensor_ids"]) == sorted([s1, s2, s3])  # every candidate
    legacy = w["legacy"]["data"]
    assert [r["id"] for r in legacy["rows"]] == [s1, s2, s3] and legacy["problems"] == 2
    pr1 = w["pr1"]["data"]
    assert [r["id"] for r in pr1["rows"]] == [s1] and pr1["total"] == 2 and pr1["problems"] == 2
    noack = w["noack"]["data"]  # the acknowledged warning is left out, and not counted
    assert [r["id"] for r in noack["rows"]] == [s1] and noack["problems"] == 1
    calm = w["calm"]
    assert calm["state"] == "ok" and calm["data"]["rows"] == [] and calm["data"]["problems"] == 0
    assert calm["data"]["total"] == 0 and calm["deps"]["sensor_ids"] == [s3]
    devs = w["devs"]["data"]
    assert devs["rows"]
    assert {r["status"] for r in devs["rows"]} <= {"down", "unreachable", "warning"}
    assert d3 not in [r["id"] for r in devs["rows"]]  # edge: only an up sensor
    assert devs["problems"] == devs["total"] == len(devs["rows"])
    assert sorted(w["devs"]["deps"]["device_ids"]) == sorted([d1, d2, d3])


async def test_selector_truncation(rt: Runtime, app: Any, on: httpx.AsyncClient) -> None:
    admin = on
    gid = await default_group_id(admin)
    for i in range(12):
        await _sql(
            rt,
            "INSERT INTO devices (group_id, name, host) VALUES ($1, $2, '127.0.0.1')",
            gid,
            f"bulk-{i:02d}",
        )
    await _set(rt, "dashboards_max_selector_items", 10)
    d = await _create(
        admin,
        "Many",
        definition={
            "schema": 1,
            "widgets": [
                W("g", "status_grid", {"selector": {"of": "devices"}}, 0),
                W("l", "status_list", {"selector": {"of": "devices"}}, 2, sort="name", limit=200),
            ],
        },
    )
    w = (await _data(admin, d["id"]))["widgets"]
    assert w["g"]["truncated"] is True
    assert w["g"]["data"]["total"] == 12 and w["g"]["data"]["shown"] == 10
    assert w["g"]["data"]["items"][-1]["name"] == "bulk-09"
    assert w["l"]["truncated"] is True and len(w["l"]["data"]["rows"]) == 10
    assert w["l"]["data"]["total"] == 12


# ------------------------------------------------------------------ variables, text, builtin
async def test_variables(rt: Runtime, app: Any, on: httpx.AsyncClient) -> None:
    admin = on
    inv = await _inventory(admin, rt)
    d1 = inv["d"][0]["id"]
    d = await _create(
        admin,
        "Vars",
        definition={
            "schema": 1,
            "variables": [
                {"key": "dev", "type": "device", "label": "Device"},
                {"key": "grp", "type": "group", "label": "Group", "default": inv["core"]},
                {"key": "imp", "type": "device", "label": "Imported", "default": 0},
            ],
            "widgets": [
                W(
                    "bydev",
                    "status_list",
                    {"selector": {"of": "sensors", "scope": {"var": "dev"}}},
                    0,
                ),
                W(
                    "bygrp",
                    "status_grid",
                    {"selector": {"of": "devices", "scope": {"var": "grp"}}},
                    2,
                ),
                W("t", "text", None, 4, markdown="**hi**"),
                W("b", "builtin", {"builtin": {"block": "problems"}}, 6),
                W("tiles", "builtin", {"builtin": {"block": "group_tiles"}}, 8),
                W(
                    "byimp",
                    "status_grid",
                    {"selector": {"of": "sensors", "scope": {"var": "imp"}}},
                    10,
                ),
            ],
        },
    )
    out = await _data(admin, d["id"])
    assert out["variables"] == {
        "dev": {"id": None, "name": None, "exists": False},
        "grp": {"id": inv["core"], "name": "Core", "exists": True},
        "imp": {"id": None, "name": None, "exists": False},  # default 0 = unresolved = unset
    }
    w = out["widgets"]
    assert w["byimp"]["state"] == "misconfigured" and w["byimp"]["reason"] == "variable_unset"
    # group_tiles always carries its own payload (never client_source)
    assert w["tiles"]["state"] == "ok" and list(w["tiles"]["data"]) == ["group_tiles"]
    assert w["bydev"]["state"] == "misconfigured" and w["bydev"]["reason"] == "variable_unset"
    assert w["bydev"]["reason_detail"] == "dev"
    assert [i["name"] for i in w["bygrp"]["data"]["items"]] == ["sw-1", "sw-2"]
    assert w["t"] == {
        "state": "ok",
        "reason": None,
        "reason_detail": None,
        "data": None,
        "deps": {"sensor_ids": [], "device_ids": [], "binding_ids": []},
        "truncated": False,
        "outside_scope": 0,
    }
    assert w["b"]["state"] == "ok" and w["b"]["data"] == {"client_source": "dashboard"}
    # set: the viewer's values; invalid ids -> not_found
    out = await _data(admin, d["id"], variables={"dev": d1, "grp": 999999})
    assert out["variables"]["dev"] == {"id": d1, "name": "sw-1", "exists": True}
    assert out["variables"]["grp"] == {"id": 999999, "name": None, "exists": False}
    assert [r["name"] for r in out["widgets"]["bydev"]["data"]["rows"]] == ["Ping 1"]
    assert out["widgets"]["bygrp"]["state"] == "not_found"
    # request shape errors
    r = await admin.post(f"/api/dashboards/{d['id']}/data", json={"variables": {"dev": "1"}})
    assert r.status_code == 422
    r = await admin.post(f"/api/dashboards/{d['id']}/data", json={"pages": {"zz": {}}})
    assert r.status_code == 422
    assert r.json()["error"]["details"][0]["loc"] == ["body", "pages", "zz"]
    r = await admin.post("/api/dashboards/999999/data", json={})
    assert r.status_code == 404


# ------------------------------------------------------------------ budget, size, cache
async def test_budget_pending_then_cached(
    rt: Runtime,
    app: Any,
    on: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    admin = on
    calls = {"n": 0}

    async def slow(ctx: Any, w: dict[str, Any]) -> dict[str, Any]:
        calls["n"] += 1
        await asyncio.sleep(0.8)
        return engine.result("ok", data={"slow": True})

    engine.widget_fn("text")
    monkeypatch.setitem(engine.WIDGETS, "status_grid", slow)
    await _set(rt, "dashboards_data_budget_ms", 500)
    for cache_s in (5, 0):
        engine.cache_of(rt).clear()
        calls["n"] = 0
        await _set(rt, "dashboards_cache_s", cache_s)
        d = await _create(
            admin,
            f"Slow {cache_s}",
            definition={
                "schema": 1,
                "widgets": [
                    W("fast", "text", None, 0),
                    W("slow", "status_grid", {"selector": {"of": "devices"}}, 2),
                ],
            },
        )
        out = await _data(admin, d["id"])
        assert out["pending"] == ["slow"] and out["retry_after_ms"] == 500
        assert out["widgets"]["slow"]["state"] == "pending"
        assert out["widgets"]["slow"]["reason"] == "budget"
        assert out["widgets"]["fast"]["state"] == "ok"
        # it keeps computing and lands in the cache (an orphan with the cache off)
        await asyncio.sleep(0.9)
        out = await _data(admin, d["id"], widgets=out["pending"])
        assert list(out["widgets"]) == ["slow"] and out["pending"] == []
        assert out["widgets"]["slow"]["state"] == "ok", (cache_s, out)
        assert out["widgets"]["slow"]["data"] == {"slow": True}
        assert calls["n"] == 1, cache_s
        # a second call while it still runs joins the same computation
        engine.cache_of(rt).clear()
        first = await _data(admin, d["id"], widgets=["slow"])
        assert first["pending"] == ["slow"]
        second = await _data(admin, d["id"], widgets=["slow"])
        assert second["widgets"]["slow"]["state"] == "ok"
        assert calls["n"] == 2, cache_s


async def test_cache_hit_revision_and_variables(
    rt: Runtime,
    app: Any,
    on: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    admin = on
    calls: list[Any] = []

    async def counted(ctx: Any, w: dict[str, Any]) -> dict[str, Any]:
        calls.append({k: v["id"] for k, v in ctx.variables.items()})
        return engine.result("ok", data={"n": len(calls)})

    engine.widget_fn("text")
    monkeypatch.setitem(engine.WIDGETS, "text", counted)
    gid = await default_group_id(admin)
    d = await _create(
        admin,
        "Cached",
        definition={
            "schema": 1,
            "variables": [{"key": "g", "type": "group", "label": "G"}],
            "widgets": [W("t", "text", None, 0)],
        },
    )
    a = await _data(admin, d["id"])
    b = await _data(admin, d["id"])
    assert a["widgets"]["t"]["data"] == b["widgets"]["t"]["data"] == {"n": 1}
    c = await _data(admin, d["id"], variables={"g": gid})  # other variables: computed
    assert c["widgets"]["t"]["data"] == {"n": 2} and calls[-1] == {"g": gid}
    d2 = (await _put(admin, d, name="Cached 2")).json()  # new revision: computed
    e = await _data(admin, d["id"], revision=1)
    assert e["widgets"]["t"]["data"] == {"n": 3}
    assert e["definition_changed"] is True and e["revision"] == d2["revision"]
    await _set(rt, "dashboards_cache_s", 0)  # cache off: every call computes
    await _data(admin, d["id"])
    await _data(admin, d["id"])
    assert len(calls) == 5


async def test_size_cap(
    rt: Runtime,
    app: Any,
    on: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    admin = on

    async def big(ctx: Any, w: dict[str, Any]) -> dict[str, Any]:
        return engine.result("ok", data={"blob": "x" * 200_000}, sensor_ids=[7])

    engine.widget_fn("text")
    monkeypatch.setitem(engine.WIDGETS, "status_grid", big)
    await _set(rt, "dashboards_data_max_bytes", 262_144)
    d = await _create(
        admin,
        "Big",
        definition={
            "schema": 1,
            "widgets": [
                W("a", "status_grid", {"selector": {"of": "devices"}}, 0),
                W("b", "status_grid", {"selector": {"of": "groups"}}, 2),
                W("t", "text", None, 4),
            ],
        },
    )
    out = await _data(admin, d["id"])
    states = {k: (v["state"], v["reason"]) for k, v in out["widgets"].items()}
    assert sorted(states.values()) == [("error", "too_large"), ("ok", None), ("ok", None)]
    too_large = next(v for v in out["widgets"].values() if v["reason"] == "too_large")
    assert too_large["data"] is None and too_large["deps"]["sensor_ids"] == [7]
    assert out["subscribe"]["sensor_ids"] == [7]


async def test_one_failing_widget_does_not_fail_the_call(
    rt: Runtime,
    app: Any,
    on: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    admin = on

    async def boom(ctx: Any, w: dict[str, Any]) -> dict[str, Any]:
        raise RuntimeError("boom")

    engine.widget_fn("text")
    monkeypatch.setitem(engine.WIDGETS, "status_list", boom)
    d = await _create(
        admin,
        "Boom",
        definition={
            "schema": 1,
            "widgets": [
                W("x", "status_list", {"selector": {"of": "devices"}}, 0),
                W("t", "text", None, 2),
            ],
        },
    )
    w = (await _data(admin, d["id"]))["widgets"]
    assert (w["x"]["state"], w["x"]["reason"]) == ("error", "internal")
    assert w["t"]["state"] == "ok"


async def test_data_route_follows_visibility(rt: Runtime, app: Any, on: httpx.AsyncClient) -> None:
    admin = on
    r = await admin.post(
        "/api/users", json={"username": "vera", "password": "pw-vera-secret", "role": "viewer"}
    )
    assert r.status_code == 201
    v = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver")
    try:
        await v.post("/api/auth/login", json={"username": "vera", "password": "pw-vera-secret"})
        mine = await _create(
            admin, "Private", definition={"schema": 1, "widgets": [W("t", "text", None, 0)]}
        )
        assert (await v.post(f"/api/dashboards/{mine['id']}/data", json={})).status_code == 404
        await admin.patch(f"/api/dashboards/{mine['id']}", json={"shared_all": True})
        out = (await v.post(f"/api/dashboards/{mine['id']}/data", json={})).json()
        assert out["widgets"]["t"]["state"] == "ok"
        await rt.features.apply({"dashboards": False})
        r = await v.post(f"/api/dashboards/{mine['id']}/data", json={})
        assert r.status_code == 409 and r.json()["error"]["code"] == "feature_disabled"
    finally:
        await v.aclose()


def test_principal_cache_class_and_kiosk_scope() -> None:
    from netmon.dashboards.data.principal import Principal
    from netmon.services.status import Inventory

    inv = Inventory()
    inv.groups = {
        1: {"parent_id": None, "name": "root"},
        2: {"parent_id": 1, "name": "a"},
        3: {"parent_id": None, "name": "b"},
    }
    inv.devices = {
        10: {"group_id": 2, "name": "d", "host": "10.0.0.1"},
        11: {"group_id": 3, "name": "e", "host": "h"},
    }
    inv.sensors = {100: {"device_id": 10}, 101: {"device_id": 11}}
    inv.compute = lambda: None  # type: ignore[method-assign]
    for g, p in ((1, None), (2, 1), (3, None)):
        inv.children.setdefault(p, []).append(g)
    user = Principal("user", user_id=1, is_admin=False)
    assert user.cache_class == "viewer" and Principal("user", 1, True).cache_class == "admin"
    assert user.allowed_groups(inv) is None and user.sees_sensor(inv, 101)
    assert user.address("10.0.0.1") == "10.0.0.1"
    k = Principal.for_kiosk(5, 1, show_addresses=False)
    assert k.cache_class == "kiosk:5:1:0" and k.is_kiosk
    assert k.allowed_groups(inv) == {1, 2}
    assert k.sees_sensor(inv, 100) and not k.sees_sensor(inv, 101) and not k.sees_sensor(inv, 9)
    assert k.sees_group(inv, 2) and not k.sees_group(inv, 3) and not k.sees_device(inv, 11)
    assert k.address("10.0.0.1") is None
    assert Principal.for_kiosk(6, 99, True).allowed_groups(inv) == set()
    assert Principal.for_kiosk(7, None, True).allowed_groups(inv) is None
