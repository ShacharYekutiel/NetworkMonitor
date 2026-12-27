"""[idea-S5] Keep a device template in sync, against snmpsim: a power supply added after the
template was applied is picked up (marked "new"), one removed is paused "No longer present on the
device" (never deleted) and resumed when it is back; a device with sync OFF is untouched; a table
that fails or answers nothing is a collection failure, not "every row missing"; one event per
sync, never one per sensor; the cap is a setting; a sensor the user deleted is never re-added.
Only a row the walk no longer answers is gone: a row that is zero (`skip_zero`) or filtered out
now is "present, not selected" (never paused, never re-created when it flips back), and a `when`
that turns false is a collection failure."""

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
OPER = "1.3.6.1.4.1.99999.7.1.6"  # oper column (1 up, 2 down)
FLAG = "1.3.6.1.4.1.99999.7.2.0"  # scalar for `when` (1 = the table applies)
TID_F = "qa_psu_sync_filtered"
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


def _filtered() -> dict[str, Any]:
    """The same table with `skip_zero`, a filter on the oper column and a `when`."""
    t = {**TEMPLATE, "id": TID_F, "name": {"en": "QA PSU filtered", "he": "ספקים מסוננים QA"}}
    t["entries"] = [
        TEMPLATE["entries"][0],
        {
            **TEMPLATE["entries"][1],
            "skip_zero": True,
            "filters": [{"oid": OPER, "in": [1]}],
            "when": [{"oid": FLAG, "in": [1]}],
        },
    ]
    return t


def _port(ip: str) -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind((ip, 0))
    p = s.getsockname()[1]
    s.close()
    return p


def _records(psus: list[int] | dict[int, tuple[int, int]], flag: int = 1) -> list[Any]:
    """psus: indexes (value 40, oper up) or index -> (value, oper)."""
    rows = psus if isinstance(psus, dict) else {i: (40, 1) for i in psus}
    out = system("QA PSU box", "1.3.6.1.4.1.99999.7.1", "psu-box") + [(FLAG, 2, str(flag))]
    for i, (value, oper) in rows.items():
        out += [(f"{COL}.{i}", 2, str(value)), (f"{LBL}.{i}", 4, f"PSU {i}"),
                (f"{OPER}.{i}", 2, str(oper))]  # fmt: skip
    return out


class Box:
    """One snmpsim agent at a fixed ip:port whose rows can change between syncs."""

    def __init__(self, ip: str) -> None:
        self.ip, self.port, self.agent = ip, _port(ip), None

    async def serve(self, psus: list[int] | dict[int, tuple[int, int]], flag: int = 1) -> None:
        import asyncio

        if self.agent is not None:
            await asyncio.to_thread(self.agent.stop)
        # start_agent waits with asyncio.run: in a thread of its own
        self.agent = await asyncio.to_thread(
            start_agent, self.ip, self.port, {"public": _records(psus, flag)}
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
def filtered() -> Iterator[dict[str, Any]]:
    t = validate_template(_filtered(), TID_F)
    reg = registry.current()
    reg.by_id[TID_F] = t
    try:
        yield t
    finally:
        reg.by_id.pop(TID_F, None)


@pytest.fixture
def box() -> Iterator[Box]:
    b = Box("127.0.7.140")
    yield b
    b.stop()


async def _device(admin: httpx.AsyncClient, box: Box, name: str, tid: str = TID) -> dict[str, Any]:
    creds = {"port": box.port, "timeout_s": 1, "retries": 0}
    dev = await make_device(admin, name=name, host=box.ip, snmp_credentials=creds)
    r = await admin.post(f"/api/devices/{dev['id']}/apply-template", json={"template_id": tid})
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
    # [1.10.0] the template's display name, not its id (events are stored in English)
    assert ev[0].startswith("Template QA power supplies on psu-box:"), ev[0]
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
    assert out["missing"] == [] and out["failed_entries"] == [COL]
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


async def test_unreachable_device_is_a_failed_sync_manual_and_scheduled(
    rt: Any, admin: httpx.AsyncClient, template: Any, box: Box
) -> None:
    """[1.10.0] Owner test guide 20: the device does not answer SNMP. "Sync now" and the scheduled
    sync record a FAILED sync (last_result.error = no_answer, not "0 added, 0 gone"); nothing is
    changed (no sensor paused, added or resumed; `known` kept); the card shows the failure."""
    await box.serve([1, 2])
    dev = await _device(admin, box, "psu-box6")
    r = await admin.put(f"{URL.format(d=dev['id'])}/{TID}", json={"enabled": True})
    assert r.status_code == 200, r.text

    async def known() -> list[Any]:
        async with rt.sessionmaker() as s:
            return (
                await s.execute(
                    text("SELECT known FROM device_template_sync WHERE device_id = :d"),
                    {"d": dev["id"]},
                )
            ).scalar_one()

    before = await known()
    box.stop()
    box.agent = None
    # manual: POST .../run
    r = await admin.post(f"{URL.format(d=dev['id'])}/{TID}/run")
    assert r.status_code == 200, r.text
    assert r.json()["error"] == ts.NO_ANSWER and r.json()["added"] == []
    lr = (await admin.get(URL.format(d=dev["id"]))).json()["items"][0]["last_result"]
    assert lr["error"] == ts.NO_ANSWER and lr["failed_entries"] == [COL]
    assert "added" not in lr and "missing" not in lr  # never shown as "0 added, 0 gone"
    psus = await _psus(rt, dev["id"])
    assert set(psus) == {"PSU 1", "PSU 2"} and all(x.enabled for x in psus.values())
    assert await known() == before and await _events(rt, dev["id"]) == []
    # scheduled: due again, the runner records the same failure (no exception path). [1.11
    # stage C] the schedule is the pair's discovery rule (the 1.10 row is written beside it)
    async with rt.sessionmaker() as s:
        await s.execute(
            text(
                "UPDATE device_template_sync SET last_sync_at = now() - interval '2 days', "
                "last_result = NULL WHERE device_id = :d"
            ),
            {"d": dev["id"]},
        )
        await s.execute(
            text(
                "UPDATE discovery_rules SET last_sync_at = now() - interval '2 days', "
                "last_result = NULL WHERE kind = 'snmp_table' AND link_id IN "
                "(SELECT id FROM template_bindings WHERE device_id = :d)"
            ),
            {"d": dev["id"]},
        )
        await s.commit()
    assert await rt.template_sync.tick() >= 1
    lr = (await admin.get(URL.format(d=dev["id"]))).json()["items"][0]["last_result"]
    assert lr["error"] == ts.NO_ANSWER and lr["failed_entries"] == [COL]
    psus = await _psus(rt, dev["id"])
    assert all(x.enabled for x in psus.values()) and await known() == before
    # the device answers again: a normal result, no error
    await box.serve([1, 2])
    out = await ts.run(rt, dev["id"], TID)
    assert "error" not in out and out["missing"] == []
    lr = (await admin.get(URL.format(d=dev["id"]))).json()["items"][0]["last_result"]
    assert "error" not in lr and lr["added"] == 0 and lr["missing"] == 0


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


async def test_filtered_or_zero_rows_are_present_not_gone(
    rt: Any, admin: httpx.AsyncClient, filtered: Any, box: Box
) -> None:
    """Ops review: a row that is filtered out (oper down) or zero now is present on the device:
    never paused, and not re-created when it flips back; a `when` that turns false pauses
    nothing; only a row the walk no longer answers is gone."""
    await box.serve({1: (40, 1), 2: (40, 1)})
    dev = await _device(admin, box, "psu-filt", TID_F)
    r = await admin.put(f"{URL.format(d=dev['id'])}/{TID_F}", json={"enabled": True})
    assert r.status_code == 200, r.text
    first = await _psus(rt, dev["id"])
    assert set(first) == {"PSU 1", "PSU 2"}
    # PSU 2 oper down -> up -> down, PSU 1 value 0: nothing paused, nothing added
    for rows in ({1: (40, 1), 2: (40, 2)}, {1: (40, 1), 2: (40, 1)}, {1: (0, 1), 2: (40, 2)}):
        await box.serve(rows)
        out = await ts.run(rt, dev["id"], TID_F)
        assert (out["missing"], out["added"], out["back"]) == ([], [], []), (rows, out)
        now = await _psus(rt, dev["id"])
        assert {n: s.id for n, s in now.items()} == {n: s.id for n, s in first.items()}
        assert all(s.enabled for s in now.values())
    # the `when` turns false: the table is not evaluated, nothing paused
    await box.serve({1: (40, 1), 2: (40, 1)}, flag=2)
    out = await ts.run(rt, dev["id"], TID_F)
    assert out["missing"] == [] and out["failed_entries"] == [COL]
    assert all(s.enabled for s in (await _psus(rt, dev["id"])).values())
    # PSU 2 really gone (the walk no longer answers it): paused
    await box.serve({1: (40, 1)})
    out = await ts.run(rt, dev["id"], TID_F)
    assert [m["sensor_id"] for m in out["missing"]] == [first["PSU 2"].id]
    assert await _events(rt, dev["id"]) != []


def test_only_rows_the_walk_no_longer_answers_are_gone() -> None:
    """Pure: a sensor is gone only when its column was walked in full (`present`) and its row
    suffix is not in it. A row past `max` (walked, not selected) is not gone; a column cut at the
    row ceiling or failed (absent from `present`) calls nothing gone; the entry is keyed by its
    column, not by its position in the template."""
    from types import SimpleNamespace

    from netmon.templates.apply import TablePlan, TableRow

    row = TableRow(("snmp_custom", f"{COL}.1", None), "snmp_custom", "PSU 1",
                   {"oid": f"{COL}.1"}, {}, None, COL)  # fmt: skip

    def sensor(i: int) -> Any:
        return SimpleNamespace(type="snmp_custom", config={"oid": f"{COL}.{i}"},
                               origin=f"template:{TID}", state={}, enabled=True, id=i,
                               name=f"PSU {i}")  # fmt: skip

    cases = (
        ("partial", {COL: frozenset({"1", "9"})}, []),  # 9 past max: present, not selected
        ("partial", {}, []),  # cut at the ceiling: not read in full
        ("failed", {}, []),
        ("ok", {COL: frozenset({"1"})}, [9]),  # the walk no longer answers 9: gone
    )
    for state, present, missing in cases:
        plan = TablePlan([row], {COL: state}, present, [], [])
        d = ts.diff(plan, [sensor(9)], TID, set(), set(), 0)
        assert [s.id for s in d.missing] == missing, (state, present)
        assert [r.name for r in d.new] == ["PSU 1"]
    assert ts.row_of(f".{COL}.9", [COL, "1.3.6.1.4.1.99999.7"]) == (COL, "9")
    assert ts.row_of("1.3.6.1.2.1.1.3.0", [COL]) is None
