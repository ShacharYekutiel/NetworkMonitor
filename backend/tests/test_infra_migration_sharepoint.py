"""[infra-S7] S7-M migration `infra_sharepoint` (provisional 0038): up / down / up in the suite's DB
mode; the table `infra_sharepoint_farms` (defaults, the partial one-binding-per-farm index,
cascades / SET NULL); an upgrade of a populated `0037` DB that changes no row; a downgrade that
deletes only the `sharepoint_farm` relations (count logged) and drops the table; idempotent
statements; the ORM matches the DDL."""

from __future__ import annotations

import logging
import uuid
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

SLUG = "infra_sharepoint"
NEW_TABLE = "infra_sharepoint_farms"


async def _seed(conn: asyncpg.Connection) -> dict[str, int]:
    gid = await conn.fetchval("INSERT INTO groups (name) VALUES ('g') RETURNING id")
    ids = []
    for name, host in (("farm", "10.0.0.9"), ("sp1", "10.0.0.10"), ("sp2", "10.0.0.11")):
        ids.append(
            await conn.fetchval(
                "INSERT INTO devices (group_id, name, host) VALUES ($1, $2, $3) RETURNING id",
                gid,
                name,
                host,
            )
        )
    bids = []
    for dev, tid in ((ids[0], "sharepoint_farm"), (ids[1], "sharepoint_farm"),
                     (ids[2], "windows_failover_cluster")):  # fmt: skip
        bids.append(
            await conn.fetchval(
                "INSERT INTO template_bindings (device_id, template_id, template_version, "
                "template_source, resolved, resolved_digest) VALUES ($1, $2, 1, "
                "'builtin', '{}', repeat('a', 64)) RETURNING id",
                dev,
                tid,
            )
        )
    # a winrm relation of an earlier slice (S4 cluster) that neither direction may touch
    await conn.execute(
        "INSERT INTO infra_relations (from_device_id, kind, to_device_id, source, binding_id) "
        "VALUES ($1, 'member_of', $2, 'winrm', $3)",
        ids[1],
        ids[2],
        bids[2],
    )
    return {"group": gid, "farm": ids[0], "sp1": ids[1], "sp2": ids[2],
            "b1": bids[0], "b2": bids[1], "cluster": bids[2]}  # fmt: skip


@requires_db
async def test_up_down_up(rt: Any, caplog: pytest.LogCaptureFixture) -> None:
    off = bool(rt.settings.netmon_disable_timescale)
    rev = revision_of(SLUG)
    prev = down_revision_of(SLUG)
    assert prev == revision_of("infra_exchange")  # the chain S6 -> this
    module = migration_module(SLUG)
    async with scratch_database("s7m") as (engine, url):
        await migrate_to(engine, prev, timescale_disabled=off)
        conn = await asyncpg.connect(url)
        try:
            ids = await _seed(conn)
            cols_before = await _columns(conn)
            before = await _snapshot(conn, cols_before)
            assert NEW_TABLE not in await _tables(conn)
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
            # defaults
            await conn.execute(
                "INSERT INTO infra_sharepoint_farms (binding_id) VALUES ($1)", ids["b1"]
            )
            row = await conn.fetchrow("SELECT * FROM infra_sharepoint_farms")
            assert row["farm_id"] is None and row["seed_device_id"] is None
            for col in ("created_members", "member_notices", "builds_seen"):
                assert row[col] == "[]", col
            # one binding per farm GUID; NULLs distinct (partial index)
            await conn.execute(
                "INSERT INTO infra_sharepoint_farms (binding_id) VALUES ($1)", ids["b2"]
            )
            farm = uuid.uuid4()
            await conn.execute(
                "UPDATE infra_sharepoint_farms SET farm_id = $1, seed_device_id = $2 "
                "WHERE binding_id = $3",
                farm,
                ids["sp1"],
                ids["b1"],
            )
            with pytest.raises(asyncpg.UniqueViolationError):
                await conn.execute(
                    "UPDATE infra_sharepoint_farms SET farm_id = $1 WHERE binding_id = $2",
                    farm,
                    ids["b2"],
                )
            idx = await conn.fetchval(
                "SELECT indexdef FROM pg_indexes WHERE indexname = "
                "'ux_infra_sharepoint_farms_farm_id'"
            )
            assert "UNIQUE" in idx and "WHERE (farm_id IS NOT NULL)" in idx
            await conn.execute(
                "DELETE FROM infra_sharepoint_farms WHERE binding_id = $1", ids["b2"]
            )
            # a farm member (source winrm, no CHECK change)
            await conn.execute(
                "INSERT INTO infra_relations (from_device_id, kind, to_device_id, source, "
                "binding_id) VALUES ($1, 'member_of', $2, 'winrm', $3)",
                ids["sp2"],
                ids["farm"],
                ids["b1"],
            )
            for stmt in module.UPGRADE:  # idempotent up, rows kept
                await conn.execute(stmt)
            assert await conn.fetchval("SELECT count(*) FROM infra_sharepoint_farms") == 1
            assert await conn.fetchval("SELECT count(*) FROM infra_relations") == 2
        finally:
            await conn.close()

        with caplog.at_level(logging.WARNING, logger="netmon.migrations"):
            await migrate_to(engine, prev, timescale_disabled=off)
        assert any(
            "1 sharepoint_farm relation(s) deleted" in r.getMessage() for r in caplog.records
        )
        assert await alembic_version(url) == prev
        conn = await asyncpg.connect(url)
        try:
            assert NEW_TABLE not in await _tables(conn)
            assert (
                await conn.fetchval(
                    "SELECT count(*) FROM pg_indexes WHERE indexname = "
                    "'ux_infra_sharepoint_farms_farm_id'"
                )
                == 0
            )
            rels = await conn.fetch("SELECT binding_id, source FROM infra_relations")
            assert [(r["binding_id"], r["source"]) for r in rels] == [(ids["cluster"], "winrm")]
            assert await conn.fetchval("SELECT count(*) FROM template_bindings") == 3
            for stmt in module.DOWNGRADE:  # idempotent down
                await conn.execute(stmt)
        finally:
            await conn.close()

        await migrate_to(engine, rev, timescale_disabled=off)  # up again
        assert await alembic_version(url) == rev
        conn = await asyncpg.connect(url)
        try:
            assert NEW_TABLE in await _tables(conn)
            # the seed device's delete keeps the row (SET NULL); the binding's delete takes it
            await conn.execute(
                "INSERT INTO infra_sharepoint_farms (binding_id, seed_device_id, farm_id) "
                "VALUES ($1, $2, $3)",
                ids["b2"],
                ids["sp2"],
                uuid.uuid4(),
            )
            await conn.execute("DELETE FROM template_bindings WHERE id = $1", ids["cluster"])
            await conn.execute("DELETE FROM devices WHERE id = $1", ids["sp2"])
            row = await conn.fetchrow("SELECT binding_id, seed_device_id FROM "
                                      "infra_sharepoint_farms")  # fmt: skip
            assert tuple(row) == (ids["b2"], None)
            await conn.execute("DELETE FROM template_bindings WHERE id = $1", ids["b2"])
            assert await conn.fetchval("SELECT count(*) FROM infra_sharepoint_farms") == 0
        finally:
            await conn.close()


def test_models_match_the_migration() -> None:
    from netmon.models import InfraSharepointFarm  # registered in netmon.models
    from netmon.models import infra_sharepoint as m

    assert InfraSharepointFarm is m.InfraSharepointFarm
    module = migration_module(SLUG)
    # never a hard-coded number (renumbered at each main merge): the chain, by slug
    assert module.revision == revision_of(SLUG)
    assert module.down_revision == revision_of("infra_exchange")
    t = m.InfraSharepointFarm.__table__
    assert t.name == NEW_TABLE
    ddl = "\n".join(str(s) for s in module.UPGRADE)
    for c in t.columns:
        assert c.name in ddl, c.name
    for idx in t.indexes:
        assert idx.name in ddl, idx.name
        assert idx.unique and str(idx.dialect_options["postgresql"]["where"]) == (
            "farm_id IS NOT NULL"
        )
    assert "WHERE farm_id IS NOT NULL" in ddl
    # no privilege columns (the farm uses no account)
    assert not [c.name for c in t.columns if "privilege" in c.name or c.name.startswith("risk_")]
    assert "sharepoint_farm" in module.DELETE_RELATIONS
