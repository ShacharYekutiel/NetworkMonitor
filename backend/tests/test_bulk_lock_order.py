"""Bulk sensor endpoints lock their sensor rows in ascending id order.

`POST /api/sensors/bulk-impact`, `bulk-severity`, `bulk-event-noise` and `bulk-delete` each
`SELECT ... FOR UPDATE` all their sensors first. Without `ORDER BY` the rows are locked in the
scan's order (heap order for a sequential scan, which an UPDATE changes), so two concurrent
bulk operations on overlapping sets could each hold one row the other one waits for: a
deadlock. With `ORDER BY id` every bulk operation locks in the same order.

The test makes the heap order differ from the id order (the lower id is updated, so its new
row version comes after the higher id's), holds the higher id's lock from another connection,
and checks that the bulk transaction, while it waits for that lock, already holds the lower
id's lock (it took the lower id first)."""

from __future__ import annotations

import asyncio
import time
from typing import Any

import asyncpg
import httpx
import pytest
from sqlalchemy import text

from netmon.runtime import Runtime
from tests.conftest import _plain, make_device, make_sensor, requires_db

pytestmark = requires_db

BULK: dict[str, dict[str, Any]] = {
    "bulk-impact": {"impact": "warning"},
    "bulk-severity": {"severity_down": "minor"},
    "bulk-event-noise": {"event_noise": {"flap": "off"}},
    "bulk-delete": {},
}


async def _blocked_on_sensor_lock(conn: asyncpg.Connection) -> bool:
    rows = await conn.fetch(
        "SELECT query FROM pg_stat_activity WHERE datname = current_database() "
        "AND pid <> pg_backend_pid() AND wait_event_type = 'Lock'"
    )
    return any("FROM sensors" in r["query"] for r in rows)


@pytest.mark.parametrize("endpoint", sorted(BULK))
async def test_bulk_locks_sensors_in_id_order(
    rt: Runtime, admin: httpx.AsyncClient, endpoint: str
) -> None:
    d = await make_device(admin, name="sw", host="10.9.0.7")
    low = (await make_sensor(admin, d["id"], "ping", name="low"))["id"]
    high = (await make_sensor(admin, d["id"], "ping", name="high"))["id"]
    assert low < high
    async with rt.sessionmaker() as s:
        # the lower id's live row version now sits after the higher id's in the heap
        await s.execute(text("UPDATE sensors SET name = 'low2' WHERE id = :i"), {"i": low})
        await s.commit()
    url = _plain(rt.settings.database_url)
    holder = await asyncpg.connect(url)
    probe = await asyncpg.connect(url)
    try:
        tr = holder.transaction()
        await tr.start()
        await holder.execute("SELECT id FROM sensors WHERE id = $1 FOR UPDATE", high)
        bulk = asyncio.create_task(
            admin.post(
                f"/api/sensors/{endpoint}", json={"sensor_ids": [high, low], **BULK[endpoint]}
            )
        )
        deadline = time.monotonic() + 30
        while not await _blocked_on_sensor_lock(probe):
            assert not bulk.done(), (await bulk).text
            assert time.monotonic() < deadline, "the bulk request never waited for a sensor lock"
            await asyncio.sleep(0.05)
        # the bulk transaction waits for `high`; it must already hold `low`
        with pytest.raises(asyncpg.LockNotAvailableError):
            async with probe.transaction():
                await probe.execute("SELECT id FROM sensors WHERE id = $1 FOR UPDATE NOWAIT", low)
        await tr.commit()
        r = await asyncio.wait_for(bulk, 60)
    finally:
        await holder.close()
        await probe.close()
    assert r.status_code == 200, r.text
