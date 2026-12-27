"""[1.10 fix] An snmp_interface sensor follows its port by name when a stacked switch renumbers
its interfaces (services.if_identity, poller.checks.snmp_interface), against an snmpsim agent
on 127.0.110.1 with one community per device state:

- run1:  1/1/1=1, 1/1/2=2, 2/1/1=3, 2/1/2=4, 1/2/1=5, 2/2/1=6 (modules added after the members)
- run2:  renumbered: 1/1/1=1, 1/1/2=2, 1/2/1=3, 2/1/1=4, 2/2/1=5, 2/1/2=6
- run2b: run2, 10 s later (2/2/1 +1 Gbit/s, 2/1/2 +10 Mbit/s)
- dup:   run2 with a second interface named "2/2/1" (ambiguous)
- gone:  run2 without 2/2/1 (and nothing at ifIndex 5)
ifDescr = "Port <name>" so the ifDescr fallback is visible.
"""

from __future__ import annotations

import socket
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from netmon.poller.checks import snmp_interface
from netmon.poller.processor import _oper_transition
from netmon.poller.types import CheckContext, EvaluatedResult
from netmon.services import if_identity
from tests.conftest import make_device, requires_db
from tests.snmpsim_agents import IF, IFX, Record, start_agent, system
from tests.test_ops_api import wait_state
from tests.test_ops_bulk import start

IP = "127.0.110.1"
NAMES_RUN1 = {1: "1/1/1", 2: "1/1/2", 3: "2/1/1", 4: "2/1/2", 5: "1/2/1", 6: "2/2/1"}
NAMES_RUN2 = {1: "1/1/1", 2: "1/1/2", 3: "1/2/1", 4: "2/1/1", 5: "2/2/1", 6: "2/1/2"}
BASE = {"1/1/1": 10**9, "1/1/2": 2 * 10**9, "2/1/1": 3 * 10**9, "2/1/2": 4 * 10**9}
BASE |= {"1/2/1": 5 * 10**9, "2/2/1": 6 * 10**9}
STEP = {"2/2/1": 1_250_000_000, "2/1/2": 12_500_000}  # bytes in 10 s: 1 Gbit/s, 10 Mbit/s


def records(names: dict[int, str], later: bool = False) -> list[Record]:
    out = system("Stacked switch", "1.3.6.1.4.1.47196.4.1.1.1.200", "stack-sim")
    for idx, name in names.items():
        octets = BASE.get(name, 7 * 10**9 + idx) + (STEP.get(name, 0) if later else 0)
        ten_g = name.split("/")[1] == "2"
        out += [
            (f"{IF}.1.{idx}", 2, str(idx)),
            (f"{IF}.2.{idx}", 4, f"Port {name}"),
            (f"{IF}.3.{idx}", 2, "6"),
            (f"{IF}.5.{idx}", 66, "4294967295" if ten_g else "1000000000"),
            (f"{IF}.7.{idx}", 2, "1"),
            (f"{IF}.8.{idx}", 2, "1" if name != "2/1/2" else "2"),
            (f"{IF}.10.{idx}", 65, str(octets % 2**32)),
            (f"{IF}.14.{idx}", 65, "0"),
            (f"{IF}.16.{idx}", 65, str((octets // 4) % 2**32)),
            (f"{IF}.20.{idx}", 65, "0"),
            (f"{IFX}.1.{idx}", 4, name),
            (f"{IFX}.6.{idx}", 70, str(octets)),
            (f"{IFX}.10.{idx}", 70, str(octets // 4)),
            (f"{IFX}.15.{idx}", 66, "10000" if ten_g else "1000"),
            (f"{IFX}.18.{idx}", 4, ""),
        ]
    return out


@pytest.fixture(scope="module")
def agent() -> Iterator[int]:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind((IP, 0))
    port = s.getsockname()[1]
    s.close()
    dup = dict(NAMES_RUN2) | {7: "2/2/1"}
    gone = {k: v for k, v in NAMES_RUN2.items() if v != "2/2/1"}
    a = start_agent(
        IP,
        port,
        {
            "run1": records(NAMES_RUN1),
            "run2": records(NAMES_RUN2),
            "run2b": records(NAMES_RUN2, later=True),
            "dup": records(dup),
            "gone": records(gone),
        },
    )
    if a is None:
        pytest.skip("snmpsim not available")
    yield port
    a.stop()


def ctx(port: int, community: str, config: dict[str, Any], state: dict | None = None, now=0.0):
    creds = {"version": "v2c", "port": port, "timeout_s": 1, "retries": 1, "community": community}
    return CheckContext(1, "snmp_interface", config, IP, creds, state or {}, 30, now)


# ------------------------------------------------------------------ pure rules
def test_identity_rules() -> None:
    names = {i: (n, f"Port {n}") for i, n in NAMES_RUN2.items()}
    cfg = {"if_index": 6, "if_name": "2/2/1"}
    assert if_identity.target_index(cfg, names) == 5  # renumbered: follows its name
    assert if_identity.target_index({"if_index": 6, "if_name": "Port 2/2/1"}, names) == 5
    assert if_identity.target_index({"if_index": 5, "if_name": "2/2/1"}, names) == 5
    assert if_identity.target_index({"if_index": 6}, names) == 6  # no name: ifIndex
    assert if_identity.target_index({"if_index": 6, "if_name": "9/9/9"}, names) == 6  # gone
    assert if_identity.target_index({"if_index": 99, "if_name": "2/2/1"}, names) == 5
    assert if_identity.target_index({"if_name": "2/2/1"}, names) is None
    dup = dict(names) | {7: ("2/2/1", "x")}
    assert if_identity.resolve("2/2/1", dup) is None
    assert if_identity.target_index(cfg, dup) == 6  # ambiguous: ifIndex
    # ifName wins over ifDescr; ifDescr only when no ifName matches
    assert if_identity.resolve("a", {1: ("a", "b"), 2: ("c", "a")}) == 1
    assert if_identity.resolve("b", {1: ("a", "b"), 2: ("c", "d")}) == 1
    # the pickers: a port is marked only for the sensor that follows it
    by = if_identity.sensors_by_port(
        [(11, {"if_index": 5, "if_name": "1/2/1"}), (12, {"if_index": 6, "if_name": "2/2/1"})],
        names,
    )
    assert by == {3: 11, 5: 12}  # 2/1/2 (now ifIndex 6) has no sensor
    assert if_identity.sensors_by_port([(3, {"if_index": 2}), (1, {"if_index": 2})], names) == {
        2: 1
    }


def test_no_flap_input_on_repoint() -> None:
    sensor = SimpleNamespace(type="snmp_interface", config={"if_index": 6}, device_id=1)
    row = SimpleNamespace(last_value=2.0)
    chan = SimpleNamespace(key="oper_status", value=1.0)
    ev = EvaluatedResult(True, "up", "", 1.0, None, [chan], None, None)  # type: ignore[arg-type]
    assert _oper_transition(sensor, {"oper_status": row}, ev) == (1, 6, True, None)  # type: ignore[arg-type]
    ev.config_update = {"if_index": 5}
    assert _oper_transition(sensor, {"oper_status": row}, ev) is None  # type: ignore[arg-type]


# ------------------------------------------------------------------ the check
async def test_check_follows_renumbered_port(agent: int) -> None:
    cfg = {"if_index": 6, "if_name": "2/2/1", "speed_bps_override": None}
    r1 = await snmp_interface.run(ctx(agent, "run1", cfg, now=1000.0))
    assert r1.ok and r1.config_update is None and r1.new_state["in_octets"] == BASE["2/2/1"]
    # renumbered: ifIndex 6 is now 2/1/2 -> re-pointed to 5, a new counter baseline (no rate)
    r2 = await snmp_interface.run(ctx(agent, "run2", cfg, r1.new_state, now=1010.0))
    assert r2.ok, r2.message
    assert r2.config_update == {"if_index": 5}
    assert "renumbered" in r2.message and "5" in r2.message
    assert r2.values == {"oper_status": 1.0}
    assert r2.new_state["in_octets"] == BASE["2/2/1"] and r2.new_state["t"] == 1010.0
    # next poll at the new ifIndex: 2/2/1's real rate (1 Gbit/s), not 2/1/2's 10 Mbit/s
    cfg5 = {**cfg, "if_index": 5}
    r3 = await snmp_interface.run(ctx(agent, "run2b", cfg5, r2.new_state, now=1020.0))
    assert r3.ok and r3.config_update is None and r3.message == ""
    assert r3.values["in_bps"] == 1_000_000_000.0 and r3.values["in_util_pct"] == 10.0
    # today's behaviour without a stored name: the ifIndex is read (another port's data)
    old = {"if_index": 6, "speed_bps_override": None}
    a = await snmp_interface.run(ctx(agent, "run2", old, now=0.0))
    b = await snmp_interface.run(ctx(agent, "run2b", old, a.new_state, now=10.0))
    assert b.config_update is None and b.values["in_bps"] == 10_000_000.0
    # a stored ifIndex the device no longer answers, name answered elsewhere -> re-pointed
    r = await snmp_interface.run(ctx(agent, "run2", {"if_index": 99, "if_name": "2/2/1"}))
    assert r.ok and r.config_update == {"if_index": 5}
    # the name stored from ifDescr (no ifName at add time) matches by ifDescr
    r = await snmp_interface.run(ctx(agent, "run2", {"if_index": 6, "if_name": "Port 2/2/1"}))
    assert r.config_update == {"if_index": 5}
    r = await snmp_interface.run(ctx(agent, "run1", {"if_index": 6, "if_name": "Port 2/2/1"}))
    assert r.config_update is None


async def test_check_ambiguous_or_gone_keeps_index(
    agent: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    walks = []
    real = snmp_interface._names

    async def counted(c: CheckContext) -> Any:
        walks.append(c.snmp["community"])
        return await real(c)

    monkeypatch.setattr(snmp_interface, "_names", counted)
    cfg = {"if_index": 6, "if_name": "2/2/1"}
    for community in ("dup", "gone"):
        walks.clear()
        r1 = await snmp_interface.run(ctx(agent, community, cfg, now=0.0))
        assert r1.ok and r1.config_update is None  # today's behaviour: ifIndex 6 is read
        assert r1.new_state[snmp_interface.MISS_KEY] == "6|2/1/2"
        # the same answer at the next poll: the name columns are not walked again
        r2 = await snmp_interface.run(ctx(agent, community, cfg, r1.new_state, now=10.0))
        assert r2.ok and r2.config_update is None and walks == [community]
        assert r2.new_state[snmp_interface.MISS_KEY] == "6|2/1/2" and "in_bps" in r2.values
    # back to the sensor's own port: the marker goes
    r = await snmp_interface.run(ctx(agent, "run1", cfg, r2.new_state, now=20.0))
    assert snmp_interface.MISS_KEY not in r.new_state
    # an ifIndex that is gone, the name too: not found, as before
    walks.clear()
    r = await snmp_interface.run(ctx(agent, "gone", {"if_index": 5, "if_name": "2/2/1"}))
    assert not r.ok and r.message == "Interface 5 not found" and walks == ["gone"]


# ------------------------------------------------------------------ API: picker + run-now
@requires_db
async def test_picker_marks_and_sensor_repoint(agent: int, admin: httpx.AsyncClient) -> None:
    creds = {"version": "v2c", "port": agent, "timeout_s": 1, "retries": 1, "community": "run1"}
    dev = await make_device(
        admin, name="stack-sim", host=IP, snmp_credentials=creds, port_inventory="off"
    )
    did = dev["id"]

    async def add(idx: int, name: str) -> dict[str, Any]:
        r = await admin.post(
            "/api/sensors",
            json={
                "device_id": did,
                "type": "snmp_interface",
                "name": name,
                "config": {"if_index": idx, "if_name": name},
            },
        )
        assert r.status_code == 201, r.text
        return r.json()

    a, b = await add(5, "1/2/1"), await add(6, "2/2/1")
    assert (await admin.post(f"/api/sensors/{b['id']}/run")).json()["ok"] is True

    async def marks() -> dict[str, int | None]:
        r = await admin.get(f"/api/devices/{did}/snmp/interfaces")
        assert r.status_code == 200, r.text
        return {i["name"]: i["existing_sensor_id"] for i in r.json()["items"]}

    assert await marks() == {
        "1/1/1": None,
        "1/1/2": None,
        "2/1/1": None,
        "2/1/2": None,
        "1/2/1": a["id"],
        "2/2/1": b["id"],
    }
    # the switch renumbers its interfaces
    await admin.patch(
        f"/api/devices/{did}", json={"snmp_credentials": {**creds, "community": "run2"}}
    )
    # before any poll: 2/2/1 (now ifIndex 5, where 1/2/1's sensor was) is marked for its own
    # sensor, 2/1/2 (now ifIndex 6, where 2/2/1's sensor was) is free and can be added
    m = await marks()
    assert m["2/2/1"] == b["id"] and m["1/2/1"] == a["id"] and m["2/1/2"] is None
    # the apply-template interface list (SNMP enumeration: no port inventory) marks the same
    r = await admin.get(
        f"/api/devices/{did}/apply-template/interfaces", params={"template_id": "generic_snmp"}
    )
    assert r.status_code == 200, r.text
    assert {i["name"]: i["sensor_id"] for i in r.json()["items"]} == m
    # a poll re-points the sensor (same sensor id: history kept), counters start again
    r = (await admin.post(f"/api/sensors/{b['id']}/run")).json()
    assert r["ok"] is True, r
    chans = {c["key"]: c["value"] for c in r["channels"]}
    assert chans["in_bps"] is None and chans["oper_status"] == 1.0
    s = (await admin.get(f"/api/sensors/{b['id']}")).json()
    assert s["config"]["if_index"] == 5 and s["config"]["if_name"] == "2/2/1"
    # history stays with the sensor: the oper_status values of both polls (before and after)
    hist = await admin.get(
        f"/api/sensors/{b['id']}/history", params={"range": "1h", "channels": "oper_status"}
    )
    assert hist.status_code == 200, hist.text
    (oper,) = hist.json()["channels"]
    assert oper["points"] and oper["points"][-1]["max"] == 1.0
    # 2/1/2 can be added now (the "Add sensor" picker's request)
    r = await start(
        admin,
        "sensors.create_many",
        device_id=did,
        items=[
            {
                "type": "snmp_interface",
                "name": "2/1/2",
                "config": {"if_index": 6, "if_name": "2/1/2"},
            }
        ],
    )
    assert r.status_code == 202, r.text
    op = await wait_state(admin, r.json()["operation"]["id"], "succeeded", "partial", "failed")
    assert op["counters"] == {"created": 1}
    m = await marks()
    assert m["2/1/2"] is not None and m["2/2/1"] == b["id"] and m["1/2/1"] == a["id"]
