"""[1.10.0] Keep-in-sync identifies a table row by its label (SSID + radio), not by its SNMP
index: a UniFi-style VAP table (one row per SSID per radio band) against snmpsim. A row inserted
or removed in the middle renumbers the rows after it; their sensors follow their row (the sensor
is re-pointed in our database, the device is only read), a new row is added once, a removed row
is paused, and one event names the re-pointed sensors. A label shared by several rows, or no
label at all, keeps the index behaviour; a label that turns empty pauses nothing. `known` /
`ignored` keys of an earlier version (index keys) are mapped to label keys at the first sync."""

from __future__ import annotations

import asyncio
import json
import socket
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from sqlalchemy import select, text

from netmon.models import Sensor
from netmon.services import template_sync as ts
from netmon.templates import registry
from netmon.templates.apply import TablePlan, TableRow
from netmon.templates.library import validate_template
from tests.conftest import make_device, requires_db
from tests.snmpsim_agents import start_agent, system

TID = "qa_vap_sync"
VAP = "1.3.6.1.4.1.41112.1.6.1.2.1"
COL = f"{VAP}.8"  # unifiVapNumStations
ESSID = f"{VAP}.6"
RADIO = f"{VAP}.9"
TEMPLATE = {
    "schema": 1,
    "id": TID,
    "name": {"en": "QA UniFi VAPs", "he": "QA UniFi VAPs"},
    "priority": 10,
    "match": [{"requires_snmp": True, "sys_object_id_prefixes": ["1.3.6.1.4.1.41112"]}],
    "entries": [
        {"kind": "sensor", "type": "snmp_system", "name": {"en": "System", "he": "מערכת"}},
        {
            "kind": "snmp_table",
            "walk_oid": COL,
            "label_oid": ESSID,
            "label2_oid": RADIO,
            "name": {"en": "Clients {label}", "he": "לקוחות {label}"},
            "config": {"value_type": "gauge", "unit": "clients"},
            "max": 16,
            "confidence": "low",
        },
    ],
}
URL = "/api/devices/{d}/template-sync"
Rows = list[tuple[str, str, int]]  # (essid, radio, clients) in index order 1, 2, ...


def _port(ip: str) -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind((ip, 0))
    p = s.getsockname()[1]
    s.close()
    return p


def _records(rows: Rows) -> list[Any]:
    out = system("QA AP", "1.3.6.1.4.1.41112.1.6", "qa-ap")
    for i, (essid, radio, n) in enumerate(rows, start=1):
        out += [(f"{COL}.{i}", 2, str(n)), (f"{ESSID}.{i}", 4, essid), (f"{RADIO}.{i}", 4, radio)]
    return out


class Ap:
    """One snmpsim agent at a fixed ip:port whose VAP rows can change between syncs."""

    def __init__(self, ip: str) -> None:
        self.ip, self.port, self.agent = ip, _port(ip), None

    async def serve(self, rows: Rows) -> None:
        if self.agent is not None:
            await asyncio.to_thread(self.agent.stop)
        self.agent = await asyncio.to_thread(
            start_agent, self.ip, self.port, {"public": _records(rows)}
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
def ap() -> Iterator[Ap]:
    a = Ap("127.0.7.141")
    yield a
    a.stop()


async def _device(admin: httpx.AsyncClient, ap: Ap, name: str) -> dict[str, Any]:
    creds = {"port": ap.port, "timeout_s": 1, "retries": 0}
    dev = await make_device(admin, name=name, host=ap.ip, snmp_credentials=creds)
    r = await admin.post(f"/api/devices/{dev['id']}/apply-template", json={"template_id": TID})
    assert r.status_code == 200, r.text
    return dev


async def _vaps(rt: Any, device_id: int) -> dict[str, Sensor]:
    """name -> sensor; a duplicate name fails the test (the bug this fixes)."""
    async with rt.sessionmaker() as s:
        rows = list(
            (
                await s.execute(
                    select(Sensor).where(
                        Sensor.device_id == device_id, Sensor.type == "snmp_custom"
                    )
                )
            ).scalars()
        )
    names = [x.name for x in rows]
    assert len(names) == len(set(names)), names
    return {x.name: x for x in rows}


def _index(s: Sensor) -> str:
    return str(s.config["oid"])[len(COL) + 1 :]


def _at(rows: Rows) -> dict[str, str]:
    """sensor name -> the index its row has on the device."""
    return {f"Clients {e} ({r})": str(i) for i, (e, r, _n) in enumerate(rows, start=1)}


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
            )
        ]


async def _sync_row(rt: Any, device_id: int) -> tuple[list[Any], list[Any]]:
    async with rt.sessionmaker() as s:
        r = (
            await s.execute(
                text("SELECT known, ignored FROM device_template_sync WHERE device_id = :d"),
                {"d": device_id},
            )
        ).one()
    return list(r[0]), list(r[1])


FOUR: Rows = [("Home", "ng", 5), ("Home", "na", 7), ("Guest", "ng", 1), ("Guest", "na", 2)]


@requires_db
async def test_row_inserted_in_the_middle_sensors_follow_their_ssid(
    rt: Any, admin: httpx.AsyncClient, template: Any, ap: Ap
) -> None:
    """Owner home test 19/20 against a UniFi simulator: a new SSID row in the middle shifts the
    indexes after it. Each sensor keeps its SSID + band, the new SSID is added once (no
    duplicate)."""
    await ap.serve(FOUR)
    dev = await _device(admin, ap, "qa-ap-ins")
    before = await _vaps(rt, dev["id"])
    assert {n: _index(s) for n, s in before.items()} == _at(FOUR)
    r = await admin.put(f"{URL.format(d=dev['id'])}/{TID}", json={"enabled": True})
    assert r.status_code == 200, r.text
    assert r.json()["result"]["added"] == [] and r.json()["result"]["repointed"] == []
    five: Rows = [FOUR[0], ("IoT", "ng", 3), *FOUR[1:]]
    await ap.serve(five)
    # the preview says so and writes nothing; the new row's key is its label key
    pv = (await admin.post(f"{URL.format(d=dev['id'])}/{TID}/preview")).json()
    assert [(n["name"], n["key"]) for n in pv["new"]] == [
        ("Clients IoT (ng)", ["row", COL, None, "IoT (ng)"])
    ]
    assert sorted(m["name"] for m in pv["repointed"]) == [
        "Clients Guest (na)", "Clients Guest (ng)", "Clients Home (na)"
    ]  # fmt: skip
    assert pv["missing"] == [] and pv["back"] == []
    assert {n: _index(s) for n, s in (await _vaps(rt, dev["id"])).items()} == _at(FOUR)
    out = await ts.run(rt, dev["id"], TID)
    assert [a["name"] for a in out["added"]] == ["Clients IoT (ng)"]
    assert out["missing"] == [] and out["back"] == []
    moved = {m["name"]: (m["from_oid"], m["to_oid"]) for m in out["repointed"]}
    assert moved == {
        "Clients Home (na)": (f"{COL}.2", f"{COL}.3"),
        "Clients Guest (ng)": (f"{COL}.3", f"{COL}.4"),
        "Clients Guest (na)": (f"{COL}.4", f"{COL}.5"),
    }
    after = await _vaps(rt, dev["id"])
    assert {n: _index(s) for n, s in after.items()} == _at(five)
    for name, s in before.items():  # the same sensors (history kept), enabled, label unchanged
        assert after[name].id == s.id and after[name].enabled
        assert after[name].config["label"] == s.config["label"]
    ev = await _events(rt, dev["id"])
    assert len(ev) == 1, ev
    assert "1 added" in ev[0] and "3 followed their renumbered row" in ev[0], ev[0]
    assert "Clients Guest (na)" in ev[0]
    # the next sync is quiet
    out = await ts.run(rt, dev["id"], TID)
    assert (out["added"], out["missing"], out["back"], out["repointed"]) == ([], [], [], [])
    assert len(await _events(rt, dev["id"])) == 1
    # a re-apply of the template sees every row as existing (same identities)
    r = await admin.post(f"/api/devices/{dev['id']}/apply-template", json={"template_id": TID})
    assert r.status_code == 200 and r.json()["created"] == [], r.text


@requires_db
async def test_row_removed_from_the_middle_and_back(
    rt: Any, admin: httpx.AsyncClient, template: Any, ap: Ap
) -> None:
    await ap.serve(FOUR)
    dev = await _device(admin, ap, "qa-ap-rm")
    await admin.put(f"{URL.format(d=dev['id'])}/{TID}", json={"enabled": True})
    before = await _vaps(rt, dev["id"])
    three: Rows = [FOUR[0], *FOUR[2:]]  # "Home (na)" removed: the Guest rows move up
    await ap.serve(three)
    out = await ts.run(rt, dev["id"], TID)
    assert [m["sensor_id"] for m in out["missing"]] == [before["Clients Home (na)"].id]
    assert out["added"] == [] and out["back"] == []
    assert sorted(m["name"] for m in out["repointed"]) == [
        "Clients Guest (na)", "Clients Guest (ng)"
    ]  # fmt: skip
    now = await _vaps(rt, dev["id"])
    assert _index(now["Clients Guest (ng)"]) == "2" and _index(now["Clients Guest (na)"]) == "3"
    gone = now["Clients Home (na)"]
    assert gone.enabled is False and gone.status_message == ts.MISSING_MESSAGE
    assert now["Clients Guest (ng)"].enabled and now["Clients Guest (na)"].enabled
    ev = await _events(rt, dev["id"])
    assert len(ev) == 1 and "1 no longer present" in ev[0] and "2 followed" in ev[0], ev
    # still gone at the next sync: its old index (now "Guest (ng)") does not resume it
    out = await ts.run(rt, dev["id"], TID)
    assert (out["added"], out["missing"], out["back"], out["repointed"]) == ([], [], [], [])
    # it comes back at the end: resumed and re-pointed to its new index, no new sensor
    back: Rows = [*three, ("Home", "na", 4)]
    await ap.serve(back)
    out = await ts.run(rt, dev["id"], TID)
    assert [b["sensor_id"] for b in out["back"]] == [gone.id] and out["added"] == []
    assert [(m["sensor_id"], m["to_oid"]) for m in out["repointed"]] == [(gone.id, f"{COL}.4")]
    now = await _vaps(rt, dev["id"])
    assert {n: _index(s) for n, s in now.items()} == _at(back)
    assert all(s.enabled for s in now.values())


@requires_db
async def test_shared_label_keeps_index_behaviour_unique_ones_follow(
    rt: Any, admin: httpx.AsyncClient, template: Any, ap: Ap
) -> None:
    """Two rows with the same SSID and no radio column value: their label is ambiguous, so they
    keep the index behaviour (never re-pointed); a row with a unique label still follows."""
    rows: Rows = [("Home", "", 1), ("Home", "", 2), ("Guest", "na", 3)]
    await ap.serve(rows)
    dev = await _device(admin, ap, "qa-ap-dup")
    before = await _vaps(rt, dev["id"])
    assert set(before) == {"Clients Home #1", "Clients Home #2", "Clients Guest (na)"}
    await admin.put(f"{URL.format(d=dev['id'])}/{TID}", json={"enabled": True})
    await ap.serve([("Office", "na", 9), *rows])
    out = await ts.run(rt, dev["id"], TID)
    assert [(m["name"], m["to_oid"]) for m in out["repointed"]] == [
        ("Clients Guest (na)", f"{COL}.4")
    ]
    assert out["missing"] == []
    # the shared label: by index, as before the fix (the row at the free index 3 is new)
    assert [a["name"] for a in out["added"]] == ["Clients Home #2"]
    async with rt.sessionmaker() as ses:
        oids = {x.id: x.config.get("oid") for x in (await ses.execute(select(Sensor))).scalars()}
    assert _index(before["Clients Home #1"]) == "1" and _index(before["Clients Home #2"]) == "2"
    for name in ("Clients Home #1", "Clients Home #2"):
        assert oids[before[name].id] == before[name].config["oid"]


@requires_db
async def test_labels_missing_pause_nothing_and_index_rows_still_sync(
    rt: Any, admin: httpx.AsyncClient, template: Any, ap: Ap
) -> None:
    """The label column answers empty for every row (or the rows never had labels): no row is
    called gone by its label, nothing is re-pointed; rows without labels are keyed by index."""
    await ap.serve(FOUR)
    dev = await _device(admin, ap, "qa-ap-nolabel")
    await admin.put(f"{URL.format(d=dev['id'])}/{TID}", json={"enabled": True})
    before = await _vaps(rt, dev["id"])
    await ap.serve([("", "", n) for _e, _r, n in FOUR])
    out = await ts.run(rt, dev["id"], TID)
    assert (out["added"], out["missing"], out["back"], out["repointed"]) == ([], [], [], [])
    now = await _vaps(rt, dev["id"])
    assert {n: s.id for n, s in now.items()} == {n: s.id for n, s in before.items()}
    assert all(s.enabled for s in now.values())
    # a fifth row without a label is new by its index
    await ap.serve([*(("", "", n) for _e, _r, n in FOUR), ("", "", 8)])
    pv = (await admin.post(f"{URL.format(d=dev['id'])}/{TID}/preview")).json()
    assert [n["key"] for n in pv["new"]] == [["snmp_custom", f"{COL}.5", None]]


@requires_db
async def test_upgrade_maps_index_keys_once_without_changes(
    rt: Any, admin: httpx.AsyncClient, template: Any, ap: Ap
) -> None:
    """`known` / `ignored` written by an earlier version hold index keys: the first sync maps them
    to label keys (nothing added, paused or re-pointed), an ignored row stays ignored when its
    index changes later, and a deleted sensor's row is never re-added."""
    await ap.serve(FOUR)
    dev = await _device(admin, ap, "qa-ap-upg")
    await ap.serve([*FOUR, ("Lab", "na", 1)])
    await admin.put(f"{URL.format(d=dev['id'])}/{TID}", json={"enabled": True,
                    "ignored": [["row", COL, None, "Lab (na)"]]})  # fmt: skip
    vaps = await _vaps(rt, dev["id"])
    assert "Clients Lab (na)" not in vaps
    r = await admin.delete(f"/api/sensors/{vaps['Clients Guest (ng)'].id}")
    assert r.status_code == 204, r.text
    # as an earlier version stored them: index keys, no mark
    old_known = [["snmp_custom", f"{COL}.{i}", None] for i in range(1, 6)]
    old_ignored = [["snmp_custom", f"{COL}.5", None]]
    async with rt.sessionmaker() as s:
        await s.execute(
            text(
                "UPDATE device_template_sync SET known = CAST(:k AS jsonb), "
                "ignored = CAST(:i AS jsonb) WHERE device_id = :d"
            ),
            {"k": json.dumps(old_known), "i": json.dumps(old_ignored), "d": dev["id"]},  # fmt: skip
        )
        await s.commit()
    pv = (await admin.post(f"{URL.format(d=dev['id'])}/{TID}/preview")).json()
    assert (pv["new"], pv["missing"], pv["repointed"]) == ([], [], [])
    out = await ts.run(rt, dev["id"], TID)
    assert (out["added"], out["missing"], out["back"], out["repointed"]) == ([], [], [], [])
    assert await _events(rt, dev["id"]) == []
    known, ignored = await _sync_row(rt, dev["id"])
    assert known[0] == list(ts.KEYS_MARK)
    assert sorted(k[3] for k in known[1:]) == [
        "Guest (na)", "Guest (ng)", "Home (na)", "Home (ng)", "Lab (na)"
    ]  # fmt: skip
    assert ignored == [["row", COL, None, "Lab (na)"]]
    # a row inserted at the top: every index shifts; the ignored and the deleted rows stay out
    shifted: Rows = [("Cam", "ng", 2), *FOUR, ("Lab", "na", 1)]
    await ap.serve(shifted)
    out = await ts.run(rt, dev["id"], TID)
    assert [a["name"] for a in out["added"]] == ["Clients Cam (ng)"]
    assert out["missing"] == []
    now = await _vaps(rt, dev["id"])
    assert set(now) == {"Clients Home (ng)", "Clients Home (na)", "Clients Guest (na)",
                        "Clients Cam (ng)"}  # fmt: skip
    at = _at(shifted)
    assert {n: _index(s) for n, s in now.items()} == {n: at[n] for n in now}


def _plan(rows: dict[str, str], present: set[str] | None = None) -> TablePlan:
    """suffix -> label (unique labels; "" = none)."""
    trows = []
    names: dict[str, str | None] = {}
    for suf, lab in rows.items():
        key = ("snmp_custom", f"{COL}.{suf}", None)
        rk = ("row", COL, None, lab) if lab else key
        cfg = {"oid": f"{COL}.{suf}", "label": lab or suf}
        trows.append(TableRow(key, "snmp_custom", f"Clients {lab or suf}", cfg, {}, None, COL, rk))
        if lab:
            names[lab] = None if lab in names else suf
    plan = TablePlan(trows, {COL: "ok"}, {COL: frozenset(present or set(rows))}, [], [])
    plan.names = {COL: names}
    plan.texts = {COL: dict(rows)}
    plan.labels_any = {COL: frozenset(x for x in rows.values() if x)}
    return plan


def _sensor(i: int, suf: str, label: str, origin: str = f"template:{TID}") -> Any:
    cfg = {"oid": f"{COL}.{suf}", "label": label}
    return SimpleNamespace(type="snmp_custom", config=cfg, origin=origin, state={}, enabled=True,
                           id=i, name=f"Clients {label}")  # fmt: skip


def test_swap_and_blocked_repoint_pure() -> None:
    """Pure: two rows that swap indexes are both re-pointed; a re-point onto an index another
    (non-template) sensor keeps is not done (old behaviour, nothing new added there either)."""
    plan = _plan({"1": "B", "2": "A"})
    d = ts.diff(plan, [_sensor(1, "1", "A"), _sensor(2, "2", "B")], TID, set(), set(), 0)
    assert sorted((s.id, oid) for s, oid, _ in d.moves) == [(1, f"{COL}.2"), (2, f"{COL}.1")]
    assert d.new == [] and d.missing == []
    plan = _plan({"1": "X", "2": "A"})
    manual = _sensor(9, "2", "A", origin="manual")
    d = ts.diff(plan, [_sensor(1, "1", "A"), manual], TID, set(), set(), 0)
    assert d.moves == [] and d.new == [] and d.missing == []
    # a label known before and absent now, with another row's label at its index: gone
    plan = _plan({"1": "X"})
    known = {("row", COL, None, "A")}
    d = ts.diff(plan, [_sensor(1, "1", "A")], TID, known, set(), 0)
    assert [s.id for s in d.missing] == [1] and [r.name for r in d.new] == ["Clients X"]
    # [1.10 fix] ... also when it was never a known row's: its own unique label is no row's now
    d = ts.diff(plan, [_sensor(1, "1", "A")], TID, set(), set(), 0)
    assert [s.id for s in d.missing] == [1] and [r.name for r in d.new] == ["Clients X"]
    # ... not when the walk did not read the labels in full (no `labels_any`): by index, as before
    plan.labels_any = {}
    d = ts.diff(plan, [_sensor(1, "1", "A")], TID, set(), set(), 0)
    assert d.missing == [] and d.new == []
    assert ts.upgrade_keys(plan, {("snmp_custom", f"{COL}.1", None), ("x",)}) == {
        ("row", COL, None, "X"), ("x",)
    }  # fmt: skip


def test_gone_by_its_own_label_pure() -> None:
    """[1.10 fix] A row deleted in the middle (the reported case, sync turned on after it): the
    sensor whose own unique label no row has now is gone (paused), so the others move onto its
    index; not gone when its label is another language's form of a row's label, a label made
    unique from a row's (" #n", " · unit"), a label two of the template's sensors store, or when
    it is a row's label at all. A sensor paused by the sync whose re-point is blocked is not
    resumed on another row's index."""
    plan = _plan({"1": "Family", "2": "IoT"})  # Guest (2) deleted, IoT moved 3 -> 2
    sensors = [_sensor(1, "1", "Family"), _sensor(2, "2", "Guest"), _sensor(3, "3", "IoT")]
    d = ts.diff(plan, sensors, TID, set(), set(), 0)
    assert [s.id for s in d.missing] == [2] and d.stuck == [] and d.new == []
    assert [(s.id, oid) for s, oid, _ in d.moves] == [(3, f"{COL}.2")]
    f = ts.follow_rows(plan, sensors, sensors)
    assert (f.gone, f.named, f.stuck) == ({2}, {1, 3}, set())
    # the same plan without labels_any (a walk not read in full): old behaviour, IoT stuck
    plan.labels_any = {}
    f = ts.follow_rows(plan, sensors, sensors)
    assert (f.gone, f.stuck) == (set(), {3})
    # its label in the other language (label_format), or made unique from a row's: not gone
    plan = _plan({"1": "Unit 1", "2": "Unit 2"})
    plan.labels_any = {COL: frozenset({"Unit 1", "Unit 2", "יחידה 1", "יחידה 2"})}
    for label in ("יחידה 1", "Unit 1 #2", "Unit 1 · Unit 2"):
        f = ts.follow_rows(plan, [_sensor(1, "1", label)], [_sensor(1, "1", label)])
        assert f.gone == set(), label
    assert ts.gone_by_label("Unit 3", plan.labels_any[COL])
    # the label at its own index is a longer / shorter form of its label (a label column added
    # to the template since): its row, by index
    plan = _plan({"1": "Guest (ng)", "2": "Home (ng)"})
    for label in ("Guest", "Guest (ng) 5 GHz"):
        f = ts.follow_rows(plan, [_sensor(1, "1", label)], [_sensor(1, "1", label)])
        assert f.gone == set(), label
    # two of the template's sensors store the label: not unique, by index
    two = [_sensor(1, "1", "Old"), _sensor(2, "2", "Old")]
    assert ts.follow_rows(plan, two, two).gone == set()
    # paused by the sync, its row back at an index another sensor keeps: not resumed there
    plan = _plan({"1": "X", "2": "A"})
    paused = _sensor(1, "1", "A")
    paused.state = {ts.MISSING_FLAG: "t"}
    paused.enabled = False
    manual = _sensor(9, "2", "A", origin="manual")
    d = ts.diff(plan, [paused, manual], TID, set(), set(), 0)
    assert [s.id for s in d.stuck] == [1] and d.back == [] and d.moves == []


@requires_db
async def test_plan_labels_any_only_when_labels_tell(
    rt: Any, admin: httpx.AsyncClient, template: Any, ap: Ap
) -> None:
    """[1.10 fix] `TablePlan.labels_any`: every row's plain label (both languages) of a table read
    in full; none for an entry with `rename_from` (its sensors' labels may come from another
    column) or a table cut at the row ceiling."""
    from netmon.templates.apply import plan_table_rows

    await ap.serve(FOUR)
    dev = await _device(admin, ap, "qa-ap-plan")
    plan = await plan_table_rows(rt, dev["id"], template)
    assert plan.labels_any == {COL: frozenset(f"{e} ({r})" for e, r, _n in FOUR)}
    renamed = json.loads(json.dumps(TEMPLATE))
    renamed["entries"][1]["rename_from"] = {"name": {"en": "VAP {label}", "he": "VAP {label}"},
                                            "label_oid": RADIO}  # fmt: skip
    plan = await plan_table_rows(rt, dev["id"], validate_template(renamed, TID))
    assert plan.labels_any == {} and plan.names[COL]
    r = await admin.put("/api/settings", json={"snmp_template_table_max_rows": 2})
    assert r.status_code == 200, r.text
    plan = await plan_table_rows(rt, dev["id"], template)
    assert plan.labels_any == {} and plan.present == {}
