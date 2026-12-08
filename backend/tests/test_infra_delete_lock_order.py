"""[infra] Lock order root first (architecture § IT.3.14; `netmon.infra.inventory.locks`): an infra
collector batch must not deadlock with `DELETE /api/devices/{id}`, nor with the binding delete.

`DELETE FROM devices` locks the device row, then its ON DELETE CASCADE children (template_bindings,
sensors, the infra_* rows). A collector batch locks its sensor rows (FOR UPDATE) and, in the same
transaction, INSERTs events whose foreign key takes FOR KEY SHARE on the device: sensor → device
there, device → sensor in the delete. The fix takes FOR KEY SHARE on the groups, then the devices
(`services.sensors.lock_device_roots` / `lock_roots`), before the binding roots and the sensors.

Each case is deterministic (the network line's tests/test_next_delete_alert_lock_order.py style):
the batch is held inside its transaction right after its sensor locks (at the instance-set step,
before any event row is written), the delete starts and is seen waiting for a lock
(pg_stat_activity), then the batch continues. Before the fix PostgreSQL aborts one of the two
with 40P01; after it the delete waits for the batch and succeeds.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.infra.collector import writer as fw
from netmon.infra.collector.interface import (
    CollectResult,
    InventoryChange,
    InventoryDelta,
    QueryResult,
)
from netmon.infra.sets import executor as sets_exec
from netmon.runtime import Runtime
from tests.conftest import default_group_id, make_device, make_sensor, requires_db
from tests.grouping_helpers import q
from tests.test_infra_vendor_events import SENSOR_DEF, SNAPSHOT
from tests.test_infra_vsphere_hosts import _count, _vc, feed, host, virt  # noqa: F401

pytestmark = requires_db


class Gate:
    """Holds the first call until `release`."""

    def __init__(self) -> None:
        self.reached = asyncio.Event()
        self.released = asyncio.Event()
        self.used = False

    async def hold(self) -> None:
        self.used = True
        self.reached.set()
        await self.released.wait()


def hold_batch(monkeypatch: pytest.MonkeyPatch) -> Gate:
    """The first batch waits inside its transaction after its sensor locks (the set step),
    before it writes any event."""
    gate = Gate()
    real = sets_exec.process

    async def held(*a: Any, **kw: Any) -> Any:
        if not gate.used:
            await gate.hold()
        return await real(*a, **kw)

    monkeypatch.setattr(sets_exec, "process", held)
    return gate


async def _waits(rt: Runtime, *likes: str, timeout: float = 10.0) -> None:
    """Until a backend running one of `likes` waits for a row lock (where the delete waits
    depends on the order: at a sensor before the fix, at its root lock after it)."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        rows = await q(
            rt,
            "SELECT pid FROM pg_stat_activity WHERE datname = current_database() "
            "AND wait_event_type = 'Lock' AND query ILIKE ANY(:likes)",
            likes=list(likes),
        )
        if rows:
            return
        await asyncio.sleep(0.02)
    raise AssertionError(f"none of {likes!r} ever waited for a lock")


def _deadlocks(*items: Any) -> list[Any]:
    return [x for x in items if "deadlock" in str(x).lower()]


async def _setup(rt: Runtime, admin: httpx.AsyncClient, name: str) -> dict[str, int]:
    """A device with an `netapp_ontap` binding row and its EMS sensor (vendor events: the batch
    INSERTs events for the device)."""
    d = await make_device(admin, name=name)
    async with rt.sessionmaker() as s:
        b = (
            await s.execute(
                text(
                    "INSERT INTO template_bindings (device_id, template_id, template_version, "
                    "template_source, resolved, resolved_digest) VALUES (:d, 'netapp_ontap', 1, "
                    "'builtin', CAST(:r AS jsonb), repeat('a', 64)) RETURNING id"
                ),
                {"d": d["id"], "r": json.dumps(SNAPSHOT)},
            )
        ).scalar_one()
        sid = (
            await s.execute(
                text(
                    "INSERT INTO sensors (device_id, name, type, config, status, status_message) "
                    "VALUES (:d, 'EMS', 'storage_api', CAST(:c AS jsonb), 'up', '') RETURNING id"
                ),
                {"d": d["id"], "c": json.dumps({"binding_id": b, "query": "ems", "sensor": "ems"})},
            )
        ).scalar_one()
        await s.execute(
            text(
                "INSERT INTO sensor_channels (sensor_id, key, unit, down_max, status) "
                "VALUES (:s, 'critical', '', 0, 'up')"
            ),
            {"s": sid},
        )
        await s.commit()
    return {"device": int(d["id"]), "binding": int(b), "sensor": int(sid)}


def _batch(rt: Runtime, ids: dict[str, int]) -> Callable[[], Awaitable[Any]]:
    """One collector batch for the device: an `ems` result with rows (vendor events) and a
    critical one (the sensor goes down: a status-change event)."""
    t0 = datetime.now(UTC) - timedelta(minutes=1)
    rows = [
        {"time": (t0 + timedelta(seconds=i)).isoformat(), "severity": "emergency",
         "name": f"disk.fail.{i}", "text": "a disk failed", "node": "node-01"}
        for i in range(3)
    ]  # fmt: skip
    at = datetime.now(UTC).isoformat()
    res = CollectResult("j", "storage_api", ids["device"], at, at, "ok", results=[
        QueryResult("ems", ids["binding"], "ok", rows=rows, cursor={"value": "c1"})])  # fmt: skip
    target = fw.Target(ids["sensor"], "sensor", "ems", binding_id=ids["binding"],
                       definition=SENSOR_DEF)  # fmt: skip

    async def run() -> Any:
        return await fw.apply_batch(rt, [fw.WriteItem(result=res, targets=[target])])

    return run


@pytest.fixture
async def storage(rt: Runtime, admin: httpx.AsyncClient) -> Any:
    rt.features.values["infra_storage"] = True
    try:
        yield admin
    finally:
        rt.features.values.pop("infra_storage", None)


async def test_collector_batch_vs_device_delete(
    rt: Runtime, storage: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    """The batch holds its sensor (and, root first, its device's KEY SHARE); DELETE /devices
    waits; the batch writes its events and commits; the delete then succeeds. No 40P01."""
    caplog.set_level(logging.DEBUG)
    ids = await _setup(rt, storage, "lock-order-1")
    gate = hold_batch(monkeypatch)
    batch = asyncio.create_task(_batch(rt, ids)())
    await asyncio.wait_for(gate.reached.wait(), 15)
    delete = asyncio.create_task(storage.delete(f"/api/devices/{ids['device']}"))
    # [1.9.0 merge] the network line's DELETE /api/devices locks its own row first (`SELECT id
    # FROM devices WHERE id = :d FOR UPDATE`, before reset_dependents): it waits there now
    await _waits(rt, "DELETE FROM devices%", "SELECT id FROM devices WHERE id = % FOR UPDATE")
    gate.released.set()
    res, r = await asyncio.gather(batch, delete, return_exceptions=True)
    await rt.drain()
    logged = [rec.getMessage() + str(rec.exc_info or "") for rec in caplog.records]
    assert _deadlocks(res, r, *logged) == [], (res, r, _deadlocks(*logged))
    assert not isinstance(res, BaseException), res
    assert not isinstance(r, BaseException) and r.status_code == 204, r
    assert await q(rt, "SELECT id FROM devices WHERE id = :d", d=ids["device"]) == []
    assert await q(rt, "SELECT id FROM sensors WHERE device_id = :d", d=ids["device"]) == []


async def test_collector_batch_vs_binding_delete(
    rt: Runtime, storage: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    """The binding delete (its sensors deleted) against a batch of the same binding held after
    its locks: the delete waits, the batch commits, the delete succeeds. No 40P01."""
    caplog.set_level(logging.DEBUG)
    ids = await _setup(rt, storage, "lock-order-2")
    gate = hold_batch(monkeypatch)
    batch = asyncio.create_task(_batch(rt, ids)())
    await asyncio.wait_for(gate.reached.wait(), 15)
    delete = asyncio.create_task(
        storage.delete(f"/api/bindings/{ids['binding']}", params={"sensors": "delete"})
    )
    await _waits(rt, "%sensors%", "%template_bindings%FOR UPDATE%")
    gate.released.set()
    res, r = await asyncio.gather(batch, delete, return_exceptions=True)
    await rt.drain()
    logged = [rec.getMessage() + str(rec.exc_info or "") for rec in caplog.records]
    assert _deadlocks(res, r, *logged) == [], (res, r, _deadlocks(*logged))
    assert not isinstance(res, BaseException), res
    assert not isinstance(r, BaseException) and r.status_code == 204, r
    assert await q(rt, "SELECT id FROM template_bindings WHERE id = :b", b=ids["binding"]) == []
    assert await q(rt, "SELECT id FROM sensors WHERE id = :s", s=ids["sensor"]) == []


async def test_collector_batch_vs_unbind_deleting_host_devices(
    rt: Runtime, virt: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
    caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    """A vCenter unbind with `devices=delete` (its host devices FOR UPDATE in the device step,
    with the vCenter device KEY SHARE, one ascending pass; then the binding FOR UPDATE) against
    a vSphere batch held after its locks, whose sensor is on a host device. The unbind waits at
    a device row, the batch commits, the unbind deletes the hosts. No 40P01."""
    caplog.set_level(logging.DEBUG)
    admin = virt
    lab = await _vc(rt, admin, "VC-lock-order")
    gid = await default_group_id(admin)
    t0 = datetime.now(UTC) - timedelta(minutes=5)
    objs = [host(f"lo-{i}", f"lo-esx{i}") for i in range(3)]
    await feed(rt, lab["vc"], InventoryDelta(full=True, added=objs, counts={"host": 3}), t0)
    r = await admin.post(f"/api/infra/vsphere/{lab['binding']}/hosts/confirm",
                         json={"group_id": gid, "auto_add": True})  # fmt: skip
    assert r.json()["created"] == 3, r.text
    did = await _count(rt, "SELECT id FROM devices WHERE name = 'lo-esx1'")
    sid = (await make_sensor(admin, did, "ping", name="Ping"))["id"]
    gate = hold_batch(monkeypatch)
    at = t0 + timedelta(minutes=1)
    changed = [InventoryChange(f"lo-{i}", {"maintenance": True}) for i in range(3)]
    res = CollectResult("j", "vsphere", lab["vc"], at.isoformat(), at.isoformat(), "ok",
                        inventory=InventoryDelta(full=False, changed=changed))  # fmt: skip
    batch = asyncio.create_task(
        fw.apply_batch(rt, [fw.WriteItem(result=res, targets=[fw.Target(sid, "status", None)])])
    )
    await asyncio.wait_for(gate.reached.wait(), 15)
    both = {"sensors": "delete", "devices": "delete"}
    delete = asyncio.create_task(admin.delete(f"/api/bindings/{lab['binding']}", params=both))
    await _waits(rt, "%FOR UPDATE%")
    gate.released.set()
    res2, r = await asyncio.gather(batch, delete, return_exceptions=True)
    await rt.drain()
    logged = [rec.getMessage() + str(rec.exc_info or "") for rec in caplog.records]
    assert _deadlocks(res2, r, *logged) == [], (res2, r, _deadlocks(*logged))
    assert not isinstance(res2, BaseException), res2
    assert not isinstance(r, BaseException) and r.status_code == 204, r
    assert await _count(rt, "SELECT count(*) FROM devices WHERE name LIKE 'lo-esx%'") == 0
    assert await q(rt, "SELECT id FROM template_bindings WHERE id = :b", b=lab["binding"]) == []


# ------------------------------------------------------------------ the unbind's bounded loop
async def _vc_with_hosts(rt: Runtime, admin: httpx.AsyncClient, name: str, linked: int,
                         spare: int) -> dict[str, Any]:  # fmt: skip
    """A vCenter whose first `linked` hosts are devices it created; `spare` more host objects
    exist without a device (the hook links them, as a host confirm would)."""
    lab = await _vc(rt, admin, name)
    gid = await default_group_id(admin)
    t0 = datetime.now(UTC) - timedelta(minutes=5)
    first = [host(f"{name}-h{i}", f"{name}-esx{i}") for i in range(linked)]
    await feed(rt, lab["vc"], InventoryDelta(full=True, added=first, counts={"host": linked}), t0)
    r = await admin.post(f"/api/infra/vsphere/{lab['binding']}/hosts/confirm",
                         json={"group_id": gid, "auto_add": False})  # fmt: skip
    assert r.json()["created"] == linked, r.text
    more = [host(f"{name}-h{i}", f"{name}-esx{i}") for i in range(linked, linked + spare)]
    await feed(rt, lab["vc"], InventoryDelta(full=False, added=more),
               t0 + timedelta(minutes=1))  # fmt: skip
    return {**lab, "group": gid, "name": name, "next": linked}


async def _link_one(rt: Runtime, lab: dict[str, Any]) -> int:
    """A host device created for the next spare host object, in its own committed
    transaction (between two plan reads of the unbind)."""
    from netmon.infra.inventory.hosts import ORIGIN_KEY

    i = lab["next"]
    lab["next"] += 1
    async with rt.sessionmaker() as s:
        did = (
            await s.execute(
                text(
                    "INSERT INTO devices (group_id, name, host, enabled) VALUES "
                    "(:g, :n, :n, true) RETURNING id"
                ),
                {"g": lab["group"], "n": f"{lab['name']}-esx{i}"},
            )
        ).scalar_one()
        await s.execute(
            text(
                "UPDATE infra_objects SET device_id = :d, attributes = attributes || "
                "CAST(:a AS jsonb) WHERE binding_id = :b AND ref = :r"
            ),
            {"d": did, "a": json.dumps({ORIGIN_KEY: "created"}), "b": lab["binding"],
             "r": f"{lab['name']}-h{i}"},
        )  # fmt: skip
        await s.commit()
    return int(did)


def _hook_plan(monkeypatch: pytest.MonkeyPatch, after: Callable[[int], Awaitable[None]]) -> list:
    """`hosts.unbind_plan` runs `after(n)` once its n-th read returned (n from 1)."""
    from netmon.infra.inventory import hosts, locks

    real = hosts.unbind_plan
    reads: list[int] = []
    rounds: list[tuple[set, set]] = []

    async def plan(session: Any, bid: int) -> Any:
        out = await real(session, bid)
        reads.append(len(out.created))
        await after(len(reads))
        return out

    real_lock = locks.lock_devices_for_delete

    async def lock(session: Any, keep: Any, delete: Any, **kw: Any) -> Any:
        rounds.append((set(keep), set(delete)))
        return await real_lock(session, keep, delete, **kw)

    monkeypatch.setattr(hosts, "unbind_plan", plan)
    monkeypatch.setattr(locks, "lock_devices_for_delete", lock)
    return rounds


async def test_unbind_host_added_between_reads_converges_in_round_2(
    rt: Runtime, virt: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:  # fmt: skip
    """A host device created between the unbind's first and second plan read is locked (FOR
    UPDATE) in a second round, still before the binding; the unbind deletes all three hosts."""
    lab = await _vc_with_hosts(rt, virt, "loop-a", linked=2, spare=1)
    added: list[int] = []

    async def after(n: int) -> None:
        if n == 1:
            added.append(await _link_one(rt, lab))

    rounds = _hook_plan(monkeypatch, after)
    r = await virt.delete(f"/api/bindings/{lab['binding']}",
                          params={"sensors": "delete", "devices": "delete"})  # fmt: skip
    assert r.status_code == 204, r.text
    assert len(rounds) == 2 and rounds[1][1] == set(added), rounds  # round 2: the new host
    assert len(rounds[0][1]) == 2 and not rounds[0][1] & rounds[1][1]
    assert await _count(rt, "SELECT count(*) FROM devices WHERE name LIKE 'loop-a-esx%'") == 0
    assert await q(rt, "SELECT id FROM template_bindings WHERE id = :b", b=lab["binding"]) == []


def _count_attempts(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """The unbind's attempts (`locks.lock_unbind` calls) and the restarts it signalled."""
    from netmon.infra.inventory import locks

    real = locks.lock_unbind
    out: list[int] = []

    async def attempt(*a: Any, **kw: Any) -> Any:
        out.append(1)
        return await real(*a, **kw)

    monkeypatch.setattr(locks, "lock_unbind", attempt)
    return out


async def test_unbind_plan_that_keeps_growing_is_409(
    rt: Runtime, virt: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:  # fmt: skip
    """A plan that grows after every read: each attempt locks 3 device rounds, sees a 4th new
    device, rolls back (every lock released) and restarts from scratch, with a backoff; after
    the 3 restarts (4 attempts) `409 unbind_plan_changed` (en + he), nothing deleted — never a
    device locked after the binding."""
    lab = await _vc_with_hosts(rt, virt, "loop-b", linked=1, spare=20)

    async def after(n: int) -> None:
        await _link_one(rt, lab)

    rounds = _hook_plan(monkeypatch, after)
    attempts = _count_attempts(monkeypatch)
    before = await _count(rt, "SELECT count(*) FROM devices WHERE name LIKE 'loop-b-esx%'")
    r = await virt.delete(f"/api/bindings/{lab['binding']}",
                          params={"sensors": "delete", "devices": "delete"})  # fmt: skip
    assert r.status_code == 409, r.text
    e = r.json()["error"]
    assert e["code"] == "unbind_plan_changed"
    l10n = e["details"][0]["message_l10n"]
    assert l10n["en"].endswith("Try again.") and l10n["he"] and e["details"][0]["binding_id"]
    n_attempts, max_rounds = 3 + 1, 3  # infra_unbind_max_restarts / _max_rounds defaults
    assert len(attempts) == n_attempts
    assert len(rounds) == n_attempts * max_rounds == 12, rounds
    # nothing deleted (the hook's own committed devices are the only change): one per plan read,
    # 4 reads per attempt (3 locking rounds + the read that found a 4th new device)
    after_n = await _count(rt, "SELECT count(*) FROM devices WHERE name LIKE 'loop-b-esx%'")
    assert after_n == before + n_attempts * (max_rounds + 1)
    assert await q(rt, "SELECT id FROM template_bindings WHERE id = :b", b=lab["binding"]) != []


async def test_unbind_restarts_when_a_promotion_commits_during_the_binding_wait(
    rt: Runtime, virt: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
    caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    """The CI race of `test_delete_while_a_promotion_runs`, made deterministic: a VM promotion
    holds the vCenter binding's KEY SHARE and its new device (uncommitted); the unbind
    (`devices=delete`) locks the devices of its plan and waits for the binding FOR UPDATE
    (pg_stat_activity). Meanwhile a third transaction renames the vCenter device (a NO KEY
    UPDATE: compatible with the unbind's KEY SHARE). The promotion then commits a device the
    unbind has not locked: the unbind rolls back and restarts from scratch — the promoted
    device is in the fresh plan and deleted (204), and the binding.delete audit row names the
    device by its new name (re-read, no stale ORM object, no MissingGreenlet)."""
    from netmon.infra.inventory import promote as pm
    from netmon.infra.inventory import writer as iw
    from tests.test_infra_vsphere_unbind_race import _vm

    caplog.set_level(logging.DEBUG)
    admin = virt
    lab = await _vc(rt, admin, "VC-restart")
    gid = await default_group_id(admin)
    t0 = datetime.now(UTC) - timedelta(minutes=5)
    objs = [host("rs-h0", "rs-esx0"), _vm("rs-vm1", "rs-vm1"), _vm("rs-vm2", "rs-vm2")]
    await feed(rt, lab["vc"], InventoryDelta(full=True, added=objs, counts={"vm": 2}), t0)
    oid = {r: await _count(rt, "SELECT id FROM infra_objects WHERE binding_id = :b AND ref = :r",
                           b=lab["binding"], r=r) for r in ("rs-vm1", "rs-vm2")}  # fmt: skip
    r = await admin.post("/api/infra/objects/promote", json={
        "object_ids": [oid["rs-vm1"]], "group_id": gid, "templates": [], "add_ping": False,
        "dry_run": False})  # fmt: skip
    assert r.status_code in (200, 201), r.text
    gate = Gate()
    real_sync = iw.sync_relations

    async def held_sync(*a: Any, **kw: Any) -> Any:
        if not gate.used:
            await gate.hold()  # the promotion holds the root KEY SHARE and its new device
        return await real_sync(*a, **kw)

    monkeypatch.setattr(iw, "sync_relations", held_sync)
    attempts = _count_attempts(monkeypatch)
    prom = asyncio.create_task(pm.promote(rt, pm.Request([oid["rs-vm2"]], gid, [], add_ping=False)))
    await asyncio.wait_for(gate.reached.wait(), 15)
    both = {"sensors": "delete", "devices": "delete"}
    delete = asyncio.create_task(admin.delete(f"/api/bindings/{lab['binding']}", params=both))
    await _waits(rt, "%template_bindings%FOR UPDATE%")  # the unbind waits for the binding
    async with rt.sessionmaker() as s:  # a concurrent change the restart must see fresh
        await s.execute(text("UPDATE devices SET name = 'VC-restart-renamed' WHERE id = :d"),
                        {"d": lab["vc"]})  # fmt: skip
        await s.commit()
    gate.released.set()
    res, r = await asyncio.wait_for(asyncio.gather(prom, delete, return_exceptions=True), 30)
    logged = [rec.getMessage() + str(rec.exc_info or "") for rec in caplog.records]
    assert not any("MissingGreenlet" in x or "greenlet_spawn" in x for x in logged), logged
    assert not isinstance(res, BaseException), res
    assert not isinstance(r, BaseException) and r.status_code == 204, r
    assert len(attempts) == 2  # one restart
    assert await _count(rt, "SELECT count(*) FROM devices WHERE name LIKE 'rs-vm%'") == 0
    assert await q(rt, "SELECT id FROM template_bindings WHERE id = :b", b=lab["binding"]) == []
    names = await q(rt, "SELECT entity_name, actor_type, actor_user_id, actor_name FROM audit_log "
                        "WHERE action = 'binding.delete' ORDER BY id DESC LIMIT 1")  # fmt: skip
    assert names and "VC-restart-renamed" in str(names[0]["entity_name"]), names
    # the actor: the request's own (current_user loaded its User row in this request's session,
    # the session that was rolled back and expunged); the audit row carries its id and name
    me = (await admin.get("/api/auth/me")).json()["user"]
    row = names[0]
    got = (row["actor_type"], row["actor_user_id"], row["actor_name"])
    assert got == ("user", me["id"], me["username"]), names


async def test_unbind_loop_bounds_are_settings(
    rt: Runtime, virt: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:  # fmt: skip
    """`infra_unbind_max_rounds` / `_max_restarts` / `_backoff_ms` drive the loop (no hard-coded
    ceiling): with 1 round and 1 restart a growing plan gives 2 attempts x 1 round, then 409;
    the waits follow the backoff setting, doubled per restart."""
    from netmon.infra.inventory import locks

    lab = await _vc_with_hosts(rt, virt, "loop-c", linked=1, spare=10)

    async def after(n: int) -> None:
        await _link_one(rt, lab)

    rounds = _hook_plan(monkeypatch, after)
    attempts = _count_attempts(monkeypatch)
    waits: list[float] = []

    async def sleep(s: float) -> None:
        waits.append(s)

    monkeypatch.setattr("netmon.api.bindings._unbind_backoff", sleep)
    r = await virt.put("/api/settings", json={"infra_unbind_max_rounds": 1,
                       "infra_unbind_max_restarts": 1, "infra_unbind_backoff_ms": 120})  # fmt: skip
    assert r.status_code == 200, r.text
    try:
        r = await virt.delete(f"/api/bindings/{lab['binding']}",
                              params={"sensors": "delete", "devices": "delete"})  # fmt: skip
        assert r.status_code == 409 and r.json()["error"]["code"] == "unbind_plan_changed", r.text
        assert len(attempts) == 2 and len(rounds) == 2, (attempts, rounds)
        assert waits == [0.12]
        assert [locks.unbind_backoff_s(50, i) for i in (1, 2, 3)] == [0.05, 0.1, 0.2]
        for key, bad in (("infra_unbind_max_rounds", 0), ("infra_unbind_max_restarts", 6),
                         ("infra_unbind_max_restarts", 10), ("infra_unbind_backoff_ms", 1001),
                         ("infra_unbind_backoff_ms", 5000)):  # fmt: skip  # the old maxima too
            assert (await virt.put("/api/settings", json={key: bad})).status_code == 422, key
    finally:
        await virt.put("/api/settings", json={"infra_unbind_max_rounds": 3,
                       "infra_unbind_max_restarts": 3, "infra_unbind_backoff_ms": 50})  # fmt: skip


async def test_unbind_waits_after_the_rollback_holding_nothing(
    rt: Runtime, virt: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:  # fmt: skip
    """The restart's backoff sleeps AFTER the rollback: while the request waits, its database
    backend (pid read on the request's own session at the start of the attempt) holds no lock
    and is not `idle in transaction` — seen from a second connection (pg_locks,
    pg_stat_activity)."""
    from netmon.infra.inventory import locks

    lab = await _vc_with_hosts(rt, virt, "loop-d", linked=1, spare=10)

    async def after(n: int) -> None:
        await _link_one(rt, lab)

    _hook_plan(monkeypatch, after)
    pids: list[int] = []
    real_unbind = locks.lock_unbind

    async def attempt(session: Any, *a: Any, **kw: Any) -> Any:
        pids.append(int((await session.execute(text("SELECT pg_backend_pid()"))).scalar_one()))
        return await real_unbind(session, *a, **kw)

    monkeypatch.setattr(locks, "lock_unbind", attempt)
    seen: list[tuple[list, list]] = []

    async def sleep(_s: float) -> None:  # the backoff: look at the request's backend now
        pid = pids[-1]
        held = await q(rt, "SELECT locktype, mode FROM pg_locks WHERE pid = :p "
                           "AND locktype <> 'virtualxid'", p=pid)  # fmt: skip
        state = await q(rt, "SELECT state FROM pg_stat_activity WHERE pid = :p", p=pid)
        seen.append((held, state))

    monkeypatch.setattr("netmon.api.bindings._unbind_backoff", sleep)
    r = await virt.put("/api/settings", json={"infra_unbind_max_rounds": 1,
                       "infra_unbind_max_restarts": 2, "infra_unbind_backoff_ms": 10})  # fmt: skip
    assert r.status_code == 200, r.text
    try:
        r = await virt.delete(f"/api/bindings/{lab['binding']}",
                              params={"sensors": "delete", "devices": "delete"})  # fmt: skip
        assert r.status_code == 409, r.text
        assert len(seen) == 2, seen  # one wait per restart
        for held, state in seen:
            assert held == [], held  # no row / relation / transaction lock while waiting
            assert all(s["state"] != "idle in transaction" for s in state), state
    finally:
        await virt.put("/api/settings", json={"infra_unbind_max_rounds": 3,
                       "infra_unbind_max_restarts": 3, "infra_unbind_backoff_ms": 50})  # fmt: skip
