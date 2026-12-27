"""[1.11 x 1.10 fix] The poller's interface re-point (1.10: an `snmp_interface` sensor follows its
port by name, `config_update`) on a 1.11 template link, whose sensors carry an item key unique
per link (`["snmp_interface",N]`), next to interface discovery's own re-point (`moved`):

- the poller's re-point takes the item key of the new ifIndex in the same transaction, so a
  later discovery sync can add a sensor at the old ifIndex (no duplicate, no unique violation,
  the moved sensor keeps its id and history);
- discovery then moves only the object (the sensor is already there: not `moved` again, no
  counter reset), and the poller finds its port where discovery re-pointed it (no-op);
- two ports that swapped ifIndex (each sensor's new key held by the other): the first poll
  re-points both (`services.if_repoint`), discovery then only moves the objects; when the
  holder of the new key stays (its port did not move), the poller refuses the re-point
  (ifIndex and item key kept, status `unknown` with the reason, nothing stored);
- keep_days removal never deletes a sensor that followed its port by name (its old object is
  gone, the sensor is not)."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.links.discovery import interfaces as disc
from netmon.links.discovery import store
from netmon.poller.checks import snmp_interface
from tests import test_discovery_keep_days as _kd
from tests import test_discovery_rules_api as _api
from tests.conftest import requires_db
from tests.test_discovery_rules_api import DOWN, ETH, TID_IF, UP, IfBox, _if_device, _if_rule, _ifs

if_template = _api.if_template
audit_on, no_background_sync, clock = _kd.audit_on, _kd.no_background_sync, _kd.clock


@pytest.fixture
def ifbox() -> Iterator[IfBox]:
    b = IfBox("127.0.7.151")
    yield b
    b.stop()


async def _run(admin: httpx.AsyncClient, sensor_id: int) -> dict[str, Any]:
    r = await admin.post(f"/api/sensors/{sensor_id}/run")
    assert r.status_code == 200, r.text
    return r.json()


async def _sensor(rt: Any, sensor_id: int) -> dict[str, Any]:
    async with rt.sessionmaker() as s:
        row = (
            await s.execute(
                text(
                    "SELECT id, config, item_key, link_id, status, status_message, state, enabled "
                    "FROM sensors WHERE id = :i"
                ),
                {"i": sensor_id},
            )
        ).one()
        return dict(row._mapping)


async def _points(rt: Any, sensor_id: int) -> int:
    async with rt.sessionmaker() as s:
        return int(
            (
                await s.execute(
                    text("SELECT count(*) FROM measurements WHERE sensor_id = :i"), {"i": sensor_id}
                )
            ).scalar_one()
        )


async def _objects(viewer: httpx.AsyncClient, rid: int) -> list[tuple[Any, ...]]:
    items = (await viewer.get(f"/api/discovery-rules/{rid}/objects")).json()["items"]
    return sorted((o["label"], o["present"], o["sensor_id"]) for o in items)


# ---------------------------------------------------------------- pure: one rule for both
def test_discovery_follows_a_sensor_the_poller_moved() -> None:
    items = [
        {"if_index": 12, "name": "eth1", "descr": "eth1"},
        {"if_index": 1, "name": "eth3", "descr": "eth3"},
    ]
    stored = {
        store.key_text(disc.if_key(1)): SimpleNamespace(label="eth1"),
        store.key_text(disc.if_key(2)): SimpleNamespace(label="eth2"),
    }
    moved = SimpleNamespace(
        id=7, link_id=3, type="snmp_interface", config={"if_index": 12, "if_name": "eth1"}
    )
    [m] = disc.renumbered(items, stored, [moved], 3)
    assert (m["from"], m["to"], m["sensor"], m["followed"]) == (1, 12, None, 7)
    # the same sensor not yet moved: discovery re-points it
    at_old = SimpleNamespace(**{**vars(moved), "config": {"if_index": 1, "if_name": "eth1"}})
    [m] = disc.renumbered(items, stored, [at_old], 3)
    assert (m["sensor"], m["followed"]) == (at_old, None)
    # another sensor of the device at the new ifIndex (another name): not a move
    other = SimpleNamespace(**{**vars(moved), "config": {"if_index": 12, "if_name": "x"}})
    assert disc.renumbered(items, stored, [other], 3) == []
    # the poller's rule (services.if_identity): ifName first, then ifDescr; the port at the
    # old ifIndex answering the name by ifDescr keeps it
    items2 = [
        {"if_index": 1, "name": "", "descr": "eth1"},
        {"if_index": 5, "name": "eth1", "descr": "x"},
    ]
    assert disc.renumbered(items2, stored, [], 3) == []


# ---------------------------------------------------------------- poller first, then discovery
@requires_db
async def test_poller_repoint_takes_the_item_key(
    rt: Any, admin: httpx.AsyncClient, viewer: httpx.AsyncClient, if_template: Any, ifbox: IfBox
) -> None:
    await ifbox.serve([(1, "eth1", ETH, UP), (2, "eth2", ETH, UP)])
    dev = await _if_device(admin, ifbox, "rn-links")
    s1 = (await _ifs(rt, dev["id"]))[1]
    assert s1.item_key == '["snmp_interface",1]' and s1.link_id is not None
    rid = await _if_rule(admin, dev)  # the baseline: eth1 @1, eth2 @2
    assert (await _run(admin, s1.id))["ok"] is True
    before = await _points(rt, s1.id)
    assert before > 0
    # the device renumbers: eth1 1 -> 12, a new port eth3 at ifIndex 1 (eth1's old one)
    await ifbox.serve([(1, "eth3", ETH, UP), (2, "eth2", ETH, UP), (12, "eth1", ETH, UP)])
    r = await _run(admin, s1.id)
    assert r["ok"] is True and "renumbered" in (r.get("message") or r.get("status_message") or "")
    s = await _sensor(rt, s1.id)
    assert s["config"]["if_index"] == 12 and s["item_key"] == '["snmp_interface",12]'
    # discovery: eth3 is new at ifIndex 1 (its item key is free), eth1's object follows its
    # sensor (not `moved` again), nothing gone, no unique violation
    pv = (await admin.post(f"/api/discovery-rules/{rid}/preview")).json()
    assert pv["moved"] == [] and [n["name"] for n in pv["new"]] == ["eth3"]
    r = await admin.post(f"/api/discovery-rules/{rid}/run")
    assert r.status_code == 200, r.text
    out = r.json()
    assert [a["name"] for a in out["added"]] == ["eth3"]
    assert (out["moved"], out["missing"], out["removed"]) == ([], [], [])
    ifs = await _ifs(rt, dev["id"])
    assert set(ifs) == {1, 12} and ifs[12].id == s1.id
    assert ifs[1].item_key == '["snmp_interface",1]' and ifs[1].link_id == s1.link_id
    assert await _objects(viewer, rid) == [
        ("eth1", True, s1.id), ("eth2", True, None), ("eth3", True, ifs[1].id),
    ]  # fmt: skip
    # stable; the poller finds its port (no re-point); the history stayed with the sensor
    out = (await admin.post(f"/api/discovery-rules/{rid}/run")).json()
    assert (out["added"], out["moved"], out["missing"]) == ([], [], [])
    assert (await _run(admin, s1.id))["ok"] is True
    s = await _sensor(rt, s1.id)
    assert s["config"]["if_index"] == 12 and s["item_key"] == '["snmp_interface",12]'
    assert await _points(rt, s1.id) > before


# ---------------------------------------------------------------- a swap: one poll, then discovery
@requires_db
async def test_swap_moved_by_the_poller_then_discovery(
    rt: Any, admin: httpx.AsyncClient, viewer: httpx.AsyncClient, if_template: Any, ifbox: IfBox
) -> None:
    await ifbox.serve([(1, "eth1", ETH, UP), (2, "eth2", ETH, UP)])
    dev = await _if_device(admin, ifbox, "rn-swap")
    r = await admin.post(
        f"/api/devices/{dev['id']}/apply-template", json={"template_id": TID_IF, "interfaces": [2]}
    )
    assert r.status_code == 200, r.text
    ifs = await _ifs(rt, dev["id"])
    s1, s2 = ifs[1], ifs[2]
    rid = await _if_rule(admin, dev)
    assert (await _run(admin, s1.id))["ok"] is True
    points = await _points(rt, s1.id)
    # the two ports swap ifIndex: each sensor's new ifIndex is the other's item. The first
    # poll re-points both (services.if_repoint: two steps through temporary keys)
    await ifbox.serve([(1, "eth2", ETH, UP), (2, "eth1", ETH, UP)])
    assert (await _run(admin, s1.id))["ok"] is True
    for sid, idx in ((s1.id, 2), (s2.id, 1)):
        s = await _sensor(rt, sid)
        assert s["config"]["if_index"] == idx and s["item_key"] == f'["snmp_interface",{idx}]'
        assert snmp_interface.BLOCKED_KEY not in (s["state"] or {})
    assert await _points(rt, s1.id) > points  # its own port's values (ifIndex 2)
    # discovery: the objects follow their sensors (not `moved` again, counters kept)
    out = (await admin.post(f"/api/discovery-rules/{rid}/run")).json()
    assert (out["moved"], out["added"], out["missing"]) == ([], [], [])
    assert await _objects(viewer, rid) == [("eth1", True, s1.id), ("eth2", True, s2.id)]
    for sid, idx in ((s1.id, 2), (s2.id, 1)):
        r = await _run(admin, sid)
        assert r["ok"] is True, r
        s = await _sensor(rt, sid)
        assert s["config"]["if_index"] == idx and s["item_key"] == f'["snmp_interface",{idx}]'
        assert s["status"] != "unknown"


# ---------------------------------------------------------------- refused: the holder stays
@requires_db
async def test_repoint_refused_when_the_holder_stays(
    rt: Any, admin: httpx.AsyncClient, viewer: httpx.AsyncClient, if_template: Any, ifbox: IfBox
) -> None:
    await ifbox.serve([(1, "eth1", ETH, UP), (2, "eth2", ETH, UP)])
    dev = await _if_device(admin, ifbox, "rn-held")
    r = await admin.post(
        f"/api/devices/{dev['id']}/apply-template", json={"template_id": TID_IF, "interfaces": [2]}
    )
    assert r.status_code == 200, r.text
    ifs = await _ifs(rt, dev["id"])
    s1, s2 = ifs[1], ifs[2]
    rid = await _if_rule(admin, dev)
    assert (await _run(admin, s1.id))["ok"] is True
    points = await _points(rt, s1.id)
    # eth1 now at ifIndex 2, eth2 answered nowhere: the sensor of eth2 stays (ifIndex
    # identity) and holds ifIndex 2's item key: the unique index decides, eth1's is refused
    await ifbox.serve([(1, "eth9", ETH, UP), (2, "eth1", ETH, UP)])
    await _run(admin, s1.id)
    s = await _sensor(rt, s1.id)
    assert s["config"]["if_index"] == 1 and s["item_key"] == '["snmp_interface",1]'
    assert s["status"] == "unknown" and s["enabled"]
    assert s["status_message"] == snmp_interface.blocked_message("eth1", 2, 1)
    assert s["state"][snmp_interface.BLOCKED_KEY] == 2
    assert await _points(rt, s1.id) == points  # nothing of another port stored
    s = await _sensor(rt, s2.id)
    assert s["config"]["if_index"] == 2 and s["item_key"] == '["snmp_interface",2]'
    assert rid


# ---------------------------------------------------------------- keep_days
@requires_db
async def test_keep_days_keeps_a_sensor_that_followed_its_port(
    rt: Any,
    admin: httpx.AsyncClient,
    viewer: httpx.AsyncClient,
    if_template: Any,
    ifbox: IfBox,
    clock: Any,
) -> None:
    await ifbox.serve([(1, "eth1", ETH, UP), (12, "old", ETH, DOWN)])
    dev = await _if_device(admin, ifbox, "rn-keep")
    s1 = (await _ifs(rt, dev["id"]))[1]
    rid = await _if_rule(admin, dev)  # eth1 @1, old @12
    r = await admin.patch(f"/api/discovery-rules/{rid}", json={"keep_days": 2})
    assert r.status_code == 200, r.text
    # eth1 moves to ifIndex 12 (where a recorded port was); the poller follows it first
    await ifbox.serve([(12, "eth1", ETH, UP)])
    await _run(admin, s1.id)
    s = await _sensor(rt, s1.id)
    assert s["config"]["if_index"] == 12 and s["item_key"] == '["snmp_interface",12]'
    # discovery cannot move eth1's object (ifIndex 12 is another recorded object's): the
    # object at 1 is gone, the one at 12 is the sensor's
    out = (await admin.post(f"/api/discovery-rules/{rid}/run")).json()
    assert (out["moved"], out["missing"], out["added"]) == ([], [], [])
    assert await _objects(viewer, rid) == [("eth1", False, None), ("eth1", True, s1.id)]
    # past keep_days: the gone object goes, the sensor that followed its port stays
    clock[0] += timedelta(days=3)
    out = (await admin.post(f"/api/discovery-rules/{rid}/run")).json()
    assert out["removed"] == [{"key": ["snmp_interface", 1], "name": "eth1", "sensor_id": None}]
    ifs = await _ifs(rt, dev["id"])
    assert set(ifs) == {12} and ifs[12].id == s1.id and ifs[12].enabled
    assert await _objects(viewer, rid) == [("eth1", True, s1.id)]
