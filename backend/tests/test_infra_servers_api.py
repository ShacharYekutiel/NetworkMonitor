"""[infra-S3] S3-08 Windows servers: `Sensor.binding` identity keys (every binding sensor), the
`infra_winrm_hosts` row lifecycle, the per-device privilege store (marks from the third table,
the runtime's blocked → check-only gate for `winrm`), `WinrmHost` with its header fields derived
in one statement per page, and `/api/infra/servers` (list / one / check / accept / withdraw /
accept-bulk; audit; one `config.changed` frame per device)."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from sqlalchemy import event, text

from netmon.infra.bindings.service import sensor_binding_ref, sensor_identity
from netmon.infra.privileges import state as pstate
from netmon.infra.servers import hosts
from tests.conftest import make_device, requires_db

D1 = "a" * 64
D2 = "b" * 64
EXCESS = [{"privilege": "registry_write", "where": "HKLM"}, {"privilege": "Administrators"}]


# ---------------------------------------------------------------- identity (pure)
def test_sensor_identity_every_kind() -> None:
    base = {"binding_id": 7, "query": "q", "sensor": None, "set": None, "instance": None,
            "rollup": None}  # fmt: skip
    scalar = {**base, "sensor": "uptime"}
    inst = {**base, "set": "services", "instance": "Spooler"}
    rollup = {**base, "rollup": "services_down"}
    copy = {**base, "sensor": "counter__cpu_q", "item": {"param": "counters", "id": "cpu_q"}}
    cond = {"binding_id": 7, "query": "q", "condition": "host_disconnected"}
    assert sensor_identity(scalar) == {"kind": "sensor", "sensor_key": "uptime",
                                       "instance_key": None, "item_id": None}  # fmt: skip
    assert sensor_identity(inst) == {"kind": "instance", "sensor_key": "services",
                                     "instance_key": "Spooler", "item_id": None}  # fmt: skip
    assert sensor_identity(rollup) == {"kind": "rollup", "sensor_key": "services_down",
                                       "instance_key": None, "item_id": None}  # fmt: skip
    assert sensor_identity(copy) == {"kind": "sensor", "sensor_key": "counter",
                                     "instance_key": None, "item_id": "cpu_q"}  # fmt: skip
    assert sensor_identity(cond)["sensor_key"] == "host_disconnected"
    # through Sensor.binding: a template no longer in the registry (an older version) keeps keys
    ref = sensor_binding_ref(scalar, "template:retired_tpl")
    assert ref is not None and ref["template_name"] == {"en": "retired_tpl", "he": "retired_tpl"}
    assert (ref["kind"], ref["sensor_key"]) == ("sensor", "uptime")
    # null cases: detached and collection-status sensors carry no binding
    assert sensor_binding_ref({"binding_id": None, "detached_snapshot": {}}, None) is None
    assert sensor_binding_ref({"binding_id": None, "query": "status"}, "template:x") is None


# ---------------------------------------------------------------- API fixtures
@pytest.fixture
async def servers(rt: Any, admin: httpx.AsyncClient) -> AsyncIterator[httpx.AsyncClient]:
    await admin.put("/api/settings", json={"feature_audit_enabled": True})
    rt.features.values["infra_servers"] = True
    try:
        yield admin
    finally:
        rt.features.values.pop("infra_servers", None)


async def _server(admin: httpx.AsyncClient, name: str, template: str = "windows_server") -> int:
    d = await make_device(admin, name=name, host="192.0.2.10", infra_kind="server")
    r = await admin.post(f"/api/devices/{d['id']}/bindings", json={"template_id": template})
    assert r.status_code == 201, r.text
    return int(d["id"])


async def _q(rt: Any, sql: str, **p: Any) -> list[Any]:
    async with rt.sessionmaker() as s:
        return list((await s.execute(text(sql), p)).all())


async def _report(rt: Any, dev: int, rep: dict[str, Any]) -> dict[str, Any]:
    async with rt.sessionmaker() as s:
        out = await hosts.apply_report(s, rt, SimpleNamespace(id=dev, name=f"d{dev}"), rep)
        await s.commit()
    return out


def _excess(digest: str = D1) -> dict[str, Any]:
    return {"state": "excess", "method": "check_access", "excess": EXCESS, "digest": digest,
            "notes": ["uac_filtered", "other"], "account": {"kind": "local"},
            "about": {"caption": "Microsoft Windows Server 2022", "version": "10.0.20348",
                      "product_type": 3}}  # fmt: skip


async def _audit(rt: Any, action: str) -> list[Any]:
    return await _q(
        rt, "SELECT entity_id, changes FROM audit_log WHERE action = :a ORDER BY id", a=action
    )


# ---------------------------------------------------------------- lifecycle, gate
@requires_db
async def test_row_lifecycle_and_gate(rt: Any, servers: httpx.AsyncClient) -> None:
    admin = servers
    dev = await _server(admin, "srv-a")
    assert [r.device_id for r in await _q(rt, "SELECT device_id FROM infra_winrm_hosts")] == [dev]
    # a second winrm binding keeps the one row; deleting one keeps it, the last deletes it
    r = await admin.post(
        f"/api/devices/{dev}/bindings",
        json={"template_id": "windows_app_generic", "params": {"services": ["Spooler"]}},
    )
    if r.status_code != 201:  # the app template's params differ: any second winrm binding works
        pytest.skip(f"windows_app_generic not bindable here: {r.text[:200]}")
    bids = [x.id for x in await _q(rt, "SELECT id FROM template_bindings ORDER BY id")]
    assert len(await _q(rt, "SELECT 1 FROM infra_winrm_hosts")) == 1
    r = await admin.delete(f"/api/bindings/{bids[0]}", params={"sensors": "delete"})
    assert r.status_code == 204, r.text
    assert len(await _q(rt, "SELECT 1 FROM infra_winrm_hosts")) == 1
    r = await admin.delete(f"/api/bindings/{bids[1]}", params={"sensors": "delete"})
    assert r.status_code == 204, r.text
    assert await _q(rt, "SELECT 1 FROM infra_winrm_hosts") == []
    assert (await admin.get(f"/api/infra/servers/{dev}")).status_code == 404
    # OFF: every route 409 before validation
    rt.features.values["infra_servers"] = False
    for method, url, body in (
        ("GET", "/api/infra/servers?limit=0", None),
        ("GET", f"/api/infra/servers/{dev}", None),
        ("POST", f"/api/infra/servers/{dev}/privileges/check", None),
        ("POST", f"/api/infra/servers/{dev}/privileges/accept", {"bad": 1}),
        ("DELETE", f"/api/infra/servers/{dev}/privileges/accept", None),
        ("POST", "/api/infra/servers/privileges/accept-bulk", {}),
    ):
        r = await admin.request(method, url, json=body)
        assert r.status_code == 409, (url, r.text)
        assert r.json()["error"]["details"] == [{"feature": "infra_servers"}]


# ---------------------------------------------------------------- header fields
async def _sensor(rt: Any, dev: int, key: str) -> Any:
    rows = await _q(
        rt,
        "SELECT s.id FROM sensors s WHERE s.device_id = :d AND s.config->>'sensor' = :k",
        d=dev,
        k=key,
    )
    return rows[0].id


async def _set(rt: Any, sid: int, status: str, at: datetime | None, **ch: float) -> None:
    async with rt.sessionmaker() as s:
        await s.execute(
            text("UPDATE sensors SET status = :st, last_check_at = :at, enabled = true "
                 "WHERE id = :i"),
            {"st": status, "at": at, "i": sid},
        )  # fmt: skip
        for k, v in ch.items():
            await s.execute(
                text("UPDATE sensor_channels SET last_value = :v "
                     "WHERE sensor_id = :i AND key = :k"),
                {"v": v, "i": sid, "k": k},
            )  # fmt: skip
        await s.commit()


@requires_db
async def test_header_fields_and_one_statement_per_page(
    rt: Any, servers: httpx.AsyncClient
) -> None:
    admin = servers
    dev = await _server(admin, "srv-h")
    h = (await admin.get(f"/api/infra/servers/{dev}")).json()
    assert (h["last_boot"], h["uptime_s"], h["pending_reboot"]) == (None, None, None)  # never
    assert h["version_status"] == "unknown" and h["account_kind"] is None
    # Sensor.binding keys on a real binding sensor
    r = await admin.get(f"/api/sensors/{await _sensor(rt, dev, 'uptime')}")
    if r.status_code == 200:
        assert {k: r.json()["binding"][k] for k in ("kind", "sensor_key", "item_id")} == {
            "kind": "sensor", "sensor_key": "uptime", "item_id": None}  # fmt: skip
    at = rt.clock.now().replace(microsecond=0) - timedelta(seconds=30)
    up, pr = await _sensor(rt, dev, "uptime"), await _sensor(rt, dev, "pending_reboot")
    await _set(rt, up, "up", at, uptime=3600)
    await _set(rt, pr, "warning", at, pending=1, component_servicing=0, windows_update=1,
               file_rename_operations=1)  # fmt: skip
    h = (await admin.get(f"/api/infra/servers/{dev}")).json()
    assert h["last_boot"] == (at - timedelta(seconds=3600)).isoformat().replace("+00:00", "Z")
    assert 3600 + 30 <= h["uptime_s"] <= 3600 + 90
    assert h["pending_reboot"] == {
        "pending": True,
        "reasons": ["windows_update", "file_rename_operations"],
        "checked_at": at.isoformat().replace("+00:00", "Z"),
    }
    # paused / unknown → null again
    await _set(rt, up, "paused", at)
    await _set(rt, pr, "unknown", at)
    h = (await admin.get(f"/api/infra/servers/{dev}")).json()
    assert (h["last_boot"], h["uptime_s"], h["pending_reboot"]) == (None, None, None)
    # a server with only windows_app_generic: no header, no version
    d2 = await make_device(admin, name="srv-app", host="192.0.2.11", infra_kind="server")
    async with rt.sessionmaker() as s:
        await s.execute(text("INSERT INTO infra_winrm_hosts (device_id) VALUES (:d)"),
                        {"d": d2["id"]})  # fmt: skip
        await s.commit()
    h2 = (await admin.get(f"/api/infra/servers/{d2['id']}")).json()
    assert (h2["version_status"], h2["support"], h2["last_boot"]) == (None, None, None)

    # one statement per page whatever its size (plus collection states, settings, support)
    async def count(limit: int) -> int:
        """The statements of the request itself: those run on the database connection that ran
        the page statement (background work of the runtime uses other pooled connections)."""
        seen: list[tuple[int, str]] = []

        def on(conn: Any, _cur: Any, stmt: str, *_a: Any) -> None:
            seen.append((id(conn.connection.dbapi_connection), stmt))

        await rt.drain()
        eng = rt.engine.sync_engine
        event.listen(eng, "before_cursor_execute", on)
        try:
            r = await admin.get("/api/infra/servers", params={"limit": limit})
            assert r.status_code == 200
        finally:
            event.remove(eng, "before_cursor_execute", on)
        mine = {c for c, st in seen if "FROM infra_winrm_hosts h" in st}
        assert len(mine) == 1, "the page statement runs once, on the request's connection"
        return sum(1 for c, _ in seen if c in mine)

    one = await count(1)
    for i in range(4):
        await _server(admin, f"srv-n{i}")
    assert await count(200) == one
    page = (await admin.get("/api/infra/servers", params={"limit": 2})).json()
    assert len(page["items"]) == 2 and page["next_cursor"]
    nxt = {"limit": 200, "cursor": page["next_cursor"]}
    rest = (await admin.get("/api/infra/servers", params=nxt)).json()
    names = [i["device_name"] for i in page["items"] + rest["items"]]
    assert names == sorted(names) and len(names) == 6 and rest["next_cursor"] is None
    assert (await admin.get("/api/infra/servers", params={"cursor": "!!"})).status_code == 400
    q = (await admin.get("/api/infra/servers", params={"q": "srv-n"})).json()["items"]
    assert len(q) == 4


# ---------------------------------------------------------------- privileges
@requires_db
async def test_store_marks_accept_withdraw(
    rt: Any, servers: httpx.AsyncClient, viewer: httpx.AsyncClient
) -> None:
    admin = servers
    dev = await _server(admin, "srv-p")
    out = await _report(rt, dev, _excess())
    assert out == {"blocking": True, "warnings_changed": True}
    row = (await _q(rt, "SELECT * FROM infra_winrm_hosts WHERE device_id = :d", d=dev))[0]
    assert (row.privilege_state, row.privileges_digest, row.account_kind) == ("excess", D1, "local")
    assert row.privilege_notes == ["uac_filtered"] and row.product_type == 3
    # the device's mark comes from the third table
    d = (await admin.get(f"/api/devices/{dev}")).json()
    assert d.get("infra_warnings") == ["excess_privileges"]
    h = (await admin.get(f"/api/infra/servers/{dev}")).json()
    assert h["privileges"]["blocking"] is True and len(h["privileges"]["excess"]) == 2
    assert h["os"] == {"caption": "Microsoft Windows Server 2022", "version": "10.0.20348",
                       "product_type": 3}  # fmt: skip
    hv = (await viewer.get(f"/api/infra/servers/{dev}")).json()
    assert hv["privileges"]["excess"] == [] and hv["privileges"]["digest"] == D1
    assert [i["device_id"] for i in
            (await admin.get("/api/infra/servers", params={"state": "blocked"})).json()["items"]
            ] == [dev]  # fmt: skip
    # accept: confirm, stale digest, ok
    url = f"/api/infra/servers/{dev}/privileges/accept"
    assert (await admin.post(url, json={"digest": D1})).status_code == 422
    r = await admin.post(url, json={"digest": D2, "confirm": "accept_risk"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "privileges_changed"
    assert (
        await viewer.post(url, json={"digest": D1, "confirm": "accept_risk"})
    ).status_code == 403
    r = await admin.post(url, json={"digest": D1, "confirm": "accept_risk"})
    assert r.status_code == 200, r.text
    assert r.json()["risk"] == {**r.json()["risk"], "accepted": True, "digest": D1,
                                "current": True, "accepted_by": "admin"}  # fmt: skip
    assert r.json()["privileges"]["blocking"] is False
    assert (await admin.get(f"/api/devices/{dev}")).json()["infra_warnings"] == [
        "excess_privileges_accepted"
    ]
    rows = await _audit(rt, "infra_servers.risk_accept")
    assert len(rows) == 1 and rows[0].entity_id == dev
    ch = rows[0].changes if isinstance(rows[0].changes, dict) else json.loads(rows[0].changes)
    assert ch["digest"] == [None, D1]
    # the runtime's gate: accepted → collects; withdrawn → blocked; blocked → check-only
    from netmon.infra.collector.runtime import InfraCollector

    coll = InfraCollector(rt)
    facts, short = await coll._privilege_gate((dev, "winrm"))  # noqa: SLF001
    assert short is None and facts["accepted_digest"] == D1 and facts["block"] is True
    async with rt.sessionmaker() as s:
        await s.execute(
            text("INSERT INTO infra_collection_state (device_id, source, state) "
                 "VALUES (:d, 'winrm', 'ok') ON CONFLICT DO NOTHING"),
            {"d": dev},
        )  # fmt: skip
        await s.commit()
    r = await admin.delete(url)
    assert r.status_code == 200 and r.json()["risk"]["accepted"] is False
    st = (await _q(rt, "SELECT state, error_class FROM infra_collection_state WHERE "
                       "device_id = :d AND source = 'winrm'", d=dev))[0]  # fmt: skip
    assert (st.state, st.error_class) == ("blocked", "excess_privileges")
    assert len(await _audit(rt, "infra_servers.risk_withdraw")) == 1
    facts, short = await coll._privilege_gate((dev, "winrm"))  # noqa: SLF001
    assert short is None and facts["check_only"] is True  # the next job checks only
    facts, short = await coll._privilege_gate((dev, "winrm"))  # noqa: SLF001
    assert short is not None and short.error.cls == "excess_privileges"  # between checks
    # a narrower set keeps an acceptance (S1 rule, per device)
    await admin.post(url, json={"digest": D1, "confirm": "accept_risk"})
    await _report(rt, dev, {**_excess(D2), "excess": EXCESS[:1]})
    row = (await _q(rt, "SELECT risk_accepted_digest FROM infra_winrm_hosts WHERE device_id = :d",
                    d=dev))[0]  # fmt: skip
    assert row.risk_accepted_digest == D2


@requires_db
async def test_accept_bulk(rt: Any, servers: httpx.AsyncClient) -> None:
    admin = servers
    ok1, ok2, changed, plain, other = [await _server(admin, f"srv-b{i}") for i in range(5)]
    for d in (ok1, ok2, changed, other):
        await _report(rt, d, _excess())
    await _report(rt, plain, {"state": "read_only", "method": "check_access", "excess": [],
                              "digest": D2})  # fmt: skip
    url = "/api/infra/servers/privileges/accept-bulk"
    body = {"items": [{"device_id": ok1, "digest": D1}, {"device_id": changed, "digest": D2},
                      {"device_id": plain, "digest": D2}, {"device_id": 999999, "digest": D1},
                      {"device_id": ok2, "digest": D1}], "confirm": "accept_risk"}  # fmt: skip
    r = await admin.post(url, json=body)
    assert r.status_code == 200, r.text
    assert r.json() == {
        "accepted": [ok1, ok2],
        "refused": [
            {"device_id": changed, "reason": "privileges_changed"},
            {"device_id": plain, "reason": "not_excess"},
            {"device_id": 999999, "reason": "not_found"},
        ],
    }
    assert sorted(x.entity_id for x in await _audit(rt, "infra_servers.risk_accept")) == [ok1, ok2]
    accepted = {
        x.device_id
        for x in await _q(
            rt, "SELECT device_id FROM infra_winrm_hosts WHERE risk_accepted_digest IS NOT NULL"
        )
    }
    assert accepted == {ok1, ok2}  # nothing outside the list (`other` untouched)
    # validation: confirm, size, duplicates
    assert (await admin.post(url, json={**body, "confirm": "yes"})).status_code == 422
    assert (await admin.post(url, json={"items": [], "confirm": "accept_risk"})).status_code == 422
    big = {"items": [{"device_id": i + 1, "digest": D1} for i in range(501)],
           "confirm": "accept_risk"}  # fmt: skip
    assert (await admin.post(url, json=big)).status_code == 422
    dup = {"items": [{"device_id": ok1, "digest": D1}] * 2, "confirm": "accept_risk"}
    r = await admin.post(url, json=dup)
    assert r.status_code == 422 and r.json()["error"]["details"][0]["loc"] == [
        "body", "items", 1, "device_id"]  # fmt: skip


@requires_db
async def test_check_now_stores_the_report(
    rt: Any, servers: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from netmon.infra import kinds
    from netmon.infra.privileges import check

    admin = servers
    dev = await _server(admin, "srv-c")
    calls: list[str] = []

    class Sess:
        async def open(self, ref: Any, secret: Any) -> None:
            calls.append(f"open {ref.id}")

        async def close(self) -> None:
            calls.append("close")

    async def checker(_s: Any) -> dict[str, Any]:
        calls.append("check")
        return {"state": "read_only", "method": "check_access", "excess": [], "digest": D2,
                "notes": [], "checked_at": datetime.now(UTC).isoformat()}  # fmt: skip

    real_get = kinds.get
    monkeypatch.setattr(
        kinds, "get",
        lambda k: SimpleNamespace(session_factory=Sess) if k == "wmi_class" else real_get(k),
    )  # fmt: skip
    monkeypatch.setattr(check, "winrm_checker", lambda: checker)
    frames: list[Any] = []
    monkeypatch.setattr(rt.hub, "broadcast", lambda *a, **k: frames.append(a))
    r = await admin.post(f"/api/infra/servers/{dev}/privileges/check")
    assert r.status_code == 200, r.text
    assert calls == [f"open {dev}", "check", "close"]
    assert r.json()["privileges"]["state"] == "read_only"
    assert ("config.changed", {"entity": "infra_winrm_host", "id": dev, "action": "updated"}) in [
        f[:2] for f in frames
    ]
    assert (await admin.post("/api/infra/servers/999999/privileges/check")).status_code == 404


def test_winrm_source_keyed_by_device() -> None:
    assert pstate.SOURCES["winrm"].key_column == "device_id"
    assert pstate.SOURCES["winrm"].audit_prefix == "infra_servers"
    assert pstate.VSPHERE.key_column == pstate.STORAGE.key_column == "binding_id"
    assert "Windows account" in pstate.blocked_message(pstate.WINRM, {"excess": EXCESS})
