"""[infra-F0] F0-06 views engine and endpoints (architecture § IT.3.8; data-model § `views[]`;
api.md `ViewPage`, `GET /api/bindings/{id}/views/{view}`, `GET /api/views`): columns of every
field kind, the lookup, sort / search / keyset paging stability (forward and back, rows added
between pages), the cap (`capped`), aggregation over a group subtree, a fixed number of
statements per page at 5 000 instances, OFF / not-found answers."""

from __future__ import annotations

import base64
import json
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import event, text

from netmon.infra.collector import writer as wr
from netmon.infra.collector.interface import CollectResult, QueryResult
from netmon.infra.collector.runtime import InfraCollector
from netmon.infra.views import engine
from netmon.templates import registry
from tests.conftest import default_group_id, make_device, requires_db

T0 = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)

VIEWS_TEMPLATE = """
schema: 2
id: qa_views
version: 1
name: {en: "Views"}
priority: 0
match: []
requires: {source: synthetic, feature: infra_servers}
queries:
  - {id: rows, kind: synthetic, interval_s: 60, rows: 5, fields: 8}
instance_sets:
  - id: copies
    name: {en: Copies}
    query: rows
    key: key
    label: label
    attributes: [f1, f2, f3]
    auto_add: [[{field: f1, op: gt, value: 10}]]
    max: 500
    missing_policy: alert
    sensor:
      name: {en: "Copy {label}"}
      channels: [{key: v, from: f1, warning_max: 90, unit: "%"}, {key: w, from: f1}]
  - id: dbs
    name: {en: Databases}
    query: rows
    key: f4
    label: f4
    attributes: [f5]
    max: 100
    missing_policy: warning
rollups:
  - id: hot
    name: {en: "Hot copies"}
    set: copies
    channels:
      - key: n
        compute: {op: count_where, where: {field: channel.v, op: gt, value: 50}}
views:
  - id: copies
    title: {en: Copies, he: עותקים}
    set: copies
    lookup: {set: dbs, key: f3, "on": key}  # quoted: YAML 1.1 reads a bare on as true
    columns:
      - {field: label, title: {en: Copy}}
      - {field: key, title: {en: Key}}
      - {field: status, title: {en: Status}}
      - {field: since, title: {en: Since}}
      - {field: channel.v, title: {en: Value}}
      - {field: attr.f2, title: {en: F2}}
      - {field: lookup.label, title: {en: Database}}
      - {field: lookup.attr.f5, title: {en: Owner}}
      - {field: device, title: {en: Server}, address: true}
    default_sort: [{field: channel.v, dir: desc}]
  - id: cells
    title: {en: Cells}
    set: copies
    columns:
      - {field: label, title: {en: Copy}}
      - {field: channel.v, title: {en: Value}}
      - {field: channel.w, title: {en: Other}, address: true}
      - {field: attr.f2, title: {en: F2}}
      - {field: lookup.label, title: {en: Database}}
    lookup: {set: dbs, key: f3, on: key}  # IT-X11: the bare on is read as "on"
  - id: plain
    title: {en: Plain}
    set: copies
    columns:
      - {field: label, title: {en: Copy}}
      - {field: attr.f1, title: {en: F1}}
      - {field: attr.f2, title: {en: F2}, map: {even: {en: Even, he: זוגי}, 3: {en: Three}}}
      - {field: attr.f3, title: {en: F3}, format: packed_version}
dashboards:
  - id: main
    title: {en: Main}
    variables:
      - {key: b, type: binding, label: {en: Server}, default: null, filter: {template: qa_views}}
    widgets:
      - id: table
        type: table
        x: 0
        y: 0
        w: 12
        h: 6
        title: null
        bind: {view: {template: qa_views, view: copies, scope: {var: b}}}
        options: {}
      - id: hot
        type: value
        x: 0
        y: 6
        w: 3
        h: 3
        title: null
        bind: {template_sensor: {template: qa_views, sensor: hot, channel: n, scope: {var: b}}}
        options: {sparkline: false}
"""


# ---------------------------------------------------------------- pure
def test_column_map_and_format_schema(monkeypatch: pytest.MonkeyPatch) -> None:
    """[cluster-views] `map` (value → l10n, keys as JSON text) and `format: packed_version` on
    `attr.<a>` columns only; kept on the normalised column only when declared."""
    import yaml

    from tests.schema2_cases import error_of, load

    monkeypatch.setenv("NETMON_LOAD_HARNESS", "1")  # the synthetic kind
    base = yaml.safe_load(VIEWS_TEMPLATE)
    col = {"field": "attr.f1", "title": {"en": "F1"}}

    def with_col(**kw: Any) -> dict[str, Any]:
        d = yaml.safe_load(VIEWS_TEMPLATE)
        d["views"][2]["columns"][1] = {**col, **kw}
        return d

    t = load(with_col(map={0: "Up", -1: {"en": "Unknown"}, True: "Yes"}))
    c = t["views"][2]["columns"][1]
    assert c["map"] == {
        "0": {"en": "Up", "he": "Up"},
        "-1": {"en": "Unknown", "he": "Unknown"},
        "true": {"en": "Yes", "he": "Yes"},
    }
    assert "format" not in c
    assert load(with_col(format="packed_version"))["views"][2]["columns"][1]["format"] == (
        "packed_version"
    )
    plain = load(base)["views"][2]["columns"][1]
    assert set(plain) == {"field", "title", "address"}  # other digests unchanged
    assert error_of(with_col(format="hex")) == (
        "views[2].columns[1].format",
        "invalid value: must be one of packed_version",
    )
    assert error_of(with_col(map={})) == (
        "views[2].columns[1].map",
        "invalid value: must have 1-64 entries",
    )
    assert error_of(with_col(map={0: "a"}, format="packed_version"))[0] == (
        "views[2].columns[1].format"
    )
    d = with_col()
    d["views"][2]["columns"][0] = {"field": "label", "title": {"en": "C"}, "map": {0: "x"}}
    assert error_of(d) == (
        "views[2].columns[0].map",
        "invalid value: map is only for attr.<a> columns",
    )
    assert error_of(with_col(map={0: {"en": "x" * 65}}))[0] == "views[2].columns[1].map.0.en"


def test_text_of_matches_postgres_text_form() -> None:
    assert engine.text_of(True) == "true" and engine.text_of(False) == "false"
    assert engine.text_of(3) == "3" and engine.text_of(2.5) == "2.5"
    assert engine.text_of("x") == "x" and engine.text_of(None) is None


VIEW: dict[str, Any] = {
    "id": "v",
    "title": {"en": "V", "he": "V"},
    "set": "s",
    "lookup": {"set": "o", "key": "db", "on": "key"},
    "columns": [
        {"field": "label", "title": {"en": "L"}, "address": False},
        {"field": "lookup.label", "title": {"en": "D"}, "address": False},
        {"field": "attr.ip", "title": {"en": "IP"}, "address": True},
    ],
    "default_sort": [{"field": "attr.ip", "dir": "desc"}],
}


def test_sort_resolution() -> None:
    assert engine.sortable_fields(VIEW) == ["label", "attr.ip"]  # lookup columns excluded
    s = engine._sort_of(VIEW, engine.PageRequest(), set())  # noqa: SLF001
    assert (s.field, s.dir, s.kind) == ("attr.ip", "desc", "json")
    # an address column the principal may not see is never an order
    s = engine._sort_of(VIEW, engine.PageRequest(), {"attr.ip"})  # noqa: SLF001
    assert (s.field, s.dir) == ("label", "desc")
    with pytest.raises(engine.ViewRequestError) as exc:
        engine._sort_of(VIEW, engine.PageRequest(sort="lookup.label"), set())  # noqa: SLF001
    assert exc.value.field == "sort"


def test_cursor_round_trip_and_rejection() -> None:
    s = engine._Sort("label", "asc", "text")  # noqa: SLF001
    c = engine._encode("n", s, "q", False, "abc", 7, 25)  # noqa: SLF001
    assert engine._decode(c, s, "q")["i"] == 7  # noqa: SLF001
    assert engine._decode(c, s, "other") is None  # noqa: SLF001 - another search: first page
    other = engine._Sort("label", "desc", "text")  # noqa: SLF001
    assert engine._decode(c, other, "q") is None  # noqa: SLF001
    bad = base64.urlsafe_b64encode(json.dumps({"d": "x"}).encode()).decode()
    for cur in ("!!!", bad):
        with pytest.raises(engine.ViewRequestError):
            engine._decode(cur, s, "q")  # noqa: SLF001


# ---------------------------------------------------------------- with the database
@pytest.fixture
def views_template(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("NETMON_LOAD_HARNESS", "1")
    (tmp_path / "qa_views.yaml").write_text(VIEWS_TEMPLATE)
    before = registry.current()
    registry.install(registry.build(registry.BUILTIN_DIR, tmp_path))
    assert "qa_views" in registry.current().service_by_id, registry.current().errors
    try:
        yield
    finally:
        registry.install(before)


@pytest.fixture
async def coll(rt: Any, admin: httpx.AsyncClient) -> AsyncIterator[InfraCollector]:
    rt.features.values["infra_servers"] = True
    now = [1000.0]
    c = InfraCollector(rt, clock=lambda: now[0])
    c.running = False  # driven by the tests through the writer
    old = rt.infra_collector
    rt.infra_collector = c
    try:
        yield c
    finally:
        rt.infra_collector = old
        await c.end()
        rt.features.values.pop("infra_servers", None)


async def _q(rt: Any, sql: str, **p: Any) -> list[dict[str, Any]]:
    async with rt.sessionmaker() as session:
        return [dict(r._mapping) for r in await session.execute(text(sql), p)]  # noqa: SLF001


async def _x(rt: Any, sql: str, **p: Any) -> None:
    async with rt.sessionmaker() as session:
        await session.execute(text(sql), p)
        await session.commit()


async def _feed(
    rt: Any, coll: InfraCollector, b: dict[str, Any], rows: list[dict[str, Any]], at: datetime
) -> None:
    await coll.reload()
    targets = [t for u in coll.plan.units.values() if u.binding_id == b["id"] for t in u.targets]
    ts = at.isoformat()
    qr = QueryResult("rows", b["id"], "ok", rows=rows)
    res = CollectResult("j", "synthetic", b["device_id"], ts, ts, "ok", results=[qr])
    await wr.apply_batch(rt, [wr.WriteItem(res, targets)])
    await rt.drain()


async def _bind(admin: httpx.AsyncClient, name: str, **kw: Any) -> dict[str, Any]:
    d = await make_device(admin, name=name, host=f"10.9.9.{len(name)}", **kw)
    r = await admin.post(f"/api/devices/{d['id']}/bindings", json={"template_id": "qa_views"})
    assert r.status_code == 201, r.text
    return r.json()


def _copies(n: int, prefix: str = "c") -> list[dict[str, Any]]:
    return [
        {
            "key": f"{prefix}{i}",
            "label": f"Copy {prefix}{i:03d}",
            "f1": 20 + i,
            "f2": "even" if i % 2 == 0 else "odd",
            "f3": f"db{i % 3}",
        }
        for i in range(n)
    ]


DBS = [{"f4": f"db{i}", "f5": f"team{i}"} for i in range(3)]


async def _set_id(rt: Any, b: dict[str, Any], key: str) -> int:
    rows = await _q(
        rt,
        "SELECT id FROM infra_instance_sets WHERE binding_id = :b AND set_key = :k",
        b=b["id"],
        k=key,
    )
    return int(rows[0]["id"])


async def _bulk(rt: Any, set_id: int, n: int, prefix: str) -> None:
    """`n` rows without sensors straight into the set (fast; the engine reads rows only)."""
    await _x(
        rt,
        "INSERT INTO infra_instances (set_id, key, label, attributes, present, first_seen, "
        "last_seen) SELECT :s, :p || g, 'Bulk ' || :p || lpad(g::text, 5, '0'), "
        "jsonb_build_object('f1', g, 'f2', CASE WHEN g % 2 = 0 THEN 'even' ELSE 'odd' END, "
        "'f3', 'db' || (g % 3)), true, now(), now() FROM generate_series(1, :n) g",
        s=set_id,
        p=prefix,
        n=n,
    )


async def _view(c: httpx.AsyncClient, b: dict[str, Any], view: str = "copies", **q: Any) -> Any:
    return await c.get(f"/api/bindings/{b['id']}/views/{view}", params=q)


async def _all_pages(c: httpx.AsyncClient, b: dict[str, Any], **q: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    cursor = None
    for _ in range(100):
        r = await _view(c, b, **q, **({"cursor": cursor} if cursor else {}))
        assert r.status_code == 200, r.text
        page = r.json()
        out += page["rows"]
        cursor = page["next_cursor"]
        if cursor is None:
            return out
    raise AssertionError("paging did not end")


@requires_db
async def test_columns_of_every_field_kind_and_lookup(
    rt: Any, admin: httpx.AsyncClient, viewer: httpx.AsyncClient, views_template: None, coll: Any
) -> None:
    b = await _bind(admin, "srv1")
    rows = _copies(4) + [{"key": "c9", "label": "Copy cold", "f1": 1, "f2": "odd", "f3": "nope"}]
    await _feed(rt, coll, b, rows + DBS, T0)  # first sync: rows and instance sensors
    await _feed(rt, coll, b, rows + DBS, T0 + timedelta(seconds=60))  # sensors get values
    r = await _view(viewer, b)
    assert r.status_code == 200, r.text
    page = r.json()
    assert page["binding_id"] == b["id"] and page["template"] == "qa_views"
    assert page["view"] == "copies" and page["title"]["he"] == "עותקים"
    assert [c["field"] for c in page["columns"]][:3] == ["label", "key", "status"]
    assert page["columns"][-1] == {
        "field": "device",
        "title": {"en": "Server", "he": "Server"},
        "address": True,
        "unit": None,
    }
    # the declared unit of a channel column (kiosks cannot read the template detail)
    assert {c["field"]: c["unit"] for c in page["columns"]}["channel.v"] == "%"
    assert all(c["unit"] is None for c in page["columns"] if c["field"] != "channel.v")
    assert page["total"] == 5 and page["capped"] is False
    assert page["next_cursor"] is None and page["prev_cursor"] is None
    # the view's default sort: channel.v desc; the cold copy (no sensor) last
    labels = [x["cells"]["label"] for x in page["rows"]]
    assert labels == ["Copy c003", "Copy c002", "Copy c001", "Copy c000", "Copy cold"]
    top = page["rows"][0]
    assert top["device_id"] == b["device_id"] and top["status"] == "up" and top["since"]
    assert top["cells"] == {
        "label": "Copy c003",
        "key": "c3",
        "status": "up",
        "since": top["since"],
        "channel.v": 23.0,
        "attr.f2": "odd",
        "lookup.label": "db0",
        "lookup.attr.f5": "team0",
        "device": "srv1",  # the device name, never the host
    }
    cold = page["rows"][-1]
    assert cold["status"] is None and cold["since"] is None
    assert cold["cells"]["channel.v"] is None and cold["cells"]["status"] is None
    assert cold["cells"]["lookup.label"] is None  # no database "nope"
    # attr of a number keeps its type; the plain view sorts by label by default
    p2 = (await _view(viewer, b, "plain")).json()
    # [cluster-views] a column's map / format reach the page as declared; the cells stay raw
    cols = {c["field"]: c for c in p2["columns"]}
    assert "map" not in cols["attr.f1"] and "format" not in cols["attr.f1"]
    assert cols["attr.f2"]["map"] == {
        "even": {"en": "Even", "he": "זוגי"},
        "3": {"en": "Three", "he": "Three"},
    }
    assert cols["attr.f3"]["format"] == "packed_version" and "map" not in cols["attr.f3"]
    assert {x["cells"]["attr.f2"] for x in p2["rows"]} == {"even", "odd"}
    assert [x["cells"]["attr.f1"] for x in p2["rows"]][:2] == [20, 21]
    assert p2["rows"][-1]["cells"]["label"] == "Copy cold"
    # search: label, key, attr columns and the device name
    assert (await _view(viewer, b, q="C001")).json()["total"] == 1
    assert (await _view(viewer, b, q="even")).json()["total"] == 2
    assert (await _view(viewer, b, q="srv1")).json()["total"] == 5
    assert (await _view(viewer, b, q="100%")).json()["total"] == 0  # LIKE wildcards literal


@requires_db
async def test_sort_and_keyset_paging_stability(
    rt: Any, admin: httpx.AsyncClient, views_template: None, coll: Any
) -> None:
    b = await _bind(admin, "srv1")
    await _feed(rt, coll, b, _copies(30) + DBS, T0)
    await _feed(rt, coll, b, _copies(30) + DBS, T0 + timedelta(seconds=60))
    await _bulk(rt, await _set_id(rt, b, "copies"), 50, "z")  # rows without sensors
    expected_ids = {
        r["id"]
        for r in await _q(
            rt,
            "SELECT i.id FROM infra_instances i JOIN infra_instance_sets s ON s.id = i.set_id "
            "WHERE s.binding_id = :b AND s.set_key = 'copies'",
            b=b["id"],
        )
    }
    assert len(expected_ids) == 80
    for sort, direction in [
        ("label", "asc"),
        ("label", "desc"),
        ("key", "asc"),
        ("attr.f2", "desc"),
        ("status", "desc"),
        ("since", "asc"),
        ("channel.v", "desc"),
        ("channel.v", "asc"),
        ("device", "asc"),
    ]:
        rows = await _all_pages(admin, b, sort=sort, dir=direction, limit=25)
        ids = [r["instance_id"] for r in rows]
        assert len(ids) == len(set(ids)) == 80 and set(ids) == expected_ids, sort
        cell = {"since": "since", "status": "status"}.get(sort, sort)
        vals = [r["cells"].get(cell) for r in rows]
        present = [v for v in vals if v is not None]
        assert vals[: len(present)] == present, f"{sort}: nulls last"
        if sort == "status":
            rank = [engine.STATUS_RANK[v] for v in present]
            assert rank == sorted(rank, reverse=True)
        elif sort in ("label", "device"):
            low = [v.lower() for v in present]
            assert low == sorted(low, reverse=direction == "desc")
        elif sort != "since":
            assert present == sorted(present, reverse=direction == "desc"), sort
    # back and forth: prev of page 2 is page 1; a row added before the cursor shifts nothing
    p1 = (await _view(admin, b, sort="label", limit=25)).json()
    p2 = (await _view(admin, b, sort="label", limit=25, cursor=p1["next_cursor"])).json()
    assert p2["prev_cursor"] and p1["prev_cursor"] is None
    back = (await _view(admin, b, sort="label", limit=25, cursor=p2["prev_cursor"])).json()
    assert [r["instance_id"] for r in back["rows"]] == [r["instance_id"] for r in p1["rows"]]
    await _bulk(rt, await _set_id(rt, b, "copies"), 3, "A")  # sorts first ("Bulk A…")
    p2b = (await _view(admin, b, sort="label", limit=25, cursor=p1["next_cursor"])).json()
    assert [r["instance_id"] for r in p2b["rows"]] == [r["instance_id"] for r in p2["rows"]]
    # a cursor of another sort: the first page of the new sort; bad input: 422
    other = (await _view(admin, b, sort="key", limit=25, cursor=p1["next_cursor"])).json()
    assert other["prev_cursor"] is None
    for params, loc in [
        ({"cursor": "garbage!"}, "cursor"),
        ({"sort": "lookup.label"}, "sort"),
        ({"sort": "attr.nope"}, "sort"),
        ({"limit": 24}, "limit"),
        ({"limit": 101}, "limit"),
        ({"dir": "up"}, "dir"),
    ]:
        r = await _view(admin, b, **params)
        assert r.status_code == 422, (params, r.text)
        assert r.json()["error"]["details"][0]["loc"][-1] == loc


@requires_db
async def test_cap_is_visible(rt: Any, admin: httpx.AsyncClient, views_template: None) -> None:
    rt.features.values["infra_servers"] = True
    try:
        b = await _bind(admin, "srv1")
        await _bulk(rt, await _set_id(rt, b, "copies"), 150, "k")
        r = await admin.put("/api/settings", json={"infra_view_max_rows": 100})
        assert r.status_code == 200, r.text
        page = (await _view(admin, b, sort="label", limit=100)).json()
        assert page["total"] == 100 and page["capped"] is True
        assert len(page["rows"]) == 100 and page["next_cursor"] is None
        page = (await _view(admin, b, sort="label", limit=60)).json()
        nxt = (await _view(admin, b, sort="label", limit=60, cursor=page["next_cursor"])).json()
        assert len(nxt["rows"]) == 40 and nxt["next_cursor"] is None and nxt["capped"]
        filtered = (await _view(admin, b, q="k00001")).json()  # under the cap: not capped
        assert filtered["capped"] is False and filtered["total"] == 1
    finally:
        rt.features.values.pop("infra_servers", None)


@requires_db
async def test_aggregated_over_a_group_subtree(
    rt: Any, admin: httpx.AsyncClient, viewer: httpx.AsyncClient, views_template: None
) -> None:
    rt.features.values["infra_servers"] = True
    try:
        root = await default_group_id(admin)
        r = await admin.post("/api/groups", json={"name": "Site", "parent_id": root})
        site = r.json()["id"]
        r = await admin.post("/api/groups", json={"name": "Rack", "parent_id": site})
        rack = r.json()["id"]
        r = await admin.post("/api/groups", json={"name": "Other", "parent_id": root})
        other = r.json()["id"]
        b1 = await _bind(admin, "a1", group_id=site)
        b2 = await _bind(admin, "b22", group_id=rack)
        b3 = await _bind(admin, "c333", group_id=other)
        for b, p in ((b1, "a"), (b2, "b"), (b3, "c")):
            await _bulk(rt, await _set_id(rt, b, "copies"), 3, p)
        q = {"template": "qa_views", "view": "copies", "group_id": site, "sort": "device"}
        r = await viewer.get("/api/views", params=q)
        assert r.status_code == 200, r.text
        page = r.json()
        assert page["binding_id"] is None and page["template"] == "qa_views"
        assert page["total"] == 6
        assert [x["cells"]["device"] for x in page["rows"]] == ["a1"] * 3 + ["b22"] * 3
        assert {x["device_id"] for x in page["rows"]} == {b1["device_id"], b2["device_id"]}
        everything = (
            await viewer.get("/api/views", params={"template": "qa_views", "view": "copies"})
        ).json()
        assert everything["total"] == 9
        rack_only = (await viewer.get("/api/views", params={**q, "group_id": rack})).json()
        assert rack_only["total"] == 3
        missing = await viewer.get("/api/views", params={**q, "group_id": 999_999})
        assert missing.status_code == 404
        nope = await viewer.get("/api/views", params={**q, "view": "nope"})
        assert nope.status_code == 404
        # no binding inside the group: the registry's view, empty
        r = await admin.post("/api/groups", json={"name": "Empty", "parent_id": root})
        empty = (await viewer.get("/api/views", params={**q, "group_id": r.json()["id"]})).json()
        assert empty["total"] == 0 and empty["rows"] == [] and empty["view"] == "copies"
    finally:
        rt.features.values.pop("infra_servers", None)


@requires_db
async def test_fixed_statements_per_page_at_5000_instances(
    rt: Any, admin: httpx.AsyncClient, views_template: None, coll: Any
) -> None:
    b = await _bind(admin, "srv1")
    await _feed(rt, coll, b, _copies(40) + DBS, T0)
    await _feed(rt, coll, b, _copies(40) + DBS, T0 + timedelta(seconds=60))
    await _bulk(rt, await _set_id(rt, b, "copies"), 5000, "x")
    # Only the requests' own statements: those on the connection that ran each request's page
    # statement (`infra_instances`). The runtime's background loops (rollups, load evaluation,
    # the writer, …) use other pooled connections; excluding them by task name missed new ones
    # and made the count flaky (ENV rule, as 7e8f046 / 50681d7 / 392ae0a).
    seen: list[list[tuple[int, str]]] = []

    def count(conn: Any, cursor: Any, statement: str, *a: Any) -> None:
        seen[-1].append((id(conn.connection.dbapi_connection), statement))

    def mine(call: list[tuple[int, str]]) -> list[str]:
        conns = {c for c, st in call if "infra_instances" in st}
        assert conns, "the page statement runs on the request's connection"
        return [st for c, st in call if c in conns]

    eng = rt.engine.sync_engine
    event.listen(eng, "before_cursor_execute", count)
    try:
        seen.append([])
        r = await _view(admin, b, sort="channel.v", dir="desc", limit=100)
        assert r.status_code == 200, r.text
        page = r.json()
        seen.append([])
        r = await _view(
            admin, b, sort="channel.v", dir="desc", limit=100, cursor=page["next_cursor"]
        )
        assert r.status_code == 200, r.text
        seen.append([])
        agg = await admin.get(
            "/api/views", params={"template": "qa_views", "view": "copies", "limit": 100}
        )
        assert agg.status_code == 200
    finally:
        event.remove(eng, "before_cursor_execute", count)
    per_request = [mine(call) for call in seen]
    first = len(per_request[0])
    stmts = [st for req in per_request for st in req]
    assert page["total"] == 5000 and page["capped"]  # the default cap is 5 000
    assert page["rows"][0]["cells"]["lookup.attr.f5"]  # the lookup was joined
    # one request: auth, binding, setting, then count + page + channel values + lookup — the
    # same 7 statements whatever the set size (5 040 rows here); the three requests together:
    # 7 + 6 (page 2 holds no sensor: no channel read) + 8 (aggregated: bindings + definition)
    assert first == 7, stmts[:first]
    assert len(stmts) <= 21, stmts
    touching = [x for x in stmts if "infra_instances" in x]
    assert len(touching) == 9, touching  # count, page, lookup per request — never per row


@requires_db
async def test_off_and_not_found(rt: Any, admin: httpx.AsyncClient, views_template: None) -> None:
    rt.features.values["infra_servers"] = True
    b = await _bind(admin, "srv1")
    assert (await _view(admin, b, "nope")).status_code == 404
    assert (await admin.get("/api/bindings/999999/views/copies")).status_code == 404
    assert (await _view(admin, b, scope="service")).status_code == 200  # no members before S1
    rt.features.values.pop("infra_servers", None)
    r = await _view(admin, b)
    assert r.status_code == 409 and r.json()["error"]["code"] == "feature_disabled"
    r = await admin.get("/api/views", params={"template": "qa_views", "view": "copies"})
    assert r.status_code == 409
    rt.features.values["infra_applications"] = True  # infra ON, the template's feature OFF
    try:
        r = await _view(admin, b)
        assert r.status_code == 409 and "infra_servers" in r.text
        r = await admin.get("/api/views", params={"template": "qa_views", "view": "copies"})
        assert r.status_code == 409 and "infra_servers" in r.text
    finally:
        rt.features.values.pop("infra_applications", None)


# ---------------------------------------------------------------- dashboard bindings
TPL_DASH = "/api/device-templates/qa_views/dashboards"


@requires_db
async def test_template_dashboard_copy_saves_and_its_widgets_have_data(
    rt: Any, admin: httpx.AsyncClient, viewer: httpx.AsyncClient, views_template: None, coll: Any
) -> None:
    """INFRA_BINDINGS_AVAILABLE is on: a dashboard copied from a template can be edited and
    saved, and its view / template_sensor widgets return data (no `needs_infra`)."""
    rt.features.values["dashboards"] = True
    try:
        b = await _bind(admin, "srv1")
        await _feed(rt, coll, b, _copies(4) + DBS, T0)
        await _feed(rt, coll, b, _copies(4) + DBS, T0 + timedelta(seconds=60))
        r = await viewer.post(f"{TPL_DASH}/main/copy", json={})
        assert r.status_code == 201, r.text
        dash = r.json()
        definition = dash["definition"]
        definition["variables"][0]["default"] = b["id"]  # an edit, saved
        r = await viewer.put(
            f"/api/dashboards/{dash['id']}",
            json={"name": "Mine", "definition": definition},
            headers={"If-Match": f'"{dash["revision"]}"'},
        )
        assert r.status_code == 200, r.text
        r = await viewer.post(f"/api/dashboards/{dash['id']}/data", json={})
        assert r.status_code == 200, r.text
        data = r.json()
        assert data["variables"]["b"] == {"id": b["id"], "name": "srv1", "exists": True}
        table = data["widgets"]["table"]
        assert table["state"] == "ok", table
        page = table["data"]
        assert page["binding_id"] == b["id"] and page["view"] == "copies"
        assert page["total"] == 4 and len(page["rows"]) == 4
        assert page["rows"][0]["cells"]["device"] == "srv1"  # a signed-in user sees addresses
        assert table["deps"]["binding_ids"] == [b["id"]]
        assert data["subscribe"]["binding_ids"] == [b["id"]]
        assert set(table["deps"]["sensor_ids"]) <= set(data["subscribe"]["sensor_ids"])
        hot = data["widgets"]["hot"]
        assert hot["state"] == "ok", hot
        assert hot["data"]["sensor"]["name"] == "Hot copies"
        assert hot["data"]["channel"]["key"] == "n" and hot["data"]["channel"]["value"] == 0.0
        # paging through the batch call: sort and search of the page request
        r = await viewer.post(
            f"/api/dashboards/{dash['id']}/data",
            json={
                "widgets": ["table"],
                "pages": {"table": {"sort": {"col": "label", "dir": "asc"}, "q": "c001"}},
            },
        )
        rows = r.json()["widgets"]["table"]["data"]["rows"]
        assert [x["cells"]["label"] for x in rows] == ["Copy c001"]
        # the template's feature OFF: unavailable / feature_off (never data)
        rt.features.values.pop("infra_servers", None)
        rt.features.values["infra_applications"] = True
        from netmon.dashboards.data.engine import cache_of

        cache_of(rt).clear()  # a toggle change reaches a cached widget after dashboards_cache_s
        r = await viewer.post(f"/api/dashboards/{dash['id']}/data", json={})
        w = r.json()["widgets"]
        assert w["table"]["state"] == "unavailable" and w["table"]["reason"] == "feature_off"
        assert w["table"]["reason_detail"] == "infra_servers" and w["table"]["data"] is None
        assert w["hot"]["state"] == "unavailable"
    finally:
        for f in ("dashboards", "infra_applications"):
            rt.features.values.pop(f, None)


def _w(wid: str, wtype: str, y: int, bind: dict[str, Any], **options: Any) -> dict[str, Any]:
    return {
        "id": wid,
        "type": wtype,
        "x": 0,
        "y": y,
        "w": 12,
        "h": 2,
        "title": None,
        "bind": bind,
        "options": options,
    }


async def _compute(rt: Any, doc: dict[str, Any], principal: Any, **kw: Any) -> dict[str, Any]:
    from netmon.dashboards import store
    from netmon.dashboards.data.engine import compute
    from netmon.dashboards.definition import validate

    async with rt.sessionmaker() as session:
        limits = await store.load_limits(session)
    res = await compute(
        rt,
        dashboard_id=None,
        revision=None,
        definition=validate({"schema": 1, **doc}),
        principal=principal,
        limits=limits,
        **kw,
    )
    return res["widgets"]  # type: ignore[no-any-return]


@requires_db
async def test_widgets_follow_the_viewers_principal(
    rt: Any, admin: httpx.AsyncClient, views_template: None, coll: Any
) -> None:
    """Kiosk scope and address blanking apply to view rows, template sensors and selectors."""
    from netmon.dashboards.data.principal import Principal

    root = await default_group_id(admin)
    site = (await admin.post("/api/groups", json={"name": "Site", "parent_id": root})).json()["id"]
    other = (await admin.post("/api/groups", json={"name": "Other", "parent_id": root})).json()
    b1 = await _bind(admin, "in1", group_id=site)
    b2 = await _bind(admin, "out2", group_id=other["id"])
    for b in (b1, b2):
        await _feed(rt, coll, b, _copies(3) + DBS, T0)
        await _feed(rt, coll, b, _copies(3) + DBS, T0 + timedelta(seconds=60))
    group_view = {"view": {"template": "qa_views", "view": "copies", "scope": {"group_id": root}}}
    ts = {"template": "qa_views", "sensor": "hot", "channel": "n"}
    doc = {
        "widgets": [
            _w("t", "table", 0, group_view),
            _w("g", "status_grid", 2, group_view, group_by="device"),
            _w("l", "status_list", 4, group_view),
            _w("lp", "status_list", 16, group_view, show="problems"),  # [dash-D1] 2026-12-03
            _w(
                "v",
                "value",
                6,
                {"template_sensor": {**ts, "scope": {"group_id": root}}},
                sparkline=False,
            ),
            _w(
                "c",
                "chart",
                8,
                {"template_sensor": {**ts, "scope": {"group_id": root}}},
                range="1h",
            ),
            _w("s", "status_list", 10, {"selector": {"of": "sensors", "template": "qa_views"}}),
            _w(
                "bs",
                "status_list",
                12,
                {"selector": {"of": "sensors", "scope": {"binding_id": b2["id"]}}},
            ),
            _w(
                "b2",
                "table",
                14,
                {
                    "view": {
                        "template": "qa_views",
                        "view": "copies",
                        "scope": {"binding_id": b2["id"]},
                    }
                },
            ),
        ]
    }
    user = Principal("user", user_id=1, is_admin=True)
    w = await _compute(rt, doc, user)
    assert all(x["state"] == "ok" for x in w.values()), {k: x["reason"] for k, x in w.items()}
    assert w["t"]["data"]["total"] == 6 and w["t"]["data"]["binding_id"] is None
    assert {r["cells"]["device"] for r in w["t"]["data"]["rows"]} == {"in1", "out2"}
    grid = w["g"]["data"]
    assert grid["of"] == "sensors" and grid["total"] == 6
    assert {g["name"] for g in grid["groups"]} == {"in1", "out2"}
    assert {i["name"] for i in grid["items"]} == {"Copy c000", "Copy c001", "Copy c002"}
    assert w["l"]["data"]["total"] == 6 and w["l"]["data"]["rows"][0]["message"] is not None
    assert w["lp"]["data"]["problems"] == 0 and w["lp"]["data"]["rows"] == []
    # problems only: the view rows that are down / unreachable / warning, counted in both lists
    first = w["l"]["data"]["rows"][0]["id"]
    await _x(rt, "UPDATE sensors SET status = 'down' WHERE id = :s", s=first)
    w = await _compute(rt, doc, user)
    lp = w["lp"]["data"]
    bad = [r for r in w["l"]["data"]["rows"] if r["status"] in ("down", "unreachable", "warning")]
    assert lp["problems"] == w["l"]["data"]["problems"] == len(bad) == lp["total"]
    assert [r["id"] for r in lp["rows"]] == [r["id"] for r in bad]
    assert sorted(w["lp"]["deps"]["sensor_ids"]) == sorted(r["id"] for r in w["l"]["data"]["rows"])
    assert [r["id"] for r in lp["rows"]] == [first]
    assert w["v"]["data"]["sensor"]["device_name"] == "in1"  # first by device name
    assert len(w["c"]["data"]["series"]) == 2
    names = {r["name"] for r in w["s"]["data"]["rows"]}
    assert "Hot copies" in names and "Copy Copy c000" in names  # the template's sensors only
    assert {r["device_name"] for r in w["bs"]["data"]["rows"]} == {"out2"}
    assert w["b2"]["data"]["binding_id"] == b2["id"]

    # a kiosk screen scoped to the site, without addresses: widgets scoped outside its scope
    # are not found; inside, rows of its bindings only, the address column blanked
    kiosk = Principal.for_kiosk(screen_id=1, scope_group_id=site, show_addresses=False)
    k = await _compute(rt, doc, kiosk)
    assert {wid for wid, x in k.items() if x["state"] == "not_found"} == {
        "t",
        "g",
        "l",
        "lp",
        "v",
        "c",
        "bs",
        "b2",
    }
    assert {r["device_name"] for r in k["s"]["data"]["rows"]} == {"in1"}  # null scope
    assert k["s"]["outside_scope"] > 0
    site_doc = json.loads(json.dumps(doc).replace(f'"group_id": {root}', f'"group_id": {site}'))
    k = await _compute(rt, site_doc, kiosk)
    assert k["t"]["state"] == "ok"
    rows = k["t"]["data"]["rows"]
    assert len(rows) == 3 and {r["device_id"] for r in rows} == {b1["device_id"]}
    assert all(r["cells"]["device"] is None for r in rows)  # address column blanked
    assert k["t"]["deps"]["binding_ids"] == [b1["id"]]
    assert k["g"]["data"]["total"] == 3 and k["l"]["data"]["total"] == 3
    assert k["v"]["data"]["sensor"]["device_name"] == "in1"
    assert len(k["c"]["data"]["series"]) == 1
    # a kiosk cannot sort by or search the blanked address column
    k = await _compute(
        rt,
        site_doc,
        kiosk,
        widget_ids=["t"],
        pages={"t": {"sort": {"col": "device", "dir": "asc"}, "q": "in1"}},
    )
    assert k["t"]["state"] == "ok" and k["t"]["data"]["total"] == 0


@requires_db
async def test_cell_status_per_channel_column(
    rt: Any, admin: httpx.AsyncClient, views_template: None, coll: Any
) -> None:
    """IT-X12: `rows[].cell_status` — the stored status of each `channel.<k>` column of the page,
    only while the row's sensor is up / warning / down and the cell is not blanked."""
    from netmon.dashboards.data.principal import Principal

    root = await default_group_id(admin)
    b = await _bind(admin, "srv1", group_id=root)
    rows = _copies(3) + [{"key": "c9", "label": "Copy cold", "f1": 1, "f2": "odd", "f3": "x"}]
    await _feed(rt, coll, b, rows + DBS, T0)
    await _feed(rt, coll, b, rows + DBS, T0 + timedelta(seconds=60))
    sid = {
        r["key"]: r["sensor_id"]
        for r in await _q(
            rt,
            "SELECT i.key, i.sensor_id FROM infra_instances i JOIN infra_instance_sets s "
            "ON s.id = i.set_id WHERE s.binding_id = :b AND s.set_key = 'copies'",
            b=b["id"],
        )
    }
    assert sid["c9"] is None and all(sid[k] for k in ("c0", "c1", "c2"))
    # c0: one channel down (the sensor's worst); c1: the sensor paused; c2: all up
    await _x(
        rt,
        "UPDATE sensor_channels SET status = 'down' WHERE sensor_id = :s AND key = 'v'",
        s=sid["c0"],
    )
    await _x(rt, "UPDATE sensors SET status = 'down' WHERE id = :s", s=sid["c0"])
    await _x(rt, "UPDATE sensors SET status = 'paused' WHERE id = :s", s=sid["c1"])

    def by_key(page: dict[str, Any]) -> dict[str, dict[str, Any]]:
        return {r["cells"]["label"].split()[-1]: r for r in page["rows"]}

    page = (await _view(admin, b, "cells")).json()
    assert [c["unit"] for c in page["columns"]] == [None, "%", None, None, None]
    agg = await admin.get("/api/views", params={"template": "qa_views", "view": "cells"})
    assert [c["unit"] for c in agg.json()["columns"]] == [None, "%", None, None, None]
    got = by_key(page)
    assert got["c000"]["cell_status"] == {"channel.v": "down", "channel.w": "up"}
    assert got["c000"]["status"] == "down"  # the row status is the sensor's, unchanged
    assert got["c001"]["cell_status"] == {} and got["c001"]["status"] == "paused"
    assert got["c002"]["cell_status"] == {"channel.v": "up", "channel.w": "up"}
    assert got["cold"]["cell_status"] == {} and got["cold"]["status"] is None
    assert got["c000"]["cells"]["channel.v"] == 20.0  # cells stay scalars
    # the default view: only its channel column; lookup / attr / status cells never carry one
    page = (await _view(admin, b)).json()
    assert by_key(page)["c000"]["cell_status"] == {"channel.v": "down"}
    assert all(set(r["cell_status"]) <= {"channel.v"} for r in page["rows"])

    # dashboard view tables: a column choice keeps only its keys; a kiosk without addresses
    # gets neither the value nor the status of the address column
    scope = {"binding_id": b["id"]}
    doc = {
        "widgets": [
            _w(
                "all",
                "table",
                0,
                {"view": {"template": "qa_views", "view": "cells", "scope": scope}},
            ),
            _w(
                "some",
                "table",
                2,
                {"view": {"template": "qa_views", "view": "cells", "scope": scope}},
                columns=["label", "channel.w"],
            ),
        ]
    }
    w = await _compute(rt, doc, Principal("user", user_id=1, is_admin=True))
    assert by_key(w["all"]["data"])["c000"]["cell_status"] == {
        "channel.v": "down",
        "channel.w": "up",
    }
    assert by_key(w["some"]["data"])["c000"]["cell_status"] == {"channel.w": "up"}
    kiosk = Principal.for_kiosk(screen_id=1, scope_group_id=root, show_addresses=False)
    k = await _compute(rt, doc, kiosk)
    assert [c["unit"] for c in k["all"]["data"]["columns"]] == [None, "%", None, None, None]
    row = by_key(k["all"]["data"])["c000"]
    assert row["cells"]["channel.w"] is None and row["cell_status"] == {"channel.v": "down"}
    assert by_key(k["some"]["data"])["c000"]["cell_status"] == {}


@requires_db
async def test_cell_forecast_says_why_a_forecast_cell_is_empty(
    rt: Any, admin: httpx.AsyncClient, views_template: None, coll: Any
) -> None:
    """ontap-views (additive): `rows[].cell_forecast` — a `channel.<k>` cell with no value whose
    channel is a forecast channel says its last evaluation's state (not_enough_data: days of data
    of min days); a cell with a value, an `ok` state, a row without a sensor and a blanked
    address cell carry no key; a dashboard column choice keeps only its keys."""
    from netmon.dashboards.data.principal import Principal

    root = await default_group_id(admin)
    b = await _bind(admin, "srv1", group_id=root)
    rows = _copies(3) + [{"key": "c9", "label": "Copy cold", "f1": 1, "f2": "odd", "f3": "x"}]
    await _feed(rt, coll, b, rows + DBS, T0)
    await _feed(rt, coll, b, rows + DBS, T0 + timedelta(seconds=60))
    sid = {
        r["key"]: r["sensor_id"]
        for r in await _q(
            rt,
            "SELECT i.key, i.sensor_id FROM infra_instances i JOIN infra_instance_sets s "
            "ON s.id = i.set_id WHERE s.binding_id = :b AND s.set_key = 'copies'",
            b=b["id"],
        )
    }
    nd = {"state": "not_enough_data", "days": None, "days_of_data": 1, "min_days": 3}
    ok = {"state": "ok", "days": 12.5, "days_of_data": 5, "min_days": 3}
    # c0: both channels empty, v not enough data, w (an address column) too; c1: v has a value
    # (state kept from before); c2: an ok state with no value is not a reason
    for key, state in (("c0", {"v": nd, "w": nd}), ("c1", {"v": nd}), ("c2", {"v": ok})):
        await _x(
            rt,
            "UPDATE sensors SET state = jsonb_build_object('infra_forecast_state', "
            "CAST(:st AS jsonb)) WHERE id = :s",
            st=json.dumps(state),
            s=sid[key],
        )
    await _x(
        rt,
        "UPDATE sensor_channels SET last_value = NULL WHERE sensor_id = ANY(CAST(:s AS integer[]))",
        s=[sid["c0"], sid["c2"]],
    )

    def by_key(page: dict[str, Any]) -> dict[str, dict[str, Any]]:
        return {r["cells"]["label"].split()[-1]: r for r in page["rows"]}

    got = by_key((await _view(admin, b, "cells")).json())
    want = {"state": "not_enough_data", "days_of_data": 1, "min_days": 3}
    assert got["c000"]["cells"]["channel.v"] is None
    assert got["c000"]["cell_forecast"] == {"channel.v": want, "channel.w": want}
    assert got["c001"]["cell_forecast"] == {}  # the cell has a value
    assert got["c002"]["cell_forecast"] == {}  # ok is no reason for an empty cell
    assert got["cold"]["cell_forecast"] == {}  # no sensor
    full = {"view": {"template": "qa_views", "view": "cells", "scope": {"binding_id": b["id"]}}}
    doc = {"widgets": [_w("some", "table", 0, full, columns=["label", "channel.v"])]}
    w = await _compute(rt, doc, Principal("user", user_id=1, is_admin=True))
    assert by_key(w["some"]["data"])["c000"]["cell_forecast"] == {"channel.v": want}
    kiosk = Principal.for_kiosk(screen_id=1, scope_group_id=root, show_addresses=False)
    k = await _compute(rt, {"widgets": [_w("all", "table", 0, full)]}, kiosk)
    assert by_key(k["all"]["data"])["c000"]["cell_forecast"] == {"channel.v": want}  # w blanked


@requires_db
async def test_binding_variable_and_unknown_targets(
    rt: Any, admin: httpx.AsyncClient, views_template: None
) -> None:
    from netmon.dashboards.data.principal import Principal

    rt.features.values["infra_servers"] = True
    try:
        b = await _bind(admin, "srv1")
        var = {
            "key": "b",
            "type": "binding",
            "label": "B",
            "default": None,
            "filter": {"template": "qa_views"},
        }
        view = {"view": {"template": "qa_views", "view": "copies", "scope": {"var": "b"}}}
        doc = {"variables": [var], "widgets": [_w("t", "table", 0, view)]}
        user = Principal("user", user_id=1, is_admin=True)
        w = await _compute(rt, doc, user)
        assert w["t"]["state"] == "misconfigured" and w["t"]["reason"] == "variable_unset"
        w = await _compute(rt, doc, user, variables={"b": b["id"]})
        assert w["t"]["state"] == "ok" and w["t"]["data"]["total"] == 0  # bound, no rows yet
        assert (await _compute(rt, doc, user, variables={"b": 999_999}))["t"]["state"] == (
            "not_found"
        )
        doc["widgets"] = [_w("t", "table", 0, {"view": {**view["view"], "view": "nope"}})]
        assert (await _compute(rt, doc, user, variables={"b": b["id"]}))["t"]["state"] == (
            "not_found"
        )
        other_tpl = {
            "template_sensor": {
                "template": "qa_other",
                "sensor": "x",
                "channel": None,
                "scope": {"binding_id": b["id"]},
            }
        }
        doc = {"widgets": [_w("v", "value", 0, other_tpl)]}
        assert (await _compute(rt, doc, user))["v"]["state"] == "not_found"
    finally:
        rt.features.values.pop("infra_servers", None)


@requires_db
async def test_rows_carry_present(
    rt: Any, admin: httpx.AsyncClient, views_template: None, coll: Any
) -> None:
    """QA (e): every ViewPage row carries `present` (additive, read in the page statement):
    false for an instance that no longer exists in the monitored system (kept by its missing
    policy), so a row without a sensor can show "no longer exists"."""
    root = await default_group_id(admin)
    b = await _bind(admin, "srv-present", group_id=root)
    rows = _copies(2) + [{"key": "c9", "label": "Copy cold", "f1": 1, "f2": "odd", "f3": "x"}]
    await _feed(rt, coll, b, rows + DBS, T0)
    await _x(
        rt,
        "UPDATE infra_instances SET present = false WHERE key = 'c9' AND set_id IN "
        "(SELECT id FROM infra_instance_sets WHERE binding_id = :b)",
        b=b["id"],
    )
    page = (await _view(admin, b, "cells")).json()
    got = {r["cells"]["label"].split()[-1]: r["present"] for r in page["rows"]}
    assert got == {"c000": True, "c001": True, "cold": False}
