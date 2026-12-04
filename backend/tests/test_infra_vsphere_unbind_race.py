"""[infra-S1] QA defect D1: deleting a vCenter binding (`devices=delete`) while the collector's
batch is writing its inventory deadlocked (`DELETE FROM devices` against the writer's
`infra_objects` / `infra_collection_state` writes; about one run in two).

The fix is a lock order: the writer's batch takes `FOR KEY SHARE` on its vSphere source binding
rows first (`inventory.locks.share_sources`), and the delete takes `FOR UPDATE` on the binding
before it touches anything. The delete then waits for the batch, and a batch that starts after
the delete finds the binding gone and writes no inventory.

The test pauses the writer right after its batch locked its sensors (one on a host device, as
a via-binding's sensor is), then starts the delete. Without the lock order, the delete locks the
host device row and waits for that sensor (cascade), while the writer, resumed, needs the device
row (its host object upsert references it): a deadlock."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.infra.collector import writer as fw
from netmon.infra.collector.interface import CollectResult, InventoryChange, InventoryDelta
from netmon.runtime import Runtime
from tests.conftest import default_group_id, make_sensor, requires_db
from tests.test_infra_vsphere_hosts import _count, _vc, feed, host, virt  # noqa: F401

pytestmark = requires_db


async def test_delete_while_the_inventory_is_written(
    rt: Runtime,
    virt: httpx.AsyncClient,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    admin = virt
    lab = await _vc(rt, admin, "VC-race")
    gid = await default_group_id(admin)
    t0 = datetime.now(UTC) - timedelta(minutes=5)
    objs = [host(f"h-{i}", f"race-esx{i}") for i in range(3)]
    await feed(rt, lab["vc"], InventoryDelta(full=True, added=objs, counts={"host": 3}), t0)
    r = await admin.post(
        f"/api/infra/vsphere/{lab['binding']}/hosts/confirm",
        json={"group_id": gid, "auto_add": True},
    )
    assert r.json()["created"] == 3, r.text
    # the via-bindings' collection state rows exist (the writer mirrors the vCenter's)
    async with rt.sessionmaker() as s:
        await s.execute(
            text(
                "INSERT INTO infra_collection_state (device_id, source, state) "
                "VALUES (:d, 'vsphere', 'ok') ON CONFLICT DO NOTHING"
            ),
            {"d": lab["vc"]},
        )
        await s.commit()

    did = await _count(rt, "SELECT id FROM devices WHERE name = 'race-esx0'")
    sid = (await make_sensor(admin, did, "ping", name="Ping"))["id"]

    paused, release = asyncio.Event(), asyncio.Event()
    from netmon.infra.sets import executor as sets_exec

    real_process = sets_exec.process

    async def slow_process(*a: Any, **kw: Any) -> Any:
        paused.set()
        await release.wait()  # the batch holds its sensors' locks here
        return await real_process(*a, **kw)

    monkeypatch.setattr(sets_exec, "process", slow_process)
    changed = [InventoryChange(f"h-{i}", {"maintenance": True}) for i in range(3)]
    at = t0 + timedelta(minutes=1)
    res = CollectResult(
        "j",
        "vsphere",
        lab["vc"],
        at.isoformat(),
        at.isoformat(),
        "ok",
        inventory=InventoryDelta(full=False, changed=changed),
    )
    writer = asyncio.create_task(
        fw.apply_batch(rt, [fw.WriteItem(result=res, targets=[fw.Target(sid, "status", None)])])
    )
    await asyncio.wait_for(paused.wait(), 10)
    delete = asyncio.create_task(
        admin.delete(
            f"/api/bindings/{lab['binding']}", params={"sensors": "delete", "devices": "delete"}
        )
    )
    await asyncio.sleep(0.5)  # the delete reaches its first lock
    release.set()
    done = await asyncio.wait_for(asyncio.gather(writer, delete, return_exceptions=True), 30)
    assert not isinstance(done[0], BaseException), done[0]
    assert not isinstance(done[1], BaseException), done[1]
    assert done[1].status_code == 204, done[1].text
    assert await _count(rt, "SELECT count(*) FROM devices WHERE name LIKE 'race-esx%'") == 0
    assert (
        await _count(rt, "SELECT count(*) FROM template_bindings WHERE id = :b", b=lab["binding"])
        == 0
    )
    # a batch arriving after the delete: no inventory written, no error
    monkeypatch.setattr(sets_exec, "process", real_process)
    await feed(
        rt, lab["vc"], InventoryDelta(full=False, changed=changed), t0 + timedelta(minutes=2)
    )
    assert await _count(rt, "SELECT count(*) FROM infra_objects WHERE binding_id = :b",
                        b=lab["binding"]) == 0  # fmt: skip


def _vm(ref: str, name: str) -> Any:
    from netmon.infra.collector.interface import InventoryObject

    return InventoryObject(
        ref=ref, type="vm", name=name, attributes={"power": "on", "host_ref": "h-0"}
    )


async def test_delete_while_a_promotion_runs(
    rt: Runtime,
    virt: httpx.AsyncClient,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The promotion (manual or by rule) takes the same KEY SHARE lock first: the delete waits
    for it; a promotion after the delete stops cleanly (its objects are gone)."""
    from netmon.infra.inventory import promote as pm
    from netmon.infra.inventory import writer as iw

    admin = virt
    lab = await _vc(rt, admin, "VC-prom")
    gid = await default_group_id(admin)
    t0 = datetime.now(UTC) - timedelta(minutes=5)
    objs = [host("h-0", "prom-esx0"), _vm("vm-1", "prom-vm1"), _vm("vm-2", "prom-vm2")]
    await feed(rt, lab["vc"], InventoryDelta(full=True, added=objs, counts={"vm": 2}), t0)
    ids = {
        r: await _count(
            rt,
            "SELECT id FROM infra_objects WHERE binding_id = :b AND ref = :r",
            b=lab["binding"],
            r=r,
        )  # fmt: skip
        for r in ("vm-1", "vm-2")
    }
    # vm-1 promoted already: the delete has a created device to delete
    r = await admin.post(
        "/api/infra/objects/promote",
        json={"object_ids": [ids["vm-1"]], "group_id": gid, "templates": [], "add_ping": False,
              "dry_run": False},
    )  # fmt: skip
    assert r.status_code in (200, 201), r.text

    paused, release = asyncio.Event(), asyncio.Event()
    real_sync = iw.sync_relations

    async def slow_sync(*a: Any, **kw: Any) -> Any:
        paused.set()
        await release.wait()  # the promotion holds its object row and new device here
        return await real_sync(*a, **kw)

    monkeypatch.setattr(iw, "sync_relations", slow_sync)
    prom = asyncio.create_task(pm.promote(rt, pm.Request([ids["vm-2"]], gid, [], add_ping=False)))
    await asyncio.wait_for(paused.wait(), 10)
    delete = asyncio.create_task(
        admin.delete(
            f"/api/bindings/{lab['binding']}", params={"sensors": "delete", "devices": "delete"}
        )
    )
    await asyncio.sleep(0.5)
    release.set()
    done = await asyncio.wait_for(asyncio.gather(prom, delete, return_exceptions=True), 30)
    assert not isinstance(done[0], BaseException), done[0]
    assert not isinstance(done[1], BaseException), done[1]
    assert done[1].status_code == 204, done[1].text
    # both promoted VMs' devices were created by this vCenter: deleted with it
    assert await _count(rt, "SELECT count(*) FROM devices WHERE name LIKE 'prom-vm%'") == 0
    # a promotion after the delete: nothing to promote, no error
    monkeypatch.setattr(iw, "sync_relations", real_sync)
    res = await pm.promote(rt, pm.Request([ids["vm-2"]], gid, [], add_ping=False))
    assert res["created"] == [] and res["skipped"] == [
        {"object_id": ids["vm-2"], "reason": "not_found"}
    ]


async def test_delete_while_a_version_probe_stores(
    rt: Runtime,
    virt: httpx.AsyncClient,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """QA's i15 (second path): the delete holds the vCenter row and is about to delete the host
    devices (their via-bindings cascade); a via-binding's version probe then updates its row,
    whose foreign key re-check needs the vCenter row — a deadlock without the lock order. With
    it the probe waits for the source lock, finds the binding gone and stops (no exception)."""
    from netmon.infra.bindings import preview as pv
    from netmon.infra.collector.runtime import InfraCollector
    from netmon.infra.inventory import hosts as inv_hosts

    admin = virt
    lab = await _vc(rt, admin, "VC-probe")
    gid = await default_group_id(admin)
    t0 = datetime.now(UTC) - timedelta(minutes=5)
    objs = [host(f"p-{i}", f"probe-esx{i}") for i in range(2)]
    await feed(rt, lab["vc"], InventoryDelta(full=True, added=objs, counts={"host": 2}), t0)
    r = await admin.post(
        f"/api/infra/vsphere/{lab['binding']}/hosts/confirm",
        json={"group_id": gid, "auto_add": True},
    )
    assert r.json()["created"] == 2, r.text
    via = await _count(
        rt,
        "SELECT min(id) FROM template_bindings WHERE via_binding_id = :b",
        b=lab["binding"],
    )

    from netmon.infra.bindings import version as ver

    async def instant_probe(*a: Any, **kw: Any) -> Any:
        # a detected version: the store reads the support context (an autoflush, so the row is
        # updated twice in the transaction and the second update re-checks its foreign keys)
        v, txt = ver.parse_detected("8.0.3", "dotted")
        return pv.ProbeOutcome(version=v, text=txt, status="supported", variant_choice={"x": None})

    monkeypatch.setattr(pv, "probe_version", instant_probe)
    holding, release = asyncio.Event(), asyncio.Event()
    real_plan = inv_hosts.unbind_plan

    async def slow_plan(*a: Any, **kw: Any) -> Any:
        holding.set()
        await release.wait()  # the delete holds the vCenter row here
        return await real_plan(*a, **kw)

    monkeypatch.setattr(inv_hosts, "unbind_plan", slow_plan)
    delete = asyncio.create_task(
        admin.delete(
            f"/api/bindings/{lab['binding']}", params={"sensors": "delete", "devices": "delete"}
        )
    )
    await asyncio.wait_for(holding.wait(), 10)
    c = InfraCollector(rt)
    probe = asyncio.create_task(c.probe_binding(via))
    await asyncio.sleep(0.5)  # the probe reaches its first lock
    release.set()
    done = await asyncio.wait_for(asyncio.gather(delete, probe, return_exceptions=True), 30)
    assert not isinstance(done[0], BaseException), done[0]
    assert done[0].status_code == 204, done[0].text
    assert done[1] is False, done[1]  # the binding is gone: the probe just stops
    assert await _count(rt, "SELECT count(*) FROM devices WHERE name LIKE 'probe-esx%'") == 0


async def test_probe_task_failure_is_retrieved(
    rt: Runtime, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A probe task that fails is logged by its done callback (never "Task exception was never
    retrieved")."""
    from netmon.infra.collector import runtime as crt

    async def boom(self: Any, binding_id: int) -> bool:
        raise RuntimeError("probe broke")

    monkeypatch.setattr(crt.InfraCollector, "probe_binding", boom)
    c = crt.InfraCollector(rt)
    c._probe_due[123] = 0.0  # noqa: SLF001
    tasks = c._start_probes(now=10.0)  # noqa: SLF001
    await asyncio.gather(*tasks, return_exceptions=True)
    await asyncio.sleep(0)
    assert any("version probe failed" in r.getMessage() for r in caplog.records)
