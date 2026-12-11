"""[next] Configurable ceilings (netmon.services.ceilings): the SNMP table caps of template
apply, topology and the port inventory are settings, and reaching one is visible. The config
ZIP's device cap is visible the same way; [1.9.0] its one setting is the ops line's
`config_export_direct_max_devices` (the network line's `config_export_max_devices` was folded
into it)."""

from __future__ import annotations

import io
import socket
import zipfile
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
from tests.conftest import default_group_id, make_device, requires_db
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
async def _system_events(rt: Runtime, like: str = "rows; only the first") -> list[dict[str, Any]]:
    async with rt.sessionmaker() as session:
        rows = await session.execute(
            text(
                "SELECT message, device_id, device_name FROM events "
                "WHERE kind = 'system' AND message LIKE :like ORDER BY id"
            ),
            {"like": f"%{like}%"},
        )
        return [dict(r._mapping) for r in rows]


@requires_db
async def test_settings_defaults_and_bounds(admin: httpx.AsyncClient) -> None:
    got = (await admin.get("/api/settings")).json()
    assert {k: got[k] for k in ceilings.KEYS} == {
        "snmp_template_table_max_rows": 1000,
        "snmp_topology_max_rows": 5000,
        "snmp_port_table_max_rows": 5000,
        "assistant_infra_cloud_max": 100,
        "assistant_infra_changes_max": 200,
        "assistant_infra_changes_days": 31,
        "assistant_infra_objects_max": 100,
    }
    assert "config_export_max_devices" not in got  # [1.9.0] folded into the ops key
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


NAMES = ["sw-a", "sw-b", "sw-c"]


async def _three_configs(rt: Runtime, admin: httpx.AsyncClient) -> None:
    r = await admin.put(
        "/api/settings",
        json={"feature_config_backup_enabled": True, "feature_audit_enabled": True},
    )
    assert r.status_code == 200, r.text
    async with rt.sessionmaker() as session:
        for i, name in enumerate(NAMES):
            d = await make_device(admin, name=name, host=f"127.0.89.{i + 1}")
            await session.execute(
                text(
                    "INSERT INTO config_versions (device_id, collected_at, trigger, driver, "
                    "sha256, content, masked, size_bytes, lines, initial, is_latest) VALUES "
                    "(:d, now(), 'manual', 'x', :sha, :c, true, 1, 1, true, true)"
                ),
                {"d": d["id"], "sha": f"{i:064d}", "c": f"hostname {name}"},
            )
        await session.commit()


def _zip_names(content: bytes) -> list[str]:
    return zipfile.ZipFile(io.BytesIO(content)).namelist()


async def _direct_caps(admin: httpx.AsyncClient) -> tuple[int, int]:
    """The config ZIP's direct cap as the estimate and GET /api/operations/limits report it."""
    est = await admin.post(
        "/api/operations/estimate", json={"kind": "export.config_zip", "params": {}}
    )
    assert est.status_code == 200, est.text
    lim = await admin.get("/api/operations/limits")
    assert lim.status_code == 200, lim.text
    return est.json()["direct_max"], lim.json()["exports"]["direct_max_devices"][
        "export.config_zip"
    ]


@requires_db
async def test_config_export_limit_is_a_setting_and_visible(
    rt: Runtime, admin: httpx.AsyncClient
) -> None:
    """[next] GET /api/config-backups/export.zip: the device cap (was EXPORT_MAX_DEVICES) is a
    setting ([1.9.0] config_export_direct_max_devices, the one key); an export it cuts says
    so in the archive, the response header, the audit entry and the event log."""
    rt._ceilings_reported = set()  # type: ignore[attr-defined]  # noqa: SLF001
    await _three_configs(rt, admin)
    # default (2000) and exactly the device count: complete, nothing reported
    for limit in (None, 3):
        if limit is not None:
            r = await admin.put("/api/settings", json={"config_export_direct_max_devices": limit})
            assert r.status_code == 200, r.text
        r = await admin.get("/api/config-backups/export.zip")
        assert r.status_code == 200, r.text
        assert _zip_names(r.content) == [f"{n}.cfg" for n in NAMES]
        assert "x-netmon-truncated" not in r.headers
    assert await _system_events(rt, "devices; only") == []
    # lowered below the device count: the first 2 by name, and the cut is visible
    await admin.put("/api/settings", json={"config_export_direct_max_devices": 2})
    r = await admin.get("/api/config-backups/export.zip")
    assert r.status_code == 200, r.text
    assert r.headers["x-netmon-truncated"] == "true"
    zf = zipfile.ZipFile(io.BytesIO(r.content))
    assert zf.namelist() == ["sw-a.cfg", "sw-b.cfg", "NETMON-EXPORT-INCOMPLETE.txt"]
    note = zf.read("NETMON-EXPORT-INCOMPLETE.txt").decode()
    assert "2 of 3 devices" in note
    assert "Raise the setting config_export_direct_max_devices (Settings)" in note
    assert "config_export_max_devices" not in note
    [ev] = await _system_events(rt, "devices; only")
    assert ev["message"] == (
        "Configuration export (all groups) has more than 2 devices; only the first 2 were "
        "included. Raise the setting config_export_direct_max_devices to include all of them."
    )
    async with rt.sessionmaker() as session:
        changes = (
            await session.execute(
                text(
                    "SELECT changes FROM audit_log WHERE action = 'config.export' "
                    "ORDER BY id DESC LIMIT 1"
                )
            )
        ).scalar_one()
    assert changes["devices"] == [None, 2] and changes["devices_total"] == [None, 3]


@requires_db
async def test_config_zip_direct_estimate_and_limits_use_one_key(
    rt: Runtime, admin: httpx.AsyncClient
) -> None:
    """[1.9.0] fold: config_export_direct_max_devices alone caps the direct ZIP, and the
    export.config_zip estimate and GET /api/operations/limits report that same value; the
    former network-line key config_export_max_devices changes none of them."""
    await _three_configs(rt, admin)
    assert await _direct_caps(admin) == (2000, 2000)
    for direct in (2, 3, 10_000):
        r = await admin.put("/api/settings", json={"config_export_direct_max_devices": direct})
        assert r.status_code == 200, r.text
        # the former key is not a setting any more: a PUT of it is ignored, it never lowers
        # the cap (before the fold the lower of the two applied)
        r = await admin.put("/api/settings", json={"config_export_max_devices": 1})
        assert r.status_code == 200, r.text
        assert "config_export_max_devices" not in r.json()
        assert await _direct_caps(admin) == (direct, direct)
        z = await admin.get("/api/config-backups/export.zip")
        assert z.status_code == 200, z.text
        cfgs = [n for n in _zip_names(z.content) if n.endswith(".cfg")]
        assert len(cfgs) == min(3, direct)
        assert (z.headers.get("x-netmon-truncated") == "true") == (direct < 3)
    # its range is the ops one (1-10 000: the measured in-memory safe size)
    for bad in (0, 10_001):
        r = await admin.put("/api/settings", json={"config_export_direct_max_devices": bad})
        assert r.status_code == 422, r.text


@requires_db
async def test_stored_folded_key_is_harmless_after_upgrade(
    rt: Runtime, admin: httpx.AsyncClient
) -> None:
    """A database that ran a build with the network line's `config_export_max_devices` keeps
    its row (ensure_defaults wrote one); after the fold GET / PUT /api/settings ignore it and
    it caps nothing."""
    await _three_configs(rt, admin)
    async with rt.sessionmaker() as session:
        await session.execute(
            text(
                "INSERT INTO settings (key, value) VALUES ('config_export_max_devices', "
                "CAST('1' AS jsonb)) ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value"
            )
        )
        await session.commit()
    r = await admin.get("/api/settings")
    assert r.status_code == 200, r.text
    assert "config_export_max_devices" not in r.json()
    assert r.json()["config_export_direct_max_devices"] == 2000
    r = await admin.put(
        "/api/settings",
        json={"snmp_topology_max_rows": 6000, "config_export_max_devices": 5},
    )
    assert r.status_code == 200, r.text
    assert r.json()["snmp_topology_max_rows"] == 6000
    assert "config_export_max_devices" not in r.json()
    async with rt.sessionmaker() as session:
        stored = (
            await session.execute(
                text("SELECT value FROM settings WHERE key = 'config_export_max_devices'")
            )
        ).scalar_one()
    assert stored == 1  # left as it was: not written, not read
    assert await _direct_caps(admin) == (2000, 2000)
    z = await admin.get("/api/config-backups/export.zip")
    assert z.status_code == 200 and "x-netmon-truncated" not in z.headers
    assert _zip_names(z.content) == [f"{n}.cfg" for n in NAMES]
