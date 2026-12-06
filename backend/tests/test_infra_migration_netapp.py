"""[infra-S2] Migration `infra_netapp` (provisional 0033): up / down / up in the suite's DB mode,
the tables and CHECKs of data-model § [infra-S2], an upgrade of a populated previous head that
changes no row, a downgrade that deletes `infra_vendor_event` rows and keeps `storage_api`
credentials, idempotent statements in both directions; the ORM matches the DDL.

Revisions are found by slug (tests/infra_helpers.py), never hard-coded."""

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

SLUG = "infra_netapp"
NEW_TABLES = {"infra_storage_sources", "infra_query_cursors"}
BINDING = (
    "INSERT INTO template_bindings (device_id, template_id, template_version, template_source, "
    "resolved, resolved_digest) VALUES ($1, $2, 1, 'builtin', '{}', repeat('a', 64)) RETURNING id"
)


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
    """Previous-head rows: a device with a binding, events of old kinds, a vSphere source, a
    `storage_api` node credential and connection profile (kept by the downgrade)."""
    gid = await conn.fetchval("INSERT INTO groups (name) VALUES ('g') RETURNING id")
    did = await conn.fetchval(
        "INSERT INTO devices (group_id, name, host) VALUES ($1, 'nas1', '10.0.0.5') RETURNING id",
        gid,
    )
    bid = await conn.fetchval(BINDING, did, "vmware_vcenter")
    await conn.execute("INSERT INTO infra_vsphere_sources (binding_id) VALUES ($1)", bid)
    for kind in ("status_change", "infra_object_change"):
        await conn.execute(
            "INSERT INTO events (time, device_id, kind, message) VALUES (now(), $1, $2, 'm')",
            did,
            kind,
        )
    await conn.execute(
        "INSERT INTO node_credentials (kind, device_id, data) VALUES ('storage_api', $1, '{}')",
        did,
    )
    return {"group": gid, "device": did, "binding": bid}


async def _constraints(conn: asyncpg.Connection, ids: dict[str, int]) -> dict[str, int]:
    did = ids["device"]
    nb = await conn.fetchval(BINDING, did, "netapp_ontap")
    await conn.execute(
        "INSERT INTO infra_storage_sources (binding_id, vendor) VALUES ($1, 'netapp')", nb
    )
    row = await conn.fetchrow("SELECT * FROM infra_storage_sources WHERE binding_id = $1", nb)
    assert row["privilege_state"] == "not_checked" and row["account_scope"] is None
    assert row["privileges_excess"] == "[]" and row["privilege_notes"] == "[]"
    for scope in ("cluster", "svm"):
        await conn.execute("UPDATE infra_storage_sources SET account_scope = $1", scope)
    with pytest.raises(asyncpg.CheckViolationError, match="account_scope_check"):
        await conn.execute("UPDATE infra_storage_sources SET account_scope = 'node'")
    for st in ("read_only", "excess", "unknown", "not_checked"):
        await conn.execute("UPDATE infra_storage_sources SET privilege_state = $1", st)
    with pytest.raises(asyncpg.CheckViolationError, match="privilege_state_check"):
        await conn.execute("UPDATE infra_storage_sources SET privilege_state = 'admin'")
    with pytest.raises(asyncpg.NotNullViolationError):
        await conn.execute("INSERT INTO infra_storage_sources (binding_id) VALUES ($1)", nb)
    await conn.execute(
        "INSERT INTO infra_query_cursors (binding_id, query_id, cursor) "
        "VALUES ($1, 'ems', '{\"value\": \"2026-12-04T00:00:00Z\"}')",
        nb,
    )
    with pytest.raises(asyncpg.UniqueViolationError):
        await conn.execute(
            "INSERT INTO infra_query_cursors (binding_id, query_id, cursor) "
            "VALUES ($1, 'ems', '{}')",
            nb,
        )
    ev = await conn.fetchval(
        "INSERT INTO events (time, device_id, kind, message) "
        "VALUES (now(), $1, 'infra_vendor_event', 'EMS warning x on y: z') RETURNING id",
        did,
    )
    with pytest.raises(asyncpg.CheckViolationError, match="events_kind_check"):
        await conn.execute("INSERT INTO events (time, kind, message) VALUES (now(), 'nope', 'm')")
    # cascade: a deleted binding takes its source row and cursors with it
    d2 = await conn.fetchval(
        "INSERT INTO devices (group_id, name, host) VALUES ($1, 'nas2', '10.0.0.6') RETURNING id",
        ids["group"],
    )
    b2 = await conn.fetchval(BINDING, d2, "netapp_ontap")
    await conn.execute(
        "INSERT INTO infra_storage_sources (binding_id, vendor) VALUES ($1, 'netapp')", b2
    )
    await conn.execute(
        "INSERT INTO infra_query_cursors (binding_id, query_id, cursor) VALUES ($1, 'q', '{}')",
        b2,
    )
    await conn.execute("DELETE FROM template_bindings WHERE id = $1", b2)
    assert await conn.fetchval("SELECT count(*) FROM infra_storage_sources") == 1
    assert await conn.fetchval("SELECT count(*) FROM infra_query_cursors") == 1
    return {"binding": nb, "event": ev}


@requires_db
async def test_up_down_up(rt: Any, caplog: pytest.LogCaptureFixture) -> None:
    off = bool(rt.settings.netmon_disable_timescale)
    rev = revision_of(SLUG)
    prev = down_revision_of(SLUG)
    assert prev == revision_of("infra_vmware")  # the chain S1 -> this
    module = migration_module(SLUG)
    async with scratch_database("s2m") as (engine, url):
        await migrate_to(engine, prev, timescale_disabled=off)
        conn = await asyncpg.connect(url)
        try:
            ids = await _seed(conn)
            cols_before = await _columns(conn)
            before = await _snapshot(conn, cols_before)
            assert not NEW_TABLES & await _tables(conn)
            with pytest.raises(asyncpg.CheckViolationError, match="events_kind_check"):
                await conn.execute(
                    "INSERT INTO events (time, kind, message) "
                    "VALUES (now(), 'infra_vendor_event', 'm')"
                )
        finally:
            await conn.close()

        await migrate_to(engine, rev, timescale_disabled=off)
        assert await alembic_version(url) == rev
        conn = await asyncpg.connect(url)
        try:
            cols = await _columns(conn)
            assert NEW_TABLES <= set(cols)
            for table, old in cols_before.items():  # nothing dropped or added elsewhere
                assert cols[table] == old, table
            assert await _snapshot(conn, cols_before) == before  # no row changed
            for t in NEW_TABLES:
                assert await conn.fetchval(f"SELECT count(*) FROM {t}") == 0, t
            made = await _constraints(conn, ids)
            for stmt in module.UPGRADE:  # idempotent up, rows kept
                await conn.execute(stmt)
            assert await conn.fetchval("SELECT count(*) FROM infra_storage_sources") == 1
        finally:
            await conn.close()

        with caplog.at_level(logging.WARNING, logger="netmon.migrations"):
            await migrate_to(engine, prev, timescale_disabled=off)
        # network-lead condition (1): the vendor events deleted explicitly, the count logged
        assert any(
            "deleted 1 event(s) of kind infra_vendor_event" in r.getMessage()
            for r in caplog.records
        ), [r.getMessage() for r in caplog.records]
        assert await alembic_version(url) == prev
        conn = await asyncpg.connect(url)
        try:
            assert not NEW_TABLES & await _tables(conn)
            assert (
                await conn.fetchval("SELECT count(*) FROM events WHERE id = $1", made["event"]) == 0
            )
            # credentials of kind storage_api kept; the previous head's rows as they were
            assert (
                await conn.fetchval(
                    "SELECT count(*) FROM node_credentials WHERE kind = 'storage_api'"
                )
                == 1
            )
            after = await _snapshot(
                conn, {t: cols_before[t] for t in ("events", "node_credentials", "devices")}
            )
            assert after["events"] == before["events"]
            assert after["node_credentials"] == before["node_credentials"]
            with pytest.raises(asyncpg.CheckViolationError, match="events_kind_check"):
                await conn.execute(
                    "INSERT INTO events (time, kind, message) "
                    "VALUES (now(), 'infra_vendor_event', 'm')"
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
    from netmon.models import infra_netapp as m

    module = migration_module(SLUG)
    assert m.PRIVILEGE_STATES == module.PRIVILEGE_STATES
    assert m.ACCOUNT_SCOPES == module.ACCOUNT_SCOPES
    assert module.EVENT_KINDS_0032 == migration_module("infra_vmware").EVENT_KINDS_0032
    tables = {t.name: t for t in (m.InfraStorageSource.__table__, m.InfraQueryCursor.__table__)}
    assert set(tables) == NEW_TABLES
    ddl = "\n".join(str(s) for s in module.UPGRADE)
    for t in tables.values():
        for c in t.columns:
            assert c.name in ddl, (t.name, c.name)
        for ck in t.constraints:
            if ck.name and str(ck.name).endswith("_check"):
                assert str(ck.name) in ddl, ck.name
