"""[next] Deleting a device while the alert engine (or an acknowledgement) writes for it must not
deadlock (e2e 108 test 44, CI run 47380606690: `DELETE FROM devices` -> 40P01 in the cleanup right
after a grouped message was sent, the device survived and leaked into the next spec).

`DELETE FROM devices` locks the device row, then its ON DELETE CASCADE children: sensors (and
their alert_state rows), device_incidents, ... Lock orders before the fix:
- engine results (after a send): UPDATE alert_state / device_incidents, then INSERT the
  `notification_sent` event -> FOR KEY SHARE on the device (foreign key);
- engine claim: alert_state FOR UPDATE SKIP LOCKED + device_incidents FOR UPDATE, then INSERT a
  device incident / events -> FOR KEY SHARE on the device;
- engine status change (apply_event): alert_state rows, then the held-notification events;
- device incident (un)acknowledge: incident FOR UPDATE, its sensors FOR UPDATE, then the
  `acknowledge` events; sensor acknowledge: sensor FOR UPDATE, then the event.
Child -> device in each, device -> child in the delete: a cycle. The fix is "root first"
(services.sensors.lock_device_roots / lock_roots): FOR KEY SHARE on the group and the device
before any child row is locked, so the delete waits at the device row and holds nothing else.

Each case is deterministic: the writer is held inside its transaction right before the
foreign-key INSERT (its child rows are locked), the delete starts and is seen waiting for a lock
(pg_stat_activity), then the writer continues. Before the fix PostgreSQL aborts one of the two
with 40P01 (deadlock_timeout later); after it the delete waits for the writer and succeeds.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
import pytest

from netmon.alerts import incidents
from netmon.clock import FakeClock
from netmon.runtime import Runtime
from netmon.services import events as events_svc
from tests.conftest import requires_db
from tests.grouping_helpers import (
    DOWN,
    Box,
    all_up,
    channel,
    feed,
    lab,
    q,
    rule,
    settings,
    tick,
)

pytestmark = requires_db

T3 = ("Ping", "Port1", "HTTP")


class Gate:
    """Holds the first matching call until `release`."""

    def __init__(self) -> None:
        self.reached = asyncio.Event()
        self.released = asyncio.Event()
        self.used = False

    async def hold(self) -> None:
        self.used = True
        self.reached.set()
        await self.released.wait()


def hold_add_event(monkeypatch: pytest.MonkeyPatch, kind: str) -> Gate:
    """The first `events.add_event(kind=...)` waits at the gate (inside its transaction)."""
    gate = Gate()
    real = events_svc.add_event

    async def held(session: Any, k: str, message: str, **fields: Any) -> Any:
        if k == kind and not gate.used:
            await gate.hold()
        return await real(session, k, message, **fields)

    monkeypatch.setattr(events_svc, "add_event", held)
    return gate


async def _delete_waits(rt: Runtime, timeout: float = 10.0) -> None:
    """Until the device delete waits for a row lock ([1.9] at its own row, `SELECT ... FOR
    UPDATE` before `reset_dependents`, or in the `DELETE FROM devices` cascade)."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        rows = await q(
            rt,
            "SELECT pid FROM pg_stat_activity WHERE datname = current_database() "
            "AND wait_event_type = 'Lock' AND (query ILIKE 'DELETE FROM devices%' "
            "OR query ILIKE 'SELECT id FROM devices WHERE id = % FOR UPDATE')",
        )
        if rows:
            return
        await asyncio.sleep(0.02)
    raise AssertionError("the device delete never waited for a lock")


def _deadlocks(*items: Any) -> list[Any]:
    return [x for x in items if "deadlock" in str(x).lower()]


async def race(
    rt: Runtime,
    admin: httpx.AsyncClient,
    device_id: int,
    gate: Gate,
    writer: Callable[[], Awaitable[Any]],
    caplog: pytest.LogCaptureFixture,
) -> Any:
    """writer (held at the gate) vs DELETE /api/devices/{device_id}. Returns the writer's
    result (or exception)."""
    caplog.set_level(logging.DEBUG)
    task = asyncio.create_task(writer())
    await asyncio.wait_for(gate.reached.wait(), 15)
    delete = asyncio.create_task(admin.delete(f"/api/devices/{device_id}"))
    try:
        await _delete_waits(rt)
    finally:  # never leave the writer hanging (a failed wait still ends the test)
        gate.released.set()
    res, r = await asyncio.gather(task, delete, return_exceptions=True)
    await rt.drain()
    logged = [rec.getMessage() + str(rec.exc_info or "") for rec in caplog.records]
    assert _deadlocks(res, r, *logged) == [], (res, r, _deadlocks(*logged))
    assert not isinstance(r, BaseException), r
    assert r.status_code == 204, r.text
    assert await q(rt, "SELECT id FROM devices WHERE id = :d", d=device_id) == []
    assert await q(rt, "SELECT id FROM sensors WHERE device_id = :d", d=device_id) == []
    return res


async def _alert_errors(rt: Runtime, monkeypatch: pytest.MonkeyPatch) -> list[BaseException]:
    """Exceptions of the engine's passes (the loop only logs them)."""
    errors: list[BaseException] = []
    real = rt.alerts._pass  # noqa: SLF001

    async def recorded() -> int:
        try:
            return await real()
        except Exception as exc:
            errors.append(exc)
            raise

    monkeypatch.setattr(rt.alerts, "_pass", recorded)
    return errors


@pytest.mark.parametrize("grouped", [False, True], ids=["individual", "grouped"])
async def test_delete_while_engine_records_send_results(
    rt: Runtime,
    admin: httpx.AsyncClient,
    clock: FakeClock,
    box: Box,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    grouped: bool,
) -> None:
    """The message was sent; the engine records the results (UPDATE alert_state, for a grouped
    message also device_incidents / members) and writes `notification_sent` while the device is
    deleted. (A grouped message with held members wrote `alert_grouped` events before, which
    took the device's FOR KEY SHARE early by accident; the individual send did not.)"""
    hook = await channel(admin, "hook")
    if not grouped:
        await settings(admin, alert_grouping_enabled=False)
    dev, ids = await lab(admin)
    await rule(admin, [hook])
    await all_up(rt, clock, ids)
    errors = await _alert_errors(rt, monkeypatch)
    gate = hold_add_event(monkeypatch, "notification_sent")
    if grouped:
        for n in T3:
            await feed(rt, clock, ids[n], DOWN)
        writer = tick(rt, clock, 30)
    else:
        writer = feed(rt, clock, ids["Ping"], DOWN)
    await race(rt, admin, dev["id"], gate, lambda: writer, caplog)
    assert box.stages() == (["incident_problem"] if grouped else ["problem"]), box.log()
    assert _deadlocks(*errors) == [] and errors == [], errors


async def test_delete_while_engine_claims_and_opens_an_incident(
    rt: Runtime,
    admin: httpx.AsyncClient,
    clock: FakeClock,
    box: Box,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The claim locked the due row (alert_state) and opens a device incident (INSERT with a
    foreign key to the device) while the device is deleted."""
    hook = await channel(admin, "hook")
    dev, ids = await lab(admin)
    await rule(admin, [hook])
    await all_up(rt, clock, ids)
    errors = await _alert_errors(rt, monkeypatch)
    gate = Gate()
    real = incidents.GroupCtx._open  # noqa: SLF001

    async def held_open(self: Any, did: int, r: Any, w0: bool) -> Any:
        if not gate.used:
            await gate.hold()
        return await real(self, did, r, w0)

    monkeypatch.setattr(incidents.GroupCtx, "_open", held_open)
    await race(rt, admin, dev["id"], gate, lambda: feed(rt, clock, ids["Ping"], DOWN), caplog)
    assert _deadlocks(*errors) == [] and errors == [], errors
    assert box.items == []


async def test_delete_while_engine_applies_a_status_change(
    rt: Runtime,
    admin: httpx.AsyncClient,
    clock: FakeClock,
    box: Box,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """apply_event upserted the sensor's alert_state row and writes its `notification_held`
    event (rule delay) while the device is deleted."""
    hook = await channel(admin, "hook")
    dev, ids = await lab(admin)
    await rule(admin, [hook], delay_s=600)
    await all_up(rt, clock, ids)
    gate = hold_add_event(monkeypatch, "notification_held")
    await race(rt, admin, dev["id"], gate, lambda: feed(rt, clock, ids["Ping"], DOWN), caplog)
    assert box.items == []


async def test_delete_while_device_incident_is_acknowledged(
    rt: Runtime,
    admin: httpx.AsyncClient,
    clock: FakeClock,
    box: Box,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """POST /api/device-incidents/{id}/acknowledge locked the incident and its sensors and
    writes the `acknowledge` events while the device is deleted."""
    hook = await channel(admin, "hook")
    dev, ids = await lab(admin)
    await rule(admin, [hook])
    await all_up(rt, clock, ids)
    for n in T3:
        await feed(rt, clock, ids[n], DOWN)
    await tick(rt, clock, 30)
    [inc] = await q(rt, "SELECT id FROM device_incidents")
    gate = hold_add_event(monkeypatch, "acknowledge")
    res = await race(
        rt,
        admin,
        dev["id"],
        gate,
        lambda: admin.post(f"/api/device-incidents/{inc['id']}/acknowledge", json={}),
        caplog,
    )
    assert not isinstance(res, BaseException), res
    # committed before the delete went on; the response is read after it: 404 when the
    # incident is gone by then (never a 500)
    assert res.status_code in (200, 404), res.text
    acks = await q(rt, "SELECT message FROM events WHERE kind = 'acknowledge'")
    assert len(acks) == 3 and all(f"device incident #{inc['id']}" in a["message"] for a in acks)


async def test_delete_while_sensor_is_acknowledged(
    rt: Runtime,
    admin: httpx.AsyncClient,
    clock: FakeClock,
    box: Box,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """POST /api/sensors/{id}/acknowledge locked the sensor and writes the `acknowledge` event
    while the device is deleted."""
    dev, ids = await lab(admin, names=("Ping",))
    await all_up(rt, clock, ids)
    await feed(rt, clock, ids["Ping"], DOWN)
    gate = hold_add_event(monkeypatch, "acknowledge")
    res = await race(
        rt,
        admin,
        dev["id"],
        gate,
        lambda: admin.post(f"/api/sensors/{ids['Ping']}/acknowledge", json={}),
        caplog,
    )
    assert not isinstance(res, BaseException), res
    assert res.status_code == 200, res.text
    assert len(await q(rt, "SELECT id FROM events WHERE kind = 'acknowledge'")) == 1
