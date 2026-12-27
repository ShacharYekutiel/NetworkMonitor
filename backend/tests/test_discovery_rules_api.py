"""[1.11 stage C] Discovery rules (api.md § [1.11 stage C]), against snmpsim:

- the keep-in-sync of a device template (ש5) is the link's `snmp_table` rule: the 1.10 endpoints
  and the rule API show and change the same thing, and every write leaves the 1.10 row exactly as
  1.10 writes it (`known`, `ignored`, on/off, last result);
- interfaces (`snmp_interfaces`, new): OFF until created and turned on (nothing is read before);
  the first sync is a baseline (nothing added); a new interface gets a linked sensor marked "new",
  a gone one is paused and kept (never deleted), and resumed when back; a failed read changes
  nothing; one event per sync; the cap is a setting;
- gone objects are kept by default (`keep_days` 0); the opt-in removal after N days is
  `test_discovery_keep_days.py` (its bound, `discovery_keep_days_max`, is checked here too);
- instance-set rules follow the area toggles (hidden and 409 while OFF), as the 1.10 routes;
- the one settings group lists the 1.10 keys; viewers read, admins write; no secret in any answer.
"""

from __future__ import annotations

import socket
from collections.abc import Iterator
from typing import Any

import httpx
import pytest
from sqlalchemy import select, text

from netmon.links.discovery import store
from netmon.models import DeviceTemplateSync, Sensor
from netmon.services import template_sync as ts
from netmon.templates import registry
from netmon.templates.library import validate_template
from tests.conftest import make_device, requires_db
from tests.snmpsim_agents import interfaces, start_agent, system
from tests.test_template_sync import COL, TEMPLATE, TID, _psus
from tests.test_template_sync import Box as _PsuBox

pytestmark = requires_db

TID_IF = "qa_if_sync"
IF_TEMPLATE = {
    "schema": 1,
    "id": TID_IF,
    "name": {"en": "QA interfaces", "he": "ממשקים QA"},
    "priority": 10,
    "match": [{"requires_snmp": True, "sys_object_id_prefixes": ["1.3.6.1.4.1.99999.8"]}],
    "entries": [
        {"kind": "sensor", "type": "snmp_system", "name": {"en": "System", "he": "מערכת"}},
        {"kind": "snmp_interfaces", "exclude_if_types": [24], "oper_up_only": True, "max": 48},
    ],
}
SECRET = "s3cr3t-community"


def _port(ip: str) -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind((ip, 0))
    p = s.getsockname()[1]
    s.close()
    return p


class IfBox:
    """An snmpsim agent whose interface table can change between syncs."""

    def __init__(self, ip: str) -> None:
        self.ip, self.port, self.agent = ip, _port(ip), None

    async def serve(self, rows: list[tuple[int, str, int, int]]) -> None:
        import asyncio

        if self.agent is not None:
            await asyncio.to_thread(self.agent.stop)
        recs = system("QA IF box", "1.3.6.1.4.1.99999.8.1", "if-box") + interfaces(rows)
        self.agent = await asyncio.to_thread(start_agent, self.ip, self.port, {SECRET: recs})
        if self.agent is None:
            pytest.skip("snmpsim not available")

    def stop(self) -> None:
        if self.agent is not None:
            self.agent.stop()
            self.agent = None


@pytest.fixture
def if_template() -> Iterator[dict[str, Any]]:
    t = validate_template(IF_TEMPLATE, TID_IF)
    reg = registry.current()
    reg.by_id[TID_IF] = t
    try:
        yield t
    finally:
        reg.by_id.pop(TID_IF, None)


@pytest.fixture
def psu_template() -> Iterator[dict[str, Any]]:
    t = validate_template(TEMPLATE, TID)
    reg = registry.current()
    reg.by_id[TID] = t
    try:
        yield t
    finally:
        reg.by_id.pop(TID, None)


@pytest.fixture
def ifbox() -> Iterator[IfBox]:
    b = IfBox("127.0.7.141")
    yield b
    b.stop()


@pytest.fixture
def psubox() -> Iterator[_PsuBox]:
    b = _PsuBox("127.0.7.142")
    yield b
    b.stop()


UP, DOWN, ETH, LOOP = 1, 2, 6, 24


async def _if_device(admin: httpx.AsyncClient, box: IfBox, name: str) -> dict[str, Any]:
    creds = {"port": box.port, "timeout_s": 1, "retries": 0, "community": SECRET}
    dev = await make_device(admin, name=name, host=box.ip, snmp_credentials=creds)
    r = await admin.post(
        f"/api/devices/{dev['id']}/apply-template",
        json={"template_id": TID_IF, "interfaces": [1]},
    )
    assert r.status_code == 200, r.text
    return dev


async def _ifs(rt: Any, device_id: int) -> dict[int, Sensor]:
    async with rt.sessionmaker() as s:
        rows = (
            await s.execute(
                select(Sensor).where(Sensor.device_id == device_id, Sensor.type == "snmp_interface")
            )
        ).scalars()
        return {int(x.config["if_index"]): x for x in rows}


async def _events(rt: Any, device_id: int) -> list[str]:
    async with rt.sessionmaker() as s:
        return [
            str(r[0])
            for r in await s.execute(
                text(
                    "SELECT message FROM events WHERE device_id = :d AND kind = 'infra_sync' "
                    "ORDER BY id"
                ),
                {"d": device_id},
            )
        ]


def _no_secret(body: Any) -> None:
    assert SECRET not in str(body)


# ---------------------------------------------------------------- interfaces
async def test_interfaces_off_baseline_new_gone_back(
    rt: Any, admin: httpx.AsyncClient, viewer: httpx.AsyncClient, if_template: Any, ifbox: IfBox
) -> None:
    await ifbox.serve([(1, "eth1", ETH, UP), (2, "eth2", ETH, UP), (9, "lo", LOOP, UP)])
    dev = await _if_device(admin, ifbox, "if-box")
    assert set(await _ifs(rt, dev["id"])) == {1}
    url = f"/api/devices/{dev['id']}/discovery-rules"
    v = (await viewer.get(url)).json()
    assert v["rules"] == [] and v["hidden_rules"] == 0
    assert [(a["template_id"], a["kind"]) for a in v["available"]] == [(TID_IF, "snmp_interfaces")]
    link_id = v["available"][0]["link_id"]
    # viewers read only
    r = await viewer.post(url, json={"link_id": link_id, "kind": "snmp_interfaces"})
    assert r.status_code == 403
    r = await admin.post(url, json={"link_id": link_id, "kind": "snmp_table"})
    assert r.status_code == 422 and r.json()["error"]["code"] == "nothing_to_discover"
    r = await admin.post(url, json={"link_id": link_id, "kind": "snmp_interfaces"})
    assert r.status_code == 201, r.text
    rule = r.json()
    assert (rule["kind"], rule["on"], rule["auto_add"], rule["keep_days"]) == (
        "snmp_interfaces", False, "off", 0,
    )  # fmt: skip
    rid = rule["rule_id"]
    r = await admin.post(url, json={"link_id": link_id, "kind": "snmp_interfaces"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "rule_exists"
    # OFF: the runner reads nothing, run is refused
    assert await rt.template_sync.tick() == 0
    r = await admin.post(f"/api/discovery-rules/{rid}/run")
    assert r.status_code == 409 and r.json()["error"]["code"] == "sync_off"
    # keep_days past its setting is refused (0 = keep forever, the default), unknown fields too
    r = await admin.patch(f"/api/discovery-rules/{rid}", json={"keep_days": 366})
    assert r.status_code == 422 and r.json()["error"]["code"] == "validation_error"
    r = await admin.patch(f"/api/discovery-rules/{rid}", json={"missing_policy": "alert"})
    assert r.status_code == 422
    # the preview of the first sync: a baseline (nothing added)
    pv = (await admin.post(f"/api/discovery-rules/{rid}/preview")).json()
    assert pv["first"] is True and pv["new"] == [] and pv["present"] == 3
    # ON: the first sync records every interface, adds nothing, no event
    r = await admin.patch(f"/api/discovery-rules/{rid}", json={"auto_add": "rules"})
    assert r.status_code == 200, r.text
    assert r.json()["result"]["added"] == [] and r.json()["rule"]["on"] is True
    assert r.json()["rule"]["counts"]["present"] == 3
    assert set(await _ifs(rt, dev["id"])) == {1}
    assert await _events(rt, dev["id"]) == []
    # a new interface (eth3 up) and a new down one (eth4): eth3 gets a linked sensor, "new"
    await ifbox.serve([(1, "eth1", ETH, UP), (2, "eth2", ETH, UP), (3, "eth3", ETH, UP),
                       (4, "eth4", ETH, DOWN), (9, "lo", LOOP, UP)])  # fmt: skip
    pv = (await admin.post(f"/api/discovery-rules/{rid}/preview")).json()
    assert [n["name"] for n in pv["new"]] == ["eth3"]
    out = (await admin.post(f"/api/discovery-rules/{rid}/run")).json()
    assert [a["name"] for a in out["added"]] == ["eth3"]
    ifs = await _ifs(rt, dev["id"])
    assert set(ifs) == {1, 3}
    s3 = ifs[3]
    assert s3.link_id == link_id and s3.item_key == '["snmp_interface",3]'
    assert s3.origin == f"template:{TID_IF}" and s3.state.get(ts.NEW_FLAG)
    assert len(await _events(rt, dev["id"])) == 1
    # eth2 was recorded by the baseline: never added by itself; eth4 (down) is not chosen
    out = (await admin.post(f"/api/discovery-rules/{rid}/run")).json()
    assert (out["added"], out["missing"]) == ([], [])
    # eth1 gone: paused and kept; its object is gone; one event
    await ifbox.serve([(2, "eth2", ETH, UP), (3, "eth3", ETH, UP), (9, "lo", LOOP, UP)])
    out = (await admin.post(f"/api/discovery-rules/{rid}/run")).json()
    ifs = await _ifs(rt, dev["id"])
    assert [m["sensor_id"] for m in out["missing"]] == [ifs[1].id]
    assert not ifs[1].enabled and ifs[1].status == "paused"
    assert ifs[1].status_message == ts.MISSING_MESSAGE
    objs = (await viewer.get(f"/api/discovery-rules/{rid}/objects?state=gone")).json()["items"]
    assert [(o["label"], o["sensor_id"], o["present"]) for o in objs] == [
        ("eth1", ifs[1].id, False), ("eth4", None, False),
    ]  # fmt: skip
    assert len(await _events(rt, dev["id"])) == 2
    # the device does not answer: a failed sync, nothing changes
    ifbox.stop()
    out = (await admin.post(f"/api/discovery-rules/{rid}/run")).json()
    assert out["error"] == "no_answer" and out["missing"] == []
    assert (await _ifs(rt, dev["id"]))[3].enabled
    # eth1 back: resumed
    await ifbox.serve([(1, "eth1", ETH, UP), (2, "eth2", ETH, UP), (3, "eth3", ETH, UP)])
    out = (await admin.post(f"/api/discovery-rules/{rid}/run")).json()
    assert [b["sensor_id"] for b in out["back"]] == [ifs[1].id]
    assert (await _ifs(rt, dev["id"]))[1].enabled
    # monitor on: eth2 gets its sensor now
    objs = (await viewer.get(f"/api/discovery-rules/{rid}/objects?q=eth2")).json()["items"]
    r = await admin.post(
        f"/api/discovery-rules/{rid}/objects/{objs[0]['id']}/monitor", json={"monitor": "on"}
    )
    assert r.status_code == 200, r.text
    assert r.json()["monitor"] == "on" and r.json()["sensor_id"] is not None
    assert set(await _ifs(rt, dev["id"])) == {1, 2, 3}
    r = await admin.post(
        f"/api/discovery-rules/{rid}/objects/{objs[0]['id']}/monitor", json={"monitor": "off"}
    )
    assert r.status_code == 422
    # scheduled: due by the interval setting, run by the one runner
    async with rt.sessionmaker() as s:
        await s.execute(
            text(
                "UPDATE discovery_rules SET last_sync_at = now() - interval '2 days' WHERE id = :r"
            ),
            {"r": rid},
        )
        await s.commit()
    assert await rt.template_sync.tick() == 1
    # nothing secret in any answer
    for path in (url, f"/api/discovery-rules/{rid}", f"/api/discovery-rules/{rid}/objects"):
        _no_secret((await admin.get(path)).text)
    # turned OFF: nothing more is read, nothing is resumed or deleted
    r = await admin.patch(f"/api/discovery-rules/{rid}", json={"auto_add": "off"})
    assert r.status_code == 200 and r.json()["rule"]["on"] is False
    assert await rt.template_sync.tick() == 0
    assert set(await _ifs(rt, dev["id"])) == {1, 2, 3}


async def test_interface_cap_is_the_setting(
    rt: Any, admin: httpx.AsyncClient, if_template: Any, ifbox: IfBox
) -> None:
    await ifbox.serve([(1, "eth1", ETH, UP)])
    dev = await _if_device(admin, ifbox, "if-cap")
    url = f"/api/devices/{dev['id']}/discovery-rules"
    link_id = (await admin.get(url)).json()["available"][0]["link_id"]
    rid = (await admin.post(url, json={"link_id": link_id, "kind": "snmp_interfaces"})).json()[
        "rule_id"
    ]
    await admin.patch(f"/api/discovery-rules/{rid}", json={"auto_add": "rules"})
    r = await admin.put("/api/settings", json={"template_sync_max_new": 1})
    assert r.status_code == 200, r.text
    await ifbox.serve([(1, "eth1", ETH, UP), (2, "eth2", ETH, UP), (3, "eth3", ETH, UP)])
    out = (await admin.post(f"/api/discovery-rules/{rid}/run")).json()
    assert [a["name"] for a in out["added"]] == ["eth2"]
    assert [c["name"] for c in out["capped"]] == ["eth3"]
    # the capped one is added by the next sync (room again)
    out = (await admin.post(f"/api/discovery-rules/{rid}/run")).json()
    assert [a["name"] for a in out["added"]] == ["eth3"]


async def _if_rule(admin: httpx.AsyncClient, dev: dict[str, Any]) -> int:
    """The device's interface rule, created and turned on (the baseline sync)."""
    url = f"/api/devices/{dev['id']}/discovery-rules"
    link_id = (await admin.get(url)).json()["available"][0]["link_id"]
    r = await admin.post(url, json={"link_id": link_id, "kind": "snmp_interfaces"})
    assert r.status_code == 201, r.text
    rid = int(r.json()["rule_id"])
    r = await admin.patch(f"/api/discovery-rules/{rid}", json={"auto_add": "rules"})
    assert r.status_code == 200, r.text
    return rid


async def test_interface_renumbered_is_the_same_sensor(
    rt: Any, admin: httpx.AsyncClient, viewer: httpx.AsyncClient, if_template: Any, ifbox: IfBox
) -> None:
    """A reboot renumbers ifIndex: the interface (same ifName) keeps its sensor, re-pointed to
    the new ifIndex (our config only), enabled, neither gone nor new; one event says so."""
    await ifbox.serve([(1, "eth1", ETH, UP), (2, "eth2", ETH, UP), (9, "lo", LOOP, UP)])
    dev = await _if_device(admin, ifbox, "if-renum")
    s1 = (await _ifs(rt, dev["id"]))[1]
    rid = await _if_rule(admin, dev)
    async with rt.sessionmaker() as s:  # counters of the old ifIndex
        await s.execute(
            text("UPDATE sensors SET state = CAST(:st AS jsonb) WHERE id = :i"),
            {"i": s1.id, "st": '{"t": 1.0, "hc": true, "in_octets": 5, "out_octets": 7}'},
        )
        await s.commit()
    # eth1 1 -> 12, eth2 2 -> 1 (the index eth1 left), lo 9 -> 19
    await ifbox.serve([(1, "eth2", ETH, UP), (12, "eth1", ETH, UP), (19, "lo", LOOP, UP)])
    pv = (await admin.post(f"/api/discovery-rules/{rid}/preview")).json()
    assert pv["moved"] == [{"sensor_id": s1.id, "name": "eth1", "from": 1, "to": 12}]
    assert (pv["new"], pv["missing"]) == ([], [])
    out = (await admin.post(f"/api/discovery-rules/{rid}/run")).json()
    assert out["moved"] == [{"sensor_id": s1.id, "name": "eth1", "from": 1, "to": 12}]
    assert (out["added"], out["missing"], out["back"]) == ([], [], [])
    ifs = await _ifs(rt, dev["id"])
    assert set(ifs) == {12}
    s = ifs[12]
    assert s.id == s1.id and s.enabled and s.status != "paused"
    assert s.item_key == '["snmp_interface",12]' and s.link_id == s1.link_id
    assert s.config["if_name"] == "eth1"
    assert not {"t", "hc", "in_octets", "out_octets"} & set(s.state or {})
    objs = (await viewer.get(f"/api/discovery-rules/{rid}/objects")).json()["items"]
    assert sorted((o["label"], o["present"], o["sensor_id"]) for o in objs) == [
        ("eth1", True, s1.id), ("eth2", True, None), ("lo", True, None),
    ]  # fmt: skip
    ev = await _events(rt, dev["id"])
    assert len(ev) == 1 and "1 renumbered by the device" in ev[0]
    rule = (await viewer.get(f"/api/discovery-rules/{rid}")).json()
    assert rule["last_result"]["moved"] == 1
    # stable: the next sync changes nothing
    out = (await admin.post(f"/api/discovery-rules/{rid}/run")).json()
    assert (out["moved"], out["added"], out["missing"]) == ([], [], [])
    assert len(await _events(rt, dev["id"])) == 1
    # a swap of two monitored ports: both sensors move, nothing gone or new
    r = await admin.post(
        f"/api/devices/{dev['id']}/apply-template",
        json={"template_id": TID_IF, "interfaces": [1]},
    )
    assert r.status_code == 200, r.text
    s2 = (await _ifs(rt, dev["id"]))[1]
    await ifbox.serve([(1, "eth1", ETH, UP), (12, "eth2", ETH, UP), (19, "lo", LOOP, UP)])
    out = (await admin.post(f"/api/discovery-rules/{rid}/run")).json()
    assert sorted((m["sensor_id"], m["from"], m["to"]) for m in out["moved"]) == sorted(
        [(s1.id, 12, 1), (s2.id, 1, 12)]
    )
    assert (out["added"], out["missing"]) == ([], [])
    ifs = await _ifs(rt, dev["id"])
    assert (ifs[1].id, ifs[12].id) == (s1.id, s2.id)
    assert ifs[1].item_key == '["snmp_interface",1]' and ifs[12].item_key == '["snmp_interface",12]'
    _no_secret(out)


async def test_interface_duplicate_names_keep_ifindex_identity(
    rt: Any, admin: httpx.AsyncClient, if_template: Any, ifbox: IfBox
) -> None:
    """Ambiguous names (twice on the device, or on two of the rule's objects): ifIndex identity,
    exactly as before (gone + new)."""
    await ifbox.serve([(1, "eth1", ETH, UP), (2, "eth2", ETH, UP)])
    dev = await _if_device(admin, ifbox, "if-dup")
    s1 = (await _ifs(rt, dev["id"]))[1]
    rid = await _if_rule(admin, dev)
    # eth1 now answered twice: not a renumbering
    await ifbox.serve([(2, "eth2", ETH, UP), (5, "eth1", ETH, UP), (6, "eth1", ETH, UP)])
    out = (await admin.post(f"/api/discovery-rules/{rid}/run")).json()
    assert out["moved"] == []
    assert [m["sensor_id"] for m in out["missing"]] == [s1.id]
    assert sorted(a["name"] for a in out["added"]) == ["eth1", "eth1"]
    ifs = await _ifs(rt, dev["id"])
    assert set(ifs) == {1, 5, 6} and not ifs[1].enabled
    # two recorded objects named "mgmt": the name the device answers once is still ambiguous
    await ifbox.serve([(3, "mgmt", ETH, DOWN), (4, "mgmt", ETH, DOWN)])
    dev2 = await _if_device(admin, ifbox, "if-dup2")
    rid2 = await _if_rule(admin, dev2)
    await ifbox.serve([(7, "mgmt", ETH, UP)])
    out = (await admin.post(f"/api/discovery-rules/{rid2}/run")).json()
    assert out["moved"] == [] and [a["name"] for a in out["added"]] == ["mgmt"]


async def test_interface_renamed_same_index_is_the_same_object(
    rt: Any, admin: httpx.AsyncClient, viewer: httpx.AsyncClient, if_template: Any, ifbox: IfBox
) -> None:
    await ifbox.serve([(1, "eth1", ETH, UP), (2, "eth2", ETH, UP)])
    dev = await _if_device(admin, ifbox, "if-rename")
    s1 = (await _ifs(rt, dev["id"]))[1]
    rid = await _if_rule(admin, dev)
    await ifbox.serve([(1, "uplink", ETH, UP), (2, "eth2", ETH, UP)])
    out = (await admin.post(f"/api/discovery-rules/{rid}/run")).json()
    assert (out["moved"], out["added"], out["missing"], out["back"]) == ([], [], [], [])
    ifs = await _ifs(rt, dev["id"])
    assert set(ifs) == {1} and ifs[1].id == s1.id and ifs[1].enabled
    objs = (await viewer.get(f"/api/discovery-rules/{rid}/objects")).json()["items"]
    assert sorted((o["label"], o["present"]) for o in objs) == [("eth2", True), ("uplink", True)]
    assert await _events(rt, dev["id"]) == []


# ---------------------------------------------------------------- ש5 folded in
async def test_keep_in_sync_is_the_table_rule(
    rt: Any, admin: httpx.AsyncClient, viewer: httpx.AsyncClient, psu_template: Any,
    psubox: _PsuBox,
) -> None:  # fmt: skip
    await psubox.serve([1, 2])
    creds = {"port": psubox.port, "timeout_s": 1, "retries": 0}
    dev = await make_device(admin, name="psu-rule", host=psubox.ip, snmp_credentials=creds)
    r = await admin.post(f"/api/devices/{dev['id']}/apply-template", json={"template_id": TID})
    assert r.status_code == 200, r.text
    url = f"/api/devices/{dev['id']}/discovery-rules"
    v = (await admin.get(url)).json()
    assert [(a["kind"]) for a in v["available"]] == ["snmp_table"] and v["rules"] == []
    # the 1.10 endpoint turns it on: the rule appears, ON, with the rows as its objects
    await psubox.serve([1, 2, 3])
    r = await admin.put(f"/api/devices/{dev['id']}/template-sync/{TID}", json={"enabled": True})
    assert r.status_code == 200, r.text
    v = (await viewer.get(url)).json()
    assert v["available"] == []
    (rule,) = v["rules"]
    assert (rule["kind"], rule["on"], rule["legacy"]) == ("snmp_table", True, "template_sync")
    assert rule["counts"]["objects"] == 3 and rule["counts"]["present"] == 3
    rid = rule["rule_id"]

    async def legacy() -> tuple[bool, list[Any], list[Any], Any]:
        async with rt.sessionmaker() as s:
            row = await s.get(DeviceTemplateSync, (dev["id"], TID))
            assert row is not None
            return row.enabled, row.known, row.ignored, row.last_sync_at

    on, known, ignored, _at = await legacy()
    # [1.10.0] the 1.10 row as release-1.10 writes it: the row-keys mark, then the label keys
    assert on and ignored == []
    assert known == [["#row-keys", 1]] + [["row", COL, None, f"PSU {i}"] for i in (1, 2, 3)]
    objs = (await viewer.get(f"/api/discovery-rules/{rid}/objects")).json()["items"]
    assert sorted(o["key"] for o in objs) == sorted(store.key_text(k) for k in known[1:])
    # gone: the 1.10 sync pauses PSU 2; its object is gone, the sensor kept
    await psubox.serve([1, 3])
    out = (await admin.post(f"/api/discovery-rules/{rid}/run")).json()
    psus = await _psus(rt, dev["id"])
    assert [m["sensor_id"] for m in out["missing"]] == [psus["PSU 2"].id]
    gone = (await viewer.get(f"/api/discovery-rules/{rid}/objects?state=gone")).json()["items"]
    assert [(o["label"], o["sensor_id"]) for o in gone] == [("PSU 2", psus["PSU 2"].id)]
    assert "known" not in gone[0]["attributes"]
    # ignore a row from the rule API: the 1.10 row's `ignored` has it; the 1.10 list agrees
    objs = (await viewer.get(f"/api/discovery-rules/{rid}/objects?q=PSU 3")).json()["items"]
    r = await admin.post(
        f"/api/discovery-rules/{rid}/objects/{objs[0]['id']}/monitor", json={"monitor": "ignored"}
    )
    assert r.status_code == 200, r.text and r.json()["monitor"] == "ignored"
    on, known2, ignored, _at = await legacy()
    assert on and known2 == known and ignored == [["row", COL, None, "PSU 3"]]
    item = (await admin.get(f"/api/devices/{dev['id']}/template-sync")).json()["items"][0]
    assert item["ignored"] == 1 and item["enabled"]
    # OFF from the rule API: the 1.10 row is OFF too, nothing is resumed or deleted
    r = await admin.patch(f"/api/discovery-rules/{rid}", json={"auto_add": "off"})
    assert r.status_code == 200 and r.json()["rule"]["on"] is False
    assert (await legacy())[0] is False
    assert not (await _psus(rt, dev["id"]))["PSU 2"].enabled
    r = await admin.post(f"/api/discovery-rules/{rid}/run")
    assert r.status_code == 409
    # ON again from the rule API: the first sync of the 1.10 service runs
    await psubox.serve([1, 2, 3])
    r = await admin.patch(f"/api/discovery-rules/{rid}", json={"auto_add": "rules"})
    assert r.status_code == 200, r.text
    assert [b["sensor_id"] for b in r.json()["result"]["back"]] == [psus["PSU 2"].id]
    assert (await legacy())[0] is True
    # one settings group of 1.10 keys
    g = (await admin.get("/api/settings/discovery-rules")).json()["items"]
    keys = [i["key"] for i in g]
    assert keys[:3] == ["template_sync_interval_min", "template_sync_max_new",
                        "template_sync_event_min"]  # fmt: skip
    assert "infra_set_max_instances" in keys
    assert all(i["reason"] for i in g)
    assert (await viewer.get("/api/settings/discovery-rules")).status_code == 403


async def test_rules_without_access(app: Any, viewer: httpx.AsyncClient) -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as anon:
        await _anonymous(anon)
    assert (await viewer.get("/api/discovery-rules/999999")).status_code == 404
    assert (await viewer.patch("/api/discovery-rules/1", json={})).status_code == 403
    assert (await viewer.post("/api/discovery-rules/1/run")).status_code == 403


async def _anonymous(client: httpx.AsyncClient) -> None:
    for method, path in (
        ("GET", "/api/devices/1/discovery-rules"),
        ("GET", "/api/discovery-rules/1"),
        ("GET", "/api/discovery-rules/1/objects"),
        ("GET", "/api/settings/discovery-rules"),
    ):
        r = await client.request(method, path)
        assert r.status_code == 401, (method, path)
