"""[infra-S5] S5-08 SQL Server instances and their privilege state (api.md § [infra-S5]; data-model
§ `infra_sql_sources`), fed the way the session pool feeds them (a `db` collection result with
the `about` / `ag_replicas` / `ag_listeners` rows and `facts["privileges"]` of a check that ran):

- every route `409 feature_disabled` while OFF, before any validation; `422 not_sql_binding`;
- the instance facts and the topology stored from the `about` row (column names as B1 writes
  them, any case); `SqlSource.about` / `topology` / `ag` offers;
- `excess` → blocked (collection state, stale, mark), accept (literal, digest) / withdraw,
  `excess` only for admins, protection OFF → warning only; the list's `state` filter and cursor;
- `POST …/privileges/check`: its own short session with the device's effective `db`
  credential (NL-1), nothing else read; the session is closed;
- the bind's `sql` block (pure: `preview_block`, nothing stored) and NL-1 for the bind
  (`check_instance_gate`); NL-3: no password and no statement text in any answer or audit row.

The S1 / S2 / S3 privilege tests run unmodified beside this file; the check-only job of a blocked
`db` source is `test_infra_privilege_check_only.py[db]` (registry-driven)."""

from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.api.errors import ApiError
from netmon.infra.collector import writer as fw
from netmon.infra.collector.interface import CollectError, CollectResult, QueryResult
from netmon.infra.privileges import state as pstate
from netmon.infra.sql import store as sql
from tests.conftest import make_device, requires_db

PW = "sql-api-pw-for-tests-only"  # test credential, never a real one
ABOUT = {
    "ProductVersion": "16.0.4135.4",
    "ProductLevel": "RTM",
    "Edition": "Developer Edition (64-bit)",
    "EngineEdition": 3,
    "InstanceName": "SQL1",
    "MachineName": "SQLNODE1",
    "IsClustered": 0,
    "IsHadrEnabled": 1,
    "host_platform": "Linux",
}


def _report(st: str, *entries: str) -> dict[str, Any]:
    ex = [{"privilege": e} for e in sorted(entries)]
    digest = hashlib.sha256("\n".join(sorted(entries)).encode()).hexdigest() if entries else None
    return {
        "state": st,
        "method": "sql_permissions" if st != "unknown" else "none",
        "excess": ex,
        "digest": digest,
        "checked_at": datetime.now(UTC).isoformat(),
        "notes": ["broad_read", "not_a_note"],
    }


# ---------------------------------------------------------------- pure
def test_about_and_topology() -> None:
    a = sql.about_of(ABOUT)
    assert a is not None
    out = sql.about_out(a)
    assert out == {
        "product_version": "16.0.4135.4",
        "product_level": "RTM",
        "edition": "Developer Edition (64-bit)",
        "engine_edition": 3,
        "host_os": "Linux",
        "instance_name": "SQL1",
        "clustered": False,
        "hadr": True,
        "encryption": "mandatory",
    }
    assert sql.about_of({"edition": "x"}) is None and sql.about_of(None) is None
    assert sql.topology_of(a, []) == "standalone"  # HADR on, no AG
    assert sql.topology_of(a, [{"ag_name": "AG1"}]) == "ag_replica"
    fci = {**a, "clustered": True}
    assert sql.topology_of(fci, None) == "fci"
    assert sql.topology_of(fci, [{"ag_name": "AG1"}]) == "fci_ag"
    cols = sql.columns_of(a, "ag_replica")
    assert cols["machine_name"] == "SQLNODE1" and cols["topology"] == "ag_replica"
    offers = sql.ag_offers_of(
        [{"ag_name": "AG2", "dns_name": None}, {"ag_name": "AG1", "dns_name": "ag1.corp.test"},
         {"ag_name": "AG2", "dns_name": "ag2.corp.test"}, {"dns_name": "x"}]
    )  # fmt: skip
    assert offers == [
        {"ag": "AG1", "listener": "ag1.corp.test"},
        {"ag": "AG2", "listener": "ag2.corp.test"},
    ]


class _Runner:
    def __init__(self, sess: Any) -> None:
        self.sessions = {"db": sess} if sess is not None else {}
        self.ctx = SimpleNamespace(query_max_rows=10_000)


def test_preview_block_stores_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    from netmon.infra.privileges import check

    calls: list[str] = []

    async def checker(_s: Any) -> dict[str, Any]:
        calls.append("check")
        return _report("excess", "sysadmin")

    monkeypatch.setattr(check, "sql_checker", lambda: checker)
    facts = sql.PreviewFacts(protection=True, set_max=500, snapshot={"instance_sets": []},
                             device_id=1)  # fmt: skip
    results = {
        "about": QueryResult("about", 0, "ok", rows=[ABOUT]),
        "ag_replicas": QueryResult("ag_replicas", 0, "ok", rows=[{"ag_name": "AG1"}]),
        "ag_listeners": QueryResult(
            "ag_listeners", 0, "ok", rows=[{"ag_name": "AG1", "dns_name": "ag1.corp.test"}]
        ),
    }

    async def go() -> dict[str, Any]:
        loop = asyncio.get_running_loop()
        return await sql.preview_block(
            facts, _Runner(SimpleNamespace()), loop.time() + 30, results, {"ag1": 77}
        )

    out = asyncio.run(go())
    assert out["topology"] == "ag_replica" and out["about"]["instance_name"] == "SQL1"
    assert out["privileges"]["state"] == "excess" and out["privileges"]["blocking"] is True
    assert out["privileges"]["method"] == "sql_permissions"
    assert out["ag_offers"] == [{"ag": "AG1", "listener": "ag1.corp.test", "device_id": 77}]
    assert out["counts"] == {} and out["about_error"] is None and calls == ["check"]
    # the instance not read: about_error, no privilege check, a warning line
    bad = {"about": QueryResult("about", 0, "failed", message="login: login_failed (18456)")}

    async def go2() -> dict[str, Any]:
        loop = asyncio.get_running_loop()
        return await sql.preview_block(facts, _Runner(SimpleNamespace()), loop.time() + 30, bad)

    out = asyncio.run(go2())
    assert out["about"] is None and out["about_error"]["step"] == "login"
    assert out["about_error"]["reason"] == "login_failed"
    assert out["privileges"]["state"] == "not_checked" and calls == ["check"]
    assert out["warnings"] and out["topology"] is None


# ---------------------------------------------------------------- API


@pytest.fixture
async def apps(rt: Any, admin: httpx.AsyncClient) -> AsyncIterator[httpx.AsyncClient]:
    await admin.put("/api/settings", json={"feature_audit_enabled": True})
    rt.features.values["infra_applications"] = True
    try:
        yield admin
    finally:
        rt.features.values.pop("infra_applications", None)
        await admin.put("/api/settings", json={"infra_sql_block_excess_privileges": True})


async def _bind(rt: Any, admin: httpx.AsyncClient, name: str, tid: str = "mssql_instance") -> dict:
    d = await make_device(admin, name=name, host="192.0.2.30")
    async with rt.sessionmaker() as s:
        b = (
            await s.execute(
                text(
                    "INSERT INTO template_bindings (device_id, template_id, template_version, "
                    "template_source, resolved, resolved_digest) VALUES (:d, :t, 1, "
                    "'builtin', '{}', repeat('a', 64)) RETURNING id"
                ),
                {"d": d["id"], "t": tid},
            )
        ).scalar_one()
        if tid == "mssql_instance":
            await s.execute(
                text("INSERT INTO infra_sql_sources (binding_id) VALUES (:b)"), {"b": b}
            )
        await s.commit()
    return {"device": d["id"], "binding": int(b)}


async def _feed(
    rt: Any,
    ids: dict[str, int],
    rep: dict[str, Any] | None,
    accepted: str | None,
    protection: bool = True,
    rows: bool = True,
) -> None:
    blocking = rep is not None and pstate.blocking(rep, accepted, protection)
    at = datetime.now(UTC).isoformat()
    err = (
        CollectError("privileges", "excess_privileges", pstate.blocked_message(pstate.SQL, rep))
        if blocking and rep is not None
        else None
    )
    bid = ids["binding"]
    results = (
        [
            QueryResult("about", bid, "ok", rows=[ABOUT]),
            QueryResult("ag_replicas", bid, "ok", rows=[{"ag_name": "AG1"}]),
            QueryResult(
                "ag_listeners", bid, "ok", rows=[{"ag_name": "AG1", "dns_name": "ag1.corp.test"}]
            ),
        ]  # fmt: skip
        if rows and not blocking
        else []
    )
    res = CollectResult(
        "j", "db", ids["device"], at, at, "failed" if blocking else "ok", error=err,
        results=results,
        facts={"privileges": {**rep, "checked": True}} if rep is not None else None,
    )  # fmt: skip
    await fw.apply_batch(rt, [fw.WriteItem(result=res, targets=[])])
    await rt.drain()


async def _src(c: httpx.AsyncClient, bid: int) -> dict[str, Any]:
    r = await c.get(f"/api/infra/sql/{bid}")
    assert r.status_code == 200, r.text
    return r.json()


async def _marks(c: httpx.AsyncClient, device_id: int) -> list[str]:
    return (await c.get(f"/api/devices/{device_id}")).json().get("infra_warnings", [])


@requires_db
async def test_off_is_409_before_validation(rt: Any, admin: httpx.AsyncClient) -> None:
    rt.features.values["infra_servers"] = True  # another area ON is not enough
    try:
        for method, path, body in (
            ("GET", "/api/infra/sql", None),
            ("GET", "/api/infra/sql?limit=0", None),
            ("GET", "/api/infra/sql/not-an-int", None),
            ("POST", "/api/infra/sql/999999/privileges/check", None),
            ("POST", "/api/infra/sql/x/privileges/accept", {"digest": "nope"}),
            ("DELETE", "/api/infra/sql/999999/privileges/accept", None),
            ("POST", "/api/infra/sql/1/ag/AG1/device", {}),
        ):
            r = await admin.request(method, path, json=body)
            assert r.status_code == 409, (method, path, r.text)
            assert r.json()["error"]["details"] == [{"feature": "infra_applications"}]
    finally:
        rt.features.values.pop("infra_servers", None)


@requires_db
async def test_database_notes_are_stored_and_shown(rt: Any, apps: httpx.AsyncClient) -> None:
    """[infra-owner] the check's notes reach the instance card: the SQL Agent note (owner item
    58) and the per-database notes with their data were dropped when the report was stored
    (only `broad_read` / `view_state_implied` were kept), so the card never showed them."""
    ids = await _bind(rt, apps, "sql1")
    notes = [
        "agent_own_jobs",
        "database_not_checked: we]ird",
        "database_unreadable: qa_hr",
        "databases_skipped: 3",
        "databases_unreadable",
    ]
    rep = {**_report("read_only"), "notes": ["broad_read", "not_a_note", *notes]}
    await _feed(rt, ids, rep, None)
    src = await _src(apps, ids["binding"])
    assert src["privileges"]["notes"] == ["broad_read", *notes]
    assert src["privileges"]["state"] == "read_only" and src["privileges"]["blocking"] is False
    assert sql.stored_notes(rep) == ["broad_read", *notes]


@requires_db
async def test_facts_block_accept_withdraw(
    rt: Any, apps: httpx.AsyncClient, viewer: httpx.AsyncClient
) -> None:
    admin = apps
    ids = await _bind(rt, admin, "sql1")
    bid = ids["binding"]
    src = await _src(admin, bid)
    assert src["about"] is None and src["privileges"]["state"] == "not_checked"
    assert src["stale"] is True and src["collection"] is None and src["fci_owner_node"] is None
    # a read-only login: facts, topology, AG offer
    await _feed(rt, ids, _report("read_only"), None)
    src = await _src(admin, bid)
    assert src["about"]["product_version"] == "16.0.4135.4" and src["about"]["hadr"] is True
    assert src["about"]["host_os"] == "Linux" and src["topology"] == "ag_replica"
    assert src["ag"] == [{"ag": "AG1", "device_id": None, "listener": "ag1.corp.test"}]
    assert src["privileges"]["state"] == "read_only" and src["privileges"]["notes"] == [
        "broad_read"
    ]
    assert src["stale"] is False and await _marks(admin, ids["device"]) == []
    # sysadmin: blocked
    rep = _report("excess", "sysadmin", "server: ALTER ANY LOGIN")
    await _feed(rt, ids, rep, None)
    src = await _src(admin, bid)
    assert src["privileges"]["blocking"] is True and src["collection"]["state"] == "blocked"
    assert src["stale"] is True and await _marks(admin, ids["device"]) == ["excess_privileges"]
    v = (await viewer.get(f"/api/infra/sql/{bid}")).json()
    assert v["privileges"]["excess"] == [] and v["privileges"]["state"] == "excess"
    # list filters
    for state, n in (("blocked", 1), ("excess", 1), ("unknown", 0)):
        r = await admin.get("/api/infra/sql", params={"state": state})
        assert r.status_code == 200 and len(r.json()["items"]) == n, (state, r.text)
    # accept: the literal is required, a wrong digest is refused
    url = f"/api/infra/sql/{bid}/privileges/accept"
    assert (await admin.post(url, json={"digest": rep["digest"]})).status_code == 422
    r = await admin.post(url, json={"digest": "c" * 64, "confirm": "accept_risk"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "privileges_changed"
    r = await admin.post(url, json={"digest": rep["digest"], "confirm": "accept_risk"})
    assert r.status_code == 200, r.text
    assert r.json()["risk"]["current"] is True and r.json()["privileges"]["blocking"] is False
    assert await _marks(admin, ids["device"]) == ["excess_privileges_accepted"]
    # withdraw: blocked at once
    r = await admin.delete(url)
    assert r.status_code == 200 and r.json()["risk"]["accepted"] is False
    assert r.json()["collection"]["state"] == "blocked"
    rows = (await admin.get("/api/audit", params={"entity_type": "device"})).json()["items"]
    acts = {i["action"] for i in rows}
    assert {"infra_sql.blocked", "infra_sql.risk_accept", "infra_sql.risk_withdraw"} <= acts
    # protection OFF: warning only
    await admin.put("/api/settings", json={"infra_sql_block_excess_privileges": False})
    await _feed(rt, ids, rep, None, protection=False)
    src = await _src(admin, bid)
    assert src["privileges"]["blocking"] is False
    assert await _marks(admin, ids["device"]) == ["excess_privileges"]
    assert (await admin.get("/api/infra/sql", params={"state": "blocked"})).json()["items"] == []


@requires_db
async def test_list_cursor_and_not_sql_binding(rt: Any, apps: httpx.AsyncClient) -> None:
    admin = apps
    made = [await _bind(rt, admin, f"sqlc{i}") for i in range(3)]
    other = await _bind(rt, admin, "ontap-x", "netapp_ontap")
    r = await admin.get(f"/api/infra/sql/{other['binding']}")
    assert r.status_code == 422 and r.json()["error"]["code"] == "not_sql_binding"
    assert (await admin.get("/api/infra/sql/999999")).status_code == 404
    seen: list[int] = []
    cursor = None
    while True:
        params: dict[str, Any] = {"limit": 2}
        if cursor:
            params["cursor"] = cursor
        page = (await admin.get("/api/infra/sql", params=params)).json()
        seen += [i["binding_id"] for i in page["items"]]
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert seen == [m["binding"] for m in made]
    r = await admin.get("/api/infra/sql", params={"q": "sqlc1"})
    assert [i["binding_id"] for i in r.json()["items"]] == [made[1]["binding"]]
    assert (await admin.get("/api/infra/sql", params={"cursor": "!!"})).status_code == 400


@requires_db
async def test_check_uses_the_device_credential(
    rt: Any, apps: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The check opens one short session with the device's own effective `db` credential,
    runs only the privilege reader, closes it, and stores the report; no password in the
    answer or the audit rows (NL-1 / NL-3)."""
    from netmon.infra import kinds
    from netmon.infra.privileges import check

    admin = apps
    ids = await _bind(rt, admin, "sqlchk")
    url = f"/api/infra/sql/{ids['binding']}/privileges/check"
    r = await admin.post(url)
    assert r.status_code == 502 and r.json()["error"]["code"] == "db_error"  # no credential
    r = await admin.put(
        f"/api/devices/{ids['device']}/node-credentials/db",
        json={"credentials": {"username": "reader", "password": PW, "instance": "SQL1"}},
    )
    assert r.status_code == 200, r.text
    log: list[Any] = []

    class Sess:
        async def open(self, ref: Any, secret: Any) -> None:
            log.append(("open", ref.host, secret["password"], secret["instance"]))

        async def close(self) -> None:
            log.append("close")

    async def checker(_s: Any) -> dict[str, Any]:
        log.append("check")
        return _report("excess", "db_owner: appdb")

    real_get = kinds.get
    monkeypatch.setattr(
        kinds,
        "get",
        lambda k: (
            dataclasses.replace(real_get(k), session_factory=Sess)
            if k == "sql_query"
            else real_get(k)
        ),
    )
    monkeypatch.setattr(check, "sql_checker", lambda: checker)
    r = await admin.post(url)
    assert r.status_code == 200, r.text
    assert log == [("open", "192.0.2.30", PW, "SQL1"), "check", "close"]
    assert r.json()["privileges"]["state"] == "excess" and PW not in r.text
    rows = (await admin.get("/api/audit", params={"page_size": 200})).json()
    assert PW not in json.dumps(rows)


@requires_db
async def test_bind_instance_gate(rt: Any, apps: httpx.AsyncClient) -> None:
    """NL-1 for the bind: an instance param other than the credential's fixed instance."""
    from netmon.models import Device

    admin = apps
    d = await make_device(admin, name="sqlgate", host="192.0.2.31")
    r = await admin.put(
        f"/api/devices/{d['id']}/node-credentials/db",
        json={"credentials": {"username": "reader", "password": PW, "instance": "SQL1"}},
    )
    assert r.status_code == 200, r.text
    async with rt.sessionmaker() as s:
        dev = await s.get(Device, d["id"])
        await sql.check_instance_gate(s, dev, {"instance": "sql1"})  # same (case-insensitive)
        await sql.check_instance_gate(s, dev, {})
        with pytest.raises(ApiError) as e:
            await sql.check_instance_gate(s, dev, {"instance": "SQL2"})
        assert e.value.code == "secret_required"
        assert e.value.details[0]["loc"] == ["body", "params", "instance"]
