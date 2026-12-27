"""[1.10 fix] What the user set on a port follows the port by name when a stacked switch renumbers
its interfaces (netmon.ports.renumber, run by the port inventory): connected-equipment kind, port
importance, topology link ends, flap conditions / episodes / tracker, Link-down conditions, and
the "linked sensor" / mark / template views before the sensor's next poll.

The snmpsim recordings of tests/test_if_renumber.py (one community per device state):
run1: 1/1/1=1, 1/1/2=2, 2/1/1=3, 2/1/2=4, 1/2/1=5, 2/2/1=6
run2: 1/1/1=1, 1/1/2=2, 1/2/1=3, 2/1/1=4, 2/2/1=5, 2/1/2=6   (a cycle: 3->4->6->5->3)
dup:  run2 with a second interface named "2/2/1";  gone: run2 without 2/2/1
"""

from __future__ import annotations

from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.ingest.flapping import FlapManager, FlapTracker
from netmon.ports import renumber
from tests.conftest import make_device, make_sensor, requires_db
from tests.test_if_renumber import NAMES_RUN1, NAMES_RUN2, agent  # noqa: F401 (fixture)

IP = "127.0.110.1"


def _names(names: dict[int, str]) -> dict[int, tuple[str, str]]:
    return {i: (n, f"Port {n}") for i, n in names.items()}


# ------------------------------------------------------------------ pure rules
def test_port_moves_renumbered_cycle() -> None:
    moves = renumber.port_moves(NAMES_RUN1, _names(NAMES_RUN2))
    assert moves == {3: 4, 4: 6, 5: 3, 6: 5}
    # idempotent: the next run sees every port at its own ifIndex
    assert renumber.port_moves(NAMES_RUN2, _names(NAMES_RUN2)) == {}


def test_port_moves_rules() -> None:
    # a swap moves both
    assert renumber.port_moves({1: "a", 2: "b"}, {1: ("b", ""), 2: ("a", "")}) == {1: 2, 2: 1}
    # a name stored from ifDescr (no ifName): matched by ifDescr
    assert renumber.port_moves({1: "Port a"}, {1: ("x", "Port x"), 2: ("", "Port a")}) == {1: 2}
    # gone / ambiguous on the device: today's behaviour
    assert renumber.port_moves({1: "a", 2: "b"}, {1: ("b", ""), 2: ("c", "")}) == {2: 1}
    assert renumber.port_moves({1: "a"}, {1: ("x", ""), 2: ("a", ""), 3: ("a", "")}) == {}
    # two ports of the previous snapshot had the name: ifIndex identity
    assert renumber.port_moves({1: "a", 2: "a"}, {3: ("a", ""), 1: ("x", ""), 2: ("y", "")}) == {}
    # no name: stays
    assert renumber.port_moves({1: ""}, {1: ("x", ""), 2: ("", "")}) == {}
    # nothing moves onto an ifIndex whose own port stays there by name (ifName / ifDescr)
    assert renumber.port_moves({1: "a", 2: "b"}, {1: ("x", ""), 2: ("b", "a")}) == {}
    # two names resolving to one interface (ifName of one, ifDescr of the other): neither moves
    assert renumber.port_moves({1: "a", 2: "b"}, {3: ("a", "b"), 1: ("x", ""), 2: ("y", "")}) == {}


def test_rekey_prev() -> None:
    prev = {1: {"if_index": 1, "name": "a"}, 2: {"if_index": 2, "name": "b"}, 3: {"name": "c"}}
    out = renumber.rekey_prev(prev, {1: 2, 2: 4})
    assert out == {
        2: {"if_index": 2, "name": "a"},
        4: {"if_index": 4, "name": "b"},
        3: {"name": "c"},
    }
    assert renumber.rekey_prev(prev, {}) is prev


def test_flap_tracker_follows_port() -> None:
    t = FlapTracker(threshold=3)
    for i, d in enumerate(["down", "up"]):
        t.add((1, 6), d, i * 100.0)
    t.add((1, 4), "down", 0.0)
    t.add((2, 6), "down", 0.0)
    t.renumber(1, {6: 5, 4: 6})
    assert t.count((1, 5), 300.0) == 2 and t.count((1, 6), 300.0) == 1
    assert t.count((2, 6), 300.0) == 1  # another device: untouched
    # the moved port goes on counting where it was: flapping starts on the third transition
    assert t.add((1, 5), "down", 300.0).kind == "start"  # type: ignore[union-attr]


def test_flap_manager_renumber() -> None:
    rt = SimpleNamespace(spawn=lambda c: c.close())
    m = FlapManager(rt)
    m.tracker.mark_flapping((1, 6), 10.0)
    m.suppressed[(1, 6)] = {11}
    m.suppressed[(1, 3)] = {12}
    m._names[(1, 6)] = "2/2/1"
    m.episodes.open[(1, 6)] = "ep"  # type: ignore[assignment]
    m._rebuild_sensor_set()
    m.enabled = True
    m.renumber(1, {6: 5, 3: 4})
    assert m.is_flapping(1, 5) and not m.is_flapping(1, 6)
    assert m.suppressed == {(1, 5): {11}, (1, 4): {12}} and m.suppressed_sensors == {11, 12}
    assert m._names == {(1, 5): "2/2/1"} and m.episodes.open == {(1, 5): "ep"}


# ------------------------------------------------------------------ the port inventory run
async def _refresh(rt: Any, admin: httpx.AsyncClient, did: int) -> None:
    r = await admin.post(f"/api/devices/{did}/ports/refresh")
    assert r.status_code == 202, r.text
    await rt.ports.idle()


async def _ports(admin: httpx.AsyncClient, did: int) -> dict[str, dict[str, Any]]:
    r = await admin.get(f"/api/devices/{did}/ports")
    assert r.status_code == 200, r.text
    return {p["name"]: p for p in r.json()["ports"]}


async def _q(rt: Any, sql: str, **kw: Any) -> list[Any]:
    async with rt.sessionmaker() as s:
        return list((await s.execute(text(sql), kw)).all())


@pytest.fixture
def flap_state(rt: Any) -> Iterator[None]:
    """The runtime is shared by the session's tests: leave its flapping tracker as found."""
    m = rt.flapping
    was = m.enabled
    yield
    m.enabled = was
    m.tracker.clear()
    m.suppressed.clear()
    m._names.clear()
    m.episodes.open.clear()
    m._rebuild_sensor_set()


@requires_db
async def test_settings_follow_renumbered_ports(
    rt: Any,
    admin: httpx.AsyncClient,
    agent: int,  # noqa: F811
    flap_state: None,
) -> None:
    creds = {"version": "v2c", "port": agent, "timeout_s": 1, "retries": 1, "community": "run1"}
    dev = await make_device(
        admin, name="stack-sim", host=IP, snmp_credentials=creds, port_inventory="on"
    )
    other = await make_device(admin, name="core", host="127.0.110.2")
    did = dev["id"]
    await _refresh(rt, admin, did)
    p = await _ports(admin, did)
    assert p["2/2/1"]["if_index"] == 6 and p["1/2/1"]["if_index"] == 5

    # the user's settings: 2/2/1 important + "ap", 1/2/1 not important + "camera"
    for idx, body in ((6, {"important": True}), (5, {"important": False})):
        r = await admin.put(f"/api/devices/{did}/ports/{idx}/importance", json=body)
        assert r.status_code == 200, r.text
    for idx, kind in ((6, "ap"), (5, "camera")):
        r = await admin.put(f"/api/devices/{did}/ports/{idx}/connected-kind", json={"kind": kind})
        assert r.status_code == 200, r.text
    # a manual link 2/2/1 <-> core, the sensor of 2/2/1 (stored ifIndex 6, name 2/2/1)
    r = await admin.post(
        "/api/topology/links",
        json={"a_device_id": did, "a_if_index": 6, "b_device_id": other["id"], "b_port": "x"},
    )
    assert r.status_code == 201, r.text
    link_id = r.json()["id"]
    # the interface sensor of 2/2/1 the importance mark created (stored ifIndex 6, name 2/2/1)
    (sensor,) = await _q(
        rt,
        "SELECT id, config FROM sensors WHERE device_id = :d AND type = 'snmp_interface'",
        d=did,
    )
    assert sensor.config["if_index"] == 6 and sensor.config["if_name"] == "2/2/1"
    # flap history of 2/2/1: a flap condition, an episode, a Link-down condition of 1/2/1
    await rt.event_sensors.flap_condition(did, 6, "Port 2/2/1 is flapping", 6, 15.0)
    async with rt.sessionmaker() as s:
        from netmon.models import Device

        d = await s.get(Device, did)
        trap, _ = await rt.event_sensors.get_or_create(s, d, "trap")
        rule = (
            await s.execute(text("SELECT id FROM event_rules WHERE builtin_key = 'trap_link_down'"))
        ).scalar_one()
        await s.execute(
            text(
                "INSERT INTO event_conditions (sensor_id, source, rule_id, key, status, first_at, "
                "last_at, message) VALUES (:s, 'rule', :r, '5', 'warning', now(), now(), "
                "'1/2/1 down'), (:s, 'rule', :r, '3', 'warning', now(), now(), '2/1/1 down')"
            ),
            {"s": trap.id, "r": rule},
        )
        await s.execute(
            text(
                "INSERT INTO port_flap_episodes (device_id, if_index, port_name, started_at, "
                "ended_at, transitions) VALUES (:d, 6, '2/2/1', now() - interval '2 hours', "
                "now() - interval '1 hour', 8), (:d, 6, 'old port', now() - interval '9 days', "
                "now() - interval '8 days', 5)"
            ),
            {"d": did},
        )
        await s.commit()
    rt.flapping.enabled = True
    rt.flapping.tracker.mark_flapping((did, 6), rt.clock.now().timestamp())

    # the switch renumbers its interfaces; the port inventory runs
    r = await admin.patch(
        f"/api/devices/{did}", json={"snmp_credentials": {**creds, "community": "run2"}}
    )
    assert r.status_code == 200, r.text
    await _refresh(rt, admin, did)
    p = await _ports(admin, did)
    assert p["2/2/1"]["if_index"] == 5 and p["2/1/2"]["if_index"] == 6
    assert p["2/2/1"]["important"] is True and "marked" in p["2/2/1"]["important_reasons"]
    assert p["2/2/1"]["connected_kind_override"] == "ap"
    assert p["1/2/1"]["if_index"] == 3 and p["1/2/1"]["important"] is False
    assert p["1/2/1"]["connected_kind_override"] == "camera"
    for name in ("2/1/2", "2/1/1"):  # the ports now at the old indexes: nothing of theirs
        assert p[name]["connected_kind_override"] is None
        assert "marked" not in p[name]["important_reasons"]
    # the linked sensor shows on its port before its next poll re-points it
    assert p["2/2/1"]["sensor_id"] == sensor.id and p["2/1/2"]["sensor_id"] is None
    assert await _q(
        rt,
        "SELECT if_index, important FROM port_importance_overrides WHERE device_id = :d "
        "ORDER BY if_index",
        d=did,
    ) == [(3, False), (5, True)]
    assert await _q(
        rt,
        "SELECT if_index, kind FROM port_kind_overrides WHERE device_id = :d ORDER BY if_index",
        d=did,
    ) == [(3, "camera"), (5, "ap")]
    (ln,) = await _q(rt, "SELECT a_if_index FROM topology_links WHERE id = :i", i=link_id)
    assert ln.a_if_index == 5
    r = await admin.get("/api/topology/links")
    (out,) = [x for x in r.json()["items"] if x["id"] == link_id]
    assert out["a"]["if_index"] == 5 and out["a"]["sensor_id"] == sensor.id  # before its poll
    for idx, want in ((5, ["core"]), (6, [])):  # the port detail's neighbours
        r = await admin.get(f"/api/devices/{did}/ports/{idx}")
        assert [n["name"] for n in r.json()["neighbors"]] == want, r.text
    conds = await _q(
        rt,
        "SELECT s.type, c.key, c.message FROM event_conditions c JOIN sensors s ON s.id = "
        "c.sensor_id WHERE s.device_id = :d ORDER BY s.type, c.key",
        d=did,
    )
    assert [tuple(c) for c in conds] == [
        ("port_flap", "5", "Port 2/2/1 is flapping"),
        ("trap", "3", "1/2/1 down"),
        ("trap", "4", "2/1/1 down"),
    ]
    eps = await _q(
        rt,
        "SELECT if_index, port_name FROM port_flap_episodes WHERE device_id = :d "
        "ORDER BY port_name",
        d=did,
    )
    assert [tuple(e) for e in eps] == [(5, "2/2/1"), (6, "old port")]  # by name only
    assert rt.flapping.is_flapping(did, 5) and not rt.flapping.is_flapping(did, 6)

    # a second run of the same answer changes nothing (idempotent)
    await _refresh(rt, admin, did)
    assert await _q(
        rt,
        "SELECT if_index FROM port_importance_overrides WHERE device_id = :d ORDER BY if_index",
        d=did,
    ) == [(3,), (5,)]

    # 2/2/1 gone, then ambiguous: today's behaviour, its settings stay at ifIndex 5
    for community in ("gone", "dup"):
        r = await admin.patch(
            f"/api/devices/{did}", json={"snmp_credentials": {**creds, "community": community}}
        )
        await _refresh(rt, admin, did)
        assert await _q(
            rt,
            "SELECT if_index, kind FROM port_kind_overrides WHERE device_id = :d ORDER BY if_index",
            d=did,
        ) == [(3, "camera"), (5, "ap")], community


@requires_db
async def test_mark_sensor_and_template_follow_port(
    rt: Any,
    admin: httpx.AsyncClient,
    agent: int,  # noqa: F811
) -> None:
    """Before the sensor's next poll: the importance mark finds the port's own sensor, and a
    template apply neither duplicates it nor removes it as unselected."""
    from netmon.ports import mark_sensor

    creds = {"version": "v2c", "port": agent, "timeout_s": 1, "retries": 1, "community": "run1"}
    dev = await make_device(
        admin, name="stack-sim2", host=IP, snmp_credentials=creds, port_inventory="on"
    )
    did = dev["id"]
    await _refresh(rt, admin, did)
    sensor = await make_sensor(
        admin, did, "snmp_interface", {"if_index": 6, "if_name": "2/2/1"}, name="2/2/1"
    )
    await admin.patch(
        f"/api/devices/{did}", json={"snmp_credentials": {**creds, "community": "run2"}}
    )
    await _refresh(rt, admin, did)
    async with rt.sessionmaker() as s:
        assert [x.id for x in await mark_sensor.port_sensors(s, did, 5)] == [sensor["id"]]
        assert await mark_sensor.port_sensors(s, did, 6) == []
    # apply the generic template for 2/2/1 (ifIndex 5) and 2/1/2 (6), removing the unselected
    r = await admin.post(
        f"/api/devices/{did}/apply-template",
        json={
            "template_id": "generic_snmp",
            "interfaces": [5, 6],
            "remove_unselected_interfaces": True,
        },
    )
    assert r.status_code in (200, 202), r.text
    if r.status_code == 202:
        from tests.test_ops_api import wait_state

        await wait_state(admin, r.json()["operation"]["id"], "succeeded", "partial", "failed")
    rows = await _q(
        rt,
        "SELECT id, config->>'if_index' AS i, config->>'if_name' AS n FROM sensors "
        "WHERE device_id = :d AND type = 'snmp_interface' ORDER BY id",
        d=did,
    )
    # 2/2/1 keeps its one sensor (not removed, not duplicated); 2/1/2 gets one at ifIndex 6
    assert [(r.id == sensor["id"], r.n) for r in rows] == [(True, "2/2/1"), (False, "2/1/2")]
    assert rows[1].i == "6"
