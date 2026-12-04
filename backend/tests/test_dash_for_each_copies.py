"""[infra-S3] S3-14 D1 widgets over every copy of a `for_each` sensor (api.md § [infra-S3] "D1
binding `template_sensor` over all copies"): status_grid / status_list / table / chart rows are
each widget's existing row type plus `item_id`; `value` + `aggregate` (sum / max / min /
count_not_up, worst copy status, `items_without_value`); `copy_order` item / status; zero
copies → `ok` with `data.empty_reason: "no_items"`; `device_of` and the principal's scope keep
other devices' copies out of every item, count and aggregate; detached sensors are not copies;
the list cap (`truncated` + `total`); a fixed statement count however many copies."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from sqlalchemy import event, text

from tests.conftest import default_group_id, make_device, requires_db

pytestmark = requires_db

TPL = "windows_app_generic"


def _log(i: str, log: str) -> dict[str, Any]:
    return {"id": i, "log": log, "sources": [], "event_ids": [], "types": ["error"]}


def _path(i: str) -> dict[str, Any]:
    return {"id": i, "path": f"/{i}", "scheme": "http"}


@pytest.fixture
async def servers(rt: Any, admin: httpx.AsyncClient) -> AsyncIterator[httpx.AsyncClient]:
    from netmon.dashboards.data import engine

    rt.features.values["infra_servers"] = True
    rt.features.values["dashboards"] = True
    engine.cache_of(rt).clear()
    try:
        yield admin
    finally:
        rt.features.values.pop("infra_servers", None)
        rt.features.values.pop("dashboards", None)


def W(wid: str, wtype: str, y: int, bind: dict[str, Any], **options: Any) -> dict[str, Any]:
    return {"id": wid, "type": wtype, "x": 0, "y": y, "w": 6, "h": 2, "bind": bind,
            "options": options}  # fmt: skip


def TS(scope: dict[str, Any], *, template: str = TPL, sensor: str = "eventlog",
       channel: str | None = "errors") -> dict[str, Any]:  # fmt: skip
    return {"template_sensor": {"template": template, "sensor": sensor, "channel": channel,
                                "scope": scope}}  # fmt: skip


def _doc(widgets: list[dict[str, Any]], var: bool = True) -> dict[str, Any]:
    variables = (
        [{"key": "app", "type": "binding", "label": "App", "filter": {"template": TPL}}]
        if var
        else []
    )
    return {"schema": 1, "variables": variables, "widgets": widgets}


async def _bind(admin: httpx.AsyncClient, dev: int, tid: str, params: dict[str, Any]) -> int:
    r = await admin.post(f"/api/devices/{dev}/bindings", json={"template_id": tid,
                                                               "params": params})  # fmt: skip
    assert r.status_code == 201, r.text
    return int(r.json()["id"])


async def _preview(
    admin: httpx.AsyncClient, doc: dict[str, Any], app: int | None = None, **body: Any
) -> dict[str, Any]:
    r = await admin.post(
        "/api/dashboards/data-preview",
        json={"definition": doc, "variables": {"app": app} if app else {}, **body},
    )
    assert r.status_code == 200, r.text
    return r.json()["widgets"]  # type: ignore[no-any-return]


async def _copies(rt: Any, bid: int) -> dict[str, int]:
    async with rt.sessionmaker() as s:
        rows = await s.execute(
            text("SELECT id, config->'item'->>'id' AS item FROM sensors "
                 "WHERE config->>'binding_id' = :b AND config ? 'item'"),
            {"b": str(bid)},
        )  # fmt: skip
        return {r.item: r.id for r in rows}


async def _state(rt: Any, sid: int, status: str, errors: float | None) -> None:
    async with rt.sessionmaker() as s:
        await s.execute(
            text("UPDATE sensors SET status = :st, enabled = true WHERE id = :i"),
            {"st": status, "i": sid},
        )
        await s.execute(
            text("UPDATE sensor_channels SET last_value = :v "
                 "WHERE sensor_id = :i AND key = 'errors'"),
            {"v": errors, "i": sid},
        )  # fmt: skip
        await s.commit()


async def test_copies_widgets_order_and_aggregates(rt: Any, servers: httpx.AsyncClient) -> None:
    admin = servers
    d = await make_device(admin, name="app-a", host="192.0.2.80", infra_kind="server")
    logs = [_log("system", "System"), _log("application", "Application"), _log("setup", "Setup")]
    bid = await _bind(admin, d["id"], TPL, {"event_logs": logs})
    c = await _copies(rt, bid)
    await _state(rt, c["system"], "up", 2)
    await _state(rt, c["application"], "warning", 3)
    await _state(rt, c["setup"], "down", None)
    s = {"var": "app"}
    doc = _doc([
        W("grid", "status_grid", 0, TS(s)),
        W("list", "status_list", 2, TS(s), copy_order="status"),
        W("tbl", "table", 4, TS(s)),
        W("chart", "chart", 6, TS(s), top=2),
        W("sum", "value", 8, TS(s), aggregate="sum"),
        W("max", "value", 10, TS(s), aggregate="max"),
        W("min", "value", 12, TS(s), aggregate="min"),
        W("bad", "value", 14, TS(s), aggregate="count_not_up"),
    ])  # fmt: skip
    out = await _preview(admin, doc, bid)
    order = ["system", "application", "setup"]  # the binding's list order
    grid = out["grid"]
    assert grid["state"] == "ok", grid
    assert [i["item_id"] for i in grid["data"]["items"]] == order
    assert [i["id"] for i in grid["data"]["items"]] == [c[k] for k in order]
    assert "System" in grid["data"]["items"][0]["name"]  # the copy's own name
    assert (grid["data"]["total"], grid["data"]["shown"]) == (3, 3)
    assert "empty_reason" not in grid["data"]
    assert sorted(grid["deps"]["sensor_ids"]) == sorted(c.values())
    assert grid["deps"]["binding_ids"] == [bid]
    lst = out["list"]["data"]
    assert [r["item_id"] for r in lst["rows"]] == ["setup", "application", "system"]  # worst first
    assert lst["problems"] == 2 and {"message", "since"} <= set(lst["rows"][0])
    tbl = out["tbl"]["data"]
    assert tbl["columns"] == ["name", "status", "value", "since"]
    assert [r["item_id"] for r in tbl["rows"]] == order
    assert tbl["rows"][0]["value"] == {
        "channel": "errors",
        "value": 2.0,
        "unit": tbl["rows"][0]["value"]["unit"],
    }  # noqa: E501
    chart = out["chart"]
    assert [x["item_id"] for x in chart["data"]["series"]] == order[:2]
    assert chart["truncated"] is True and chart["data"]["total"] == 3
    agg = out["sum"]["data"]
    assert agg["sensor"] is None and agg["sparkline"] is None
    assert agg["channel"]["value"] == 5.0 and agg["channel"]["status"] == "down"
    assert agg["channel"]["warning_max"] is None and agg["channel"]["down_max"] is None
    assert agg["aggregate"] == {"op": "sum", "copies": 3, "items_without_value": 1}
    assert out["max"]["data"]["channel"]["value"] == 3.0
    assert out["min"]["data"]["channel"]["value"] == 2.0
    bad = out["bad"]["data"]
    assert bad["channel"]["value"] == 2 and bad["aggregate"]["op"] == "count_not_up"
    # the table sorted by a column of its own (page request), still copy rows
    out = await _preview(admin, _doc([W("tbl", "table", 0, TS(s))]), bid,
                         pages={"tbl": {"sort": {"col": "value", "dir": "desc"}}})  # fmt: skip
    assert [r["item_id"] for r in out["tbl"]["data"]["rows"]] == ["application", "system", "setup"]


async def test_zero_copies_no_items(rt: Any, servers: httpx.AsyncClient) -> None:
    admin = servers
    d = await make_device(admin, name="app-b", host="192.0.2.81", infra_kind="server")
    bid = await _bind(admin, d["id"], TPL, {"event_logs": []})
    s = {"var": "app"}
    doc = _doc([
        W("grid", "status_grid", 0, TS(s)),
        W("list", "status_list", 2, TS(s)),
        W("tbl", "table", 4, TS(s)),
        W("chart", "chart", 6, TS(s)),
        W("sum", "value", 8, TS(s), aggregate="sum"),
        W("bad", "value", 10, TS(s), aggregate="count_not_up"),
    ])  # fmt: skip
    out = await _preview(admin, doc, bid)
    for wid, key in (("grid", "items"), ("list", "rows"), ("tbl", "rows"), ("chart", "series")):
        w = out[wid]
        assert w["state"] == "ok", (wid, w)
        assert w["data"][key] == [] and w["data"]["empty_reason"] == "no_items", wid
    for wid in ("sum", "bad"):
        data = out[wid]["data"]
        assert out[wid]["state"] == "ok" and data["empty_reason"] == "no_items"
        assert data["channel"]["value"] is None and data["aggregate"]["copies"] == 0


async def test_device_of_detached_and_cap(rt: Any, servers: httpx.AsyncClient) -> None:
    admin = servers
    d1 = await make_device(admin, name="srv-1", host="192.0.2.82", infra_kind="server")
    d2 = await make_device(admin, name="srv-2", host="192.0.2.83", infra_kind="server")
    app1 = await _bind(admin, d1["id"], TPL, {"event_logs": [_log("system", "System")]})
    await _bind(admin, d2["id"], TPL, {"event_logs": [_log("system", "System")]})
    p1 = await _bind(admin, d1["id"], "http_paths", {"paths": [_path("a"), _path("b")]})
    p2 = await _bind(admin, d2["id"], "http_paths", {"paths": [_path("a"), _path("c")]})
    c1, c2 = await _copies(rt, p1), await _copies(rt, p2)
    await _state(rt, c2["c"], "down", None)  # only on the other device
    paths = TS({"device_of": "app"}, template="http_paths", sensor="path", channel=None)
    doc = _doc([
        W("grid", "status_grid", 0, paths),
        W("bad", "value", 2, paths, aggregate="count_not_up"),
        W("tbl", "table", 4, paths),
    ])  # fmt: skip
    out = await _preview(admin, doc, app1)
    assert [i["item_id"] for i in out["grid"]["data"]["items"]] == ["a", "b"]
    assert {i["device_id"] for i in out["grid"]["data"]["items"]} == {d1["id"]}
    assert set(out["grid"]["deps"]["sensor_ids"]) == set(c1.values())
    assert out["bad"]["data"]["aggregate"]["copies"] == 2  # never d2's down copy
    assert out["bad"]["data"]["channel"]["status"] != "down"
    assert {r["id"] for r in out["tbl"]["data"]["rows"]} == set(c1.values())
    # an item removed with "keep" is detached: no longer a copy
    r = await admin.patch(f"/api/bindings/{p1}", json={"params": {"paths": [_path("a")]},
                                                       "removed_items": "keep"})  # fmt: skip
    assert r.status_code == 200, r.text
    out = await _preview(admin, doc, app1)
    assert [i["item_id"] for i in out["grid"]["data"]["items"]] == ["a"]
    assert out["bad"]["data"]["aggregate"]["copies"] == 1
    # the list cap: truncated + total
    r = await admin.put("/api/settings", json={"dashboards_max_selector_items": 10})
    assert r.status_code == 200, r.text
    d3 = await make_device(admin, name="srv-3", host="192.0.2.88", infra_kind="server")
    await _bind(admin, d3["id"], "http_paths", {"paths": [_path(f"p{i}") for i in range(12)]})
    one = TS({"device_id": d3["id"]}, template="http_paths", sensor="path", channel=None)
    out = await _preview(admin, _doc([W("grid", "status_grid", 0, one)]))
    g = out["grid"]
    assert g["truncated"] is True and (g["data"]["shown"], g["data"]["total"]) == (10, 12)
    assert [i["item_id"] for i in g["data"]["items"]] == [f"p{i}" for i in range(10)]


async def test_kiosk_scope(rt: Any, servers: httpx.AsyncClient) -> None:
    """A principal that cannot see one device (a kiosk scoped to a group) gets none of its
    copies in any item, count or aggregate."""
    from netmon.api.dashboards import _definition
    from netmon.dashboards import store
    from netmon.dashboards.data import engine
    from netmon.dashboards.data.principal import Principal

    admin = servers
    root = await default_group_id(admin)
    r = await admin.post("/api/groups", json={"name": "Seen", "parent_id": root})
    assert r.status_code == 201, r.text
    seen = r.json()["id"]
    d1 = await make_device(admin, name="k-1", host="192.0.2.84", infra_kind="server",
                           group_id=seen)  # fmt: skip
    d2 = await make_device(admin, name="k-2", host="192.0.2.85", infra_kind="server")
    p1 = await _bind(admin, d1["id"], "http_paths", {"paths": [_path("a")]})
    p2 = await _bind(admin, d2["id"], "http_paths", {"paths": [_path("a"), _path("b")]})
    c1 = await _copies(rt, p1)
    for sid in (await _copies(rt, p2)).values():
        await _state(rt, sid, "down", None)

    def paths(gid: int) -> dict[str, Any]:
        return TS({"group_id": gid}, template="http_paths", sensor="path", channel=None)

    doc = _doc([
        W("grid", "status_grid", 0, paths(root)),
        W("bad", "value", 2, paths(root), aggregate="count_not_up"),
        W("own", "status_grid", 4, paths(seen)),
        W("own_bad", "value", 6, paths(seen), aggregate="count_not_up"),
    ], var=False)  # fmt: skip
    async with rt.sessionmaker() as s:
        limits = await store.load_limits(s)
    definition = _definition(doc, limits)

    async def compute(principal: Principal) -> dict[str, Any]:
        out = await engine.compute(rt, dashboard_id=None, revision=None, definition=definition,
                                   principal=principal, limits=limits, use_cache=False)  # fmt: skip
        return out["widgets"]  # type: ignore[no-any-return]

    out = await compute(Principal("user", 1, True))  # sees both devices
    assert len(out["grid"]["data"]["items"]) == 3
    assert out["bad"]["data"]["aggregate"]["copies"] == 3
    assert out["bad"]["data"]["channel"]["status"] == "down"
    out = await compute(Principal.for_kiosk(1, seen, True))
    for wid in ("grid", "bad"):  # a scope outside the screen's: never data
        assert out[wid]["state"] == "not_found" and out[wid]["data"] is None, out[wid]
    want = set(c1.values())
    assert {i["id"] for i in out["own"]["data"]["items"]} == want
    assert set(out["own"]["deps"]["sensor_ids"]) == want and out["own"]["deps"]["binding_ids"] == [
        p1
    ]
    assert out["own_bad"]["data"]["aggregate"]["copies"] == 1
    assert out["own_bad"]["data"]["channel"]["status"] != "down"
    assert p2 not in out["own"]["deps"]["binding_ids"]


async def test_statement_count_does_not_grow_with_copies(
    rt: Any, servers: httpx.AsyncClient
) -> None:
    admin = servers
    d1 = await make_device(admin, name="n-1", host="192.0.2.86", infra_kind="server")
    d2 = await make_device(admin, name="n-2", host="192.0.2.87", infra_kind="server")
    few = await _bind(admin, d1["id"], TPL, {"event_logs": [_log("l0", "L0")]})
    many = await _bind(admin, d2["id"], TPL,
                       {"event_logs": [_log(f"l{i}", f"L{i}") for i in range(8)]})  # fmt: skip
    s = {"var": "app"}
    doc = _doc([
        W("grid", "status_grid", 0, TS(s)),
        W("list", "status_list", 2, TS(s)),
        W("tbl", "table", 4, TS(s)),
        W("chart", "chart", 6, TS(s)),
        W("sum", "value", 8, TS(s), aggregate="sum"),
    ])  # fmt: skip
    # Only the statements of the preview request itself: those on the database connection that
    # loaded the widget index (the runtime's background work uses other pooled connections and
    # would make an engine-wide count flaky).
    marker = "FROM template_bindings"
    seen: list[list[tuple[int, str]]] = []

    def count(conn: Any, _cur: Any, stmt: str, *_a: Any) -> None:
        seen[-1].append((id(conn.connection.dbapi_connection), stmt))

    eng = rt.engine.sync_engine
    event.listen(eng, "before_cursor_execute", count)
    try:
        for app in (few, few, many):  # the first call warms the API's own reads up
            seen.append([])
            out = await _preview(admin, doc, app)
            assert all(w["state"] == "ok" for w in out.values()), out
    finally:
        event.remove(eng, "before_cursor_execute", count)
    counts: list[int] = []
    for call in seen:
        mine = {c for c, st in call if marker in st and "SELECT id, device_id" in st}
        assert mine, "the widget index is loaded on the request's connection"
        counts.append(sum(1 for c, _ in call if c in mine))
    assert len(out["grid"]["data"]["items"]) == 8
    assert counts[1] == counts[2], counts
