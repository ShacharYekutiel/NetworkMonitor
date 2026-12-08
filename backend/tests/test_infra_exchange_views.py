"""[infra-S6] S6-04 / S6-05 the organisation join through the real writer, and the cross-binding
matchers on the real `exchange_org` views (architecture § IT.11.8, IT.7.12a; api.md `ViewPage`):

- **the join** (`infra/exchange/join.py`): an `exchange_org` LDAP pass written through
  `writer.apply_batch` stores `databases` rows with `mounted_on` (from the stored
  `mounted_databases` rows of the member servers' `exchange_server` bindings) and
  `on_preferred`; the item 26 rollup turns warning, and follows its status setting at the next
  collection with no rebind (`off` → up); the join adds a fixed number of statements, counted on
  the writer's own connection;
- **the matchers** on `exchange_org`'s own views: `servers` × `exchange_queue` (the server's
  `queues` sensor: status and channel values), `databases` × `exchange_db_mount` (the mounting
  server's `mounted_databases` row), `dags` × `dag_cluster` (the S4 cluster binding of the DAG's
  name; an IP-less DAG → empty cells). Columns `backed_by.label|device|status|attr.*`;
- **one statement per page per matcher**, equal for a small and a large page, counted on the
  request's own connection only;
- **principal visibility**: a reader without the group of a server / cluster device gets empty
  cells for it, never its data.

Bindings are written straight into the database from the shipped templates' snapshots (no
remote call); instance rows come from the writer (the join test) or straight into their sets."""

# ruff: noqa: E501  (fixture rows read best one per line)
from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from sqlalchemy import event, text

from netmon.infra.bindings import resolve
from netmon.infra.bindings import service as bsvc
from netmon.infra.collector import writer
from netmon.infra.collector.interface import CollectResult, QueryResult
from netmon.infra.views import engine
from netmon.models.infra import TemplateBinding
from netmon.templates import registry
from tests.conftest import default_group_id, make_device, requires_db

CONF = "CN=QA-ExOrg,CN=Microsoft Exchange,CN=Services,CN=Configuration,DC=example,DC=test"
SRV = (
    "CN={s},CN=Servers,CN=Exchange Administrative Group (FYDIBOHF23SPDLT),CN=Administrative Groups,"
    + CONF
)
DAG = "CN={d},CN=Database Availability Groups," + CONF
AT = "2026-12-04T10:00:00Z"


async def _x(rt: Any, sql: str, **p: Any) -> Any:
    async with rt.sessionmaker() as session:
        res = await session.execute(text(sql), p)
        out = list(res) if res.returns_rows else None
        await session.commit()
        return out


async def _bind(rt: Any, device_id: int, tid: str) -> dict[str, Any]:
    """A binding of the shipped template with its defaults: snapshot, sets and scalar /
    rollup sensors, as the bind writes them (no dry run, no remote call)."""
    t = registry.current().service_by_id[tid]
    params = {p["key"]: p.get("default") for p in t["params"]}
    snap = resolve.resolve(t, params)
    async with rt.sessionmaker() as s:
        b = TemplateBinding(device_id=device_id, template_id=tid, template_version=t["version"],
                            template_source="builtin", instance_key="", params=params,
                            resolved=snap, resolved_digest="a" * 64)  # fmt: skip
        s.add(b)
        await s.flush()
        for r in bsvc.set_rows(b, snap, 500):
            s.add(r)
        sensors = bsvc.build_binding_sensors(b, snap, "en", True)
        for x in sensors:
            s.add(x)
        await s.flush()
        out = {"id": int(b.id), "device_id": device_id, "snap": snap,
               "sensors": {(x.config.get("sensor") or x.config.get("rollup")): int(x.id) for x in sensors}}  # fmt: skip
        await s.commit()
    return out


async def _rows(
    rt: Any, b: dict[str, Any], set_key: str, rows: list[tuple[str, str, dict[str, Any]]]
) -> None:
    sid = (await _x(rt, "SELECT id FROM infra_instance_sets WHERE binding_id = :b AND set_key = :k",
                    b=b["id"], k=set_key))[0].id  # fmt: skip
    for key, label, attrs in rows:
        await _x(rt, "INSERT INTO infra_instances (set_id, key, label, attributes, present, first_seen, "
                 "last_seen) VALUES (:s, :k, :l, CAST(:a AS jsonb), true, now(), now())",
                 s=sid, k=key, l=label, a=json.dumps(attrs))  # fmt: skip


@pytest.fixture
async def features(rt: Any) -> AsyncIterator[None]:
    for f in ("infra_applications", "infra_servers"):
        rt.features.values[f] = True
    try:
        yield
    finally:
        for f in ("infra_applications", "infra_servers"):
            rt.features.values.pop(f, None)


@pytest.fixture
async def xlab(rt: Any, admin: httpx.AsyncClient, features: None) -> dict[str, Any]:
    root = await default_group_id(admin)
    site = (await admin.post("/api/groups", json={"name": "Site", "parent_id": root})).json()["id"]
    far = (await admin.post("/api/groups", json={"name": "Far", "parent_id": root})).json()["id"]
    org_dev = await make_device(admin, name="exchange-org", host="192.0.2.60", group_id=site)
    ex1 = await make_device(admin, name="QA-EXSE-01", host="qa-exse-01.example.test", group_id=site)
    ex2 = await make_device(admin, name="QA-EXSE-02", host="qa-exse-02.example.test", group_id=far)
    dagdev = await make_device(admin, name="dag-se-cluster", host="192.0.2.50", group_id=site)
    org = await _bind(rt, org_dev["id"], "exchange_org")
    s1 = await _bind(rt, ex1["id"], "exchange_server")
    s2 = await _bind(rt, ex2["id"], "exchange_server")
    cl = await _bind(rt, dagdev["id"], "windows_failover_cluster")
    await _x(
        rt,
        "INSERT INTO infra_cluster_sources (binding_id, cluster_name) VALUES (:b, 'QA-DAG-SE')",
        b=cl["id"],
    )
    # the member servers' stored rows (their own collections)
    await _rows(rt, s1, "mounted_databases", [("db-se-01", "db-se-01", {"DatabaseMounted": 1}),
                                              ("db-se-02", "db-se-02", {"DatabaseMounted": 1})])  # fmt: skip
    await _rows(rt, s2, "mounted_databases", [("db-se-01", "db-se-01", {"DatabaseMounted": 0}),
                                              ("db-se-02", "db-se-02", {"DatabaseMounted": 0})])  # fmt: skip
    for b, delivery, status in ((s1, 7.0, "up"), (s2, 250.0, "warning")):
        async with rt.sessionmaker() as s:
            await s.execute(
                text("UPDATE sensors SET status = :st WHERE id = :i"),
                {"st": status, "i": b["sensors"]["queues"]},
            )
            await s.execute(text("UPDATE sensor_channels SET last_value = :v WHERE sensor_id = :i AND key = 'delivery'"),
                            {"v": delivery, "i": b["sensors"]["queues"]})  # fmt: skip
            await s.execute(text("UPDATE sensor_channels SET last_value = 0 WHERE sensor_id = :i AND key = 'poison'"),
                            {"i": b["sensors"]["queues"]})  # fmt: skip
            await s.commit()
    return {
        "site": site,
        "far": far,
        "org": org,
        "s1": s1,
        "s2": s2,
        "cl": cl,
        "ex1": ex1,
        "ex2": ex2,
    }


def _ldap_pass(bid: int) -> list[QueryResult]:
    """The organisation's LDAP rows as `ldap_read` returns them (tests/sim/ldap/exchange.yaml, SE part)."""
    servers = [
        {"name": n, "networkAddress": json.dumps([f"ncacn_ip_tcp:{n.lower()}.example.test", "ncalrpc:" + n]),
         "serialNumber": "Version 15.2 (Build 32562.17)", "msExchCurrentServerRoles": 38,
         "objectGUID": g, "msExchMDBAvailabilityGroupLink": DAG.format(d="QA-DAG-SE"), "dn": "x"}
        for n, g in (("QA-EXSE-01", "11111111-0000-0000-0000-000000000001"),
                     ("QA-EXSE-02", "11111111-0000-0000-0000-000000000002"))
    ]  # fmt: skip
    dags = [
        {"name": "QA-DAG-SE", "msExchMDBAvailabilityGroupIPv4Addresses": "192.0.2.50", "objectGUID": "22222222-0000-0000-0000-000000000001", "dn": "x"},
        {"name": "QA-DAG-19", "msExchMDBAvailabilityGroupIPv4Addresses": None, "objectGUID": "22222222-0000-0000-0000-000000000002", "dn": "x"},
    ]  # fmt: skip
    dbs = [
        {"name": n, "msExchOwningServer": SRV.format(s="QA-EXSE-01"),
         "msExchMasterServerOrAvailabilityGroup": DAG.format(d="QA-DAG-SE"), "objectGUID": g, "dn": "x"}
        for n, g in (("DB-SE-01", "33333333-0000-0000-0000-000000000001"),
                     ("DB-SE-02", "33333333-0000-0000-0000-000000000002"))
    ]  # fmt: skip
    copies = [
        {"name": s, "msExchHostServerLink": SRV.format(s=s), "msExchActivationPreference": p,
         "dn": f"CN={s},CN={db},CN=Databases,CN=Exchange Administrative Group"}
        for db, s, p in (("DB-SE-01", "QA-EXSE-01", 1), ("DB-SE-01", "QA-EXSE-02", 2),
                         ("DB-SE-02", "QA-EXSE-02", 1), ("DB-SE-02", "QA-EXSE-01", 2))
    ]  # fmt: skip
    org = [{"name": "QA-ExOrg", "objectGUID": "44444444-0000-0000-0000-000000000001", "dn": "x"}]
    return [QueryResult(q, bid, "ok", rows=r) for q, r in
            (("org", org), ("servers", servers), ("dags", dags), ("databases", dbs), ("db_copies", copies))]  # fmt: skip


def _targets(org: dict[str, Any]) -> list[Any]:
    snap = org["snap"]
    sd = resolve.set_of(snap, "databases")
    r = next(x for x in snap["rollups"] if x["id"] == "databases_not_preferred")
    s = next(x for x in snap["sensors"] if x["id"] == "organisation")
    return [writer.Target(org["sensors"]["databases_not_preferred"], "rollup", "databases", org["id"], r, sd),
            writer.Target(org["sensors"]["organisation"], "sensor", "org", org["id"], s)]  # fmt: skip


async def _write(rt: Any, org: dict[str, Any], at: str = AT) -> list[str]:
    """One LDAP pass of the organisation through the real writer; the statements the join ran
    (on the writer's own connection: the join's statements are the ones naming its tables)."""
    stmts: list[str] = []

    def count(conn: Any, cursor: Any, statement: str, *a: Any) -> None:
        stmts.append(statement)

    res = CollectResult("j", "ldap", org["device_id"], at, at, "ok", results=_ldap_pass(org["id"]))
    from netmon.infra.exchange import join

    real = join.enrich

    async def spy(session: Any, batch: Any, *a: Any) -> int:
        conn = await session.connection()
        event.listen(conn.sync_connection, "before_cursor_execute", count)
        try:
            return await real(session, batch, *a)
        finally:
            event.remove(conn.sync_connection, "before_cursor_execute", count)

    join.enrich = spy  # type: ignore[assignment]
    try:
        await writer.apply_batch(rt, [writer.WriteItem(res, _targets(org))])
    finally:
        join.enrich = real  # type: ignore[assignment]
    return stmts


# ---------------------------------------------------------------- the join through the writer
@requires_db
async def test_join_through_the_writer(
    rt: Any, admin: httpx.AsyncClient, xlab: dict[str, Any]
) -> None:
    org = xlab["org"]
    stmts = await _write(rt, org)
    # the bindings lookup, option B's stored database status, the stored mounted rows, the stored
    # databases (on_preferred only for a stored mounted_on, B11): never per row
    assert len(stmts) == 4, stmts
    rows = await _x(rt, "SELECT i.label, i.attributes FROM infra_instances i JOIN infra_instance_sets s "
                    "ON s.id = i.set_id WHERE s.binding_id = :b AND s.set_key = 'databases' ORDER BY i.label",
                    b=org["id"])  # fmt: skip
    got = {r.label: r.attributes for r in rows}
    # the Exchange server's short name, lower case (as option B's MountedOnServer), B11
    assert got["DB-SE-01"]["mounted_on"] == "qa-exse-01" and got["DB-SE-01"]["on_preferred"] == 1
    assert (
        got["DB-SE-02"]["preferred_server"] == "QA-EXSE-02" and got["DB-SE-02"]["on_preferred"] == 0
    )
    assert got["DB-SE-02"]["dag"] == "QA-DAG-SE" and got["DB-SE-02"]["copies"] == 2
    srv = await _x(rt, "SELECT i.label, i.attributes FROM infra_instances i JOIN infra_instance_sets s "
                   "ON s.id = i.set_id WHERE s.binding_id = :b AND s.set_key = 'servers'", b=org["id"])  # fmt: skip
    a = {r.label: r.attributes for r in srv}["QA-EXSE-01"]
    assert (a["version"], a["dns_name"], a["dag"]) == (
        "15.2.2562.17",
        "qa-exse-01.example.test",
        "QA-DAG-SE",
    )
    st = await _x(
        rt,
        "SELECT status, status_message FROM sensors WHERE id = :i",
        i=org["sensors"]["databases_not_preferred"],
    )
    assert st[0].status == "warning" and "DB-SE-02" in st[0].status_message
    # item 26: the setting changes, the next collection follows it (no rebind)
    assert (
        await admin.put("/api/settings", json={"infra_exchange_db_not_preferred_status": "off"})
    ).status_code == 200
    try:
        await _write(rt, org, "2026-12-04T10:10:00Z")
        st = await _x(
            rt,
            "SELECT status FROM sensors WHERE id = :i",
            i=org["sensors"]["databases_not_preferred"],
        )
        assert st[0].status == "up"
        ch = await _x(rt, "SELECT last_value FROM sensor_channels WHERE sensor_id = :i AND key = 'count'",
                      i=org["sensors"]["databases_not_preferred"])  # fmt: skip
        assert ch[0].last_value == 1.0  # collected and shown
    finally:
        await admin.put("/api/settings", json={"infra_exchange_db_not_preferred_status": "warning"})


async def _db_rows(rt: Any, org: dict[str, Any]) -> dict[str, dict[str, Any]]:
    rows = await _x(rt, "SELECT i.label, i.attributes FROM infra_instances i JOIN infra_instance_sets s "
                    "ON s.id = i.set_id WHERE s.binding_id = :b AND s.set_key = 'databases'", b=org["id"])  # fmt: skip
    return {r.label: r.attributes for r in rows}


@requires_db
async def test_on_preferred_never_ahead_of_mounted_on(rt: Any, xlab: dict[str, Any]) -> None:
    """[infra-S6] B11: `mounted_on` is tracked (a new value is stored once a second collection
    confirms it) and `on_preferred` is not: after option B's first run, a stored row must never
    say "not on the preferred server" without the mounting server it was derived from. Each pass
    through the real writer: `on_preferred` is null or agrees with the stored `mounted_on`."""
    from netmon.infra.exchange import join

    org = xlab["org"]
    # option A knows no mounting server yet (nothing mounted on the member servers' bindings)
    await _x(rt, "UPDATE infra_instances SET attributes = jsonb_set(attributes, '{DatabaseMounted}', '0') "
             "WHERE set_id IN (SELECT id FROM infra_instance_sets WHERE binding_id = ANY(:b) AND set_key = 'mounted_databases')",
             b=[xlab["s1"]["id"], xlab["s2"]["id"]])  # fmt: skip

    def agree(rows: dict[str, dict[str, Any]]) -> None:
        for name, a in rows.items():
            if a.get("on_preferred") is None:
                continue
            assert a.get("mounted_on") is not None, (name, a)
            want = int(join.short(a["mounted_on"]) == join.short(a["preferred_server"]))
            assert a["on_preferred"] == want, (name, a)

    await _write(rt, org, "2026-12-04T10:00:00Z")
    first = await _db_rows(rt, org)
    assert (
        first["DB-SE-02"].get("mounted_on") is None
        and first["DB-SE-02"].get("on_preferred") is None
    )
    # option B's first run: DB-SE-02 is mounted on QA-EXSE-01 (its preferred server is QA-EXSE-02)
    await _rows(rt, org, "database_status", [("DB-SE-02", "DB-SE-02", {"Name": "DB-SE-02", "MountedOnServer": "QA-EXSE-01.example.test", "Mounted": "True"})])  # fmt: skip
    seen = []
    for i in range(1, 5):
        await _write(rt, org, f"2026-12-04T10:{i:02d}:00Z")
        rows = await _db_rows(rt, org)
        agree(rows)
        seen.append((rows["DB-SE-02"].get("mounted_on"), rows["DB-SE-02"].get("on_preferred")))
    # pending (both held), then confirmed: both written by the same pass
    assert seen == [(None, None), ("qa-exse-01", 0), ("qa-exse-01", 0), ("qa-exse-01", 0)], seen


def test_settle_preferred_pure() -> None:
    from types import SimpleNamespace

    from netmon.infra.exchange import join

    rows = [{"name": "DB1", "mounted_on": "EX1", "on_preferred": 0},
            {"name": "DB2", "mounted_on": "EX2", "on_preferred": 1},
            {"name": "DB3", "mounted_on": "EX1", "on_preferred": 0}]  # fmt: skip
    stored = {"db1": {"mounted_on": None, "_set": 7, "_key": "g1"}, "db2": {"mounted_on": "EX2"}}
    join.settle_preferred(rows, stored)
    # changed (not confirmed yet) / same / new (inserted whole)
    assert [r["on_preferred"] for r in rows] == [None, 1, 0]
    # this pass confirms the change (the tracker's pending value): both are written now
    rows[0]["on_preferred"] = 0
    join.settle_preferred(rows, stored, SimpleNamespace(pending={(7, "g1", "mounted_on"): "EX1"}))
    assert rows[0]["on_preferred"] == 0
    join.settle_preferred(rows, stored, SimpleNamespace(pending={(7, "g1", "mounted_on"): "EX9"}))
    assert rows[0]["on_preferred"] is None


# ---------------------------------------------------------------- the matchers on the real views
async def _seed_org(rt: Any, xlab: dict[str, Any], extra: int = 0) -> None:
    """The organisation's rows; `extra` > 0 adds that many more rows to each set instead."""
    org = xlab["org"]
    if extra:
        await _rows(
            rt,
            org,
            "servers",
            [(f"x{i}", f"QA-BULK-{i:05d}", {"dns_name": None}) for i in range(extra)],
        )
        await _rows(
            rt,
            org,
            "databases",
            [(f"y{i}", f"DB-BULK-{i:05d}", {"mounted_on": "QA-EXSE-01"}) for i in range(extra)],
        )
        await _rows(rt, org, "dags", [(f"z{i}", f"QA-DAG-B{i:05d}", {}) for i in range(extra)])
        return
    await _rows(rt, org, "servers", [
        ("g1", "QA-EXSE-01", {"dns_name": "qa-exse-01.example.test", "version": "15.2.2562.17", "dag": "QA-DAG-SE"}),
        ("g2", "QA-EXSE-02", {"dns_name": "qa-exse-02.example.test", "version": "15.2.2562.17", "dag": "QA-DAG-SE"}),
        ("g3", "QA-EX16-01", {"dns_name": "qa-ex16-01.example.test", "version": "15.1.2507.6", "dag": None}),
    ])  # fmt: skip
    await _rows(rt, org, "databases", [
        ("d1", "DB-SE-01", {"mounted_on": "QA-EXSE-01", "preferred_server": "QA-EXSE-01", "on_preferred": 1}),
        ("d2", "DB-SE-02", {"mounted_on": "QA-EXSE-02", "preferred_server": "QA-EXSE-02", "on_preferred": 1}),
        ("d3", "DB16-01", {"mounted_on": None, "preferred_server": "QA-EX16-01", "on_preferred": None}),
    ])  # fmt: skip
    await _rows(
        rt, org, "dags", [("a1", "QA-DAG-SE", {"servers": 2}), ("a2", "QA-DAG-19", {"servers": 2})]
    )


async def _page(
    rt: Any, org: dict[str, Any], view: str, reader: Any, limit: int = 100
) -> tuple[Any, int]:
    """The page and the statements run on the request's own connection."""
    stmts: list[str] = []

    def count(conn: Any, cursor: Any, statement: str, *a: Any) -> None:
        stmts.append(statement)

    async with rt.sessionmaker() as session:
        conn = await session.connection()
        event.listen(conn.sync_connection, "before_cursor_execute", count)
        try:
            page = await engine.evaluate(session, view=engine.view_of(org["snap"], view) if isinstance(view, str) else view,
                                         binding_ids=[org["id"]], req=engine.PageRequest(limit=limit),
                                         max_rows=10_000, reader=reader)  # fmt: skip
        finally:
            event.remove(conn.sync_connection, "before_cursor_execute", count)
    return page, len(stmts)


def _cells(page: Any) -> dict[str, dict[str, Any]]:
    return {r["cells"]["label"]: r["cells"] for r in page.as_dict()["rows"]}


@requires_db
async def test_matchers_cells_and_visibility(rt: Any, xlab: dict[str, Any]) -> None:
    await _seed_org(rt, xlab)
    org = xlab["org"]
    everyone = engine.Reader.of(None, rt.features.enabled)
    site_only = engine.Reader.of(frozenset({xlab["site"]}), rt.features.enabled)
    # exchange_queue: the server's own queues sensor (by device name, else by host)
    c = _cells((await _page(rt, org, "servers", everyone))[0])
    assert (c["QA-EXSE-01"]["backed_by.status"], c["QA-EXSE-01"]["backed_by.attr.delivery"]) == (
        "up",
        7.0,
    )
    assert c["QA-EXSE-01"]["backed_by.device"] == "QA-EXSE-01"
    assert (c["QA-EXSE-02"]["backed_by.status"], c["QA-EXSE-02"]["backed_by.attr.delivery"]) == (
        "warning",
        250.0,
    )
    assert c["QA-EXSE-02"]["backed_by.device"] == "QA-EXSE-02"
    assert c["QA-EX16-01"]["backed_by.status"] is None  # no exchange_server binding
    c = _cells((await _page(rt, org, "servers", site_only))[0])
    assert (
        c["QA-EXSE-02"]["backed_by.status"] is None
        and c["QA-EXSE-02"]["backed_by.attr.delivery"] is None
    )
    assert c["QA-EXSE-01"]["backed_by.attr.delivery"] == 7.0
    # exchange_db_mount: the mounting server's mounted_databases row
    c = _cells((await _page(rt, org, "databases", everyone))[0])
    assert c["DB-SE-01"]["backed_by.device"] == "QA-EXSE-01"
    assert c["DB-SE-02"]["backed_by.device"] == "QA-EXSE-02"
    assert c["DB16-01"]["backed_by.device"] is None
    c = _cells((await _page(rt, org, "databases", site_only))[0])
    assert (
        c["DB-SE-02"]["backed_by.device"] is None
        and c["DB-SE-01"]["backed_by.device"] == "QA-EXSE-01"
    )
    # dag_cluster: the S4 cluster binding of the DAG's name; an IP-less DAG has none
    c = _cells((await _page(rt, org, "dags", everyone))[0])
    assert (c["QA-DAG-SE"]["backed_by.label"], c["QA-DAG-SE"]["backed_by.device"]) == (
        "QA-DAG-SE",
        "dag-se-cluster",
    )
    assert c["QA-DAG-19"]["backed_by.label"] is None
    far_only = engine.Reader.of(frozenset({xlab["far"]}), rt.features.enabled)
    c = _cells((await _page(rt, org, "dags", far_only))[0])
    assert c["QA-DAG-SE"]["backed_by.label"] is None
    # a reader who sees no group gets no candidate at all
    c = _cells(
        (await _page(rt, org, "servers", engine.Reader.of(frozenset(), rt.features.enabled)))[0]
    )
    assert all(v["backed_by.status"] is None for v in c.values())


@requires_db
async def test_matchers_one_statement_per_page(rt: Any, xlab: dict[str, Any]) -> None:
    await _seed_org(rt, xlab)
    org = xlab["org"]
    reader = engine.Reader.of(None, rt.features.enabled)
    small = {v: (await _page(rt, org, v, reader))[1] for v in ("servers", "databases", "dags")}
    # the same views without their backed_by columns: the difference is the matcher's statements
    plain = {}
    for v in ("servers", "databases", "dags"):
        view = dict(engine.view_of(org["snap"], v))
        view["columns"] = [c for c in view["columns"] if not c["field"].startswith("backed_by.")]
        plain[v] = (await _page(rt, org, view, reader))[1]
    assert {v: small[v] - plain[v] for v in small} == {"servers": 1, "databases": 1, "dags": 1}
    # many more rows: the same count per page
    await _seed_org(rt, xlab, extra=300)
    big = {v: (await _page(rt, org, v, reader))[1] for v in ("servers", "databases", "dags")}
    assert big == small
