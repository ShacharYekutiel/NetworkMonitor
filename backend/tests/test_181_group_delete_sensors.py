"""[1.8.1] DELETE /api/groups/{id} of a group (or a subgroup) holding a device with sensors.

A database restored from a dump (ops/restore.sh, a PostgreSQL major upgrade) has its foreign
keys re-created in the dump's order (by table name), so `events_device_id_fkey`'s ON DELETE
trigger on `devices` fires BEFORE the `sensors_device_id_fkey` cascade, the reverse of a
database built by the migrations. One `DELETE FROM groups` then updates the same events row
twice (group_id, then device_id SET NULL); the second update re-checks events.sensor_id (the
row was already written by this transaction) after the sensor was deleted but before its own
SET NULL ran: `ForeignKeyViolationError events_sensor_id_fkey` and a 500, nothing deleted.

`restored_fk_order` re-creates `sensors_device_id_fkey` (identical definition) so its trigger
sorts after the events one, as in a restored database, and puts the fresh order back after.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime

import httpx
import pytest
from sqlalchemy import text

from netmon.poller.processor import persist
from netmon.poller.types import CheckResult
from netmon.runtime import Runtime
from tests.conftest import default_group_id, make_device, make_sensor, requires_db

pytestmark = [requires_db]

DOWN = CheckResult(False, "Connection to port 1 refused")
UP = CheckResult(True, "", {"latency_ms": 1.0})

SENSORS_FK = (
    "ALTER TABLE sensors DROP CONSTRAINT sensors_device_id_fkey, ADD CONSTRAINT "
    "sensors_device_id_fkey FOREIGN KEY (device_id) REFERENCES devices(id) ON DELETE CASCADE"
)
EVENTS_FK = (
    "ALTER TABLE events DROP CONSTRAINT events_device_id_fkey, ADD CONSTRAINT "
    "events_device_id_fkey FOREIGN KEY (device_id) REFERENCES devices(id) ON DELETE SET NULL"
)


async def _ddl(rt: Runtime, sql: str) -> None:
    async with rt.sessionmaker() as session:
        await session.execute(text(sql))
        await session.commit()


async def _events_trigger_first(rt: Runtime) -> bool:
    async with rt.sessionmaker() as session:
        names = (
            await session.execute(
                text(
                    "SELECT c.conname FROM pg_trigger t JOIN pg_constraint c "
                    "ON c.oid = t.tgconstraint WHERE t.tgrelid = 'devices'::regclass "
                    "AND c.conname IN ('events_device_id_fkey', 'sensors_device_id_fkey') "
                    "AND t.tgfoid::regproc::text LIKE '%_del%' ORDER BY t.tgname"
                )
            )
        ).scalars()
        return list(names) == ["events_device_id_fkey", "sensors_device_id_fkey"]


@pytest.fixture
async def restored_fk_order(rt: Runtime, clean: None) -> AsyncIterator[None]:
    await rt.drain()
    await _ddl(rt, SENSORS_FK)
    assert await _events_trigger_first(rt)
    yield
    await rt.drain()
    await _ddl(rt, EVENTS_FK)  # back to the order the migrations build
    assert not await _events_trigger_first(rt)


async def _tree(rt: Runtime, admin: httpx.AsyncClient, *, sub: bool, n: int = 1) -> dict:
    root = await default_group_id(admin)
    g = (await admin.post("/api/groups", json={"name": "doomed", "parent_id": root})).json()
    holder = g
    if sub:
        r = await admin.post("/api/groups", json={"name": "sub", "parent_id": g["id"]})
        holder = r.json()
    sids = []
    for i in range(n):
        dev = await make_device(admin, group_id=holder["id"], name=f"d{i}", host=f"192.0.2.{i + 1}")
        for j in range(2):
            sid = (await make_sensor(admin, dev["id"], "tcp_port", {"port": 1}, name=f"t{j}"))["id"]
            # status_change events carry sensor_id, device_id and group_id
            await persist(rt, sid, UP, 1.0, datetime.now(UTC))
            await persist(rt, sid, DOWN, 1.0, datetime.now(UTC))
            sids.append(sid)
    await rt.drain()
    return {"gid": g["id"], "holder": holder["id"], "sids": sids}


@pytest.mark.parametrize("sub", [False, True], ids=["direct", "subgroup"])
async def test_delete_group_with_sensors_restored_fk_order(
    rt: Runtime, admin: httpx.AsyncClient, restored_fk_order: None, sub: bool
) -> None:
    t = await _tree(rt, admin, sub=sub, n=2)
    async with rt.sessionmaker() as session:
        held = (
            await session.execute(
                text("SELECT count(*) FROM events WHERE sensor_id = ANY(:s) AND group_id = :g"),
                {"s": t["sids"], "g": t["holder"]},
            )
        ).scalar_one()
    assert held > 0  # the precondition: events that reference group, device and sensor
    r = await admin.delete(f"/api/groups/{t['gid']}")
    assert r.status_code == 204, r.text
    assert (await admin.get(f"/api/groups/{t['gid']}")).status_code == 404
    assert (await admin.get("/api/sensors")).json()["total"] == 0
    async with rt.sessionmaker() as session:
        left = (
            await session.execute(
                text(
                    "SELECT count(*) FROM events WHERE sensor_id IS NOT NULL "
                    "OR device_id IS NOT NULL OR group_id = :g"
                ),
                {"g": t["gid"]},
            )
        ).scalar_one()
    assert left == 0  # the events stay, unlinked (ON DELETE SET NULL)


async def test_delete_group_with_sensors(rt: Runtime, admin: httpx.AsyncClient) -> None:
    """The order the migrations build (a fresh or migrated database)."""
    t = await _tree(rt, admin, sub=True)
    r = await admin.delete(f"/api/groups/{t['gid']}")
    assert r.status_code == 204, r.text
    assert (await admin.get("/api/sensors")).json()["total"] == 0
