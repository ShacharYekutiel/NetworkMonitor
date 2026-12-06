"""[1.9] `devices.dependency_sensor_id` / `groups.dependency_sensor_id` reference sensors
`ON DELETE SET NULL`: deleting a sensor also UPDATEs the OTHER devices (and groups) that depend
on it, which takes FOR NO KEY UPDATE on their rows - after the sensor row (the cascade runs
inside the DELETE). Before the fix only the sensor's own group / device were root-locked, so a
transaction that holds such a dependent device row and then waits for a lock the sensor delete
holds closed a cycle (40P01):

- DELETE /api/devices/{parent}: `reset_dependents` UPDATEs the dependent device first, then
  `DELETE FROM devices` waits for the parent's FOR KEY SHARE held by the sensor delete, which
  waits for the dependent row in its SET NULL;
- POST /api/devices/dependencies: UPDATEs one dependent device, then points another one at the
  sensor (its foreign key check waits for the sensor's FOR UPDATE).

The fix: every sensor-delete path locks, after the roots and before the sensor rows, the
dependent groups / devices FOR NO KEY UPDATE (ascending ids, each level after its roots), and
the device delete locks its own row before it touches its dependents (root first).

Deterministic, in the style of test_next_delete_deadlock.py: the sensor delete is held inside
its transaction right before the DELETE (the sensor is locked FOR UPDATE), the other request
starts and is seen waiting for a lock (pg_stat_activity), then the delete continues."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx
import pytest

from netmon.api import sensors as sensors_api
from netmon.runtime import Runtime
from netmon.services import sensors as sensors_svc
from netmon.templates import apply as apply_mod
from tests.conftest import make_device, make_sensor, requires_db
from tests.grouping_helpers import q
from tests.test_13 import _lab
from tests.test_next_delete_alert_lock_order import Gate, _deadlocks
from tests.test_next_delete_sensor_lock_order import lock_waiter

pytestmark = requires_db


def hold_delete_rows(monkeypatch: pytest.MonkeyPatch) -> Gate:
    gate = Gate()
    real = sensors_api.delete_rows

    async def held(session: Any, ctx: Any, rows: Any, **kw: Any) -> Any:
        if not gate.used:
            await gate.hold()
        return await real(session, ctx, rows, **kw)

    monkeypatch.setattr(sensors_api, "delete_rows", held)
    return gate


async def depend(admin: httpx.AsyncClient, child: int, parent: int, sid: int | None) -> None:
    dep = {"mode": "device", "device_id": parent, "sensor_id": sid}
    r = await admin.post(
        "/api/devices/dependencies", json={"items": [{"device_id": child, "dependency": dep}]}
    )
    assert r.status_code == 200, r.text


async def run(
    rt: Runtime,
    gate: Gate,
    deleter: Any,
    other: Any,
    pattern: str,
    caplog: pytest.LogCaptureFixture,
) -> list[Any]:
    caplog.set_level(logging.DEBUG)
    first = asyncio.create_task(deleter())
    await asyncio.wait_for(gate.reached.wait(), 15)
    second = asyncio.create_task(other())
    try:
        await lock_waiter(rt, pattern)
    finally:
        gate.released.set()
    res = await asyncio.gather(first, second, return_exceptions=True)
    await rt.drain()
    logged = [rec.getMessage() + str(rec.exc_info or "") for rec in caplog.records]
    assert _deadlocks(*res, *logged) == [], (res, _deadlocks(*logged))
    assert all(not isinstance(x, BaseException) for x in res), res
    return res


@pytest.mark.parametrize("bulk", [False, True], ids=["single", "bulk"])
async def test_sensor_delete_while_its_device_is_deleted(
    rt: Runtime,
    admin: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    bulk: bool,
) -> None:
    parent = (await make_device(admin, name="parent", host="10.78.0.1"))["id"]
    child = (await make_device(admin, name="child", host="10.78.0.2"))["id"]
    sid = (await make_sensor(admin, parent, "ping", name="P"))["id"]
    await depend(admin, child, parent, sid)
    gate = hold_delete_rows(monkeypatch)
    if bulk:

        async def deleter() -> Any:
            return await admin.post("/api/sensors/bulk-delete", json={"sensor_ids": [sid]})
    else:

        async def deleter() -> Any:
            return await admin.delete(f"/api/sensors/{sid}")

    res = await run(
        rt,
        gate,
        deleter,
        lambda: admin.delete(f"/api/devices/{parent}"),
        "%devices%",
        caplog,
    )
    assert res[0].status_code in (200, 204), res[0].text
    assert res[1].status_code == 204, res[1].text
    got = await q(
        rt, "SELECT dependency_mode, dependency_sensor_id FROM devices WHERE id = :d", d=child
    )
    assert got == [{"dependency_mode": "none", "dependency_sensor_id": None}], got


async def test_sensor_delete_while_dependencies_are_written(
    rt: Runtime,
    admin: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    parent = (await make_device(admin, name="parent", host="10.78.0.1"))["id"]
    child = (await make_device(admin, name="child", host="10.78.0.2"))["id"]
    other = (await make_device(admin, name="other", host="10.78.0.3"))["id"]
    sid = (await make_sensor(admin, parent, "ping", name="P"))["id"]
    await depend(admin, child, parent, sid)
    gate = hold_delete_rows(monkeypatch)
    body = {
        "items": [
            {"device_id": child, "dependency": {"mode": "none"}},
            {
                "device_id": other,
                "dependency": {"mode": "device", "device_id": parent, "sensor_id": sid},
            },
        ]
    }
    res = await run(
        rt,
        gate,
        lambda: admin.delete(f"/api/sensors/{sid}"),
        lambda: admin.post("/api/devices/dependencies", json=body),
        "%devices%",
        caplog,
    )
    assert res[0].status_code == 204, res[0].text
    # the sensor is gone when the dependency write goes on: refused, nothing half-written
    assert res[1].status_code in (409, 422), res[1].text


async def test_every_sensor_delete_path_locks_dependents(
    rt: Runtime, admin: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pin: the single and bulk delete and the port unmark lock the groups / devices that
    depend on the deleted sensors (FOR NO KEY UPDATE) with the roots, before the sensor rows;
    the template apply passes the sensors it may delete the same way."""
    calls: list[tuple[list[int], list[int]]] = []
    real = sensors_svc._lock_groups_devices  # noqa: SLF001

    async def spy(session: Any, groups: Any, devices: Any, *, dependents_of: Any = ()) -> Any:
        calls.append((sorted(devices), sorted(dependents_of)))
        return await real(session, groups, devices, dependents_of=dependents_of)

    monkeypatch.setattr(sensors_svc, "_lock_groups_devices", spy)
    a, _ = await _lab(rt, admin)
    child = (await make_device(admin, name="child", host="10.78.0.2"))["id"]
    s1 = (await make_sensor(admin, a, "ping", name="P1"))["id"]
    s2 = (await make_sensor(admin, a, "ping", name="P2"))["id"]
    calls.clear()
    assert (await admin.delete(f"/api/sensors/{s1}")).status_code == 204
    assert calls == [([a], [s1])], calls
    calls.clear()
    r = await admin.post("/api/sensors/bulk-delete", json={"sensor_ids": [s2]})
    assert r.status_code == 200, r.text
    assert calls == [([a], [s2])], calls
    # port unmark: the child depends on the port's sensor; the SET NULL went through
    r = await admin.put(f"/api/devices/{a}/ports/1/importance", json={"important": True})
    assert r.status_code == 200, r.text
    port_sid = r.json()["sensor_effect"]["sensor_created"]["sensor_id"]
    await depend(admin, child, a, port_sid)
    calls.clear()
    r = await admin.put(f"/api/devices/{a}/ports/1/importance", json={"important": False})
    assert r.status_code == 200, r.text
    assert ([a], [port_sid]) in calls, calls
    got = await q(rt, "SELECT dependency_sensor_id FROM devices WHERE id = :d", d=child)
    assert got == [{"dependency_sensor_id": None}], got
    # template apply (needs SNMP to run here): it passes `dependents_of` to the root lock
    code = apply_mod._apply_template.__code__  # noqa: SLF001
    assert "lock_device_roots" in code.co_names and "maybe_deleted" in code.co_varnames
