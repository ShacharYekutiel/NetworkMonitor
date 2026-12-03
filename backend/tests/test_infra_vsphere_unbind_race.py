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
