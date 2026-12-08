"""[infra-S6] Migration `infra_exchange` (provisional 0037): up / down / up in the suite's DB mode;
the table `infra_exchange_orgs` (defaults, CHECK, the one-binding-per-organisation index,
cascades), `infra_relations.source` accepting `ldap`; an upgrade of a populated `0036` DB that
changes no row; a downgrade that deletes `ldap` relations and unblocks `psrp` collection states
(counts logged) and restores the CHECK; idempotent statements; the ORM matches the DDL."""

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

SLUG = "infra_exchange"
NEW_TABLE = "infra_exchange_orgs"


async def _seed(conn: asyncpg.Connection) -> dict[str, int]:
    gid = await conn.fetchval("INSERT INTO groups (name) VALUES ('g') RETURNING id")
    ids = []
    for name, host in (("org", "10.0.0.9"), ("ex1", "10.0.0.10"), ("ex2", "10.0.0.11")):
        ids.append(
            await conn.fetchval(
                "INSERT INTO devices (group_id, name, host) VALUES ($1, $2, $3) RETURNING id",
                gid,
                name,
                host,
            )
        )
    bids = []
    for dev in (ids[0], ids[1]):
        bids.append(
            await conn.fetchval(
                "INSERT INTO template_bindings (device_id, template_id, template_version, "
                "template_source, resolved, resolved_digest) VALUES ($1, 'exchange_org', 1, "
                "'builtin', '{}', repeat('a', 64)) RETURNING id",
                dev,
            )
        )
    # rows of the earlier slices that the upgrade must not touch
    await conn.execute(
        "INSERT INTO infra_relations (from_device_id, kind, to_device_id, source) "
        "VALUES ($1, 'member_of', $2, 'db')",
        ids[2],
        ids[0],
    )
    await conn.execute(
        "INSERT INTO infra_collection_state (device_id, source, state) "
        "VALUES ($1, 'winrm', 'blocked')",
        ids[2],
    )
    return {"group": gid, "org": ids[0], "ex1": ids[1], "ex2": ids[2], "b1": bids[0], "b2": bids[1]}


@requires_db
async def test_up_down_up(rt: Any, caplog: pytest.LogCaptureFixture) -> None:
    off = bool(rt.settings.netmon_disable_timescale)
    rev = revision_of(SLUG)
    prev = down_revision_of(SLUG)
    assert prev == revision_of("infra_sql")  # the chain S5 -> this
    module = migration_module(SLUG)
    async with scratch_database("s6m") as (engine, url):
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
                    "VALUES ($1, 'member_of', $2, 'ldap')",
                    ids["ex1"],
                    ids["org"],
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
            # the table: defaults (option B OFF)
            await conn.execute(
                "INSERT INTO infra_exchange_orgs (binding_id) VALUES ($1)", ids["b1"]
            )
            row = await conn.fetchrow("SELECT * FROM infra_exchange_orgs")
            assert row["cmdlets_opt_in"] is False
            assert row["cmdlets_opt_in_by"] is None and row["cmdlets_opt_in_at"] is None
            assert row["privilege_state"] == "not_checked"
            for col in (
                "versions_seen",
                "server_order",
                "created_members",
                "member_notices",
                "privileges_excess",
                "privilege_notes",
            ):
                assert row[col] == "[]", col
            assert row["server_failures"] == "{}"
            assert row["org_name"] is None and row["org_guid"] is None
            # the CHECK
            with pytest.raises(asyncpg.CheckViolationError):
                await conn.execute("UPDATE infra_exchange_orgs SET privilege_state = 'blocked'")
            # one binding per organisation GUID (NULLs distinct)
            await conn.execute(
                "INSERT INTO infra_exchange_orgs (binding_id) VALUES ($1)", ids["b2"]
            )
            guid = uuid.uuid4()
            await conn.execute(
                "UPDATE infra_exchange_orgs SET org_guid = $1, org_name = 'Contoso', "
                "privilege_state = 'excess', privileges_excess = '[\"Set-Mailbox\"]' "
                "WHERE binding_id = $2",
                guid,
                ids["b1"],
            )
            with pytest.raises(asyncpg.UniqueViolationError):
                await conn.execute(
                    "UPDATE infra_exchange_orgs SET org_guid = $1 WHERE binding_id = $2",
                    guid,
                    ids["b2"],
                )
            await conn.execute("DELETE FROM infra_exchange_orgs WHERE binding_id = $1", ids["b2"])
            # the wider CHECK
            await conn.execute(
                "INSERT INTO infra_relations (from_device_id, kind, to_device_id, source, "
                "binding_id) VALUES ($1, 'member_of', $2, 'ldap', $3)",
                ids["ex1"],
                ids["org"],
                ids["b1"],
            )
            with pytest.raises(asyncpg.CheckViolationError):
                await conn.execute(
                    "UPDATE infra_relations SET source = 'psrp' WHERE source = 'ldap'"
                )
            await conn.execute(
                "INSERT INTO infra_collection_state (device_id, source, state) "
                "VALUES ($1, 'psrp', 'blocked')",
                ids["org"],
            )
            for stmt in module.UPGRADE:  # idempotent up, rows kept
                await conn.execute(stmt)
            assert await conn.fetchval("SELECT count(*) FROM infra_exchange_orgs") == 1
            assert await conn.fetchval("SELECT count(*) FROM infra_relations") == 2
        finally:
            await conn.close()

        with caplog.at_level(logging.WARNING, logger="netmon.migrations"):
            await migrate_to(engine, prev, timescale_disabled=off)
        assert any(
            "1 ldap relation(s) deleted, 1 blocked psrp collection state(s)" in r.getMessage()
            for r in caplog.records
        )
        assert await alembic_version(url) == prev
        conn = await asyncpg.connect(url)
        try:
            assert NEW_TABLE not in await _tables(conn)
            srcs = [r["source"] for r in await conn.fetch("SELECT source FROM infra_relations")]
            assert srcs == ["db"]
            states = {
                (r["device_id"], r["source"]): r["state"]
                for r in await conn.fetch(
                    "SELECT device_id, source, state FROM infra_collection_state"
                )
            }
            # only psrp is unblocked; the other sources' blocked states are theirs
            assert states == {(ids["ex2"], "winrm"): "blocked", (ids["org"], "psrp"): "failed"}
            with pytest.raises(asyncpg.CheckViolationError):
                await conn.execute(
                    "INSERT INTO infra_relations (from_device_id, kind, to_device_id, source) "
                    "VALUES ($1, 'member_of', $2, 'ldap')",
                    ids["ex1"],
                    ids["org"],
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
            # the binding's delete takes its row; a user's delete keeps it (SET NULL)
            uid = await conn.fetchval(
                "INSERT INTO users (username, password_hash, role) "
                "VALUES ('admin6', 'x', 'admin') RETURNING id"
            )
            await conn.execute(
                "INSERT INTO infra_exchange_orgs (binding_id, cmdlets_opt_in, cmdlets_opt_in_by, "
                "cmdlets_opt_in_at, risk_accepted_by) VALUES ($1, true, $2, now(), $2)",
                ids["b1"],
                uid,
            )
            await conn.execute("DELETE FROM users WHERE id = $1", uid)
            row = await conn.fetchrow(
                "SELECT cmdlets_opt_in, cmdlets_opt_in_by, risk_accepted_by "
                "FROM infra_exchange_orgs"
            )
            assert tuple(row) == (True, None, None)
            await conn.execute("DELETE FROM template_bindings WHERE id = $1", ids["b1"])
            assert await conn.fetchval("SELECT count(*) FROM infra_exchange_orgs") == 0
        finally:
            await conn.close()


def test_models_match_the_migration() -> None:
    from netmon.models import infra_exchange as m
    from netmon.models import infra_vmware

    module = migration_module(SLUG)
    assert infra_vmware.RELATION_SOURCES == module.RELATION_SOURCES
    assert module.RELATION_SOURCES_0036 == migration_module("infra_sql").RELATION_SOURCES
    assert module.ADDED_RELATION_SOURCES == ("ldap",)
    assert m.PRIVILEGE_STATES == module.PRIVILEGE_STATES == infra_vmware.PRIVILEGE_STATES
    t = m.InfraExchangeOrg.__table__
    assert t.name == NEW_TABLE
    ddl = "\n".join(str(s) for s in module.UPGRADE)
    for c in t.columns:
        assert c.name in ddl, c.name
    for idx in t.indexes:
        assert idx.name in ddl, idx.name
    # the privilege columns are those of `infra_storage_sources` (the shared privilege store)
    from netmon.models.infra_netapp import InfraStorageSource

    shared = {c.name for c in InfraStorageSource.__table__.columns if "privilege" in c.name}
    shared |= {c.name for c in InfraStorageSource.__table__.columns if c.name.startswith("risk_")}
    assert shared <= {c.name for c in t.columns}
    # the downgrade unblocks psrp only (option B's collector)
    assert "source = 'psrp'" in module.UNBLOCK and "source = 'ldap'" in module.DELETE_RELATIONS
