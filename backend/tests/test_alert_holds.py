"""[grouping] Pending notification visibility (release 1.8.0; alert-grouping.md § Backend test
list items 57-62): hold columns, `notification_held` events, the `PendingNotification` read
model, WS `sensor.pending`, and that the bookkeeping never changes when anything is sent."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest

from netmon.alerts import holds
from netmon.clock import FakeClock
from netmon.runtime import Runtime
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
    rule,
    settings,
    state,
    tick,
)

pytestmark = requires_db

T3 = ("Ping", "Port1", "HTTP")


async def _sensor(admin: httpx.AsyncClient, sid: int) -> dict[str, Any]:
    r = await admin.get(f"/api/sensors/{sid}")
    assert r.status_code == 200
    return r.json()


def _z(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


# ------------------------------------------------------------------ 57 / 58 reasons, sequence
async def test_57_58_rule_delay_then_window_then_sent(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    await settings(admin, timezone="UTC")
    mail = await channel(admin, "mail")
    _, ids = await lab(admin)
    await rule(admin, [mail], name="All down", delay_s=60)
    await all_up(rt, clock, ids)
    t0 = clock.now()
    await feed(rt, clock, ids["Ping"], DOWN)
    [row] = await state(rt, ids["Ping"])
    assert (row["hold_reason"], row["hold_since"], row["hold_until"]) == (
        "rule_delay",
        t0,
        t0 + timedelta(seconds=60),
    )
    [ev] = await events(rt, "notification_held")
    assert ev["message"] == (
        'Notification held: rule delay of 60 s (rule "All down"), '
        f"due {(t0 + timedelta(seconds=60)):%H:%M:%S}"
    )
    assert (ev["hold_reason"], ev["hold_until"], ev["incident_id"]) == (
        "rule_delay",
        t0 + timedelta(seconds=60),
        None,
    )
    assert ev["cause_event_id"] == row["event_id"] and ev["new_status"] == "down"
    assert ev["old_status"] is None and ev["sensor_id"] == ids["Ping"]
    await tick(rt, clock, 60)  # the window follows
    [row] = await state(rt, ids["Ping"])
    [inc] = await incidents(rt)
    assert (row["hold_reason"], row["hold_since"], row["hold_until"]) == (
        "grouping_window",
        t0 + timedelta(seconds=60),
        inc["decide_at"],
    )
    held = await events(rt, "notification_held")
    assert len(held) == 2 and held[1]["incident_id"] == inc["id"]
    # QA 1.8.0: written at the hold's time (the engine's clock, 2 h behind the wall clock here),
    # like the engine's other events, so the log keeps its order under the test clock
    assert (held[0]["time"], held[1]["time"]) == (t0, t0 + timedelta(seconds=60))
    assert held[1]["message"] == (
        "Notification held: collecting other failing sensors of this device for 30 s "
        f"(device incident #{inc['id']}), due {inc['decide_at']:%H:%M:%S}"
    )
    await tick(rt, clock, 30)  # released (1 < N): sent
    assert box.stages() == ["problem"]
    [row] = await state(rt, ids["Ping"])
    assert (row["hold_reason"], row["hold_since"], row["hold_until"]) == (None, None, None)
    sent = await events(rt, "notification_sent")
    assert sent[-1]["id"] > held[1]["id"]


async def test_58_cleared_after_ack_recovery_and_join(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    mail = await channel(admin, "mail")
    _, ids = await lab(admin)
    await rule(admin, [mail], delay_s=60)
    await all_up(rt, clock, ids)
    await feed(rt, clock, ids["Port2"], DOWN)  # acknowledged during the hold
    r = await admin.post(f"/api/sensors/{ids['Port2']}/acknowledge", json={})
    assert r.status_code == 200
    await rt.drain()
    assert (await state(rt, ids["Port2"]))[0]["hold_reason"] is None
    await feed(rt, clock, ids["CPU"], DOWN)  # recovered within the hold: nothing sent
    await feed(rt, clock, ids["CPU"], UP)
    assert await state(rt, ids["CPU"]) == []
    for n in T3:
        await feed(rt, clock, ids[n], DOWN)
    await tick(rt, clock, 60)
    await tick(rt, clock, 30)
    assert box.stages() == ["incident_problem"]
    await feed(rt, clock, ids["CPU"], DOWN)
    await tick(rt, clock, 60)  # silent join after its delay
    [row] = await state(rt, ids["CPU"])
    assert row["hold_reason"] is None and row["primary_sent_at"] is not None
    assert box.stages() == ["incident_problem"]


async def test_57_dependency_maintenance_flapping_reasons(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    mail = await channel(admin, "mail")
    dev, ids = await lab(admin, names=("Ping", "HTTP"))
    await rule(admin, [mail])
    await all_up(rt, clock, ids)
    now = clock.now()
    r = await admin.post(
        "/api/maintenance-windows",
        json={"name": "Night works", "scope": "device", "device_id": dev["id"], "kind": "once",
              "starts_at": _z(now - timedelta(minutes=1)),
              "ends_at": _z(now + timedelta(hours=1))},
    )  # fmt: skip
    assert r.status_code == 201, r.text
    await rt.maintenance.reload()
    await feed(rt, clock, ids["Ping"], DOWN)
    [row] = await state(rt, ids["Ping"])
    assert (row["hold_reason"], row["hold_until"]) == ("maintenance", None)
    [ev] = await events(rt, "notification_held")
    assert ev["hold_until"] == now.replace(microsecond=0) + timedelta(hours=1)
    assert ev["message"].startswith('Notification held: device in maintenance ("Night works")')
    p = (await _sensor(admin, ids["Ping"]))["pending_notification"]
    assert p["reason"] == "maintenance" and p["until_exact"] is True
    assert p["maintenance_window"]["name"] == "Night works"
    assert p["until"] == _z(now + timedelta(hours=1))
    # flapping: until NULL, read time = the tracker's earliest end
    flap = rt.flapping
    assert flap is not None
    flap.suppressed_sensors.add(ids["HTTP"])
    port = (dev["id"], 7)
    flap.suppressed[port] = {ids["HTTP"]}
    flap.tracker.mark_flapping(port, clock.now().timestamp())
    try:
        async with rt.sessionmaker() as session:
            from sqlalchemy import text

            await session.execute(text("DELETE FROM maintenance_windows"))
            await session.commit()
        await rt.maintenance.reload()
        await feed(rt, clock, ids["HTTP"], DOWN)
        [row] = await state(rt, ids["HTTP"])
        assert (row["hold_reason"], row["hold_until"]) == ("flapping", None)
        ev = (await events(rt, "notification_held"))[-1]
        assert ev["hold_reason"] == "flapping" and ev["hold_until"] is None
        assert ev["message"] == (
            "Notification held: port is flapping; sent when it stops (2b-3 flap suppression)"
        )
        p = (await _sensor(admin, ids["HTTP"]))["pending_notification"]
        quiet = flap.tracker.quiet_s
        assert p["reason"] == "flapping" and p["until_exact"] is False
        assert p["until"] == _z(clock.now() + timedelta(seconds=quiet))
    finally:
        flap.suppressed_sensors.discard(ids["HTTP"])
        flap.suppressed.pop(port, None)
        flap.tracker.forget(port)


# ------------------------------------------------------------------ 59 read model
async def test_59_pending_notification_next_and_expected(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    mail, tg = await channel(admin, "mail"), await channel(admin, "tg")
    _, ids = await lab(admin)
    _, small = await lab(admin, name="small", host="10.0.3.3", names=("Ping",))
    await rule(admin, [mail], name="All", delay_s=60)
    await rule(admin, [tg], name="Fast", delay_s=20)
    await all_up(rt, clock, ids)
    await all_up(rt, clock, small)
    t0 = clock.now()
    await feed(rt, clock, ids["Ping"], DOWN)
    await feed(rt, clock, small["Ping"], DOWN)
    s = await _sensor(admin, ids["Ping"])
    p = s["pending_notification"]
    # the summary: the earliest expected send (Fast: 20 s + W)
    assert p["reason"] == "rule_delay" and p["next"] == "grouping_window"
    assert p["until"] == _z(t0 + timedelta(seconds=20))
    assert p["expected_send_at"] == _z(t0 + timedelta(seconds=50))
    assert p["rules"] == [{"id": p["rules"][0]["id"], "name": "Fast"}]
    assert {x["rule_name"] for x in s["pending_notifications"]} == {"All", "Fast"}
    # an ungrouped device (too few sensors): sent at `until`
    ps = (await _sensor(admin, small["Ping"]))["pending_notification"]
    assert ps["next"] == "send" and ps["expected_send_at"] == _z(t0 + timedelta(seconds=20))
    # a collecting incident with a later decide_at
    await tick(rt, clock, 20)  # Fast due: the incident opens, decide_at t0 + 50
    await feed(rt, clock, ids["Port1"], DOWN)  # Port1: Fast due t0+40, decide_at t0+50
    p = (await _sensor(admin, ids["Port1"]))["pending_notification"]
    assert p["expected_send_at"] == _z(t0 + timedelta(seconds=50))  # the summary: earliest
    [inc] = await incidents(rt)
    assert inc["decide_at"] == t0 + timedelta(seconds=50)
    pending = (await _sensor(admin, ids["Port1"]))["pending_notifications"]
    fast = next(x for x in pending if x["rule_name"] == "Fast")
    assert fast["expected_send_at"] == _z(t0 + timedelta(seconds=50))  # decide_at > until
    slow = next(x for x in pending if x["rule_name"] == "All")
    assert slow["expected_send_at"] == _z(t0 + timedelta(seconds=20 + 60 + 30))  # until + W


async def test_59_join_incident_and_immediate(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    mail = await channel(admin, "mail")
    _, ids = await lab(admin)
    await rule(admin, [mail], name="All", delay_s=60)
    await all_up(rt, clock, ids)
    for n in T3:
        await feed(rt, clock, ids[n], DOWN)
    await tick(rt, clock, 60)
    await tick(rt, clock, 30)
    [inc] = await incidents(rt)
    await feed(rt, clock, ids["Port2"], DOWN)
    s = await _sensor(admin, ids["Port2"])
    p = s["pending_notification"]
    assert (p["next"], p["expected_send_at"], p["incident_id"]) == (
        "join_incident",
        None,
        inc["id"],
    )
    # IMMEDIATE rule: no window follows
    _, b = await lab(admin, name="b", host="10.0.4.4")
    await rule(admin, [mail], name="Now", delay_s=30, grouping_mode="immediate")
    await all_up(rt, clock, b)
    await feed(rt, clock, b["Ping"], DOWN)
    now_rule = next(
        x for x in (await _sensor(admin, b["Ping"]))["pending_notifications"]
        if x["rule_name"] == "Now"
    )  # fmt: skip
    assert now_rule["next"] == "send"


# ------------------------------------------------------------------ 60 when no event
async def test_60_no_event_cases_and_switch(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    mail = await channel(admin, "mail")
    _, ids = await lab(admin)
    await settings(admin, alert_grouping_window_s=0)
    await rule(admin, [mail], name="Now")  # delay 0
    await all_up(rt, clock, ids)
    await feed(rt, clock, ids["Ping"], DOWN)
    assert await events(rt, "notification_held") == []  # delay 0 and W = 0
    await feed(rt, clock, ids["Ping"], UP)
    r1 = await rule(admin, [mail], name="A", delay_s=60, on_statuses=["down", "warning", "up"])
    await rule(admin, [mail], name="B", delay_s=60, on_statuses=["down", "warning", "up"])
    await feed(rt, clock, ids["Port1"], DOWN)
    held = await events(rt, "notification_held")
    assert len(held) == 1 and '(rules "A", "B")' in held[0]["message"]  # merged
    await tick(rt, clock, 10)
    await feed(rt, clock, ids["Port1"], WARN)  # down -> warning inside the delay
    assert len(await events(rt, "notification_held")) == 1
    await settings(admin, alert_hold_events_enabled=False)
    await feed(rt, clock, ids["HTTP"], DOWN)
    assert len(await events(rt, "notification_held")) == 1
    p = (await _sensor(admin, ids["HTTP"]))["pending_notification"]
    assert p["reason"] == "rule_delay" and r1["id"] in [r["id"] for r in p["rules"]]


# ------------------------------------------------------------------ 61 send times unchanged
async def _scenario(rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box, tag: str
                    ) -> list[tuple[str, str, Any, float]]:  # fmt: skip
    """T1, T3, T4, T5, T6 and T7 in a row on fresh devices; the sender log as
    (channel, stage, sensor names, seconds since the start)."""
    mail, tg = await channel(admin, f"mail{tag}"), await channel(admin, f"tg{tag}")
    t1 = await lab(admin, name=f"t1{tag}", host="10.1.0.1")
    t5 = await lab(admin, name=f"t5{tag}", host="10.1.0.5")
    t7 = await lab(admin, name=f"t7{tag}", host="10.1.0.7")
    names = {sid: n for _, ids in (t1, t5, t7) for n, sid in ids.items()}
    await rule(admin, [mail], name=f"R1{tag}")
    await rule(admin, [tg], name=f"R2{tag}", sensor_id=t1[1]["Ping"], grouping_mode="immediate")
    await rule(admin, [mail], name=f"R5{tag}", sensor_id=t5[1]["Port1"], delay_s=60)
    for _, ids in (t1, t5, t7):
        await all_up(rt, clock, ids)
    start = clock.now()
    box.clear()
    ids = t1[1]  # T1 / T4 / T6: immediate TG, held mail
    await feed(rt, clock, ids["Ping"], DOWN)
    await tick(rt, clock, 8)
    await feed(rt, clock, ids["Port1"], DOWN)
    await tick(rt, clock, 7)
    await feed(rt, clock, ids["HTTP"], DOWN)
    await tick(rt, clock, 15)
    await tick(rt, clock, 20)
    await feed(rt, clock, ids["Port2"], DOWN)
    ids5 = t5[1]  # T3 / T5: below threshold, delay
    await feed(rt, clock, ids5["Port1"], DOWN)
    await tick(rt, clock, 20)
    await feed(rt, clock, ids5["Ping"], DOWN)
    await tick(rt, clock, 60)
    await tick(rt, clock, 30)
    ids7 = t7[1]  # T7: multiple problems, then the update
    for n in ("Port1", "HTTP", "Port2"):
        await feed(rt, clock, ids7[n], DOWN)
    await tick(rt, clock, 30)
    await feed(rt, clock, ids7["Ping"], DOWN)
    await tick(rt, clock, 30)
    for n in ("Ping", "Port1", "HTTP", "Port2"):  # T1 / T2 recovery
        await feed(rt, clock, ids[n], UP)
        await tick(rt, clock, 10)
    await tick(rt, clock, 60)
    out = []
    for (c, p), at in zip(box.items, box.times, strict=True):
        if p.get("event") == "device.incident":
            who: Any = tuple(sorted(names[s["id"]] for s in p["incident"]["sensors"]))
        else:
            who = names[p["sensor"]["id"]]
        out.append((c.removesuffix(tag), p["stage"], who, (at - start).total_seconds()))
    return out


@pytest.mark.parametrize("off", ["bookkeeping", "events"])
async def test_61_send_times_identical_with_bookkeeping_on_and_off(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box, off: str
) -> None:
    on_log = await _scenario(rt, admin, clock, box, "a")
    assert len(on_log) >= 8
    assert {s for _, s, _, _ in on_log} >= {
        "problem", "incident_problem", "incident_update", "incident_recovery"
    }  # fmt: skip
    for r in (await admin.get("/api/alert-rules")).json()["items"]:  # run a is done
        assert (
            await admin.patch(f"/api/alert-rules/{r['id']}", json={"enabled": False})
        ).is_success
    await rt.drain()
    try:
        if off == "bookkeeping":
            holds.ENABLED = False
        else:
            await settings(admin, alert_hold_events_enabled=False)
        off_log = await _scenario(rt, admin, clock, box, "b")
    finally:
        holds.ENABLED = True

    # the guaranteed order: per channel (docs/data-model.md "[grouping] Send order") and the
    # send times; messages to different channels at the same instant have no defined order
    def per_channel(log: list[tuple[str, str, Any, float]]) -> list[Any]:
        return sorted(log, key=lambda x: (x[3], x[0]))  # stable: keeps each channel's order

    assert per_channel(off_log) == per_channel(on_log)


# ------------------------------------------------------------------ 62 WS
async def test_62_sensor_pending_broadcasts(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    mail = await channel(admin, "mail")
    _, ids = await lab(admin)
    await rule(admin, [mail], delay_s=60)
    await all_up(rt, clock, ids)
    q_: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    rt.hub.listeners.append(q_)
    try:
        await feed(rt, clock, ids["Ping"], DOWN)  # start
        await tick(rt, clock, 60)  # change: delay -> window
        await tick(rt, clock, 30)  # end: sent
    finally:
        rt.hub.listeners.remove(q_)
    msgs = []
    while not q_.empty():
        msgs.append(q_.get_nowait())
    pend = [m["data"] for m in msgs if m.get("type") == "sensor.pending"]
    mine = [p for p in pend if p["id"] == ids["Ping"]]
    reasons = [(p["pending_notification"] or {}).get("reason") for p in mine]
    assert reasons[0] == "rule_delay" and "grouping_window" in reasons and reasons[-1] is None
    assert all(p["device_id"] is not None for p in mine)
