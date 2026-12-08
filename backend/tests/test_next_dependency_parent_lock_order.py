"""[1.9] Dependency writers lock the referenced PARENT devices (FOR KEY SHARE) with the roots,
before they update any dependent row.

`DELETE /api/devices/{P}` locks P `FOR UPDATE` and then UPDATEs P's dependents
(`reset_dependents`: devices, then groups whose `dependency_device_id` is P). A dependency
writer that already UPDATEd such a dependent row and only then points a row at P (its foreign
key check takes `FOR KEY SHARE` on P) closed a cycle with it (40P01):

- POST /api/devices/dependencies: UPDATEs A (a dependent of P), then sets B -> P;
- PATCH /api/devices/{A} / PATCH /api/groups/{G} (a dependent of P) with a move and a new
  sensor of P: the move is flushed first, then the dependency change re-checks the foreign key
  on P (the row version is the transaction's own, so PostgreSQL checks it even though
  `dependency_device_id` did not change).

The fix: every dependency writer locks the referenced parent devices (and their groups) FOR KEY
SHARE, ascending, through `services.sensors.lock_device_roots`, before it touches a dependent
row. The device delete then waits for the writer at P's FOR UPDATE, before its dependents.

Deterministic: the writer is held right after it UPDATEd the dependent row (flushed), the
delete starts and is seen waiting for a lock (pg_stat_activity), then the writer continues."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

import httpx
import pytest

from netmon.infra.bindings import vhost_guard
from netmon.runtime import Runtime
from netmon.services import dependencies as deps
from tests.conftest import default_group_id, make_device, make_sensor, requires_db
from tests.grouping_helpers import q
from tests.test_next_delete_alert_lock_order import Gate, _deadlocks

pytestmark = requires_db

# the device delete waits at P (fixed) or at a dependent row of P (before the fix)
DELETE_WAITS = [
    "SELECT id FROM devices WHERE id = % FOR UPDATE",
    "UPDATE devices SET dependency_mode = 'none'%",
    "UPDATE groups SET dependency_mode = 'none'%",
    "DELETE FROM devices%",
]
RESET = {"dependency_mode": "none", "dependency_device_id": None}


async def delete_waits(rt: Runtime, timeout: float = 10.0) -> None:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        rows = await q(
            rt,
            "SELECT pid FROM pg_stat_activity WHERE datname = current_database() "
            "AND wait_event_type = 'Lock' AND query ILIKE ANY(:ps)",
            ps=DELETE_WAITS,
        )
        if rows:
            return
        await asyncio.sleep(0.02)
    raise AssertionError("the device delete never waited for a lock")


def hold_second_validation(monkeypatch: pytest.MonkeyPatch) -> Gate:
    """POST /api/devices/dependencies: held before item 2 is validated, with item 1 flushed."""
    gate = Gate()
    real = deps.validated_dependency
    calls = 0

    async def held(session: Any, dep: Any, loc: list[Any]) -> Any:
        nonlocal calls
        calls += 1
        if calls == 2 and not gate.used:
            await session.flush()
            await gate.hold()
        return await real(session, dep, loc)

    monkeypatch.setattr(deps, "validated_dependency", held)
    return gate


def hold_move_warnings(monkeypatch: pytest.MonkeyPatch) -> Gate:
    """PATCH device / group: held right after the move was flushed."""
    gate = Gate()
    real = vhost_guard.vhost_move_warnings

    async def held(session: Any, **kw: Any) -> Any:
        if not gate.used:
            await gate.hold()
        return await real(session, **kw)

    monkeypatch.setattr(vhost_guard, "vhost_move_warnings", held)
    return gate


async def race(
    rt: Runtime,
    admin: httpx.AsyncClient,
    gate: Gate,
    writer: Any,
    parent: int,
    caplog: pytest.LogCaptureFixture,
) -> tuple[Any, Any]:
    caplog.set_level(logging.DEBUG)
    first = asyncio.create_task(writer())
    try:
        await asyncio.wait_for(gate.reached.wait(), 15)
        second = asyncio.create_task(admin.delete(f"/api/devices/{parent}"))
        await delete_waits(rt)
    finally:
        gate.released.set()
    res = await asyncio.gather(first, second, return_exceptions=True)
    await rt.drain()
    logged = [rec.getMessage() + str(rec.exc_info or "") for rec in caplog.records]
    assert _deadlocks(*res, *logged) == [], (res, _deadlocks(*logged))
    assert all(not isinstance(x, BaseException) for x in res), res
    return res[0], res[1]


async def dep_of(rt: Runtime, table: str, row: int) -> dict[str, Any]:
    got = await q(
        rt,
        f"SELECT dependency_mode, dependency_device_id FROM {table} WHERE id = :i",  # noqa: S608
        i=row,
    )
    return got[0]


async def test_bulk_dependencies_vs_parent_delete(
    rt: Runtime,
    admin: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    parent = (await make_device(admin, name="parent", host="10.79.0.1"))["id"]
    a = (await make_device(admin, name="a", host="10.79.0.2"))["id"]
    b = (await make_device(admin, name="b", host="10.79.0.3"))["id"]
    r = await admin.post(
        "/api/devices/dependencies",
        json={"items": [{"device_id": a, "dependency": {"mode": "device", "device_id": parent}}]},
    )
    assert r.status_code == 200, r.text
    gate = hold_second_validation(monkeypatch)
    body = {
        "items": [
            {"device_id": a, "dependency": {"mode": "none"}},
            {"device_id": b, "dependency": {"mode": "device", "device_id": parent}},
        ]
    }
    w, d = await race(
        rt,
        admin,
        gate,
        lambda: admin.post("/api/devices/dependencies", json=body),
        parent,
        caplog,
    )
    assert w.status_code == 200, w.text
    assert d.status_code == 204, d.text
    # the delete ran after the write: B's new dependency on the deleted parent was reset
    assert await dep_of(rt, "devices", a) == {
        "dependency_mode": "none",
        "dependency_device_id": None,
    }
    assert await dep_of(rt, "devices", b) == {
        "dependency_mode": "none",
        "dependency_device_id": None,
    }


async def test_patch_device_vs_parent_delete(
    rt: Runtime,
    admin: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    parent = (await make_device(admin, name="parent", host="10.79.0.1"))["id"]
    a = (await make_device(admin, name="a", host="10.79.0.2"))["id"]
    sid = (await make_sensor(admin, parent, "ping", name="P"))["id"]
    r = await admin.post("/api/groups", json={"name": "elsewhere"})
    assert r.status_code == 201, r.text
    target = r.json()["id"]
    r = await admin.patch(
        f"/api/devices/{a}", json={"dependency": {"mode": "device", "device_id": parent}}
    )
    assert r.status_code == 200, r.text
    gate = hold_move_warnings(monkeypatch)
    body = {
        "group_id": target,
        "dependency": {"mode": "device", "device_id": parent, "sensor_id": sid},
    }
    w, d = await race(
        rt, admin, gate, lambda: admin.patch(f"/api/devices/{a}", json=body), parent, caplog
    )
    assert w.status_code == 200, w.text
    assert d.status_code == 204, d.text
    assert await dep_of(rt, "devices", a) == {
        "dependency_mode": "none",
        "dependency_device_id": None,
    }


async def test_patch_group_vs_parent_delete(
    rt: Runtime,
    admin: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    parent = (await make_device(admin, name="parent", host="10.79.0.1"))["id"]
    sid = (await make_sensor(admin, parent, "ping", name="P"))["id"]
    root = await default_group_id(admin)
    r = await admin.post(
        "/api/groups",
        json={"name": "g", "dependency": {"mode": "device", "device_id": parent}},
    )
    assert r.status_code == 201, r.text
    g = r.json()["id"]
    gate = hold_move_warnings(monkeypatch)
    body = {
        "parent_id": root,
        "dependency": {"mode": "device", "device_id": parent, "sensor_id": sid},
    }
    w, d = await race(
        rt, admin, gate, lambda: admin.patch(f"/api/groups/{g}", json=body), parent, caplog
    )
    assert w.status_code == 200, w.text
    assert d.status_code == 204, d.text
    assert await dep_of(rt, "groups", g) == {
        "dependency_mode": "none",
        "dependency_device_id": None,
    }
