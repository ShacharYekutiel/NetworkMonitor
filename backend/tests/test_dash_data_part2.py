"""[dash-D1] D1-B5: the batch data engine, part 2 (api.md § [dash-D1] Batch data): selector
`table` (columns, sort, keyset paging cursors, filter, address), `chart` (series and selector,
downsampling per range, the points cap), `top_n` (order, n, candidates), `data-preview` of an
unsaved definition (validated like PUT, never cached), the scoped / kiosk `builtin` block
payloads (exact keys, scope, kiosk principal: scope intersection, no addresses, no
configuration). The `GET /api/dashboard` golden is tests/test_dash_home_golden.py."""

from __future__ import annotations

import base64
import json
from typing import Any

import httpx
import pytest

from netmon.dashboards.data import engine
from netmon.dashboards.data.chart import RANGES_S, bucket_seconds
from netmon.dashboards.data.principal import Principal
from netmon.dashboards.store import load_limits
from netmon.runtime import Runtime
from tests.conftest import default_group_id, make_device, requires_db
from tests.test_dash_api import mounted  # noqa: F401 - fixture used by `on`
from tests.test_dash_api import on as _on_fixture  # noqa: F401 - the `on` fixture
from tests.test_dash_data import W, _inventory, _set, _sql

pytestmark = requires_db


@pytest.fixture
async def on(_on_fixture: httpx.AsyncClient) -> httpx.AsyncClient:  # noqa: F811
    return _on_fixture


@pytest.fixture(autouse=True)
def _fresh_cache(rt: Runtime) -> None:
    engine.cache_of(rt).clear()


async def _preview(c: httpx.AsyncClient, widgets: list[dict[str, Any]], **body: Any) -> Any:
    r = await c.post(
        "/api/dashboards/data-preview",
        json={"definition": {"schema": 1, "widgets": widgets}, **body},
    )
    assert r.status_code == 200, r.text
    return r.json()


def _tbl(sel: dict[str, Any], **options: Any) -> dict[str, Any]:
    return W("t", "table", {"selector": sel}, 0, **options)


# ------------------------------------------------------------------ table
async def _many_sensors(rt: Runtime, admin: httpx.AsyncClient, n: int) -> list[int]:
    gid = await default_group_id(admin)
    dev = await make_device(admin, name="bulk", host="192.0.2.10", group_id=gid)
    ids = []
    for i in range(n):
        rows = await _sql(
            rt,
            "INSERT INTO sensors (device_id, name, type, config, interval_s, status) "
            "VALUES ($1, $2, 'ping', '{}'::jsonb, 60, $3) RETURNING id",
            dev["id"],
            f"s-{i:02d}",
            "down" if i % 5 == 0 else "up",
        )
        sid = rows[0]["id"]
        ids.append(sid)
        await _sql(
            rt,
            "INSERT INTO sensor_channels (sensor_id, key, unit, last_value, status) "
            "VALUES ($1, 'latency_ms', 'ms', $2, 'up')",
            sid,
            float(i),
        )
    return ids


async def test_table_paging_sort_filter(rt: Runtime, app: Any, on: httpx.AsyncClient) -> None:
    admin = on
    ids = await _many_sensors(rt, admin, 60)
    cols = ["name", "status", "value", "address", "device"]
    sel = {"of": "sensors", "name_regex": "^s-"}
    widget = _tbl(sel, columns=cols, page_size=25, sort={"col": "name", "dir": "asc"})
    out = await _preview(admin, [widget])
    assert out["dashboard_id"] is None and out["revision"] is None
    t = out["widgets"]["t"]
    assert t["state"] == "ok" and t["truncated"] is False
    data = t["data"]
    assert data["columns"] == cols and data["total"] == 60 and data["page_size"] == 25
    assert [r["name"] for r in data["rows"]] == [f"s-{i:02d}" for i in range(25)]
    first = data["rows"][0]
    assert first == {
        "id": ids[0],
        "name": "s-00",
        "device_id": first["device_id"],
        "device_name": "bulk",
        "group_name": first["group_name"],
        "type": "ping",
        "status": "down",
        "value": {"channel": "latency_ms", "value": 0.0, "unit": "ms"},
        "since": None,
        "message": "",
        "address": "192.0.2.10",
    }
    assert data["prev_cursor"] is None and data["next_cursor"]
    assert t["deps"]["sensor_ids"] == ids[:25]  # the rows shown
    # page 2 (keyset): a row added before the cursor does not shift the page
    await _sql(rt, "UPDATE sensors SET name = 's-00a' WHERE id = $1", ids[30])
    p2 = (await _preview(admin, [widget], pages={"t": {"cursor": data["next_cursor"]}}))["widgets"]
    d2 = p2["t"]["data"]
    assert [r["name"] for r in d2["rows"]] == [f"s-{i:02d}" for i in range(25, 51) if i != 30]
    assert d2["prev_cursor"] and d2["next_cursor"]
    d3 = (await _preview(admin, [widget], pages={"t": {"cursor": d2["next_cursor"]}}))["widgets"]
    d3 = d3["t"]["data"]
    assert [r["name"] for r in d3["rows"]] == [f"s-{i:02d}" for i in range(51, 60)]
    assert d3["next_cursor"] is None
    back = await _preview(admin, [widget], pages={"t": {"cursor": d3["prev_cursor"]}})
    assert [r["name"] for r in back["widgets"]["t"]["data"]["rows"]] == [
        r["name"] for r in d2["rows"]
    ]
    # the page request's sort: status desc = problems first, then by id; value desc
    by_status = await _preview(
        admin, [widget], pages={"t": {"sort": {"col": "status", "dir": "desc"}}}
    )
    rows = by_status["widgets"]["t"]["data"]["rows"]
    assert [r["status"] for r in rows[:12]] == ["down"] * 12 and rows[12]["status"] == "up"
    by_value = await _preview(
        admin, [widget], pages={"t": {"sort": {"col": "value", "dir": "desc"}}}
    )
    assert by_value["widgets"]["t"]["data"]["rows"][0]["value"]["value"] == 59.0
    # a cursor of another sort is ignored (first page); a garbage cursor too
    for cursor in (data["next_cursor"], "not-a-cursor", base64.b64encode(b"[1]").decode()):
        o = await _preview(
            admin,
            [widget],
            pages={"t": {"cursor": cursor, "sort": {"col": "value", "dir": "desc"}}},
        )
        assert o["widgets"]["t"]["data"]["rows"][0]["value"]["value"] == 59.0
    doc = json.loads(base64.urlsafe_b64decode(data["next_cursor"]))
    assert set(doc) == {"d", "k", "s", "q"}  # sort key and id, nothing else
    # q filters on name / device / group (case-insensitive)
    q = await _preview(admin, [widget], pages={"t": {"q": "S-0"}})
    assert q["widgets"]["t"]["data"]["total"] == 11  # s-00 … s-09 and s-00a
    # the selector cap: the first N in the widget's order, truncated
    await _set(rt, "dashboards_max_selector_items", 10)
    capped = (await _preview(admin, [widget]))["widgets"]["t"]
    assert capped["truncated"] is True and capped["data"]["total"] == 60
    assert len(capped["data"]["rows"]) == 10 and capped["data"]["next_cursor"] is None


async def test_table_devices_groups_and_kiosk_address(
    rt: Runtime, app: Any, on: httpx.AsyncClient
) -> None:
    admin = on
    inv = await _inventory(admin, rt)
    out = await _preview(
        admin,
        [
            W(
                "dev",
                "table",
                {"selector": {"of": "devices", "scope": {"group_id": inv["core"]}}},
                0,
                columns=["name", "status", "address"],
            ),
            W("grp", "table", {"selector": {"of": "groups"}}, 2),
        ],
    )
    dev = out["widgets"]["dev"]
    assert [r["name"] for r in dev["data"]["rows"]] == ["sw-1", "sw-2"]  # status desc: down first
    assert dev["data"]["rows"][1]["address"] == "127.0.0.2"
    assert dev["deps"]["device_ids"] == [inv["d"][0]["id"], inv["d"][1]["id"]]
    assert dev["data"]["rows"][0]["value"] is None and dev["data"]["rows"][0]["type"] is None
    grp = out["widgets"]["grp"]["data"]["rows"]
    assert {r["name"] for r in grp} >= {"Core"} and all(r["address"] is None for r in grp)
    # a kiosk without show_addresses: address null, sorting by it falls back to the name
    limits = await _limits(rt)
    kiosk = Principal.for_kiosk(1, inv["core"], show_addresses=False)
    definition = {
        "widgets": [
            W(
                "dev",
                "table",
                {"selector": {"of": "devices"}},
                0,
                columns=["name", "address"],
                page_size=25,
                sort={"col": "address", "dir": "asc"},
            )
        ],
        "variables": [],
    }
    definition["widgets"][0]["bind"]["selector"].update(_sel_defaults())
    res = await engine.compute(
        rt,
        dashboard_id=None,
        revision=None,
        definition=definition,
        principal=kiosk,
        limits=limits,
        use_cache=False,
    )
    rows = res["widgets"]["dev"]["data"]["rows"]
    assert [r["name"] for r in rows] == ["sw-1", "sw-2"] and all(r["address"] is None for r in rows)
    assert res["widgets"]["dev"]["outside_scope"] == 1  # "edge" is outside the screen's scope


def _sel_defaults() -> dict[str, Any]:
    return {
        "scope": None,
        "sensor_types": [],
        "name_regex": None,
        "status": [],
        "channel": None,
        "template": None,
    }


async def _limits(rt: Runtime) -> dict[str, int]:
    async with rt.sessionmaker() as s:
        return await load_limits(s)


# ------------------------------------------------------------------ chart
def test_chart_bucket_per_range_respects_max_points() -> None:
    for rng, span in RANGES_S.items():
        for max_points in (100, 2000, 20000):
            b = bucket_seconds(span, max_points)
            assert span / b + 1 <= max_points, (rng, max_points)
    # the history endpoint's own buckets where they fit
    assert bucket_seconds(3600, 2000) == 60 and bucket_seconds(86400, 2000) == 300
    assert bucket_seconds(7 * 86400, 2000) == 1800 and bucket_seconds(30 * 86400, 2000) == 7200
    assert bucket_seconds(86400, 100) == 873  # widened: 24 h in <= 100 points


async def test_chart_series_selector_and_cap(rt: Runtime, app: Any, on: httpx.AsyncClient) -> None:
    admin = on
    inv = await _inventory(admin, rt)
    s1, s2, s3 = (s["id"] for s in inv["s"])
    # dense data on s2: one point per minute over the last 3 hours
    await _sql(
        rt,
        "INSERT INTO measurements (time, sensor_id, channel, value) "
        "SELECT now() - make_interval(mins => g), $1, 'latency_ms', g "
        "FROM generate_series(1, 180) g",
        s2,
    )
    await _sql(rt, "UPDATE sensor_channels SET last_value = 30 WHERE sensor_id = $1", s2)
    await _sql(rt, "UPDATE sensor_channels SET last_value = 5 WHERE sensor_id = $1", s3)
    series = {
        "series": [
            {"sensor_id": s1, "channel": "latency_ms"},
            {"sensor_id": s2, "channel": "latency_ms"},
        ]
    }
    out = await _preview(
        admin,
        [
            W("c1h", "chart", series, 0, range="1h"),
            W("c24", "chart", series, 2, range="24h"),
            W(
                "top",
                "chart",
                {"selector": {"of": "sensors", "channel": "latency_ms"}},
                4,
                top=2,
                range="6h",
            ),
            W(
                "asc",
                "chart",
                {"selector": {"of": "sensors", "channel": "latency_ms"}},
                6,
                top=1,
                order="asc",
            ),
            W("gone", "chart", {"series": [{"sensor_id": 999999, "channel": "x"}]}, 8),
            W("badch", "chart", {"series": [{"sensor_id": s1, "channel": "nope"}]}, 10),
        ],
    )
    w = out["widgets"]
    c1 = w["c1h"]["data"]
    assert c1["range"] == "1h" and c1["from"].endswith("Z") and c1["to"].endswith("Z")
    assert [s["sensor_id"] for s in c1["series"]] == [s1, s2]
    first = c1["series"][0]
    assert set(first) == {
        "sensor_id",
        "sensor_name",
        "device_name",
        "channel",
        "unit",
        "points",
        "downsampled",
    }
    assert first["sensor_name"] == "Ping 1" and first["device_name"] == "sw-1"
    assert first["unit"] == "ms" and [p[1] for p in first["points"]] == [10.0, 14.0, 12.0]
    assert first["downsampled"] is False  # one measurement per 60 s bucket
    assert 58 <= len(c1["series"][1]["points"]) <= 61
    c24 = w["c24"]["data"]["series"][1]
    assert c24["downsampled"] is True and len(c24["points"]) <= 37  # 5-min buckets over 3 h
    assert w["c24"]["deps"]["sensor_ids"] == [s1, s2]
    top = w["top"]["data"]["series"]
    assert [s["sensor_id"] for s in top] == [s2, s1]  # 30 > 12.5 > 5 (desc), top 2
    assert [s["sensor_id"] for s in w["asc"]["data"]["series"]] == [s3]
    assert w["gone"]["state"] == "not_found"
    assert (w["badch"]["state"], w["badch"]["reason"]) == ("misconfigured", "channel_not_found")
    # the points cap: at most dashboards_chart_max_points per series
    await _set(rt, "dashboards_chart_max_points", 100)
    capped = await _preview(admin, [W("c", "chart", series, 0, range="24h")])
    pts = capped["widgets"]["c"]["data"]["series"][1]["points"]
    assert 0 < len(pts) <= 100


# ------------------------------------------------------------------ top_n
async def test_top_n(rt: Runtime, app: Any, on: httpx.AsyncClient) -> None:
    admin = on
    ids = await _many_sensors(rt, admin, 12)
    await _sql(rt, "UPDATE sensor_channels SET last_value = NULL WHERE sensor_id = $1", ids[11])
    sel = {"selector": {"of": "sensors", "name_regex": "^s-", "channel": "latency_ms"}}
    out = await _preview(
        admin,
        [W("hi", "top_n", sel, 0, n=3), W("lo", "top_n", sel, 2, n=2, order="asc")],
    )
    hi = out["widgets"]["hi"]
    assert [r["sensor_name"] for r in hi["data"]["rows"]] == ["s-10", "s-09", "s-08"]
    assert hi["data"]["candidates"] == 11  # s-11 has no current value
    row = hi["data"]["rows"][0]
    assert row == {
        "sensor_id": ids[10],
        "sensor_name": "s-10",
        "device_id": row["device_id"],
        "device_name": "bulk",
        "value": 10.0,
        "unit": "ms",
        "status": "down",
    }
    assert hi["deps"]["sensor_ids"] == ids[8:11][::-1]
    assert [r["value"] for r in out["widgets"]["lo"]["data"]["rows"]] == [0.0, 1.0]


# ------------------------------------------------------------------ data-preview
async def test_data_preview_validates_and_is_never_cached(
    rt: Runtime, app: Any, on: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    admin = on
    calls = {"n": 0}

    async def counted(ctx: Any, w: dict[str, Any]) -> dict[str, Any]:
        calls["n"] += 1
        return engine.result("ok", data=None)

    engine.widget_fn("text")
    monkeypatch.setitem(engine.WIDGETS, "text", counted)
    for _ in range(2):
        out = await _preview(admin, [W("t", "text", None, 0)])
        assert out["widgets"]["t"]["state"] == "ok" and out["definition_changed"] is False
    assert calls["n"] == 2
    r = await admin.post(
        "/api/dashboards/data-preview",
        json={"definition": {"schema": 1, "widgets": [W("t", "text", None, 0, w=99)]}},
    )
    assert r.status_code == 422
    assert r.json()["error"]["details"][0]["loc"][:3] == ["body", "definition", "widgets"]
    r = await admin.post(
        "/api/dashboards/data-preview",
        json={"definition": {"schema": 1, "widgets": []}, "pages": {"zz": {}}},
    )
    assert r.status_code == 422 and r.json()["error"]["details"][0]["loc"] == [
        "body",
        "pages",
        "zz",
    ]
    await rt.features.apply({"dashboards": False})
    r = await admin.post("/api/dashboards/data-preview", json={"definition": {"schema": 1}})
    assert r.status_code == 409 and r.json()["error"]["code"] == "feature_disabled"


# ------------------------------------------------------------------ builtin blocks
def _block(wid: str, block: str, y: int, scope: int | None = None) -> dict[str, Any]:
    return W(
        wid,
        "builtin",
        {"builtin": {"block": block, "scope": {"group_id": scope} if scope else None}},
        y,
    )


SCOPED_KEYS = {
    "home_header": ["sensor_counts", "device_counts", "problem_sensors", "problem_count"],
    "status_counts": ["sensor_counts", "device_counts", "group_count"],
    "problems": [
        "problem_sensors",
        "problem_count",
        "severity_counts",
        "severity_counts_unacknowledged",
    ],
    "acknowledged": ["acknowledged_sensors", "acknowledged_count"],
    "unreachable": ["unreachable_devices"],
    "recent_events": ["recent_events"],
}


async def test_builtin_scoped_blocks(rt: Runtime, app: Any, on: httpx.AsyncClient) -> None:
    admin = on
    inv = await _inventory(admin, rt)
    core, root = inv["core"], inv["root"]
    s1, s2, s3 = (s["id"] for s in inv["s"])
    d1, d2, d3 = (d["id"] for d in inv["d"])
    for sid, dev, new in ((s1, d1, "down"), (s3, d3, "down")):
        await _sql(
            rt,
            "INSERT INTO events (kind, sensor_id, device_id, sensor_name, device_name, "
            "old_status, new_status, message) VALUES ('status_change', $1, $2, 'x', 'y', 'up', "
            "$3, 'm')",
            sid,
            dev,
            new,
        )
    widgets = [_block("status_counts", "status_counts", 0, core)]
    y = 2
    for block in ("problems", "acknowledged", "unreachable", "recent_events"):
        widgets.append(_block(block, block, y, core))
        y += 2
    widgets += [
        _block("root_problems", "problems", y, root),
        _block("tiles", "group_tiles", y + 2),
        _block("tiles_core", "group_tiles", y + 4, core),
        _block("map_core", "topology_map", y + 6, core),
        _block("unscoped", "problems", y + 8),
        _block("ghost", "problems", y + 10, 999999),
    ]
    w = (await _preview(admin, widgets))["widgets"]
    for wid in ("status_counts", "problems", "acknowledged", "unreachable", "recent_events"):
        assert w[wid]["state"] == "ok", (wid, w[wid])
        assert list(w[wid]["data"]) == SCOPED_KEYS[wid], wid
        assert w[wid]["deps"]["device_ids"] == [d1, d2]
    sc = w["status_counts"]["data"]
    assert sc["sensor_counts"]["total"] == 2 and sc["sensor_counts"]["down"] == 1
    assert sc["device_counts"]["total"] == 2 and sc["group_count"] == 1
    assert [p["id"] for p in w["problems"]["data"]["problem_sensors"]] == [s1]
    assert w["problems"]["data"]["severity_counts"] is None  # alert_severity OFF
    assert [p["id"] for p in w["acknowledged"]["data"]["acknowledged_sensors"]] == [s2]
    assert w["acknowledged"]["data"]["acknowledged_count"] == 1
    assert [e["sensor_id"] for e in w["recent_events"]["data"]["recent_events"]] == [s1]
    # the root scope covers everything: the same lists as GET /api/dashboard
    home = (await admin.get("/api/dashboard")).json()
    assert w["root_problems"]["data"]["problem_sensors"] == home["problem_sensors"]
    tiles = w["tiles"]["data"]["group_tiles"]
    assert [t["id"] for t in tiles] == [root]  # no scope: the top-level groups
    assert set(tiles[0]) == {"id", "name", "status", "counts"}
    assert [t["id"] for t in w["tiles_core"]["data"]["group_tiles"]] == [core]  # no subgroups
    nodes = w["map_core"]["data"]["map"]["nodes"]
    assert [n["id"] for n in nodes] == [d1, d2] and w["map_core"]["data"]["map"]["links"] == []
    assert w["unscoped"]["data"] == {"client_source": "dashboard"}
    assert w["ghost"]["state"] == "not_found"


async def test_builtin_kiosk_principal(rt: Runtime, app: Any, on: httpx.AsyncClient) -> None:
    admin = on
    inv = await _inventory(admin, rt)
    core, root = inv["core"], inv["root"]
    d1, d2 = inv["d"][0]["id"], inv["d"][1]["id"]
    s1 = inv["s"][0]["id"]
    await _sql(rt, "UPDATE sensors SET status = 'down' WHERE device_id = $1", d2)
    limits = await _limits(rt)
    blocks = [
        "home_header",
        "home_map",
        "quick_actions",
        "status_counts",
        "maintenance_banner",
        "ai_incidents",
        "problems",
        "acknowledged",
        "unreachable",
        "screens_nav",
        "recent_events",
        "group_tiles",
        "topology_map",
    ]
    widgets = [
        {**_block(b, b, i * 2), "bind": {"builtin": {"block": b, "scope": None}}}
        for i, b in enumerate(blocks)
    ]
    widgets.append(_block("outside", "problems", 40, root))
    definition = {"widgets": widgets, "variables": []}
    kiosk = Principal.for_kiosk(3, core, show_addresses=False)
    res = await engine.compute(
        rt,
        dashboard_id=None,
        revision=None,
        definition=definition,
        principal=kiosk,
        limits=limits,
        use_cache=False,
    )
    w = res["widgets"]
    for b in ("quick_actions", "screens_nav", "ai_incidents"):
        assert w[b]["state"] == "ok" and w[b]["data"] is None, b
    for b, keys in SCOPED_KEYS.items():
        assert list(w[b]["data"]) == keys, b
    assert list(w["maintenance_banner"]["data"]) == ["maintenance"]
    assert w["status_counts"]["data"]["device_counts"]["total"] == 2  # the screen's scope
    probs = w["problems"]["data"]["problem_sensors"]
    assert s1 in [p["id"] for p in probs] and all(p["config"] == {} for p in probs)
    assert all(p["device_id"] in (d1, d2) for p in probs)
    assert list(w["home_map"]["data"]) == ["overview_map"]
    om = w["home_map"]["data"]["overview_map"]
    assert om["scope"] == {"group_id": core, "name": "Core"}
    assert all(n["subtitle"] not in ("127.0.0.1", "127.0.0.2") for n in om["nodes"])
    assert {t["id"] for t in w["group_tiles"]["data"]["group_tiles"]} == {core}
    assert [n["id"] for n in w["topology_map"]["data"]["map"]["nodes"]] == [d1, d2]
    # a block scope outside the screen's scope: not_found
    assert w["outside"]["state"] == "not_found"
    # unreachable devices: the host hidden without show_addresses, shown with it
    await _sql(rt, "UPDATE sensors SET status = 'unreachable' WHERE device_id = $1", d2)
    for show, want in ((False, None), (True, "127.0.0.2")):
        res = await engine.compute(
            rt,
            dashboard_id=None,
            revision=None,
            definition={"widgets": [widgets[8]], "variables": []},
            principal=Principal.for_kiosk(3, core, show_addresses=show),
            limits=limits,
            use_cache=False,
        )
        rows = res["widgets"]["unreachable"]["data"]["unreachable_devices"]
        assert [(r["id"], r["host"]) for r in rows] == [(d2, want)]
