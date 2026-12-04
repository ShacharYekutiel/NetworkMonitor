"""[grouping] Per-device alert grouping (release 1.8.0; alert-grouping.md § Backend test list):
off / compatibility (1-5), resolution (6), maintenance / dependencies / flapping / noise (49-56),
restart and at-least-once (63-68), toggles and lifecycle (69-72), migration (74), retention
(77). The numbers in the test names are the items of the list."""

from __future__ import annotations

import asyncio
import json
import secrets
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import asyncpg
import httpx
import pytest
from sqlalchemy import text

from netmon.alerts.engine import AlertEngine
from netmon.clock import FakeClock
from netmon.db import timescale
from netmon.db.engine import make_engine
from netmon.db.migrate import migration_head, run_migrations
from netmon.runtime import Runtime
from netmon.services import alert_grouping as grouping
from netmon.services import inherited
from netmon.services.inherited import Level
from tests.conftest import (
    TEST_DATABASE_URL,
    _plain,
    db_url_for,
    make_device,
    make_sensor,
    requires_db,
)
from tests.grouping_helpers import (
    DOWN,
    UP,
    Box,
    all_up,
    channel,
    events,
    feed,
    incidents,
    lab,
    members,
    q,
    rule,
    settings,
    state,
    tick,
)

pytestmark = requires_db

T3 = ("Ping", "Port1", "HTTP")
GOLDEN = Path(__file__).parent / "fixtures" / "grouping_golden_individual_main.json"


def _z(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _ids(ids: dict[str, int], *names: str) -> tuple[int, ...]:
    return tuple(sorted(ids[n] for n in names))


async def _fail(rt: Runtime, clock: FakeClock, ids: dict[str, int], names: tuple[str, ...]) -> None:
    for n in names:
        await feed(rt, clock, ids[n], DOWN)


# ------------------------------------------------------------------ 1-5 off / compatibility
def test_01_individual_texts_byte_identical_to_main() -> None:
    """Golden copies of every individual stage (subject, text, HTML, Telegram HTML / plain,
    Teams card; en / he) taken from main (ad324f9): unchanged by 1.8.0."""
    from netmon.alerts import teams, templates

    golden = json.loads(GOLDEN.read_text(encoding="utf-8"))
    assert len(golden) == 12
    tok = templates.DISPLAY_TZ.set("Asia/Jerusalem")
    try:
        for key, g in golden.items():
            lang = key.split("/")[1]
            p = g["payload"]
            assert templates.subject(p, lang) == g["subject"], key
            assert templates.text_body(p, lang) == g["text"], key
            assert templates.html_body(p, lang) == g["html"], key
            assert templates.telegram_text(p, lang, "HTML") == g["tg_html"], key
            assert templates.telegram_text(p, lang, None) == g["tg_plain"], key
            assert teams.build_card(p, lang) == g["teams"], key
    finally:
        templates.DISPLAY_TZ.reset(tok)


async def test_01_off_everything_as_before(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    golden_keys = list(json.loads(GOLDEN.read_text(encoding="utf-8"))["problem/en"]["payload"])
    await settings(admin, alert_grouping_enabled=False)
    mail, oncall = await channel(admin, "mail"), await channel(admin, "oncall")
    _, ids = await lab(admin)
    await rule(
        admin, [mail], repeat_every_s=300, escalation_after_s=120, escalation_channel_ids=[oncall]
    )
    await all_up(rt, clock, ids)
    t0 = clock.now()
    await _fail(rt, clock, ids, T3)
    assert box.stages() == ["problem"] * 3 and box.times == [t0] * 3  # at T_due, no wait
    await tick(rt, clock, 120)
    await tick(rt, clock, 180)
    for n in T3:
        await feed(rt, clock, ids[n], UP)
    assert sorted(set(box.stages())) == ["escalation", "problem", "recovery", "reminder"]
    assert box.stages().count("escalation") == 3
    assert box.stages().count("recovery") == 6  # every notified channel, as today
    for _, p in box.items:  # (key order: test_alert_grouping_engine test_09)
        assert set(p) == set(golden_keys) and p["event"].startswith("sensor.")
    assert await incidents(rt) == []
    assert await events(rt, "alert_grouped") == []
    rows = await q(rt, "SELECT count(*) AS n FROM alert_state WHERE incident_id IS NOT NULL")
    assert rows[0]["n"] == 0
    sent = await events(rt, "notification_sent")
    assert all(e["incident_id"] is None and e["sensor_id"] is not None for e in sent)


async def test_02_device_and_group_overrides(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    mail = await channel(admin, "mail")
    root = (await admin.get("/api/groups", params={"parent_id": "root"})).json()["items"][0]
    r = await admin.post(
        "/api/groups",
        json={"name": "Off", "parent_id": root["id"], "alert_grouping": {"grouping": "off"}},
    )
    assert r.status_code == 201, r.text
    off_group = r.json()["id"]
    _, a = await lab(admin, name="a", host="10.0.0.3", alert_grouping={"grouping": "off"})
    _, b = await lab(admin, name="b", host="10.0.0.4", group_id=off_group)
    await rule(admin, [mail])
    for ids in (a, b):
        await all_up(rt, clock, ids)
        await _fail(rt, clock, ids, T3)
    assert box.stages() == ["problem"] * 6  # at once, as with grouping off
    assert await incidents(rt) == []
    # global off, device on -> grouped
    box.clear()
    await settings(admin, alert_grouping_enabled=False)
    _, c = await lab(admin, name="c", host="10.0.0.5", alert_grouping={"grouping": "on"})
    await all_up(rt, clock, c)
    await _fail(rt, clock, c, T3)
    await tick(rt, clock, 30)
    assert box.log() == [("mail", "incident_problem", _ids(c, *T3))]


async def test_03_too_few_sensors_no_hold(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    mail = await channel(admin, "mail")
    _, ids = await lab(admin, names=("Ping", "HTTP"))
    await rule(admin, [mail])
    await all_up(rt, clock, ids)
    t0 = clock.now()
    await _fail(rt, clock, ids, ("Ping", "HTTP"))
    assert box.stages() == ["problem", "problem"] and box.times == [t0, t0]
    assert await incidents(rt) == []
    assert await events(rt, "notification_held") == []


async def test_04_ungrouped_webhook_payload_identical_on_and_off(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    mail = await channel(admin, "mail")
    _, ids = await lab(admin, names=("Ping",))
    await rule(admin, [mail])
    await all_up(rt, clock, ids)
    await feed(rt, clock, ids["Ping"], DOWN)
    await feed(rt, clock, ids["Ping"], UP)
    on = [p for _, p in box.items]
    box.clear()
    await settings(admin, alert_grouping_enabled=False)
    await feed(rt, clock, ids["Ping"], DOWN)
    await feed(rt, clock, ids["Ping"], UP)
    off = [p for _, p in box.items]

    def norm(p: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in p.items() if k not in ("event_id", "time", "problem_since")}

    assert [norm(p) for p in on] == [norm(p) for p in off] and len(on) == 2
    assert [list(p) for p in on] == [list(p) for p in off]


async def test_05_defaults_without_settings_rows(rt: Runtime, admin: httpx.AsyncClient) -> None:
    async with rt.sessionmaker() as session:  # an upgraded install: the migration writes none
        await session.execute(
            text("DELETE FROM settings WHERE key = ANY(:k)"), {"k": list(grouping.SETTINGS_KEYS)}
        )
        await session.commit()
    s = (await admin.get("/api/settings")).json()
    assert {k: s[k] for k in grouping.SETTINGS_KEYS} == {
        "alert_grouping_enabled": True,
        "alert_grouping_min_sensors": 3,
        "alert_grouping_window_s": 30,
        "alert_grouping_join_max_age_h": 24,
        "alert_grouping_mode": "wait",
        "alert_hold_events_enabled": True,
    }


# ------------------------------------------------------------------ 6 resolution
def test_06_resolve_each_key_on_its_own() -> None:
    glob = {"grouping": True, "min_sensors": 3, "window_s": 30, "join_max_age_h": 24}
    off = {"grouping": "off", "min_sensors": None, "window_s": 10, "join_max_age_h": None}
    on = {"grouping": "on", "min_sensors": None, "window_s": None, "join_max_age_h": None}
    inh = {"grouping": "inherit", "min_sensors": None, "window_s": None, "join_max_age_h": None}
    parent = Level("group", 1, "Site", {**inh, "min_sensors": 5, "join_max_age_h": 0})
    group = Level("group", 2, "Rack", off)
    dev = Level("device", 9, "core-sw", on)
    e = grouping.resolve([dev, group, parent], glob, 4)
    assert e.grouping.out() == {"value": True, "source": "device", "source_id": 9,
                                "source_name": "core-sw"}  # fmt: skip
    assert (e.min_sensors.value, e.min_sensors.source, e.min_sensors.source_name) == (
        5,
        "group",
        "Site",
    )
    assert (e.window_s.value, e.window_s.source_id) == (10, 2)
    assert (e.join_max_age_h.value, e.join_max_age_h.source) == (0, "group")
    assert e.too_few_sensors and not e.effective  # 4 < 5
    e2 = grouping.resolve([Level("device", 9, "d", inh), group], glob, 9)
    assert e2.grouping.value is False and e2.grouping.source == "group" and not e2.effective
    e3 = grouping.resolve([], glob, 3)
    assert e3.effective and all(getattr(e3, k).source == "global" for k in grouping.KEYS)
    # the same algorithm as the 1.7.0 noise overrides
    assert inherited.resolve([dev], {"grouping": inherited.MODE}, {"grouping": False})[
        "grouping"
    ].value


async def test_06_effective_in_the_api(rt: Runtime, admin: httpx.AsyncClient) -> None:
    root = (await admin.get("/api/groups", params={"parent_id": "root"})).json()["items"][0]
    r = await admin.post(
        "/api/groups",
        json={"name": "Site", "parent_id": root["id"], "alert_grouping": {"min_sensors": 2}},
    )
    site = r.json()
    assert site["alert_grouping"] == {
        "grouping": "inherit", "min_sensors": 2, "window_s": None, "join_max_age_h": None
    }  # fmt: skip
    assert site["effective_alert_grouping"]["too_few_sensors"] is False
    d, _ = await lab(admin, names=("Ping",), group_id=site["id"])
    d = (await admin.get(f"/api/devices/{d['id']}")).json()
    eff = d["effective_alert_grouping"]
    assert eff["min_sensors"] == {"value": 2, "source": "group", "source_id": site["id"],
                                  "source_name": "Site"}  # fmt: skip
    assert eff["window_s"]["source"] == "global" and eff["grouping"]["value"] is True
    assert eff["too_few_sensors"] is True and eff["effective"] is False
    await make_sensor(admin, d["id"], "ping", name="P2")
    d = (await admin.get(f"/api/devices/{d['id']}")).json()
    assert d["effective_alert_grouping"]["effective"] is True


# ------------------------------------------------------------------ 49-56 composition
async def _window(admin: httpx.AsyncClient, device_id: int, start: datetime, end: datetime) -> int:
    r = await admin.post(
        "/api/maintenance-windows",
        json={
            "name": "Night works",
            "scope": "device",
            "device_id": device_id,
            "kind": "once",
            "starts_at": _z(start),
            "ends_at": _z(end),
        },
    )
    assert r.status_code == 201, r.text
    return int(r.json()["id"])


async def test_49_t9_maintenance_during_window_then_after(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    mail = await channel(admin, "mail")
    dev, ids = await lab(admin)
    await rule(admin, [mail])
    await all_up(rt, clock, ids)
    await _fail(rt, clock, ids, T3)
    now = clock.now()
    await _window(admin, dev["id"], now + timedelta(seconds=10), now + timedelta(minutes=10))
    await rt.maintenance.reload()
    await tick(rt, clock, 30)
    assert box.items == []
    [inc] = await incidents(rt)
    assert (inc["state"], inc["close_reason"]) == ("released", "maintenance")
    for n in T3:
        [row] = await state(rt, ids[n])
        assert row["maintenance_suppressed"] and row["hold_reason"] == "maintenance"
        assert row["incident_id"] is None
    held = [e for e in await events(rt, "notification_held") if e["hold_reason"] == "maintenance"]
    assert len(held) == 3 and held[0]["hold_until"] == now + timedelta(minutes=10)
    await tick(rt, clock, 600)  # the window ends -> re-armed -> a new incident, W
    await rt.drain()
    assert box.items == []
    old, new = await incidents(rt)
    assert new["state"] in ("open", "growing")
    await tick(rt, clock, 30)
    [p] = box.incident("incident_problem")
    assert p["after_maintenance"] is True


async def test_50_notified_incident_in_maintenance(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    mail, oncall = await channel(admin, "mail"), await channel(admin, "oncall")
    dev, ids = await lab(admin)
    await rule(
        admin, [mail], repeat_every_s=300, escalation_after_s=120, escalation_channel_ids=[oncall]
    )
    await all_up(rt, clock, ids)
    await _fail(rt, clock, ids, ("Port1", "HTTP", "Port2"))
    await tick(rt, clock, 30)
    box.clear()
    now = clock.now()
    await _window(admin, dev["id"], now - timedelta(seconds=1), now + timedelta(hours=1))
    await rt.maintenance.reload()
    await feed(rt, clock, ids["Ping"], DOWN)  # would trigger the update
    await tick(rt, clock, 400)
    assert box.items == []  # no escalation / reminder / update
    for n in ("Port1", "HTTP", "Port2", "Ping"):
        await feed(rt, clock, ids[n], UP)
    assert box.stages() == ["incident_recovery"]  # recovery sent in maintenance


async def test_51_maintenance_not_known_yet_decision_waits(
    rt: Runtime,
    admin: httpx.AsyncClient,
    clock: FakeClock,
    box: Box,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from netmon.services.maintenance import MaintenanceTracker

    mail = await channel(admin, "mail")
    _, ids = await lab(admin)
    await rule(admin, [mail])
    await all_up(rt, clock, ids)
    await _fail(rt, clock, ids, T3)
    monkeypatch.setattr(MaintenanceTracker, "initialized", property(lambda self: False))
    clock.advance(60)
    await rt.drain()
    assert box.items == []
    assert (await incidents(rt))[0]["state"] == "growing"  # stays due
    monkeypatch.undo()
    await rt.drain()
    assert box.stages() == ["incident_problem"]


async def _parent_child(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock
) -> tuple[int, dict[str, int], int]:
    from tests.test_2b_alerts import RecordingScheduler

    mail = await channel(admin, "mail")
    gw = await make_device(admin, name="gw", host="10.2.0.1")
    gp = await make_sensor(admin, gw["id"], "ping", name="Ping", interval_s=30)
    _, ids = await lab(admin, dependency={"mode": "device", "device_id": gw["id"]})
    await rule(admin, [mail])
    rt.scheduler = RecordingScheduler()  # type: ignore[assignment]
    await feed(rt, clock, gp["id"], UP)
    await all_up(rt, clock, ids)
    clock.advance(5)
    return int(gp["id"]), ids, mail


async def test_52_53_parent_down_during_window_and_child_hold_first(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    gp, ids, _ = await _parent_child(rt, admin, clock)
    try:
        t0 = clock.now()
        await _fail(rt, clock, ids, T3)
        assert await incidents(rt) == []  # 53: the dependency hold comes first
        [row] = await state(rt, ids["Ping"])
        assert row["hold_reason"] == "dependency" and row["due_at"] > t0
        held = await events(rt, "notification_held")
        assert {e["hold_reason"] for e in held} == {"dependency"}
        assert held[0]["message"].startswith('Notification held: waiting for parent device "gw"')
        await tick(rt, clock, (row["due_at"] - t0).total_seconds())
        [inc] = await incidents(rt)
        assert inc["opened_at"] == row["due_at"]
        await feed(rt, clock, gp, DOWN)  # 52: the children turn unreachable
        await tick(rt, clock, 30)
        assert [x for x in box.log() if x[2] != gp] == []  # (gw's own Ping alerts)
        [inc] = await incidents(rt)
        assert (inc["state"], inc["close_reason"]) == ("released", "no_members")
    finally:
        rt.scheduler = None


async def test_54_notified_incident_parent_down_members_suspended(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    gp, ids, _ = await _parent_child(rt, admin, clock)
    try:
        await _fail(rt, clock, ids, T3)
        await tick(rt, clock, 61)
        await tick(rt, clock, 30)
        assert box.stages() == ["incident_problem"]
        box.clear()
        await feed(rt, clock, gp, DOWN)  # (gw's own Ping alerts are not looked at)
        for n in T3:
            assert (await state(rt, ids[n]))[0]["status"] == "suspended"
        await tick(rt, clock, 60)
        [inc] = await incidents(rt)
        assert inc["state"] == "notified"
        await feed(rt, clock, gp, UP)
        for n in T3:
            await feed(rt, clock, ids[n], UP)
        await tick(rt, clock, 1)
        assert [p["stage"] for _, p in box.items if p.get("event") == "device.incident"] == [
            "incident_recovery"
        ]
        assert [x for x in box.log() if not x[1].startswith("incident") and x[2] != gp] == []
    finally:
        rt.scheduler = None


async def test_55_flapping_rows_never_members_rearmed_rows_join(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    mail = await channel(admin, "mail")
    _, ids = await lab(admin)
    await rule(admin, [mail])
    await all_up(rt, clock, ids)
    flap = rt.flapping
    assert flap is not None
    flap.suppressed_sensors.add(ids["HTTP"])
    try:
        await _fail(rt, clock, ids, T3)
        [row] = await state(rt, ids["HTTP"])
        assert row["flap_suppressed"] and row["hold_reason"] == "flapping"
        held = [e for e in await events(rt, "notification_held") if e["hold_reason"] == "flapping"]
        assert len(held) == 1 and held[0]["hold_until"] is None
        await feed(rt, clock, ids["Port2"], DOWN)
        await tick(rt, clock, 30)
        [inc] = await incidents(rt)
        assert ids["HTTP"] not in await members(rt, inc["id"])
        box.clear()
    finally:
        flap.suppressed_sensors.discard(ids["HTTP"])
    await rt.alerts.left_flapping([ids["HTTP"]])
    await rt.drain()
    assert box.items == []  # joins the notified incident silently
    assert (await members(rt, inc["id"]))[ids["HTTP"]]["role"] == "joined"
    # held in a collecting incident: the grouped message carries "after flapping"
    _, b = await lab(admin, name="b", host="10.0.0.9")
    await all_up(rt, clock, b)
    flap.suppressed_sensors.add(b["Ping"])
    try:
        await _fail(rt, clock, b, T3)
    finally:
        flap.suppressed_sensors.discard(b["Ping"])
    await feed(rt, clock, b["Port2"], DOWN)
    await rt.alerts.left_flapping([b["Ping"]])
    await rt.drain()
    await tick(rt, clock, 30)
    [p] = box.incident("incident_problem")
    assert p["after_flapping"] is True


async def test_56_noise_hidden_changes_drive_membership(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    mail = await channel(admin, "mail")
    _, ids = await lab(admin)
    await rule(admin, [mail], delay_s=60)
    await all_up(rt, clock, ids)
    await feed(rt, clock, ids["CPU"], DOWN)  # a blip the debounce hides
    await tick(rt, clock, 10)
    await feed(rt, clock, ids["CPU"], UP)
    hidden = await q(rt, "SELECT noise FROM events WHERE kind = 'notification_held'")
    assert [h["noise"] for h in hidden] == ["debounced"]
    r = await admin.get("/api/events", params={"kind": "notification_held"})
    assert r.json()["total"] == 0  # hidden with its blip
    for n in T3:  # pending (debounce) changes still drive the engine
        await feed(rt, clock, ids[n], DOWN)
    r = await admin.get("/api/events", params={"kind": "notification_held"})
    assert r.json()["total"] == 0  # still in their debounce hold
    for n in T3:  # the next checks confirm: shown, and their held rows with them
        await feed(rt, clock, ids[n], DOWN)
    r = await admin.get("/api/events", params={"kind": "notification_held"})
    assert r.json()["total"] == 3
    await tick(rt, clock, 60)
    await tick(rt, clock, 30)
    assert box.stages() == ["incident_problem"]
    for kind in ("alert_grouped", "notification_sent"):
        r = await admin.get("/api/events", params={"kind": kind})
        assert r.json()["total"] >= 1, kind


# ------------------------------------------------------------------ 63-68 restart
async def _restart(rt: Runtime, box: Box) -> AlertEngine:
    """A new engine on the same database (the in-memory send log is gone)."""
    await rt.alerts.stop()
    eng = AlertEngine(rt)
    eng.sender = box
    rt.alerts = eng
    return eng


async def test_63_64_restart_mid_window(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    old = rt.alerts
    mail = await channel(admin, "mail")
    _, ids = await lab(admin)
    await rule(admin, [mail])
    await all_up(rt, clock, ids)
    t0 = clock.now()
    await _fail(rt, clock, ids, T3)
    try:
        eng = await _restart(rt, box)
        eng.start()
        await tick(rt, clock, 10)
        assert box.items == []
        await tick(rt, clock, 20)
        assert box.stages() == ["incident_problem"] and box.times == [t0 + timedelta(seconds=30)]
        # 64: decide_at passed while stopped -> decided right after start
        _, b = await lab(admin, name="b", host="10.0.0.8")
        await all_up(rt, clock, b)
        await _fail(rt, clock, b, T3)
        eng2 = await _restart(rt, box)
        clock.advance(300)
        eng2.start()
        await rt.drain()
        assert box.stages() == ["incident_problem"] * 2
        await eng2.stop()
    finally:
        await rt.alerts.stop()
        rt.alerts = old
        old.start()


async def _claim_only(rt: Runtime) -> None:
    """A pass that crashed after its claim (in-flight markers committed, nothing sent)."""
    eng = rt.alerts
    async with eng._lock:  # noqa: SLF001
        await eng._claim(rt.maintenance)  # noqa: SLF001


async def test_65_crash_after_the_claim_resends_the_grouped_message(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    mail = await channel(admin, "mail")
    _, ids = await lab(admin)
    await rule(admin, [mail])
    await all_up(rt, clock, ids)
    await _fail(rt, clock, ids, T3)
    await rt.alerts.stop()
    try:
        clock.advance(30)
        await _claim_only(rt)
        [inc] = await incidents(rt)
        assert inc["sending_stage"] == "incident_problem" and inc["state"] == "notified"
        assert await rt.alerts.recover_inflight() == 0  # (rows: counted separately)
        [inc] = await incidents(rt)
        assert inc["state"] == "growing" and inc["sending_since"] is None
        for n in T3:
            [row] = await state(rt, ids[n])
            assert row["incident_hold"] and row["sending_since"] is None
        await rt.alerts.run_once()
    finally:
        rt.alerts.start()
    await rt.drain()
    assert box.stages() == ["incident_problem"]  # once, never individual messages


async def test_66_crash_during_update_and_final(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    mail = await channel(admin, "mail")
    _, ids = await lab(admin)
    await rule(admin, [mail])
    await all_up(rt, clock, ids)
    await _fail(rt, clock, ids, ("Port1", "HTTP", "Port2"))
    await tick(rt, clock, 30)
    box.clear()
    await feed(rt, clock, ids["Ping"], DOWN)
    await rt.alerts.stop()
    try:
        clock.advance(30)
        await _claim_only(rt)
        [inc] = await incidents(rt)
        assert inc["sending_stage"] == "incident_update" and inc["update_sent_at"] is not None
        await rt.alerts.recover_inflight()
        [inc] = await incidents(rt)
        assert inc["update_sent_at"] is None and inc["update_due_at"] is not None
    finally:
        rt.alerts.start()
    await rt.drain()
    assert box.stages() == ["incident_update"]
    box.clear()
    await rt.alerts.stop()
    try:
        from netmon.poller.processor import persist

        for n in ("Ping", "Port1", "HTTP", "Port2"):  # the event path only, no pass
            await persist(rt, ids[n], UP, 1.0, clock.now())
            while pending := [t for t in rt.alerts._tasks if not t.done()]:  # noqa: SLF001
                await asyncio.gather(*pending)
        await _claim_only(rt)
        [inc] = await incidents(rt)
        assert inc["state"] == "recovered" and inc["sending_stage"] == "incident_recovery"
        await rt.alerts.recover_inflight()
        [inc] = await incidents(rt)
        assert inc["state"] == "notified" and inc["closed_at"] is None
    finally:
        rt.alerts.start()
    await rt.drain()
    assert box.stages() == ["incident_recovery"]
    assert (await incidents(rt))[0]["state"] == "recovered"


async def test_67_one_channel_fails(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    mail, tg = await channel(admin, "mail"), await channel(admin, "tg")
    _, ids = await lab(admin)
    await rule(admin, [mail, tg])
    await all_up(rt, clock, ids)
    box.fail = {"tg"}
    await _fail(rt, clock, ids, T3)
    await tick(rt, clock, 30)
    box.fail = set()
    assert box.log() == [("mail", "incident_problem", _ids(ids, *T3))]
    [inc] = await incidents(rt)
    assert inc["notified_channel_ids"] == [mail]
    [fail] = await events(rt, "notification")
    assert fail["incident_id"] == inc["id"] and "boom" in fail["message"]
    await tick(rt, clock, 60)
    assert len(box.items) == 1  # no retry
    await feed(rt, clock, ids["Port2"], DOWN)  # joiner: individual alert on tg
    assert box.log()[1:] == [("tg", "problem", ids["Port2"])]
    box.clear()
    for n in (*T3, "Port2"):
        await feed(rt, clock, ids[n], UP)
    assert sorted(box.log()) == [
        ("mail", "incident_recovery", _ids(ids, *T3, "Port2")),
        ("tg", "recovery", ids["Port2"]),
    ]


async def test_68_every_channel_fails(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    mail = await channel(admin, "mail")
    _, ids = await lab(admin)
    await rule(admin, [mail])
    await all_up(rt, clock, ids)
    box.fail = {"mail"}
    await _fail(rt, clock, ids, T3)
    await tick(rt, clock, 30)
    box.fail = set()
    for n in T3:
        [row] = await state(rt, ids[n])
        assert row["primary_sent_at"] is None and row["notified_channel_ids"] == []
    for n in T3:  # a never-notified problem: recovering sends nothing
        await feed(rt, clock, ids[n], UP)
        assert await state(rt, ids[n]) == []
    assert box.items == []


# ------------------------------------------------------------------ 69-72 toggles, lifecycle
async def test_69_global_switch_off_during_window(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    mail = await channel(admin, "mail")
    _, ids = await lab(admin)
    await rule(admin, [mail])
    await all_up(rt, clock, ids)
    await _fail(rt, clock, ids, T3)
    await settings(admin, alert_grouping_enabled=False)
    await rt.drain()
    assert box.stages() == ["problem"] * 3
    [inc] = await incidents(rt)
    assert (inc["state"], inc["close_reason"]) == ("released", "grouping_off")


async def test_69b_notified_incident_finishes_after_switch_off(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    mail = await channel(admin, "mail")
    _, ids = await lab(admin)
    await rule(admin, [mail])
    await all_up(rt, clock, ids)
    await _fail(rt, clock, ids, T3)
    await tick(rt, clock, 30)
    await settings(admin, alert_grouping_enabled=False)
    await rt.drain()
    [inc] = await incidents(rt)
    assert inc["state"] == "notified" and not inc["accepting"]
    box.clear()
    await feed(rt, clock, ids["Port2"], DOWN)  # no new member: individual
    assert box.log() == [("mail", "problem", ids["Port2"])]
    for n in T3:
        await feed(rt, clock, ids[n], UP)
    assert box.stages()[-1] == "incident_recovery"


async def test_70_override_off_and_moves_release(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    mail = await channel(admin, "mail")
    root = (await admin.get("/api/groups", params={"parent_id": "root"})).json()["items"][0]
    off = (
        await admin.post(
            "/api/groups",
            json={"name": "Off", "parent_id": root["id"], "alert_grouping": {"grouping": "off"}},
        )
    ).json()["id"]
    a, ida = await lab(admin, name="a", host="10.0.1.1")
    b, idb = await lab(admin, name="b", host="10.0.1.2")
    c, idc = await lab(admin, name="c", host="10.0.1.3")
    await rule(admin, [mail])
    for ids in (ida, idb, idc):
        await all_up(rt, clock, ids)
        await _fail(rt, clock, ids, T3)
    r = await admin.patch(f"/api/devices/{a['id']}", json={"alert_grouping": {"grouping": "off"}})
    assert r.status_code == 200, r.text
    await rt.drain()
    assert box.stages() == ["problem"] * 3
    r = await admin.patch(f"/api/devices/{b['id']}", json={"group_id": off})
    assert r.status_code == 200, r.text
    await rt.drain()
    assert box.stages() == ["problem"] * 6
    r = await admin.post("/api/tree/move", json={"device_ids": [c["id"]], "target_group_id": off})
    assert r.status_code == 200, r.text
    await rt.drain()
    assert box.stages() == ["problem"] * 9
    assert {i["close_reason"] for i in await incidents(rt)} == {"grouping_off"}


async def test_71_settings_changed_during_incident_snapshot_used(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    mail = await channel(admin, "mail")
    _, ids = await lab(admin)
    await rule(admin, [mail])
    await all_up(rt, clock, ids)
    await _fail(rt, clock, ids, ("Ping", "Port1"))
    await settings(
        admin,
        alert_grouping_min_sensors=2,
        alert_grouping_window_s=200,
        alert_grouping_join_max_age_h=1,
    )
    await rt.drain()
    await tick(rt, clock, 30)  # decided with N 3 / W 30 of the opening
    assert box.stages() == ["problem", "problem"]
    [inc] = await incidents(rt)
    assert (inc["min_sensors"], inc["window_s"], inc["join_max_age_s"]) == (3, 30, 86400)


async def test_72_rule_sensor_device_deleted_mid_incident(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    mail = await channel(admin, "mail")
    dev, ids = await lab(admin)
    await rule(admin, [mail])
    extra = await rule(admin, [mail], name="Port2", sensor_id=ids["Port2"])
    await all_up(rt, clock, ids)
    await _fail(rt, clock, ids, (*T3, "Port2"))
    await tick(rt, clock, 30)
    [inc] = await incidents(rt)
    box.clear()
    r = await admin.delete(f"/api/sensors/{ids['HTTP']}")
    assert r.status_code == 204
    detail = (await admin.get(f"/api/device-incidents/{inc['id']}")).json()
    gone = next(m for m in detail["members"] if m["sensor_id"] == ids["HTTP"])
    assert gone["exists"] is False and gone["status"] is None
    r = await admin.delete(f"/api/alert-rules/{extra['id']}")
    assert r.status_code == 204
    for n in ("Ping", "Port1", "Port2"):
        await feed(rt, clock, ids[n], UP)
    [inc] = await incidents(rt)
    assert inc["state"] == "recovered"  # HTTP dropped (deleted), the others recovered
    # every member dropped -> closed `no_members` silently; a device delete cascades
    _, b = await lab(admin, name="b", host="10.0.2.2")
    await all_up(rt, clock, b)
    all_rule = (await admin.get("/api/alert-rules")).json()["items"]
    await _fail(rt, clock, b, T3)
    await tick(rt, clock, 30)
    box.clear()
    for n in T3:  # every member deleted: closed `no_members` silently
        r = await admin.delete(f"/api/sensors/{b[n]}")
        assert r.status_code == 204
    await rt.drain()
    incs = await incidents(rt)
    assert incs[-1]["close_reason"] == "no_members" and box.items == []
    assert all_rule
    r = await admin.delete(f"/api/devices/{dev['id']}")
    assert r.status_code == 204
    assert len(await incidents(rt)) == 1


# ------------------------------------------------------------------ 74 migration
@pytest.mark.parametrize("mode", ["timescale", "fallback"])
async def test_74_migration_up_down_up(mode: str, rt: Runtime) -> None:
    from tests.test_migrations import _alembic

    assert TEST_DATABASE_URL
    if mode == "timescale" and rt.settings.netmon_disable_timescale:
        pytest.skip("suite runs in forced fallback mode")
    head = migration_head()  # read from the scripts, never hard-coded
    from alembic.script import ScriptDirectory

    from netmon.db.migrate import _alembic_config

    sc = ScriptDirectory.from_config(_alembic_config()).get_revision("0023")
    down = str(sc.down_revision)
    name = f"netmon_test_mg_{secrets.token_hex(3)}"
    admin = await asyncpg.connect(_plain(TEST_DATABASE_URL))
    await admin.execute(f'CREATE DATABASE "{name}"')
    engine = make_engine(db_url_for(name).replace("postgresql://", "postgresql+asyncpg://"))
    url = db_url_for(name)

    async def snapshot(conn: asyncpg.Connection) -> list[Any]:
        cols = await conn.fetch(
            "SELECT table_name, column_name, data_type, column_default, is_nullable "
            "FROM information_schema.columns WHERE table_schema = 'public' ORDER BY 1, 2"
        )
        cons = await conn.fetch(
            "SELECT conrelid::regclass::text AS t, conname, pg_get_constraintdef(oid) AS d "
            "FROM pg_constraint WHERE connamespace = 'public'::regnamespace ORDER BY 1, 2"
        )
        idx = await conn.fetch(
            "SELECT tablename, indexname, indexdef FROM pg_indexes WHERE schemaname = 'public' "
            "ORDER BY 1, 2"
        )
        trg = await conn.fetch("SELECT tgname FROM pg_trigger WHERE NOT tgisinternal ORDER BY 1")
        return [list(map(dict, x)) for x in (cols, cons, idx, trg)]

    try:
        async with engine.connect() as c:
            await c.run_sync(lambda s: _alembic(s, "upgrade", down))
            await c.commit()
        enabled = await timescale.bootstrap(engine, 90, disabled=(mode == "fallback"))
        if mode == "timescale" and not enabled:
            pytest.skip("TimescaleDB not available")
        conn = await asyncpg.connect(_plain(url))
        try:
            before = await snapshot(conn)
        finally:
            await conn.close()
        await run_migrations(engine)
        conn = await asyncpg.connect(_plain(url))
        try:
            assert await conn.fetchval("SELECT version_num FROM alembic_version") == head
            check = await conn.fetchval(
                "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                "WHERE conname = 'events_kind_check'"
            )
            for kind in ("sensor_flapping", "alert_grouped", "notification_held", "status_change",
                         "notification_sent", "new_device", "config_change"):  # fmt: skip
                assert f"'{kind}'" in check, kind
            # no rows written (but 0028's secrets_plaintext_removed)
            assert (
                await conn.fetchval(
                    "SELECT count(*) FROM settings WHERE key <> 'secrets_plaintext_removed'"
                )
                == 0
            )
            gid = await conn.fetchval("INSERT INTO groups (name) VALUES ('g') RETURNING id")
            did = await conn.fetchval(
                "INSERT INTO devices (group_id, name, host) VALUES ($1, 'd', 'h') RETURNING id", gid
            )
            sid = await conn.fetchval(
                "INSERT INTO sensors (device_id, name, type, config) "
                "VALUES ($1, 's', 'ping', '{}') RETURNING id",
                did,
            )
            rid = await conn.fetchval(
                "INSERT INTO alert_rules (name, on_statuses) VALUES ('r', '{down}') RETURNING id"
            )
            iid = await conn.fetchval(
                "INSERT INTO device_incidents (device_id, state, min_sensors, window_s, "
                "join_max_age_s, opened_at, decide_at, problem_since) "
                "VALUES ($1, 'open', 3, 30, 86400, now(), now(), now()) RETURNING id",
                did,
            )
            await conn.execute(
                "INSERT INTO alert_state (rule_id, sensor_id, status, problem_since, incident_id, "
                "incident_hold, hold_reason) VALUES ($1, $2, 'down', now(), $3, true, "
                "'grouping_window')",
                rid,
                sid,
                iid,
            )
            ev = await conn.fetchval(
                "INSERT INTO events (kind, sensor_id, new_status, noise) "
                "VALUES ('status_change', $1, 'down', 'pending') RETURNING id",
                sid,
            )
            await conn.execute(
                "INSERT INTO events (kind, sensor_id, cause_event_id, hold_reason, noise) "
                "VALUES ('notification_held', $1, $2, 'rule_delay', 'pending')",
                sid,
                ev,
            )
            await conn.execute("UPDATE events SET noise = 'debounced' WHERE id = $1", ev)
            assert (
                await conn.fetchval("SELECT noise FROM events WHERE kind = 'notification_held'")
                == "debounced"
            )  # the held row follows its cause (trigger)
            with pytest.raises(asyncpg.CheckViolationError):
                await conn.execute("UPDATE groups SET alert_grouping_window_s = 301")
            with pytest.raises(asyncpg.UniqueViolationError):
                await conn.execute(
                    "INSERT INTO device_incidents (device_id, state, min_sensors, window_s, "
                    "join_max_age_s, opened_at, problem_since) "
                    "VALUES ($1, 'open', 3, 30, 0, now(), now())",
                    did,
                )
        finally:
            await conn.close()
        async with engine.connect() as c:
            await c.run_sync(lambda s: _alembic(s, "downgrade", down))
            await c.commit()
        conn = await asyncpg.connect(_plain(url))
        try:
            assert await conn.fetchval("SELECT version_num FROM alembic_version") == down
            # held rows were released for the older release
            assert await conn.fetchval("SELECT due_at IS NOT NULL FROM alert_state") is True
            assert (
                await conn.fetchval("SELECT count(*) FROM events WHERE kind = 'notification_held'")
                == 0
            )
            await conn.execute("DELETE FROM alert_state")
            await conn.execute("DELETE FROM events")
            await conn.execute("DELETE FROM alert_rules")
            await conn.execute("DELETE FROM sensors")
            await conn.execute("DELETE FROM devices")
            await conn.execute("DELETE FROM groups")
            assert await snapshot(conn) == before  # identical schema after the downgrade
        finally:
            await conn.close()
        await run_migrations(engine)  # up again
        conn = await asyncpg.connect(_plain(url))
        try:
            assert await conn.fetchval("SELECT version_num FROM alembic_version") == head
        finally:
            await conn.close()
    finally:
        await engine.dispose()
        await admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        await admin.close()


# ------------------------------------------------------------------ 77 retention
async def test_77_retention_deletes_closed_incidents(rt: Runtime, admin: httpx.AsyncClient) -> None:
    from netmon.services import retention

    d = await make_device(admin, name="r", host="10.0.9.9")
    async with rt.sessionmaker() as session:
        for closed in ("now() - interval '400 days'", "now() - interval '1 day'", "NULL"):
            state_ = "'released'" if closed != "NULL" else "'notified'"
            reason = "'no_members'" if closed != "NULL" else "NULL"
            accepting = "false"
            iid = (
                await session.execute(
                    text(
                        "INSERT INTO device_incidents (device_id, state, close_reason, accepting, "
                        "min_sensors, window_s, join_max_age_s, opened_at, problem_since, "
                        f"closed_at) VALUES (:d, {state_}, {reason}, {accepting}, 3, 30, 0, "
                        f"now(), now(), {closed}) RETURNING id"
                    ),
                    {"d": d["id"]},
                )
            ).scalar()
            await session.execute(
                text(
                    "INSERT INTO device_incident_members (incident_id, sensor_id, sensor_name, "
                    "sensor_type, role, joined_at, status, problem_since) "
                    "VALUES (:i, 1, 's', 'ping', 'grouped', now(), 'down', now())"
                ),
                {"i": iid},
            )
        await session.commit()
    out = await retention.run_once(rt)
    assert out["device_incidents"] == 1
    left = await q(rt, "SELECT closed_at FROM device_incidents ORDER BY id")
    assert len(left) == 2
    assert len(await q(rt, "SELECT 1 FROM device_incident_members")) == 2
