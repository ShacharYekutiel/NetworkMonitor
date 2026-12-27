"""[infra-S6] helpers of the Exchange organisation tests (bindings and rows written as a
collection writes them). [1.11 stage D] owner H1: the organisation card
(`GET /api/infra/exchange/{binding_id}`) whose queues and expiring certificates these tests
read is removed, and its tests with it; the sensors themselves are collected as before."""

# ruff: noqa: E501  (fixture rows read best one per line)
from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.infra.bindings import resolve
from netmon.infra.bindings import service as bsvc
from netmon.infra.collector import writer
from netmon.infra.collector.interface import CollectResult, QueryResult
from netmon.models.infra import TemplateBinding
from netmon.templates import registry
from tests.conftest import make_device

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
