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
