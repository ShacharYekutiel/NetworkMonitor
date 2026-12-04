"""[infra-S4] Migration `infra_cluster` (provisional 0035): up / down / up in the suite's DB mode;
the table `infra_cluster_sources` (defaults, cascades), `infra_relations.source` accepting
`winrm`, `infra_query_cursors.query_id` widened to 64; an upgrade of a populated `0034` DB that
changes no row; a downgrade that deletes `winrm` relations and long cursor ids (counts logged)
and restores the CHECK and the column; idempotent statements; the ORM matches the DDL."""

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
from tests.test_infra_migration_windows import _columns, _snapshot, _tables

SLUG = "infra_cluster"
NEW_TABLE = "infra_cluster_sources"
LONG_ID = "cluster_events@123456"  # 21 chars: kept by the downgrade
LONGER_ID = "x" * 40 + "@42"


async def _seed(conn: asyncpg.Connection) -> dict[str, int]:
    gid = await conn.fetchval("INSERT INTO groups (name) VALUES ('g') RETURNING id")
    ids = []
    for name, host in (("clu", "10.0.0.9"), ("node1", "10.0.0.10"), ("vm", "10.0.0.11")):
        ids.append(
            await conn.fetchval(
                "INSERT INTO devices (group_id, name, host) VALUES ($1, $2, $3) RETURNING id",
                gid,
                name,
                host,
            )
        )
    bid = await conn.fetchval(
        "INSERT INTO template_bindings (device_id, template_id, template_version, "
        "template_source, resolved, resolved_digest) VALUES ($1, 'windows_failover_cluster', 1, "
        "'builtin', '{}', repeat('a', 64)) RETURNING id",
        ids[0],
    )
    await conn.execute(
        "INSERT INTO infra_relations (from_device_id, kind, to_device_id, source) "
        "VALUES ($1, 'runs_on', $2, 'manual')",
        ids[2],
        ids[1],
    )
    await conn.execute(
        "INSERT INTO infra_query_cursors (binding_id, query_id, cursor) VALUES ($1, 'ev', '{}')",
        bid,
    )
    return {"group": gid, "cluster": ids[0], "node": ids[1], "binding": bid}


@requires_db
async def test_up_down_up(rt: Any, caplog: pytest.LogCaptureFixture) -> None:
    off = bool(rt.settings.netmon_disable_timescale)
    rev = revision_of(SLUG)
    prev = down_revision_of(SLUG)
    assert prev == revision_of("infra_windows")  # the chain S3 -> this
    module = migration_module(SLUG)
    async with scratch_database("s4m") as (engine, url):
        await migrate_to(engine, prev, timescale_disabled=off)
        conn = await asyncpg.connect(url)
        try:
            ids = await _seed(conn)
            cols_before = await _columns(conn)
            before = await _snapshot(conn, cols_before)
            assert NEW_TABLE not in await _tables(conn)
            with pytest.raises(asyncpg.CheckViolationError):
                await conn.execute(
                    "INSERT INTO infra_relations (from_device_id, kind, to_device_id, source) "
                    "VALUES ($1, 'member_of', $2, 'winrm')",
                    ids["node"],
                    ids["cluster"],
                )
        finally:
            await conn.close()

        await migrate_to(engine, rev, timescale_disabled=off)
        assert await alembic_version(url) == rev
        conn = await asyncpg.connect(url)
        try:
            cols = await _columns(conn)
            assert NEW_TABLE in cols
            for table, old in cols_before.items():
                assert cols[table] == old, table
            assert await _snapshot(conn, cols_before) == before  # no row changed
            # the table: defaults, the device FK sets null, the binding FK cascades
            await conn.execute(
                "INSERT INTO infra_cluster_sources (binding_id, collection_device_id) "
                "VALUES ($1, $2)",
                ids["binding"],
                ids["node"],
            )
            row = await conn.fetchrow("SELECT * FROM infra_cluster_sources")
            assert (row["node_order"], row["node_failures"]) == ("[]", "{}")
            assert row["nodes_confirmed_at"] is None and row["pending_nodes"] is None
            # the wider CHECK and column
            await conn.execute(
                "INSERT INTO infra_relations (from_device_id, kind, to_device_id, source, "
                "binding_id) VALUES ($1, 'member_of', $2, 'winrm', $3)",
                ids["node"],
                ids["cluster"],
                ids["binding"],
            )
            with pytest.raises(asyncpg.CheckViolationError):
                await conn.execute(
                    "UPDATE infra_relations SET source = 'ldap' WHERE source = 'winrm'"
                )
            for qid in (LONG_ID, LONGER_ID):
                await conn.execute(
                    "INSERT INTO infra_query_cursors (binding_id, query_id, cursor) "
                    "VALUES ($1, $2, '{}')",
                    ids["binding"],
                    qid,
                )
            for stmt in module.UPGRADE:  # idempotent up, rows kept
                await conn.execute(stmt)
            assert await conn.fetchval("SELECT count(*) FROM infra_cluster_sources") == 1
            assert await conn.fetchval("SELECT count(*) FROM infra_query_cursors") == 3
        finally:
            await conn.close()

        with caplog.at_level(logging.WARNING, logger="netmon.migrations"):
            await migrate_to(engine, prev, timescale_disabled=off)
        assert any(
            "1 winrm relation(s) and 1 per-node cursor(s)" in r.getMessage() for r in caplog.records
        )
        assert await alembic_version(url) == prev
        conn = await asyncpg.connect(url)
        try:
            assert NEW_TABLE not in await _tables(conn)
            srcs = [r["source"] for r in await conn.fetch("SELECT source FROM infra_relations")]
            assert srcs == ["manual"]
            qids = {
                r["query_id"] for r in await conn.fetch("SELECT query_id FROM infra_query_cursors")
            }
            assert qids == {"ev", LONG_ID}  # only ids longer than 32 go
            width = await conn.fetchval(
                "SELECT character_maximum_length FROM information_schema.columns "
                "WHERE table_name = 'infra_query_cursors' AND column_name = 'query_id'"
            )
            assert width == 32
            for stmt in module.DOWNGRADE:  # idempotent down
                await conn.execute(stmt)
        finally:
            await conn.close()

        await migrate_to(engine, rev, timescale_disabled=off)  # up again
        assert await alembic_version(url) == rev
        conn = await asyncpg.connect(url)
        try:
            assert NEW_TABLE in await _tables(conn)
            # the cluster binding's delete takes its source row
            await conn.execute(
                "INSERT INTO infra_cluster_sources (binding_id) VALUES ($1)", ids["binding"]
            )
            await conn.execute("DELETE FROM template_bindings WHERE id = $1", ids["binding"])
            assert await conn.fetchval("SELECT count(*) FROM infra_cluster_sources") == 0
        finally:
            await conn.close()


def test_models_match_the_migration() -> None:
    from netmon.models import infra_cluster as m
    from netmon.models import infra_netapp, infra_vmware

    module = migration_module(SLUG)
    # [infra-S5] 0036 adds `db` on top of this revision's list
    assert module.RELATION_SOURCES == migration_module("infra_sql").RELATION_SOURCES_0035
    assert infra_vmware.RELATION_SOURCES[: len(module.RELATION_SOURCES)] == module.RELATION_SOURCES
    cursor_id = infra_netapp.InfraQueryCursor.__table__.c.query_id
    assert cursor_id.type.length == module.CURSOR_ID_LEN  # type: ignore[attr-defined]
    t = m.InfraClusterSource.__table__
    assert t.name == NEW_TABLE
    ddl = "\n".join(str(s) for s in module.UPGRADE)
    for c in t.columns:
        assert c.name in ddl, c.name
