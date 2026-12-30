"""[1.11] Migration 0054: a port absent from one port inventory run that comes back under a new
ifIndex keeps what the user set on it (connected-equipment kind, importance, a manual topology
link end, its flap condition and episodes), by the name stored beside them
(netmon.ports.renumber: `remembered_moves`, `apply_moves`, `refresh_names`, `remembered`).

snmpsim recordings (one community per device state; ifName = the name, ifDescr = "Port <name>"):
run1:   1/1/1=1, 1/1/2=2, 2/1/1=3, 2/1/2=4, 1/2/1=5, 2/2/1=6
absent: stack member 2 down: 1/1/1=1, 1/1/2=2, 1/2/1=3 (renumbered onto 2/1/1's old ifIndex)
back:   member 2 back under new ifIndexes: ... 1/2/1=3, 2/1/1=10, 2/1/2=11, 2/2/1=12
dup:    back, with a second interface named 2/2/1 (=13): ambiguous, today's behaviour
"""

from __future__ import annotations

import socket
from collections.abc import Iterator
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.ports import renumber
from tests.conftest import make_device, requires_db
from tests.snmpsim_agents import start_agent
from tests.test_if_renumber import records
from tests.test_port_renumber import _ports, _q, _refresh, flap_state  # noqa: F401

IP = "127.0.111.54"
RUN1 = {1: "1/1/1", 2: "1/1/2", 3: "2/1/1", 4: "2/1/2", 5: "1/2/1", 6: "2/2/1"}
ABSENT = {1: "1/1/1", 2: "1/1/2", 3: "1/2/1"}
BACK = {1: "1/1/1", 2: "1/1/2", 3: "1/2/1", 10: "2/1/1", 11: "2/1/2", 12: "2/2/1"}


def _names(names: dict[int, str]) -> dict[int, tuple[str, str]]:
    return {i: (n, f"Port {n}") for i, n in names.items()}


# ------------------------------------------------------------------ pure rule
def test_remembered_moves_rules() -> None:
    prev = {1: "a", 3: "c"}  # the previous run: "b" (was at 2) absent
    back = {1: ("a", ""), 3: ("c", ""), 7: ("b", "")}
    assert renumber.remembered_moves(prev, {(2, "b")}, _names_raw(back), {}) == {(2, "b"): 7}
    # back at its own ifIndex: nothing to move
    assert renumber.remembered_moves(prev, {(2, "b")}, {2: ("b", ""), 1: ("a", "")}, {}) == {}
    # matched by ifDescr when the name was stored from ifDescr
    assert renumber.remembered_moves(prev, {(2, "Port b")}, {7: ("x", "Port b")}, {}) == {
        (2, "Port b"): 7
    }
    # still absent, or ambiguous on the device: kept (today's behaviour)
    assert renumber.remembered_moves(prev, {(2, "b")}, {1: ("a", "")}, {}) == {}
    assert renumber.remembered_moves(prev, {(2, "b")}, {7: ("b", ""), 8: ("b", "")}, {}) == {}
    # a port seen in the previous run follows the 1.10 rule, not this one
    assert renumber.remembered_moves(prev, {(5, "a")}, {9: ("a", "")}, {}) == {}
    # never onto a 1.10 move's target, nor onto an ifIndex whose own port stays there by name
    assert renumber.remembered_moves(prev, {(2, "b")}, {7: ("b", "")}, {1: 7}) == {}
    assert renumber.remembered_moves(prev, {(2, "b")}, {3: ("c", "b")}, {}) == {}
    # two remembered names resolving to one interface: neither moves
    assert renumber.remembered_moves({}, {(2, "b"), (4, "d")}, {7: ("b", "d")}, {}) == {}
    # no name: nothing
    assert renumber.remembered_moves(prev, {(2, "")}, {7: ("", "")}, {}) == {}
    # a parked row (negative ifIndex) re-attaches the same way
    assert renumber.remembered_moves(prev, {(-1, "b")}, back, {}) == {(-1, "b"): 7}


def _names_raw(x: dict[int, tuple[str, str]]) -> dict[int, tuple[str, str]]:
    return x


def test_plan_slots_parks_a_remembered_row_a_move_displaces() -> None:
    items = {
        3: {"slot": 3, "dest": 3, "kind": None, "name": "2/1/1"},  # remembered (absent)
        5: {"slot": 5, "dest": 3, "kind": "snap", "name": "1/2/1"},  # 1.10 move onto 3
    }
    final, drop, park = renumber._plan_slots(items, lambda _v, s: s, park_named=True)
    assert final[5] == 3 and park == {3} and drop == set()
    # an unnamed row a 1.10 move lands on: replaced, as in 1.10
    items[3]["name"] = ""
    final, drop, park = renumber._plan_slots(items, lambda _v, s: s, park_named=True)
    assert final[5] == 3 and drop == {3} and park == set()
    # a remembered arrival onto an unnamed row: refused (both stay)
    items[5]["kind"] = "mem"
    final, drop, park = renumber._plan_slots(items, lambda _v, s: s, park_named=True)
    assert final == {3: 3, 5: 5} and not drop and not park
    # without parking (conditions): a remembered row is never overwritten, the arrival stays
    items[3]["name"], items[5]["kind"] = "2/1/1", "snap"
    final, drop, park = renumber._plan_slots(items, lambda _v, s: s, park_named=False)
    assert final == {3: 3, 5: 5} and not drop and not park


def test_named_rules() -> None:
    names = _names(BACK)
    prev, at = {6: "2/2/1"}, {6: "T1"}
    # an unnamed row at a port gets its name; at no port it stays unknown
    assert renumber._named(12, None, None, names, prev, at, "NOW") == ("2/2/1", None)
    assert renumber._named(99, None, None, names, prev, at, "NOW") == (None, None)
    # its port answers at its ifIndex: seen
    assert renumber._named(12, "2/2/1", "T0", names, prev, at, "NOW") == ("2/2/1", None)
    # absent now: remembered since the last run that saw it (else since now); kept after that
    assert renumber._named(6, "2/2/1", None, _names(ABSENT), prev, at, "NOW") == ("2/2/1", "T1")
    assert renumber._named(4, "2/1/2", None, _names(ABSENT), prev, at, "NOW") == ("2/1/2", "NOW")
    assert renumber._named(6, "2/2/1", "T0", _names(ABSENT), prev, at, "NOW") == ("2/2/1", "T0")


# ------------------------------------------------------------------ the port inventory run
@pytest.fixture(scope="module")
def agent54() -> Iterator[int]:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind((IP, 0))
    port = s.getsockname()[1]
    s.close()
    a = start_agent(
        IP,
        port,
        {
            "run1": records(RUN1),
            "absent": records(ABSENT),
            "back": records(BACK),
            "dup": records(BACK | {13: "2/2/1"}),
        },
    )
    if a is None:
        pytest.skip("snmpsim not available")
    yield port
    a.stop()


async def _community(admin: httpx.AsyncClient, did: int, creds: dict, community: str) -> None:
    r = await admin.patch(
        f"/api/devices/{did}", json={"snmp_credentials": {**creds, "community": community}}
    )
    assert r.status_code == 200, r.text


async def _device_ports(admin: httpx.AsyncClient, did: int) -> dict[str, Any]:
    r = await admin.get(f"/api/devices/{did}/ports")
    assert r.status_code == 200, r.text
    return r.json()


@requires_db
async def test_port_absent_for_one_run_comes_back_with_its_settings(
    rt: Any,
    admin: httpx.AsyncClient,
    agent54: int,
    flap_state: None,  # noqa: F811
) -> None:
    creds = {"version": "v2c", "port": agent54, "timeout_s": 1, "retries": 1, "community": "run1"}
    dev = await make_device(
        admin, name="stack-54", host=IP, snmp_credentials=creds, port_inventory="on"
    )
    other = await make_device(admin, name="core-54", host="127.0.111.55")
    did = dev["id"]
    await _refresh(rt, admin, did)
    # the user's settings: 2/2/1 important + "ap" + a manual link, 2/1/1 "camera", 1/2/1 "printer"
    r = await admin.put(f"/api/devices/{did}/ports/6/importance", json={"important": True})
    assert r.status_code == 200, r.text
    for idx, kind in ((6, "ap"), (3, "camera"), (5, "printer")):
        r = await admin.put(f"/api/devices/{did}/ports/{idx}/connected-kind", json={"kind": kind})
        assert r.status_code == 200, r.text
    r = await admin.post(
        "/api/topology/links",
        json={"a_device_id": did, "a_if_index": 6, "b_device_id": other["id"], "b_port": "x"},
    )
    assert r.status_code == 201, r.text
    link_id = r.json()["id"]
    # flap history of 2/2/1: a flap condition and an episode
    await rt.event_sensors.flap_condition(did, 6, "Port 2/2/1 is flapping", 6, 15.0)
    async with rt.sessionmaker() as s:
        await s.execute(
            text(
                "INSERT INTO port_flap_episodes (device_id, if_index, port_name, started_at, "
                "ended_at, transitions) VALUES (:d, 6, '2/2/1', now() - interval '2 hours', "
                "now() - interval '1 hour', 8)"
            ),
            {"d": did},
        )
        await s.commit()
    await _refresh(rt, admin, did)  # names the condition (written without one)
    assert await _q(
        rt,
        "SELECT c.key, c.if_name FROM event_conditions c JOIN sensors s ON s.id = c.sensor_id "
        "WHERE s.device_id = :d AND c.source = 'flap'",
        d=did,
    ) == [("6", "2/2/1")]
    run1_at = (await _device_ports(admin, did))["ports"][0]["collected_at"]
    assert (await _device_ports(admin, did))["remembered"] == []

    # stack member 2 is down for one run; 1/2/1 is renumbered onto 2/1/1's old ifIndex 3
    await _community(admin, did, creds, "absent")
    await _refresh(rt, admin, did)
    body = await _device_ports(admin, did)
    p = {x["name"]: x for x in body["ports"]}
    assert set(p) == {"1/1/1", "1/1/2", "1/2/1"}
    assert p["1/2/1"]["if_index"] == 3 and p["1/2/1"]["connected_kind_override"] == "printer"
    # nothing deleted: 2/1/1's choice is parked (its old ifIndex is 1/2/1's now), 2/2/1's
    # settings stay at ifIndex 6, both "remembered for a port not seen since" run 1
    assert await _q(
        rt,
        "SELECT if_index > 0, kind, if_name FROM port_kind_overrides WHERE device_id = :d "
        "ORDER BY if_name",
        d=did,
    ) == [(True, "printer", "1/2/1"), (False, "camera", "2/1/1"), (True, "ap", "2/2/1")]
    rem = {x["name"]: x for x in body["remembered"]}
    assert set(rem) == {"2/1/1", "2/2/1"}
    assert rem["2/2/1"] == {
        "name": "2/2/1", "if_index": 6, "last_seen": run1_at, "connected_kind": "ap",
        "important": True, "links": 1, "conditions": 1,
    }  # fmt: skip
    assert rem["2/1/1"]["if_index"] is None and rem["2/1/1"]["connected_kind"] == "camera"
    assert rem["2/1/1"]["last_seen"] == run1_at

    # member 2 is back under new ifIndexes: everything remembered follows its port by name
    await _community(admin, did, creds, "back")
    await _refresh(rt, admin, did)
    body = await _device_ports(admin, did)
    p = {x["name"]: x for x in body["ports"]}
    assert body["remembered"] == []
    assert p["2/2/1"]["if_index"] == 12
    assert p["2/2/1"]["important"] is True and "marked" in p["2/2/1"]["important_reasons"]
    assert p["2/2/1"]["connected_kind_override"] == "ap"
    assert p["2/1/1"]["if_index"] == 10 and p["2/1/1"]["connected_kind_override"] == "camera"
    assert p["1/2/1"]["connected_kind_override"] == "printer"
    assert p["2/1/2"]["connected_kind_override"] is None
    (ln,) = await _q(
        rt, "SELECT a_if_index, a_if_name, a_if_last_seen FROM topology_links WHERE id = :i",
        i=link_id,
    )  # fmt: skip
    assert tuple(ln) == (12, "2/2/1", None)
    assert await _q(
        rt,
        "SELECT c.key, c.message FROM event_conditions c JOIN sensors s ON s.id = c.sensor_id "
        "WHERE s.device_id = :d AND c.source = 'flap'",
        d=did,
    ) == [("12", "Port 2/2/1 is flapping")]
    assert await _q(
        rt, "SELECT if_index, port_name FROM port_flap_episodes WHERE device_id = :d", d=did
    ) == [(12, "2/2/1")]
    assert await _q(
        rt,
        "SELECT count(*) FROM port_kind_overrides WHERE device_id = :d AND (if_index < 0 "
        "OR if_last_seen IS NOT NULL)",
        d=did,
    ) == [(0,)]
    # a second run with the same answer changes nothing (idempotent)
    await _refresh(rt, admin, did)
    assert await _q(
        rt,
        "SELECT if_index, kind FROM port_kind_overrides WHERE device_id = :d ORDER BY if_index",
        d=did,
    ) == [(3, "printer"), (10, "camera"), (12, "ap")]


@requires_db
async def test_ambiguous_or_unnamed_keeps_todays_behaviour(
    rt: Any, admin: httpx.AsyncClient, agent54: int
) -> None:
    creds = {"version": "v2c", "port": agent54, "timeout_s": 1, "retries": 1, "community": "run1"}
    dev = await make_device(
        admin, name="stack-54b", host=IP, snmp_credentials=creds, port_inventory="on"
    )
    did = dev["id"]
    await _refresh(rt, admin, did)
    r = await admin.put(f"/api/devices/{did}/ports/6/connected-kind", json={"kind": "ap"})
    assert r.status_code == 200, r.text
    r = await admin.put(f"/api/devices/{did}/ports/4/connected-kind", json={"kind": "phone"})
    assert r.status_code == 200, r.text
    async with rt.sessionmaker() as s:  # an override from before 0054: no name known
        await s.execute(
            text("UPDATE port_kind_overrides SET if_name = NULL WHERE device_id = :d AND "
                 "if_index = 4"),
            {"d": did},
        )  # fmt: skip
        await s.commit()
    await _community(admin, did, creds, "absent")
    await _refresh(rt, admin, did)
    # back with two interfaces named 2/2/1: ambiguous; 2/1/2 has no stored name: both stay
    await _community(admin, did, creds, "dup")
    await _refresh(rt, admin, did)
    assert await _q(
        rt,
        "SELECT if_index, kind, if_name, if_last_seen IS NOT NULL FROM port_kind_overrides "
        "WHERE device_id = :d ORDER BY if_index",
        d=did,
    ) == [(4, "phone", None, False), (6, "ap", "2/2/1", True)]
    rem = (await _device_ports(admin, did))["remembered"]
    assert [x["name"] for x in rem] == ["2/2/1"]
