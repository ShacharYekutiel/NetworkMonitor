"""[1.9] POST /api/tree/move (and the `tree.move` operation, same `apply_move`) vs
DELETE /api/devices/{P}, when the move takes both P and a row that depends on P.

`apply_move` writes the moved groups first, then the moved devices (one UPDATE per chunk). A
group G with `dependency_device_id = P` is therefore written (FOR NO KEY UPDATE) before P. The
device delete locks P FOR UPDATE first and then UPDATEs P's dependents (`reset_dependents`),
waiting for G; the move then UPDATEs P and waits for the delete: a deadlock (40P01). The same
cycle exists inside one devices chunk (a dependent device updated before P) and through
`dependency_sensor_id` (the delete's cascade SET NULLs it), only not deterministically.

The fix (the 1.9 dependency-writer rule): `apply_move` locks its roots first, FOR KEY SHARE in
ascending order (`lock_device_roots`): the moved devices, the devices the moved rows depend on
(directly or through a sensor), the moved groups and the target group. The device delete then
waits for P before it touches any dependent, and both complete.

Deterministic: the move is held after the groups UPDATE (its first audit `record_many`), the
delete starts and is seen waiting for a lock, then the move continues."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx
import pytest

from netmon.runtime import Runtime
from netmon.services import audit as audit_svc
from tests.conftest import default_group_id, make_device, make_sensor, requires_db
from tests.grouping_helpers import q
from tests.test_next_delete_alert_lock_order import Gate, _deadlocks
from tests.test_next_delete_sensor_lock_order import lock_waiter
from tests.test_ops_convert_b import start, wait_done

pytestmark = requires_db


def hold_first_audit_batch(monkeypatch: pytest.MonkeyPatch) -> Gate:
    """The first `audit.record_many` (right after the moved groups' UPDATE) waits at the gate."""
    gate = Gate()
    real = audit_svc.record_many

    async def held(session: Any, ctx: Any, rows: Any) -> Any:
        if not gate.used:
            await gate.hold()
        return await real(session, ctx, rows)

    monkeypatch.setattr(audit_svc, "record_many", held)
    return gate


async def _group(c: httpx.AsyncClient, name: str, parent_id: int, **kw: Any) -> int:
    r = await c.post("/api/groups", json={"name": name, "parent_id": parent_id, **kw})
    assert r.status_code == 201, r.text
    return int(r.json()["id"])


@pytest.mark.parametrize(
    ("via_sensor", "operation"),
    [(False, False), (True, False), (False, True)],
    ids=["device-endpoint", "sensor-endpoint", "device-operation"],
)
async def test_move_parent_and_dependent_group_while_parent_is_deleted(
    rt: Runtime,
    admin: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    via_sensor: bool,
    operation: bool,
) -> None:
    root = await default_group_id(admin)
    target = await _group(admin, "T", root)
    parent = (await make_device(admin, name="parent", host="10.79.0.1", group_id=root))["id"]
    sid = (await make_sensor(admin, parent, "ping", name="P"))["id"] if via_sensor else None
    dep = {"mode": "device", "device_id": parent, "sensor_id": sid}
    grp = await _group(admin, "G", root, dependency=dep)
    got = await q(rt, "SELECT dependency_device_id FROM groups WHERE id = :g", g=grp)
    assert got == [{"dependency_device_id": parent}], got

    gate = hold_first_audit_batch(monkeypatch)
    caplog.set_level(logging.DEBUG)
    body = {"device_ids": [parent], "group_ids": [grp], "target_group_id": target}

    async def mover() -> Any:
        if not operation:
            return await admin.post("/api/tree/move", json=body)
        r = await start(admin, "tree.move", body)
        assert r.status_code == 202, r.text
        return await wait_done(admin, r.json()["operation"]["id"])

    move = asyncio.create_task(mover())
    await asyncio.wait_for(gate.reached.wait(), 15)
    delete = asyncio.create_task(admin.delete(f"/api/devices/{parent}"))
    try:
        # before the fix: reset_dependents waits for G; after: the delete waits for P
        await lock_waiter(rt, "%")  # the move is held in Python: the delete
    finally:
        gate.released.set()
    res = await asyncio.gather(move, delete, return_exceptions=True)
    await rt.drain()
    logged = [rec.getMessage() + str(rec.exc_info or "") for rec in caplog.records]
    assert _deadlocks(*res, *logged) == [], (res, _deadlocks(*logged))
    assert all(not isinstance(x, BaseException) for x in res), res
    if operation:
        assert res[0]["state"] == "succeeded", res[0]
        assert res[0]["counters"]["moved_devices"] == 1, res[0]
        assert res[0]["counters"]["moved_groups"] == 1, res[0]
    else:
        assert res[0].status_code == 200, res[0].text
    assert res[1].status_code == 204, res[1].text
    got = await q(
        rt,
        "SELECT parent_id, dependency_mode, dependency_device_id, dependency_sensor_id "
        "FROM groups WHERE id = :g",
        g=grp,
    )
    assert got == [
        {
            "parent_id": target,
            "dependency_mode": "none",
            "dependency_device_id": None,
            "dependency_sensor_id": None,
        }
    ], got
    assert await q(rt, "SELECT id FROM devices WHERE id = :d", d=parent) == []
