"""[infra-S6] B9 defect (B11): `ExchangeOrg.queues` (owner item 24) and
`ExchangeOrg.certificates_expiring` (item 25) from what option A collects today, with no opt-in
(api.md § [infra-S6] `ExchangeOrg`; `infra/exchange/store.py`):

- the member servers' `exchange_server` `queues` sensor and `exchange_endpoints` certificate
  sensors are written through the **real writer** (`writer.apply_batch`), then read through
  `GET /api/infra/exchange/{binding_id}`;
- queues: `total` = delivery + submission + unreachable + poison, `poison` = the poison queue;
  a member without counter values falls back to option B's `cmdlet_queues` rows when stored,
  never both for one member;
- certificates: `days_left` at or below the item 25 warning (setting, binding param > 0, or the
  sensor's own override), soonest first; `subject_cn` the CN exactly as the probe reported it
  (the v2 endpoints' attributes-only set of each probe, synced by the same writer pass), null
  for a certificate without a CN; nothing else of the certificate in the answer;
- the statements on the request's own connection are the same for 3 and for 30 members."""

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
from netmon.models.infra import TemplateBinding
from netmon.templates import registry
from tests.conftest import make_device, requires_db

AT = "2026-12-04T10:00:00Z"
CERT_QUERIES = {"smtp_25": "smtp_25", "smtp_587": "smtp_587", "certificate_443": "tls_443"}


async def _x(rt: Any, sql: str, **p: Any) -> Any:
    async with rt.sessionmaker() as session:
        res = await session.execute(text(sql), p)
        out = list(res) if res.returns_rows else None
        await session.commit()
        return out


async def _bind(rt: Any, device_id: int, tid: str, **over: Any) -> dict[str, Any]:
    """A binding of the shipped template (its defaults, `over` params): snapshot, sets and
    sensors as the bind writes them (no remote call)."""
    t = registry.current().service_by_id[tid]
    params = {p["key"]: p.get("default") for p in t["params"]} | over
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


def _sensor_def(b: dict[str, Any], sid: str) -> dict[str, Any]:
    return next(x for x in b["snap"]["sensors"] if x["id"] == sid)


def _queues_item(srv: dict[str, Any], q: dict[str, float]) -> writer.WriteItem:
    row = {"Name": "_total", "AggregateDeliveryQueueLengthAllQueues": q["delivery"],
           "SubmissionQueueLength": q["submission"], "UnreachableQueueLength": q["unreachable"],
           "RetryMailboxDeliveryQueueLength": q.get("retry", 0), "PoisonQueueLength": q["poison"],
           "LargestDeliveryQueueLength": q.get("largest", 0)}  # fmt: skip
    res = CollectResult("j", "winrm", srv["device_id"], AT, AT, "ok",
                        results=[QueryResult("transport_queues", srv["id"], "ok", rows=[row])])  # fmt: skip
    t = writer.Target(srv["sensors"]["queues"], "sensor", "transport_queues", srv["id"],
                      _sensor_def(srv, "queues"))  # fmt: skip
    return writer.WriteItem(res, [t])


def _certs_item(
    ep: dict[str, Any], days: dict[str, int], no_cn: tuple[str, ...] = ()
) -> writer.WriteItem:
    """One `http` pass of the endpoints binding: the probes' rows as the `probe` kind returns
    them (the CN, the issuer, the SAN and the fingerprint are in the row)."""
    results, targets = [], []
    for sid, d in days.items():
        q = CERT_QUERIES[sid]
        row = {"banner_ok": 1, "banner_ms": 12, "starttls_offered": 1, "tls_ok": 1,
               "subject_cn": f"mail-{sid}.example.test", "issuer_cn": "QA Issuing CA", "days_left": d,
               "san": "autodiscover.example.test", "sha256": f"{ep['id']:08d}{sid}".ljust(64, "f"),
               "chain_ok": 1, "name_ok": 1}  # fmt: skip
        if sid in no_cn:
            row.pop("subject_cn")
        results.append(QueryResult(q, ep["id"], "ok", rows=[row]))
        targets.append(
            writer.Target(ep["sensors"][sid], "sensor", q, ep["id"], _sensor_def(ep, sid))
        )
    return writer.WriteItem(CollectResult("j", "http", ep["device_id"], AT, AT, "ok", results=results), targets)  # fmt: skip


@pytest.fixture
async def apps(rt: Any) -> AsyncIterator[None]:
    rt.features.values["infra_applications"] = True
    try:
        yield
    finally:
        rt.features.values.pop("infra_applications", None)


async def _org(rt: Any, admin: httpx.AsyncClient, name: str) -> dict[str, Any]:
    dev = await make_device(admin, name=f"org-{name}", host="192.0.2.70")
    org = await _bind(rt, dev["id"], "exchange_org")
    await _x(
        rt,
        "INSERT INTO infra_exchange_orgs (binding_id, org_name) VALUES (:b, 'QA-Org')",
        b=org["id"],
    )
    return org


async def _member(
    rt: Any, admin: httpx.AsyncClient, org: dict[str, Any], name: str, **ep_params: Any
) -> dict[str, Any]:
    dev = await make_device(admin, name=name, host=f"{name.lower()}.example.test")
    srv = await _bind(rt, dev["id"], "exchange_server")
    ep = await _bind(rt, dev["id"], "exchange_endpoints", **ep_params)
    await _x(rt, "INSERT INTO infra_relations (from_device_id, kind, to_device_id, source, binding_id) "
             "VALUES (:s, 'member_of', :o, 'ldap', :b)", s=dev["id"], o=org["device_id"], b=org["id"])  # fmt: skip
    return {"device": dev, "srv": srv, "ep": ep}


async def _cmdlet_queues(rt: Any, org: dict[str, Any], rows: list[tuple[str, str, int]]) -> None:
    """Option B's stored `cmdlet_queues` rows (what the opt-in would have collected)."""
    sid = (await _x(rt, "SELECT id FROM infra_instance_sets WHERE binding_id = :b AND set_key = 'cmdlet_queues'",
                    b=org["id"]))[0].id  # fmt: skip
    for server, queue, count in rows:
        ident = f"{server}\\{queue}"
        attrs = {"server": server, "DeliveryType": "x", "Status": "Ready", "MessageCount": count}
        await _x(rt, "INSERT INTO infra_instances (set_id, key, label, attributes, present, first_seen, "
                 "last_seen) VALUES (:s, :k, :k, CAST(:a AS jsonb), true, now(), now())",
                 s=sid, k=ident, a=json.dumps(attrs))  # fmt: skip


async def _get(rt: Any, admin: httpx.AsyncClient, bid: int) -> tuple[dict[str, Any], int]:
    """The organisation and the number of statements run on the request's own connection."""
    seen: list[tuple[int, str]] = []

    def on(conn: Any, _cur: Any, stmt: str, *_a: Any) -> None:
        seen.append((id(conn.connection.dbapi_connection), stmt))

    await rt.drain()
    eng = rt.engine.sync_engine
    event.listen(eng, "before_cursor_execute", on)
    try:
        r = await admin.get(f"/api/infra/exchange/{bid}")
    finally:
        event.remove(eng, "before_cursor_execute", on)
    assert r.status_code == 200, r.text
    mine = {
        c
        for c, st in seen
        if "FROM infra_exchange_orgs" not in st and "LEFT JOIN infra_exchange_orgs o" in st
    }
    assert len(mine) == 1, "the page statement runs once, on the request's connection"
    own = [st for c, st in seen if c in mine]
    # the CN sets are read in the page's one set-rows statement, never on their own (the members
    # statement, `org.MEMBERS_SQL`, also looks at the `servers` set for the self member: once,
    # for every organisation of the page)
    sets_read = [st for st in own if "FROM infra_instance_sets" in st and "member_of" not in st]
    assert len(sets_read) == 1, own
    return r.json(), len(own)


@requires_db
async def test_queues_and_certificates_without_opt_in(
    rt: Any, admin: httpx.AsyncClient, apps: None
) -> None:
    org = await _org(rt, admin, "l1")
    a = await _member(rt, admin, org, "QA-EXA-01")
    b = await _member(rt, admin, org, "QA-EXB-01", cert_warning_days=100)  # the binding's param
    c = await _member(rt, admin, org, "QA-EXC-01")
    d = await _member(rt, admin, org, "QA-EXD-01")  # nothing collected yet
    # C's 443 sensor has its own override (the F0 per-sensor threshold): warning below 5 days
    await _x(rt, "UPDATE sensor_channels SET warning_min = 5 WHERE sensor_id = :i AND key = 'days_left'",
             i=c["ep"]["sensors"]["certificate_443"])  # fmt: skip
    await writer.apply_batch(rt, [
        _queues_item(a["srv"], {"delivery": 7, "submission": 2, "unreachable": 1, "retry": 3, "largest": 5, "poison": 4}),
        _queues_item(c["srv"], {"delivery": 0, "submission": 0, "unreachable": 0, "poison": 0}),
        # settings: warning 60, down 14 (item 25 defaults)
        _certs_item(a["ep"], {"smtp_25": 60, "smtp_587": 10, "certificate_443": 90}),
        _certs_item(b["ep"], {"smtp_25": 200, "certificate_443": 90}),
        _certs_item(c["ep"], {"certificate_443": 30, "smtp_25": 61}, no_cn=("smtp_25",)),
    ])  # fmt: skip
    # the sensors themselves follow the same bounds (strictly below the warning turns yellow)
    st = {r.id: r.status for r in await _x(rt, "SELECT id, status FROM sensors WHERE id = ANY(:i)", i=[
        a["ep"]["sensors"]["smtp_587"], b["ep"]["sensors"]["certificate_443"], c["ep"]["sensors"]["certificate_443"]])}  # fmt: skip
    assert st == {a["ep"]["sensors"]["smtp_587"]: "down", b["ep"]["sensors"]["certificate_443"]: "warning",
                  c["ep"]["sensors"]["certificate_443"]: "up"}  # fmt: skip
    # option B rows are absent (no opt-in): the counters alone
    item, _ = await _get(rt, admin, org["id"])
    assert item["cmdlets"]["opt_in"] is False
    assert item["queues"] == [
        {"device_id": a["device"]["id"], "total": 14, "poison": 4},
        {"device_id": c["device"]["id"], "total": 0, "poison": 0},
    ]
    assert item["certificates_expiring"] == [
        {"device_id": a["device"]["id"], "port": 587, "days_left": 10, "subject_cn": "mail-smtp_587.example.test"},
        {"device_id": a["device"]["id"], "port": 25, "days_left": 60, "subject_cn": "mail-smtp_25.example.test"},  # at the warning
        {"device_id": b["device"]["id"], "port": 443, "days_left": 90, "subject_cn": "mail-certificate_443.example.test"},  # param 100
    ]  # fmt: skip
    # the setting moves: the next read follows it (no rebind, no new collection)
    assert (
        await admin.put("/api/settings", json={"infra_exchange_cert_warning_days": 61})
    ).status_code == 200
    try:
        item, _ = await _get(rt, admin, org["id"])
        got = {(x["device_id"], x["port"]): x["subject_cn"] for x in item["certificates_expiring"]}
        cid = c["device"]["id"]
        assert (cid, 443) not in got  # the sensor's own override wins
        assert got[(cid, 25)] is None  # a certificate without a CN
    finally:
        await admin.put("/api/settings", json={"infra_exchange_cert_warning_days": 60})
    # option B's rows when stored: only for members without counter values, never twice
    await _cmdlet_queues(rt, org, [("QA-EXA-01", "Submission", 50), ("QA-EXD-01", "Submission", 3),
                                   ("QA-EXD-01", "Poison", 2), ("qa-exd-01", "contoso.example", 4)])  # fmt: skip
    item, _ = await _get(rt, admin, org["id"])
    assert item["queues"] == [
        {"device_id": a["device"]["id"], "total": 14, "poison": 4},
        {"device_id": c["device"]["id"], "total": 0, "poison": 0},
        {"device_id": d["device"]["id"], "total": 9, "poison": 2},
    ]
    text_ = json.dumps(item)
    assert "subject_cn" not in json.dumps(item["queues"])
    assert (
        "QA Issuing CA" not in text_ and "autodiscover.example" not in text_ and "ffff" not in text_
    )


@requires_db
async def test_statements_constant_3_vs_30_members(
    rt: Any, admin: httpx.AsyncClient, apps: None
) -> None:
    org = await _org(rt, admin, "l2")

    async def grow(n: int, start: int) -> None:
        batch = []
        for i in range(start, start + n):
            m = await _member(rt, admin, org, f"QA-EXN-{i:02d}")
            batch.append(
                _queues_item(
                    m["srv"], {"delivery": i, "submission": 0, "unreachable": 0, "poison": 1}
                )
            )
            batch.append(
                _certs_item(m["ep"], {"smtp_25": 5, "smtp_587": 10, "certificate_443": 20})
            )
        await writer.apply_batch(rt, batch)

    await grow(3, 0)
    small, n_small = await _get(rt, admin, org["id"])
    assert len(small["queues"]) == 3 and len(small["certificates_expiring"]) == 9
    await grow(27, 3)
    big, n_big = await _get(rt, admin, org["id"])
    assert len(big["queues"]) == 30 and len(big["certificates_expiring"]) == 90
    assert all(x["subject_cn"] for x in big["certificates_expiring"])
    assert n_big == n_small, (n_small, n_big)
