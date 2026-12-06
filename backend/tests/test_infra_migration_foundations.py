"""[infra-F0] Migration `infra_foundations` (provisional 0030): up / down / up in the suite's DB
mode, the tables and constraints of data-model § [infra-F0], an upgrade from the previous head
with data changes nothing, and the downgrade removes binding sensors and new-kind events (their
CHECKs could not be restored otherwise).

Revisions are found by slug (tests/infra_helpers.py), never hard-coded."""

from __future__ import annotations

from typing import Any

import asyncpg
import pytest

from tests.conftest import requires_db
from tests.infra_helpers import (
    alembic_version,
    down_revision_of,
    migrate_to,
    revision_of,
    scratch_database,
)

pytestmark = requires_db

NEW_TABLES = {
    "template_bindings",
    "infra_instance_sets",
    "infra_instances",
    "node_credentials",
    "infra_collection_state",
    "infra_credential_backoff",
}


async def _tables(conn: asyncpg.Connection) -> set[str]:
    rows = await conn.fetch("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
    return {r["tablename"] for r in rows}


async def _has_column(conn: asyncpg.Connection, table: str, column: str) -> bool:
    return bool(
        await conn.fetchval(
            "SELECT 1 FROM information_schema.columns WHERE table_name = $1 AND column_name = $2",
            table,
            column,
        )
    )


async def _seed(conn: asyncpg.Connection) -> dict[str, int]:
    gid = await conn.fetchval("INSERT INTO groups (name) VALUES ('g') RETURNING id")
    did = await conn.fetchval(
        "INSERT INTO devices (group_id, name, host) VALUES ($1, 'd', '10.0.0.1') RETURNING id", gid
    )
    sid = await conn.fetchval(
        "INSERT INTO sensors (device_id, name, type, config, status, status_message) "
        "VALUES ($1, 'Ping', 'ping', '{}', 'up', '') RETURNING id",
        did,
    )
    await conn.execute(
        "INSERT INTO events (time, device_id, sensor_id, kind, message) "
        "VALUES (now(), $1, $2, 'status_change', 'm')",
        did,
        sid,
    )
    return {"group": gid, "device": did, "sensor": sid}


async def _snapshot(conn: asyncpg.Connection) -> list[Any]:
    return [
        [dict(r) for r in await conn.fetch(f"SELECT * FROM {t} ORDER BY 1")]
        for t in ("groups", "devices", "sensors", "events")
    ]


def _strip(snap: list[Any]) -> list[Any]:
    """Without the new column (so 'nothing else changed' compares like with like)."""
    return [[{k: v for k, v in r.items() if k != "infra_kind"} for r in t] for t in snap]


async def _constraints(conn: asyncpg.Connection, ids: dict[str, int]) -> None:
    gid = ids["group"]  # a device of its own: the seeded rows must survive for the downgrade
    did = await conn.fetchval(
        "INSERT INTO devices (group_id, name, host) VALUES ($1, 'dc', '10.0.0.2') RETURNING id", gid
    )
    await conn.execute("UPDATE devices SET infra_kind = 'server' WHERE id = $1", did)
    with pytest.raises(asyncpg.CheckViolationError, match="devices_infra_kind_check"):
        await conn.execute("UPDATE devices SET infra_kind = 'mainframe' WHERE id = $1", did)
    bid = await conn.fetchval(
        "INSERT INTO template_bindings (device_id, template_id, template_version, "
        "template_source, resolved, resolved_digest) "
        "VALUES ($1, 'acme_app', 1, 'user', '{}', repeat('a', 64)) RETURNING id",
        did,
    )
    row = await conn.fetchrow("SELECT * FROM template_bindings WHERE id = $1", bid)
    assert row["state"] == "active" and row["instance_key"] == "" and row["params"] == "{}"
    with pytest.raises(asyncpg.UniqueViolationError):
        await conn.execute(
            "INSERT INTO template_bindings (device_id, template_id, template_version, "
            "template_source, resolved, resolved_digest) "
            "VALUES ($1, 'acme_app', 2, 'builtin', '{}', repeat('b', 64))",
            did,
        )
    for col, val in (
        ("template_id", "'Bad-Id'"),
        ("template_version", "0"),
        ("template_source", "'community'"),
        ("state", "'gone'"),
        ("version_status", "'great'"),
    ):
        with pytest.raises(asyncpg.CheckViolationError):
            await conn.execute(f"UPDATE template_bindings SET {col} = {val} WHERE id = $1", bid)
    set_id = await conn.fetchval(
        "INSERT INTO infra_instance_sets (binding_id, device_id, set_key, max_instances, "
        "missing_policy) VALUES ($1, $2, 'services', 50, 'alert') RETURNING id",
        bid,
        did,
    )
    for col, val in (
        ("auto_add", "'always'"),
        ("missing_policy", "'ignore'"),
        ("missing_days", "0"),
        ("sync_interval_s", "60"),
        ("max_instances", "0"),
    ):
        with pytest.raises(asyncpg.CheckViolationError):
            await conn.execute(
                f"UPDATE infra_instance_sets SET {col} = {val} WHERE id = $1", set_id
            )
    sensor = await conn.fetchval(
        "INSERT INTO sensors (device_id, name, type, config, status, status_message) "
        "VALUES ($1, 'Svc', 'win_query', '{\"binding_id\": 1}', 'unknown', '') RETURNING id",
        did,
    )
    await conn.execute(
        "INSERT INTO infra_instances (set_id, key, label, first_seen, last_seen, sensor_id) "
        "VALUES ($1, 'Spooler', 'Print Spooler', now(), now(), $2)",
        set_id,
        sensor,
    )
    with pytest.raises(asyncpg.UniqueViolationError):
        await conn.execute(
            "INSERT INTO infra_instances (set_id, key, label, first_seen, last_seen) "
            "VALUES ($1, 'Spooler', 'x', now(), now())",
            set_id,
        )
    with pytest.raises(asyncpg.CheckViolationError):
        await conn.execute("UPDATE infra_instances SET monitor = 'maybe'")
    await conn.execute("DELETE FROM sensors WHERE id = $1", sensor)  # SET NULL
    assert await conn.fetchval("SELECT sensor_id FROM infra_instances") is None
    # node credentials: exactly one owner, one row per (owner, kind)
    await conn.execute(
        "INSERT INTO node_credentials (kind, group_id, data) VALUES ('http_api', $1, '{}')", gid
    )
    with pytest.raises(asyncpg.UniqueViolationError):
        await conn.execute(
            "INSERT INTO node_credentials (kind, group_id, data) VALUES ('http_api', $1, '{}')",
            gid,
        )
    with pytest.raises(asyncpg.CheckViolationError, match="ck_node_credentials_owner"):
        await conn.execute(
            "INSERT INTO node_credentials (kind, group_id, device_id, data) "
            "VALUES ('http_api', $1, $2, '{}')",
            gid,
            did,
        )
    with pytest.raises(asyncpg.CheckViolationError):
        await conn.execute(
            "INSERT INTO node_credentials (kind, device_id, data) VALUES ('Bad', $1, '{}')", did
        )
    await conn.execute(
        "INSERT INTO infra_collection_state (device_id, source, state) VALUES ($1, 'http', 'ok')",
        did,
    )
    with pytest.raises(asyncpg.CheckViolationError):
        await conn.execute("UPDATE infra_collection_state SET state = 'sleeping'")
    with pytest.raises(asyncpg.CheckViolationError):
        await conn.execute("UPDATE infra_collection_state SET error = repeat('x', 301)")
    await conn.execute("INSERT INTO infra_credential_backoff VALUES ('profile:5', now(), 6, now())")
    # the new event kinds and sensor types are accepted
    for kind in ("infra_sync", "infra_collection", "infra_attr_change", "infra_binding_version"):
        await conn.execute(
            "INSERT INTO events (time, device_id, kind, message) VALUES (now(), $1, $2, 'm')",
            did,
            kind,
        )
    for t in ("ssh_query", "exporter", "vsphere", "redfish", "ipmi", "storage_api", "db_query"):
        await conn.execute(
            "INSERT INTO sensors (device_id, name, type, config, status, status_message) "
            "VALUES ($1, $2, $3, '{}', 'unknown', '')",
            did,
            t,
            t,
        )
    await conn.execute(
        "INSERT INTO sensors (device_id, name, type, config, status, status_message) "
        "VALUES ($1, 'p', 'app_probe', '{}', 'unknown', '')",
        did,
    )
    # cascade from the device
    await conn.execute("DELETE FROM devices WHERE id = $1", did)
    for t in ("template_bindings", "infra_instance_sets", "infra_collection_state"):
        assert await conn.fetchval(f"SELECT count(*) FROM {t}") == 0, t


async def test_up_down_up(rt: Any) -> None:
    off = bool(rt.settings.netmon_disable_timescale)
    rev = revision_of("infra_foundations")
    prev = down_revision_of("infra_foundations")
    assert prev == revision_of("infra_dashboards")
    async with scratch_database("f0m") as (engine, url):
        await migrate_to(engine, prev, timescale_disabled=off)
        conn = await asyncpg.connect(url)
        try:
            ids = await _seed(conn)
            before = await _snapshot(conn)
            assert not NEW_TABLES & await _tables(conn)
        finally:
            await conn.close()
        await migrate_to(engine, rev, timescale_disabled=off)
        assert await alembic_version(url) == rev
        conn = await asyncpg.connect(url)
        try:
            assert NEW_TABLES <= await _tables(conn)
            assert await _has_column(conn, "devices", "infra_kind")
            after = await _snapshot(conn)
            assert _strip(after) == before  # the upgrade changes no existing row
            assert all(r["infra_kind"] is None for r in after[1])
            await _constraints(conn, ids)
            # a binding sensor and an infra event survive until the downgrade
            did = await conn.fetchval(
                "INSERT INTO devices (group_id, name, host) VALUES ($1, 'd2', 'h') RETURNING id",
                ids["group"],
            )
            await conn.execute(
                "INSERT INTO sensors (device_id, name, type, config, status, status_message) "
                "VALUES ($1, 'w', 'win_query', '{}', 'unknown', '')",
                did,
            )
            await conn.execute(
                "INSERT INTO events (time, device_id, kind, message) "
                "VALUES (now(), $1, 'infra_sync', 'm')",
                did,
            )
        finally:
            await conn.close()
        await migrate_to(engine, prev, timescale_disabled=off)
        assert await alembic_version(url) == prev
        conn = await asyncpg.connect(url)
        try:
            assert not NEW_TABLES & await _tables(conn)
            assert not await _has_column(conn, "devices", "infra_kind")
            assert await conn.fetchval("SELECT count(*) FROM sensors WHERE type = 'win_query'") == 0
            assert await conn.fetchval("SELECT count(*) FROM events WHERE kind LIKE 'infra%'") == 0
            assert await conn.fetchval("SELECT count(*) FROM sensors WHERE type = 'ping'") == 1
            with pytest.raises(asyncpg.CheckViolationError):
                await conn.execute(
                    "INSERT INTO sensors (device_id, name, type, config, status, status_message) "
                    "VALUES ($1, 'w', 'win_query', '{}', 'unknown', '')",
                    did,
                )
        finally:
            await conn.close()
        await migrate_to(engine, rev, timescale_disabled=off)  # up again
        assert await alembic_version(url) == rev
        conn = await asyncpg.connect(url)
        try:
            assert NEW_TABLES <= await _tables(conn)
        finally:
            await conn.close()
