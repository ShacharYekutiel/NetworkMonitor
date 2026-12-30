"""[1.10.0 search] The record store's modes (architecture § 15.2.22) on throwaway databases at
the migration head, in both database modes where the server allows (CI runs the suite twice):

- the bootstrap converts the migration's empty plain table (hypertable / daily partitions) with
  the SAME columns and indexes as the migration; a non-empty plain table is kept (`table` mode);
  a second bootstrap changes nothing;
- plain PostgreSQL: partitions ahead (only while the feature is ON), a partition dropped once its
  upper bound is older than the retention (also while the feature is OFF);
- TimescaleDB: compression and retention policies from the settings, re-applied on a change;
  without the retention policy the loop drops old chunks;
- `table` mode: batched DELETE;
- usage numbers (size, oldest record, row estimate)."""

from __future__ import annotations

import secrets
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import asyncpg
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from netmon.aws.flowlogs import rawstore
from netmon.runtime import Runtime
from tests.conftest import TEST_DATABASE_URL, _plain, db_url_for, requires_db

pytestmark = requires_db
INSERT = (
    "INSERT INTO cloud_traffic_records (start_ts, end_ts, source_id, exporter_id, src_ip, dst_ip, "
    "action, direction, counted) VALUES ($1, $1, 1, 1, '10.0.0.1', '10.0.0.2', 1, 2, true)"
)


class _Clock:
    def __init__(self, now: datetime) -> None:
        self.t = now

    def now(self) -> datetime:
        return self.t


async def _fresh(mode: str, rt: Runtime) -> AsyncIterator[dict[str, Any]]:
    from netmon.db import timescale
    from netmon.db.engine import make_engine
    from netmon.db.migrate import run_migrations

    assert TEST_DATABASE_URL
    if mode == "timescale" and rt.settings.netmon_disable_timescale:
        pytest.skip("suite runs in forced fallback mode")
    name = f"netmon_test_raw_{secrets.token_hex(3)}"
    adm = await asyncpg.connect(_plain(TEST_DATABASE_URL))
    await adm.execute(f'CREATE DATABASE "{name}"')
    url = db_url_for(name)
    engine = make_engine(url.replace("postgresql://", "postgresql+asyncpg://"))
    try:
        await run_migrations(engine, secret_key="raw-store-test-key-000000000000000000")
        enabled = await timescale.bootstrap(engine, 90, disabled=(mode == "fallback"))
        if mode == "timescale" and not enabled:
            pytest.skip("TimescaleDB not available")
        frt = SimpleNamespace(
            engine=engine,
            sessionmaker=async_sessionmaker(engine, expire_on_commit=False),
            clock=_Clock(datetime.now(UTC)),
            timescale_enabled=enabled,
            flow_records=None,
            flow_records_mode=None,
        )
        yield {"engine": engine, "url": url, "rt": frt, "timescale": enabled}
    finally:
        await engine.dispose()
        await adm.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        await adm.close()


async def _shape(url: str) -> tuple[list[Any], list[Any]]:
    c = await asyncpg.connect(url)
    try:
        cols = [
            tuple(r)
            for r in await c.fetch(
                "SELECT column_name, data_type, is_nullable, column_default FROM "
                "information_schema.columns WHERE table_name = 'cloud_traffic_records' "
                "ORDER BY ordinal_position"
            )
        ]
        idx = [
            (r["indexname"], r["indexdef"].split(" USING ")[1].replace("btree ", ""))
            for r in await c.fetch(
                "SELECT indexname, indexdef FROM pg_indexes WHERE tablename = "
                "'cloud_traffic_records' "
                "ORDER BY indexname"
            )
        ]
        checks = sorted(
            r["conname"]
            for r in await c.fetch(
                "SELECT conname FROM pg_constraint WHERE conrelid = "
                "'cloud_traffic_records'::regclass AND contype = 'c'"
            )
        )
    finally:
        await c.close()
    return cols, idx + [("checks", ",".join(checks))]


async def test_runtime_mode(rt: Runtime) -> None:
    want = "partitioned" if not rt.timescale_enabled else "hypertable"
    assert rt.flow_records_mode == want
    assert rawstore.state_of(rt).mode == want


@pytest.mark.parametrize("mode", ["timescale", "fallback"])
async def test_bootstrap_converts_empty_table_like_the_migration(mode: str, rt: Runtime) -> None:
    async for env in _fresh(mode, rt):
        url, engine, frt = env["url"], env["engine"], env["rt"]
        before = await _shape(url)
        assert len(before[1]) == 7  # six indexes + the CHECK names
        st = await rawstore.bootstrap(engine, env["timescale"], {})
        want = "hypertable" if mode == "timescale" else "partitioned"
        assert st.mode == want
        assert await _shape(url) == before
        c = await asyncpg.connect(url)
        try:
            kind = await c.fetchval(
                "SELECT relkind::text FROM pg_class WHERE relname = $1", rawstore.TABLE
            )
            assert kind == ("p" if mode == "fallback" else "r")
            if mode == "timescale":
                assert st.compression is True and st.retention_policy is True
                jobs = {
                    r["proc_name"]: r["config"]
                    for r in await c.fetch(
                        "SELECT proc_name, config::text AS config FROM "
                        "timescaledb_information.jobs WHERE hypertable_name = $1",
                        rawstore.TABLE,
                    )
                }
                assert "policy_retention" in jobs and "72:00:00" in jobs["policy_retention"]
                assert any(k.startswith("policy_compression") for k in jobs)
        finally:
            await c.close()
        # idempotent: a second start keeps the mode and the shape
        st2 = await rawstore.bootstrap(engine, env["timescale"], {})
        assert st2.mode == want and await _shape(url) == before
        # a write lands (partition on demand in plain PostgreSQL)
        frt.flow_records = st2
        now = frt.clock.now()
        await rawstore.ensure_partitions(frt, [now.date()])
        c = await asyncpg.connect(url)
        try:
            await c.execute(INSERT, now)
            assert await c.fetchval("SELECT count(*) FROM cloud_traffic_records") == 1
        finally:
            await c.close()
        # usage
        c = await asyncpg.connect(url)
        try:
            await c.execute("ANALYZE cloud_traffic_records")
        finally:
            await c.close()
        u = await rawstore.usage(frt)
        assert u["table_bytes"] and u["table_bytes"] > 0
        assert u["oldest_record_at"] is not None
        # switching the database mode later never rewrites the stored records
        st3 = await rawstore.bootstrap(engine, not env["timescale"], {})
        assert st3.mode == want


@pytest.mark.parametrize("mode", ["timescale", "fallback"])
async def test_non_empty_plain_table_stays_and_deletes_in_batches(mode: str, rt: Runtime) -> None:
    async for env in _fresh(mode, rt):
        url, engine, frt = env["url"], env["engine"], env["rt"]
        now = frt.clock.now()
        c = await asyncpg.connect(url)
        try:
            await c.execute(INSERT, now - timedelta(hours=100))
            await c.execute(INSERT, now)
        finally:
            await c.close()
        st = await rawstore.bootstrap(engine, env["timescale"], {})
        assert st.mode == "table"
        frt.flow_records = st
        out = await rawstore.run_retention(frt, {}, feature_on=False, now=now)
        assert out["flow_records"] == 1
        c = await asyncpg.connect(url)
        try:
            assert await c.fetchval("SELECT count(*) FROM cloud_traffic_records") == 1
            assert (
                await c.fetchval(
                    "SELECT relkind::text FROM pg_class WHERE relname = $1", rawstore.TABLE
                )
                == "r"
            )
        finally:
            await c.close()


async def test_partitions_ahead_and_drop_by_retention(rt: Runtime) -> None:
    async for env in _fresh("fallback", rt):
        url, engine, frt = env["url"], env["engine"], env["rt"]
        frt.flow_records = await rawstore.bootstrap(engine, False, {})
        now = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
        frt.clock.t = now
        # feature OFF: nothing created
        await rawstore.run_retention(frt, {}, feature_on=False, now=now)
        assert await rawstore._existing_partitions(frt) == set()  # noqa: SLF001
        # feature ON: today and the next two days
        await rawstore.run_retention(frt, {}, feature_on=True, now=now)
        assert await rawstore._existing_partitions(frt) == {  # noqa: SLF001
            "cloud_traffic_records_p20261210",
            "cloud_traffic_records_p20261211",
            "cloud_traffic_records_p20261212",
        }
        # an old day with a row, then the retention drops the partitions entirely older
        old = now - timedelta(days=5)
        kept = (now - timedelta(days=3)).date()  # upper bound Dec 8 00:00 > cutoff Dec 7 12:00
        await rawstore.ensure_partitions(frt, [old.date(), (now - timedelta(days=4)).date(), kept])
        c = await asyncpg.connect(url)
        try:
            await c.execute(INSERT, old)
            await c.execute(INSERT, now)
        finally:
            await c.close()
        # 72 h (cutoff Dec 7 12:00): the partitions of Dec 5 and Dec 6 go (upper bounds before
        # the cutoff), Dec 7 stays; the feature OFF does not stop the drop
        out = await rawstore.run_retention(frt, {}, feature_on=False, now=now)
        assert out["flow_record_partitions"] == 2
        names = await rawstore._existing_partitions(frt)  # noqa: SLF001
        assert "cloud_traffic_records_p20261205" not in names
        assert "cloud_traffic_records_p20261206" not in names
        assert {"cloud_traffic_records_p20261207", "cloud_traffic_records_p20261210"} <= names
        c = await asyncpg.connect(url)
        try:
            assert await c.fetchval("SELECT count(*) FROM cloud_traffic_records") == 1
            # a row without its partition fails (the ingest path ensures partitions first)
            with pytest.raises(asyncpg.PostgresError):
                await c.execute(INSERT, now + timedelta(days=30))
        finally:
            await c.close()
        u = await rawstore.usage(frt)
        assert u["table_bytes"] > 0


async def test_timescale_policies_reapplied_and_drop_chunks(rt: Runtime) -> None:
    async for env in _fresh("timescale", rt):
        url, engine, frt = env["url"], env["engine"], env["rt"]
        frt.flow_records = await rawstore.bootstrap(engine, True, {})
        cfg = {
            "cloud_traffic_raw_retention_hours": 24,
            "cloud_traffic_raw_compress_after_hours": 2,
            "cloud_traffic_raw_chunk_minutes": 30,
        }
        await rawstore.settings_changed(frt, cfg)
        c = await asyncpg.connect(url)
        try:
            jobs = {
                r["proc_name"]: r["config"]
                for r in await c.fetch(
                    "SELECT proc_name, config::text AS config FROM timescaledb_information.jobs "
                    "WHERE hypertable_name = $1",
                    rawstore.TABLE,
                )
            }
            assert "24:00:00" in jobs["policy_retention"]
            comp = next(v for k, v in jobs.items() if k.startswith("policy_compression"))
            assert "02:00:00" in comp
            iv = await c.fetchval(
                "SELECT time_interval FROM timescaledb_information.dimensions WHERE "
                "hypertable_name = $1",
                rawstore.TABLE,
            )
            assert iv == timedelta(minutes=30)
            now = frt.clock.now()
            await c.execute(INSERT, now - timedelta(hours=50))
            await c.execute(INSERT, now)
        finally:
            await c.close()
        # without the policy API the loop drops old chunks itself
        frt.flow_records.retention_policy = False
        await rawstore.run_retention(frt, cfg, feature_on=True, now=frt.clock.now())
        c = await asyncpg.connect(url)
        try:
            assert await c.fetchval("SELECT count(*) FROM cloud_traffic_records") == 1
        finally:
            await c.close()
