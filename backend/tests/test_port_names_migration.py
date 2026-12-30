"""[1.11] Migration 0054 (`PLACEHOLDER = "PORT-NAMES"`), on TimescaleDB and plain PostgreSQL:
up / down / up with the touched 1.10 tables compared byte for byte; the batched backfill of the
port names from the current inventory (a row at an ifIndex without a port stays unnamed); the
downgrade refusal while a port is remembered or a setting parked, and the forced downgrade."""

from __future__ import annotations

from typing import Any

import asyncpg
import pytest

from tests import test_links_migration as _lm
from tests.conftest import _plain, requires_db, revision_of
from tests.test_links_migration import MODES, _migrate, _to_before

pytestmark = requires_db

ndb = _lm.db  # an empty database of its own per DB mode

TABLES = {
    "port_kind_overrides": "device_id, if_index",
    "port_importance_overrides": "device_id, if_index",
    "topology_links": "id",
    "event_conditions": "id",
    "port_flap_episodes": "id",
    "switch_ports": "device_id, if_index",
}


async def _dump(c: asyncpg.Connection) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for table, order in TABLES.items():
        out[f"{table}.rows"] = [
            r[0]
            for r in await c.fetch(f"SELECT t::text FROM {table} t ORDER BY {order}")  # noqa: S608
        ]
        out[f"{table}.columns"] = [
            tuple(r)
            for r in await c.fetch(
                "SELECT attname, format_type(atttypid, atttypmod), attnotnull, "
                "pg_get_expr(d.adbin, d.adrelid) FROM pg_attribute a "
                "LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum "
                "WHERE a.attrelid = $1::regclass AND a.attnum > 0 AND NOT a.attisdropped "
                "ORDER BY a.attnum",
                table,
            )
        ]
        out[f"{table}.constraints"] = sorted(
            tuple(r)
            for r in await c.fetch(
                "SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint "
                "WHERE conrelid = $1::regclass",
                table,
            )
        )
        out[f"{table}.indexes"] = sorted(
            tuple(r)
            for r in await c.fetch(
                "SELECT indexname, indexdef FROM pg_indexes WHERE schemaname = 'public' "
                "AND tablename = $1",
                table,
            )
        )
    return out


async def _seed(c: asyncpg.Connection) -> dict[str, int]:
    gid = await c.fetchval("INSERT INTO groups (name) VALUES ('Ports') RETURNING id")
    ids: dict[str, int] = {}
    for name in ("sw-a", "sw-b", "sw-none"):
        ids[name] = await c.fetchval(
            "INSERT INTO devices (group_id, name, host) VALUES ($1, $2, '192.0.2.5') RETURNING id",
            gid,
            name,
        )
    for dev in ("sw-a", "sw-b"):  # sw-none: no port inventory
        await c.execute(
            "INSERT INTO switch_ports (device_id, if_index, name, kind, admin_status, "
            "oper_status, mac_count, collected_at) VALUES ($1, 1, 'Gi1/0/1', 'physical', 'up', "
            "'up', 0, now()), ($1, 2, 'Gi1/0/2', 'physical', 'up', 'up', 0, now())",
            ids[dev],
        )
    for dev in ("sw-a", "sw-b", "sw-none"):
        # ifIndex 2 has a port, 9 has none now (its name is not guessed)
        await c.execute(
            "INSERT INTO port_kind_overrides (device_id, if_index, kind) VALUES ($1, 2, 'ap'), "
            "($1, 9, 'camera')",
            ids[dev],
        )
        await c.execute(
            "INSERT INTO port_importance_overrides (device_id, if_index, important) VALUES "
            "($1, 1, true)",
            ids[dev],
        )
    await c.execute(
        "INSERT INTO topology_links (source, a_device_id, a_if_index, a_port, b_device_id, "
        "b_if_index, b_port) VALUES ('manual', $1, 2, 'Gi1/0/2', $2, 9, 'x')",
        ids["sw-a"],
        ids["sw-b"],
    )
    flap = await c.fetchval(
        "INSERT INTO sensors (device_id, name, type, config, interval_s) VALUES ($1, 'Flapping', "
        "'port_flap', '{}'::jsonb, 60) RETURNING id",
        ids["sw-a"],
    )
    await c.execute(
        "INSERT INTO event_conditions (sensor_id, source, key, status, first_at, last_at, "
        "message) VALUES ($1, 'flap', '1', 'warning', now(), now(), 'Gi1/0/1 flapping'), "
        "($1, 'flap', '7', 'warning', now(), now(), 'gone port flapping')",
        flap,
    )
    await c.execute(
        "INSERT INTO port_flap_episodes (device_id, if_index, port_name, started_at, "
        "transitions) VALUES ($1, 1, 'Gi1/0/1', now(), 5)",
        ids["sw-a"],
    )
    return ids


@pytest.mark.parametrize("ndb", MODES, indirect=True)
async def test_up_down_up_backfill_and_refusal(
    ndb: tuple[str, Any, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    url, engine, mode = ndb
    await _to_before(engine, mode)
    rev, before = revision_of("PORT-NAMES")
    c = await asyncpg.connect(_plain(url))
    try:
        await _migrate(engine, "upgrade", before)
        ids = await _seed(c)
        dump = await _dump(c)
        monkeypatch.setenv("NETMON_MIGRATION_BATCH_SIZE", "1")  # one device per batch
        await _migrate(engine, "upgrade", rev)
        # backfill: the name of the port at the row's ifIndex now; none without a port
        got = {
            (r["device_id"], r["if_index"]): (r["if_name"], r["if_last_seen"])
            for r in await c.fetch("SELECT * FROM port_kind_overrides")
        }
        for dev in ("sw-a", "sw-b"):
            assert got[(ids[dev], 2)] == ("Gi1/0/2", None)
            assert got[(ids[dev], 9)] == (None, None)
        assert got[(ids["sw-none"], 2)] == (None, None)
        imp = {r[0]: r[1] for r in await c.fetch(
            "SELECT device_id, if_name FROM port_importance_overrides")}  # fmt: skip
        assert imp == {ids["sw-a"]: "Gi1/0/1", ids["sw-b"]: "Gi1/0/1", ids["sw-none"]: None}
        ln = await c.fetchrow("SELECT a_if_name, b_if_name, a_if_last_seen FROM topology_links")
        assert tuple(ln) == ("Gi1/0/2", None, None)
        conds = [tuple(r) for r in await c.fetch(
            "SELECT key, if_name FROM event_conditions ORDER BY key")]  # fmt: skip
        assert conds == [("1", "Gi1/0/1"), ("7", None)]
        # no 1.10 value changed: down again gives back every touched table exactly
        await _migrate(engine, "downgrade", before)
        assert await _dump(c) == dump
        await _migrate(engine, "upgrade", rev)
        assert await _dump(c) != dump  # the new columns are back

        # a remembered port (absent now) and a parked setting: the downgrade is refused
        await c.execute(
            "UPDATE port_kind_overrides SET if_last_seen = now() WHERE device_id = $1 AND "
            "if_index = 2",
            ids["sw-a"],
        )
        await c.execute(
            "INSERT INTO port_kind_overrides (device_id, if_index, kind, if_name, if_last_seen) "
            "VALUES ($1, -1, 'printer', 'Gi2/0/1', now())",
            ids["sw-b"],
        )
        monkeypatch.delenv("NETMON_FORCE_DOWNGRADE", raising=False)
        with pytest.raises(Exception, match="0054 downgrade refused: 2 port settings"):
            await _migrate(engine, "downgrade", before)
        assert await c.fetchval("SELECT count(*) FROM port_kind_overrides WHERE if_index < 0")
        # forced: the parked row (which 1.10 applies to no port) goes, every table is exact
        monkeypatch.setenv("NETMON_FORCE_DOWNGRADE", "1")
        await _migrate(engine, "downgrade", before)
        assert await _dump(c) == dump
        await _migrate(engine, "upgrade", rev)
    finally:
        await c.close()
