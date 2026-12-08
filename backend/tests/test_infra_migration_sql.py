"""[infra-S5] Migration `infra_sql` (provisional 0036): up / down / up in the suite's DB mode;
the table `infra_sql_sources` (defaults, CHECKs, cascades), `infra_relations.source` accepting
`db`; an upgrade of a populated `0035` DB that changes no row; a downgrade that deletes `db`
relations and unblocks `db` collection states (counts logged) and restores the CHECK; idempotent
statements; the ORM matches the DDL."""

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

SLUG = "infra_sql"
NEW_TABLE = "infra_sql_sources"


async def _seed(conn: asyncpg.Connection) -> dict[str, int]:
    gid = await conn.fetchval("INSERT INTO groups (name) VALUES ('g') RETURNING id")
    ids = []
    for name, host in (("ag1", "10.0.0.9"), ("sql1", "10.0.0.10"), ("node", "10.0.0.11")):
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
        "template_source, resolved, resolved_digest) VALUES ($1, 'mssql_instance', 1, "
        "'builtin', '{}', repeat('a', 64)) RETURNING id",
        ids[1],
    )
    # rows of the earlier slices that the upgrade must not touch
    await conn.execute(
        "INSERT INTO infra_relations (from_device_id, kind, to_device_id, source) "
        "VALUES ($1, 'member_of', $2, 'winrm')",
        ids[2],
        ids[0],
    )
    await conn.execute(
        "INSERT INTO infra_collection_state (device_id, source, state) VALUES ($1, 'db', 'ok')",
        ids[2],
    )
    return {"group": gid, "ag": ids[0], "replica": ids[1], "node": ids[2], "binding": bid}


@requires_db
async def test_up_down_up(rt: Any, caplog: pytest.LogCaptureFixture) -> None:
    off = bool(rt.settings.netmon_disable_timescale)
    rev = revision_of(SLUG)
    prev = down_revision_of(SLUG)
    assert prev == revision_of("infra_cluster")  # the chain S4 -> this
    module = migration_module(SLUG)
    async with scratch_database("s5m") as (engine, url):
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
                    "VALUES ($1, 'member_of', $2, 'db')",
                    ids["replica"],
                    ids["ag"],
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
            # the table: defaults
            await conn.execute(
                "INSERT INTO infra_sql_sources (binding_id) VALUES ($1)", ids["binding"]
            )
            row = await conn.fetchrow("SELECT * FROM infra_sql_sources")
            assert row["privilege_state"] == "not_checked"
            assert (row["privileges_excess"], row["privilege_notes"], row["ag_offers"]) == (
                "[]",
                "[]",
                "[]",
            )
            assert row["topology"] is None and row["encryption"] is None
            # the CHECKs
            for col, bad in (
                ("topology", "cluster"),
                ("encryption", "off"),
                ("privilege_state", "maybe"),
            ):
                with pytest.raises(asyncpg.CheckViolationError):
                    await conn.execute(f"UPDATE infra_sql_sources SET {col} = $1", bad)
            await conn.execute(
                "UPDATE infra_sql_sources SET topology = 'fci_ag', encryption = 'strict', "
                'privilege_state = \'excess\', ag_offers = \'[{"ag": "ag1", "listener": null}]\''
            )
            # the wider CHECK
            await conn.execute(
                "INSERT INTO infra_relations (from_device_id, kind, to_device_id, source, "
                "binding_id) VALUES ($1, 'member_of', $2, 'db', $3)",
                ids["replica"],
                ids["ag"],
                ids["binding"],
            )
            with pytest.raises(asyncpg.CheckViolationError):
                await conn.execute("UPDATE infra_relations SET source = 'odbc' WHERE source = 'db'")
            await conn.execute(
                "INSERT INTO infra_collection_state (device_id, source, state) "
                "VALUES ($1, 'db', 'blocked')",
                ids["replica"],
            )
            for stmt in module.UPGRADE:  # idempotent up, rows kept
                await conn.execute(stmt)
            assert await conn.fetchval("SELECT count(*) FROM infra_sql_sources") == 1
            assert await conn.fetchval("SELECT count(*) FROM infra_relations") == 2
        finally:
            await conn.close()

        with caplog.at_level(logging.WARNING, logger="netmon.migrations"):
            await migrate_to(engine, prev, timescale_disabled=off)
        assert any(
            "1 db relation(s) deleted, 1 blocked db collection state(s)" in r.getMessage()
            for r in caplog.records
        )
        assert await alembic_version(url) == prev
        conn = await asyncpg.connect(url)
        try:
            assert NEW_TABLE not in await _tables(conn)
            srcs = [r["source"] for r in await conn.fetch("SELECT source FROM infra_relations")]
            assert srcs == ["winrm"]
            states = {
                r["device_id"]: r["state"]
                for r in await conn.fetch(
                    "SELECT device_id, state FROM infra_collection_state WHERE source = 'db'"
                )
            }
            assert states == {ids["node"]: "ok", ids["replica"]: "failed"}
            with pytest.raises(asyncpg.CheckViolationError):
                await conn.execute(
                    "INSERT INTO infra_relations (from_device_id, kind, to_device_id, source) "
                    "VALUES ($1, 'member_of', $2, 'db')",
                    ids["replica"],
                    ids["ag"],
                )
            for stmt in module.DOWNGRADE:  # idempotent down
                await conn.execute(stmt)
        finally:
            await conn.close()

        await migrate_to(engine, rev, timescale_disabled=off)  # up again
        assert await alembic_version(url) == rev
        conn = await asyncpg.connect(url)
        try:
            assert NEW_TABLE in await _tables(conn)
            # the binding's delete takes its source row; the user's delete keeps it
            uid = await conn.fetchval(
                "INSERT INTO users (username, password_hash, role) "
                "VALUES ('admin5', 'x', 'admin') RETURNING id"
            )
            await conn.execute(
                "INSERT INTO infra_sql_sources (binding_id, risk_accepted_by) VALUES ($1, $2)",
                ids["binding"],
                uid,
            )
            await conn.execute("DELETE FROM users WHERE id = $1", uid)
            assert await conn.fetchval("SELECT risk_accepted_by FROM infra_sql_sources") is None
            await conn.execute("DELETE FROM template_bindings WHERE id = $1", ids["binding"])
            assert await conn.fetchval("SELECT count(*) FROM infra_sql_sources") == 0
        finally:
            await conn.close()


def test_models_match_the_migration() -> None:
    from netmon.models import infra_sql as m
    from netmon.models import infra_vmware

    module = migration_module(SLUG)
    # [infra-S6] 0037 adds `ldap` on top of this revision's list
    assert module.RELATION_SOURCES == migration_module("infra_exchange").RELATION_SOURCES_0036
    assert infra_vmware.RELATION_SOURCES[: len(module.RELATION_SOURCES)] == module.RELATION_SOURCES
    assert module.RELATION_SOURCES_0035 == migration_module("infra_cluster").RELATION_SOURCES
    assert m.PRIVILEGE_STATES == module.PRIVILEGE_STATES == infra_vmware.PRIVILEGE_STATES
    assert m.TOPOLOGIES == module.TOPOLOGIES
    assert m.ENCRYPTIONS == module.ENCRYPTIONS
    t = m.InfraSqlSource.__table__
    assert t.name == NEW_TABLE
    ddl = "\n".join(str(s) for s in module.UPGRADE)
    for c in t.columns:
        assert c.name in ddl, c.name
    # the privilege columns are those of `infra_storage_sources` (the shared privilege store)
    from netmon.models.infra_netapp import InfraStorageSource

    shared = {c.name for c in InfraStorageSource.__table__.columns if "privilege" in c.name}
    shared |= {c.name for c in InfraStorageSource.__table__.columns if c.name.startswith("risk_")}
    assert shared <= {c.name for c in t.columns}
