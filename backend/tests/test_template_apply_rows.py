"""[1.10 fix] A re-apply of a device template identifies a table row by its label, as the
keep-in-sync does (tests/test_template_sync_rows.py): a UniFi-style VAP table (one row per SSID
per radio band) against snmpsim. A row inserted in the middle renumbers the rows after it; a
re-apply before any sync re-points each template sensor to its row by its label (same sensor,
history kept, counter baseline reset), adds the new row once and never creates a duplicate. A
duplicate an earlier version created this way is repaired by the next apply (the older sensor
keeps its history and is re-pointed, the newer one is removed when nobody changed it, else it is
reported). A sync that cannot re-point a sensor says so instead of "0 added, 0 gone".

[1.10 fix] A row deleted on the device (an SSID removed): the sensor whose own unique label no row
has now is paused as the keep-in-sync pauses it ("No longer present on the device", history kept)
by a re-apply and by a sync turned on afterwards, and the other sensors follow their rows; when
the row comes back its sensor follows it and is resumed. A table that was not read in full pauses
nothing; a missing or shared label keeps the index behaviour."""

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
async def test_reapply_shared_label_keeps_index_behaviour(
    rt: Any, admin: httpx.AsyncClient, template: Any, ap: Ap
) -> None:
    """A shared label (two rows "Home", no band) is matched by index as before ([1.10 fix] a row
    whose label is gone: test_reapply_after_middle_row_deleted_pauses_it_and_moves_the_rest)."""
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


# ---- [1.10 fix] a row deleted on the device ------------------------------------------------------
SIX: Rows = [("Family", "ng", 4), ("Family", "na", 6), ("Guest", "ng", 1), ("Guest", "na", 2),
             ("IoT", "ng", 3), ("IoT", "na", 5)]  # fmt: skip
NO_GUEST: Rows = [*SIX[:2], *SIX[4:]]  # the reported case: Guest deleted, IoT 5,6 -> 3,4
GONE = "No longer present on the device: paused"
BACK = "Present on the device again: resumed"
FOLLOWED = "Followed its row"
GUEST = ("Clients Guest (ng)", "Clients Guest (na)")


def _live(sensors: dict[str, Sensor]) -> dict[str, str]:
    """name -> index of the sensors that poll (paused ones show no numbers)."""
    return {n: _index(s) for n, s in sensors.items() if s.enabled}


def _msgs(res: dict[str, Any]) -> dict[str, str]:
    return {s["name"]: s["message"] for s in res["skipped"] if s["message"]}


def _paused_gone(s: Sensor) -> bool:
    """Paused as the keep-in-sync pauses a sensor whose row is gone (its own mark)."""
    return (
        not s.enabled
        and s.status == "paused"
        and s.status_message == "No longer present on the device"
        and bool((s.state or {}).get("template_sync_missing"))
        and all(c.last_value is None for c in s.channels)  # no number (maybe another row's)
    )


async def _sync_on(admin: httpx.AsyncClient, device_id: int) -> dict[str, Any]:
    r = await admin.put(f"{URL.format(d=device_id)}/{TID}", json={"enabled": True})
    assert r.status_code == 200, r.text
    return dict(r.json()["result"])


def _quiet(out: dict[str, Any]) -> tuple[Any, ...]:
    return out["added"], out["missing"], out["back"], out["repointed"], out["stuck"]


@requires_db
async def test_reapply_after_middle_row_deleted_pauses_it_and_moves_the_rest(
    rt: Any, admin: httpx.AsyncClient, template: Any, ap: Ap
) -> None:
    """The reported case (sync OFF): Family, Guest, IoT on two bands; Guest is deleted on the AP
    and IoT moves from indexes 5, 6 to 3, 4; then "Apply template". Before the fix Guest's sensors
    kept 3, 4 and showed IoT's numbers, IoT's stayed on 5, 6 with no data ("not moved"). Now
    Guest's sensors are paused ("no longer present", history kept, nothing deleted), IoT's follow
    their rows, every sensor that polls reads its own network; a second apply and a sync turned on
    afterwards find nothing to fix."""
    await rt.features.apply({"audit": True})
    await ap.serve(SIX)
    dev = await _device(admin, ap, "qa-ap-gone-mid")
    before = await _by_name(rt, dev["id"])
    assert _live(before) == _at(SIX)
    async with rt.sessionmaker() as s:  # a reading taken after the deletion: IoT's number
        await s.execute(text("UPDATE sensor_channels SET last_value = 3"))
        await s.commit()
    await ap.serve(NO_GUEST)
    res = await _apply(admin, dev["id"])
    assert res["created"] == [] and res["removed"] == []
    assert _msgs(res) == {
        "Clients Guest (ng)": GONE, "Clients Guest (na)": GONE,
        "Clients IoT (ng)": FOLLOWED, "Clients IoT (na)": FOLLOWED,
    }  # fmt: skip
    now = await _by_name(rt, dev["id"])
    assert {n: s.id for n, s in now.items()} == {n: s.id for n, s in before.items()}
    assert _live(now) == _at(NO_GUEST)  # every sensor that polls: its own network
    for name in GUEST:  # paused where it was (its history), never deleted
        assert _paused_gone(now[name]), name
        assert now[name].config["oid"] == before[name].config["oid"]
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
    assert sorted(changes["paused"][1]) == sorted(now[n].id for n in GUEST), changes
    assert len(changes["repointed"][1]) == 2, changes
    # a second apply changes nothing (Guest is still gone: said again, nothing re-paused)
    res = await _apply(admin, dev["id"])
    assert res["created"] == [] and _msgs(res) == dict.fromkeys(GUEST, GONE)
    again = await _by_name(rt, dev["id"])
    assert {n: (s.config["oid"], s.enabled) for n, s in again.items()} == {
        n: (s.config["oid"], s.enabled) for n, s in now.items()
    }
    # a sync turned on now is quiet
    assert _quiet(await _sync_on(admin, dev["id"])) == ([], [], [], [], [])


@requires_db
async def test_sync_turned_on_after_middle_row_deleted(
    rt: Any, admin: httpx.AsyncClient, template: Any, ap: Ap
) -> None:
    """The same deletion, then keep-in-sync turned ON (no apply): before the fix the first sync
    reported IoT's sensors as stuck and did not recognise Guest as gone (its `known` rows were
    empty). Now the preview and the first sync pause Guest's sensors and move IoT's."""
    await ap.serve(SIX)
    dev = await _device(admin, ap, "qa-ap-gone-sync")
    before = await _by_name(rt, dev["id"])
    await ap.serve(NO_GUEST)
    pv = (await admin.post(f"{URL.format(d=dev['id'])}/{TID}/preview")).json()
    assert sorted(m["name"] for m in pv["missing"]) == sorted(GUEST)
    assert sorted(m["name"] for m in pv["repointed"]) == ["Clients IoT (na)", "Clients IoT (ng)"]
    assert (pv["new"], pv["stuck"], pv["back"]) == ([], [], [])
    out = await _sync_on(admin, dev["id"])
    assert sorted(m["sensor_id"] for m in out["missing"]) == sorted(before[n].id for n in GUEST)
    assert out["stuck"] == [] and out["added"] == []
    now = await _by_name(rt, dev["id"])
    assert _live(now) == _at(NO_GUEST)
    assert all(_paused_gone(now[n]) for n in GUEST)
    items = (await admin.get(URL.format(d=dev["id"]))).json()["items"]
    assert (items[0]["last_result"]["missing"], items[0]["last_result"]["stuck"]) == (2, 0)
    assert _quiet((await admin.post(f"{URL.format(d=dev['id'])}/{TID}/run")).json()) == (
        [], [], [], [], []
    )  # fmt: skip


@pytest.mark.parametrize(
    ("rows", "gone", "created"),
    [
        pytest.param(SIX[2:], ("Clients Family (ng)", "Clients Family (na)"), [], id="first"),
        pytest.param(SIX[:4], ("Clients IoT (ng)", "Clients IoT (na)"), [], id="last"),
        pytest.param(  # Guest deleted and "Office" added in its place: no sensor moves
            [*SIX[:2], ("Office", "ng", 8), ("Office", "na", 9), *SIX[4:]], GUEST,
            ["Clients Office (ng)", "Clients Office (na)"], id="insert-in-place",
        ),
        pytest.param(  # Guest deleted, IoT moves up, "Office" added at the end
            [*NO_GUEST, ("Office", "ng", 8), ("Office", "na", 9)], GUEST,
            ["Clients Office (ng)", "Clients Office (na)"], id="insert-at-end",
        ),
    ],
)  # fmt: skip
@requires_db
async def test_reapply_after_row_deleted(
    rt: Any, admin: httpx.AsyncClient, template: Any, ap: Ap,
    rows: Rows, gone: tuple[str, ...], created: list[str],
) -> None:  # fmt: skip
    """First / last row deleted, or a row deleted and another added at once: the gone row's
    sensors are paused, the others follow their rows, a new row gets its own sensor; every sensor
    that polls reads its own network. The sync turned on afterwards agrees (nothing to do)."""
    await ap.serve(SIX)
    dev = await _device(admin, ap, "qa-ap-gone")
    before = await _by_name(rt, dev["id"])
    await ap.serve(rows)
    res = await _apply(admin, dev["id"])
    assert sorted(c["name"] for c in res["created"]) == sorted(created)
    assert res["removed"] == []
    assert {n for n, m in _msgs(res).items() if m == GONE} == set(gone)
    now = await _by_name(rt, dev["id"])
    assert _live(now) == _at(rows)
    for name in gone:
        assert _paused_gone(now[name]) and now[name].id == before[name].id, name
    assert _quiet(await _sync_on(admin, dev["id"])) == ([], [], [], [], [])


@requires_db
async def test_deleted_row_comes_back(
    rt: Any, admin: httpx.AsyncClient, template: Any, ap: Ap
) -> None:
    """The row comes back later (at another index): by a re-apply, and by the sync, its paused
    sensor follows it and is resumed (the pause of the sync / an apply only); a sensor a user had
    paused follows its row but stays paused."""
    await ap.serve(SIX)
    dev = await _device(admin, ap, "qa-ap-back")
    before = await _by_name(rt, dev["id"])
    mine = before["Clients Family (na)"].id  # paused by a user before anything happened
    r = await admin.patch(f"/api/sensors/{mine}", json={"enabled": False})
    assert r.status_code == 200, r.text
    no_family: Rows = SIX[2:]
    await ap.serve(no_family)
    res = await _apply(admin, dev["id"])
    assert {n for n, m in _msgs(res).items() if m == GONE} == {"Clients Family (ng)"}
    now = await _by_name(rt, dev["id"])
    assert _paused_gone(now["Clients Family (ng)"])
    user = now["Clients Family (na)"]  # the user's pause is left as it is: no mark, no message
    assert not user.enabled and "template_sync_missing" not in (user.state or {})
    assert user.status_message != "No longer present on the device"
    # Family is back at the end: both follow their row; only the apply's pause is undone
    back: Rows = [*no_family, *SIX[:2]]
    await ap.serve(back)
    res = await _apply(admin, dev["id"])
    assert res["created"] == []
    assert _msgs(res)["Clients Family (ng)"] == BACK
    now = await _by_name(rt, dev["id"])
    assert {n: _index(s) for n, s in now.items()} == _at(back)
    fam = now["Clients Family (ng)"]
    assert fam.enabled and fam.status_message == "Present on the device again"
    assert "template_sync_missing" not in (fam.state or {})
    assert not now["Clients Family (na)"].enabled  # still the user's pause
    assert _quiet(await _sync_on(admin, dev["id"])) == ([], [], [], [], [])
    # the same by the sync: paused by the apply, resumed by the next sync when the row is back
    await ap.serve(SIX)
    dev2 = await _device(admin, ap, "qa-ap-back-sync")
    await ap.serve(NO_GUEST)
    await _apply(admin, dev2["id"])
    await _sync_on(admin, dev2["id"])
    back = [*NO_GUEST, *SIX[2:4]]
    await ap.serve(back)
    out = (await admin.post(f"{URL.format(d=dev2['id'])}/{TID}/run")).json()
    now = await _by_name(rt, dev2["id"])
    assert sorted(b["sensor_id"] for b in out["back"]) == sorted(now[n].id for n in GUEST)
    assert sorted(m["name"] for m in out["repointed"]) == sorted(GUEST)
    assert _live(now) == _at(back) and len(_live(now)) == 6


@requires_db
async def test_table_not_read_in_full_pauses_nothing(
    rt: Any, admin: httpx.AsyncClient, template: Any, ap: Ap
) -> None:
    """No answer (timeout), an empty walk, or a walk cut at the row ceiling: nothing is paused,
    moved, created or deleted, by the apply or by the sync (the rows' labels prove nothing)."""
    await ap.serve(SIX)
    dev = await _device(admin, ap, "qa-ap-noread")
    before = {n: (s.config["oid"], s.enabled) for n, s in (await _by_name(rt, dev["id"])).items()}

    async def unchanged() -> None:
        now = await _by_name(rt, dev["id"])
        assert {n: (s.config["oid"], s.enabled) for n, s in now.items()} == before

    async def nothing(res: dict[str, Any]) -> None:
        assert res["created"] == [] and res["removed"] == []
        assert not [m for m in _msgs(res).values() if m in (GONE, FOLLOWED)]
        await unchanged()
        pv = (await admin.post(f"{URL.format(d=dev['id'])}/{TID}/preview")).json()
        assert (pv["missing"], pv["repointed"], pv["new"]) == ([], [], [])

    await ap.serve([])  # the agent answers, the table has no rows
    await nothing(await _apply(admin, dev["id"]))
    ap.stop()  # no answer at all
    ap.agent = None
    await nothing(await _apply(admin, dev["id"]))
    # the walk is cut at the row ceiling (3 of 4 rows read): IoT 3, 4 would be read, Guest not
    r = await admin.put("/api/settings", json={"snmp_template_table_max_rows": 3})
    assert r.status_code == 200, r.text
    await ap.serve(NO_GUEST)
    res = await _apply(admin, dev["id"])
    assert res["truncated_tables"] != []
    await nothing(res)
    await _sync_on(admin, dev["id"])
    out = (await admin.post(f"{URL.format(d=dev['id'])}/{TID}/run")).json()
    assert (out["missing"], out["repointed"], out["added"]) == ([], [], [])
    await unchanged()


@requires_db
async def test_missing_or_shared_label_of_a_deleted_row_keeps_index_behaviour(
    rt: Any, admin: httpx.AsyncClient, template: Any, ap: Ap
) -> None:
    """Rows whose labels are empty now, and a row deleted from a shared label ("Home #1",
    "Home #2"): nothing is paused or moved by a label, the sensors keep their index as before."""
    await ap.serve(SIX)
    dev = await _device(admin, ap, "qa-ap-nolab")
    before = {n: s.config["oid"] for n, s in (await _by_name(rt, dev["id"])).items()}
    await ap.serve([("", "", n) for _e, _r, n in NO_GUEST])  # labels gone with the row
    res = await _apply(admin, dev["id"])
    assert res["created"] == [] and _msgs(res) == {}
    now = await _by_name(rt, dev["id"])
    assert {n: s.config["oid"] for n, s in now.items()} == before
    assert all(s.enabled for s in now.values())
    # shared label: "Home #2" deleted; "Home #1" and "Home #2" keep their index (by index, as
    # before), "Guest (na)" cannot move onto index 2, which "Home #2" keeps
    rows: Rows = [("Home", "", 1), ("Home", "", 2), ("Guest", "na", 3)]
    await ap.serve(rows)
    dev2 = await _device(admin, ap, "qa-ap-shared-rm")
    before = {n: s.config["oid"] for n, s in (await _by_name(rt, dev2["id"])).items()}
    await ap.serve([rows[0], rows[2]])
    res = await _apply(admin, dev2["id"])
    assert res["created"] == [] and res["removed"] == []
    assert _msgs(res) == {
        "Clients Guest (na)": "Its row is at another index now, which another sensor keeps: "
        "not moved"
    }
    now = await _by_name(rt, dev2["id"])
    assert {n: s.config["oid"] for n, s in now.items()} == before
    assert all(s.enabled for s in now.values())


@pytest.mark.parametrize(
    "new",
    [
        pytest.param("Office", id="replaced"),  # Guest deleted, another SSID at its indexes
        pytest.param("Visitors", id="renamed"),  # Guest renamed on the AP: the same rows
    ],
)
@pytest.mark.parametrize("how", ["reapply", "sync-on"])
@requires_db
async def test_row_replaced_or_renamed_at_the_same_index(
    rt: Any, admin: httpx.AsyncClient, template: Any, ap: Ap, new: str, how: str
) -> None:
    """Another label at the same index (an SSID replaced by another, or renamed): before the fix
    Guest's sensors kept the index and showed the new network's numbers, the new network got no
    sensor, and a sync turned on afterwards said "0 added, 0 gone" with no warning. Now Guest's
    sensors are paused ("no longer present", history kept) and the new label gets its own
    sensors, by a re-apply and by a sync turned on after the change alike."""
    await ap.serve(SIX)
    dev = await _device(admin, ap, f"qa-ap-{new}-{how}")
    before = await _by_name(rt, dev["id"])
    rows: Rows = [*SIX[:2], (new, "ng", 8), (new, "na", 9), *SIX[4:]]
    await ap.serve(rows)
    added = sorted([f"Clients {new} (ng)", f"Clients {new} (na)"])
    if how == "reapply":
        res = await _apply(admin, dev["id"])
        assert sorted(c["name"] for c in res["created"]) == added
        assert _msgs(res) == dict.fromkeys(GUEST, GONE) and res["removed"] == []
        out = await _sync_on(admin, dev["id"])
        assert _quiet(out) == ([], [], [], [], [])
    else:
        pv = (await admin.post(f"{URL.format(d=dev['id'])}/{TID}/preview")).json()
        assert sorted(n["name"] for n in pv["new"]) == added
        assert sorted(m["name"] for m in pv["missing"]) == sorted(GUEST)
        out = await _sync_on(admin, dev["id"])
        assert sorted(a["name"] for a in out["added"]) == added
        assert sorted(m["sensor_id"] for m in out["missing"]) == sorted(before[n].id for n in GUEST)
        assert out["stuck"] == [] and out["repointed"] == []
        items = (await admin.get(URL.format(d=dev["id"]))).json()["items"]
        assert (items[0]["last_result"]["added"], items[0]["last_result"]["missing"]) == (2, 2)
    now = await _by_name(rt, dev["id"])
    assert _live(now) == _at(rows)  # every sensor that polls: its own network
    for name in GUEST:  # paused on its old index, same sensor (history), never deleted
        assert _paused_gone(now[name]) and now[name].id == before[name].id, name
        assert now[name].config["oid"] == before[name].config["oid"]
    # a second apply changes nothing more
    res = await _apply(admin, dev["id"])
    assert res["created"] == [] and _msgs(res) == dict.fromkeys(GUEST, GONE)


@requires_db
async def test_linked_reapply_after_middle_row_deleted_releases_its_key(
    rt: Any, admin: httpx.AsyncClient, template: Any, ap: Ap
) -> None:
    """[1.11] A linked device (item keys) with keep-in-sync on: Guest deleted in the middle, then
    a re-apply. Guest's sensors are paused and give up their item keys (`["snmp_custom_gone",
    id]`), IoT's follow their rows onto Guest's indexes and take those keys; every key is unique
    and the sync rule's objects of Guest are gone. Guest comes back: the re-apply resumes Guest's
    sensors with their keys back, IoT's move back, the objects are present; a sync is quiet."""
    from netmon.links.keys import schema1_item_key

    def keys_unique(rows: list[Sensor]) -> None:
        assert len({s.item_key for s in rows}) == len(rows)
        for s in rows:
            want = f'["snmp_custom_gone",{s.id}]' if not s.enabled else None
            assert s.item_key == (want or schema1_item_key(s.type, s.config)), s.name

    async def objects(device_id: int) -> dict[int, bool]:
        async with rt.sessionmaker() as s:
            rows = await s.execute(
                text(
                    "SELECT o.sensor_id, o.present FROM discovered_objects o "
                    "JOIN discovery_rules r ON r.id = o.rule_id "
                    "JOIN template_bindings b ON b.id = r.link_id "
                    "WHERE b.device_id = :d AND r.kind = 'snmp_table' AND o.sensor_id IS NOT NULL"
                ),
                {"d": device_id},
            )
            return {int(i): bool(p) for i, p in rows}

    await ap.serve(SIX)
    dev = await _device(admin, ap, "qa-ap-gone-linked")
    assert _quiet(await _sync_on(admin, dev["id"])) == ([], [], [], [], [])
    before = await _by_name(rt, dev["id"])
    _keys_ok(list(before.values()))
    await ap.serve(NO_GUEST)
    res = await _apply(admin, dev["id"])
    assert res["created"] == [] and res["removed"] == []
    assert _msgs(res) == {
        "Clients Guest (ng)": GONE, "Clients Guest (na)": GONE,
        "Clients IoT (ng)": FOLLOWED, "Clients IoT (na)": FOLLOWED,
    }  # fmt: skip
    now = await _by_name(rt, dev["id"])
    assert _live(now) == _at(NO_GUEST)
    for g, iot in (("Clients Guest (ng)", "Clients IoT (ng)"), ("Clients Guest (na)",
                                                               "Clients IoT (na)")):  # fmt: skip
        assert _paused_gone(now[g]), g
        assert now[g].item_key == f'["snmp_custom_gone",{now[g].id}]'
        assert now[iot].item_key == before[g].item_key  # the key of the index it took
        assert now[iot].link_id == before[iot].link_id
    keys_unique(list(now.values()))
    objs = await objects(dev["id"])
    assert all(not objs[now[g].id] for g in GUEST) and objs[now["Clients IoT (ng)"].id]
    # Guest comes back at its old indexes: resumed with its keys, IoT moves back
    await ap.serve(SIX)
    res = await _apply(admin, dev["id"])
    assert res["created"] == []
    assert {n: m for n, m in _msgs(res).items() if n in GUEST} == dict.fromkeys(GUEST, BACK)
    back = await _by_name(rt, dev["id"])
    assert _live(back) == _at(SIX)
    assert {n: s.id for n, s in back.items()} == {n: s.id for n, s in before.items()}
    _keys_ok(list(back.values()))
    assert {n: s.item_key for n, s in back.items()} == {n: s.item_key for n, s in before.items()}
    objs = await objects(dev["id"])
    assert all(objs[back[g].id] for g in GUEST)
    out = (await admin.post(f"{URL.format(d=dev['id'])}/{TID}/run")).json()
    assert _quiet(out) == ([], [], [], [], [])
