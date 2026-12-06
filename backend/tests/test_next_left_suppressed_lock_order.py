"""[1.9] The alert engine's "left maintenance" / "left flapping" passes (AlertEngine.
left_maintenance / left_flapping) re-arm suppressed alert_state rows. Before 1.9 they locked
those rows `FOR UPDATE OF s` with no ORDER BY and no root lock: in the order the plan returned
them, and over every device at once.

`DELETE FROM devices` locks the device, its sensors, then (ON DELETE CASCADE, per sensor) their
alert_state rows: sensor A's rows before sensor B's. A pass that locks (rule 1, sensor B) before
(rule 2, sensor A) - ascending primary key, or the scan order - while the delete holds (2, A)
and waits for (1, B) closes a cycle (40P01). An ORDER BY alone does not help here (it IS the
primary-key order); the fix takes the lock order of services.sensors.lock_device_roots: the
devices FOR KEY SHARE, then the sensors FOR KEY SHARE (ascending ids), then the alert_state rows
in ascending (rule_id, sensor_id).

Deterministic: a third transaction holds (2, A); the delete starts and waits for it (holding the
device, both sensors); the pass starts and waits (before: holding (1, B), for (2, A); after: for
the device root, holding nothing); then the third transaction ends."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

import asyncpg
import httpx
import pytest
from sqlalchemy import text

from netmon.alerts import engine as engine_mod
from netmon.runtime import Runtime
from netmon.services import sensors as sensors_svc
from tests.conftest import _plain, make_device, make_sensor, requires_db
from tests.grouping_helpers import channel, q, rule
from tests.test_next_delete_alert_lock_order import _deadlocks

pytestmark = requires_db

FLAG = {"flapping": "flap_suppressed", "maintenance": "maintenance_suppressed"}


async def waiters(rt: Runtime, n: int, timeout: float = 10.0) -> list[str]:
    """Until `n` backends of the test database wait for a lock; their queries."""
    end = time.monotonic() + timeout
    rows: list[dict[str, Any]] = []
    while time.monotonic() < end:
        rows = await q(
            rt,
            "SELECT query FROM pg_stat_activity WHERE datname = current_database() "
            "AND wait_event_type = 'Lock'",
        )
        if len(rows) >= n:
            return [r["query"] for r in rows]
        await asyncio.sleep(0.02)
    raise AssertionError(f"expected {n} lock waiters, saw {rows}")


async def _setup(
    rt: Runtime, admin: httpx.AsyncClient, flag: str
) -> tuple[int, int, int, int, int]:
    hook = await channel(admin, "hook")
    r1 = int((await rule(admin, [hook], name="R1"))["id"])
    r2 = int((await rule(admin, [hook], name="R2"))["id"])
    assert r1 < r2
    d = await make_device(admin, name="victim", host="10.77.0.1")
    a = int((await make_sensor(admin, d["id"], "ping", name="A"))["id"])
    b = int((await make_sensor(admin, d["id"], "ping", name="B"))["id"])
    assert a < b
    async with rt.sessionmaker() as s:
        await s.execute(text("DELETE FROM alert_state"))
        # physical order (1, B) before (2, A): the order a scan returns them
        for rid, sid in ((r1, b), (r2, a)):
            await s.execute(
                text(
                    f"INSERT INTO alert_state (rule_id, sensor_id, status, problem_since, "  # noqa: S608
                    f"primary_sent_at, {flag}) VALUES (:r, :s, 'down', now(), now(), true)"
                ),
                {"r": rid, "s": sid},
            )
        await s.commit()
    return int(d["id"]), a, b, r1, r2


@pytest.mark.parametrize("kind", ["flapping", "maintenance"])
async def test_left_pass_while_device_is_deleted(
    rt: Runtime, admin: httpx.AsyncClient, caplog: pytest.LogCaptureFixture, kind: str
) -> None:
    caplog.set_level(logging.DEBUG)
    assert rt.alerts is not None
    did, a, b, _r1, r2 = await _setup(rt, admin, FLAG[kind])
    blocker = await asyncpg.connect(_plain(rt.settings.database_url))
    try:
        tr = blocker.transaction()
        await tr.start()
        await blocker.execute(
            "SELECT 1 FROM alert_state WHERE rule_id = $1 AND sensor_id = $2 FOR UPDATE", r2, a
        )

        async def delete() -> None:
            async with rt.sessionmaker() as s:
                await s.execute(text("DELETE FROM devices WHERE id = :d"), {"d": did})
                await s.commit()

        deleting = asyncio.create_task(delete())
        await waiters(rt, 1)  # the delete holds the device and both sensors, waits for (2, A)
        passing = asyncio.create_task(
            rt.alerts.left_flapping([a, b]) if kind == "flapping" else rt.alerts.left_maintenance()
        )
        try:
            await waiters(rt, 2)
        finally:
            await tr.rollback()
        res = await asyncio.gather(deleting, passing, return_exceptions=True)
    finally:
        await blocker.close()
    await rt.drain()
    logged = [rec.getMessage() + str(rec.exc_info or "") for rec in caplog.records]
    assert _deadlocks(*res, *logged) == [], (res, _deadlocks(*logged))
    assert all(not isinstance(x, BaseException) for x in res), res
    assert await q(rt, "SELECT id FROM devices WHERE id = :d", d=did) == []
    assert await q(rt, "SELECT rule_id FROM alert_state") == []


@pytest.mark.parametrize("kind", ["flapping", "maintenance"])
async def test_left_pass_lock_order(
    rt: Runtime, admin: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """The statements of a pass: device roots, then sensor keys, then the alert_state rows
    ORDER BY rule_id, sensor_id FOR UPDATE; and the rows are re-armed."""
    assert rt.alerts is not None
    _did, a, b, r1, r2 = await _setup(rt, admin, FLAG[kind])
    order: list[Any] = []
    real_text = engine_mod.text
    real_roots, real_keys = sensors_svc.lock_device_roots, sensors_svc.lock_sensor_keys

    def spy_text(sql: str) -> Any:
        flat = " ".join(str(sql).split())
        if "FOR UPDATE" in flat.upper():
            order.append(("rows", flat))
        return real_text(sql)

    async def spy_roots(session: Any, device_ids: Any) -> set[int]:
        order.append(("roots", sorted(device_ids)))
        return await real_roots(session, device_ids)

    async def spy_keys(session: Any, sensor_ids: Any = (), **kw: Any) -> set[int]:
        order.append(("keys", sorted(sensor_ids)))
        return await real_keys(session, sensor_ids, **kw)

    monkeypatch.setattr(engine_mod, "text", spy_text)
    monkeypatch.setattr(sensors_svc, "lock_device_roots", spy_roots)
    monkeypatch.setattr(sensors_svc, "lock_sensor_keys", spy_keys)
    if kind == "flapping":
        await rt.alerts.left_flapping([a, b])
    else:
        await rt.alerts.left_maintenance()
    monkeypatch.undo()
    assert [x[0] for x in order] == ["roots", "keys", "rows"], order
    assert order[0][1] == [_did] and order[1][1] == [a, b]
    assert order[2][1].endswith("ORDER BY s.rule_id, s.sensor_id FOR UPDATE OF s"), order[2]
    got = await q(
        rt,
        f"SELECT rule_id, sensor_id, {FLAG[kind]} AS f FROM alert_state ORDER BY rule_id",  # noqa: S608
    )
    # primary already sent: the suppression marker is cleared (no second DOWN)
    assert got == [
        {"rule_id": r1, "sensor_id": b, "f": False},
        {"rule_id": r2, "sensor_id": a, "f": False},
    ], got
