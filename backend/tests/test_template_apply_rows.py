"""[1.10 fix] A re-apply of a device template identifies a table row by its label, as the
keep-in-sync does (tests/test_template_sync_rows.py): a UniFi-style VAP table (one row per SSID
per radio band) against snmpsim. A row inserted in the middle renumbers the rows after it; a
re-apply before any sync re-points each template sensor to its row by its label (same sensor,
history kept, counter baseline reset), adds the new row once and never creates a duplicate. A
duplicate an earlier version created this way is repaired by the next apply (the older sensor
keeps its history and is re-pointed, the newer one is removed when nobody changed it, else it is
reported). A sync that cannot re-point a sensor says so instead of "0 added, 0 gone"."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import httpx
import pytest
from sqlalchemy import select, text

from netmon.models import Sensor
from netmon.templates import registry
from netmon.templates.library import validate_template
from tests.conftest import requires_db
from tests.test_template_sync_rows import FOUR, TEMPLATE, TID, URL, Ap, Rows, _at, _device, _index

FIVE: Rows = [FOUR[0], ("IoT", "ng", 3), *FOUR[1:]]  # a new SSID at index 2: the rest shift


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
    a = Ap("127.0.7.142")
    yield a
    a.stop()


async def _apply(admin: httpx.AsyncClient, device_id: int) -> dict[str, Any]:
    r = await admin.post(f"/api/devices/{device_id}/apply-template", json={"template_id": TID})
    assert r.status_code == 200, r.text
    return r.json()


async def _all(rt: Any, device_id: int) -> list[Sensor]:
    async with rt.sessionmaker() as s:
        return list(
            (
                await s.execute(
                    select(Sensor)
                    .where(Sensor.device_id == device_id, Sensor.type == "snmp_custom")
                    .order_by(Sensor.id)
                )
            ).scalars()
        )


async def _by_name(rt: Any, device_id: int) -> dict[str, Sensor]:
    rows = await _all(rt, device_id)
    names = [x.name for x in rows]
    assert len(names) == len(set(names)), f"duplicate sensors: {sorted(names)}"
    return {x.name: x for x in rows}


async def _old_apply(admin: httpx.AsyncClient, device_id: int, monkeypatch: Any) -> None:
    """The apply of 1.10 before this fix (rows matched by index only): what left duplicates."""
    from netmon.templates import apply as apply_mod

    with monkeypatch.context() as m:
        m.setattr(apply_mod, "_follow_rows", lambda *a, **k: None)
        await _apply(admin, device_id)


async def _set_baseline(rt: Any, sensor_id: int) -> None:
    async with rt.sessionmaker() as s:
        await s.execute(
            text("UPDATE sensors SET state = CAST(:st AS jsonb) WHERE id = :i"),
            {"st": '{"prev": {"value": 41, "t": 1}}', "i": sensor_id},
        )
        await s.commit()


@requires_db
async def test_reapply_after_row_inserted_in_the_middle_follows_labels(
    rt: Any, admin: httpx.AsyncClient, template: Any, ap: Ap
) -> None:
    """The reported case: a new SSID in the middle, "Apply template" again before any sync.
    Every sensor stays with its SSID + band (same id), the new SSID gets one sensor, no
    duplicate; a sync turned on afterwards finds nothing to fix."""
    await rt.features.apply({"audit": True})
    await ap.serve(FOUR)
    dev = await _device(admin, ap, "qa-ap-reapply")
    before = await _by_name(rt, dev["id"])
    assert {n: _index(s) for n, s in before.items()} == _at(FOUR)
    await _set_baseline(rt, before["Clients Guest (na)"].id)
    await ap.serve(FIVE)
    res = await _apply(admin, dev["id"])
    assert [c["name"] for c in res["created"]] == ["Clients IoT (ng)"]
    followed = sorted(s["name"] for s in res["skipped"] if s["message"] == "Followed its row")
    assert followed == ["Clients Guest (na)", "Clients Guest (ng)", "Clients Home (na)"]
    assert res["removed"] == []
    after = await _by_name(rt, dev["id"])
    assert {n: _index(s) for n, s in after.items()} == _at(FIVE)
    for name, s in before.items():  # the same sensors: history kept
        assert after[name].id == s.id and after[name].enabled
        assert after[name].config["label"] == s.config["label"]
    assert after["Clients Guest (na)"].state == {}  # a value of another row is no baseline
    # audited with the re-points
    async with rt.sessionmaker() as s:
        changes = (
            await s.execute(
                text(
                    "SELECT changes FROM audit_log WHERE action = 'device.apply_template' "
                    "AND entity_id = :d ORDER BY id DESC LIMIT 1"
                ),
                {"d": dev["id"]},
            )
        ).scalar_one()
    assert len(changes["repointed"][1]) == 3, changes
    # a second apply changes nothing; a sync turned on now is quiet (nothing mis-pointed)
    res = await _apply(admin, dev["id"])
    assert res["created"] == [] and not [s for s in res["skipped"] if s["message"]]
    r = await admin.put(f"{URL.format(d=dev['id'])}/{TID}", json={"enabled": True})
    out = r.json()["result"]
    assert (out["added"], out["missing"], out["repointed"], out["stuck"]) == ([], [], [], [])


@requires_db
async def test_reapply_label_gone_or_shared_keeps_index_behaviour(
    rt: Any, admin: httpx.AsyncClient, template: Any, ap: Ap
) -> None:
    """A row removed from the middle (its label is gone): the re-apply keeps the index behaviour
    (nothing re-pointed onto an index a sensor keeps, nothing created, nothing deleted); a
    shared label (two rows "Home", no band) is matched by index as before."""
    await ap.serve(FOUR)
    dev = await _device(admin, ap, "qa-ap-reapply-rm")
    before = await _by_name(rt, dev["id"])
    await ap.serve([FOUR[0], *FOUR[2:]])
    res = await _apply(admin, dev["id"])
    assert res["created"] == [] and res["removed"] == []
    assert not [s for s in res["skipped"] if s["message"] == "Followed its row"]
    now = await _by_name(rt, dev["id"])
    assert {n: s.config["oid"] for n, s in now.items()} == {
        n: s.config["oid"] for n, s in before.items()
    }
    # the sync (which knows the rows) is what pauses the gone row and re-points the others
    r = await admin.put(f"{URL.format(d=dev['id'])}/{TID}", json={"enabled": True})
    assert r.status_code == 200, r.text
    rows: Rows = [("Home", "", 1), ("Home", "", 2), ("Guest", "na", 3)]
    await ap.serve(rows)
    dev2 = await _device(admin, ap, "qa-ap-reapply-shared")
    before = await _by_name(rt, dev2["id"])
    await ap.serve([("Office", "na", 9), *rows])
    res = await _apply(admin, dev2["id"])
    followed = [s["name"] for s in res["skipped"] if s["message"] == "Followed its row"]
    assert followed == ["Clients Guest (na)"]
    # the shared label by index, as before: "Office" took index 1, which "Home #1" keeps (no
    # sensor for it), and index 3 is free now, so a second "Home #2" is created there
    assert [c["name"] for c in res["created"]] == ["Clients Home #2"]
    now = {s.id: s for s in await _all(rt, dev2["id"])}
    for name in ("Clients Home #1", "Clients Home #2"):
        assert now[before[name].id].config["oid"] == before[name].config["oid"]
    assert _index(now[before["Clients Guest (na)"].id]) == "4"


@requires_db
async def test_duplicate_from_an_earlier_apply_is_repaired(
    rt: Any, admin: httpx.AsyncClient, template: Any, ap: Ap, monkeypatch: Any
) -> None:
    """A device that already has the duplicate (re-applied before this fix): four sensors on the
    wrong row and two "Clients Guest (na)". The next sync cannot fix it and says so; the next
    apply keeps the older sensor (its history), re-points every sensor to its row, removes the
    newer duplicate (nobody changed it) and adds the new SSID."""
    await ap.serve(FOUR)
    dev = await _device(admin, ap, "qa-ap-olddup")
    before = await _by_name(rt, dev["id"])
    await ap.serve(FIVE)
    await _old_apply(admin, dev["id"], monkeypatch)
    rows = await _all(rt, dev["id"])
    names = sorted(s.name for s in rows)
    assert names.count("Clients Guest (na)") == 2, names  # the bug, as it was
    dup = max(s.id for s in rows if s.name == "Clients Guest (na)")
    # the sync: nothing can be re-pointed (the duplicate holds the index) and it says so
    r = await admin.put(f"{URL.format(d=dev['id'])}/{TID}", json={"enabled": True})
    out = r.json()["result"]
    assert out["repointed"] == [] and out["added"] == []
    assert sorted(x["name"] for x in out["stuck"]) == [
        "Clients Guest (na)", "Clients Guest (ng)", "Clients Home (na)"
    ]  # fmt: skip
    items = (await admin.get(URL.format(d=dev["id"]))).json()["items"]
    assert items[0]["last_result"]["stuck"] == 3
    # the apply repairs it
    res = await _apply(admin, dev["id"])
    assert res["removed"] == [{"sensor_id": dup, "name": "Clients Guest (na)"}]
    assert [c["name"] for c in res["created"]] == ["Clients IoT (ng)"]
    after = await _by_name(rt, dev["id"])
    assert {n: _index(s) for n, s in after.items()} == _at(FIVE)
    for name, s in before.items():
        assert after[name].id == s.id
    out = (await admin.post(f"{URL.format(d=dev['id'])}/{TID}/run")).json()
    assert (out["added"], out["missing"], out["repointed"], out["stuck"]) == ([], [], [], [])


@requires_db
async def test_duplicate_changed_by_a_user_is_kept_and_reported(
    rt: Any, admin: httpx.AsyncClient, template: Any, ap: Ap, monkeypatch: Any
) -> None:
    """The newer duplicate has a threshold a user set: it is not removed; the apply reports it
    and changes nothing of that table (the index behaviour), the new SSID gets no sensor yet."""
    await ap.serve(FOUR)
    dev = await _device(admin, ap, "qa-ap-olddup-edit")
    await ap.serve(FIVE)
    await _old_apply(admin, dev["id"], monkeypatch)
    rows = await _all(rt, dev["id"])
    dup = max(s.id for s in rows if s.name == "Clients Guest (na)")
    edit = {"channels": [{"key": "value", "warning_max": 50}]}
    r = await admin.patch(f"/api/sensors/{dup}", json=edit)
    assert r.status_code == 200, r.text
    oids = {s.id: s.config["oid"] for s in rows}
    res = await _apply(admin, dev["id"])
    assert res["removed"] == [] and res["created"] == []
    dups = [s for s in res["skipped"] if s["message"].startswith("Duplicate")]
    keep = min(s.id for s in rows if s.name == "Clients Guest (na)")
    assert [(s["name"], s["message"]) for s in dups] == [
        ("Clients Guest (na)", f"Duplicate of sensor #{keep}, changed by a user: not removed")
    ]
    assert {s.id: s.config["oid"] for s in await _all(rt, dev["id"])} == oids


def _keys_ok(rows: list[Sensor]) -> None:
    """[1.11] Every template sensor is on the device's link of the template with the item key of
    its oid (`links.keys.schema1_item_key`), each key once."""
    from netmon.links.keys import schema1_item_key

    assert all(s.link_id is not None for s in rows), [(s.name, s.link_id) for s in rows]
    assert {s.item_key for s in rows} == {schema1_item_key(s.type, s.config) for s in rows}
    assert all(s.item_key == schema1_item_key(s.type, s.config) for s in rows)
    assert len({s.item_key for s in rows}) == len(rows)


@requires_db
async def test_linked_reapply_after_row_inserted_moves_item_keys(
    rt: Any, admin: httpx.AsyncClient, template: Any, ap: Ap
) -> None:
    """[1.11] The device's sensors of the template are on its template link (item keys). A row
    inserted in the middle, then a re-apply: the sensors follow their rows by name (one chain of
    moves, each onto the index the next one leaves) and take the item keys of their new oids;
    the new row's sensor is linked too (the key of the index a sensor left), no duplicate."""
    await ap.serve(FOUR)
    dev = await _device(admin, ap, "qa-ap-reapply-linked")
    before = await _by_name(rt, dev["id"])
    _keys_ok(list(before.values()))
    await ap.serve(FIVE)
    res = await _apply(admin, dev["id"])
    assert [c["name"] for c in res["created"]] == ["Clients IoT (ng)"]
    assert not [s for s in res["skipped"] if s["message"].startswith("Its row")]
    after = await _by_name(rt, dev["id"])
    assert {n: _index(s) for n, s in after.items()} == _at(FIVE)
    for name, s in before.items():
        assert after[name].id == s.id and after[name].link_id == s.link_id
    _keys_ok(list(after.values()))
    assert after["Clients Guest (na)"].item_key != before["Clients Guest (na)"].item_key


@requires_db
async def test_linked_duplicate_repaired_with_sync_objects(
    rt: Any, admin: httpx.AsyncClient, template: Any, ap: Ap, monkeypatch: Any
) -> None:
    """[1.11] The duplicate an earlier apply created, on a linked device whose keep-in-sync rule
    objects refer to it (its own bookkeeping, not a reference): the next apply removes it, the
    older sensor takes its row and item key, the new row's sensor is linked; the object is bound
    again by the next sync. A discovered object of another rule that refers to a duplicate is a
    reference: the duplicate is kept and reported."""
    await ap.serve(FOUR)
    dev = await _device(admin, ap, "qa-ap-olddup-linked")
    await ap.serve(FIVE)
    await _old_apply(admin, dev["id"], monkeypatch)
    rows = await _all(rt, dev["id"])
    dup = max(s.id for s in rows if s.name == "Clients Guest (na)")
    r = await admin.put(f"{URL.format(d=dev['id'])}/{TID}", json={"enabled": True})
    assert r.status_code == 200, r.text
    async with rt.sessionmaker() as s:  # an object of the sync rule refers to the duplicate
        n = (
            await s.execute(
                text(
                    "UPDATE discovered_objects SET sensor_id = :i WHERE id = (SELECT min(o.id) "
                    "FROM discovered_objects o JOIN discovery_rules r ON r.id = o.rule_id "
                    "JOIN sensors x ON x.link_id = r.link_id WHERE x.id = :i "
                    "AND r.kind = 'snmp_table')"
                ),
                {"i": dup},
            )
        ).rowcount
        await s.commit()
    assert n == 1
    res = await _apply(admin, dev["id"])
    assert res["removed"] == [{"sensor_id": dup, "name": "Clients Guest (na)"}]
    after = await _by_name(rt, dev["id"])
    assert {n: _index(s) for n, s in after.items()} == _at(FIVE)
    _keys_ok(list(after.values()))
    out = (await admin.post(f"{URL.format(d=dev['id'])}/{TID}/run")).json()
    assert (out["added"], out["missing"], out["repointed"], out["stuck"]) == ([], [], [], [])

    # another rule's object refers to a duplicate: referenced, kept
    dev3 = await _make_dup(rt, admin, ap, monkeypatch, "qa-ap-olddup-ref2")
    rows = await _all(rt, dev3)
    dup = max(s.id for s in rows if s.name == "Clients Guest (na)")
    async with rt.sessionmaker() as s:
        link = (
            await s.execute(text("SELECT link_id FROM sensors WHERE id = :i"), {"i": dup})
        ).scalar_one()
        rule = (
            await s.execute(
                text(
                    "INSERT INTO discovery_rules (link_id, item_key, kind) "
                    "VALUES (:l, '[\"qa_other\"]', 'snmp_interfaces') RETURNING id"
                ),
                {"l": link},
            )
        ).scalar_one()
        await s.execute(
            text(
                "INSERT INTO discovered_objects (rule_id, key, first_seen, last_seen, sensor_id) "
                "VALUES (:r, 'qa', now(), now(), :i)"
            ),
            {"r": rule, "i": dup},
        )
        await s.commit()
    res = await _apply(admin, dev3)
    assert res["removed"] == []
    dups = [s for s in res["skipped"] if s["message"].startswith("Duplicate")]
    assert [s["name"] for s in dups] == ["Clients Guest (na)"]
    _keys_ok(await _all(rt, dev3))


async def _make_dup(rt: Any, admin: httpx.AsyncClient, ap: Ap, monkeypatch: Any, name: str) -> int:
    await ap.serve(FOUR)
    dev = await _device(admin, ap, name)
    await ap.serve(FIVE)
    await _old_apply(admin, dev["id"], monkeypatch)
    return int(dev["id"])


def test_repoint_onto_a_key_another_sensor_keeps_is_stuck_pure() -> None:
    """[1.11] Pure (`template_sync.follow_rows`): a move whose new item key a sensor of the link
    keeps (one that does not move) is not done (stuck); a chain onto the keys the next movers
    leave is done; an unlinked sensor is not concerned (1.10 behaviour)."""
    from types import SimpleNamespace

    from netmon.links.keys import schema1_item_key
    from netmon.services import template_sync as ts
    from tests.test_template_sync_rows import COL, _plan

    def sensor(i: int, suf: str, label: str, link: int | None = 7, key: str | None = None) -> Any:
        cfg = {"oid": f"{COL}.{suf}", "label": label}
        k = key if key is not None else (schema1_item_key("snmp_custom", cfg) if link else None)
        return SimpleNamespace(type="snmp_custom", config=cfg, origin=f"template:{TID}",
                               state={}, enabled=True, id=i, name=f"Clients {label}",
                               link_id=link, item_key=k)  # fmt: skip

    plan = _plan({"1": "A", "2": "N", "3": "B", "4": "C"})
    chain = [sensor(1, "1", "A"), sensor(2, "2", "B"), sensor(3, "3", "C")]
    f = ts.follow_rows(plan, chain, chain)
    assert sorted(f.moves) == [2, 3] and f.stuck == set()
    # a sensor of the link that does not move holds the key of index 4 (a stale key)
    stale = schema1_item_key("snmp_custom", {"oid": f"{COL}.4", "label": "C"})
    other = sensor(9, "9", "Z", key=stale)
    f = ts.follow_rows(plan, [*chain, other], chain)
    assert f.moves == {} and f.stuck == {2, 3}  # C is held, so B cannot take C's index either
    unlinked = [sensor(1, "1", "A", None), sensor(2, "2", "B", None), sensor(3, "3", "C", None)]
    f = ts.follow_rows(plan, [*unlinked, other], unlinked)
    assert sorted(f.moves) == [2, 3] and f.stuck == set()
