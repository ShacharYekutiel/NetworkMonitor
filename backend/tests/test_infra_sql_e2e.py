"""[infra-S5] S5-Q1 — backend end to end of SQL Server monitoring against the TDS stub (plan S5-Q1;
architecture § IT.10; data-model / api.md § [infra-S5]).

The real collector, writer, API and database (both DB modes); the TDS stub (tests/sim/tds,
synthetic fixtures) answering exactly the shipped statements (``mssql_catalog``); a SQL login over
TLS pinned to the stub's certificate unless a step says otherwise:

1. credential ``db`` (write-only secret) → bind ``mssql_instance`` (dry run: the ``sql`` block,
   nothing stored; then for real) → the first collections: the instance and performance sensors,
   the databases set (one sensor per user database plus master / msdb), backups, Agent jobs,
   blocked sessions, open transactions, services and their rollups;
2. setting-backed thresholds: changing ``infra_sql_backup_full_warning_h`` /
   ``infra_sql_job_failed_status`` changes the status at the next collection without a rebind;
   a binding param overrides the setting;
3. excess privileges: a sysadmin login blocks collection (only the privilege reads reach the
   server) until the risk is accepted; withdrawing blocks it again;
4. Always On: an AG replica's sets and replica sensors, the AG device offer and its creation
   (``member_of`` from the replica) — no TDS connection to the listener;
5. FCI: the owner node comes from the S4 cluster binding (``cluster_role``), follows a role move,
   and is never read from SQL Server;
6. several instances on one device (instance / port params), each collecting from its own
   server; unbinding one leaves the other;
7. unbind: the SQL source row and the binding's sensors go.

At every step: only catalog statements reached the stub (``violations`` empty; every batch is our
session batch, a ``USE [db];`` or one catalog statement) and the run's password is in no log
record, event, audit row, sensor message, collection state, API answer or stub log line (NL-1 /
NL-3).
"""

# ruff: noqa: E501, F811  (flow steps read best one assertion per line; fixtures imported by name)
from __future__ import annotations

import json
from collections.abc import AsyncIterator, Iterator
from typing import Any

import httpx
import pytest

from netmon.runtime import Runtime
from netmon.util import egress
from tests.conftest import make_device, requires_db
from tests.conftest_tds import TdsStub, mssql_catalog
from tests.test_infra_vmware_e2e import q, scalar
from tests.test_infra_windows_e2e import (  # noqa: F401  (fixtures)
    SecretGuard,
    WinLab,
    assert_no_secret,
    bind,
    collection,
    guard,
    lab,
    sensors,
)

pytestmark = [requires_db]
pytest.importorskip("pytds")
TPL = "mssql_instance"
NAME = "sql1.example.test"  # the device's host; the egress resolver maps it to the stub


# ------------------------------------------------------------------ fixtures
@pytest.fixture
def names(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, list[str]]]:
    """Host name → addresses for the egress resolver; every name asked is recorded."""
    table: dict[str, list[str]] = {}
    asked: list[str] = []
    real = egress._resolve

    async def fake(host: str, port: int) -> list[str]:
        asked.append(host)
        if host in table:
            return list(table[host])
        return await real(host, port)

    monkeypatch.setattr(egress, "_resolve", fake)
    egress.override_loopback(True)  # the stub listens on loopback
    table["__asked__"] = asked  # type: ignore[assignment]
    try:
        yield table
    finally:
        egress.override_loopback(None)


@pytest.fixture
async def apps(rt: Runtime, admin: httpx.AsyncClient) -> AsyncIterator[httpx.AsyncClient]:
    await admin.put(
        "/api/settings", json={"feature_audit_enabled": True, "alert_grouping_enabled": False}
    )
    rt.features.values["infra_applications"] = True
    try:
        yield admin
    finally:
        rt.features.values.pop("infra_applications", None)
        rt.features.values.pop("infra_servers", None)


def stub_for(factory: Any, names: dict[str, list[str]], host: str = NAME, **kw: Any) -> TdsStub:
    st = factory(kw.pop("version", "2022"), server_name=host, **kw)
    mssql_catalog(st)
    names[host] = list(st.addresses)
    return st


def db_cred(st: TdsStub, **kw: Any) -> dict[str, Any]:
    out = {
        "auth": "sql",
        "username": st.username,
        "password": st.password,
        "port": st.port,
        "encrypt": "mandatory",
        "verify_tls": False,
        "pinned_sha256": st.cert_sha256,
    }
    out.update(kw)
    return out


async def sql_device(
    admin: httpx.AsyncClient, st: TdsStub, name: str, host: str = NAME, **cred: Any
) -> int:
    d = await make_device(admin, name=name, host=host, infra_kind="server")
    r = await admin.put(
        f"/api/devices/{d['id']}/node-credentials/db", json={"credentials": db_cred(st, **cred)}
    )
    assert r.status_code == 200, r.text
    return int(d["id"])


def assert_read_only(*stubs: TdsStub) -> None:
    """Only our session batch, `USE [db];` and catalog statements reached the servers."""
    for st in stubs:
        assert st.violations == [], st.violations
        kinds = {e["kind"] for e in st.entries("batch")}
        assert kinds <= {"session", "use", "catalog"}, kinds
        assert st.login7_with_password() == len(st.entries("login7"))  # SQL login: inside TLS
        assert all(e["encrypted"] for e in st.entries("login7"))


def stub_text(*stubs: TdsStub) -> str:
    return "\n".join(json.dumps(st.entries(), default=str) for st in stubs)


# statement fragments that must never leave the request (NL-3: no SQL text with literals)
STATEMENT_FRAGMENTS = (
    "SERVERPROPERTY(",
    "msdb.dbo.backupset",
    "sys.dm_exec_requests",
    "fn_my_permissions",
    "dm_os_performance_counters",
    "'ONLINE'",
    "SELECT ",
)


async def assert_nothing_leaked(
    rt: Runtime, guard: SecretGuard, answers: list[str], *stubs: TdsStub
) -> None:
    """NL-1 / NL-3: no password in logs, events, audit, sensors, collection state, API answers or
    the stub's log; no statement text in any of them (statements are named by query id)."""
    await assert_no_secret(rt, guard, *(st.password for st in stubs))
    blob = "\n".join(answers) + stub_text(*stubs)
    for st in stubs:
        assert st.password not in blob
    stored = await q(
        rt,
        "SELECT message AS t FROM events UNION ALL SELECT CAST(changes AS text) FROM audit_log "
        "UNION ALL SELECT coalesce(status_message, '') FROM sensors "
        "UNION ALL SELECT coalesce(error, '') FROM infra_collection_state",
    )
    text = "\n".join(guard.lines) + "\n".join(str(r.t) for r in stored) + "\n".join(answers)
    for frag in STATEMENT_FRAGMENTS:
        assert frag not in text, f"statement text {frag!r} left the request"


async def source(
    admin: httpx.AsyncClient, bid: int, answers: list[str] | None = None
) -> dict[str, Any]:
    r = await admin.get(f"/api/infra/sql/{bid}")
    assert r.status_code == 200, r.text
    if answers is not None:
        answers.append(r.text)
    return dict(r.json())


async def set_items(rt: Runtime, bid: int, set_key: str) -> dict[str, Any]:
    rows = await q(
        rt,
        "SELECT i.key, i.label, i.attributes, i.present FROM infra_instances i "
        "JOIN infra_instance_sets st ON st.id = i.set_id WHERE st.binding_id = :b AND st.set_key = :k",
        b=bid,
        k=set_key,
    )
    return {r.key: r for r in rows}


async def bound(
    admin: httpx.AsyncClient,
    rt: Runtime,
    lab: WinLab,
    st: TdsStub,
    name: str = "sql-e2e",
    **params: Any,
) -> tuple[int, int]:
    dev = await sql_device(admin, st, name)
    b = await bind(admin, dev, TPL, **({"params": params} if params else {}))
    await lab.cycle(2)
    return dev, int(b["id"])


# ------------------------------------------------------------------ 1. credential, bind, first collections
async def test_bind_and_first_collections(
    rt: Runtime,
    apps: httpx.AsyncClient,
    lab: WinLab,
    tds_sim_factory: Any,
    names: dict[str, list[str]],
    guard: SecretGuard,
) -> None:
    admin, answers = apps, []
    st = stub_for(tds_sim_factory, names)
    dev = await sql_device(admin, st, "sql-e2e")
    r = await admin.get(f"/api/devices/{dev}/node-credentials")
    answers.append(r.text)
    got = next(i for i in r.json()["items"] if i["kind"] == "db")["credentials"]
    assert (
        got.get("password_set") is True
        and got.get("password") is None
        and st.password not in r.text
    )

    # the dry run: every query ok, the sql block, nothing stored
    p = await bind(admin, dev, TPL, dry_run=True)
    answers.append(json.dumps(p, default=str))
    assert [(x["id"], x["status"]) for x in p["queries"] if x["status"] != "ok"] == []
    assert (p["detected_version"], p["version_status"], p["support"]["phase"]) == (
        "16.0.4185.3",
        "supported",
        "mainstream",
    )
    sql = p["sql"]
    assert sql["about_error"] is None and sql["topology"] == "standalone" and sql["ag_offers"] == []
    assert (
        sql["about"]["product_version"],
        sql["about"]["engine_edition"],
        sql["about"]["encryption"],
    ) == ("16.0.4185.3", 3, "mandatory")
    assert sql["privileges"]["state"] == "read_only" and sql["privileges"]["blocking"] is False
    assert (sql["counts"]["databases"]["rows"], sql["counts"]["databases"]["with_sensor"]) == (6, 4)
    assert await scalar(rt, "SELECT count(*) FROM template_bindings") == 0
    assert await scalar(rt, "SELECT count(*) FROM infra_sql_sources") == 0
    assert_read_only(st)

    b = await bind(admin, dev, TPL)
    answers.append(json.dumps(b, default=str))
    st_before = len(st.entries("login7"))
    await lab.cycle(3)
    assert len(st.entries("login7")) > st_before  # one connection per query
    stt = await collection(rt, dev, "db")
    assert stt is not None and stt.state == "ok", stt
    s = await sensors(rt, dev)
    assert s["SQL Server instance"].status == "up" and s["Database collection"].status == "up"
    perf = s["SQL Server performance"]
    assert (
        perf.status == "up"
        and perf.ch["page_life_expectancy"] == 3600
        and perf.ch["buffer_cache_hit"] == 99
    )
    # one sensor per database: user databases plus master / msdb (not tempdb / model)
    dbs = {
        n[len("Database ") :]: v
        for n, v in s.items()
        if n.startswith("Database ") and n != "Database collection"
    }
    assert set(dbs) == {"master", "msdb", "qa_app", "qa_reports"}, set(dbs)
    assert dbs["master"].status == "up" and dbs["master"].ch["log_used_pct"] == 12.5
    assert dbs["qa_reports"].status == "down"  # OFFLINE
    qa = dbs["qa_app"]
    assert (
        qa.status == "warning"
        and qa.ch["full_backup_age_h"] == 200
        and qa.ch["log_backup_age_h"] == 2
    )  # 200 h > 168 h (item 19 default)
    # rollups
    assert (
        s["Databases not online"].status == "down"
        and "qa_reports" in s["Databases not online"].status_message
    )
    assert s["Backups overdue"].status == "warning" and s["Backups overdue"].ch == {
        "oldest_full_h": 200,
        "oldest_log_h": 2,
        "never_backed_up": 0,
    }
    jf = s["Agent jobs whose last run failed"]
    assert (
        jf.status == "warning"
        and "qa-index-maint" in jf.status_message
        and "qa-nightly-full" not in jf.status_message
    )
    assert (
        s["Blocked sessions"].status == "up" and s["Blocked sessions"].ch["longest_wait"] == 45000
    )  # 45 s < the 60 s rule
    assert s["Long transactions"].status == "up" and s["Long transactions"].ch["oldest_s"] == 1800
    assert s["SQL Server services not running"].status == "up"
    assert s["Availability databases not synchronizing"].status == "up"
    # sets
    assert set(await set_items(rt, int(b["id"]), "jobs")) == {
        "6f1c9a52-0000-4000-8000-000000000001",
        "6f1c9a52-0000-4000-8000-000000000002",
    }
    assert set(await set_items(rt, int(b["id"]), "services")) == {
        "SQL Server (MSSQLSERVER)",
        "SQL Server Agent (MSSQLSERVER)",
    }
    blk = await set_items(rt, int(b["id"]), "blocking")
    assert list(blk) == ["61"] and blk["61"].attributes["wait_type"] == "LCK_M_S"
    assert "sql_text" not in json.dumps([dict(r.attributes) for r in blk.values()]).lower()
    # the SQL source
    src = await source(admin, int(b["id"]), answers)
    assert (src["topology"], src["fci_owner_node"], src["ag"], src["stale"]) == (
        "standalone",
        None,
        [],
        False,
    )
    assert src["privileges"]["state"] == "read_only" and src["collection"]["state"] == "ok"
    # every template query reached the server, and nothing else
    ids = set(st.catalog_query_ids())
    assert {
        "about",
        "host",
        "databases",
        "jobs",
        "blocking",
        "long_tx",
        "perf",
        "services",
        "ag_replicas",
        "ag_databases",
        "ag_listeners",
    } <= ids
    assert ids <= set(st.statements), ids
    assert_read_only(st)
    await assert_nothing_leaked(rt, guard, answers, st)


HOST_AG_DEFECT = (
    "product defect (QA4, S5-Q1): mssql_instance.yaml declares no `facts` entry and no set for the "
    "`host` and `ag_listeners` queries, and the collector runs only queries that feed a sensor, a "
    "set or `facts` (infra/collector/runtime.py plan_binding, 249-290): after the bind neither "
    "query ever runs, so SqlSource.ag / ag_offers stay empty (no offer, no automatic AG device, a "
    "replica bound later never joins) and host_os is never stored. Also infra/sql/store.py builds "
    "SqlAbout from the `about` row only (store.py:292-296 and the preview, 642) without the "
    "`host` row's host_platform (conntest.py:178-186 merges it). Remove the marker with the fix."
)


@pytest.mark.xfail(strict=True, reason=HOST_AG_DEFECT)
async def test_host_os_from_the_host_query(
    rt: Runtime,
    apps: httpx.AsyncClient,
    lab: WinLab,
    tds_sim_factory: Any,
    names: dict[str, list[str]],
) -> None:
    st = stub_for(tds_sim_factory, names, version="2019")  # the 2019 fixture runs on Linux
    _, bid = await bound(apps, rt, lab, st)
    assert (await source(apps, bid))["about"]["host_os"] == "Linux"


# ------------------------------------------------------------------ 2. setting-backed thresholds
async def test_setting_backed_thresholds_without_rebind(
    rt: Runtime,
    apps: httpx.AsyncClient,
    lab: WinLab,
    tds_sim_factory: Any,
    names: dict[str, list[str]],
    guard: SecretGuard,
) -> None:
    admin = apps
    st = stub_for(tds_sim_factory, names)
    dev, bid = await bound(admin, rt, lab, st)
    s = await sensors(rt, dev)
    assert s["Database qa_app"].status == "warning" and s["Backups overdue"].status == "warning"
    # the channel names the setting it follows (api.md effective_thresholds)
    r = await admin.get(f"/api/sensors/{s['Database qa_app'].id}")
    ch = next(c for c in r.json()["channels"] if c["key"] == "full_backup_age_h")
    eff = ch["effective_thresholds"]
    assert (
        eff["warning_max"]["source"] == "setting"
        and eff["warning_max"]["setting"] == "infra_sql_backup_full_warning_h"
    )
    assert eff["warning_max"]["value"] == 168
    try:
        # a looser warning bound: up at the next collection, no rebind
        r = await admin.put("/api/settings", json={"infra_sql_backup_full_warning_h": 250})
        assert r.status_code == 200, r.text
        await lab.cycle(2)
        s = await sensors(rt, dev)
        assert s["Database qa_app"].status == "up", s["Database qa_app"].status_message
        assert s["Backups overdue"].status == "up"
        # a tighter down bound: down
        r = await admin.put(
            "/api/settings",
            json={"infra_sql_backup_full_warning_h": 100, "infra_sql_backup_full_down_h": 150},
        )
        assert r.status_code == 200, r.text
        await lab.cycle(2)
        s = await sensors(rt, dev)
        assert s["Database qa_app"].status == "down" and s["Backups overdue"].status == "down"
        # owner item 21: failed jobs follow infra_sql_job_failed_status
        assert s["Agent jobs whose last run failed"].status == "warning"
        r = await admin.put("/api/settings", json={"infra_sql_job_failed_status": "down"})
        assert r.status_code == 200, r.text
        await lab.cycle(2)
        assert (await sensors(rt, dev))["Agent jobs whose last run failed"].status == "down"
        # a binding param > 0 overrides the setting (warning 300 h, down 400 h: up again)
        r = await admin.patch(
            f"/api/bindings/{bid}",
            json={"params": {"backup_full_warning_h": 300, "backup_full_down_h": 400}},
        )
        assert r.status_code == 200, r.text
        await lab.cycle(2)
        s = await sensors(rt, dev)
        assert s["Database qa_app"].status == "up", s["Database qa_app"].status_message
        r = await admin.get(f"/api/sensors/{s['Database qa_app'].id}")
        eff = next(c for c in r.json()["channels"] if c["key"] == "full_backup_age_h")[
            "effective_thresholds"
        ]
        assert eff["warning_max"]["source"] == "param" and eff["warning_max"]["value"] == 300
        # the skip list: qa_app's backups no longer checked
        r = await admin.patch(
            f"/api/bindings/{bid}",
            json={"params": {"backup_full_warning_h": 0, "backup_full_down_h": 0}},
        )
        assert r.status_code == 200, r.text
        r = await admin.put(
            "/api/settings", json={"infra_sql_backup_skip_databases": ["model", "tempdb", "qa_app"]}
        )
        assert r.status_code == 200, r.text
        await lab.cycle(2)
        s = await sensors(rt, dev)
        assert (
            s["Backups overdue"].status == "up" and s["Backups overdue"].ch["oldest_full_h"] == 20
        )
    finally:
        await admin.put(
            "/api/settings",
            json={
                "infra_sql_backup_full_warning_h": 168,
                "infra_sql_backup_full_down_h": 336,
                "infra_sql_job_failed_status": "warning",
                "infra_sql_backup_skip_databases": ["model", "tempdb"],
            },
        )
    assert_read_only(st)
    await assert_nothing_leaked(rt, guard, [], st)


# ------------------------------------------------------------------ 3. excess privileges
PRIVILEGE_READS = {
    "server_roles",
    "server_permissions",
    "privilege_databases",
    "db_roles",
    "db_permissions",
}


async def test_excess_privileges_block_accept_withdraw(
    rt: Runtime,
    apps: httpx.AsyncClient,
    lab: WinLab,
    tds_sim_factory: Any,
    names: dict[str, list[str]],
    guard: SecretGuard,
) -> None:
    admin, answers = apps, []
    st = stub_for(tds_sim_factory, names, profile="sysadmin")
    dev = await sql_device(admin, st, "sql-sa")
    p = await bind(admin, dev, TPL, dry_run=True)
    pv = p["sql"]["privileges"]
    assert pv["state"] == "excess" and pv["blocking"] is True and pv["digest"], pv
    excess = {e["privilege"] for e in pv["excess"]}
    assert "sysadmin" in " ".join(excess) and any("qa_app" in e for e in excess), excess
    b = await bind(admin, dev, TPL)
    bid = int(b["id"])
    st_n = len(st.catalog_query_ids())
    await lab.cycle(2)
    # blocked: only the privilege reads reach the server
    after = st.catalog_query_ids()[st_n:]
    assert after and set(after) <= PRIVILEGE_READS | {"about", "about#conntest"}, after
    src = await source(admin, bid, answers)
    assert src["privileges"]["state"] == "excess" and src["privileges"]["blocking"] is True
    assert src["risk"]["accepted"] is False
    digest = src["privileges"]["digest"]
    # accept the risk: the queries run
    r = await admin.post(
        f"/api/infra/sql/{bid}/privileges/accept",
        json={"digest": "0" * 64, "confirm": "accept_risk"},
    )
    assert r.status_code == 409 and r.json()["error"]["code"] == "privileges_changed", r.text
    r = await admin.post(
        f"/api/infra/sql/{bid}/privileges/accept", json={"digest": digest, "confirm": "accept_risk"}
    )
    assert r.status_code == 200, r.text
    answers.append(r.text)
    assert r.json()["risk"]["accepted"] is True and r.json()["risk"]["current"] is True
    st_n = len(st.catalog_query_ids())
    await lab.cycle(2)
    assert {"databases", "jobs", "perf"} <= set(st.catalog_query_ids()[st_n:])
    assert (await sensors(rt, dev))["Backups overdue"].status == "warning"
    # withdraw: blocked again
    r = await admin.delete(f"/api/infra/sql/{bid}/privileges/accept")
    assert r.status_code == 200, r.text
    st_n = len(st.catalog_query_ids())
    await lab.cycle(2)
    assert set(st.catalog_query_ids()[st_n:]) <= PRIVILEGE_READS | {"about", "about#conntest"}
    rows = (await admin.get("/api/audit", params={"entity_type": "device"})).json()["items"]
    rows += (await admin.get("/api/audit")).json()["items"]
    actions = {a["action"] for a in rows}
    assert {"infra_sql.risk_accept", "infra_sql.risk_withdraw"} <= actions, actions
    answers.append(json.dumps(rows))
    assert_read_only(st)
    await assert_nothing_leaked(rt, guard, answers, st)


# ------------------------------------------------------------------ 4. Always On
async def test_always_on_replica_sets_and_offer_in_preview(
    rt: Runtime,
    apps: httpx.AsyncClient,
    lab: WinLab,
    tds_sim_factory: Any,
    names: dict[str, list[str]],
    guard: SecretGuard,
) -> None:
    from tds_catalog import AG_LISTENER, AG_NAME, MACHINE

    admin, answers = apps, []
    st = stub_for(tds_sim_factory, names, topology="ag_replica")
    dev = await sql_device(admin, st, "sql-ag1")
    p = await bind(admin, dev, TPL, dry_run=True)
    assert p["sql"]["topology"] == "ag_replica"
    assert p["sql"]["ag_offers"] == [{"ag": AG_NAME, "listener": AG_LISTENER, "device_id": None}]
    bid = int((await bind(admin, dev, TPL))["id"])
    await lab.cycle(2)
    s = await sensors(rt, dev)
    reps = {n: v for n, v in s.items() if n.startswith("Replica ")}
    assert set(reps) == {f"Replica {MACHINE}", "Replica QA-SQL-02"} and all(
        v.status == "up" for v in reps.values()
    )
    assert set(await set_items(rt, bid, "ag_databases")) == {
        f"{AG_NAME}/qa_app/{MACHINE}",
        f"{AG_NAME}/qa_app/QA-SQL-02",
    }
    src = await source(admin, bid, answers)
    assert src["topology"] == "ag_replica"
    # never a connection to the listener: the name never resolved, the stub saw only the instance
    assert AG_LISTENER not in names["__asked__"], names["__asked__"]  # type: ignore[comparison-overlap]
    assert {e["addr"] for e in st.entries("connect")} == set(st.addresses)
    assert_read_only(st)
    await assert_nothing_leaked(rt, guard, answers, st)


@pytest.mark.xfail(strict=True, reason=HOST_AG_DEFECT)
async def test_ag_offer_after_collection_and_ag_device(
    rt: Runtime,
    apps: httpx.AsyncClient,
    lab: WinLab,
    tds_sim_factory: Any,
    names: dict[str, list[str]],
    guard: SecretGuard,
) -> None:
    from tds_catalog import AG_LISTENER, AG_NAME

    admin, answers = apps, []
    st = stub_for(tds_sim_factory, names, topology="ag_replica")
    dev, bid = await bound(admin, rt, lab, st, name="sql-ag1")
    src = await source(admin, bid, answers)
    assert src["ag"] == [{"ag": AG_NAME, "device_id": None, "listener": AG_LISTENER}]
    # item 22 default: offered only; the admin creates the AG device
    assert await scalar(rt, "SELECT count(*) FROM devices WHERE host = :h", h=AG_LISTENER) == 0
    gid = (await admin.get(f"/api/devices/{dev}")).json()["group_id"]
    r = await admin.post(f"/api/infra/sql/{bid}/ag/{AG_NAME}/device", json={"group_id": gid})
    assert r.status_code == 201, r.text
    agd = r.json()["device_id"]
    assert r.json()["linked_replicas"] == 1
    rel = await q(
        rt,
        "SELECT from_device_id FROM infra_relations WHERE to_device_id = :a AND kind = 'member_of' AND source = 'db'",
        a=agd,
    )
    assert [x.from_device_id for x in rel] == [dev]
    ag_dev = (await admin.get(f"/api/devices/{agd}")).json()
    assert ag_dev["host"] == AG_LISTENER
    marker = await q(rt, "SELECT template_id FROM template_bindings WHERE device_id = :d", d=agd)
    assert [m.template_id for m in marker] == ["mssql_ag"]
    assert (
        await admin.post(f"/api/infra/sql/{bid}/ag/{AG_NAME}/device", json={"group_id": gid})
    ).status_code == 409
    await lab.cycle(2)
    # never a connection to the listener: the name was never resolved, the stub saw only the instance
    assert AG_LISTENER not in names["__asked__"], names["__asked__"]  # type: ignore[comparison-overlap]
    assert {e["addr"] for e in st.entries("connect")} == set(st.addresses)
    assert (await source(admin, bid))["ag"] == [
        {"ag": AG_NAME, "device_id": agd, "listener": AG_LISTENER}
    ]
    assert_read_only(st)
    await assert_nothing_leaked(rt, guard, answers, st)


# ------------------------------------------------------------------ 5. FCI owner node from the S4 cluster binding
async def x(rt: Runtime, sql: str, **p: Any) -> Any:
    """One statement in its own committed transaction."""
    from sqlalchemy import text

    async with rt.sessionmaker() as session:
        res = await session.execute(text(sql), p)
        out = list(res) if res.returns_rows else None
        await session.commit()
        return out


async def _cluster_binding(rt: Runtime, device_id: int, owner: str) -> int:
    """The S4 `windows_failover_cluster` binding's `resources` rows as its collection writes them
    (the cluster collection itself is S4-Q1's): the SQL role's Network Name resource."""
    from tds_catalog import FCI_NAME

    bid = (
        await x(
            rt,
            "INSERT INTO template_bindings (device_id, template_id, template_version, template_source, "
            "instance_key, params, resolved, resolved_digest) VALUES (:d, 'windows_failover_cluster', 1, "
            "'builtin', '', '{}', '{\"queries\": []}', repeat('c', 64)) RETURNING id",
            d=device_id,
        )
    )[0].id
    sid = (
        await x(
            rt,
            "INSERT INTO infra_instance_sets (binding_id, device_id, set_key, max_instances, missing_policy) "
            "VALUES (:b, :d, 'resources', 500, 'warning') RETURNING id",
            b=bid,
            d=device_id,
        )
    )[0].id
    for i, (name, rtype) in enumerate(
        (
            (f"SQL Network Name ({FCI_NAME})", "Network Name"),
            ("Cluster Name", "Network Name"),
            ("SQL Server (MSSQLSERVER)", "SQL Server"),
        )
    ):
        attrs = {
            "Name": name,
            "Type": rtype,
            "OwnerNode": owner if i != 1 else "QA-CL-N1",
            "OwnerGroup": "SQL Server (MSSQLSERVER)",
            "State": 2,
        }
        await x(
            rt,
            "INSERT INTO infra_instances (set_id, key, label, attributes, present, first_seen, last_seen) "
            "VALUES (:s, :k, :l, CAST(:a AS jsonb), true, now(), now())",
            s=sid,
            k=f"r{i}",
            l=name,
            a=json.dumps(attrs),
        )
    return int(sid)


async def test_fci_owner_node_from_the_cluster_binding(
    rt: Runtime,
    apps: httpx.AsyncClient,
    lab: WinLab,
    tds_sim_factory: Any,
    names: dict[str, list[str]],
    guard: SecretGuard,
) -> None:
    from tds_catalog import FCI_NAME

    admin, answers = apps, []
    rt.features.values["infra_servers"] = True
    st = stub_for(tds_sim_factory, names, topology="fci")
    dev, bid = await bound(admin, rt, lab, st, name="sql-fci")
    src = await source(admin, bid, answers)
    assert (
        src["topology"] == "fci"
        and src["about"]["clustered"] is True
        and src["fci_owner_node"] is None
    )  # no cluster yet
    clu = await make_device(
        admin, name="clu-sql", host="clu-sql.example.test", infra_kind="service"
    )
    sid = await _cluster_binding(rt, int(clu["id"]), "QA-CL-N2")
    connects = len(st.entries("connect"))
    assert (await source(admin, bid, answers))["fci_owner_node"] == "QA-CL-N2"
    # a role move on the cluster binding: the next read follows it
    await x(
        rt,
        "UPDATE infra_instances SET attributes = jsonb_set(attributes, '{OwnerNode}', '\"QA-CL-N3\"') "
        "WHERE set_id = :s AND label = :l",
        s=sid,
        l=f"SQL Network Name ({FCI_NAME})",
    )
    assert (await source(admin, bid, answers))["fci_owner_node"] == "QA-CL-N3"
    # the owner node is never read from SQL Server
    assert len(st.entries("connect")) == connects
    # the instance view carries it (backed_by cluster_role)
    r = await admin.get(f"/api/bindings/{bid}/views/instance")
    if r.status_code == 200:
        answers.append(r.text)
        assert "QA-CL-N3" in r.text, r.text[:500]
    # the cluster feature OFF: null
    rt.features.values["infra_servers"] = False
    assert (await source(admin, bid, answers))["fci_owner_node"] is None
    assert_read_only(st)
    await assert_nothing_leaked(rt, guard, answers, st)


# ------------------------------------------------------------------ 6. several instances on one device, unbind
async def test_two_instances_one_device_and_unbind(
    rt: Runtime,
    apps: httpx.AsyncClient,
    lab: WinLab,
    tds_sim_factory: Any,
    names: dict[str, list[str]],
    guard: SecretGuard,
) -> None:
    admin, answers = apps, []
    a = stub_for(tds_sim_factory, names)
    b = tds_sim_factory(
        "2019", server_name=NAME, pki=a.pki, password=a.password
    )  # one machine: one certificate
    mssql_catalog(b)
    b.tables["about"][0]["instance_name"] = "INST2"
    # the credential fixes neither instance nor port: it may serve both instances (NL-1 at bind)
    dev = await sql_device(admin, a, "sql-two", port=None)
    ba = await bind(admin, dev, TPL, params={"port": a.port})
    bb = await bind(admin, dev, TPL, params={"instance": "INST2", "port": b.port})
    await lab.cycle(3)
    sa, sb = (
        await source(admin, int(ba["id"]), answers),
        await source(admin, int(bb["id"]), answers),
    )
    assert sa["about"]["product_version"].startswith("16.") and sa["about"]["instance_name"] is None
    assert (
        sb["about"]["product_version"].startswith("15.") and sb["about"]["instance_name"] == "INST2"
    )
    assert {"databases", "jobs"} <= set(a.catalog_query_ids()) and {"databases", "jobs"} <= set(
        b.catalog_query_ids()
    )
    assert await scalar(rt, "SELECT count(*) FROM infra_sql_sources") == 2
    n_sensors = await scalar(rt, "SELECT count(*) FROM sensors WHERE device_id = :d", d=dev)
    # unbind instance B: its source row and sensors go; A keeps collecting
    r = await admin.delete(f"/api/bindings/{bb['id']}", params={"sensors": "delete"})
    assert r.status_code == 204, r.text
    assert await scalar(rt, "SELECT count(*) FROM infra_sql_sources") == 1
    assert await scalar(rt, "SELECT count(*) FROM sensors WHERE device_id = :d", d=dev) < n_sensors
    b_logins = len(b.entries("login7"))
    a_logins = len(a.entries("login7"))
    await lab.cycle(2)
    assert len(b.entries("login7")) == b_logins and len(a.entries("login7")) > a_logins
    assert (await collection(rt, dev, "db")).state == "ok"
    r = await admin.delete(f"/api/bindings/{ba['id']}", params={"sensors": "delete"})
    assert r.status_code == 204, r.text
    assert await scalar(rt, "SELECT count(*) FROM infra_sql_sources") == 0
    assert (await admin.get(f"/api/infra/sql/{ba['id']}")).status_code == 404
    assert_read_only(a, b)
    await assert_nothing_leaked(rt, guard, answers, a, b)
