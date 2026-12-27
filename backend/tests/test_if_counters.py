"""[1.10 fix] snmp_interface counter width, against an snmpsim agent on 127.0.110.2 (one
community per device state):

- hc / hc_later: v2c, 10G port with ifHC* (+1 Gbit/s over 10 s, +0.5 Gbit/s over 20 s)
- hcerr: the same port whose ifHC* GET answers genError (a failed ifHC* request)
- noxc: the same port without any ifXTable (a genuine 32-bit agent)
- v1 / v1_later: SNMP v1; ifIndex 1 = 10G (ifSpeed 4294967295), ifIndex 2 = 100M
"""

from __future__ import annotations

import socket
from collections.abc import Iterator
from typing import Any

import httpx
import pytest

from netmon.poller.checks import snmp_interface
from netmon.poller.checks.snmp_interface import WRAP_MESSAGE, wrap_unsafe
from netmon.poller.types import CheckContext
from netmon.runtime import Runtime
from tests.conftest import make_device, requires_db
from tests.snmpsim_agents import IF, IFX, Record, start_agent, system

IP = "127.0.110.2"
HC0 = 10**12  # a 64-bit counter far past 2^32


def port(
    idx: int, speed: int, octets: int, *, hc: bool = True, hc_err: bool = False
) -> list[Record]:
    out: list[Record] = [
        (f"{IF}.1.{idx}", 2, str(idx)),
        (f"{IF}.2.{idx}", 4, f"port{idx}"),
        (f"{IF}.3.{idx}", 2, "6"),
        (f"{IF}.5.{idx}", 66, str(min(speed, 4294967295))),
        (f"{IF}.7.{idx}", 2, "1"),
        (f"{IF}.8.{idx}", 2, "1"),
        (f"{IF}.10.{idx}", 65, str(octets % 2**32)),
        (f"{IF}.14.{idx}", 65, "0"),
        (f"{IF}.16.{idx}", 65, str((octets // 2) % 2**32)),
        (f"{IF}.20.{idx}", 65, "0"),
    ]
    if hc:
        out += [
            (f"{IFX}.1.{idx}", 4, f"port{idx}"),
            (f"{IFX}.15.{idx}", 66, str(speed // 1_000_000)),
        ]
        if hc_err:
            out += [
                (f"{IFX}.6.{idx}", "70:error", "op=get,status=genError"),
                (f"{IFX}.10.{idx}", "70:error", "op=get,status=genError"),
            ]
        else:
            out += [(f"{IFX}.6.{idx}", 70, str(octets)), (f"{IFX}.10.{idx}", 70, str(octets // 2))]
    return out


def dev(*ports: list[Record]) -> list[Record]:
    out = system("Counter test agent", "1.3.6.1.4.1.8072.3.2.10", "ctr-sim")
    for p in ports:
        out += p
    return out


G10, M100 = 10_000_000_000, 100_000_000


@pytest.fixture(scope="module")
def agent() -> Iterator[int]:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind((IP, 0))
    p = s.getsockname()[1]
    s.close()
    a = start_agent(
        IP,
        p,
        {
            "hc": dev(port(1, G10, HC0)),
            "hc_later": dev(port(1, G10, HC0 + 1_250_000_000)),
            "hc_later2": dev(port(1, G10, HC0 + 2_500_000_000)),
            "hcerr": dev(port(1, G10, HC0 + 1_250_000_000, hc_err=True)),
            "noxc": dev(port(1, G10, HC0, hc=False)),
            "noxc_later": dev(port(1, G10, HC0 + 1_250_000_000, hc=False)),
            "v1": dev(port(1, G10, 1000, hc=False), port(2, M100, 1000, hc=False)),
            "v1_later": dev(
                port(1, G10, 1000 + 1_250_000_000, hc=False),
                port(2, M100, 1000 + 12_500_000, hc=False),
            ),
        },
    )
    if a is None:
        pytest.skip("snmpsim not available")
    yield p
    a.stop()


def ctx(
    p: int, community: str, idx: int, state: dict | None = None, now: float = 0.0, v: str = "v2c"
):
    creds = {"version": v, "port": p, "timeout_s": 1, "retries": 0, "community": community}
    cfg: dict[str, Any] = {"if_index": idx, "if_name": f"port{idx}", "speed_bps_override": None}
    return CheckContext(1, "snmp_interface", cfg, IP, creds, state or {}, 30, now)


def test_wrap_unsafe_bound() -> None:
    assert wrap_unsafe(G10, 10) is True  # 12.5 GB in 10 s > 4 GiB
    assert wrap_unsafe(4294967295, 10) is True  # 32-bit ifSpeed cap of a 10G port
    assert wrap_unsafe(1e9, 30) is False and wrap_unsafe(1e9, 35) is True  # 1G: ~34.4 s
    assert wrap_unsafe(M100, 300) is False  # 100M: ~344 s
    assert wrap_unsafe(None, 10_000) is False and wrap_unsafe(G10, 0) is False


async def test_failed_hc_request_keeps_64_bit(agent: int) -> None:
    r1 = await snmp_interface.run(ctx(agent, "hc", 1, now=1000.0))
    assert r1.ok and r1.new_state["hc"] is True and r1.new_state["counter_bits"] == 64
    # the ifHC* request fails (genError) -> the poll fails, the 64-bit baseline is kept
    r2 = await snmp_interface.run(ctx(agent, "hcerr", 1, r1.new_state, now=1010.0))
    assert not r2.ok and r2.new_state is None
    assert r2.message.startswith("SNMP: 64-bit counters (ifHC*) not answered")
    # the next poll is on 64-bit counters again, the rate over the 20 s since the baseline
    r3 = await snmp_interface.run(ctx(agent, "hc_later2", 1, r1.new_state, now=1020.0))
    assert r3.ok and r3.message == "" and r3.new_state["counter_bits"] == 64
    assert r3.values["in_bps"] == 1_000_000_000.0 and r3.values["in_util_pct"] == 10.0
    # without an earlier 64-bit poll a failed ifHC* request still falls back (as before)
    r = await snmp_interface.run(ctx(agent, "hcerr", 1, now=0.0))
    assert r.ok and r.new_state["hc"] is False and r.new_state["counter_bits"] == 32


async def test_genuine_32_bit(agent: int) -> None:
    # an agent without ifXTable at 10G: no rate that may have wrapped more than once
    a = await snmp_interface.run(ctx(agent, "noxc", 1, now=0.0))
    assert a.ok and a.new_state["counter_bits"] == 32 and a.message == ""
    b = await snmp_interface.run(ctx(agent, "noxc_later", 1, a.new_state, now=10.0))
    assert b.ok and b.message == WRAP_MESSAGE
    assert "in_bps" not in b.values and "in_util_pct" not in b.values
    assert b.values["oper_status"] == 1.0 and b.values["in_errors_ps"] == 0.0
    assert b.new_state["counter_bits"] == 32  # the baseline moves on
    # SNMP v1, 10G port: the same
    a = await snmp_interface.run(ctx(agent, "v1", 1, now=0.0, v="v1"))
    b = await snmp_interface.run(ctx(agent, "v1_later", 1, a.new_state, now=10.0, v="v1"))
    assert b.ok and b.message == WRAP_MESSAGE and "in_bps" not in b.values
    # SNMP v1, 100M port: unchanged (a rate; 100 Mbit/s wraps in ~344 s)
    a = await snmp_interface.run(ctx(agent, "v1", 2, now=0.0, v="v1"))
    b = await snmp_interface.run(ctx(agent, "v1_later", 2, a.new_state, now=10.0, v="v1"))
    assert b.ok and b.message == ""
    assert b.values["in_bps"] == 10_000_000.0 and b.values["in_util_pct"] == 10.0


@requires_db
async def test_message_on_the_sensor(rt: Runtime, agent: int, admin: httpx.AsyncClient) -> None:
    creds = {"version": "v1", "port": agent, "timeout_s": 1, "retries": 1, "community": "v1"}
    d = await make_device(
        admin, name="ctr-sim", host=IP, snmp_credentials=creds, port_inventory="off"
    )
    r = await admin.post(
        "/api/sensors",
        json={
            "device_id": d["id"],
            "type": "snmp_interface",
            "config": {"if_index": 1, "if_name": "port1"},
        },
    )
    sid = r.json()["id"]
    assert (await admin.post(f"/api/sensors/{sid}/run")).json()["ok"] is True
    await admin.patch(
        f"/api/devices/{d['id']}", json={"snmp_credentials": {**creds, "community": "v1_later"}}
    )
    # run-now uses the wall clock: the two polls are ~0 s apart, so force a 10 s gap
    from netmon.models import Sensor

    async with rt.sessionmaker() as s:
        sensor = await s.get(Sensor, sid)
        sensor.state = {**sensor.state, "t": float(sensor.state["t"]) - 10.0}
        await s.commit()
    r = (await admin.post(f"/api/sensors/{sid}/run")).json()
    assert r["ok"] is True and r["status"] == "up"
    chans = {c["key"]: c["value"] for c in r["channels"]}
    assert chans["in_bps"] is None and chans["oper_status"] == 1.0
    s = (await admin.get(f"/api/sensors/{sid}")).json()
    assert s["status_message"] == WRAP_MESSAGE
