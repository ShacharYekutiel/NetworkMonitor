"""[1.10] Migration of the AWS inventory (`PLACEHOLDER = "AWS-INV"`): up / down / up on
TimescaleDB and plain PostgreSQL; it follows 0043_aws_connections and touches nothing else."""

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
TABLES = ("aws_accounts", "aws_resources", "aws_resource_changes", "aws_ip_index")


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

    script = ScriptDirectory.from_config(_alembic_config())
    return {r.revision for r in script.walk_revisions("base", head)}


async def _tables(url: str) -> set[str]:
    c = await asyncpg.connect(url)
    try:
        rows = await c.fetch("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
        return {r[0] for r in rows}
    finally:
        await c.close()


@pytest.mark.parametrize("mode", ["timescale", "fallback"])
async def test_up_down_up(mode: str, rt: Runtime) -> None:
    from netmon.db import timescale
    from netmon.db.engine import make_engine

    assert TEST_DATABASE_URL
    if mode == "timescale" and rt.settings.netmon_disable_timescale:
        pytest.skip("suite runs in forced fallback mode")
    rev, before = revision_of("AWS-INV")
    assert (rev, before) == ("0044", "0043")  # coordinator: numbers in landing order
    assert rev in _lineage(migration_head())  # 0045 (flow-log sources) may follow
    name = f"netmon_test_awsinv_{secrets.token_hex(3)}"
    adm = await asyncpg.connect(_plain(TEST_DATABASE_URL))
    await adm.execute(f'CREATE DATABASE "{name}"')
    await adm.close()
    url = db_url_for(name)
    engine = make_engine(url.replace("postgresql://", "postgresql+asyncpg://"))
    try:
        async with engine.connect() as ac:
            await ac.run_sync(_alembic("upgrade", before))
            await ac.commit()
        enabled = await timescale.bootstrap(engine, 90, disabled=(mode == "fallback"))
        if mode == "timescale" and not enabled:
            pytest.skip("TimescaleDB not available")
        base = await _tables(url)
        assert not set(TABLES) & base
        for _ in range(2):  # up, down, up
            async with engine.connect() as ac:
                await ac.run_sync(_alembic("upgrade", rev))
                await ac.commit()
            assert await _tables(url) == base | set(TABLES)
            c = await asyncpg.connect(url)
            try:
                await c.execute(
                    "INSERT INTO aws_accounts (account_id, name, regions) "
                    "VALUES ('111122223333', 'a', '{eu-west-1}')"
                )
                with pytest.raises(asyncpg.CheckViolationError):
                    await c.execute(
                        "INSERT INTO aws_accounts (account_id, name) VALUES ('111122223334', 'b')"
                    )
                with pytest.raises(asyncpg.CheckViolationError):
                    await c.execute(
                        "INSERT INTO aws_accounts (account_id, name, all_regions) "
                        "VALUES ('12', 'c', true)"
                    )
                await c.execute(
                    "INSERT INTO aws_resources (account_id, region, type, resource_id, cidrs) "
                    "VALUES ('111122223333', 'eu-west-1', 'vpc', 'vpc-1', '{10.0.0.0/16}')"
                )
                with pytest.raises(asyncpg.UniqueViolationError):
                    await c.execute(
                        "INSERT INTO aws_resources (account_id, region, type, resource_id) "
                        "VALUES ('111122223333', 'eu-west-1', 'vpc', 'vpc-1')"
                    )
                assert await c.fetchval("SELECT nextval('aws_refresh_id_seq')") >= 1
            finally:
                await c.close()
            async with engine.connect() as ac:
                await ac.run_sync(_alembic("downgrade", before))
                await ac.commit()
            assert await _tables(url) == base
    finally:
        await engine.dispose()
        adm = await asyncpg.connect(_plain(TEST_DATABASE_URL))
        await adm.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        await adm.close()
