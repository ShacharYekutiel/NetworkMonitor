"""[grouping] Per-device alert grouping, the engine (release 1.8.0; alert-grouping.md § Backend
test list items 7-46). A FakeClock drives the real alert engine (no wall-clock sleeps); the
numbers in the test names are the items of the test list."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.clock import FakeClock
from netmon.runtime import Runtime
from netmon.services import alert_grouping as grouping
from tests.conftest import requires_db
from tests.grouping_helpers import (
    DOWN,
    UP,
    WARN,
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


async def _fail(rt: Runtime, clock: FakeClock, ids: dict[str, int], names: tuple[str, ...]) -> None:
    for n in names:
        await feed(rt, clock, ids[n], DOWN)


def _ids(ids: dict[str, int], *names: str) -> tuple[int, ...]:
    return tuple(sorted(ids[n] for n in names))


async def _grouped_t1(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box, **rule_kw: Any
) -> tuple[dict[str, int], int, int]:
    """Device core-sw (Ping, Port1, HTTP, Port2, CPU), rule All -> mail + tg; Ping, Port1 and
    HTTP fail within W; the grouped message is sent. Returns (ids, mail, tg)."""
    mail, tg = await channel(admin, "mail"), await channel(admin, "tg")
    _, ids = await lab(admin)
    await rule(admin, [mail, tg], **rule_kw)
    await all_up(rt, clock, ids)
    await _fail(rt, clock, ids, T3)
    if rule_kw.get("delay_s"):
        await tick(rt, clock, int(rule_kw["delay_s"]))
    await tick(rt, clock, 30)
    assert box.stages() == ["incident_problem", "incident_problem"], box.log()
    box.clear()
    return ids, mail, tg


# ------------------------------------------------------------------ WAIT / window
async def test_07_t1_three_sensors_one_message_per_channel(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    mail, tg = await channel(admin, "mail"), await channel(admin, "tg")
    _, ids = await lab(admin)
    await rule(admin, [mail, tg], repeat_every_s=600)
    await all_up(rt, clock, ids)
    t0 = clock.now()
    await feed(rt, clock, ids["Ping"], DOWN)
    [inc] = await incidents(rt)
    assert inc["state"] == "open" and inc["decide_at"] == t0 + timedelta(seconds=30)
    assert (inc["min_sensors"], inc["window_s"], inc["join_max_age_s"]) == (3, 30, 86400)
    await tick(rt, clock, 8)
    await feed(rt, clock, ids["Port1"], DOWN)
    await tick(rt, clock, 7)
    await feed(rt, clock, ids["HTTP"], DOWN)
    [inc] = await incidents(rt)
    assert inc["state"] == "growing"
    await tick(rt, clock, 14)
    assert box.items == []
    await tick(rt, clock, 1)
    want = _ids(ids, *T3)
    assert sorted(box.log()) == [
        ("mail", "incident_problem", want),
        ("tg", "incident_problem", want),
    ]
    assert box.times == [t0 + timedelta(seconds=30)] * 2
    p = box.incident()[0]
    assert p["incident"]["kind"] == "probably_down" and p["event"] == "device.incident"
    [inc] = await incidents(rt)
    assert inc["state"] == "notified" and inc["notified_channel_ids"] == sorted([mail, tg])
    assert inc["notified_at"] == clock.now() and inc["kind"] == "probably_down"
    assert len(await events(rt, "alert_grouped")) == 3
    sent = await events(rt, "notification_sent")
    assert len(sent) == 1 and sent[0]["incident_id"] == inc["id"]
    assert sent[0]["sensor_id"] is None and sent[0]["device_name"] == "core-sw"
    assert sent[0]["message"].startswith(f"Sent DEVICE PROBABLY DOWN (incident #{inc['id']}, 3")
    for name in T3:
        [row] = await state(rt, ids[name])
        assert row["notified_channel_ids"] == sorted([mail, tg])
        assert row["primary_sent_at"] == clock.now()
        assert row["next_reminder_at"] == clock.now() + timedelta(seconds=600)
        assert row["hold_reason"] is None and not row["incident_hold"]
        assert row["incident_id"] == inc["id"] and row["sending_since"] is None
    mem = await members(rt, inc["id"])
    assert {m["role"] for m in mem.values()} == {"grouped"}
    assert all(m["incident_channel_ids"] == sorted([mail, tg]) for m in mem.values())
    assert all(m["recovery_channel_ids"] == sorted([mail, tg]) for m in mem.values())


async def test_08_two_sensors_released_individually(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    mail = await channel(admin, "mail")
    _, ids = await lab(admin)
    await rule(admin, [mail])
    await all_up(rt, clock, ids)
    t0 = clock.now()
    await _fail(rt, clock, ids, ("Ping", "Port1"))
    await tick(rt, clock, 30)
    assert sorted(box.log()) == sorted(
        [("mail", "problem", ids["Ping"]), ("mail", "problem", ids["Port1"])]
    )
    assert box.times == [t0 + timedelta(seconds=30)] * 2
    assert all(p["event"] == "sensor.status_changed" and "incident" not in p for _, p in box.items)
    [inc] = await incidents(rt)
    assert (inc["state"], inc["close_reason"], inc["accepting"]) == (
        "released",
        "below_threshold",
        False,
    )
    assert {m["role"] for m in (await members(rt, inc["id"])).values()} == {"released"}
    [row] = await state(rt, ids["Ping"])
    assert row["incident_id"] is None and row["primary_sent_at"] is not None


async def test_09_single_sensor_gets_todays_payload_w_later(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    mail = await channel(admin, "mail")
    _, ids = await lab(admin)
    await rule(admin, [mail])
    await all_up(rt, clock, ids)
    t0 = clock.now()
    await feed(rt, clock, ids["HTTP"], DOWN)
    await tick(rt, clock, 29)
    assert box.items == []
    await tick(rt, clock, 1)
    assert box.log() == [("mail", "problem", ids["HTTP"])]
    assert box.times == [t0 + timedelta(seconds=30)]
    p = box.items[0][1]
    assert list(p) == [
        "event", "stage", "after_maintenance", "after_flapping", "problem_since", "event_id",
        "time", "old_status", "new_status", "message", "sensor", "device", "group", "rule",
        "url", "ack_url",
    ]  # fmt: skip


async def test_09b_released_payload_equals_the_ungrouped_one(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    """QA 1.8.0 (E2E spec 108 test 45): a row released at the decision was held (due_at NULL),
    so the pass did not claim it; its payload must still carry its status-change event
    (`old_status`, the event's `time` and `message`) exactly as the same alert without grouping."""
    mail = await channel(admin, "mail")
    _, ids = await lab(admin)
    await rule(admin, [mail])
    await all_up(rt, clock, ids)
    await feed(rt, clock, ids["HTTP"], DOWN)
    [ev] = [
        e
        for e in await events(rt, "status_change")
        if e["sensor_id"] == ids["HTTP"] and e["new_status"] == "down"
    ]
    await tick(rt, clock, 30)
    [(_, held)] = box.items
    box.clear()
    # the same failure on the same device with grouping off: today's flow, sent at once
    await feed(rt, clock, ids["HTTP"], UP)
    await tick(rt, clock, 1)
    box.clear()
    await settings(admin, alert_grouping_enabled=False)
    await feed(rt, clock, ids["HTTP"], DOWN)
    [ev2] = [
        e
        for e in await events(rt, "status_change")
        if e["sensor_id"] == ids["HTTP"] and e["new_status"] == "down" and e["id"] != ev["id"]
    ]
    [(_, off)] = box.items
    assert held["old_status"] == off["old_status"] == "up"
    assert held["message"] == off["message"] == "Host unreachable"
    assert held["event_id"] == ev["id"] and off["event_id"] == ev2["id"]
    assert held["time"] == ev["time"].strftime("%Y-%m-%dT%H:%M:%SZ")
    strip = ("event_id", "time", "problem_since")
    assert {k: v for k, v in held.items() if k not in strip} == {
        k: v for k, v in off.items() if k not in strip
    }
    assert list(held) == list(off)


async def test_10_member_recovers_within_window(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    mail = await channel(admin, "mail")
    _, ids = await lab(admin)
    await rule(admin, [mail])
    await all_up(rt, clock, ids)
    await _fail(rt, clock, ids, T3)
    assert (await incidents(rt))[0]["state"] == "growing"
    await tick(rt, clock, 5)
    await feed(rt, clock, ids["HTTP"], UP)
    assert await state(rt, ids["HTTP"]) == []
    assert (await incidents(rt))[0]["state"] == "open"  # a member left: below N
    await tick(rt, clock, 25)
    assert sorted(box.log()) == sorted(
        [("mail", "problem", ids["Ping"]), ("mail", "problem", ids["Port1"])]
    )
    [inc] = await incidents(rt)
    assert inc["close_reason"] == "below_threshold"
    assert (await members(rt, inc["id"]))[ids["HTTP"]]["role"] == "left"


async def test_10b_count_drops_growing_to_open(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    mail = await channel(admin, "mail")
    _, ids = await lab(admin)
    await rule(admin, [mail])
    await all_up(rt, clock, ids)
    await _fail(rt, clock, ids, T3)
    await feed(rt, clock, ids["HTTP"], UP)
    await feed(rt, clock, ids["Port2"], DOWN)  # a new held member: recount -> 3 again
    assert (await incidents(rt))[0]["state"] == "growing"
    await feed(rt, clock, ids["Port2"], UP)
    await feed(rt, clock, ids["CPU"], DOWN)  # 2 valid + CPU = 3
    await feed(rt, clock, ids["CPU"], UP)
    await feed(rt, clock, ids["Port2"], DOWN)
    await feed(rt, clock, ids["Port2"], UP)
    [inc] = await incidents(rt)
    assert inc["state"] == "open"


async def test_11_t5_delay_then_window(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    mail = await channel(admin, "mail")
    _, ids = await lab(admin)
    await rule(admin, [mail], delay_s=60)
    await all_up(rt, clock, ids)
    t0 = clock.now()
    await feed(rt, clock, ids["Ping"], DOWN)
    await tick(rt, clock, 5)
    await feed(rt, clock, ids["Port2"], DOWN)  # blip 12:00:05-12:00:40
    await tick(rt, clock, 5)
    await feed(rt, clock, ids["Port1"], DOWN)
    await tick(rt, clock, 10)
    await feed(rt, clock, ids["HTTP"], DOWN)
    await tick(rt, clock, 20)
    await feed(rt, clock, ids["Port2"], UP)
    assert await incidents(rt) == []
    await tick(rt, clock, 20)  # 12:01:00 Ping due: the incident opens
    [inc] = await incidents(rt)
    assert inc["opened_at"] == t0 + timedelta(seconds=60)
    await tick(rt, clock, 29)
    assert box.items == []
    await tick(rt, clock, 1)
    assert box.log() == [("mail", "incident_problem", _ids(ids, *T3))]
    assert box.times == [t0 + timedelta(seconds=90)]
    assert ids["Port2"] not in await members(rt, inc["id"])


async def test_12_w0_no_wait(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    mail = await channel(admin, "mail")
    _, ids = await lab(admin)
    await settings(admin, alert_grouping_window_s=0)
    await rule(admin, [mail], delay_s=30)
    await all_up(rt, clock, ids)
    # three sensors due in three passes -> three individual messages at T_due, no incident
    for n in T3:
        await feed(rt, clock, ids[n], DOWN)
        await tick(rt, clock, 30)
    assert box.stages() == ["problem"] * 3
    assert await incidents(rt) == []
    assert await events(rt, "notification_held") != []  # the rule delay, not the window
    assert {e["hold_reason"] for e in await events(rt, "notification_held")} == {"rule_delay"}
    for n in T3:
        await feed(rt, clock, ids[n], UP)
    box.clear()
    # three sensors due in one pass -> grouped at once
    t1 = clock.now()
    for n in T3:
        await feed(rt, clock, ids[n], DOWN)
    await tick(rt, clock, 30)
    assert box.log() == [("mail", "incident_problem", _ids(ids, *T3))]
    assert box.times == [t1 + timedelta(seconds=30)]
    assert {e["hold_reason"] for e in await events(rt, "notification_held")} == {"rule_delay"}
    # a later failure joins the notified incident silently
    box.clear()
    await feed(rt, clock, ids["Port2"], DOWN)
    await tick(rt, clock, 30)
    assert box.items == []
    assert len(await events(rt, "alert_grouped")) == 4


async def test_13_escalation_never_before_the_grouped_message(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    mail, esc = await channel(admin, "mail"), await channel(admin, "oncall")
    _, ids = await lab(admin)
    await settings(admin, alert_grouping_window_s=120)
    await rule(admin, [mail], escalation_after_s=60, escalation_channel_ids=[esc])
    await all_up(rt, clock, ids)
    t0 = clock.now()
    await _fail(rt, clock, ids, T3)
    [row] = await state(rt, ids["Ping"])
    assert row["escalation_due_at"] == t0 + timedelta(seconds=120)  # deferred to decide_at
    await tick(rt, clock, 60)
    assert box.items == []
    await tick(rt, clock, 60)
    await tick(rt, clock, 1)
    assert box.stages() == ["incident_problem", "incident_escalation"]
    assert box.log()[1] == ("oncall", "incident_escalation", _ids(ids, *T3))


async def test_14_held_down_to_warning_stays_held(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    mail = await channel(admin, "mail")
    _, ids = await lab(admin)
    await rule(admin, [mail], on_statuses=["down", "warning", "up"])
    await all_up(rt, clock, ids)
    await _fail(rt, clock, ids, T3)
    await tick(rt, clock, 10)
    await feed(rt, clock, ids["HTTP"], WARN)
    [row] = await state(rt, ids["HTTP"])
    assert row["incident_hold"] and row["due_at"] is None and row["status"] == "warning"
    assert row["hold_reason"] == "grouping_window"
    await tick(rt, clock, 20)
    [p] = box.incident("incident_problem")
    item = next(s for s in p["incident"]["sensors"] if s["id"] == ids["HTTP"])
    assert item["status"] == "warning" and item["problem_status"] == "warning"


# ------------------------------------------------------------------ IMMEDIATE
async def test_15_immediate_first_alert_then_summary(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    mail = await channel(admin, "mail")
    _, ids = await lab(admin)
    await rule(admin, [mail], grouping_mode="immediate")
    await all_up(rt, clock, ids)
    t0 = clock.now()
    await feed(rt, clock, ids["Ping"], DOWN)
    assert box.log() == [("mail", "problem", ids["Ping"])]
    assert box.items[0][1]["event"] == "sensor.status_changed"
    await _fail(rt, clock, ids, ("Port1", "HTTP"))
    await tick(rt, clock, 30)
    assert box.stages() == ["problem", "incident_summary"]
    assert box.times[1] == t0 + timedelta(seconds=30)
    p = box.incident("incident_summary")[0]
    already = {s["id"]: s["already_notified"] for s in p["incident"]["sensors"]}
    assert already == {ids["Ping"]: True, ids["Port1"]: False, ids["HTTP"]: False}
    [inc] = await incidents(rt)
    mem = await members(rt, inc["id"])
    assert mem[ids["Ping"]]["role"] == "immediate" and mem[ids["Port1"]]["role"] == "grouped"
    assert inc["immediate_rule_ids"] != []


async def test_16_immediate_below_threshold(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    mail = await channel(admin, "mail")
    _, ids = await lab(admin)
    await settings(admin, alert_grouping_mode="immediate")  # the global default mode
    await rule(admin, [mail])
    await all_up(rt, clock, ids)
    await _fail(rt, clock, ids, ("Ping", "Port1"))
    assert box.log() == [("mail", "problem", ids["Ping"])]
    await tick(rt, clock, 30)
    assert box.log() == [("mail", "problem", ids["Ping"]), ("mail", "problem", ids["Port1"])]


async def test_17_t6_two_rules_two_channels_two_modes(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    mail, tg = await channel(admin, "mail"), await channel(admin, "tg")
    _, ids = await lab(admin)
    await rule(admin, [mail], name="R1")
    await rule(admin, [tg], name="R2", sensor_id=ids["Ping"], grouping_mode="immediate")
    await all_up(rt, clock, ids)
    await feed(rt, clock, ids["Ping"], DOWN)
    assert box.log() == [("tg", "problem", ids["Ping"])]
    await _fail(rt, clock, ids, ("Port1", "HTTP"))
    await tick(rt, clock, 30)
    assert box.log()[1:] == [("mail", "incident_problem", _ids(ids, *T3))]  # TG: nothing more
    box.clear()
    for n in T3:
        await feed(rt, clock, ids[n], UP)
    await tick(rt, clock, 1)
    assert sorted(box.log()) == [
        ("mail", "incident_recovery", _ids(ids, *T3)),
        ("tg", "recovery", ids["Ping"]),
    ]


async def test_18_wait_and_immediate_rule_in_one_incident(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    mail, tg = await channel(admin, "mail"), await channel(admin, "tg")
    _, ids = await lab(admin)
    await rule(admin, [mail], name="Wait")
    await rule(admin, [tg], name="Now", grouping_mode="immediate")
    await all_up(rt, clock, ids)
    await _fail(rt, clock, ids, T3)
    assert box.log() == [("tg", "problem", ids["Ping"])]
    await tick(rt, clock, 30)
    assert sorted(box.log()[1:]) == [
        ("mail", "incident_problem", _ids(ids, *T3)),
        ("tg", "incident_summary", _ids(ids, *T3)),
    ]


# ------------------------------------------------------------------ joins and the age limit
async def test_19_join_after_notified(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    ids, mail, tg = await _grouped_t1(rt, admin, clock, box, repeat_every_s=600)
    await tick(rt, clock, 20)
    await feed(rt, clock, ids["Port2"], DOWN)
    assert box.items == []
    [inc] = await incidents(rt)
    [row] = await state(rt, ids["Port2"])
    assert (
        row["notified_channel_ids"] == sorted([mail, tg]) and row["primary_sent_at"] == clock.now()
    )
    assert row["next_reminder_at"] == clock.now() + timedelta(seconds=600)
    m = (await members(rt, inc["id"]))[ids["Port2"]]
    assert m["role"] == "joined" and m["incident_channel_ids"] == sorted([mail, tg])
    grouped = await events(rt, "alert_grouped")
    assert grouped[-1]["sensor_id"] == ids["Port2"] and grouped[-1]["incident_id"] == inc["id"]
    assert grouped[-1]["message"] == (
        f'Grouped into device incident #{inc["id"]}: no separate notification (rule "All")'
    )


async def test_20_joiner_with_a_new_channel_gets_its_individual_alert(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    ids, mail, tg = await _grouped_t1(rt, admin, clock, box)
    sms = await channel(admin, "sms")
    await rule(admin, [sms], name="Port2 only", sensor_id=ids["Port2"])
    await feed(rt, clock, ids["Port2"], DOWN)
    assert box.log() == [("sms", "problem", ids["Port2"])]


async def test_21_t8_age_limit(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    mail = await channel(admin, "mail")
    dev, ids = await lab(admin, alert_grouping={"join_max_age_h": 1})
    await rule(admin, [mail])
    await all_up(rt, clock, ids)
    t0 = clock.now()
    await _fail(rt, clock, ids, T3)
    await tick(rt, clock, 30)
    box.clear()
    [inc] = await incidents(rt)
    assert inc["join_max_age_s"] == 3600 and inc["opened_at"] == t0
    await tick(rt, clock, 3600 - 30 - 1)  # opened_at + A - 1 s: silent
    await feed(rt, clock, ids["Port2"], DOWN)
    assert box.items == []
    await tick(rt, clock, 1)  # opened_at + A: a new incident with its own message
    await feed(rt, clock, ids["CPU"], DOWN)
    old, new = await incidents(rt)
    assert not old["accepting"] and old["state"] == "notified"
    assert new["accepting"] and new["state"] == "open"
    await tick(rt, clock, 30)
    assert box.log() == [("mail", "problem", ids["CPU"])]  # 1 < N: individual
    # A = 0: joins at any age
    r = await admin.patch(
        f"/api/devices/{dev['id']}", json={"alert_grouping": {"join_max_age_h": 0}}
    )
    assert r.status_code == 200, r.text


async def test_21b_no_age_limit(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    mail = await channel(admin, "mail")
    _, ids = await lab(admin)
    await settings(admin, alert_grouping_join_max_age_h=0)
    await rule(admin, [mail])
    await all_up(rt, clock, ids)
    await _fail(rt, clock, ids, T3)
    await tick(rt, clock, 30)
    box.clear()
    await tick(rt, clock, 30 * 86400)
    await feed(rt, clock, ids["Port2"], DOWN)
    assert box.items == [] and len(await incidents(rt)) == 1


async def test_22_continuing_member_stays_refailing_member_handed_over(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    mail = await channel(admin, "mail")
    _, ids = await lab(admin, alert_grouping={"join_max_age_h": 1})
    await rule(admin, [mail], on_statuses=["down", "warning", "up"])
    await all_up(rt, clock, ids)
    await _fail(rt, clock, ids, (*T3, "Port2"))
    await tick(rt, clock, 30)
    box.clear()
    await tick(rt, clock, 7200)
    await feed(rt, clock, ids["HTTP"], WARN)  # down -> warning after A: not a new failure
    assert box.items == [] and len(await incidents(rt)) == 1
    await feed(rt, clock, ids["Port2"], UP)
    await feed(rt, clock, ids["Port2"], DOWN)  # recovered and re-failing after A
    old, new = await incidents(rt)
    mo = (await members(rt, old["id"]))[ids["Port2"]]
    assert mo["handed_over_to"] == new["id"] and mo["recovered_at"] is not None
    await tick(rt, clock, 30)
    assert box.log() == [("mail", "problem", ids["Port2"])]


async def test_23_never_two_accepting_incidents(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    import sqlalchemy.exc

    mail = await channel(admin, "mail")
    dev, ids = await lab(admin)
    await rule(admin, [mail], delay_s=10)
    await all_up(rt, clock, ids)
    for n in T3:
        await feed(rt, clock, ids[n], DOWN)
    clock.advance(10)
    await asyncio.gather(rt.alerts.run_once(), rt.alerts.run_once(), rt.alerts.idle())
    assert len(await incidents(rt)) == 1
    async with rt.sessionmaker() as session:
        with pytest.raises(sqlalchemy.exc.IntegrityError):
            await session.execute(
                text(
                    "INSERT INTO device_incidents (device_id, state, min_sensors, window_s, "
                    "join_max_age_s, opened_at, problem_since) "
                    "VALUES (:d, 'open', 3, 30, 0, now(), now())"
                ),
                {"d": dev["id"]},
            )


# ------------------------------------------------------------------ routing and matching
async def test_24_per_channel_member_lists_listed_once(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    mail, tg = await channel(admin, "mail"), await channel(admin, "tg")
    _, ids = await lab(admin)
    await rule(admin, [mail], name="All")
    await rule(admin, [mail], name="Ping mail", sensor_id=ids["Ping"])  # same channel: once
    await rule(admin, [tg], name="Ports tg", sensor_id=ids["Port1"])
    await rule(admin, [tg], name="HTTP tg", sensor_id=ids["HTTP"])
    await all_up(rt, clock, ids)
    await _fail(rt, clock, ids, T3)
    await tick(rt, clock, 30)
    assert sorted(box.log()) == [
        ("mail", "incident_problem", _ids(ids, *T3)),
        ("tg", "incident_problem", _ids(ids, "Port1", "HTTP")),
    ]
    p = next(p for c, p in box.items if c == "mail")
    assert [s["id"] for s in p["incident"]["sensors"]].count(ids["Ping"]) == 1
    assert {r["name"] for r in p["incident"]["rules"]} == {"All", "Ping mail"}


async def test_25_only_sendable_sensors_count(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    mail = await channel(admin, "mail")
    _, ids = await lab(admin)
    await rule(admin, [mail], name="Ping", sensor_id=ids["Ping"])
    await all_up(rt, clock, ids)
    await _fail(rt, clock, ids, T3)
    await tick(rt, clock, 30)
    assert box.log() == [("mail", "problem", ids["Ping"])]  # one member: never grouped
    # rules for three sensors: CPU (no rule) is "also in a problem"
    for n in T3:
        await feed(rt, clock, ids[n], UP)
    box.clear()
    for n in ("Port1", "HTTP"):
        await rule(admin, [mail], name=n, sensor_id=ids[n])
    await _fail(rt, clock, ids, (*T3, "CPU"))
    await tick(rt, clock, 30)
    [p] = box.incident("incident_problem")
    assert [o["id"] for o in p["incident"]["other_problems"]] == [ids["CPU"]]
    assert p["incident"]["device_sensor_count"] == 5
    assert p["incident"]["device_problem_count"] == 4


async def test_26_rule_severities_filter(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    await settings(admin, feature_alert_severity_enabled=True)
    mail = await channel(admin, "mail")
    _, ids = await lab(admin)
    await rule(
        admin, [mail], on_statuses=["down", "warning", "up"], severities=["critical", "major"]
    )
    await all_up(rt, clock, ids)
    await _fail(rt, clock, ids, T3)
    await feed(rt, clock, ids["Port2"], WARN)
    await tick(rt, clock, 30)
    [p] = box.incident("incident_problem")
    assert ids["Port2"] not in [s["id"] for s in p["incident"]["sensors"]]
    assert ids["Port2"] in [o["id"] for o in p["incident"]["other_problems"]]
    assert p["severity"] == "critical" and list(p)[-1] == "severity"
    assert all(list(s)[-1] == "severity" for s in p["incident"]["sensors"])


async def test_27_on_statuses_decide_members_and_recovery_recipients(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    mail, tg = await channel(admin, "mail"), await channel(admin, "tg")
    _, ids = await lab(admin)
    await rule(admin, [mail], name="no up", on_statuses=["down"])
    await rule(admin, [tg], name="warn only", on_statuses=["warning"])
    await all_up(rt, clock, ids)
    await _fail(rt, clock, ids, T3)
    await tick(rt, clock, 30)
    assert box.log() == [("mail", "incident_problem", _ids(ids, *T3))]
    [inc] = await incidents(rt)
    assert all(m["recovery_channel_ids"] == [] for m in (await members(rt, inc["id"])).values())
    box.clear()
    for n in T3:
        await feed(rt, clock, ids[n], UP)
    await tick(rt, clock, 1)
    assert box.items == []  # no recipient: closed without a message
    assert (await incidents(rt))[0]["state"] == "recovered"


async def test_28_disabled_channel_skipped(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    mail, tg = await channel(admin, "mail"), await channel(admin, "tg")
    r = await admin.patch(f"/api/notification-channels/{tg}", json={"enabled": False})
    assert r.status_code == 200, r.text
    _, ids = await lab(admin)
    await rule(admin, [mail, tg])
    await all_up(rt, clock, ids)
    await _fail(rt, clock, ids, T3)
    await tick(rt, clock, 30)
    assert box.log() == [("mail", "incident_problem", _ids(ids, *T3))]


# ------------------------------------------------------------------ wording and the update
def test_29_wording() -> None:
    def s(i: int, st: str, typ: str = "http", **kw: Any) -> dict[str, Any]:
        return {"id": i, "type": typ, "status": st, "enabled": True, "sort_order": i, **kw}

    assert grouping.kind([s(1, "down", "ping"), s(2, "up"), s(3, "up")]) == "probably_down"
    assert grouping.kind([s(1, "up", "ping"), *(s(i, "down") for i in (2, 3, 4))]) == (
        "multiple_problems"
    )
    assert grouping.kind([s(2, "down"), s(3, "down"), s(4, "down")]) == "probably_down"
    assert grouping.kind([s(2, "down"), s(3, "down"), s(4, "warning")]) == "multiple_problems"
    # the reachability sensor (lowest sort_order) need not be a member
    assert grouping.kind([s(1, "down", "ping"), s(2, "down", "ping"), s(3, "up")]) == (
        "probably_down"
    )
    assert grouping.kind([s(1, "up", "ping"), s(0, "down", "ping", enabled=False)]) == (
        "multiple_problems"
    )
    assert grouping.kind([s(1, "down")]) == "multiple_problems"  # at least two sensors


async def _multiple_problems(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box, **kw: Any
) -> tuple[dict[str, int], int]:
    mail = await channel(admin, "mail")
    _, ids = await lab(admin)
    await rule(admin, [mail], name="All", **kw)
    await all_up(rt, clock, ids)
    await _fail(rt, clock, ids, ("Port1", "HTTP", "Port2"))
    await tick(rt, clock, 30)
    [p] = box.incident("incident_problem")
    assert p["incident"]["kind"] == "multiple_problems"
    box.clear()
    return ids, mail


async def test_30_t7_one_update(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    ids, _ = await _multiple_problems(rt, admin, clock, box)
    await tick(rt, clock, 150)
    t_ping = clock.now()
    await feed(rt, clock, ids["Ping"], DOWN)
    [inc] = await incidents(rt)
    assert inc["update_due_at"] == t_ping + timedelta(seconds=30)
    await tick(rt, clock, 10)
    await feed(rt, clock, ids["CPU"], DOWN)  # joins silently
    assert box.items == []
    await tick(rt, clock, 20)
    [p] = box.incident("incident_update")
    assert box.log() == [("mail", "incident_update", tuple(sorted(ids.values())))]
    assert p["incident"]["kind"] == "probably_down"
    assert p["incident"]["previous_kind"] == "multiple_problems"
    assert p["message"].startswith("Update: device probably down, it no longer answers at all")
    [inc] = await incidents(rt)
    assert inc["update_sent_at"] == clock.now() and inc["kind"] == "probably_down"
    for raw in (UP, DOWN, UP, DOWN):  # flapping within the settle time (no partial)
        await tick(rt, clock, 5)
        await feed(rt, clock, ids["Ping"], raw)
    await tick(rt, clock, 60)
    assert box.stages() == ["incident_update"]


async def test_31_update_skipped_not_used_up(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    ids, _ = await _multiple_problems(rt, admin, clock, box)
    await feed(rt, clock, ids["Ping"], DOWN)
    await tick(rt, clock, 10)
    await feed(rt, clock, ids["Ping"], UP)  # answers again at update_due_at
    await tick(rt, clock, 20)
    assert box.items == []
    [inc] = await incidents(rt)
    assert inc["update_due_at"] is None and inc["update_sent_at"] is None
    # acknowledged: skipped too
    r = await admin.post(f"/api/device-incidents/{inc['id']}/acknowledge", json={})
    assert r.status_code == 200, r.text
    await rt.drain()
    await feed(rt, clock, ids["Ping"], DOWN)
    await tick(rt, clock, 30)
    assert box.items == []
    r = await admin.delete(f"/api/device-incidents/{inc['id']}/acknowledge")
    assert r.status_code == 200, r.text
    await rt.drain()
    await feed(rt, clock, ids["Ping"], UP)
    await feed(rt, clock, ids["Ping"], DOWN)  # a later trigger sends it
    await tick(rt, clock, 30)
    assert box.stages().count("incident_update") == 1


async def test_31b_no_update_after_partial_or_when_not_accepting(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    ids, _ = await _multiple_problems(rt, admin, clock, box)
    async with rt.sessionmaker() as session:  # older than A: no longer accepting
        await session.execute(text("UPDATE device_incidents SET accepting = false"))
        await session.commit()
    await feed(rt, clock, ids["Ping"], DOWN)
    assert (await incidents(rt))[0]["update_due_at"] is None
    await tick(rt, clock, 30)
    assert "incident_update" not in box.stages()  # (Ping opened its own incident)


async def test_32_update_due_respects_the_ping_rule_delay(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    ids, mail = await _multiple_problems(rt, admin, clock, box)
    await rule(admin, [mail], name="Ping", sensor_id=ids["Ping"], delay_s=60)
    t = clock.now()
    await feed(rt, clock, ids["Ping"], DOWN)
    [inc] = await incidents(rt)
    assert inc["update_due_at"] == t + timedelta(seconds=60 + 30)
    # the dependency hold raises T_ping as well
    from netmon.alerts.engine import _incident_hooks

    async with rt.sessionmaker() as session:
        await session.execute(text("UPDATE device_incidents SET update_due_at = NULL"))
        ev = {"sensor_id": ids["Ping"], "new_status": "down", "device_id": inc["device_id"]}
        await _incident_hooks(session, ev, t, {}, t + timedelta(seconds=200))
        due = (await session.execute(text("SELECT update_due_at FROM device_incidents"))).scalar()
        await session.rollback()
    assert due == t + timedelta(seconds=200 + 30)


# ------------------------------------------------------------------ recovery
async def test_33_all_recover_one_final(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    ids, mail, tg = await _grouped_t1(rt, admin, clock, box)
    await tick(rt, clock, 60)
    for n in T3:
        await feed(rt, clock, ids[n], UP)
    assert sorted(box.stages()) == ["incident_recovery", "incident_recovery"]
    p = box.incident("incident_recovery")[0]
    assert p["new_status"] == "up" and p["message"] == "Device recovered: 3 sensors"
    assert all(s["recovered_at"] is not None for s in p["incident"]["sensors"])
    [inc] = await incidents(rt)
    assert (inc["state"], inc["close_reason"], inc["accepting"]) == (
        "recovered",
        "recovered",
        False,
    )
    for n in T3:
        assert await state(rt, ids[n]) == []


async def test_34_t2_partial_trigger_a_once(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    ids, mail, tg = await _grouped_t1(rt, admin, clock, box)
    await feed(rt, clock, ids["Port2"], DOWN)
    await tick(rt, clock, 270)
    await feed(rt, clock, ids["Ping"], UP)  # 12:05:00 reachable again
    await tick(rt, clock, 10)
    await feed(rt, clock, ids["Port1"], UP)
    await tick(rt, clock, 10)
    await feed(rt, clock, ids["Port2"], UP)
    assert box.items == []
    t_last = clock.now()
    await tick(rt, clock, 29)
    assert box.items == []
    await tick(rt, clock, 1)
    assert sorted(box.stages()) == ["incident_partial_recovery"] * 2
    assert box.times[0] == t_last + timedelta(seconds=30)
    p = box.incident("incident_partial_recovery")[0]
    assert p["message"] == "Partially recovered: 1 of 4 sensors still failing"
    assert p["incident"]["failing_count"] == 1 and p["incident"]["reachable_again"] is True
    [inc] = await incidents(rt)
    assert inc["state"] == "partially_recovered" and not inc["accepting"]
    box.clear()
    await tick(rt, clock, 600)
    await feed(rt, clock, ids["Port1"], DOWN)  # re-fails within A: silent
    await feed(rt, clock, ids["Port1"], UP)
    assert box.items == []
    await feed(rt, clock, ids["HTTP"], UP)
    assert sorted(box.stages()) == ["incident_recovery"] * 2


async def test_35_partial_trigger_b_below_n(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    ids, _ = await _multiple_problems(rt, admin, clock, box)
    await feed(rt, clock, ids["Port1"], UP)  # 2 still failing < 3
    await tick(rt, clock, 30)
    assert box.stages() == ["incident_partial_recovery"]
    p = box.incident()[0]
    assert p["message"] == "Partially recovered: 2 of 3 sensors still failing"
    assert p["incident"]["reachable_again"] is False


async def test_36_everything_recovers_in_the_settle_window(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    ids, mail, tg = await _grouped_t1(rt, admin, clock, box)
    await feed(rt, clock, ids["Ping"], UP)
    await tick(rt, clock, 10)
    await feed(rt, clock, ids["Port1"], UP)
    await tick(rt, clock, 10)
    await feed(rt, clock, ids["HTTP"], UP)
    await tick(rt, clock, 60)
    assert sorted(box.stages()) == ["incident_recovery"] * 2


async def test_37_settle_cap(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    mail = await channel(admin, "mail")
    names = tuple(["Ping", *(f"S{i}" for i in range(13))])
    _, ids = await lab(admin, names=names)
    await settings(admin, alert_grouping_window_s=10)
    await rule(admin, [mail])
    await all_up(rt, clock, ids)
    await _fail(rt, clock, ids, names)
    await tick(rt, clock, 10)
    box.clear()
    await feed(rt, clock, ids["Ping"], UP)  # trigger A at t
    t = clock.now()
    for i in range(11):  # a recovery every W - 1 s keeps sliding (t+9 ... t+99)
        await tick(rt, clock, 9)
        assert box.items == [], i
        await feed(rt, clock, ids[f"S{i}"], UP)
    await tick(rt, clock, 1)  # the cap: 10 W after the trigger
    assert box.stages() == ["incident_partial_recovery"]
    assert box.times[0] == t + timedelta(seconds=100)


async def test_38_refail_within_a_rejoins_silently(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    ids, mail, tg = await _grouped_t1(rt, admin, clock, box)
    await feed(rt, clock, ids["Port1"], UP)
    await tick(rt, clock, 5)
    await feed(rt, clock, ids["Port1"], DOWN)
    await tick(rt, clock, 60)
    assert box.items == []
    [inc] = await incidents(rt)
    m = (await members(rt, inc["id"]))[ids["Port1"]]
    assert m["recovered_at"] is None and m["role"] == "grouped"
    for n in T3:
        await feed(rt, clock, ids[n], UP)
    await tick(rt, clock, 1)
    assert sorted(box.stages()) == ["incident_recovery"] * 2


async def test_39_new_sensor_after_the_partial_opens_a_new_incident(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    ids, _ = await _multiple_problems(rt, admin, clock, box)
    await feed(rt, clock, ids["Port1"], UP)
    await tick(rt, clock, 30)
    assert box.stages() == ["incident_partial_recovery"]
    box.clear()
    await feed(rt, clock, ids["CPU"], DOWN)
    old, new = await incidents(rt)
    assert old["state"] == "partially_recovered" and new["state"] == "open"
    await tick(rt, clock, 30)
    assert box.log() == [("mail", "problem", ids["CPU"])]
    for n in ("HTTP", "Port2"):
        await feed(rt, clock, ids[n], UP)
    assert box.stages()[-1] == "incident_recovery"
    old, new = await incidents(rt)
    assert old["state"] == "recovered" and new["state"] == "released"


async def test_40_recovery_delay_for_the_final(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    ids, mail, tg = await _grouped_t1(rt, admin, clock, box, delay_s=60)
    for n in T3:
        await feed(rt, clock, ids[n], UP)
    t = clock.now()
    await tick(rt, clock, 59)
    assert box.items == []
    await tick(rt, clock, 1)
    assert sorted(box.stages()) == ["incident_recovery"] * 2
    assert box.times[0] == t + timedelta(seconds=60)


async def test_41_individual_channels_get_individual_recovery_after_partial(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    mail, tg = await channel(admin, "mail"), await channel(admin, "tg")
    _, ids = await lab(admin)
    await rule(admin, [mail], name="R1")
    await rule(admin, [tg], name="R2", sensor_id=ids["Port1"], grouping_mode="immediate")
    await all_up(rt, clock, ids)
    await _fail(rt, clock, ids, ("Port1", "HTTP", "Port2"))
    await tick(rt, clock, 30)
    box.clear()
    await feed(rt, clock, ids["HTTP"], UP)  # trigger B
    await tick(rt, clock, 30)
    assert box.log() == [("mail", "incident_partial_recovery", _ids(ids, "Port1", "HTTP", "Port2"))]
    box.clear()
    await feed(rt, clock, ids["Port1"], UP)
    assert box.log() == [("tg", "recovery", ids["Port1"])]


# ------------------------------------------------------------------ escalation and reminders
async def test_42_combined_escalation(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    mail, esc, esc2 = [await channel(admin, n) for n in ("mail", "oncall", "boss")]
    _, ids = await lab(admin)
    await rule(admin, [mail], escalation_after_s=120, escalation_channel_ids=[esc])
    await all_up(rt, clock, ids)
    t0 = clock.now()
    await _fail(rt, clock, ids, T3)
    await tick(rt, clock, 30)
    box.clear()
    await rule(
        admin, [mail], name="Port2", sensor_id=ids["Port2"], escalation_after_s=120,
        escalation_channel_ids=[esc, esc2],
    )  # fmt: skip
    await tick(rt, clock, 30)
    await feed(rt, clock, ids["Port2"], DOWN)  # joins
    await tick(rt, clock, 60)  # t0 + 120: the earliest member escalation
    assert box.log() == [("oncall", "incident_escalation", _ids(ids, *T3, "Port2"))]
    assert box.times[0] == t0 + timedelta(seconds=120)
    for n in T3:
        [row] = await state(rt, ids[n])
        assert row["escalated_at"] is not None and row["escalation_due_at"] is None
    [inc] = await incidents(rt)
    assert inc["escalated_channel_ids"] == [esc]
    box.clear()
    await tick(rt, clock, 60)  # Port2's own escalation: oncall consumed, boss sent
    assert box.log() == [("boss", "incident_escalation", _ids(ids, "Port2"))]


async def test_43_combined_reminders(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    mail = await channel(admin, "mail")
    _, ids = await lab(admin)
    await rule(admin, [mail], name="slow", repeat_every_s=600)
    await rule(admin, [mail], name="fast", sensor_id=ids["Ping"], repeat_every_s=300)
    await all_up(rt, clock, ids)
    await _fail(rt, clock, ids, T3)
    await tick(rt, clock, 30)
    box.clear()
    r = await admin.post(f"/api/sensors/{ids['HTTP']}/acknowledge", json={})
    assert r.status_code == 200
    await rt.drain()
    await tick(rt, clock, 300)
    assert box.log() == [("mail", "incident_reminder", _ids(ids, "Ping", "Port1"))]
    now = clock.now()
    [port1] = await state(rt, ids["Port1"])
    assert port1["next_reminder_at"] == now + timedelta(seconds=600)  # realigned
    pings = {r["rule_id"]: r for r in await state(rt, ids["Ping"])}
    assert sorted(r["next_reminder_at"] - now for r in pings.values()) == [
        timedelta(seconds=300),
        timedelta(seconds=600),
    ]
    assert all(r["reminders_sent"] == 1 for r in pings.values())
    [inc] = await incidents(rt)
    assert inc["reminders_sent"] == 1
    await tick(rt, clock, 300)
    assert box.stages() == ["incident_reminder"] * 2


# ------------------------------------------------------------------ acknowledge
async def test_44_incident_acknowledge(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    await settings(admin, feature_audit_enabled=True)
    oncall = await channel(admin, "oncall")
    ids, mail, tg = await _grouped_t1(
        rt, admin, clock, box, repeat_every_s=300, escalation_after_s=600,
        escalation_channel_ids=[oncall],
    )  # fmt: skip
    q_: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    rt.hub.listeners.append(q_)
    [inc] = await incidents(rt)
    r = await admin.post(
        f"/api/device-incidents/{inc['id']}/acknowledge", json={"comment": "Power work"}
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["acknowledgement"]["comment"] == "Power work" and body["members"]
    assert all(m["acknowledged"] and m["acked_via_incident"] for m in body["members"])
    await rt.drain()
    acks = await events(rt, "acknowledge")
    assert len(acks) == 3 and {a["incident_id"] for a in acks} == {inc["id"]}
    msgs = []
    while not q_.empty():
        msgs.append(q_.get_nowait())
    rt.hub.listeners.remove(q_)
    assert sum(1 for m in msgs if m.get("type") == "sensor.ack") == 3
    audit = await q(rt, "SELECT * FROM audit_log WHERE action = 'device_incident.acknowledge'")
    assert len(audit) == 1
    await feed(rt, clock, ids["Port2"], DOWN)  # joins silently, timers cleared
    [row] = await state(rt, ids["Port2"])
    assert row["next_reminder_at"] is None and row["escalation_due_at"] is None
    await tick(rt, clock, 900)
    assert box.items == []
    for n in (*T3, "Port2"):
        await feed(rt, clock, ids[n], UP)
    assert sorted(box.stages()) == ["incident_recovery"] * 2  # recoveries still sent


async def test_45_incident_unacknowledge(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    ids, mail, tg = await _grouped_t1(rt, admin, clock, box, repeat_every_s=300)
    r = await admin.post(f"/api/sensors/{ids['Ping']}/acknowledge", json={"comment": "own"})
    assert r.status_code == 200
    [inc] = await incidents(rt)
    await admin.post(f"/api/device-incidents/{inc['id']}/acknowledge", json={})
    await rt.drain()
    r = await admin.delete(f"/api/device-incidents/{inc['id']}/acknowledge")
    assert r.status_code == 200, r.text
    await rt.drain()
    sensors = {n: (await admin.get(f"/api/sensors/{ids[n]}")).json() for n in T3}
    assert sensors["Ping"]["acknowledgement"]["comment"] == "own"  # not set by the incident
    assert sensors["Port1"]["acknowledgement"] is None
    await tick(rt, clock, 300)
    assert sorted(box.log()) == [
        ("mail", "incident_reminder", _ids(ids, "Port1", "HTTP")),
        ("tg", "incident_reminder", _ids(ids, "Port1", "HTTP")),
    ]


async def test_46_sensor_ack_of_a_held_member(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    mail = await channel(admin, "mail")
    _, ids = await lab(admin)
    await rule(admin, [mail])
    await all_up(rt, clock, ids)
    await _fail(rt, clock, ids, T3)
    r = await admin.post(f"/api/sensors/{ids['HTTP']}/acknowledge", json={})
    assert r.status_code == 200
    await rt.drain()
    [row] = await state(rt, ids["HTTP"])
    assert not row["incident_hold"] and row["hold_reason"] is None
    assert (await admin.get(f"/api/sensors/{ids['HTTP']}")).json()["pending_notification"] is None
    [inc] = await incidents(rt)
    assert (await members(rt, inc["id"]))[ids["HTTP"]]["role"] == "left"
    await tick(rt, clock, 30)
    assert sorted(box.log()) == sorted(
        [("mail", "problem", ids["Ping"]), ("mail", "problem", ids["Port1"])]
    )


async def test_73_two_devices_two_incidents(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    mail = await channel(admin, "mail")
    _, a = await lab(admin, name="a", host="10.0.0.3")
    _, b = await lab(admin, name="b", host="10.0.0.4")
    await rule(admin, [mail])
    await all_up(rt, clock, a)
    await all_up(rt, clock, b)
    await _fail(rt, clock, a, T3)
    await _fail(rt, clock, b, T3)
    await tick(rt, clock, 30)
    assert sorted(box.log()) == [
        ("mail", "incident_problem", _ids(a, *T3)),
        ("mail", "incident_problem", _ids(b, *T3)),
    ]
    assert len(await incidents(rt)) == 2


# ------------------------------------------------------------------ recovery delay vs settle
async def _delayed_recovery_incident(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> dict[str, int]:
    """The frontend smoke: rule delay 40 s (also for the recovery), N = 2, W = 30, four
    members; the grouped message is sent."""
    hook = await channel(admin, "hook")
    names = ("Ping", "HTTP", "TCP", "CPU")
    _, ids = await lab(admin, names=names, alert_grouping={"min_sensors": 2, "window_s": 30})
    await rule(admin, [hook], delay_s=40)
    await all_up(rt, clock, ids)
    await _fail(rt, clock, ids, names)
    await tick(rt, clock, 40)
    await tick(rt, clock, 30)
    assert box.stages() == ["incident_problem"]
    box.clear()
    await tick(rt, clock, 120)
    return ids


async def test_36b_all_recover_seconds_apart_with_a_recovery_delay_only_the_final(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    ids = await _delayed_recovery_incident(rt, admin, clock, box)
    t = clock.now()
    for n in ("Ping", "HTTP", "TCP", "CPU"):  # up at t, t+1, t+2, t+3
        await feed(rt, clock, ids[n], UP)
        await tick(rt, clock, 1)
    for _ in range(80):  # second by second through the delays and a settle window
        await tick(rt, clock, 1)
    assert box.stages() == ["incident_recovery"]
    assert box.times == [t + timedelta(seconds=3 + 40)]  # the last member's up + its delay
    p = box.incident()[0]
    assert p["incident"]["failing_count"] == 0 and p["incident"]["recovered_count"] == 4


async def test_36c_one_member_stays_down_partial_once_and_consistent(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    ids = await _delayed_recovery_incident(rt, admin, clock, box)
    t = clock.now()
    for n in ("Ping", "HTTP", "TCP"):  # up at t, t+1, t+2; CPU stays down
        await feed(rt, clock, ids[n], UP)
        await tick(rt, clock, 1)
    for _ in range(200):
        await tick(rt, clock, 1)
    assert box.stages() == ["incident_partial_recovery"]
    # settle: W after the last recovery became effective (its up + the recovery delay)
    assert box.times == [t + timedelta(seconds=2 + 40 + 30)]
    p = box.incident()[0]
    inc_ = p["incident"]
    assert (inc_["failing_count"], inc_["recovered_count"], inc_["sensor_count"]) == (1, 3, 4)
    assert p["message"] == "Partially recovered: 1 of 4 sensors still failing"
    still = [s for s in inc_["sensors"] if s["recovered_at"] is None]
    assert [s["id"] for s in still] == [ids["CPU"]]
    sent = (await events(rt, "notification_sent"))[-1]
    assert "(incident #" in sent["message"] and "1 of 4 sensors still failing" in sent["message"]
    from netmon.alerts import templates

    assert "1 of 4 sensors still failing" in templates.text_body(p, "en")
    assert templates.subject(p, "en").endswith("(1 of 4 sensors still failing)")
    box.clear()
    await feed(rt, clock, ids["CPU"], UP)
    await tick(rt, clock, 40)
    assert box.stages() == ["incident_recovery"]


async def test_33b_member_up_handed_to_alerts_after_the_final_no_individual_recovery(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    """QA 1.8.0 (E2E: every member of a grouped incident recovered in the same second -> the
    final message, then an individual RECOVERED for one member). `persist` commits the sensor's
    new status first and hands the change to the alert engine afterwards; a pass in between
    reads the member as recovered (sensor status) while its row is still `down`, sends the final
    and closes the incident. The change then turns the row `up`; the next pass must not send an
    individual recovery to the incident channels the final message already told (G5)."""
    from netmon.poller.processor import persist

    ids, mail, tg = await _grouped_t1(rt, admin, clock, box)
    await tick(rt, clock, 60)
    await feed(rt, clock, ids["Ping"], UP)
    assert box.items == []
    held: list[tuple[Any, Any]] = []
    orig = rt.alerts.on_status_change

    def defer(data: Any, t: Any) -> None:
        if data.get("sensor_id") == ids["HTTP"]:
            held.append((data, t))
        else:
            orig(data, t)

    rt.alerts.on_status_change = defer  # type: ignore[method-assign]
    try:
        await persist(rt, ids["HTTP"], UP, 1.0, clock.now())  # sensor committed `up`
    finally:
        rt.alerts.on_status_change = orig  # type: ignore[method-assign]
    assert len(held) == 1
    # the last other member goes up before HTTP's change reaches the engine: its recovery
    # evaluation reads HTTP's sensor as up -> the final, the incident closes
    await feed(rt, clock, ids["Port1"], UP)
    assert sorted(box.stages()) == ["incident_recovery", "incident_recovery"], box.log()
    [inc] = await incidents(rt)
    assert inc["state"] == "recovered"
    box.clear()
    orig(*held[0])  # the change reaches the engine now
    await rt.drain()
    await tick(rt, clock, 1)
    assert box.items == [], box.log()
    assert await state(rt, ids["HTTP"]) == []
