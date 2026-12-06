"""[next] A server restart writes no status_change events for sensors whose state did not change.

Before: startup set every `up` sensor whose last check was older than 3 intervals (any restart
after a short downtime) to `unknown`, and the first check set it back to `up`: one
up -> unknown -> up pair per sensor per restart. Now the stale pass is deferred until the
poller had a chance to check the sensors (Runtime._stale_watch).
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon import runtime as runtime_mod
from netmon.poller.processor import persist
from netmon.poller.types import CheckResult
from netmon.runtime import Runtime
from tests.conftest import make_device, make_sensor, requires_db

pytestmark = [requires_db, pytest.mark.usefixtures("clean")]

UP = CheckResult(True, "", {"latency_ms": 1.0, "packet_loss_pct": 0.0})
DOWN = CheckResult(False, "Host unreachable")


async def _check(rt: Runtime, sid: int, raw: CheckResult) -> None:
    await persist(rt, sid, raw, 1.0, datetime.now(UTC))
    await rt.drain()


async def _changes(rt: Runtime, sid: int) -> list[tuple[str | None, str | None]]:
    async with rt.sessionmaker() as session:
        rows = await session.execute(
            text(
                "SELECT old_status, new_status FROM events "
                "WHERE kind = 'status_change' AND sensor_id = :s ORDER BY id"
            ),
            {"s": sid},
        )
        return [(r[0], r[1]) for r in rows]


async def _status(rt: Runtime, sid: int) -> str:
    async with rt.sessionmaker() as session:
        return str(
            (
                await session.execute(text("SELECT status FROM sensors WHERE id = :s"), {"s": sid})
            ).scalar_one()
        )


async def _three_up_sensors(rt: Runtime, admin: httpx.AsyncClient) -> list[int]:
    dev = await make_device(admin)
    ids = [
        (await make_sensor(admin, dev["id"], "ping", name=f"p{i}", interval_s=60))["id"]
        for i in range(3)
    ]
    for sid in ids:
        await _check(rt, sid, UP)
    # the server was down for a day: every last check is older than 3 intervals
    async with rt.sessionmaker() as session:
        await session.execute(text("UPDATE sensors SET last_check_at = now() - interval '1 day'"))
        await session.commit()
    return ids


async def test_restart_writes_no_events_for_unchanged_sensors(
    rt: Runtime, admin: httpx.AsyncClient
) -> None:
    same, changed, unchecked = await _three_up_sensors(rt, admin)
    before = {sid: await _changes(rt, sid) for sid in (same, changed, unchecked)}
    since = datetime.now(UTC)  # the poller starts now
    # the deferred pass right after the start: the poller had no time yet -> nothing marked
    assert await rt._mark_stale_sensors(since) == 0  # noqa: SLF001
    for sid in (same, changed, unchecked):
        assert await _status(rt, sid) == "up"
        assert await _changes(rt, sid) == before[sid]
    # the first round of checks: an unchanged sensor writes nothing, a real change is recorded
    await _check(rt, same, UP)
    await _check(rt, changed, DOWN)
    assert await _changes(rt, same) == before[same]
    assert await _changes(rt, changed) == [*before[changed], ("up", "down")]
    assert await rt._unchecked_since(since) == 1  # noqa: SLF001 - `unchecked` only


async def test_sensor_the_poller_never_reaches_still_goes_unknown(
    rt: Runtime, admin: httpx.AsyncClient
) -> None:
    checked, unchecked, _ = await _three_up_sensors(rt, admin)
    await _check(rt, checked, UP)
    # the poller started 10 minutes ago (> 3 x 60 s) and never checked `unchecked`
    since = datetime.now(UTC) - timedelta(minutes=10)
    async with rt.sessionmaker() as session:
        await session.execute(
            text("UPDATE sensors SET last_check_at = :t WHERE id = :s"),
            {"t": since + timedelta(minutes=5), "s": checked},
        )
        await session.commit()
    before = await _changes(rt, checked)
    assert await rt._mark_stale_sensors(since) == 2  # noqa: SLF001 - the two unchecked ones
    assert await _status(rt, unchecked) == "unknown"
    assert (await _changes(rt, unchecked))[-1] == ("up", "unknown")
    assert await _status(rt, checked) == "up"
    assert await _changes(rt, checked) == before


async def test_stale_watch_ends_once_every_sensor_was_checked(
    rt: Runtime, admin: httpx.AsyncClient
) -> None:
    ids = await _three_up_sensors(rt, admin)
    before = {sid: await _changes(rt, sid) for sid in ids}
    since = datetime.now(UTC)
    watch = asyncio.create_task(rt._stale_watch(since, every_s=0.01))  # noqa: SLF001
    await asyncio.sleep(0.1)
    assert not watch.done()  # sensors not checked since the start: keeps watching
    for sid in ids:
        await _check(rt, sid, UP)
    await asyncio.wait_for(watch, 5)
    for sid in ids:
        assert await _status(rt, sid) == "up"
        assert await _changes(rt, sid) == before[sid]


async def test_start_with_poller_does_not_mark_up_sensors_unknown(
    rt: Runtime, admin: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = await _three_up_sensors(rt, admin)
    before = {sid: await _changes(rt, sid) for sid in ids}

    async def no_checks(self: Any) -> None:  # the real poller would ping 127.0.0.1
        self.running = True

    monkeypatch.setattr(runtime_mod.Scheduler, "start", no_checks)
    rt2 = Runtime(rt.settings)
    try:
        await rt2.start(run_poller=True, take_lock=False, migrate=False, maintenance=False)
        assert any(t.get_name() == "netmon-stale" for t in rt2._tasks)  # noqa: SLF001
        for sid in ids:
            assert await _status(rt, sid) == "up"
            assert await _changes(rt, sid) == before[sid]
    finally:
        await rt2.stop()
