"""[infra-S2] S2-07 storage sources and their privilege state (api.md § [infra-S2] Endpoints;
data-model § `infra_storage_sources`), fed the way the session pool feeds it (a collection result
whose `facts["privileges"]` holds a check that ran; `excess` not accepted → failed with
`excess_privileges`). The ONTAP reader itself is S2-04 (mock-driven tests come with it).

- every route `409 feature_disabled` while OFF, before any validation;
- `excess` → blocked (collection state, status text, stale, mark `excess_privileges`); accept with
  a wrong digest → `409 privileges_changed`, without the literal → `422`; accept → mark
  `excess_privileges_accepted`; a subset keeps the acceptance; a new right blocks again; withdraw
  → blocked at once; protection OFF → warning only; `unknown` → `privileges_unknown`;
- `excess` only for admins; `notes`; `SetCap[]`; `422 not_storage_binding`;
- the runtime's gate keyed by source (check-only job when due, else the blocked result);
- the tree's statement count is the same with the storage source table read as well."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from sqlalchemy import event, text

from netmon.infra.collector import writer as fw
from netmon.infra.collector.interface import CollectError, CollectResult
from netmon.infra.collector.runtime import InfraCollector
from netmon.infra.privileges import state as pstate
from tests.conftest import make_device, requires_db

pytestmark = requires_db


def _report(st: str, *entries: str, notes: list[str] | None = None) -> dict[str, Any]:
    ex = [{"privilege": e, "entities": ["http"], "more": 0} for e in sorted(entries)]
    digest = hashlib.sha256("\n".join(sorted(entries)).encode()).hexdigest() if entries else None
    return {
        "state": st,
        "method": "ontap_role" if st != "unknown" else "none",
        "excess": ex,
        "digest": digest,
        "checked_at": datetime.now(UTC).isoformat(),
        "notes": notes or [],
        "account": {"scope": "cluster", "svm": None},
        "cluster": {"name": "cluster1", "uuid": "1234-uuid"},
    }


@pytest.fixture
async def storage(rt: Any, admin: httpx.AsyncClient) -> AsyncIterator[httpx.AsyncClient]:
    await admin.put("/api/settings", json={"feature_audit_enabled": True})
    rt.features.values["infra_storage"] = True
    try:
        yield admin
    finally:
        rt.features.values.pop("infra_storage", None)
        await admin.put("/api/settings", json={"infra_block_excess_privileges": True})


async def _bind(rt: Any, admin: httpx.AsyncClient, name: str) -> dict[str, int]:
    d = await make_device(admin, name=name)
    async with rt.sessionmaker() as s:
        b = (
            await s.execute(
                text(
                    "INSERT INTO template_bindings (device_id, template_id, template_version, "
                    "template_source, resolved, resolved_digest) VALUES (:d, 'netapp_ontap', 1, "
                    "'builtin', '{}', repeat('a', 64)) RETURNING id"
                ),
                {"d": d["id"]},
            )
        ).scalar_one()
        await s.commit()
    return {"device": d["id"], "binding": int(b)}


async def _feed(rt: Any, ids: dict[str, int], rep: dict[str, Any], accepted: str | None) -> None:
    """What the session pool sends for a job whose check ran (S1-09's contract for storage)."""
    blocking = pstate.blocking(rep, accepted, bool(rt.storage_protection))
    at = datetime.now(UTC).isoformat()
    err = (
        CollectError("privileges", "excess_privileges", pstate.blocked_message(pstate.STORAGE, rep))
        if blocking
        else None
    )
    res = CollectResult(
        "j",
        "storage_api",
        ids["device"],
        at,
        at,
        "failed" if blocking else "ok",
        error=err,
        facts={"privileges": {**rep, "checked": True}},
    )
    await fw.apply_batch(rt, [fw.WriteItem(result=res, targets=[])])
    await rt.drain()


async def _src(admin: httpx.AsyncClient, bid: int) -> dict[str, Any]:
    r = await admin.get(f"/api/infra/storage/{bid}")
    assert r.status_code == 200, r.text
    return r.json()


async def _marks(admin: httpx.AsyncClient, device_id: int) -> list[str]:
    return (await admin.get(f"/api/devices/{device_id}")).json().get("infra_warnings", [])


async def _audit(admin: httpx.AsyncClient) -> list[str]:
    rows = (await admin.get("/api/audit", params={"entity_type": "device"})).json()["items"]
    return [r["action"] for r in rows]


async def test_no_area_gate(rt: Any, admin: httpx.AsyncClient) -> None:
    """[1.11 stage D] no area toggle: the routes reach their own validation."""
    for method, path, body, code in (
        ("GET", "/api/infra/storage", None, 200),
        ("GET", "/api/infra/storage/not-an-int", None, 422),
        ("POST", "/api/infra/storage/999999/privileges/check", None, 404),
        ("POST", "/api/infra/storage/x/privileges/accept", {"digest": "nope"}, 422),
        ("DELETE", "/api/infra/storage/999999/privileges/accept", None, 404),
    ):
        r = await admin.request(method, path, json=body)
        assert r.status_code == code, (method, path, r.text)


async def test_block_accept_subset_new_right_withdraw(
    rt: Any, storage: httpx.AsyncClient, viewer: httpx.AsyncClient
) -> None:
    admin = storage
    rt.storage_protection = True
    ids = await _bind(rt, admin, "ontap1")
    bid = ids["binding"]
    rep = _report("excess", "role admin (predefined)", "role x: /api/storage/volumes all")
    await _feed(rt, ids, rep, None)
    src = await _src(admin, bid)
    assert src["privileges"]["state"] == "excess" and src["privileges"]["blocking"] is True
    assert src["stale"] is True and src["collection"]["state"] == "blocked"
    assert src["account"] == {"scope": "cluster", "svm": None}
    assert src["cluster"]["name"] == "cluster1" and src["vendor"] == "netapp"
    assert await _marks(admin, ids["device"]) == ["excess_privileges"]
    assert "infra_storage.blocked" in await _audit(admin)
    # a viewer sees no entries
    v = (await viewer.get(f"/api/infra/storage/{bid}")).json()
    assert v["privileges"]["excess"] == [] and v["privileges"]["state"] == "excess"
    # accept: the literal is required, a wrong digest is refused
    url = f"/api/infra/storage/{bid}/privileges/accept"
    r = await admin.post(url, json={"digest": rep["digest"]})
    assert r.status_code == 422
    r = await admin.post(url, json={"digest": "c" * 64, "confirm": "accept_risk"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "privileges_changed"
    r = await admin.post(url, json={"digest": rep["digest"], "confirm": "accept_risk"})
    assert r.status_code == 200, r.text
    assert r.json()["risk"]["accepted"] is True and r.json()["risk"]["current"] is True
    assert r.json()["privileges"]["blocking"] is False
    assert await _marks(admin, ids["device"]) == ["excess_privileges_accepted"]
    # a subset keeps the acceptance (system audit, reason subset)
    sub = _report("excess", "role admin (predefined)")
    await _feed(rt, ids, sub, sub["digest"])
    src = await _src(admin, bid)
    assert src["risk"]["digest"] == sub["digest"] and src["privileges"]["blocking"] is False
    # a new right blocks again
    more = _report("excess", "role admin (predefined)", "role y: /api/cluster all")
    await _feed(rt, ids, more, None)
    src = await _src(admin, bid)
    assert src["privileges"]["blocking"] is True and src["risk"]["current"] is False
    assert await _marks(admin, ids["device"]) == ["excess_privileges"]
    # accept again, then withdraw: blocked at once
    r = await admin.post(url, json={"digest": more["digest"], "confirm": "accept_risk"})
    assert r.status_code == 200
    r = await admin.delete(url)
    assert r.status_code == 200 and r.json()["risk"]["accepted"] is False
    assert r.json()["collection"]["state"] == "blocked"
    assert r.json()["privileges"]["blocking"] is True
    acts = await _audit(admin)
    assert "infra_storage.risk_accept" in acts and "infra_storage.risk_withdraw" in acts


async def test_protection_off_unknown_and_notes(rt: Any, storage: httpx.AsyncClient) -> None:
    admin = storage
    ids = await _bind(rt, admin, "ontap2")
    await admin.put("/api/settings", json={"infra_block_excess_privileges": False})
    rt.storage_protection = False
    await _feed(rt, ids, _report("excess", "role admin (predefined)"), None)
    src = await _src(admin, ids["binding"])
    assert src["privileges"]["blocking"] is False and src["collection"]["state"] == "ok"
    assert await _marks(admin, ids["device"]) == ["excess_privileges"]  # warning only
    await _feed(rt, ids, _report("unknown"), None)
    assert await _marks(admin, ids["device"]) == ["privileges_unknown"]
    await _feed(rt, ids, _report("read_only", notes=["broad_read", "not_a_note"]), None)
    src = await _src(admin, ids["binding"])
    assert src["privileges"]["notes"] == ["broad_read"] and await _marks(admin, ids["device"]) == []


async def test_not_storage_binding_and_caps(rt: Any, storage: httpx.AsyncClient) -> None:
    admin = storage
    ids = await _bind(rt, admin, "ontap3")
    d = await make_device(admin, name="vc9")
    async with rt.sessionmaker() as s:
        other = (
            await s.execute(
                text(
                    "INSERT INTO template_bindings (device_id, template_id, template_version, "
                    "template_source, resolved, resolved_digest) VALUES (:d, 'vmware_vcenter', 1, "
                    "'builtin', '{}', repeat('a', 64)) RETURNING id"
                ),
                {"d": d["id"]},
            )
        ).scalar_one()
        for key, capped, result in (
            ("volumes", True, {"capped": 3}),
            ("luns", False, {"error": "the answer was cut at infra_query_max_rows: no ..."}),
            ("disks", False, {}),
        ):
            await s.execute(
                text(
                    "INSERT INTO infra_instance_sets (binding_id, device_id, set_key, "
                    "max_instances, missing_policy, capped, last_sync_result) VALUES "
                    "(:b, :d, :k, 2, 'alert', :c, CAST(:r AS jsonb))"
                ),
                {
                    "b": ids["binding"],
                    "d": ids["device"],
                    "k": key,
                    "c": capped,
                    "r": json.dumps(result),
                },  # fmt: skip
            )
        await s.commit()
    r = await admin.get(f"/api/infra/storage/{other}")
    assert r.status_code == 422 and r.json()["error"]["code"] == "not_storage_binding"
    assert (await admin.get("/api/infra/storage/999999")).status_code == 404
    src = await _src(admin, ids["binding"])
    caps = {(c["set"], c["limit"]): c for c in src["capped"]}
    vol = caps[("volumes", "set_max")]
    assert (vol["matching"], vol["max_instances"], vol["setting"]) == (
        3,
        2,
        "infra_set_max_instances",
    )
    assert vol["set_id"] is not None and vol["ceiling"] == 500
    lun = caps[("luns", "query_rows")]
    assert lun["matching"] is None and lun["setting"] == "infra_query_max_rows"
    assert len(caps) == 2 and src["counts"] == {"disks": 0, "luns": 0, "volumes": 0}
    items = (await admin.get("/api/infra/storage")).json()["items"]
    assert [i["binding_id"] for i in items] == [ids["binding"]]


async def test_runtime_gate_keyed_by_source(rt: Any, storage: httpx.AsyncClient) -> None:
    admin = storage
    rt.storage_protection = True
    ids = await _bind(rt, admin, "ontap4")
    rep = _report("excess", "role admin (predefined)")
    await _feed(rt, ids, rep, None)
    now = [1000.0]
    c = InfraCollector(rt, clock=lambda: now[0])
    gk = (ids["device"], "storage_api")
    facts, short = await c._privilege_gate(gk)  # noqa: SLF001
    assert short is None and facts["check_only"] is True and facts["block"] is True
    facts, short = await c._privilege_gate(gk)  # noqa: SLF001 - before the interval
    assert short is not None and short.error.cls == "excess_privileges"
    assert "ONTAP account" in short.error.message
    c.force_privilege_check(ids["device"], "storage_api")
    facts, short = await c._privilege_gate(gk)  # noqa: SLF001
    assert short is None and facts["check_only"] is True and facts["force"] is True
    assert c._privilege_due.get(ids["device"]) is None  # noqa: SLF001 - S1's key untouched


async def test_accept_during_a_writer_report_is_kept(
    rt: Any, storage: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """QA (e2e i19, release-1.9 CI): an acceptance committed while the writer stores a check's
    report — read the row, [accept commits], write the row — was overwritten with the acceptance
    the writer had read (none): collection ran once ("ok"), then the source was blocked again with
    no acceptance left. The writer's read now locks the row: the accept waits for the report,
    then stores its digest."""
    from netmon.infra.privileges import store as pstore

    admin = storage
    rt.storage_protection = True
    ids = await _bind(rt, admin, "ontap-race")
    bid = ids["binding"]
    rep = _report("excess", "role admin (predefined)")
    await _feed(rt, ids, rep, None)
    url = f"/api/infra/storage/{bid}/privileges/accept"
    real = pstore.source_row
    accept: asyncio.Task[httpx.Response] | None = None

    async def accept_between_read_and_write(*a: Any, **kw: Any) -> Any:
        nonlocal accept
        row = await real(*a, **kw)
        if accept is None:  # the writer's read; the accept's own read passes through
            accept = asyncio.create_task(
                admin.post(url, json={"digest": rep["digest"], "confirm": "accept_risk"})
            )
            await asyncio.wait({accept}, timeout=1.0)  # done unless it waits for this row
        return row

    monkeypatch.setattr(pstore, "source_row", accept_between_read_and_write)
    await _feed(rt, ids, rep, None)  # the forced check-only job's report (accepted: none yet)
    monkeypatch.setattr(pstore, "source_row", real)
    assert accept is not None
    r = await accept
    assert r.status_code == 200, r.text
    src = await _src(admin, bid)
    assert src["risk"]["accepted"] is True, src["risk"]
    assert src["risk"]["current"] is True and src["privileges"]["blocking"] is False


async def test_tree_statement_count_unchanged(
    rt: Any, storage: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from netmon.infra.bindings import service as svc

    admin = storage
    # [1.11 stage D] the tree reads the marks while infrastructure is in use (the collector's
    # plan, which this test does not run)
    monkeypatch.setattr(svc, "infra_in_use", lambda _rt: True)
    ids = await _bind(rt, admin, "ontap5")
    rt.storage_protection = True
    await _feed(rt, ids, _report("excess", "role admin (predefined)"), None)
    stmts: list[str] = []

    def count(conn: Any, cursor: Any, statement: str, *a: Any) -> None:
        task = asyncio.current_task()
        if task is None or not task.get_name().startswith("netmon-"):
            stmts.append(statement)

    async def measured() -> tuple[int, Any]:
        stmts.clear()
        eng = rt.engine.sync_engine
        event.listen(eng, "before_cursor_execute", count)
        try:
            r = await admin.get("/api/tree")
        finally:
            event.remove(eng, "before_cursor_execute", count)
        return len(stmts), r.json()

    rt.features.values["infra_virtualization"] = True
    try:
        both, tree = await measured()
        rt.features.values.pop("infra_storage", None)
        vsphere_only, _ = await measured()
    finally:
        rt.features.values.pop("infra_virtualization", None)
        rt.features.values["infra_storage"] = True
    assert both == vsphere_only, (both, vsphere_only)
    dumped = json.dumps(tree)
    assert re.search(r'"infra_warnings": \["excess_privileges"\]', dumped), dumped[:500]
