"""[idea-S5] Migration of the device templates kept in sync (`PLACEHOLDER = "TEMPLATE-SYNC"`): up /
down / up on TimescaleDB and plain PostgreSQL; the downgrade is refused while sync rows exist
unless NETMON_FORCE_DOWNGRADE=1; nothing else is touched."""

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
async def test_up_down_up(mode: str, rt: Runtime, monkeypatch: pytest.MonkeyPatch) -> None:
    from netmon.db import timescale
    from netmon.db.engine import make_engine

    assert TEST_DATABASE_URL
    if mode == "timescale" and rt.settings.netmon_disable_timescale:
        pytest.skip("suite runs in forced fallback mode")
    rev, before = revision_of("TEMPLATE-SYNC")
    assert rev in _lineage(migration_head())
    name = f"netmon_test_tsync_{secrets.token_hex(3)}"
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
        tables_before = await _tables(_plain(url))
        assert "device_template_sync" not in tables_before
        async with engine.connect() as ac:
            await ac.run_sync(_alembic("upgrade", rev))
            await ac.commit()
        assert await _tables(_plain(url)) == tables_before | {"device_template_sync"}
        c = await asyncpg.connect(_plain(url))
        try:
            gid = await c.fetchval("INSERT INTO groups (name) VALUES ('g') RETURNING id")
            dev = await c.fetchval(
                "INSERT INTO devices (group_id, name, host) VALUES ($1, 'd', '192.0.2.9') "
                "RETURNING id",
                gid,
            )
            await c.execute(
                "INSERT INTO device_template_sync (device_id, template_id, enabled) "
                "VALUES ($1, 'qa', true)",
                dev,
            )
        finally:
            await c.close()
        # refused while a sync row exists
        monkeypatch.delenv("NETMON_FORCE_DOWNGRADE", raising=False)
        with pytest.raises(RuntimeError, match="downgrade refused"):
            async with engine.connect() as ac:
                await ac.run_sync(_alembic("downgrade", before))
                await ac.commit()
        assert "device_template_sync" in await _tables(_plain(url))
        monkeypatch.setenv("NETMON_FORCE_DOWNGRADE", "1")
        async with engine.connect() as ac:
            await ac.run_sync(_alembic("downgrade", before))
            await ac.commit()
        assert await _tables(_plain(url)) == tables_before
        async with engine.connect() as ac:
            await ac.run_sync(_alembic("upgrade", rev))
            await ac.commit()
        assert "device_template_sync" in await _tables(_plain(url))
    finally:
        await engine.dispose()
        adm = await asyncpg.connect(_plain(TEST_DATABASE_URL))
        await adm.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        await adm.close()
