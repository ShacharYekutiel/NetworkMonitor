"""[grouping] Per-device alert grouping: the engine (release 1.8.0, alert-grouping.md § Backend
test list). FakeClock + the real alert engine; every test runs in the suite's DB mode."""

from __future__ import annotations

from datetime import timedelta

import httpx

from netmon.clock import FakeClock
from netmon.runtime import Runtime
from tests.conftest import requires_db
from tests.grouping_helpers import (
    DOWN,
    UP,
    Box,
    all_up,
    box,  # noqa: F401 - fixture
    channel,
    clock,  # noqa: F401 - fixture
    events,
    feed,
    incidents,
    lab,
    members,
    rule,
    state,
    tick,
)

pytestmark = requires_db


async def test_7_t1_three_sensors_one_message_per_channel(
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
    await tick(rt, clock, 8)
    await feed(rt, clock, ids["Port1"], DOWN)
    await tick(rt, clock, 7)
    await feed(rt, clock, ids["HTTP"], DOWN)
    [inc] = await incidents(rt)
    assert inc["state"] == "growing"
    assert box.items == []
    await tick(rt, clock, 14)
    assert box.items == []
    await tick(rt, clock, 1)
    want = tuple(sorted([ids["Ping"], ids["Port1"], ids["HTTP"]]))
    assert sorted(box.log()) == [("mail", "incident_problem", want), ("tg", "incident_problem", want)]
    p = box.incident()[0]
    assert p["incident"]["kind"] == "probably_down" and p["event"] == "device.incident"
    [inc] = await incidents(rt)
    assert inc["state"] == "notified" and sorted(inc["notified_channel_ids"]) == sorted([mail, tg])
    assert len(await events(rt, "alert_grouped")) == 3
    sent = await events(rt, "notification_sent")
    assert len(sent) == 1 and sent[0]["incident_id"] == inc["id"]
    for name in ("Ping", "Port1", "HTTP"):
        [row] = await state(rt, ids[name])
        assert sorted(row["notified_channel_ids"]) == sorted([mail, tg])
        assert row["primary_sent_at"] == clock.now()
        assert row["next_reminder_at"] == clock.now() + timedelta(seconds=600)
        assert row["hold_reason"] is None and not row["incident_hold"]
    mem = await members(rt, inc["id"])
    assert {m["role"] for m in mem.values()} == {"grouped"}
    assert all(sorted(m["incident_channel_ids"]) == sorted([mail, tg]) for m in mem.values())
    assert all(sorted(m["recovery_channel_ids"]) == sorted([mail, tg]) for m in mem.values())
    held = await events(rt, "notification_held")
    assert len(held) == 3 and {e["hold_reason"] for e in held} == {"grouping_window"}
    # Port2 joins silently
    box.clear()
    await tick(rt, clock, 20)
    await feed(rt, clock, ids["Port2"], DOWN)
    assert box.items == []
    assert len(await events(rt, "alert_grouped")) == 4
    # recovery: Ping up -> partial trigger A, slides; all up -> final only
    await tick(rt, clock, 250)
    await feed(rt, clock, ids["Ping"], UP)
    await tick(rt, clock, 10)
    await feed(rt, clock, ids["Port1"], UP)
    await tick(rt, clock, 10)
    await feed(rt, clock, ids["HTTP"], UP)
    await tick(rt, clock, 20)
    await feed(rt, clock, ids["Port2"], UP)
    await tick(rt, clock, 60)
    assert box.stages() == ["incident_recovery", "incident_recovery"]
    [inc] = await incidents(rt)
    assert inc["state"] == "recovered" and inc["close_reason"] == "recovered"
    for sid in ids.values():
        assert await state(rt, sid) == []
