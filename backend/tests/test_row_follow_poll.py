"""[1.11 NET-259] A template table sensor finds its row by name when it is polled, with the
keep-in-sync OFF and no re-apply (netmon.services.row_follow): a UniFi-style VAP table against
snmpsim (tests/test_template_sync_rows.py). An SSID inserted in the middle shifts the rows
after it: the first poll that reads another row's label at its index stores no number, its table
is read again (at most every `template_row_follow_s`), and each sensor is re-pointed to its row
by the one shared rule (`template_sync.follow_rows`) and the apply's write path. An SSID deleted:
its sensor is paused as the sync pauses it (no number), the others follow. An SNMP failure or a
table cut at the row ceiling changes nothing; a missing or shared label keeps the index; the
setting at 0 is the 1.10 behaviour (another row's number)."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from sqlalchemy import select, text

from netmon.models import Sensor
from netmon.poller.scheduler import Scheduler
from netmon.services import row_follow
from netmon.templates import registry
from netmon.templates.library import validate_template
from tests.conftest import requires_db
from tests.test_template_sync_rows import (
    COL,
    ESSID,
    FOUR,
    RADIO,
    TEMPLATE,
    TID,
    Ap,
    Rows,
    _at,
    _device,
    _index,
)

FIVE: Rows = [FOUR[0], ("IoT", "ng", 3), *FOUR[1:]]  # a new SSID at index 2: the rest shift
NO_HOME_NA: Rows = [r for r in FIVE if r[:2] != ("Home", "na")]  # an SSID deleted
CLIENTS = {f"Clients {e} ({r})": n for e, r, n in FIVE}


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
    a = Ap("127.0.7.159")
    yield a
    a.stop()


@pytest.fixture
async def every(admin: httpx.AsyncClient) -> Any:
    """Set `template_row_follow_s` for a test; the default again afterwards."""

    async def put(n: int) -> None:
        r = await admin.put("/api/settings", json={"template_row_follow_s": n})
        assert r.status_code == 200, r.text

    yield put
    await put(120)
    r = await admin.put("/api/settings", json={"snmp_template_table_max_rows": 1000})
    assert r.status_code == 200, r.text


async def _sensors(rt: Any, device_id: int) -> dict[str, Sensor]:
    async with rt.sessionmaker() as s:
        rows = (
            await s.execute(
                select(Sensor).where(Sensor.device_id == device_id, Sensor.type == "snmp_custom")
            )
        ).scalars()
        return {x.name: x for x in rows}


async def _poll(rt: Any, *ids: int) -> None:
    sch = Scheduler(rt)
    for i in ids:
        sch._running.add(i)  # noqa: SLF001 - as the loop does before the task
        await asyncio.wait_for(sch._run_one(i), 20)  # noqa: SLF001
    await rt.row_follow.idle()


async def _poll_all(rt: Any, device_id: int) -> dict[str, tuple[str, float | None, str]]:
    """name -> (status, clients value, message) after one poll of every enabled sensor."""
    now = await _sensors(rt, device_id)
    await _poll(rt, *[s.id for s in now.values() if s.enabled])
    out = {}
    async with rt.sessionmaker() as s:
        for name, x in (await _sensors(rt, device_id)).items():
            v = (
                await s.execute(
                    text("SELECT last_value FROM sensor_channels WHERE sensor_id = :i"),
                    {"i": x.id},
                )
            ).scalar()
            out[name] = (x.status, v, x.status_message or "")
    return out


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


# ------------------------------------------------------------------ pure rules
def _guard(label: str = "Home (na)", suffix: str = "2") -> row_follow.RowGuard:
    return row_follow.RowGuard(TID, COL, suffix, label, (f"{ESSID}.{suffix}", f"{RADIO}.{suffix}"),
                               {"label_oid": ESSID, "label2_oid": RADIO})  # fmt: skip


def test_drifted_rules() -> None:
    g = _guard()
    v = {f"{COL}.2": (7, "Integer")}

    def at(essid: Any, radio: Any) -> dict[str, tuple[Any, str]]:
        return {**v, f"{ESSID}.2": (essid, "OctetString"), f"{RADIO}.2": (radio, "OctetString")}

    assert row_follow.drifted(g, at(b"Home", b"na")) is None  # its row
    assert row_follow.drifted(g, at(b"IoT", b"ng")) == "moved"  # another row's label
    assert row_follow.drifted(g, at(b"Home", b"ng")) == "moved"
    # no label at the index: today's behaviour (by index)
    none = {**v, f"{ESSID}.2": (None, "NoSuchInstance"), f"{RADIO}.2": (None, "NoSuchInstance")}
    assert row_follow.drifted(g, none) is None
    # the index answers neither value nor label: gone (the table is looked at)
    gone = {k: (None, "NoSuchInstance") for k in (f"{COL}.2", f"{ESSID}.2", f"{RADIO}.2")}
    assert row_follow.drifted(g, gone) == "gone"
    # a label made unique by an apply (" #n", " · unit") or one column shorter / longer: its row
    assert row_follow.drifted(_guard("Home (na) #2"), at(b"Home", b"na")) is None
    assert row_follow.drifted(_guard("Home"), at(b"Home", b"na")) is None


def test_guard_for() -> None:
    reg = registry.current()
    reg.by_id[TID] = validate_template(TEMPLATE, TID)
    try:

        def s(**kw: Any) -> Any:
            base = {"type": "snmp_custom", "origin": f"template:{TID}",
                    "config": {"oid": f"{COL}.3", "label": "Guest (ng)"}}  # fmt: skip
            return SimpleNamespace(**{**base, **kw})

        g = row_follow.guard_for(s())
        assert g is not None and (g.column, g.suffix, g.label) == (COL, "3", "Guest (ng)")
        assert g.label_oids == (f"{ESSID}.3", f"{RADIO}.3")
        # no stored label, the index as label, a manual sensor, another type: no guard
        assert row_follow.guard_for(s(config={"oid": f"{COL}.3", "label": ""})) is None
        assert row_follow.guard_for(s(config={"oid": f"{COL}.3", "label": "3"})) is None
        assert row_follow.guard_for(s(origin="manual")) is None
        assert row_follow.guard_for(s(type="snmp_walk_count")) is None
        assert row_follow.guard_for(s(config={"oid": "1.3.6.1.2.1.1.3.0", "label": "x"})) is None
    finally:
        reg.by_id.pop(TID, None)


# ------------------------------------------------------------------ against snmpsim
@requires_db
async def test_ssid_inserted_and_deleted_with_sync_off(
    rt: Any, admin: httpx.AsyncClient, template: Any, ap: Ap, every: Any
) -> None:
    await rt.features.apply({"audit": True})
    await every(1)  # the re-walk interval of this test
    await ap.serve(FOUR)
    dev = await _device(admin, ap, "qa-ap-poll")  # applied once; keep-in-sync stays OFF
    did = dev["id"]
    first = await _poll_all(rt, did)
    assert {n: v for n, (_st, v, _m) in first.items()} == {
        "Clients Home (ng)": 5, "Clients Home (na)": 7, "Clients Guest (ng)": 1,
        "Clients Guest (na)": 2,
    }  # fmt: skip
    ids = {n: s.id for n, s in (await _sensors(rt, did)).items()}

    # an SSID inserted at index 2: "Home (na)" reads IoT's row at its index -> no number
    await ap.serve(FIVE)
    await _poll(rt, ids["Clients Home (na)"])
    now = await _sensors(rt, did)
    # its row was found by name at once (one walk): every sensor of the table is at its row
    assert {n: _index(s) for n, s in now.items()} == _at(FOUR) | {
        "Clients Home (na)": "3", "Clients Guest (ng)": "4", "Clients Guest (na)": "5",
    }  # fmt: skip
    assert {n: s.id for n, s in now.items()} == ids  # the same sensors, no new one (sync off)
    ev = await _events(rt, did)
    assert len(ev) == 1 and "found by name when polled: 3 followed their renumbered row" in ev[0]
    async with rt.sessionmaker() as s:
        changes = (
            await s.execute(
                text(
                    "SELECT changes FROM audit_log WHERE action = 'device.template_sync' AND "
                    "entity_id = :d ORDER BY id DESC LIMIT 1"
                ),
                {"d": did},
            )
        ).scalar_one()
    assert changes["found_when_polled"] == [None, True] and len(changes["repointed"][1]) == 3
    after = await _poll_all(rt, did)
    assert {n: v for n, (_st, v, _m) in after.items()} == {
        n: CLIENTS[n] for n in after
    }  # every sensor shows its own SSID's number

    # an SSID deleted ("Home (na)"): its sensor is paused, no number; the others follow
    await asyncio.sleep(1.05)  # the re-walk interval
    await ap.serve(NO_HOME_NA)
    gone = await _poll_all(rt, did)
    now = await _sensors(rt, did)
    home_na = now["Clients Home (na)"]
    assert not home_na.enabled and home_na.status == "paused"
    assert home_na.status_message == "No longer present on the device"
    assert gone["Clients Home (na)"][1] is None
    assert {n: _index(s) for n, s in now.items() if s.enabled} == {
        "Clients Home (ng)": "1", "Clients Guest (ng)": "3", "Clients Guest (na)": "4",
    }  # fmt: skip
    final = await _poll_all(rt, did)
    assert {n: v for n, (_st, v, _m) in final.items() if n != "Clients Home (na)"} == {
        "Clients Home (ng)": 5, "Clients Guest (ng)": 1, "Clients Guest (na)": 2,
    }  # fmt: skip
    assert "1 no longer present (paused)" in (await _events(rt, did))[-1]


@requires_db
async def test_failure_partial_walk_and_off_change_nothing(
    rt: Any, admin: httpx.AsyncClient, template: Any, ap: Ap, every: Any
) -> None:
    await every(1)
    await ap.serve(FOUR)
    dev = await _device(admin, ap, "qa-ap-poll-fail")
    did = dev["id"]
    ids = {n: s.id for n, s in (await _sensors(rt, did)).items()}
    oids = {n: s.config["oid"] for n, s in (await _sensors(rt, did)).items()}

    # the table cut at the row ceiling (2 of 5 rows read): nothing is decided
    r = await admin.put("/api/settings", json={"snmp_template_table_max_rows": 2})
    assert r.status_code == 200, r.text
    await ap.serve(FIVE)
    await _poll(rt, ids["Clients Home (na)"])
    now = await _sensors(rt, did)
    assert {n: s.config["oid"] for n, s in now.items()} == oids
    assert now["Clients Home (na)"].status == "unknown"  # no number of IoT's row
    assert "another row at index 2" in str(now["Clients Home (na)"].status_message)
    r = await admin.put("/api/settings", json={"snmp_template_table_max_rows": 1000})
    assert r.status_code == 200, r.text

    # no answer at all: the poll fails as today, nothing is re-pointed or paused
    ap.stop()
    ap.agent = None
    await asyncio.sleep(1.05)
    await _poll(rt, ids["Clients Home (na)"])
    now = await _sensors(rt, did)
    assert {n: s.config["oid"] for n, s in now.items()} == oids
    assert all(s.enabled for s in now.values())
    assert now["Clients Home (na)"].status == "down"

    # off (0): the 1.10 behaviour, the stored index is read (IoT's number)
    await every(0)
    await ap.serve(FIVE)
    out = await _poll_all(rt, did)
    assert out["Clients Home (na)"][1] == 3  # IoT's 3 clients: what NET-259 fixes
    assert {n: s.config["oid"] for n, s in (await _sensors(rt, did)).items()} == oids


@requires_db
async def test_shared_label_keeps_index(
    rt: Any, admin: httpx.AsyncClient, template: Any, ap: Ap, every: Any
) -> None:
    """Two rows with the same SSID and radio ("Home #1", "Home #2" made unique by the apply):
    a shift reads "Home (ng)" at the index of either, its row by index as before."""
    await every(1)
    rows: Rows = [("Home", "ng", 1), ("Home", "ng", 2), ("Guest", "na", 3)]
    await ap.serve(rows)
    dev = await _device(admin, ap, "qa-ap-poll-shared")
    did = dev["id"]
    oids = {n: s.config["oid"] for n, s in (await _sensors(rt, did)).items()}
    await ap.serve([("Home", "ng", 2), ("Home", "ng", 1), ("Guest", "na", 3)])
    out = await _poll_all(rt, did)
    assert {n: s.config["oid"] for n, s in (await _sensors(rt, did)).items()} == oids
    assert sorted(v for _st, v, _m in out.values()) == [1, 2, 3]


@requires_db
async def test_poll_of_a_repointed_sensor_in_flight_is_not_stored(
    rt: Any, admin: httpx.AsyncClient, template: Any, ap: Ap, every: Any
) -> None:
    """The narrow race: a check read the old index, its sensor was re-pointed meanwhile -> the
    value (another row's) and its counter baseline are not stored."""
    from netmon.models import Device
    from netmon.poller.processor import execute_check, persist
    from netmon.services.sensors import build_context

    await every(1)
    await ap.serve(FOUR)
    dev = await _device(admin, ap, "qa-ap-poll-race")
    sid = (await _sensors(rt, dev["id"]))["Clients Home (na)"].id
    async with rt.sessionmaker() as s:
        sensor = await s.get(Sensor, sid)
        ctx = await build_context(s, sensor, await s.get(Device, sensor.device_id))
    assert ctx.row_guard is not None
    raw, ms, at = await execute_check(ctx)
    assert raw.ok and raw.polled_oid == f"{COL}.2"
    async with rt.sessionmaker() as s:  # re-pointed while the check was in flight
        await s.execute(
            text("UPDATE sensors SET config = jsonb_set(config, '{oid}', to_jsonb(CAST(:o AS "
                 "text))) WHERE id = :i"),
            {"o": f"{COL}.3", "i": sid},
        )  # fmt: skip
        await s.commit()
    assert await persist(rt, sid, raw, ms, datetime.now(UTC)) is None
    async with rt.sessionmaker() as s:
        row = await s.get(Sensor, sid)
        assert row is not None and row.last_check_at is None and at is not None
