"""[infra-S1] S1-12 `dependency_mode = 'infra'` (data-model § `dependency_mode = 'infra'`):
the effective parent is the VM's current `runs_on` host (device mode, or a group in `infra`
mode: each VM its own host, a device without a relation has no parent), a vMotion moves the
parent without user action, the host's dependency sensor is its ping else its binding
availability sensor, the feature OFF resolves `infra` as none, and the API validation
(`409 feature_disabled` while OFF, ids must be null). Relations are inserted directly (the
inventory writer that maintains them is S1-08)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.clock import FakeClock
from netmon.poller.processor import persist
from netmon.poller.types import CheckResult
from netmon.runtime import Runtime
from netmon.services import dependencies as deps
from netmon.services.status import Inventory, load_inventory
from tests.conftest import default_group_id, make_device, make_sensor, requires_db

UP = CheckResult(True, "", {"latency_ms": 1.0, "packet_loss_pct": 0.0})
DOWN = CheckResult(False, "Host unreachable")


# ---------------------------------------------------------------- pure
def _inv(**runs_on: int) -> Inventory:
    inv = Inventory()
    inv.groups = {
        1: {"parent_id": None, "dependency_mode": "inherit", "name": "root"},
        2: {"parent_id": 1, "dependency_mode": "infra", "name": "VMs"},
    }
    inv.devices = {
        10: {"group_id": 1, "name": "esx1", "enabled": True, "dependency_mode": "inherit"},
        11: {"group_id": 1, "name": "esx2", "enabled": True, "dependency_mode": "inherit"},
        20: {"group_id": 1, "name": "vm-a", "enabled": True, "dependency_mode": "infra"},
        21: {"group_id": 2, "name": "vm-b", "enabled": True, "dependency_mode": "inherit"},
        22: {"group_id": 2, "name": "phys", "enabled": True, "dependency_mode": "inherit"},
        23: {"group_id": 1, "name": "vm-c", "enabled": True, "dependency_mode": "none"},
    }
    inv.runs_on = {int(k[1:]): v for k, v in runs_on.items()}
    return inv


def test_effective_parent_pure() -> None:
    inv = _inv(d20=10, d21=11, d23=10)
    assert deps.effective_parent(inv, 20) == deps.EffectiveParent(10, None, "infra", None)
    assert deps.effective_parent(inv, 21) == deps.EffectiveParent(11, None, "infra", 2)
    assert deps.effective_parent(inv, 22) is None  # a device below without a relation
    assert deps.effective_parent(inv, 23) is None  # its own `none` wins
    assert deps.effective_parent(inv, 10) is None
    # vMotion: the parent follows the relation
    inv.runs_on[20] = 11
    assert deps.effective_parent(inv, 20).device_id == 11
    # feature OFF (empty runs_on) or host deleted: as none
    assert deps.effective_parent(_inv(), 20) is None
    assert deps.effective_parent(_inv(), 21) is None
    gone = _inv(d20=99)
    assert deps.effective_parent(gone, 20) is None
    assert deps.find_cycle(inv) is None


def test_dependency_sensor_ping_then_availability() -> None:
    inv = _inv(d20=10)
    inv.sensors = {
        100: {"device_id": 10, "type": "vsphere", "enabled": True, "sort_order": 0},
        101: {"device_id": 10, "type": "ping", "enabled": True, "sort_order": 5},
    }
    inv.availability = {10: 100}
    assert deps.dependency_sensor(inv, 10) == 101  # the ping first
    inv.sensors[101]["enabled"] = False
    assert deps.dependency_sensor(inv, 10) == 100  # else the binding availability sensor
    inv.availability = {}
    assert deps.dependency_sensor(inv, 10) is None  # else whole device


# ---------------------------------------------------------------- database
@pytest.fixture
async def virt(rt: Runtime, admin: httpx.AsyncClient) -> AsyncIterator[httpx.AsyncClient]:
    r = await admin.put("/api/settings", json={"feature_infra_virtualization_enabled": True})
    assert r.status_code == 200, r.text
    try:
        yield admin
    finally:
        await admin.put("/api/settings", json={"feature_infra_virtualization_enabled": False})


@pytest.fixture
async def clock(rt: Runtime, admin: httpx.AsyncClient) -> AsyncIterator[FakeClock]:
    old = rt.clock
    fake = FakeClock(datetime.now(UTC).replace(microsecond=0))
    rt.clock = fake
    yield fake
    rt.clock = old


async def _vcenter(rt: Runtime, vc_id: int) -> int:
    async with rt.sessionmaker() as s:
        b = (
            await s.execute(
                text(
                    "INSERT INTO template_bindings (device_id, template_id, template_version, "
                    "template_source, resolved, resolved_digest) VALUES (:d, 'vmware_vcenter', "
                    "1, 'builtin', '{}', repeat('a', 64)) RETURNING id"
                ),
                {"d": vc_id},
            )
        ).scalar_one()
        await s.commit()
    return int(b)


async def runs_on(rt: Runtime, binding: int, vm: int, host: int | None) -> None:
    """The VM's `runs_on` relation (what the inventory writer keeps; S1-08)."""
    async with rt.sessionmaker() as s:
        await s.execute(
            text("DELETE FROM infra_relations WHERE from_device_id = :v AND kind = 'runs_on'"),
            {"v": vm},
        )
        if host is not None:
            await s.execute(
                text(
                    "INSERT INTO infra_relations (from_device_id, kind, to_device_id, source, "
                    "binding_id) VALUES (:v, 'runs_on', :h, 'vsphere', :b)"
                ),
                {"v": vm, "h": host, "b": binding},
            )
        await s.commit()
    rt.cascade.invalidate()


async def _eff(admin: httpx.AsyncClient, did: int) -> Any:
    return (await admin.get(f"/api/devices/{did}")).json()["effective_dependency"]


@requires_db
async def test_api_validation_and_off(rt: Runtime, admin: httpx.AsyncClient) -> None:
    d = await make_device(admin, name="vm-val")
    gid = await default_group_id(admin)
    body = {"dependency": {"mode": "infra"}}
    for url in (f"/api/devices/{d['id']}", f"/api/groups/{gid}"):
        r = await admin.patch(url, json=body)
        assert r.status_code == 409, r.text
        err = r.json()["error"]
        assert err["code"] == "feature_disabled"
        assert err["details"] == [{"feature": "infra_virtualization"}]
    await admin.put("/api/settings", json={"feature_infra_virtualization_enabled": True})
    try:
        r = await admin.patch(
            f"/api/devices/{d['id']}",
            json={"dependency": {"mode": "infra", "device_id": d["id"]}},
        )
        assert r.status_code == 422
        assert r.json()["error"]["details"][0]["loc"] == ["body", "dependency", "device_id"]
        r = await admin.patch(f"/api/devices/{d['id']}", json=body)
        assert r.status_code == 200, r.text
        assert r.json()["dependency"]["mode"] == "infra"
        assert r.json()["dependency"]["device_id"] is None
        assert r.json()["effective_dependency"] is None  # no relation yet
        r = await admin.post(
            "/api/devices/dependencies",
            json={"items": [{"device_id": d["id"], "dependency": {"mode": "infra"}}]},
        )
        assert r.status_code == 200, r.text
        # the old modes still work
        for mode in ("none", "inherit"):
            r = await admin.patch(f"/api/devices/{d['id']}", json={"dependency": {"mode": mode}})
            assert r.status_code == 200 and r.json()["dependency"]["mode"] == mode
    finally:
        await admin.put("/api/settings", json={"feature_infra_virtualization_enabled": False})


@requires_db
async def test_vm_follows_its_host(rt: Runtime, virt: httpx.AsyncClient, clock: FakeClock) -> None:
    admin = virt
    vc = await make_device(admin, name="vc1", host="127.0.7.1")
    h1 = await make_device(admin, name="esx1", host="127.0.7.2")
    h2 = await make_device(admin, name="esx2", host="127.0.7.3")
    vm = await make_device(admin, name="web01", host="127.0.7.4")
    p1 = await make_sensor(admin, h1["id"], "ping", name="Ping")
    vm_s = await make_sensor(admin, vm["id"], "ping", name="Ping")
    b = await _vcenter(rt, vc["id"])
    r = await admin.patch(f"/api/devices/{vm['id']}", json={"dependency": {"mode": "infra"}})
    assert r.status_code == 200
    await runs_on(rt, b, vm["id"], h1["id"])
    eff = await _eff(admin, vm["id"])
    assert eff == {
        "device_id": h1["id"],
        "device_name": "esx1",
        "sensor_id": p1["id"],
        "sensor_name": "Ping",
        "source": "infra",
        "group_id": None,
        "parent_down": False,
    }
    # host down -> the VM's failing sensor is unreachable with the host's name
    await persist(rt, p1["id"], UP, 1.0, clock.now())
    await persist(rt, vm_s["id"], UP, 1.0, clock.now())
    await rt.drain()
    clock.advance(1)
    await persist(rt, p1["id"], DOWN, 1.0, clock.now())
    await rt.drain()
    clock.advance(1)
    await persist(rt, vm_s["id"], DOWN, 1.0, clock.now())
    await rt.drain()
    s = (await admin.get(f"/api/sensors/{vm_s['id']}")).json()
    assert s["status"] == "unreachable"
    assert s["status_message"].startswith("Unreachable (parent esx1 down): ")
    # vMotion: the parent follows without user action; esx2 has no ping but an availability
    # sensor of its binding (`sensors[].availability`)
    async with rt.sessionmaker() as sess:
        hb = (
            await sess.execute(
                text(
                    "INSERT INTO template_bindings (device_id, template_id, template_version, "
                    "template_source, resolved, resolved_digest, via_binding_id, object_ref) "
                    "VALUES (:d, 'vmware_esxi_host', 1, 'builtin', CAST(:r AS jsonb), "
                    "repeat('a', 64), :b, 'host-2') RETURNING id"
                ),
                {
                    "d": h2["id"],
                    "b": b,
                    "r": '{"sensors": [{"id": "cpu"}, {"id": "state", "availability": true}]}',
                },
            )
        ).scalar_one()
        ids = {}
        for key in ("cpu", "state"):
            ids[key] = (
                await sess.execute(
                    text(
                        "INSERT INTO sensors (device_id, name, type, config, status, "
                        "status_message) VALUES (:d, :n, 'vsphere', CAST(:c AS jsonb), 'up', '') "
                        "RETURNING id"
                    ),
                    {
                        "d": h2["id"],
                        "n": key,
                        "c": f'{{"binding_id": {hb}, "query": "host", "sensor": "{key}"}}',
                    },
                )
            ).scalar_one()
        await sess.commit()
    await runs_on(rt, b, vm["id"], h2["id"])
    eff = await _eff(admin, vm["id"])
    assert (eff["device_id"], eff["sensor_id"], eff["source"]) == (h2["id"], ids["state"], "infra")
    async with rt.sessionmaker() as sess:
        inv = await load_inventory(sess)
    assert inv.runs_on[vm["id"]] == h2["id"] and inv.availability[h2["id"]] == ids["state"]
    # feature OFF: infra resolves as none (no suppression from stale data)
    await admin.put("/api/settings", json={"feature_infra_virtualization_enabled": False})
    assert await _eff(admin, vm["id"]) is None
    async with rt.sessionmaker() as sess:
        assert (await load_inventory(sess)).runs_on == {}
    await admin.put("/api/settings", json={"feature_infra_virtualization_enabled": True})


@requires_db
async def test_group_infra_each_vm_its_own_host(rt: Runtime, virt: httpx.AsyncClient) -> None:
    admin = virt
    root = await default_group_id(admin)
    g = (await admin.post("/api/groups", json={"name": "VMs", "parent_id": root})).json()
    vc = await make_device(admin, name="vc2")
    h1 = await make_device(admin, name="esx-a")
    h2 = await make_device(admin, name="esx-b")
    v1 = await make_device(admin, name="vm-1", group_id=g["id"])
    v2 = await make_device(admin, name="vm-2", group_id=g["id"])
    phys = await make_device(admin, name="backup-srv", group_id=g["id"])
    r = await admin.patch(f"/api/groups/{g['id']}", json={"dependency": {"mode": "infra"}})
    assert r.status_code == 200, r.text
    assert r.json()["dependency"] == {
        "mode": "infra",
        "device_id": None,
        "device_name": None,
        "sensor_id": None,
        "sensor_name": None,
    }
    b = await _vcenter(rt, vc["id"])
    await runs_on(rt, b, v1["id"], h1["id"])
    await runs_on(rt, b, v2["id"], h2["id"])
    e1, e2 = await _eff(admin, v1["id"]), await _eff(admin, v2["id"])
    assert (e1["device_id"], e1["source"], e1["group_id"]) == (h1["id"], "infra", g["id"])
    assert (e2["device_id"], e2["group_id"]) == (h2["id"], g["id"])
    assert e1["sensor_id"] is None  # no ping, no availability sensor: whole device
    assert await _eff(admin, phys["id"]) is None  # never the group's own device: none
