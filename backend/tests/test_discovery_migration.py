"""[1.11 stage C] Migration `DISCOVERY-RUNTIME` (0052) on TimescaleDB and plain PostgreSQL:

- up / down / up: every 1.10 table and the discovery tables come back exactly;
- with the stage A 1.10 fixture: up to the head, then down to 1.10 (forced, for 0050's
  device-template links): every 1.10 table byte for byte (the stage A dump);
- the instance-set mirror: whatever writes `infra_instance_sets` / `infra_instances`, the rule
  and its objects follow in the same transaction (a change of `last_seen` alone is not copied);
- the keep-in-sync objects carry exactly the 1.10 `known` and `ignored` lists;
- the switch starts and stops nothing: the same sensors collect, and the keep-in-sync pairs due
  are the ones 1.10's own query picks (same schedule)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import asyncpg
import pytest

from netmon.runtime import Runtime
from tests import test_links_migration as _lm
from tests.conftest import _plain, make_settings, migration_head, requires_db, revision_of
from tests.test_links_migration import (
    MODES,
    NEW_TABLES,
    _collecting,
    _dump,
    _migrate,
    _seed_110,
    _tables,
    _to_before,
)

pytestmark = requires_db

ddb = _lm.db  # an empty database of its own per DB mode (the stage A fixture)

# the 1.10 query of the pairs due (services.template_sync.due as of 1.10)
DUE_110 = (
    "SELECT s.device_id, s.template_id FROM device_template_sync s "
    "JOIN devices d ON d.id = s.device_id WHERE s.enabled AND d.enabled "
    "AND (s.last_sync_at IS NULL OR s.last_sync_at <= $1) "
    "ORDER BY s.last_sync_at NULLS FIRST, s.device_id, s.template_id LIMIT 50"
)
OID = "1.3.6.1.4.1.9.9.13.1.3.1.3"


async def _dump_discovery(c: asyncpg.Connection) -> dict[str, Any]:
    out = await _dump(c)
    for table in ("discovery_rules", "discovered_objects", "upgrade_reports"):
        out[f"{table}.rows"] = [
            r[0]
            for r in await c.fetch(f"SELECT t::text FROM {table} t ORDER BY id")  # noqa: S608
        ]
    out["triggers"] = sorted(
        r[0] for r in await c.fetch("SELECT tgname FROM pg_trigger WHERE NOT tgisinternal")
    )
    return out


async def _more_sync_rows(c: asyncpg.Connection) -> None:
    """Keep-in-sync rows besides the fixture's: one whose template no longer exists (no rule:
    the 1.10 row alone is its record), one OFF, one on a disabled device."""
    sw2 = await c.fetchval("SELECT id FROM devices WHERE name = 'sw2'")
    off = await c.fetchval("SELECT id FROM devices WHERE name = 'off-dev'")
    for dev, tid, on in ((sw2, "no_such_tpl", True), (sw2, "generic_ping", False),
                         (off, "generic_ping", True)):  # fmt: skip
        await c.execute(
            "INSERT INTO device_template_sync (device_id, template_id, enabled, known, ignored, "
            "last_sync_at) VALUES ($1, $2, $3, '[]', '[]', now() - interval '3 hours')",
            dev,
            tid,
            on,
        )


@pytest.mark.parametrize("ddb", MODES, indirect=True)
async def test_up_down_up(ddb: tuple[str, Any, str]) -> None:
    url, engine, mode = ddb
    await _to_before(engine, mode)
    rev, before = revision_of("DISCOVERY-RUNTIME")
    assert before == revision_of("DEVICE-KIND")[0]
    c = await asyncpg.connect(_plain(url))
    try:
        await _seed_110(c)
        await _migrate(engine, "upgrade", before)
        dump = await _dump_discovery(c)
        await _migrate(engine, "upgrade", rev)
        assert len([t for t in (await _dump_discovery(c))["triggers"] if "netmon_dr" in t]) == 6
        await _migrate(engine, "downgrade", before)
        assert await _dump_discovery(c) == dump
        await _migrate(engine, "upgrade", rev)
        from tests.test_template_sync_migration import _lineage

        assert rev in _lineage(migration_head())
    finally:
        await c.close()


@pytest.mark.parametrize("ddb", MODES, indirect=True)
async def test_head_down_to_110_is_exact(
    ddb: tuple[str, Any, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    url, engine, mode = ddb
    _rev, before_links = await _to_before(engine, mode)
    c = await asyncpg.connect(_plain(url))
    try:
        await _seed_110(c)
        await _more_sync_rows(c)
        dump = await _dump(c)
        await _migrate(engine, "upgrade", migration_head())
        monkeypatch.setenv("NETMON_FORCE_DOWNGRADE", "1")
        await _migrate(engine, "downgrade", before_links)
        got = await _dump(c)
        for key in dump:
            assert got[key] == dump[key], key
        assert not NEW_TABLES & await _tables(c)
        assert not await c.fetch("SELECT tgname FROM pg_trigger WHERE tgname LIKE 'netmon_dr%'")
    finally:
        await c.close()


@pytest.mark.parametrize("ddb", MODES, indirect=True)
async def test_instance_set_mirror_and_sync_lists(ddb: tuple[str, Any, str]) -> None:
    url, engine, mode = ddb
    await _to_before(engine, mode)
    c = await asyncpg.connect(_plain(url))
    try:
        ids = await _seed_110(c)
        await _migrate(engine, "upgrade", migration_head())
        set_id = await c.fetchval("SELECT id FROM infra_instance_sets")
        rule = await c.fetchrow("SELECT * FROM discovery_rules WHERE legacy_set_id = $1", set_id)

        async def objs() -> dict[str, Any]:
            return {
                r["key"]: r
                for r in await c.fetch(
                    "SELECT * FROM discovered_objects WHERE rule_id = $1", rule["id"]
                )
            }

        # a set change (the 1.10 PATCH): the rule follows
        await c.execute(
            "UPDATE infra_instance_sets SET auto_add = 'off', max_instances = 7, "
            "missing_policy = 'alert' WHERE id = $1",
            set_id,
        )
        r = await c.fetchrow("SELECT * FROM discovery_rules WHERE id = $1", rule["id"])
        assert (r["auto_add"], r["max_objects"], r["missing_policy"]) == ("off", 7, "alert")
        # a new instance, an instance gone, a monitor change
        await c.execute(
            "INSERT INTO infra_instances (set_id, key, label, attributes, first_seen, last_seen) "
            "VALUES ($1, 'c', 'Service C', '{\"z\": 1}', now(), now())",
            set_id,
        )
        await c.execute(
            "UPDATE infra_instances SET present = false, missing_since = now() WHERE key = 'a'"
        )
        await c.execute("UPDATE infra_instances SET monitor = 'on' WHERE key = 'b'")
        o = await objs()
        assert set(o) == {"a", "b", "c"}
        assert (o["c"]["label"], json.loads(o["c"]["attributes"])) == ("Service C", {"z": 1})
        assert o["a"]["present"] is False and o["a"]["missing_since"] is not None
        assert o["b"]["monitor"] == "on"
        # last_seen alone (the attribute refresh of every collection) is not copied
        seen = o["c"]["last_seen"]
        await c.execute(
            "UPDATE infra_instances SET last_seen = last_seen + interval '1 hour' WHERE key = 'c'"
        )
        assert (await objs())["c"]["last_seen"] == seen
        # the sensor deleted: SET NULL in both
        await c.execute("DELETE FROM sensors WHERE id = $1", ids["svc-a"])
        assert (await objs())["a"]["sensor_id"] is None
        # an instance deleted; the whole set deleted (with its binding)
        await c.execute("DELETE FROM infra_instances WHERE key = 'c'")
        assert set(await objs()) == {"a", "b"}
        new_set = await c.fetchval(
            "INSERT INTO infra_instance_sets (binding_id, device_id, set_key, max_instances, "
            "missing_policy) VALUES ($1, $2, 'disks', 10, 'warning') RETURNING id",
            ids["b_paused"],
            ids["srv1"],
        )
        nr = await c.fetchrow("SELECT * FROM discovery_rules WHERE legacy_set_id = $1", new_set)
        assert (nr["link_id"], nr["item_key"], nr["kind"], nr["legacy_source"]) == (
            ids["b_paused"], "disks", "instance_set", "instance_set",
        )  # fmt: skip
        assert nr["keep_days"] == 0
        await c.execute("DELETE FROM infra_instance_sets WHERE id = $1", set_id)
        assert (
            await c.fetchval("SELECT count(*) FROM discovery_rules WHERE id = $1", rule["id"]) == 0
        )
        # the keep-in-sync rule: its objects carry exactly the 1.10 lists
        from netmon.links.discovery.store import key_tuple

        sync = await c.fetchrow("SELECT known, ignored FROM device_template_sync")
        srule = await c.fetchval("SELECT id FROM discovery_rules WHERE kind = 'snmp_table'")
        rows = await c.fetch(
            "SELECT key, attributes, monitor FROM discovered_objects WHERE rule_id = $1", srule
        )
        known = {key_tuple(r["key"]) for r in rows if json.loads(r["attributes"]).get("known")}
        ignored = {key_tuple(r["key"]) for r in rows if r["monitor"] == "ignored"}
        assert known == {tuple(k) for k in json.loads(sync["known"])}
        assert ignored == {tuple(k) for k in json.loads(sync["ignored"])}
        assert ("snmp_custom", f"{OID}.9", None) in ignored
    finally:
        await c.close()


@pytest.mark.parametrize("ddb", MODES, indirect=True)
async def test_switch_starts_and_stops_nothing(ddb: tuple[str, Any, str], tmp_path: Path) -> None:
    url, engine, mode = ddb
    await _to_before(engine, mode)
    c = await asyncpg.connect(_plain(url))
    runtime: Runtime | None = None
    try:
        await _seed_110(c)
        await _more_sync_rows(c)
        await c.execute("UPDATE device_template_sync SET last_sync_at = now() - interval '2 hours'")
        t = datetime.now(UTC) - timedelta(minutes=60)
        due_110 = [(int(r[0]), str(r[1])) for r in await c.fetch(DUE_110, t)]
        assert len(due_110) == 2  # cisco_ios on sw1, the missing template on sw2
        before = await _collecting(c)
        await _migrate(engine, "upgrade", migration_head())
        # [1.11 stage D] 0053 holds the detached sensor that did not collect in 1.10 (no area
        # ON): disabled instead of starting (tests/test_fewer_toggles_migration.py)
        e, st, msg = before["states"]["detached"]
        before["states"]["detached"] = (False, st, msg)
        assert await _collecting(c) == before
        from netmon.services.template_sync import DUE_SQL

        sql = DUE_SQL.replace(":t", "$1")
        assert [(int(r[0]), str(r[1])) for r in await c.fetch(sql, t)] == due_110
        settings = make_settings(
            url, tmp_path, **({"NETMON_DISABLE_TIMESCALE": "1"} if mode == "fallback" else {})
        )
        runtime = Runtime(settings)
        await runtime.start(run_poller=False, maintenance=False)
        got = await _collecting(c)

        def run_state(x: dict[str, Any]) -> dict[str, Any]:
            return {
                **x,
                "states": {k: (e, st == "paused", msg) for k, (e, st, msg) in x["states"].items()},
            }

        assert run_state(got) == run_state(before)
        # no interface rule exists by itself: nothing new is read
        assert (
            await c.fetchval("SELECT count(*) FROM discovery_rules WHERE kind = 'snmp_interfaces'")
            == 0
        )
    finally:
        if runtime is not None:
            await runtime.stop()
        await c.close()
