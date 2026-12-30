"""[1.10.0] part 2: migration `0045_aws_flow_logs` (found by `PLACEHOLDER = "P4-FL"`): upgrade
with existing device exporters (unchanged, `kind = 'device'`), idempotent re-run, downgrade
refusal while sources / cloud exporters exist, `NETMON_FORCE_DOWNGRADE=1` (device exporters and
their rows survive unchanged), both database modes, the lineage marker."""

from __future__ import annotations

import secrets
from typing import Any

import asyncpg
import pytest

from netmon.runtime import Runtime
from tests.conftest import (
    TEST_DATABASE_URL,
    _plain,
    db_url_for,
    migration_head,
    requires_db,
    revision_of,
)

pytestmark = requires_db


def _alembic(action: str, rev: str) -> Any:
    from alembic import command

    from netmon.db.migrate import _alembic_config

    def run(sync_conn: Any) -> None:
        cfg = _alembic_config()
        cfg.attributes["connection"] = sync_conn
        getattr(command, action)(cfg, rev)

    return run


def _lineage(head: str) -> set[str]:
    from alembic.script import ScriptDirectory

    from netmon.db.migrate import _alembic_config

    return {
        r.revision
        for r in ScriptDirectory.from_config(_alembic_config()).walk_revisions("base", head)
    }


async def _device_snapshot(c: asyncpg.Connection) -> list[Any]:
    ex = await c.fetch(
        "SELECT id, host(address) AS a, state, protocols, records_total FROM "
        "flow_exporters WHERE address IS NOT NULL ORDER BY id"
    )
    rows = await c.fetch(
        "SELECT exporter_id, if_index, direction, bytes FROM flow_if_1m ORDER BY 1, 2"
    )
    return [tuple(r) for r in ex] + [tuple(r) for r in rows]


@pytest.mark.parametrize("mode", ["timescale", "fallback"])
async def test_upgrade_downgrade(mode: str, rt: Runtime, monkeypatch: pytest.MonkeyPatch) -> None:
    from netmon.db import timescale
    from netmon.db.engine import make_engine

    assert TEST_DATABASE_URL
    if mode == "timescale" and rt.settings.netmon_disable_timescale:
        pytest.skip("suite runs in forced fallback mode")
    rev, before = revision_of("P4-FL")
    assert rev in _lineage(migration_head())
    name = f"netmon_test_pfl_{secrets.token_hex(3)}"
    adm = await asyncpg.connect(_plain(TEST_DATABASE_URL))
    await adm.execute(f'CREATE DATABASE "{name}"')
    await adm.close()
    url = db_url_for(name)
    engine = make_engine(url.replace("postgresql://", "postgresql+asyncpg://"))
    monkeypatch.delenv("NETMON_FORCE_DOWNGRADE", raising=False)
    try:
        async with engine.connect() as ac:
            await ac.run_sync(_alembic("upgrade", before))
            await ac.commit()
        enabled = await timescale.bootstrap(engine, 90, disabled=(mode == "fallback"))
        if mode == "timescale" and not enabled:
            pytest.skip("TimescaleDB not available")
        c = await asyncpg.connect(url)
        try:
            eid = await c.fetchval(
                "INSERT INTO flow_exporters (address, state, protocols, first_seen, last_seen, "
                "records_total) VALUES ('10.5.5.5', 'accepted', '{netflow9}', now(), now(), 7) "
                "RETURNING id"
            )
            await c.execute("INSERT INTO flow_if_1m VALUES (now(), $1, 3, 'in', 1000, 10, 1)", eid)
            snap = await _device_snapshot(c)
        finally:
            await c.close()
        async with engine.connect() as ac:
            await ac.run_sync(_alembic("upgrade", rev))
            await ac.commit()
        c = await asyncpg.connect(url)
        try:
            assert await _device_snapshot(c) == snap
            assert (
                await c.fetchval("SELECT kind FROM flow_exporters WHERE id = $1", eid) == "device"
            )
            for t in (
                "aws_flowlog_sources",
                "aws_flowlog_objects",
                "aws_flowlog_cwl_tail",
                "aws_flow_interfaces",
                "aws_flow_addresses",
            ):
                assert await c.fetchval("SELECT to_regclass($1) IS NOT NULL", t)
                # plain tables in both modes
                assert (
                    await c.fetchval("SELECT relkind::text FROM pg_class WHERE relname = $1", t)
                    == "r"
                )
            # a device exporter must keep its address; a duplicate device address is refused
            with pytest.raises(asyncpg.CheckViolationError):
                await c.execute(
                    "INSERT INTO flow_exporters (state, first_seen, last_seen) VALUES "
                    "('accepted', now(), now())"
                )
            with pytest.raises(asyncpg.UniqueViolationError):
                await c.execute(
                    "INSERT INTO flow_exporters (address, state, first_seen, last_seen) "
                    "VALUES ('10.5.5.5', 'accepted', now(), now())"
                )
            # idempotent: the upgrade statements run again without error
            await c.execute("UPDATE alembic_version SET version_num = $1", before)
        finally:
            await c.close()
        async with engine.connect() as ac:
            await ac.run_sync(_alembic("upgrade", rev))
            await ac.commit()
        c = await asyncpg.connect(url)
        try:
            sid = await c.fetchval(
                "INSERT INTO aws_flowlog_sources (name, destination, region, bucket, bucket_owner) "
                "VALUES ('s', 's3', 'eu-west-1', 'b-bucket', '123456789010') RETURNING id"
            )
            cid = await c.fetchval(
                "INSERT INTO flow_exporters (kind, ext_key, cloud_key, action, source_id, state, "
                "protocols, first_seen, last_seen) VALUES ('aws_unresolved', 'awsfl:1:accept', "
                "'awsfl:1', 'accept', $1, 'accepted', '{vpc_flow_log}', now(), now()) RETURNING id",
                sid,
            )
            await c.execute("INSERT INTO flow_if_1m VALUES (now(), $1, 1, 'in', 5, 1, 1)", cid)
        finally:
            await c.close()
        with pytest.raises(
            RuntimeError, match="0045 downgrade refused: 1 VPC flow-log sources and 1"
        ):
            async with engine.connect() as ac:
                await ac.run_sync(_alembic("downgrade", before))
        monkeypatch.setenv("NETMON_FORCE_DOWNGRADE", "1")
        async with engine.connect() as ac:
            await ac.run_sync(_alembic("downgrade", before))
            await ac.commit()
        c = await asyncpg.connect(url)
        try:
            assert await c.fetchval("SELECT version_num FROM alembic_version") == before
            assert await _device_snapshot(c) == snap
            assert (
                await c.fetchval("SELECT count(*) FROM flow_if_1m WHERE exporter_id = $1", cid) == 0
            )
            assert await c.fetchval("SELECT to_regclass('aws_flowlog_sources')") is None
            assert (
                await c.fetchval(
                    "SELECT count(*) FROM pg_constraint WHERE conname = "
                    "'flow_exporters_address_key'"
                )
                == 1
            )
            assert (
                await c.fetchval(
                    "SELECT is_nullable FROM information_schema.columns WHERE table_name = "
                    "'flow_exporters' AND column_name = 'address'"
                )
                == "NO"
            )
        finally:
            await c.close()
        monkeypatch.delenv("NETMON_FORCE_DOWNGRADE")
        async with engine.connect() as ac:  # and up again
            await ac.run_sync(_alembic("upgrade", rev))
            await ac.commit()
    finally:
        await engine.dispose()
        adm = await asyncpg.connect(_plain(TEST_DATABASE_URL))
        await adm.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        await adm.close()


def test_lineage_marker() -> None:
    from netmon.db.migrate import LINEAGE_MARKERS

    assert ("aws_flow_logs", "aws_flowlog_sources|cloud_traffic_sources", None) in LINEAGE_MARKERS
    rev, down = revision_of("P4-FL")
    assert down in _lineage(migration_head()) and rev in _lineage(migration_head())
