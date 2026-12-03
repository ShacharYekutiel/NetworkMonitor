"""[next] Configurable ceilings (netmon.services.ceilings): the SNMP table caps of template
apply, topology and the port inventory are settings, and reaching one is visible."""

from __future__ import annotations

import socket
from collections.abc import Iterator
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.poller.snmp_client import snmp_walk
from netmon.ports.collect import FDB_CAP, TABLE_CAP, make_walker
from netmon.runtime import Runtime
from netmon.services import ceilings
from netmon.templates.apply import apply_template
from netmon.topology.collect import collect_device
from tests.conftest import default_group_id, requires_db
from tests.snmpsim_agents import IF, interfaces, start_agent, system

IP = "127.0.88.1"
ROWS = 12
IF_DESCR = f"{IF}.2"


def _free_udp_port(ip: str) -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind((ip, 0))
    port = s.getsockname()[1]
    s.close()
    return port


@pytest.fixture(scope="module")
def agent_port() -> Iterator[int]:
    port = _free_udp_port(IP)
    recs = system("Test switch", "1.3.6.1.4.1.99999.1", "ceil")
    recs += interfaces([(i, f"port{i}", 6, 1) for i in range(1, ROWS + 1)])
    a = start_agent(IP, port, {"public": recs})
    if a is None:
        pytest.skip("snmpsim not available")
    yield port
    a.stop()


def _creds(port: int) -> dict[str, Any]:
    return {"version": "v2c", "port": port, "community": "public", "retries": 0}


# ---------------------------------------------------------------- snmp_walk / walkers
async def test_walk_reports_truncation_exactly(agent_port: int) -> None:
    creds = _creds(agent_port)
    full = await snmp_walk(IP, creds, IF_DESCR, max_rows=ROWS)
    assert len(full) == ROWS and full.truncated is False  # exactly the cap: not cut
    more = await snmp_walk(IP, creds, IF_DESCR, max_rows=100)
    assert list(more) == list(full) and more.truncated is False
    cut = await snmp_walk(IP, creds, IF_DESCR, max_rows=5)
    assert list(cut) == list(full)[:5] and cut.truncated is True


async def test_port_walker_uses_the_table_setting_only_for_table_caps(agent_port: int) -> None:
    walk = make_walker(IP, _creds(agent_port), None, table_max_rows=5)
    assert len(await walk(IF_DESCR, TABLE_CAP)) == 5
    assert walk.truncated == [IF_DESCR]
    # FDB / ARP caps are used as given (their "capped = error" rule is unchanged)
    assert len(await walk(IF_DESCR, FDB_CAP)) == ROWS
    assert walk.truncated == [IF_DESCR]
    default = make_walker(IP, _creds(agent_port), None)
    assert len(await default(IF_DESCR, TABLE_CAP)) == ROWS and default.truncated == []


async def test_topology_collect_lists_cut_tables(agent_port: int) -> None:
    data = await collect_device(IP, _creds(agent_port), max_rows=5)
    assert data.ok
    assert IF_DESCR in data.truncated and len(data.if_descrs) == 5
    data = await collect_device(IP, _creds(agent_port))
    assert data.truncated == [] and len(data.if_descrs) == ROWS


# ---------------------------------------------------------------- settings / visibility (DB)
async def _system_events(rt: Runtime) -> list[dict[str, Any]]:
    async with rt.sessionmaker() as session:
        rows = await session.execute(
            text(
                "SELECT message, device_id, device_name FROM events "
                "WHERE kind = 'system' AND message LIKE '%rows; only the first%' ORDER BY id"
            )
        )
        return [dict(r._mapping) for r in rows]


@requires_db
async def test_settings_defaults_and_bounds(admin: httpx.AsyncClient) -> None:
    got = (await admin.get("/api/settings")).json()
    assert {k: got[k] for k in ceilings.KEYS} == {
        "snmp_template_table_max_rows": 1000,
        "snmp_topology_max_rows": 5000,
        "snmp_port_table_max_rows": 5000,
    }
    r = await admin.put("/api/settings", json={"snmp_port_table_max_rows": 50000})
    assert r.status_code == 200, r.text
    assert (await admin.get("/api/settings")).json()["snmp_port_table_max_rows"] == 50000
    for bad in (0, 10_000_001):
        r = await admin.put("/api/settings", json={"snmp_topology_max_rows": bad})
        assert r.status_code == 422


@requires_db
async def test_exceeded_writes_one_event_per_table(rt: Runtime, admin: httpx.AsyncClient) -> None:
    rt._ceilings_reported = set()  # type: ignore[attr-defined]  # noqa: SLF001
    key = "snmp_topology_max_rows"
    assert await ceilings.exceeded(rt, key, 5, "SNMP table 1.2.3", device_name="sw1") is True
    assert await ceilings.exceeded(rt, key, 5, "SNMP table 1.2.3", device_name="sw1") is False
    assert await ceilings.exceeded(rt, key, 6, "SNMP table 1.2.3", device_name="sw1") is True
    msgs = [e["message"] for e in await _system_events(rt)]
    assert len(msgs) == 2
    assert msgs[0] == (
        "SNMP table 1.2.3 on sw1 has more than 5 rows; only the first 5 were read. "
        "Raise the setting snmp_topology_max_rows to read all of them."
    )


@requires_db
async def test_template_apply_reports_cut_tables(
    rt: Runtime, admin: httpx.AsyncClient, agent_port: int
) -> None:
    rt._ceilings_reported = set()  # type: ignore[attr-defined]  # noqa: SLF001
    dev = (
        await admin.post(
            "/api/devices",
            json={
                "group_id": await default_group_id(admin),
                "name": "ceil",
                "host": IP,
                "snmp_credentials": _creds(agent_port),
            },
        )
    ).json()
    template = {
        "id": "ceil_test",
        "entries": [
            {"kind": "snmp_table", "name": {"en": "Port {label}"}, "walk_oid": IF_DESCR},
        ],
    }
    # default (1000): every row, nothing reported
    res = await apply_template(rt, dev["id"], template, broadcast=False)
    assert len(res["created"]) == ROWS and res["truncated_tables"] == []
    assert await _system_events(rt) == []
    # the setting lowered below the table size: visible in the result and the event log
    await admin.put("/api/settings", json={"snmp_template_table_max_rows": 5})
    async with rt.sessionmaker() as session:
        await session.execute(text("DELETE FROM sensors WHERE device_id = :d"), {"d": dev["id"]})
        await session.commit()
    res = await apply_template(rt, dev["id"], template, broadcast=False)
    assert len(res["created"]) == 5
    assert res["truncated_tables"] == [{"oid": IF_DESCR, "max_rows": 5}]
    [ev] = await _system_events(rt)
    assert ev["device_id"] == dev["id"] and ev["device_name"] == "ceil"
    assert "snmp_template_table_max_rows" in ev["message"]
