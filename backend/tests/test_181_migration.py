"""[1.8.1] Migration 0028 (settings decided by the upgrade, no plaintext secret copies):
up / down / up in both database modes, an existing and a new installation."""

from __future__ import annotations

import json
import secrets
from typing import Any

import asyncpg
import pytest

from netmon.db import timescale
from netmon.db.engine import make_engine
from netmon.db.migrate import migration_head, run_migrations
from netmon.services import secretbox
from tests.conftest import TEST_DATABASE_URL, _plain, db_url_for, requires_db
from tests.test_migrations import _alembic

pytestmark = requires_db
HEAD = migration_head()


async def _settings(conn: asyncpg.Connection) -> dict[str, Any]:
    return {
        r["key"]: json.loads(r["value"])
        for r in await conn.fetch("SELECT key, value FROM settings")
    }


@pytest.mark.parametrize("mode", ["timescale", "fallback"])
@pytest.mark.parametrize("existing", [True, False])
async def test_migration_0028_up_down_up(mode: str, existing: bool, rt: Any) -> None:
    assert TEST_DATABASE_URL
    if mode == "timescale" and rt.settings.netmon_disable_timescale:
        pytest.skip("suite runs in forced fallback mode")
    key = secrets.token_urlsafe(48)
    name = f"netmon_test_m28_{secrets.token_hex(3)}"
    admin = await asyncpg.connect(_plain(TEST_DATABASE_URL))
    await admin.execute(f'CREATE DATABASE "{name}"')
    engine = make_engine(db_url_for(name).replace("postgresql://", "postgresql+asyncpg://"))
    url = _plain(db_url_for(name))
    saved = secretbox.state()
    try:
        await run_migrations(engine, secret_key=key, target="0027")
        enabled = await timescale.bootstrap(engine, 90, disabled=(mode == "fallback"))
        if mode == "timescale" and not enabled:
            pytest.skip("TimescaleDB not available")
        conn = await asyncpg.connect(url)
        try:
            # a 1.8.0 database: plaintext copy next to the encrypted one (the 1.4.2 form)
            gid = await conn.fetchval("INSERT INTO groups (name) VALUES ('g') RETURNING id")
            did = await conn.fetchval(
                "INSERT INTO devices (group_id, name, host) VALUES ($1, 'd', 'h') RETURNING id", gid
            )
            await conn.execute(
                "UPDATE devices SET snmp_credentials = $1::jsonb WHERE id = $2",
                json.dumps(
                    secretbox.seal_with(
                        key,
                        {"version": "v2c", "community": "Old-C0mm"},
                        secretbox.SNMP_FIELDS,
                        f"device:{did}",
                        True,
                    )
                ),
                did,
            )
            smtp = secretbox.seal_with(
                key,
                {"host": "localhost", "port": 25, "password": "Old-Sm7p"},
                secretbox.SMTP_FIELDS,
                "settings:smtp",
                True,
            )
            await conn.execute(
                "INSERT INTO settings (key, value) VALUES ('smtp', $1::jsonb)", json.dumps(smtp)
            )
            if existing:
                await conn.execute(
                    "INSERT INTO users (username, password_hash, role, language, is_active, "
                    "token_version) VALUES ('admin', 'x', 'admin', 'en', true, 0)"
                )
        finally:
            await conn.close()

        async def snapshot() -> dict[str, Any]:
            c = await asyncpg.connect(url)
            try:
                return {
                    "dev": json.loads(
                        await c.fetchval("SELECT snmp_credentials FROM devices WHERE id=$1", did)
                    ),
                    "settings": await _settings(c),
                    "rev": await c.fetchval("SELECT version_num FROM alembic_version"),
                }
            finally:
                await c.close()

        await run_migrations(engine, secret_key=key)  # up
        s = await snapshot()
        assert s["rev"] == HEAD
        assert "Old-C0mm" not in json.dumps(s) and "Old-Sm7p" not in json.dumps(s)
        assert s["dev"]["community_enc"] and s["settings"]["smtp"]["password_enc"]
        assert s["settings"][secretbox.STATE_KEY] is True
        if existing:
            assert s["settings"]["ingest_unknown_sources"] == "store"
            assert s["settings"]["egress_allow_loopback"] is True  # SMTP on localhost
        else:  # a new installation: the code defaults (drop, loopback blocked)
            assert "ingest_unknown_sources" not in s["settings"]
            assert "egress_allow_loopback" not in s["settings"]
        plain = secretbox.open_with(key, s["dev"], secretbox.SNMP_FIELDS, f"device:{did}")[0]
        assert plain["community"] == "Old-C0mm"  # still readable
        await run_migrations(engine, secret_key=key)  # idempotent
        assert await snapshot() == s
        async with engine.connect() as c:  # down: nothing to undo
            await c.run_sync(lambda sc: _alembic(sc, "downgrade", "0027"))
            await c.commit()
        down = await snapshot()
        assert down["rev"] == "0027" and down["dev"] == s["dev"]
        assert down["settings"] == s["settings"]
        await run_migrations(engine, secret_key=key)  # up again
        assert await snapshot() == s
        # an explicit choice is never overwritten by the upgrade
        c = await asyncpg.connect(url)
        try:
            await c.execute(
                "UPDATE settings SET value = '\"drop\"' WHERE key = 'ingest_unknown_sources'"
            )
        finally:
            await c.close()
        async with engine.connect() as c2:
            await c2.run_sync(lambda sc: _alembic(sc, "downgrade", "0027"))
            await c2.commit()
        await run_migrations(engine, secret_key=key)
        if existing:
            assert (await snapshot())["settings"]["ingest_unknown_sources"] == "drop"
    finally:
        secretbox.restore(saved)
        await engine.dispose()
        await admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        await admin.close()
