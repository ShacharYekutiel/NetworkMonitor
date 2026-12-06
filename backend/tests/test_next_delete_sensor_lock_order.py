"""[1.9] Deleting a sensor while the alert engine writes for it must not deadlock, and the one lock
order of services.sensors.lock_device_roots (groups -> devices -> sensors -> device_incidents ->
alert_state -> events) must not create a new cycle between the engine and the device incident
acknowledge.

`DELETE FROM sensors` (DELETE /api/sensors/{id}, POST /api/sensors/bulk-delete) locks the sensor
row, then its ON DELETE CASCADE children, among them its alert_state rows. Before 1.9 the engine
locked / updated those rows first (claim: FOR UPDATE SKIP LOCKED; results: UPDATE) and only then
INSERTed an event whose foreign key takes FOR KEY SHARE on the sensor: child -> sensor in the
engine, sensor -> child in the delete, a cycle (40P01). The engine now takes the sensors' FOR KEY
SHARE before their rows (services.sensors.lock_sensor_keys), the delete takes group, device and
then the sensor FOR UPDATE.

With the engine holding sensors' FOR KEY SHARE, the incident acknowledge (incident FOR UPDATE,
then its sensors FOR UPDATE) would have formed a new cycle with the engine (sensors, then the
device's incidents): the acknowledge now locks the device's sensors before the incident.

Each case is deterministic, in the style of test_next_delete_alert_lock_order.py: the writer is
held inside its transaction right before the critical step, the other transaction starts and is
seen waiting for a lock (pg_stat_activity), then the writer continues.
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
from tests.conftest import requires_db
from tests.grouping_helpers import (
    DOWN,
    UP,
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
from tests.test_next_delete_alert_lock_order import (
    T3,
    Gate,
    _alert_errors,
    _deadlocks,
    hold_add_event,
)

pytestmark = requires_db


async def lock_waiter(rt: Runtime, pattern: str, timeout: float = 10.0) -> None:
    """Until a backend whose current query matches `pattern` (ILIKE) waits for a lock."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        rows = await q(
            rt,
            "SELECT pid FROM pg_stat_activity WHERE datname = current_database() "
            "AND wait_event_type = 'Lock' AND query ILIKE :p",
            p=pattern,
        )
        if rows:
            return
        await asyncio.sleep(0.02)
    raise AssertionError(f"no backend running {pattern!r} ever waited for a lock")


async def contend(
    rt: Runtime,
    gate: Gate,
    writer: Callable[[], Awaitable[Any]],
    other: Callable[[], Awaitable[Any]],
    pattern: str,
    caplog: pytest.LogCaptureFixture,
) -> tuple[Any, Any]:
    """writer (held at the gate) vs other (seen waiting for a lock). Returns both results
    (or exceptions); asserts that neither of them, nor anything logged, is a deadlock."""
    caplog.set_level(logging.DEBUG)
    task = asyncio.create_task(writer())
    await asyncio.wait_for(gate.reached.wait(), 15)
    second = asyncio.create_task(other())
    try:
        await lock_waiter(rt, pattern)
    finally:  # never leave the writer hanging (a failed wait still ends the test)
        gate.released.set()
    res, r = await asyncio.gather(task, second, return_exceptions=True)
    await rt.drain()
    logged = [rec.getMessage() + str(rec.exc_info or "") for rec in caplog.records]
    assert _deadlocks(res, r, *logged) == [], (res, r, _deadlocks(*logged))
    return res, r


def sensor_delete(admin: httpx.AsyncClient, sid: int, bulk: bool) -> Callable[[], Awaitable[Any]]:
    if bulk:
        return lambda: admin.post("/api/sensors/bulk-delete", json={"sensor_ids": [sid]})
    return lambda: admin.delete(f"/api/sensors/{sid}")


async def _deleted(rt: Runtime, r: Any, sid: int, bulk: bool) -> None:
    assert not isinstance(r, BaseException), r
    assert r.status_code == (200 if bulk else 204), r.text
    assert await q(rt, "SELECT id FROM sensors WHERE id = :s", s=sid) == []
    assert await q(rt, "SELECT sensor_id FROM alert_state WHERE sensor_id = :s", s=sid) == []


# the delete waits either at the sensor row (fixed) or at its alert_state rows (before)
SENSOR_DELETE = "%FROM sensors%"


@pytest.mark.parametrize("bulk", [False, True], ids=["single", "bulk"])
async def test_sensor_delete_while_engine_records_send_results(
    rt: Runtime,
    admin: httpx.AsyncClient,
    clock: FakeClock,
    box: Box,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    bulk: bool,
) -> None:
    """The problem was sent; the engine records the results (UPDATE alert_state) and writes the
    `notification_sent` event (FOR KEY SHARE on the sensor) while the sensor is deleted."""
    hook = await channel(admin, "hook")
    await settings(admin, alert_grouping_enabled=False)
    _, ids = await lab(admin)
    await rule(admin, [hook])
    await all_up(rt, clock, ids)
    errors = await _alert_errors(rt, monkeypatch)
    gate = hold_add_event(monkeypatch, "notification_sent")
    sid = ids["Ping"]
    _, r = await contend(
        rt,
        gate,
        lambda: feed(rt, clock, sid, DOWN),
        sensor_delete(admin, sid, bulk),
        SENSOR_DELETE,
        caplog,
    )
    await _deleted(rt, r, sid, bulk)
    assert box.stages() == ["problem"], box.log()
    assert errors == [], errors
    # written before the delete went on (its sensor reference then cleared by the delete)
    sent = await q(rt, "SELECT sensor_id, sensor_name FROM events WHERE kind = 'notification_sent'")
    assert sent == [{"sensor_id": None, "sensor_name": "Ping"}], sent


@pytest.mark.parametrize("bulk", [False, True], ids=["single", "bulk"])
async def test_sensor_delete_while_engine_claims_and_opens_an_incident(
    rt: Runtime,
    admin: httpx.AsyncClient,
    clock: FakeClock,
    box: Box,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    bulk: bool,
) -> None:
    """The claim locked the due row (alert_state FOR UPDATE SKIP LOCKED), opens a device
    incident and writes the `notification_held` event (grouping window) of the sensor while
    the sensor is deleted."""
    hook = await channel(admin, "hook")
    _, ids = await lab(admin)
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
    sid = ids["Ping"]
    _, r = await contend(
        rt,
        gate,
        lambda: feed(rt, clock, sid, DOWN),
        sensor_delete(admin, sid, bulk),
        SENSOR_DELETE,
        caplog,
    )
    await _deleted(rt, r, sid, bulk)
    assert errors == [], errors
    assert box.items == []


async def test_incident_acknowledge_while_engine_applies_a_status_change(
    rt: Runtime,
    admin: httpx.AsyncClient,
    clock: FakeClock,
    box: Box,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The engine applies a status change of a member of the incident (HTTP recovers): it holds
    the sensor's FOR KEY SHARE and is about to lock the device's incidents when the incident is
    acknowledged (its sensors FOR UPDATE). The acknowledge takes the sensors before the
    incident, so it waits there holding nothing the engine needs; incident first, it would hold
    the incident the engine waits for while waiting for the sensor the engine holds (40P01)."""
    hook = await channel(admin, "hook")
    _, ids = await lab(admin)
    await rule(admin, [hook])
    await all_up(rt, clock, ids)
    for n in T3:
        await feed(rt, clock, ids[n], DOWN)
    await tick(rt, clock, 30)
    [inc] = await q(rt, "SELECT id, state FROM device_incidents")
    assert inc["state"] == "notified", inc
    errors = await _alert_errors(rt, monkeypatch)
    gate = Gate()
    real = incidents.lock_incidents

    async def held_lock(session: Any, device_ids: Any, incident_ids: Any = ()) -> set[int]:
        if not gate.used and set(device_ids):
            await gate.hold()
        return await real(session, device_ids, incident_ids)

    monkeypatch.setattr(incidents, "lock_incidents", held_lock)
    res, ack = await contend(
        rt,
        gate,
        lambda: feed(rt, clock, ids["HTTP"], UP),
        lambda: admin.post(f"/api/device-incidents/{inc['id']}/acknowledge", json={}),
        "%FROM sensors%FOR UPDATE%",
        caplog,
    )
    assert not isinstance(res, BaseException), res
    assert not isinstance(ack, BaseException), ack
    assert ack.status_code == 200, ack.text
    assert errors == [], errors
    # the acknowledge went on after the engine committed: HTTP is up by then, not acknowledged
    acks = await q(rt, "SELECT sensor_id FROM events WHERE kind = 'acknowledge' ORDER BY sensor_id")
    assert [a["sensor_id"] for a in acks] == sorted([ids["Ping"], ids["Port1"]]), acks
    [inc2] = await q(
        rt, "SELECT ack_at, recovery_check_at FROM device_incidents WHERE id = :i", i=inc["id"]
    )
    # the engine applied the change (G5: the member's recovery is evaluated)
    assert inc2["ack_at"] is not None and inc2["recovery_check_at"] is not None, inc2
