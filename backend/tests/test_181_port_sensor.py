"""[1.8.1] Marking a port important creates its interface sensor; removing the mark deletes it
(netmon.ports.mark_sensor, api.md "[1.8.1] Important port: automatic interface sensor").

Lab (tests.test_13._lab): ports 3-7 and 11 are important by the criteria (7 = uplink), 1, 2 and
8 are not (8 is down); port 1's description is "=port 1"."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.runtime import Runtime
from tests.conftest import make_sensor, requires_db
from tests.test_13 import _lab

pytestmark = requires_db


def url(did: int, idx: int) -> str:
    return f"/api/devices/{did}/ports/{idx}/importance"


async def mark(c: httpx.AsyncClient, did: int, idx: int, v: bool | None) -> dict[str, Any]:
    r = await c.put(url(did, idx), json={"important": v})
    assert r.status_code == 200, r.text
    return r.json()


async def preview(c: httpx.AsyncClient, did: int, idx: int, v: bool | None) -> dict[str, Any]:
    r = await c.post(url(did, idx) + "/preview", json={"important": v})
    assert r.status_code == 200, r.text
    return r.json()


async def iface(rt: Runtime, did: int) -> dict[int, list[dict[str, Any]]]:
    """{ifIndex: [sensor rows]} of the device's interface sensors."""
    out: dict[int, list[dict[str, Any]]] = {}
    async with rt.sessionmaker() as s:
        for r in (
            await s.execute(
                text(
                    "SELECT id, name, impact, origin, status, config, interval_s FROM sensors "
                    "WHERE device_id = :d AND type = 'snmp_interface' ORDER BY id"
                ),
                {"d": did},
            )
        ).mappings():
            out.setdefault(int(r["config"]["if_index"]), []).append(dict(r))
    return out


async def audit_rows(rt: Runtime, action: str) -> list[Any]:
    async with rt.sessionmaker() as s:
        return list(
            (
                await s.execute(
                    text(
                        "SELECT action, entity_id, reason, actor_name, changes FROM audit_log "
                        "WHERE action = :a ORDER BY id"
                    ),
                    {"a": action},
                )
            ).all()
        )


async def test_mark_creates_critical_sensor_generic(rt: Runtime, admin: httpx.AsyncClient) -> None:
    await rt.features.apply({"audit": True})
    q: asyncio.Queue = asyncio.Queue()
    rt.hub.listeners.append(q)
    a, _ = await _lab(rt, admin)
    assert await iface(rt, a) == {}
    # the preview says exactly what will happen, and writes nothing
    p = await preview(admin, a, 1, True)
    assert p == {
        "auto_sensor": True,
        "dry_run": True,
        "sensor_created": {
            "sensor_id": None,
            "name": "Gi1/0/1",
            "impact": "critical",
            "template_id": "generic_snmp",
            "device_template": False,
        },
        "impact_raised": [],
        "sensor_deleted": [],
        "sensor_kept": [],
    }
    assert await iface(rt, a) == {}
    body = await mark(admin, a, 1, True)
    eff = body["sensor_effect"]
    assert eff["dry_run"] is False and eff["sensor_created"]["sensor_id"] is not None
    sid = eff["sensor_created"]["sensor_id"]
    assert body["sensor_id"] == sid and body["importance_override"] is True  # the port row
    rows = await iface(rt, a)
    assert list(rows) == [1] and len(rows[1]) == 1
    s = rows[1][0]
    assert (s["id"], s["name"], s["impact"], s["origin"]) == (sid, "Gi1/0/1", "critical", "auto")
    assert s["status"] == "unknown" and s["config"]["if_name"] == "Gi1/0/1"
    # audit: the admin who marked it, with the reason
    created = await audit_rows(rt, "sensor.create")
    assert [(x.entity_id, x.reason, x.actor_name) for x in created] == [
        (sid, "port_marked_important", "admin")
    ]
    port_row = (await audit_rows(rt, "switch_port.update"))[-1]
    assert port_row.changes["sensor_created"] == [None, sid]
    # WebSocket: the sensor and the ports view
    msgs = []
    while not q.empty():
        msgs.append(q.get_nowait())
    rt.hub.listeners.remove(q)
    assert any(
        m.get("type") == "config.changed"
        and m["data"] == {"entity": "sensor", "id": sid, "action": "created"}
        for m in msgs
    ), msgs
    assert any(m.get("type") == "ports.updated" for m in msgs)


async def test_mark_uses_device_template(rt: Runtime, admin: httpx.AsyncClient) -> None:
    a, _ = await _lab(rt, admin)
    # a sensor a template apply made (origin template:hpe_comware): that template is the device's
    cpu = await make_sensor(admin, a, "snmp_cpu", name="CPU")
    async with rt.sessionmaker() as s:
        await s.execute(
            text("UPDATE sensors SET origin = 'template:hpe_comware' WHERE id = :i"),
            {"i": cpu["id"]},
        )
        await s.commit()
    eff = (await mark(admin, a, 2, True))["sensor_effect"]
    assert eff["sensor_created"]["template_id"] == "hpe_comware"
    assert eff["sensor_created"]["device_template"] is True
    s = (await iface(rt, a))[2][0]
    assert s["origin"] == "template:hpe_comware" and s["impact"] == "critical"
    # the channels as an apply builds them (build_channels with the entry's overrides)
    r = await admin.get(f"/api/sensors/{s['id']}")
    assert r.status_code == 200 and r.json()["channels"]


async def test_existing_sensor_raised_not_duplicated(rt: Runtime, admin: httpx.AsyncClient) -> None:
    await rt.features.apply({"audit": True})
    a, _ = await _lab(rt, admin)
    old = await make_sensor(admin, a, "snmp_interface", {"if_index": 8}, name="Port 8")
    assert old["impact"] == "warning"  # not important by the criteria
    p = await preview(admin, a, 8, True)
    assert p["sensor_created"] is None
    assert p["impact_raised"] == [
        {"sensor_id": old["id"], "name": "Port 8", "old_impact": "warning"}
    ]
    eff = (await mark(admin, a, 8, True))["sensor_effect"]
    assert eff["sensor_created"] is None and eff["impact_raised"][0]["sensor_id"] == old["id"]
    rows = await iface(rt, a)
    assert [(s["id"], s["impact"]) for s in rows[8]] == [(old["id"], "critical")]
    upd = await audit_rows(rt, "sensor.update")
    assert any(
        x.entity_id == old["id"]
        and x.reason == "port_marked_important"
        and x.changes["impact"] == ["warning", "critical"]
        for x in upd
    )
    # marking again: nothing more (idempotent)
    eff = (await mark(admin, a, 8, True))["sensor_effect"]
    assert eff["sensor_created"] is None and eff["impact_raised"] == []
    assert eff["sensor_kept"] == [{"sensor_id": old["id"], "name": "Port 8"}]
    assert len((await iface(rt, a))[8]) == 1


async def test_unmark_deletes_through_the_sensor_delete_path(
    rt: Runtime, admin: httpx.AsyncClient
) -> None:
    from tests.grouping_helpers import channel, rule

    await rt.features.apply({"audit": True})
    a, _ = await _lab(rt, admin)
    sid = (await mark(admin, a, 1, True))["sensor_effect"]["sensor_created"]["sensor_id"]
    # an alert rule that names the sensor (1.8.0 scope "selected sensors")
    ch = await channel(admin, "m181")
    r = await rule(admin, [ch], name="Only port 1", scope={"mode": "selected", "sensor_ids": [sid]})
    p = await preview(admin, a, 1, False)
    assert p["sensor_deleted"] == [{"sensor_id": sid, "name": "Gi1/0/1"}]
    assert p["sensor_created"] is None and await iface(rt, a) != {}
    body = await mark(admin, a, 1, False)
    assert body["sensor_effect"]["sensor_deleted"] == [{"sensor_id": sid, "name": "Gi1/0/1"}]
    assert body["sensor_id"] is None
    assert await iface(rt, a) == {}
    deleted = await audit_rows(rt, "sensor.delete")
    assert [(x.entity_id, x.reason, x.actor_name) for x in deleted] == [
        (sid, "port_mark_removed", "admin")
    ]
    # the rule stays and now matches nothing, as after DELETE /api/sensors/{id}
    x = (await admin.get(f"/api/alert-rules/{r['id']}")).json()
    assert x["scope_empty"] is True and x["matched_sensor_count"] == 0
    # mark, unmark, mark again: one sensor again (a new one)
    sid2 = (await mark(admin, a, 1, True))["sensor_effect"]["sensor_created"]["sensor_id"]
    assert sid2 != sid and [s["id"] for s in (await iface(rt, a))[1]] == [sid2]


async def test_unmark_deletes_a_template_sensor_too(rt: Runtime, admin: httpx.AsyncClient) -> None:
    a, _ = await _lab(rt, admin)
    tpl = await make_sensor(admin, a, "snmp_interface", {"if_index": 2}, name="Gi1/0/2")
    async with rt.sessionmaker() as s:
        await s.execute(
            text("UPDATE sensors SET origin = 'template:hpe_comware' WHERE id = :i"),
            {"i": tpl["id"]},
        )
        await s.commit()
    await mark(admin, a, 2, True)
    eff = (await mark(admin, a, 2, False))["sensor_effect"]
    assert [d["sensor_id"] for d in eff["sensor_deleted"]] == [tpl["id"]]
    assert await iface(rt, a) == {}


async def test_back_to_auto(rt: Runtime, admin: httpx.AsyncClient) -> None:
    a, _ = await _lab(rt, admin)
    s7 = (await mark(admin, a, 7, True))["sensor_effect"]["sensor_created"]["sensor_id"]
    s2 = (await mark(admin, a, 2, True))["sensor_effect"]["sensor_created"]["sensor_id"]
    # port 7 is an uplink: important by the criteria -> kept
    p = await preview(admin, a, 7, None)
    assert p["sensor_deleted"] == [] and p["sensor_kept"] == [{"sensor_id": s7, "name": "Gi1/0/7"}]
    eff = (await mark(admin, a, 7, None))["sensor_effect"]
    assert eff["sensor_kept"][0]["sensor_id"] == s7 and eff["sensor_deleted"] == []
    # port 2 is not important by the criteria -> deleted
    p = await preview(admin, a, 2, None)
    assert [d["sensor_id"] for d in p["sensor_deleted"]] == [s2]
    eff = (await mark(admin, a, 2, None))["sensor_effect"]
    assert [d["sensor_id"] for d in eff["sensor_deleted"]] == [s2]
    assert sorted(await iface(rt, a)) == [7]


async def test_only_the_manual_mark_acts(rt: Runtime, admin: httpx.AsyncClient) -> None:
    a, _ = await _lab(rt, admin)
    # important by the criteria alone (port 3, trunk): nothing is created
    ports = (await admin.get(f"/api/devices/{a}/ports")).json()["ports"]
    assert next(p for p in ports if p["if_index"] == 3)["important"] is True
    assert await iface(rt, a) == {}
    # auto -> "not important" / not -> auto never delete (no manual "important" mark removed)
    s1 = await make_sensor(admin, a, "snmp_interface", {"if_index": 1})
    eff = (await mark(admin, a, 1, False))["sensor_effect"]
    assert eff["sensor_deleted"] == [] and eff["sensor_created"] is None
    eff = (await mark(admin, a, 1, None))["sensor_effect"]
    assert eff["sensor_deleted"] == []
    assert [s["id"] for s in (await iface(rt, a))[1]] == [s1["id"]]
    # "not important" -> important creates
    eff = (await mark(admin, a, 2, False))["sensor_effect"]
    eff = (await mark(admin, a, 2, True))["sensor_effect"]
    assert eff["sensor_created"] is not None


async def test_switch_off_behaves_as_180(rt: Runtime, admin: httpx.AsyncClient) -> None:
    a, _ = await _lab(rt, admin)
    s = (await admin.get("/api/settings")).json()
    assert s["important_port_auto_sensor"] is True
    r = await admin.put("/api/settings", json={"important_port_auto_sensor": False})
    assert r.status_code == 200 and r.json()["important_port_auto_sensor"] is False
    off = {
        "auto_sensor": False,
        "dry_run": False,
        "sensor_created": None,
        "impact_raised": [],
        "sensor_deleted": [],
        "sensor_kept": [],
    }
    assert (await mark(admin, a, 1, True))["sensor_effect"] == off
    assert await iface(rt, a) == {}
    s8 = await make_sensor(admin, a, "snmp_interface", {"if_index": 8})
    assert (await mark(admin, a, 8, True))["sensor_effect"] == off
    assert (await iface(rt, a))[8][0]["impact"] == "warning"
    assert (await mark(admin, a, 8, False))["sensor_effect"] == off
    assert (await iface(rt, a))[8][0]["id"] == s8["id"]
    assert (await preview(admin, a, 8, True)) == {**off, "dry_run": True}
    await admin.put("/api/settings", json={"important_port_auto_sensor": True})


async def test_device_disabled_and_errors(
    rt: Runtime, admin: httpx.AsyncClient, viewer: httpx.AsyncClient
) -> None:
    a, _ = await _lab(rt, admin)
    assert (await viewer.post(url(a, 1) + "/preview", json={"important": True})).status_code == 403
    assert (await admin.post(url(a, 999) + "/preview", json={"important": True})).status_code == 404
    assert (
        await admin.post(url(9999, 1) + "/preview", json={"important": True})
    ).status_code == 404
    assert (await admin.post(url(a, 1) + "/preview", json={})).status_code == 422
    # a port whose interface is gone from the inventory: 404, nothing created
    assert (await admin.put(url(a, 999), json={"important": True})).status_code == 404
    assert await iface(rt, a) == {}
    # a paused device: the sensor is created paused (as a template apply does)
    await admin.patch(f"/api/devices/{a}", json={"enabled": False})
    await mark(admin, a, 1, True)
    assert (await iface(rt, a))[1][0]["status"] == "paused"


async def test_concurrent_marks_make_one_sensor(rt: Runtime, admin: httpx.AsyncClient) -> None:
    a, _ = await _lab(rt, admin)
    await asyncio.gather(*(admin.put(url(a, 1), json={"important": True}) for _ in range(4)))
    assert len((await iface(rt, a))[1]) == 1


@pytest.mark.parametrize("removed", [False, True])
async def test_template_apply_keeps_the_marked_sensor(
    rt: Runtime, admin: httpx.AsyncClient, removed: bool
) -> None:
    """Re-apply with "remove unselected interfaces" choosing other ports keeps the sensor of a
    marked port (switch ON); with the switch OFF it goes, as in 1.8.0. No SNMP needed: an
    explicit ifIndex list makes the removal decision without an enumeration."""
    a, _ = await _lab(rt, admin, host="127.0.0.1")
    await admin.patch(
        f"/api/devices/{a}",
        json={"snmp_credentials": {"version": "v2c", "port": 9, "community": "x", "retries": 0}},
    )
    if removed:
        await admin.put("/api/settings", json={"important_port_auto_sensor": False})
        await make_sensor(admin, a, "snmp_interface", {"if_index": 2})
        await mark(admin, a, 2, True)
    else:
        await mark(admin, a, 2, True)
    sid = (await iface(rt, a))[2][0]["id"]
    r = await admin.post(
        f"/api/devices/{a}/apply-template",
        json={
            "template_id": "generic_snmp",
            "interfaces": [5],
            "remove_unselected_interfaces": True,
        },
    )
    assert r.status_code == 200, r.text
    res = r.json()
    if removed:
        assert [x["sensor_id"] for x in res["removed"]] == [sid]
        assert res["kept_important"] == []
        assert 2 not in await iface(rt, a)
        await admin.put("/api/settings", json={"important_port_auto_sensor": True})
    else:
        assert res["removed"] == []
        assert res["kept_important"] == [{"sensor_id": sid, "name": "Gi1/0/2"}]
        assert [s["id"] for s in (await iface(rt, a))[2]] == [sid]
        assert (await iface(rt, a))[2][0]["impact"] == "critical"


AGENT_IP = "127.0.18.1"


@pytest.fixture(scope="module")
def agent_port() -> Iterator[int]:
    from tests.snmpsim_agents import start_agent
    from tests.test_13_apply import _free_udp_port, switch_records

    port = _free_udp_port(AGENT_IP)
    agent = start_agent(AGENT_IP, port, {"public": switch_records()})
    if agent is None:
        pytest.skip("snmpsim not available")
    yield port
    agent.stop()


async def test_template_reapply_does_not_duplicate(
    rt: Runtime, admin: httpx.AsyncClient, agent_port: int
) -> None:
    """A real apply (snmpsim agent): the marked port's sensor counts as existing, keeps its
    critical impact, and is the sensor the apply would have made."""
    ip, port = AGENT_IP, agent_port
    a, _ = await _lab(rt, admin, host=ip)
    creds = {"version": "v2c", "port": port, "community": "public", "retries": 0}
    await admin.patch(f"/api/devices/{a}", json={"snmp_credentials": creds})
    sid = (await mark(admin, a, 1, True))["sensor_effect"]["sensor_created"]["sensor_id"]
    for body in ({"interfaces": [1, 2]}, {}, {"interfaces": "all"}):
        r = await admin.post(
            f"/api/devices/{a}/apply-template", json={"template_id": "hpe_comware", **body}
        )
        assert r.status_code == 200, r.text
        names = [c["name"] for c in r.json()["created"] if c["type"] == "snmp_interface"]
        assert "Gi1/0/1" not in names
    rows = await iface(rt, a)
    assert [(s["id"], s["impact"], s["name"]) for s in rows[1]] == [(sid, "critical", "Gi1/0/1")]
    assert all(len(v) == 1 for v in rows.values())
    # the marked port's sensor is the one a template apply would have made
    new2 = rows[2][0]
    mine = rows[1][0]
    assert mine["interval_s"] == new2["interval_s"]
    assert set(mine["config"]) == set(new2["config"])
