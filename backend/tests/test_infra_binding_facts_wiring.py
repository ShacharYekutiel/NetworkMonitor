"""[infra-S4] S4-04 wiring of the template-declared binding facts (`facts: [{fact, query, op}]`):
the planner runs a query named in `facts` every 3600 s even when no sensor or set reads it; the
batch writer sets the binding's `detected_facts` from that query's result in the batch's
transaction (`bindings.facts.facts_from`), writing only on a change, and an error, a timeout or
a truncated result never flips a fact to false — end to end through `writer.apply_batch`."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from sqlalchemy import event, text

from netmon.infra.collector import writer as fw
from netmon.infra.collector.interface import CollectResult, DeviceRef, QueryResult
from netmon.infra.collector.runtime import FACTS_INTERVAL_S, plan_binding
from tests.conftest import make_device, requires_db


def _snapshot(tid: str) -> dict[str, Any]:
    from netmon.infra.bindings import resolve
    from netmon.templates import registry

    # build only: install() would replace the process-wide library (and user_dir) for later tests
    t = registry.build(registry.BUILTIN_DIR, None).service_by_id[tid]
    params = {p["key"]: p.get("default") for p in t["params"]}
    return resolve.resolve(t, params)


def test_planner_runs_the_facts_query() -> None:
    snap = _snapshot("windows_server")
    assert snap["facts"][0]["query"] == "cluster_probe"
    b = SimpleNamespace(
        id=7, resolved=snap, variant_choice={"cluster_probe": 0}, detected_version="10.0"
    )
    units = plan_binding(b, [], DeviceRef(1, "srv", "192.0.2.1"))
    by_q = {u.query.query_id: u for u in units}
    u = by_q["cluster_probe"]  # no sensor or set reads it
    assert (u.interval_s, u.targets, u.query.kind) == (FACTS_INTERVAL_S, [], "service_state")
    assert FACTS_INTERVAL_S == 3600
    # without a variant for the version nothing runs (as every other query)
    b.variant_choice = {}
    assert "cluster_probe" not in {
        u.query.query_id for u in plan_binding(b, [], DeviceRef(1, "srv", "h"))
    }
    # a template without `facts`: no extra unit
    app = SimpleNamespace(id=8, resolved=_snapshot("windows_app_generic"), variant_choice={},
                          detected_version=None)  # fmt: skip
    assert "cluster_probe" not in {
        u.query.query_id for u in plan_binding(app, [], DeviceRef(1, "srv", "h"))
    }


@pytest.fixture
async def servers(rt: Any, admin: httpx.AsyncClient) -> Any:
    rt.features.values["infra_servers"] = True
    try:
        yield admin
    finally:
        rt.features.values.pop("infra_servers", None)


async def _facts(rt: Any, bid: int) -> Any:
    async with rt.sessionmaker() as s:
        return (
            await s.execute(
                text("SELECT detected_facts FROM template_bindings WHERE id = :i"), {"i": bid}
            )  # fmt: skip
        ).scalar_one()


@requires_db
async def test_writer_sets_the_fact_and_errors_never_flip_it(
    rt: Any, servers: httpx.AsyncClient
) -> None:
    admin = servers
    d = await make_device(admin, name="node-a", host="192.0.2.90", infra_kind="server")
    r = await admin.post(f"/api/devices/{d['id']}/bindings", json={"template_id": "windows_server"})
    assert r.status_code == 201, r.text
    bid = int(r.json()["id"])
    async with rt.sessionmaker() as s:
        await s.execute(
            text("UPDATE template_bindings SET detected_facts = CAST(:f AS jsonb) WHERE id = :i"),
            {"f": '{"platform": "3"}', "i": bid},
        )
        await s.commit()
    at = datetime.now(UTC).isoformat()
    updates: list[int] = []

    def count(_c: Any, _cur: Any, stmt: str, *_a: Any) -> None:
        if stmt.lstrip().upper().startswith("UPDATE TEMPLATE_BINDINGS SET DETECTED_FACTS"):
            updates[-1] += 1

    async def collect(status: str, rows: int = 0, truncated: bool = False) -> Any:
        q = QueryResult("cluster_probe", bid, status, rows=[{"Name": "ClusSvc"}] * rows,  # type: ignore[arg-type]
                        truncated=truncated)  # fmt: skip
        other = QueryResult("os", bid, "ok", rows=[{"Caption": "x"}])
        outcome = "ok" if status == "ok" else "partial"
        res = CollectResult("j", "winrm", d["id"], at, at, outcome, results=[q, other])  # type: ignore[arg-type]
        updates.append(0)
        await fw.apply_batch(rt, [fw.WriteItem(result=res, targets=[])])
        return await _facts(rt, bid)

    eng = rt.engine.sync_engine
    event.listen(eng, "before_cursor_execute", count)
    try:
        assert await collect("ok", rows=1) == {"platform": "3", "cluster_member": True}
        assert updates[-1] == 1
        for status in ("error", "timeout", "denied", "not_present"):
            assert await collect(status) == {"platform": "3", "cluster_member": True}, status
            assert updates[-1] == 0
        assert await collect("ok", rows=0, truncated=True) == {"platform": "3",
                                                               "cluster_member": True}  # fmt: skip
        assert await collect("ok", rows=1) == {"platform": "3", "cluster_member": True}
        assert updates[-1] == 0  # unchanged: not written
        assert await collect("ok", rows=0) == {"platform": "3", "cluster_member": False}
        assert updates[-1] == 1
        assert await collect("timeout") == {"platform": "3", "cluster_member": False}
    finally:
        event.remove(eng, "before_cursor_execute", count)


@requires_db
async def test_error_first_leaves_the_fact_absent(rt: Any, servers: httpx.AsyncClient) -> None:
    admin = servers
    d = await make_device(admin, name="node-b", host="192.0.2.91", infra_kind="server")
    r = await admin.post(f"/api/devices/{d['id']}/bindings", json={"template_id": "windows_server"})
    assert r.status_code == 201, r.text
    bid = int(r.json()["id"])
    before = await _facts(rt, bid)
    at = datetime.now(UTC).isoformat()
    q = QueryResult("cluster_probe", bid, "error", message="boom")
    res = CollectResult("j", "winrm", d["id"], at, at, "failed", results=[q])
    await fw.apply_batch(rt, [fw.WriteItem(result=res, targets=[])])
    after = await _facts(rt, bid)
    assert after == before and "cluster_member" not in (after or {})
