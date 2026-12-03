"""[ops] QA (architecture § 18.12 "Upgrade from a 1.8.1 database"), in the suite's mode
(TimescaleDB or plain PostgreSQL with NETMON_DISABLE_TIMESCALE=1):

1. a database with data (devices, sensors, a scheduled discovery profile, a scheduled report,
   finished operations and an export file) is taken down to `0030` (the 1.8.1 schema):
   `operations` / `operation_failures` / both `configured_by` columns are gone, every other row
   is intact;
2. the app starts on it (`0030` → head): an empty panel, `configured_by` NULL (a schedule saved
   before the upgrade records nothing even with `operations.scheduled` ON), the export file of
   the dropped rows is removed as an orphan, the old endpoints answer as before;
3. down to `0030` and up again: the same, idempotent.
"""

from __future__ import annotations

import asyncio
import os
import secrets
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import asyncpg
import pytest

from netmon.db.migrate import migration_head, run_migrations
from tests.conftest import ADMIN, TEST_DATABASE_URL, _plain, db_url_for, requires_db
from tests.test_ops_qa_permissions import needs
from tests.test_ops_qa_restart import _client, _env_extra, _start_rt

pytestmark = requires_db
PRE = "0030"  # 1.8.1's head


@pytest.fixture
async def fresh_db() -> AsyncIterator[str]:
    assert TEST_DATABASE_URL
    name = f"netmon_test_opsup_{secrets.token_hex(3)}"
    conn = await asyncpg.connect(_plain(TEST_DATABASE_URL))
    await conn.execute(f'CREATE DATABASE "{name}"')
    await conn.close()
    yield db_url_for(name)
    conn = await asyncpg.connect(_plain(TEST_DATABASE_URL))
    await conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
    await conn.close()


async def fetch(url: str, sql: str, *args: Any) -> Any:
    conn = await asyncpg.connect(_plain(url))
    try:
        return await conn.fetchval(sql, *args)
    finally:
        await conn.close()


async def snapshot(url: str) -> dict[str, Any]:
    out = {}
    for t in ("users", "groups", "devices", "sensors", "discovery_profiles", "reports"):
        out[t] = await fetch(url, f"SELECT count(*) FROM {t}")  # noqa: S608 - fixed names
    out["impact"] = await fetch(url, "SELECT count(*) FROM sensors WHERE impact = 'warning'")
    out["profile"] = await fetch(
        url, "SELECT schedule_enabled::text || schedule_every_hours FROM discovery_profiles"
    )
    return out


async def downgrade(rt_url: str, rt: Any) -> None:
    from netmon.db.engine import make_engine

    engine = make_engine(rt_url.replace("postgresql://", "postgresql+asyncpg://"))
    try:
        await run_migrations(engine, secret_key=rt.secret_key, target=PRE)
    finally:
        await engine.dispose()


@needs("sensors.bulk_impact", "export.ports_csv", "discovery.scan")
async def test_upgrade_from_0030_with_data_down_and_up(fresh_db: str, tmp_path: Path) -> None:
    from netmon.discovery.scheduler import DiscoveryScheduler

    extra = _env_extra()
    rt, app = await _start_rt(fresh_db, tmp_path, extra)
    try:
        async with _client(app) as c:
            assert (await c.post("/api/setup", json=ADMIN)).status_code == 201
            gid = (await c.get("/api/groups", params={"parent_id": "root"})).json()["items"][0][
                "id"
            ]
            dev = (
                await c.post(
                    "/api/devices", json={"group_id": gid, "name": "sw1", "host": "127.0.96.1"}
                )
            ).json()
            sids = []
            for i in range(3):
                r = await c.post(
                    "/api/sensors",
                    json={"device_id": dev["id"], "type": "ping", "config": {}, "name": f"p{i}"},
                )
                sids.append(r.json()["id"])
            r = await c.post(
                "/api/discovery/profiles",
                json={
                    "name": "nightly",
                    "targets": ["127.0.97.1"],
                    "group_id": gid,
                    "options": {"ping": False, "tcp": False, "snmp_port": 1},
                    "schedule_enabled": True,
                    "schedule_every_hours": 24,
                },
            )
            assert r.status_code == 201, r.text
            for kind, params in (
                ("sensors.bulk_impact", {"sensor_ids": sids, "impact": "warning"}),
                ("export.ports_csv", {"device_id": dev["id"]}),
            ):
                r = await c.post(
                    "/api/operations",
                    json={"kind": kind, "request_id": str(uuid.uuid4()), "params": params},
                )
                assert r.status_code == 202, r.text
            for _ in range(200):
                if not rt.operations.live_handles():
                    break
                await asyncio.sleep(0.05)
            r = await c.patch("/api/auth/me", json={"preferences": {"operations.scheduled": True}})
            assert r.status_code == 200
        assert await fetch(fresh_db, "SELECT count(*) FROM operations") == 2
        assert len(os.listdir(rt.operations.store.root)) == 1
    finally:
        await rt.stop()
    before = await snapshot(fresh_db)
    assert before["impact"] == 3 and before["sensors"] == 3

    for round_ in (1, 2):
        # down to the 1.8.1 schema
        await downgrade(fresh_db, rt)
        assert await fetch(fresh_db, "SELECT version_num FROM alembic_version") == PRE
        assert not await fetch(fresh_db, "SELECT to_regclass('operations') IS NOT NULL")
        assert not await fetch(fresh_db, "SELECT to_regclass('operation_failures') IS NOT NULL")
        assert (
            await fetch(
                fresh_db,
                "SELECT count(*) FROM information_schema.columns "
                "WHERE column_name = 'configured_by'",
            )
            == 0
        )
        assert await snapshot(fresh_db) == before, round_
        # the app of this release starts on it
        rt, app = await _start_rt(fresh_db, tmp_path, extra)
        try:
            assert await fetch(fresh_db, "SELECT version_num FROM alembic_version") == (
                migration_head()
            )
            assert await snapshot(fresh_db) == before
            assert (
                await fetch(
                    fresh_db,
                    "SELECT count(*) FROM discovery_profiles WHERE configured_by IS NOT NULL",
                )
                == 0
            )
            assert os.listdir(rt.operations.store.root) == []  # orphan removed
            async with _client(app) as c:
                r = await c.post(
                    "/api/auth/login",
                    json={"username": ADMIN["username"], "password": ADMIN["password"]},
                )
                assert r.status_code == 200
                body = (await c.get("/api/operations")).json()
                assert body["items"] == [] and body["summary"]["unseen"] == 0
                assert (await c.get("/api/operations/history")).json()["total"] == 0
                me = (await c.get("/api/auth/me")).json()
                assert me["user"]["preferences"].get("operations.scheduled") is True
                # old endpoints as before
                assert (await c.get("/api/devices")).json()["total"] == 1
                r = await c.post(
                    "/api/sensors/bulk-impact",
                    json={"sensor_ids": [sids[0]], "impact": "none"},
                )
                assert r.status_code == 200 and r.json() == {"updated": 1}, r.text
                r = await c.post(
                    "/api/sensors/bulk-impact",
                    json={"sensor_ids": [sids[0]], "impact": "warning"},
                )
                assert r.json() == {"updated": 1}
                # a schedule saved before the upgrade records nothing (configured_by NULL)
                conn = await asyncpg.connect(_plain(fresh_db))
                try:
                    await conn.execute(
                        "UPDATE discovery_profiles SET next_run_at = now() - interval '1 m'"
                    )
                finally:
                    await conn.close()
                assert len(await DiscoveryScheduler(rt).run_due()) == 1
                await rt.discovery.wait()
                assert await fetch(fresh_db, "SELECT count(*) FROM operations") == 0
        finally:
            await rt.stop()
        before["profile"] = await fetch(
            fresh_db,
            "SELECT schedule_enabled::text || schedule_every_hours FROM discovery_profiles",
        )
