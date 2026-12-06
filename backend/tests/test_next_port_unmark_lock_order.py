"""[1.9] Removing a port's "important" mark (PUT /api/devices/{id}/ports/{if}/importance,
`true` -> `false` / `null`) deletes the port's interface sensor (netmon.ports.mark_sensor.apply
-> api.sensors.delete_rows) in the same transaction that first writes the port's
`port_importance_overrides` row, a child of the device (ON DELETE CASCADE).

Before the fix that transaction locked: the override row, then the sensor FOR UPDATE, with no
root lock. `DELETE FROM devices` (or `DELETE FROM groups` -> devices) locks the device row, then
cascades: the sensors first (their foreign key is the older one), then the override rows. So
unmark: override -> sensor, delete: (device ->) sensor -> override: a cycle (40P01). The fix
takes the roots (group, device: FOR KEY SHARE, services.sensors.lock_device_roots) first, before
any row of the device, for the whole transaction; the delete then waits for the unmark (or the
unmark for the delete) instead of deadlocking.

Deterministic, in the style of test_next_delete_deadlock.py: the unmark is held inside its
transaction right after the override write (right before mark_sensor.apply), the delete starts
and is seen waiting for a lock (pg_stat_activity), then the unmark continues."""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.poller import processor
from netmon.poller.processor import persist
from netmon.poller.types import CheckResult
from netmon.ports import mark_sensor
from netmon.runtime import Runtime
from tests.conftest import default_group_id, requires_db
from tests.test_13 import _lab
from tests.test_next_delete_alert_lock_order import Gate, _deadlocks
from tests.test_next_delete_sensor_lock_order import lock_waiter

pytestmark = requires_db


async def _sql(rt: Runtime, sql: str, **kw: Any) -> list[Any]:
    async with rt.sessionmaker() as s:
        res = await s.execute(text(sql), kw)
        rows = list(res.all()) if res.returns_rows else []
        await s.commit()
        return rows


def hold_apply(monkeypatch: pytest.MonkeyPatch) -> Gate:
    """The first mark_sensor.apply waits at the gate (the override row is written, the port's
    sensor not locked yet)."""
    gate = Gate()
    real = mark_sensor.apply

    async def held(session: Any, ctx: Any, device: Any, eff: Any) -> Any:
        if not gate.used:
            await gate.hold()
        return await real(session, ctx, device, eff)

    monkeypatch.setattr(mark_sensor, "apply", held)
    return gate


@pytest.mark.parametrize("new", [False, None], ids=["false", "auto"])
@pytest.mark.parametrize("root", ["devices", "groups"])
async def test_unmark_while_device_or_group_is_deleted(
    rt: Runtime,
    admin: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    root: str,
    new: bool | None,
) -> None:
    caplog.set_level(logging.DEBUG)
    a, _ = await _lab(rt, admin)
    gid = None
    if root == "groups":
        r = await admin.post(
            "/api/groups", json={"name": "doomed", "parent_id": await default_group_id(admin)}
        )
        assert r.status_code == 201, r.text
        gid = r.json()["id"]
        r = await admin.patch(f"/api/devices/{a}", json={"group_id": gid})
        assert r.status_code == 200, r.text
    # port 1 is not important by the criteria: `null` deletes its sensor as `false` does
    r = await admin.put(f"/api/devices/{a}/ports/1/importance", json={"important": True})
    assert r.status_code == 200, r.text
    sid = r.json()["sensor_effect"]["sensor_created"]["sensor_id"]
    assert sid is not None

    gate = hold_apply(monkeypatch)
    unmark = asyncio.create_task(
        admin.put(f"/api/devices/{a}/ports/1/importance", json={"important": new})
    )
    await asyncio.wait_for(gate.reached.wait(), 15)
    target = gid if root == "groups" else a
    delete = asyncio.create_task(_sql(rt, f"DELETE FROM {root} WHERE id = :i", i=target))  # noqa: S608
    try:
        await lock_waiter(rt, f"%DELETE FROM {root}%")
    finally:
        gate.released.set()
    res = await asyncio.gather(unmark, delete, return_exceptions=True)
    await rt.drain()
    logged = [rec.getMessage() + str(rec.exc_info or "") for rec in caplog.records]
    assert _deadlocks(*res, *logged) == [], (res, _deadlocks(*logged))
    assert not isinstance(res[1], BaseException), res[1]
    assert not isinstance(res[0], BaseException), res[0]
    # the unmark committed first (it held the device's root lock), then the delete removed
    # everything; the response is read after the commit: the port may already be gone (404)
    assert res[0].status_code in (200, 404), res[0].text
    assert await _sql(rt, "SELECT id FROM sensors WHERE id = :s", s=sid) == []
    assert await _sql(rt, "SELECT id FROM devices WHERE id = :d", d=a) == []


async def test_unmark_while_poller_writes_the_port_sensor_status(
    rt: Runtime,
    admin: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The poller holds group / device FOR KEY SHARE and the port sensor FOR NO KEY UPDATE and
    is held before its status-change event; the unmark (roots first: compatible) waits for the
    sensor, then deletes it: no cycle."""
    caplog.set_level(logging.DEBUG)
    a, _ = await _lab(rt, admin)
    r = await admin.put(f"/api/devices/{a}/ports/1/importance", json={"important": True})
    assert r.status_code == 200, r.text
    sid = r.json()["sensor_effect"]["sensor_created"]["sensor_id"]
    await persist(rt, sid, CheckResult(True, "", {}), 1.0, datetime.now(UTC))
    await rt.drain()
    gate = Gate()
    real = processor.events_svc.add_status_change

    async def held(session: Any, **kw: Any) -> Any:
        if not gate.used:
            await gate.hold()
        return await real(session, **kw)

    monkeypatch.setattr(processor.events_svc, "add_status_change", held)
    poll = asyncio.create_task(persist(rt, sid, CheckResult(False, "down"), 1.0, datetime.now(UTC)))
    await asyncio.wait_for(gate.reached.wait(), 15)
    unmark = asyncio.create_task(
        admin.put(f"/api/devices/{a}/ports/1/importance", json={"important": False})
    )
    try:
        await lock_waiter(rt, "%FROM sensors%FOR UPDATE%")
    finally:
        gate.released.set()
    res = await asyncio.gather(poll, unmark, return_exceptions=True)
    await rt.drain()
    logged = [rec.getMessage() + str(rec.exc_info or "") for rec in caplog.records]
    assert _deadlocks(*res, *logged) == [], (res, _deadlocks(*logged))
    assert not isinstance(res[1], BaseException), res[1]
    assert res[1].status_code == 200, res[1].text
    assert res[1].json()["sensor_effect"]["sensor_deleted"][0]["sensor_id"] == sid
    assert await _sql(rt, "SELECT id FROM sensors WHERE id = :s", s=sid) == []
