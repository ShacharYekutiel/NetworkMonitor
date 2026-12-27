"""[1.10.0 row identity in 1.11 stage C] The keep-in-sync's record is the pair's `snmp_table`
rule and its objects; the 1.10 row identity (a row keyed by its unique label, a renumbered row's
sensor re-pointed, `["#row-keys", 1]`) holds there too:

- the objects carry the row keys (label keys), the 1.10 row carries the same keys and the mark
  (dual-write, as release-1.10 writes it); the mark is never an object;
- objects of index keys of an earlier version (0050 / 0052 copied them from a 1.10.0 row) are
  renamed in place at the first sync, keeping first seen, sensor, gone since and the choice;
- a re-pointed sensor keeps its link with the item key of its new oid (a swap of two rows meets
  the unique key nowhere; a paused sensor holding the new oid's key gets a key of its own);
- `keep_days`: a renumbered row is present (never removed); a row gone by its label is removed
  past N days, by its label key, from the objects and from the 1.10 `known`."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import select, text

from netmon.links import keys
from netmon.links.discovery import retention, store
from netmon.models import Sensor
from netmon.models.links import DiscoveredObject
from netmon.services import template_sync as ts
from tests import test_template_sync_rows as _rows
from tests.conftest import requires_db
from tests.test_template_sync_rows import COL, FOUR, TID, URL, Rows, _at, _device, _index, _vaps

pytestmark = requires_db

template, ap = _rows.template, _rows.ap


@pytest.fixture
async def no_background_sync(rt: Any) -> Any:
    """The runtime's sync loop paused (the clock below is in the past: every pair is due)."""
    await rt.template_sync.stop()
    yield
    await rt.template_sync.start({})


@pytest.fixture
def clock(no_background_sync: None, monkeypatch: pytest.MonkeyPatch) -> Iterator[list[datetime]]:
    t = [datetime(2026, 12, 1, 12, 0, tzinfo=UTC)]
    monkeypatch.setattr(retention, "now", lambda: t[0])
    yield t


def lk(label: str) -> list[Any]:
    return ["row", COL, None, label]


def ik(i: int) -> list[Any]:
    return ["snmp_custom", f"{COL}.{i}", None]


async def _rule_id(rt: Any, device_id: int) -> int:
    async with rt.sessionmaker() as s:
        rule = await store.sync_rule(s, device_id, TID)
        assert rule is not None
        return int(rule.id)


async def _objects(rt: Any, rule_id: int) -> dict[str, DiscoveredObject]:
    async with rt.sessionmaker() as s:
        rows = await s.execute(select(DiscoveredObject).where(DiscoveredObject.rule_id == rule_id))
        return {o.key: o for o in rows.scalars()}


async def _row(rt: Any, device_id: int) -> tuple[list[Any], list[Any]]:
    return await _rows._sync_row(rt, device_id)  # noqa: SLF001


async def test_objects_follow_row_keys_and_renumbered_rows(
    rt: Any, admin: httpx.AsyncClient, template: Any, ap: _rows.Ap, clock: list[datetime]
) -> None:
    await ap.serve(FOUR)
    dev = await _device(admin, ap, "qa-ap-rule")
    r = await admin.put(f"{URL.format(d=dev['id'])}/{TID}", json={"enabled": True})
    assert r.status_code == 200, r.text
    rid = await _rule_id(rt, dev["id"])
    labels = ["Guest (na)", "Guest (ng)", "Home (na)", "Home (ng)"]
    objs = await _objects(rt, rid)
    assert sorted(objs) == sorted(store.key_text(lk(x)) for x in labels)
    assert all(o.attributes.get("known") and o.present and o.sensor_id for o in objs.values())
    known, ignored = await _row(rt, dev["id"])
    assert known == [list(ts.KEYS_MARK)] + sorted((lk(x) for x in labels), key=lambda k: repr(
        tuple(k)))  # fmt: skip
    assert ignored == []
    # a swap of two rows and a row inserted: every sensor follows, keeping its link
    before = await _vaps(rt, dev["id"])
    swapped: Rows = [FOUR[1], FOUR[0], ("IoT", "ng", 3), *FOUR[2:]]
    await ap.serve(swapped)
    out = await ts.run(rt, dev["id"], TID)
    assert [a["name"] for a in out["added"]] == ["Clients IoT (ng)"]
    assert out["missing"] == [] and len(out["repointed"]) == 4
    now = await _vaps(rt, dev["id"])
    assert {n: _index(s) for n, s in now.items()} == _at(swapped)
    for name, s in now.items():
        assert s.link_id is not None and s.item_key == keys.schema1_item_key(s.type, s.config)
        if name in before:
            assert s.id == before[name].id and s.link_id == before[name].link_id
    objs = await _objects(rt, rid)
    assert sorted(objs) == sorted(store.key_text(lk(x)) for x in [*labels, "IoT (ng)"])
    by_label = {o.key: o for o in objs.values()}
    for name, s in now.items():
        o = by_label[store.key_text(lk(name.removeprefix("Clients ")))]
        assert o.sensor_id == s.id and o.present and o.missing_since is None
    # keep_days 1: "Home (na)" removed from the device, the rows after it renumbered
    r = await admin.patch(f"/api/discovery-rules/{rid}", json={"keep_days": 1})
    assert r.status_code == 200, r.text
    gone_rows: Rows = [r_ for r_ in swapped if r_[:2] != ("Home", "na")]
    await ap.serve(gone_rows)
    out = (await admin.post(f"/api/discovery-rules/{rid}/run")).json()
    assert [m["sensor_id"] for m in out["missing"]] == [now["Clients Home (na)"].id]
    # its index 1 now holds "Home (ng)": the paused sensor gives up the item key of that oid
    assert out["removed"] == [] and len(out["repointed"]) == 4
    async with rt.sessionmaker() as s:
        paused = await s.get(Sensor, now["Clients Home (na)"].id)
        assert paused is not None and not paused.enabled
        assert paused.item_key == f'["snmp_custom_gone",{paused.id}]'
    clock[0] += timedelta(days=2)
    rule = (await admin.get(f"/api/discovery-rules/{rid}")).json()
    assert rule["counts"]["due_for_removal"] == 1 and rule["counts"]["gone"] == 1
    out = (await admin.post(f"/api/discovery-rules/{rid}/run")).json()
    assert out["removed"] == [
        {"key": lk("Home (na)"), "name": "Clients Home (na)",
         "sensor_id": now["Clients Home (na)"].id}
    ]  # fmt: skip
    assert out["repointed"] == [] and out["missing"] == []
    after = await _vaps(rt, dev["id"])
    assert "Clients Home (na)" not in after
    assert {n: _index(s) for n, s in after.items()} == _at(gone_rows)
    assert all(s.enabled for s in after.values())
    objs = await _objects(rt, rid)
    assert store.key_text(lk("Home (na)")) not in objs and all(o.present for o in objs.values())
    known, _ignored = await _row(rt, dev["id"])
    assert known[0] == list(ts.KEYS_MARK) and lk("Home (na)") not in known
    assert sorted(o.key for o in objs.values()) == sorted(store.key_text(k) for k in known[1:])


async def test_index_key_objects_renamed_once(
    rt: Any, admin: httpx.AsyncClient, template: Any, ap: _rows.Ap, clock: list[datetime]
) -> None:
    """A 1.10.0 row (index keys, no mark) copied by 0050 / 0052: the objects carry index keys.
    The first sync renames them to label keys in place (nothing added, paused or re-pointed)."""
    await ap.serve(FOUR)
    dev = await _device(admin, ap, "qa-ap-rule-upg")
    await ap.serve([*FOUR, ("Lab", "na", 1)])
    r = await admin.put(f"{URL.format(d=dev['id'])}/{TID}",
                        json={"enabled": True, "ignored": [lk("Lab (na)")]})  # fmt: skip
    assert r.status_code == 200, r.text
    rid = await _rule_id(rt, dev["id"])
    vaps = await _vaps(rt, dev["id"])
    seen = datetime(2026, 11, 1, tzinfo=UTC)
    # as 0050 + 0052 leave a 1.10.0 pair: index keys on the row and on the objects, no mark;
    # "Lab (na)" (index 5) ignored; a stray row-keys mark object is dropped
    old_known = [ik(i) for i in range(1, 6)]
    async with rt.sessionmaker() as s:
        await s.execute(
            text("UPDATE device_template_sync SET known = CAST(:k AS jsonb), "
                 "ignored = CAST(:i AS jsonb) WHERE device_id = :d"),
            {"k": json.dumps(old_known), "i": json.dumps([ik(5)]), "d": dev["id"]},
        )  # fmt: skip
        await s.execute(text("DELETE FROM discovered_objects WHERE rule_id = :r"), {"r": rid})
        for i, (e, radio, _n) in enumerate([*FOUR, ("Lab", "na", 1)], start=1):
            name = f"Clients {e} ({radio})"
            s.add(DiscoveredObject(
                rule_id=rid, key=store.key_text(ik(i)), label=name, attributes={"known": True},
                present=True, first_seen=seen, last_seen=seen,
                monitor="ignored" if i == 5 else "auto",
                sensor_id=vaps[name].id if name in vaps else None,
            ))  # fmt: skip
        s.add(DiscoveredObject(rule_id=rid, key=store.key_text(ts.KEYS_MARK), label="x",
                               attributes={"known": True}, present=True, first_seen=seen,
                               last_seen=seen, monitor="auto"))  # fmt: skip
        await s.commit()
    ids = {o.key: o.id for o in (await _objects(rt, rid)).values()}
    pv = (await admin.post(f"{URL.format(d=dev['id'])}/{TID}/preview")).json()
    assert (pv["new"], pv["missing"], pv["repointed"]) == ([], [], [])
    out = await ts.run(rt, dev["id"], TID)
    assert (out["added"], out["missing"], out["back"], out["repointed"]) == ([], [], [], [])
    objs = await _objects(rt, rid)
    labels = ["Home (ng)", "Home (na)", "Guest (ng)", "Guest (na)", "Lab (na)"]
    assert sorted(objs) == sorted(store.key_text(lk(x)) for x in labels)
    for i, x in enumerate(labels, start=1):
        o = objs[store.key_text(lk(x))]
        assert o.id == ids[store.key_text(ik(i))]  # renamed in place
        assert o.first_seen == seen and o.attributes.get("known") and o.present
        assert o.monitor == ("ignored" if x == "Lab (na)" else "auto")
    known, ignored = await _row(rt, dev["id"])
    assert known[0] == list(ts.KEYS_MARK) and sorted(k[3] for k in known[1:]) == sorted(labels)
    assert ignored == [lk("Lab (na)")]
    # once: a later index key in the objects is not mapped again (the 1.10 row has the mark)
    async with rt.sessionmaker() as s:
        lists = await store.lists(s, rid)
    assert lists == ({tuple(k) for k in known[1:]}, {tuple(lk("Lab (na)"))})
    # the ignored row stays out when every index shifts
    shifted: Rows = [("Cam", "ng", 2), *FOUR, ("Lab", "na", 1)]
    await ap.serve(shifted)
    out = await ts.run(rt, dev["id"], TID)
    assert [a["name"] for a in out["added"]] == ["Clients Cam (ng)"] and out["missing"] == []
    assert "Clients Lab (na)" not in await _vaps(rt, dev["id"])


def test_found_by_label_key() -> None:
    """Pure: a label key is present while its label answers (unique or shared), gone when its
    column answered labels without it, undecided when the column answered no labels."""
    plan = _rows._plan({"1": "A", "2": "B"})  # noqa: SLF001
    d = ts.diff(plan, [], TID, set(), set(), 0)
    found = ts._found(plan, d)  # noqa: SLF001
    assert found(("row", COL, None, "A")) is True
    assert found(("row", COL, None, "Z")) is False
    assert found(("row", "1.2.3", None, "A")) is None  # not read in full
    plan.names = {COL: {}}
    assert ts._found(plan, d)(("row", COL, None, "Z")) is None  # noqa: SLF001
    # a sensor whose label answers nowhere while its index still answers: not decided
    plan = _rows._plan({"1": ""})  # noqa: SLF001
    plan.names = {COL: {"Q": "9"}}
    d = ts.diff(plan, [_rows._sensor(1, "1", "A")], TID, set(), set(), 0)  # noqa: SLF001
    assert ts._found(plan, d)(("row", COL, None, "A")) is None  # noqa: SLF001
