"""[next] Deleting a device (or its group) while the poller writes a status change of one of its
sensors must not deadlock.

Lock orders before the fix:
- poller (processor.persist): sensors row FOR UPDATE -> the status_change event INSERT takes
  FOR KEY SHARE on its devices / groups rows (foreign keys);
- DELETE devices (cascade): devices row -> sensors rows (ON DELETE CASCADE);
- DELETE groups (cascade): groups row -> devices -> sensors.
Poller sensor -> device, delete device -> sensor: a cycle. The fix: the poller locks the root
rows first (group, device: FOR KEY SHARE, which only conflicts with a delete / key change), then
the sensor.
"""

from __future__ import annotations

import asyncio
import random
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.poller import processor
from netmon.poller.processor import persist
from netmon.poller.types import CheckResult
from netmon.runtime import Runtime
from tests.conftest import default_group_id, make_device, make_sensor, requires_db

pytestmark = [requires_db, pytest.mark.usefixtures("clean")]

UP = CheckResult(True, "", {"latency_ms": 1.0, "packet_loss_pct": 0.0})
DOWN = CheckResult(False, "Host unreachable")


async def _delete(rt: Runtime, table: str, row_id: int) -> None:
    async with rt.sessionmaker() as session:
        await session.execute(text(f"DELETE FROM {table} WHERE id = :i"), {"i": row_id})  # noqa: S608
        await session.commit()


def _deadlocks(results: list[Any]) -> list[BaseException]:
    return [r for r in results if isinstance(r, BaseException) and "deadlock" in str(r).lower()]


@pytest.mark.parametrize("root", ["devices", "groups"])
async def test_delete_root_while_status_change_is_written(
    rt: Runtime, admin: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch, root: str
) -> None:
    """Deterministic: the poller is held inside its transaction right before the event INSERT
    (the sensor row is locked), the delete starts and waits, then the poller continues."""
    gid = None
    if root == "groups":
        r = await admin.post(
            "/api/groups", json={"name": "doomed", "parent_id": await default_group_id(admin)}
        )
        assert r.status_code == 201, r.text
        gid = r.json()["id"]
    dev = await make_device(admin, name="victim", **({"group_id": gid} if gid else {}))
    sid = (await make_sensor(admin, dev["id"], "ping"))["id"]
    await persist(rt, sid, UP, 1.0, datetime.now(UTC))
    await rt.drain()

    reached, release = asyncio.Event(), asyncio.Event()
    real = processor.events_svc.add_status_change

    async def held(session: Any, **kw: Any) -> Any:
        reached.set()
        await release.wait()
        return await real(session, **kw)

    monkeypatch.setattr(processor.events_svc, "add_status_change", held)
    poll = asyncio.create_task(persist(rt, sid, DOWN, 1.0, datetime.now(UTC)))
    await asyncio.wait_for(reached.wait(), 10)
    delete = asyncio.create_task(_delete(rt, root, gid if root == "groups" else dev["id"]))
    await asyncio.sleep(0.3)  # the delete is now waiting for a lock the poller holds
    release.set()
    results = await asyncio.gather(poll, delete, return_exceptions=True)
    assert _deadlocks(results) == [], results
    assert not isinstance(results[1], BaseException), results[1]
    async with rt.sessionmaker() as session:
        left = (
            await session.execute(text("SELECT count(*) FROM sensors WHERE id = :s"), {"s": sid})
        ).scalar_one()
    assert left == 0


async def test_stress_delete_devices_while_polling(rt: Runtime, admin: httpx.AsyncClient) -> None:
    """Many devices deleted while their sensors flap: no deadlock, every delete succeeds."""
    n = 40
    sids: dict[int, list[int]] = {}
    for i in range(n):
        dev = await make_device(admin, name=f"d{i}", host=f"10.9.{i // 200}.{i % 200 + 1}")
        sids[dev["id"]] = [
            (await make_sensor(admin, dev["id"], "ping", name=f"p{j}"))["id"] for j in range(2)
        ]
    stop = asyncio.Event()
    errors: list[BaseException] = []

    async def poller(sid: int) -> None:
        raw = UP
        while not stop.is_set():
            raw = DOWN if raw is UP else UP
            try:
                if await persist(rt, sid, raw, 1.0, datetime.now(UTC)) is None:
                    return  # the sensor was deleted
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)
                return

    async def deleter(did: int) -> None:
        await asyncio.sleep(random.uniform(0.0, 0.5))
        try:
            await _delete(rt, "devices", did)
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    pollers = [asyncio.create_task(poller(s)) for ss in sids.values() for s in ss]
    await asyncio.gather(*(deleter(d) for d in sids))
    stop.set()
    await asyncio.gather(*pollers)
    await rt.drain()
    assert _deadlocks(errors) == [], errors
    assert errors == []
    async with rt.sessionmaker() as session:
        assert (await session.execute(text("SELECT count(*) FROM devices"))).scalar_one() == 0
