"""[infra-S3] Migration `infra_windows` (provisional 0034): up / down / up in the suite's DB mode,
the tables, CHECKs and indexes of data-model § [infra-S3], an upgrade of a populated previous head
that changes no row, a downgrade that turns `blocked` winrm collection states into `failed` (the
count logged), drops both tables and keeps `winrm` credentials; idempotent statements; the ORM
matches the DDL. Revisions are found by slug, never hard-coded."""

from __future__ import annotations

import logging
from typing import Any

import asyncpg
import pytest

from tests.conftest import requires_db
from tests.infra_helpers import (
    alembic_version,
    down_revision_of,
    migrate_to,
    migration_module,
    revision_of,
    scratch_database,
)

SLUG = "infra_windows"
NEW_TABLES = {"infra_winrm_hosts", "infra_vendor_event_fields"}


async def _tables(conn: asyncpg.Connection) -> set[str]:
    rows = await conn.fetch("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
    return {r["tablename"] for r in rows}


async def _columns(conn: asyncpg.Connection) -> dict[str, list[str]]:
    rows = await conn.fetch(
        "SELECT c.table_name, c.column_name FROM information_schema.columns c "
        "JOIN pg_tables t ON t.tablename = c.table_name AND t.schemaname = 'public' "
        "WHERE c.table_schema = 'public' ORDER BY c.table_name, c.ordinal_position"
    )
    cols: dict[str, list[str]] = {}
    for r in rows:
        cols.setdefault(r["table_name"], []).append(r["column_name"])
    return cols


async def _snapshot(conn: asyncpg.Connection, columns: dict[str, list[str]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for table, cols in sorted(columns.items()):
        if table == "alembic_version":
            continue
        collist = ", ".join(f'"{c}"' for c in cols)
        order = ", ".join(str(i + 1) for i in range(len(cols)))
        rows = await conn.fetch(f'SELECT {collist} FROM "{table}" ORDER BY {order}')
        out[table] = [tuple(str(v) for v in r.values()) for r in rows]
    return out


async def _seed(conn: asyncpg.Connection) -> dict[str, int]:
    gid = await conn.fetchval("INSERT INTO groups (name) VALUES ('g') RETURNING id")
    did = await conn.fetchval(
        "INSERT INTO devices (group_id, name, host) VALUES ($1, 'srv1', '10.0.0.7') RETURNING id",
        gid,
    )
    ev = await conn.fetchval(
        "INSERT INTO events (time, device_id, kind, message) "
        "VALUES (now(), $1, 'infra_vendor_event', 'EMS warning x on n: y') RETURNING id",
        did,
    )
    await conn.execute(
        "INSERT INTO node_credentials (kind, device_id, data) VALUES ('winrm', $1, '{}')", did
    )
    for src, st in (("winrm", "blocked"), ("vsphere", "blocked"), ("http", "ok")):
        await conn.execute(
            "INSERT INTO infra_collection_state (device_id, source, state) VALUES ($1, $2, $3)",
            did,
            src,
            st,
        )
    return {"group": gid, "device": did, "event": ev}


async def _constraints(conn: asyncpg.Connection, ids: dict[str, int]) -> None:
    did = ids["device"]
    await conn.execute("INSERT INTO infra_winrm_hosts (device_id) VALUES ($1)", did)
    row = await conn.fetchrow("SELECT * FROM infra_winrm_hosts WHERE device_id = $1", did)
    assert row["privilege_state"] == "not_checked" and row["privileges_excess"] == "[]"
    for col, good, bad in (
        ("product_type", 3, 4),
        ("account_kind", "service", "guest"),
        ("privilege_state", "excess", "admin"),
    ):
        await conn.execute(f"UPDATE infra_winrm_hosts SET {col} = $1", good)
        with pytest.raises(asyncpg.CheckViolationError, match=f"infra_winrm_hosts_{col}_check"):
            await conn.execute(f"UPDATE infra_winrm_hosts SET {col} = $1", bad)
    await conn.execute(
        "INSERT INTO infra_vendor_event_fields (event_id, device_id, time, channel, source, "
        "name, level) VALUES ($1, $2, now(), 'System', 'Service Control Manager', '7031', "
        "'critical')",
        ids["event"],
        did,
    )
    with pytest.raises(asyncpg.CheckViolationError, match="level_check"):
        await conn.execute("UPDATE infra_vendor_event_fields SET level = 'error'")
    with pytest.raises(asyncpg.ForeignKeyViolationError):
        await conn.execute(
            "INSERT INTO infra_vendor_event_fields (event_id, device_id, time, level) "
            "VALUES (999999, $1, now(), 'info')",
            did,
        )
    idx = {
        r["indexname"]
        for r in await conn.fetch(
            "SELECT indexname FROM pg_indexes WHERE tablename = 'infra_vendor_event_fields'"
        )
    }
    assert {"ix_ivef_device_channel_time", "ix_ivef_device_source_time"} <= idx
    # cascades: the event (retention) takes its field row; the device its host row
    await conn.execute("DELETE FROM events WHERE id = $1", ids["event"])
    assert await conn.fetchval("SELECT count(*) FROM infra_vendor_event_fields") == 0
    d2 = await conn.fetchval(
        "INSERT INTO devices (group_id, name, host) VALUES ($1, 'srv2', '10.0.0.8') RETURNING id",
        ids["group"],
    )
    await conn.execute("INSERT INTO infra_winrm_hosts (device_id) VALUES ($1)", d2)
    await conn.execute("DELETE FROM devices WHERE id = $1", d2)
    assert await conn.fetchval("SELECT count(*) FROM infra_winrm_hosts") == 1


@requires_db
async def test_up_down_up(rt: Any, caplog: pytest.LogCaptureFixture) -> None:
    off = bool(rt.settings.netmon_disable_timescale)
    rev = revision_of(SLUG)
    prev = down_revision_of(SLUG)
    assert prev == revision_of("infra_netapp")  # the chain S2 -> this
    module = migration_module(SLUG)
    async with scratch_database("s3m") as (engine, url):
        await migrate_to(engine, prev, timescale_disabled=off)
        conn = await asyncpg.connect(url)
        try:
            ids = await _seed(conn)
            cols_before = await _columns(conn)
            before = await _snapshot(conn, cols_before)
            assert not NEW_TABLES & await _tables(conn)
        finally:
            await conn.close()

        await migrate_to(engine, rev, timescale_disabled=off)
        assert await alembic_version(url) == rev
        conn = await asyncpg.connect(url)
        try:
            cols = await _columns(conn)
            assert NEW_TABLES <= set(cols)
            for table, old in cols_before.items():
                assert cols[table] == old, table
            assert await _snapshot(conn, cols_before) == before  # no row changed
            await _constraints(conn, ids)
            for stmt in module.UPGRADE:  # idempotent up, rows kept
                await conn.execute(stmt)
            assert await conn.fetchval("SELECT count(*) FROM infra_winrm_hosts") == 1
        finally:
            await conn.close()

        with caplog.at_level(logging.WARNING, logger="netmon.migrations"):
            await migrate_to(engine, prev, timescale_disabled=off)
        assert any("1 blocked winrm collection state" in r.getMessage() for r in caplog.records)
        assert await alembic_version(url) == prev
        conn = await asyncpg.connect(url)
        try:
            assert not NEW_TABLES & await _tables(conn)
            states = {
                r["source"]: r["state"]
                for r in await conn.fetch("SELECT source, state FROM infra_collection_state")
            }
            assert states == {"winrm": "failed", "vsphere": "blocked", "http": "ok"}
            assert (
                await conn.fetchval("SELECT count(*) FROM node_credentials WHERE kind = 'winrm'")
                == 1
            )
            for stmt in module.DOWNGRADE:  # idempotent down
                await conn.execute(stmt)
        finally:
            await conn.close()

        await migrate_to(engine, rev, timescale_disabled=off)  # up again
        assert await alembic_version(url) == rev
        conn = await asyncpg.connect(url)
        try:
            assert NEW_TABLES <= await _tables(conn)
        finally:
            await conn.close()


def test_models_match_the_migration() -> None:
    from netmon.models import infra_windows as m

    module = migration_module(SLUG)
    assert m.PRIVILEGE_STATES == module.PRIVILEGE_STATES
    assert m.PRODUCT_TYPES == module.PRODUCT_TYPES
    assert m.ACCOUNT_KINDS == module.ACCOUNT_KINDS
    assert m.LEVELS == module.LEVELS
    tables = {t.name: t for t in (m.InfraWinrmHost.__table__, m.InfraVendorEventFields.__table__)}
    assert set(tables) == NEW_TABLES
    ddl = "\n".join(str(s) for s in module.UPGRADE)
    for t in tables.values():
        for c in t.columns:
            assert c.name in ddl, (t.name, c.name)
        for ck in t.constraints:
            if ck.name and str(ck.name).endswith("_check"):
                assert str(ck.name) in ddl, ck.name
        for ix in t.indexes:
            assert str(ix.name) in ddl, ix.name
