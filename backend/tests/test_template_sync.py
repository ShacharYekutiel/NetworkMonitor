"""[idea-S5] Keep a device template in sync, against snmpsim: a power supply added after the
template was applied is picked up (marked "new"), one removed is paused "No longer present on the
device" (never deleted) and resumed when it is back; a device with sync OFF is untouched; a table
that fails or answers nothing is a collection failure, not "every row missing"; one event per
sync, never one per sensor; the cap is a setting; a sensor the user deleted is never re-added."""

from __future__ import annotations

import socket
from collections.abc import Iterator
from typing import Any

import httpx
import pytest
from sqlalchemy import select, text

from netmon.models import Sensor
from netmon.services import template_sync as ts
from netmon.templates import registry
from netmon.templates.library import validate_template
from tests.conftest import make_device, requires_db
from tests.snmpsim_agents import start_agent, system

pytestmark = requires_db
TID = "qa_psu_sync"
COL = "1.3.6.1.4.1.99999.7.1.5"  # status column
LBL = "1.3.6.1.4.1.99999.7.1.8"  # label column
TEMPLATE = {
    "schema": 1,
    "id": TID,
    "name": {"en": "QA power supplies", "he": "ספקי כוח QA"},
    "priority": 10,
    "match": [{"requires_snmp": True, "sys_object_id_prefixes": ["1.3.6.1.4.1.99999.7"]}],
    "entries": [
        {"kind": "sensor", "type": "snmp_system", "name": {"en": "System", "he": "מערכת"}},
        {
            "kind": "snmp_table",
            "walk_oid": COL,
            "label_oid": LBL,
            "name": {"en": "{label}", "he": "{label}"},
            "config": {"value_type": "gauge"},
            "max": 16,
            "confidence": "low",
        },
    ],
}


def _port(ip: str) -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind((ip, 0))
    p = s.getsockname()[1]
    s.close()
    return p


def _records(psus: list[int]) -> list[Any]:
    out = system("QA PSU box", "1.3.6.1.4.1.99999.7.1", "psu-box")
    for i in psus:
        out += [(f"{COL}.{i}", 2, "40"), (f"{LBL}.{i}", 4, f"PSU {i}")]
    return out


class Box:
    """One snmpsim agent at a fixed ip:port whose rows can change between syncs."""

    def __init__(self, ip: str) -> None:
        self.ip, self.port, self.agent = ip, _port(ip), None

    async def serve(self, psus: list[int]) -> None:
        import asyncio

        if self.agent is not None:
            await asyncio.to_thread(self.agent.stop)
        # start_agent waits with asyncio.run: in a thread of its own
        self.agent = await asyncio.to_thread(
            start_agent, self.ip, self.port, {"public": _records(psus)}
        )
        if self.agent is None:
            pytest.skip("snmpsim not available")

    def stop(self) -> None:
        if self.agent is not None:
            self.agent.stop()


@pytest.fixture
def template() -> Iterator[dict[str, Any]]:
    t = validate_template(TEMPLATE, TID)
    reg = registry.current()
    reg.by_id[TID] = t
    try:
        yield t
    finally:
        reg.by_id.pop(TID, None)


@pytest.fixture
def box() -> Iterator[Box]:
    b = Box("127.0.7.140")
    yield b
    b.stop()


async def _device(admin: httpx.AsyncClient, box: Box, name: str) -> dict[str, Any]:
    creds = {"port": box.port, "timeout_s": 1, "retries": 0}
    dev = await make_device(admin, name=name, host=box.ip, snmp_credentials=creds)
    r = await admin.post(f"/api/devices/{dev['id']}/apply-template", json={"template_id": TID})
    assert r.status_code == 200, r.text
    return dev


async def _psus(rt: Any, device_id: int) -> dict[str, Sensor]:
    async with rt.sessionmaker() as s:
        rows = (
            await s.execute(
                select(Sensor).where(Sensor.device_id == device_id, Sensor.type == "snmp_custom")
            )
        ).scalars()
        return {x.name: x for x in rows}


async def _events(rt: Any, device_id: int) -> list[str]:
    async with rt.sessionmaker() as s:
        return [
            r[0]
            for r in await s.execute(
                text(
                    "SELECT message FROM events WHERE device_id = :d AND kind = 'infra_sync' "
                    "ORDER BY id"
                ),
                {"d": device_id},
            )  # fmt: skip
        ]


URL = "/api/devices/{d}/template-sync"


async def test_add_remove_back_and_untouched_without_sync(
    rt: Any, admin: httpx.AsyncClient, template: Any, box: Box
) -> None:
    await box.serve([1, 2])
    dev = await _device(admin, box, "psu-box")
    other = await _device(admin, box, "psu-box-off")  # applied, sync never turned on
    assert set(await _psus(rt, dev["id"])) == {"PSU 1", "PSU 2"}
    lst = (await admin.get(URL.format(d=dev["id"]))).json()["items"]
    assert [(i["template_id"], i["enabled"], i["syncable"]) for i in lst] == [(TID, False, True)]
    # a third power supply appears; the preview says so and writes nothing
    await box.serve([1, 2, 3])
    pv = (await admin.post(f"{URL.format(d=dev['id'])}/{TID}/preview")).json()
    assert [n["name"] for n in pv["new"]] == ["PSU 3"] and pv["missing"] == []
    assert set(await _psus(rt, dev["id"])) == {"PSU 1", "PSU 2"}
    # turn sync on: the first sync adds it, marked "new"; no event for the user's own action
    r = await admin.put(f"{URL.format(d=dev['id'])}/{TID}", json={"enabled": True})
    assert r.status_code == 200, r.text
    assert [a["name"] for a in r.json()["result"]["added"]] == ["PSU 3"]
    psus = await _psus(rt, dev["id"])
    assert psus["PSU 3"].origin == f"template:{TID}" and psus["PSU 3"].state[ts.NEW_FLAG]
    assert await _events(rt, dev["id"]) == []
    item = (await admin.get(URL.format(d=dev["id"]))).json()["items"][0]
    assert item["enabled"] and [n["name"] for n in item["new"]] == ["PSU 3"]
    # PSU 2 removed: paused "No longer present on the device", never deleted; one event
    await box.serve([1, 3])
    out = await ts.run(rt, dev["id"], TID)
    assert [m["sensor_id"] for m in out["missing"]] == [psus["PSU 2"].id]
    psus = await _psus(rt, dev["id"])
    assert psus["PSU 2"].enabled is False and psus["PSU 2"].status == "paused"
    assert psus["PSU 2"].status_message == ts.MISSING_MESSAGE
    ev = await _events(rt, dev["id"])
    assert len(ev) == 1 and "1 no longer present" in ev[0]
    # it comes back: resumed (only the one the sync paused)
    await box.serve([1, 2, 3])
    out = await ts.run(rt, dev["id"], TID)
    assert [b["sensor_id"] for b in out["back"]] == [psus["PSU 2"].id]
    psus = await _psus(rt, dev["id"])
    assert psus["PSU 2"].enabled and ts.MISSING_FLAG not in psus["PSU 2"].state
    # acknowledge clears the "new" marks
    r = await admin.post(f"{URL.format(d=dev['id'])}/{TID}/acknowledge")
    assert r.json()["acknowledged"] == 1
    # the device without sync is untouched by all of it
    assert set(await _psus(rt, other["id"])) == {"PSU 1", "PSU 2"}
    assert await _events(rt, other["id"]) == []


async def test_failures_are_not_missing_and_deleted_is_not_readded(
    rt: Any, admin: httpx.AsyncClient, template: Any, box: Box
) -> None:
    await box.serve([1, 2])
    dev = await _device(admin, box, "psu-box2")
    await admin.put(f"{URL.format(d=dev['id'])}/{TID}", json={"enabled": True})
    # the table answers nothing at all: a collection failure, nothing paused
    await box.serve([])
    out = await ts.run(rt, dev["id"], TID)
    assert out["missing"] == [] and out["failed_entries"] == [1]
    # the agent is gone (timeout): nothing paused either
    box.stop()
    box.agent = None
    out = await ts.run(rt, dev["id"], TID)
    assert out["missing"] == []
    psus = await _psus(rt, dev["id"])
    assert all(s.enabled for s in psus.values())
    # a sensor the user deleted is never re-added
    await box.serve([1, 2])
    r = await admin.delete(f"/api/sensors/{psus['PSU 1'].id}")
    assert r.status_code == 204, r.text
    out = await ts.run(rt, dev["id"], TID)
    assert out["added"] == []
    assert set(await _psus(rt, dev["id"])) == {"PSU 2"}


async def test_cap_and_ignored(rt: Any, admin: httpx.AsyncClient, template: Any, box: Box) -> None:
    await box.serve([1])
    dev = await _device(admin, box, "psu-box3")
    await admin.put("/api/settings", json={"template_sync_max_new": 2})
    await box.serve([1, 2, 3, 4, 5])
    pv = (await admin.post(f"{URL.format(d=dev['id'])}/{TID}/preview")).json()
    assert len(pv["new"]) == 2 and len(pv["capped"]) == 2
    ignore = [pv["new"][0]["key"]]
    r = await admin.put(f"{URL.format(d=dev['id'])}/{TID}", json={"enabled": True,
                                                                  "ignored": ignore})  # fmt: skip
    assert r.status_code == 200, r.text
    names = set(await _psus(rt, dev["id"]))
    assert "PSU 2" not in names  # ignored
    assert len(names) == 3  # PSU 1 + 2 added (the cap), 1 capped for the next sync
    out = await ts.run(rt, dev["id"], TID)
    assert len(out["added"]) == 1
    await admin.put("/api/settings", json={"template_sync_max_new": 32})


async def test_off_and_errors(rt: Any, admin: httpx.AsyncClient, template: Any, box: Box) -> None:
    await box.serve([1])
    dev = await _device(admin, box, "psu-box4")
    r = await admin.post(f"{URL.format(d=dev['id'])}/{TID}/run")
    assert r.status_code == 409 and r.json()["error"]["code"] == "sync_off"
    r = await admin.put(f"{URL.format(d=dev['id'])}/nope", json={"enabled": True})
    assert r.status_code == 422
    r = await admin.post(f"{URL.format(d=dev['id'])}/nope/preview")
    assert r.status_code == 404
    # the runner only touches pairs that are ON
    assert await rt.template_sync.tick() == 0


def test_partial_table_never_missing() -> None:
    """A table read in part (rows past its `max` or the row ceiling) adds new rows but never
    calls a row missing: the row may only be past the limit."""
    from types import SimpleNamespace

    from netmon.templates.apply import TablePlan, TableRow

    row = TableRow(("snmp_custom", f"{COL}.1", None), "snmp_custom", "PSU 1",
                   {"oid": f"{COL}.1"}, {}, None, 1)  # fmt: skip
    gone = SimpleNamespace(type="snmp_custom", config={"oid": f"{COL}.9"}, origin=f"template:{TID}",
                           state={}, enabled=True, id=9, name="PSU 9")  # fmt: skip
    for state, missing in (("partial", []), ("ok", [9])):
        plan = TablePlan([row], {1: state}, {1: COL}, [], [])
        d = ts.diff(plan, [gone], TID, set(), set(), 0)  # type: ignore[list-item]
        assert [s.id for s in d.missing] == missing, state
        assert [r.name for r in d.new] == ["PSU 1"]
