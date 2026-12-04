"""[infra-S1] S1-08 inventory writer, fed with synthetic `InventoryDelta`s through the F0 batch
writer (`apply_batch`; no vcsim): objects (one write statement per batch whatever the size),
removal / reappearance, the flood guard, uuid re-registration, relations and vMotion
(`run_soon` once), `infra_object_change` debounce / collapse, `inventory_counts`, the retention
purge, `infra.inventory` frames (debounced per binding), via-binding collection state, the
follow-window hook and its maintenance report rows."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import event, text

from netmon.infra.collector import writer as fw
from netmon.infra.collector.interface import (
    CollectResult,
    InventoryChange,
    InventoryDelta,
    InventoryObject,
    PowerOff,
)
from netmon.infra.inventory import writer as iw
from netmon.runtime import Runtime
from tests.conftest import make_device, make_sensor, requires_db

pytestmark = requires_db

T0 = datetime(2026, 12, 3, 10, 0, tzinfo=UTC)


class Recorder:
    def __init__(self) -> None:
        self.calls: list[list[int]] = []

    def run_soon(self, sensor_ids: list[int], jitter_s: float = 5.0) -> None:
        self.calls.append(list(sensor_ids))


@pytest.fixture
async def virt(rt: Runtime, admin: httpx.AsyncClient) -> AsyncIterator[httpx.AsyncClient]:
    rt.features.values["infra_virtualization"] = True
    old_sched = rt.scheduler
    rt.infra_inventory_state = iw.InventoryState()
    try:
        yield admin
    finally:
        rt.features.values.pop("infra_virtualization", None)
        rt.scheduler = old_sched
        for h in rt.infra_inventory_state.frame_timers.values():
            h.cancel()


async def _lab(rt: Runtime, admin: httpx.AsyncClient, name: str = "vc1") -> dict[str, int]:
    vc = await make_device(admin, name=name)
    async with rt.sessionmaker() as s:
        b = (
            await s.execute(
                text(
                    "INSERT INTO template_bindings (device_id, template_id, template_version, "
                    "template_source, resolved, resolved_digest) VALUES (:d, 'vmware_vcenter', "
                    "1, 'builtin', '{}', repeat('a', 64)) RETURNING id"
                ),
                {"d": vc["id"]},
            )
        ).scalar_one()
        await s.commit()
    return {"vc": vc["id"], "binding": int(b)}


def vm(ref: str, host: str = "host-1", power: str = "on", **kw: Any) -> InventoryObject:
    attrs = {"power": power, "host_ref": host, "cluster_ref": "domain-c1", **kw.pop("attrs", {})}
    return InventoryObject(
        ref=ref, type="vm", name=kw.pop("name", ref), uuid=kw.pop("uuid", None), attributes=attrs
    )


def host(ref: str, maintenance: bool = False) -> InventoryObject:
    return InventoryObject(
        ref=ref,
        type="host",
        name=f"esx-{ref}",
        attributes={
            "connection": "connected",
            "maintenance": maintenance,
            "cluster_ref": "domain-c1",
        },
    )


CLUSTER = InventoryObject(ref="domain-c1", type="cluster", name="cl1")
DS = InventoryObject(ref="datastore-1", type="datastore", name="ds1")


async def feed(rt: Runtime, vc: int, delta: InventoryDelta, at: datetime) -> None:
    res = CollectResult(
        job_id="j",
        source="vsphere",
        device_id=vc,
        started_at=at.isoformat(),
        finished_at=at.isoformat(),
        outcome="ok",
        inventory=delta,
    )
    await fw.apply_batch(rt, [fw.WriteItem(result=res, targets=[])])


def full(*objs: InventoryObject) -> InventoryDelta:
    counts: dict[str, int] = {}
    for o in objs:
        counts[o.type] = counts.get(o.type, 0) + 1
    return InventoryDelta(full=True, added=list(objs), counts=counts)


async def rows(rt: Runtime, bid: int) -> dict[str, dict[str, Any]]:
    async with rt.sessionmaker() as s:
        res = await s.execute(
            text("SELECT * FROM infra_objects WHERE binding_id = :b ORDER BY ref"), {"b": bid}
        )
        return {r.ref: dict(r._mapping) for r in res}  # noqa: SLF001


async def _link(rt: Runtime, bid: int, ref: str, device_id: int) -> None:
    async with rt.sessionmaker() as s:
        await s.execute(
            text("UPDATE infra_objects SET device_id = :d WHERE binding_id = :b AND ref = :r"),
            {"d": device_id, "b": bid, "r": ref},
        )
        await s.commit()


async def _state(rt: Runtime, device_id: int) -> dict[str, Any] | None:
    async with rt.sessionmaker() as s:
        r = (
            await s.execute(
                text("SELECT * FROM infra_collection_state WHERE device_id = :d"), {"d": device_id}
            )
        ).first()
    return dict(r._mapping) if r else None  # noqa: SLF001


async def _events(rt: Runtime, vc: int) -> list[str]:
    async with rt.sessionmaker() as s:
        res = await s.execute(
            text(
                "SELECT message FROM events WHERE kind = 'infra_object_change' AND device_id = :d "
                "ORDER BY id"
            ),
            {"d": vc},
        )
        return [r.message for r in res]


async def _set(rt: Runtime, key: str, value: Any) -> None:
    from netmon.services import settings as settings_svc

    async with rt.sessionmaker() as s:
        await settings_svc.put(s, key, value)
        await s.commit()


# ---------------------------------------------------------------- objects
async def test_objects_removal_reappearance_counts(rt: Runtime, virt: httpx.AsyncClient) -> None:
    lab = await _lab(rt, virt)
    await feed(rt, lab["vc"], full(CLUSTER, host("host-1"), vm("vm-1"), vm("vm-2")), T0)
    got = await rows(rt, lab["binding"])
    assert set(got) == {"domain-c1", "host-1", "vm-1", "vm-2"}
    assert got["vm-1"]["attributes"]["power"] == "on" and got["vm-1"]["deleted_at"] is None
    assert got["vm-1"]["source_device_id"] == lab["vc"]
    # increment: a rename and a changed attribute; others untouched
    t1 = T0 + timedelta(seconds=15)
    await feed(
        rt,
        lab["vc"],
        InventoryDelta(
            full=False,
            changed=[InventoryChange(ref="vm-1", attrs={"cpu_mhz": 120}, name="web01")],
            counts={"vm": 2, "host": 1, "cluster": 1},
        ),
        t1,
    )
    got = await rows(rt, lab["binding"])
    assert got["vm-1"]["name"] == "web01" and got["vm-1"]["attributes"]["cpu_mhz"] == 120
    assert got["vm-1"]["attributes"]["power"] == "on"  # merged, not replaced
    # removal: "no longer exists", once; never deleted at once
    t2 = T0 + timedelta(seconds=30)
    await feed(rt, lab["vc"], InventoryDelta(full=False, removed=["vm-2"]), t2)
    got = await rows(rt, lab["binding"])
    assert got["vm-2"]["deleted_at"] == t2
    async with rt.sessionmaker() as s:
        src = (
            await s.execute(
                text("SELECT * FROM infra_vsphere_sources WHERE binding_id = :b"),
                {"b": lab["binding"]},
            )
        ).one()
    assert src.inventory_counts["removed_vm"] == 1 and src.last_update_at is not None
    # reappears (same ref) in a full re-read: deleted_at cleared
    t3 = T0 + timedelta(seconds=45)
    await feed(rt, lab["vc"], full(CLUSTER, host("host-1"), vm("vm-1"), vm("vm-2")), t3)
    got = await rows(rt, lab["binding"])
    assert got["vm-2"]["deleted_at"] is None
    assert got["vm-1"]["name"] == "vm-1"  # the full read is the truth
    # absent from a full read (other VMs still there): removed
    await feed(rt, lab["vc"], full(CLUSTER, host("host-1"), vm("vm-1")), t3 + timedelta(1))
    assert (await rows(rt, lab["binding"]))["vm-2"]["deleted_at"] is not None


async def test_flood_guard(rt: Runtime, virt: httpx.AsyncClient) -> None:
    lab = await _lab(rt, virt)
    await feed(rt, lab["vc"], full(CLUSTER, host("host-1"), vm("vm-1"), vm("vm-2")), T0)
    before = await rows(rt, lab["binding"])
    # a full re-read without any VM while two are stored: a collection failure, nothing removed
    await feed(rt, lab["vc"], full(CLUSTER, host("host-1")), T0 + timedelta(minutes=1))
    assert await rows(rt, lab["binding"]) == before
    st = await _state(rt, lab["vc"])
    assert st is not None and st["state"] == "failed" and st["error_step"] == "inventory"
    assert "returned no vm objects while 2 are stored" in st["error"]
    # the next good read works again
    await feed(rt, lab["vc"], full(CLUSTER, host("host-1"), vm("vm-1")), T0 + timedelta(minutes=2))
    assert (await _state(rt, lab["vc"]))["state"] == "ok"
    assert (await rows(rt, lab["binding"]))["vm-2"]["deleted_at"] is not None


async def test_one_write_statement_per_batch(rt: Runtime, virt: httpx.AsyncClient) -> None:
    stmts: list[str] = []

    def count(conn: Any, cursor: Any, statement: str, *a: Any) -> None:
        if asyncio.current_task() is not None and "infra_objects" in statement:
            stmts.append(statement)

    eng = rt.engine.sync_engine
    measured = []
    for n, name in ((50, "vc-small"), (800, "vc-big")):
        lab = await _lab(rt, virt, name)
        objs = [CLUSTER, host("host-1")] + [vm(f"vm-{i}") for i in range(n)]
        await feed(rt, lab["vc"], full(*objs), T0)  # first read: inserts
        stmts.clear()
        event.listen(eng, "before_cursor_execute", count)
        try:
            changed = [vm(f"vm-{i}", power="off" if i % 2 else "on") for i in range(n)]
            await feed(rt, lab["vc"], full(CLUSTER, host("host-1"), *changed), T0 + timedelta(1))
        finally:
            event.remove(eng, "before_cursor_execute", count)
        writes = [s for s in stmts if s.lstrip().startswith("INSERT INTO infra_objects")]
        assert len(writes) == 1, n
        measured.append(len(stmts))
        assert sum(1 for r in (await rows(rt, lab["binding"])).values() if r["type"] == "vm") == n
    assert measured[0] == measured[1]  # independent of the inventory size


async def test_uuid_reregistration_moves_the_device(rt: Runtime, virt: httpx.AsyncClient) -> None:
    lab = await _lab(rt, virt)
    promoted = await make_device(virt, name="web01-dev")
    await feed(rt, lab["vc"], full(CLUSTER, host("host-1"), vm("vm-62", uuid="U-1")), T0)
    await _link(rt, lab["binding"], "vm-62", promoted["id"])
    delta = InventoryDelta(full=False, added=[vm("vm-99", uuid="U-1")], removed=["vm-62"])
    await feed(rt, lab["vc"], delta, T0 + timedelta(minutes=1))
    got = await rows(rt, lab["binding"])
    assert got["vm-99"]["device_id"] == promoted["id"]
    assert got["vm-62"]["device_id"] is None and got["vm-62"]["deleted_at"] is not None


async def test_retention_purge_skips_rows_with_a_device(
    rt: Runtime, virt: httpx.AsyncClient
) -> None:
    lab = await _lab(rt, virt)
    d = await make_device(virt, name="kept-dev")
    await feed(rt, lab["vc"], full(CLUSTER, host("host-1"), vm("vm-1"), vm("vm-2")), T0)
    await _link(rt, lab["binding"], "vm-1", d["id"])
    await feed(rt, lab["vc"], InventoryDelta(full=False, removed=["vm-1", "vm-2"]), T0)
    async with rt.sessionmaker() as s:
        n = await iw.purge_removed(s, lab["binding"], T0 + timedelta(seconds=1))
        await s.commit()
    assert n == 1
    got = await rows(rt, lab["binding"])
    assert "vm-2" not in got and got["vm-1"]["device_id"] == d["id"]


# ---------------------------------------------------------------- relations
async def test_relations_and_vmotion(rt: Runtime, virt: httpx.AsyncClient) -> None:
    lab = await _lab(rt, virt)
    h1 = await make_device(virt, name="esx1")
    h2 = await make_device(virt, name="esx2")
    v = await make_device(virt, name="web01")
    vs = await make_sensor(virt, v["id"], "ping", name="Ping")
    objs = [
        CLUSTER,
        DS,
        host("host-1"),
        host("host-2"),
        vm("vm-1", attrs={"datastore_refs": ["datastore-1"]}),
    ]
    await feed(rt, lab["vc"], full(*objs), T0)
    for ref, dev in (("host-1", h1), ("host-2", h2), ("vm-1", v)):
        await _link(rt, lab["binding"], ref, dev["id"])
    rec = Recorder()
    rt.scheduler = rec  # type: ignore[assignment]
    await feed(rt, lab["vc"], full(*objs), T0 + timedelta(seconds=15))  # links seen
    async with rt.sessionmaker() as s:
        rel = {
            (r.from_device_id, r.kind): (r.to_device_id, r.to_object_id)
            for r in await s.execute(text("SELECT * FROM infra_relations"))
        }
    objs_by = await rows(rt, lab["binding"])
    assert rel[(v["id"], "runs_on")] == (h1["id"], objs_by["host-1"]["id"])
    assert rel[(h1["id"], "member_of")] == (lab["vc"], objs_by["domain-c1"]["id"])
    assert rel[(v["id"], "uses_storage")] == (None, objs_by["datastore-1"]["id"])
    assert rec.calls == [[vs["id"]]]
    # vMotion: the relation moves in the same write batch, one run_soon
    rec.calls.clear()
    await feed(
        rt,
        lab["vc"],
        InventoryDelta(
            full=False, changed=[InventoryChange(ref="vm-1", attrs={"host_ref": "host-2"})]
        ),
        T0 + timedelta(seconds=30),
    )
    async with rt.sessionmaker() as s:
        to = (
            await s.execute(
                text(
                    "SELECT to_device_id FROM infra_relations WHERE from_device_id = :v "
                    "AND kind = 'runs_on'"
                ),
                {"v": v["id"]},
            )
        ).scalar_one()
    assert to == h2["id"]
    assert rec.calls == [[vs["id"]]]
    # an unrelated change: no relation work, no run_soon
    rec.calls.clear()
    await feed(
        rt,
        lab["vc"],
        InventoryDelta(full=False, changed=[InventoryChange(ref="vm-1", attrs={"cpu_mhz": 5})]),
        T0 + timedelta(seconds=45),
    )
    assert rec.calls == []
    # the VM no longer exists: its relations go
    await feed(rt, lab["vc"], InventoryDelta(full=False, removed=["vm-1"]), T0 + timedelta(1))
    async with rt.sessionmaker() as s:
        n = (
            await s.execute(
                text("SELECT count(*) FROM infra_relations WHERE from_device_id = :v"),
                {"v": v["id"]},
            )
        ).scalar_one()
    assert n == 0


# ---------------------------------------------------------------- events
def _power(ref: str, value: str) -> InventoryDelta:
    return InventoryDelta(full=False, changed=[InventoryChange(ref=ref, attrs={"power": value})])


async def test_events_debounced_and_collapsed(rt: Runtime, virt: httpx.AsyncClient) -> None:
    lab = await _lab(rt, virt)
    # [S1-11] the condition state changes write their own events (test_infra_vsphere_conditions)
    r = await virt.put(
        f"/api/infra/vsphere/{lab['binding']}/conditions/power_off_unexpected",
        json={"enabled": False},
    )
    assert r.status_code == 200, r.text
    await _set(rt, "infra_object_change_debounce_s", 60)
    try:
        await feed(rt, lab["vc"], full(CLUSTER, host("host-1"), vm("vm-1", name="web01")), T0)
        # off, back on within the debounce: nothing written
        await feed(rt, lab["vc"], _power("vm-1", "off"), T0 + timedelta(seconds=10))
        await feed(rt, lab["vc"], _power("vm-1", "on"), T0 + timedelta(seconds=40))
        await feed(rt, lab["vc"], _power("vm-1", "on"), T0 + timedelta(seconds=200))
        assert await _events(rt, lab["vc"]) == []
        # off and still off a debounce later: one event, with the power-off source
        d = _power("vm-1", "off")
        d = InventoryDelta(full=False, changed=d.changed, poweroff={"vm-1": PowerOff("unknown")})
        await feed(rt, lab["vc"], d, T0 + timedelta(seconds=300))
        assert await _events(rt, lab["vc"]) == []
        await feed(rt, lab["vc"], InventoryDelta(full=False), T0 + timedelta(seconds=361))
        assert await _events(rt, lab["vc"]) == ["VM web01: powered off (power-off source unknown)"]
        # vMotion text
        await feed(
            rt,
            lab["vc"],
            InventoryDelta(
                full=False,
                added=[host("host-3")],
                changed=[InventoryChange(ref="vm-1", attrs={"host_ref": "host-3"})],
            ),
            T0 + timedelta(seconds=400),
        )
        await feed(rt, lab["vc"], InventoryDelta(full=False), T0 + timedelta(seconds=470))
        assert (await _events(rt, lab["vc"]))[-1] == "VM web01 moved to host esx-host-3"
        # collapse: debounce 0; > 3 changes in 1 h -> 3 events + one opening, then quiet
        await _set(rt, "infra_object_change_debounce_s", 0)
        base = T0 + timedelta(hours=2)
        rt.infra_inventory_state.tracker.history.clear()
        before = len(await _events(rt, lab["vc"]))
        for i in range(8):
            await feed(
                rt,
                lab["vc"],
                _power("vm-1", "on" if i % 2 == 0 else "off"),
                base + timedelta(minutes=i),
            )
        new = (await _events(rt, lab["vc"]))[before:]
        assert len(new) == 4 and "changing often: 4 changes in the last hour" in new[3]
        # quiet for the window: one closing summary
        await feed(rt, lab["vc"], InventoryDelta(full=False), base + timedelta(hours=2))
        last = (await _events(rt, lab["vc"]))[-1]
        assert "changed 8 times in the last hour" in last
    finally:
        await _set(rt, "infra_object_change_debounce_s", 60)


# ---------------------------------------------------------------- frames / via / follow
async def test_frames_debounced_per_binding(
    rt: Runtime, virt: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    # a window wide enough that the three feeds fall inside it on a slow CI runner (0.3 s let a
    # slow feed start a second window: one frame too many)
    monkeypatch.setattr(iw, "FRAME_DEBOUNCE_S", 2.0)
    lab = await _lab(rt, virt)
    q: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    rt.hub.listeners.append(q)
    try:
        await feed(rt, lab["vc"], full(CLUSTER, host("host-1"), vm("vm-1")), T0)
        await feed(rt, lab["vc"], InventoryDelta(full=False, added=[vm("vm-2")]), T0)
        await feed(rt, lab["vc"], InventoryDelta(full=False, removed=["vm-1"]), T0)
        await asyncio.sleep(2.5)
        frames = []
        while not q.empty():
            m = q.get_nowait()
            if m["type"] == "infra.inventory":
                frames.append(m)
    finally:
        rt.hub.listeners.remove(q)
    assert [f["topic"] for f in frames] == [f"bindings:{lab['binding']}"] * 2
    assert frames[0]["data"] == {
        "binding_id": lab["binding"],
        "added": 3,
        "changed": 0,
        "removed": 0,
        "conditions_changed": 0,
    }
    assert (frames[1]["data"]["added"], frames[1]["data"]["removed"]) == (1, 1)  # coalesced


async def test_via_binding_state_and_follow_window_report(
    rt: Runtime, virt: httpx.AsyncClient
) -> None:
    from netmon.reports import data as rdata

    lab = await _lab(rt, virt)
    h = await make_device(virt, name="esx1")
    async with rt.sessionmaker() as s:
        await s.execute(
            text(
                "INSERT INTO template_bindings (device_id, template_id, template_version, "
                "template_source, resolved, resolved_digest, via_binding_id, object_ref) VALUES "
                "(:d, 'vmware_esxi_host', 1, 'builtin', '{}', repeat('a', 64), :b, 'host-1')"
            ),
            {"d": h["id"], "b": lab["binding"]},
        )
        await s.commit()
    await rt.maintenance.reload()
    now = datetime.now(UTC).replace(microsecond=0) - timedelta(seconds=30)  # in the past
    await feed(rt, lab["vc"], full(CLUSTER, host("host-1")), now)
    st = await _state(rt, h["id"])
    assert st is not None and (st["source"], st["state"]) == ("vsphere", "ok")  # mirrored
    await _link(rt, lab["binding"], "host-1", h["id"])
    # the host enters maintenance: the writer opens the follow window
    enter = InventoryDelta(
        full=False, changed=[InventoryChange(ref="host-1", attrs={"maintenance": True})]
    )
    await feed(rt, lab["vc"], enter, now + timedelta(seconds=1))
    await rt.drain()
    await asyncio.sleep(0.1)
    await rt.maintenance.reload()
    assert rt.maintenance.in_maintenance(h["id"])
    leave = InventoryDelta(
        full=False, changed=[InventoryChange(ref="host-1", attrs={"maintenance": False})]
    )
    await feed(rt, lab["vc"], leave, now + timedelta(seconds=5))
    await asyncio.sleep(0.1)
    await rt.maintenance.reload()
    assert not rt.maintenance.in_maintenance(h["id"])
    # the report reads it like any device window (from the started / ended events)
    async with rt.sessionmaker() as s:
        from netmon.models import Device

        dev = await s.get(Device, h["id"])
        ivs = await rdata._maintenance_by_device(  # noqa: SLF001
            s, [dev], now - timedelta(minutes=5), now + timedelta(minutes=5)
        )
    assert ivs.get(h["id"]), ivs
