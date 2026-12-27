"""[1.11 stage A] Migration of the template links (`PLACEHOLDER = "LINKS-BASE"`), on TimescaleDB
and plain PostgreSQL (docs/design-1.11.md §3, rule 9):

- up / down / up on an empty database;
- up -> down with a 1.10 data fixture: every 1.10 table the migration reads or alters (bindings,
  instance sets, instances, template sync, settings, sensors, channels, devices, events) is
  dumped before the upgrade and after the downgrade and compared byte for byte, with its
  columns, constraints and indexes;
- what the upgrade links, leaves standalone and reports, with no 1.10 value changed;
- after the upgrade (and a start of the upgraded install) no sensor that was paused, "Feature
  off" or disabled starts collecting and no running sensor stops."""

from __future__ import annotations

import json
import secrets
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import asyncpg
import pytest

from netmon.runtime import Runtime
from tests.conftest import (
    TEST_DATABASE_URL,
    _plain,
    db_url_for,
    make_settings,
    migration_head,
    requires_db,
    revision_of,
)

pytestmark = requires_db

MODES = ["timescale", "fallback"]
NEW_TABLES = {"discovery_rules", "discovered_objects", "upgrade_reports"}
# every 1.10 table the migration reads or alters, with the columns that order its rows
TABLES_110 = {
    "groups": "id",
    "devices": "id",
    "template_bindings": "id",
    "infra_instance_sets": "id",
    "infra_instances": "id",
    "device_template_sync": "device_id, template_id",
    "settings": "key",
    "sensors": "id",
    "sensor_channels": "id",
    "events": "id",
}
NEW_COLUMNS = {
    "template_bindings": {"schema", "parent_link_id", "discovery"},
    "sensors": {"link_id", "item_key", "overrides"},
    "sensor_channels": {"follow"},
}


def _alembic(action: str, rev: str) -> Any:
    from alembic import command

    from netmon.db.migrate import _alembic_config

    def run(sync_conn: Any) -> None:
        cfg = _alembic_config()
        cfg.attributes["connection"] = sync_conn
        cfg.attributes["batch_size"] = 2  # several batches even on the small fixture
        getattr(command, action)(cfg, rev)

    return run


@pytest.fixture
async def db(rt: Runtime, request: pytest.FixtureRequest) -> AsyncIterator[tuple[str, Any, str]]:
    """(url, engine, mode) of an empty database of its own, for one DB mode."""
    from netmon.db.engine import make_engine

    mode = request.param
    assert TEST_DATABASE_URL
    if mode == "timescale" and rt.settings.netmon_disable_timescale:
        pytest.skip("suite runs in forced fallback mode")
    name = f"netmon_test_links_{secrets.token_hex(3)}"
    adm = await asyncpg.connect(_plain(TEST_DATABASE_URL))
    await adm.execute(f'CREATE DATABASE "{name}"')
    await adm.close()
    url = db_url_for(name)
    engine = make_engine(url.replace("postgresql://", "postgresql+asyncpg://"))
    try:
        yield url, engine, mode
    finally:
        await engine.dispose()
        adm = await asyncpg.connect(_plain(TEST_DATABASE_URL))
        await adm.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        await adm.close()


async def _migrate(engine: Any, action: str, rev: str) -> None:
    async with engine.connect() as ac:
        await ac.run_sync(_alembic(action, rev))
        await ac.commit()


async def _to_before(engine: Any, mode: str) -> tuple[str, str]:
    from netmon.db import timescale

    rev, before = revision_of("LINKS-BASE")
    await _migrate(engine, "upgrade", before)
    enabled = await timescale.bootstrap(engine, 90, disabled=(mode == "fallback"))
    if mode == "timescale" and not enabled:
        pytest.skip("TimescaleDB not available")
    return rev, before


async def _tables(c: asyncpg.Connection) -> set[str]:
    rows = await c.fetch("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
    return {r[0] for r in rows}


async def _dump(c: asyncpg.Connection) -> dict[str, Any]:
    """Every row (its text form) and the definition of every 1.10 table."""
    out: dict[str, Any] = {}
    for table, order in TABLES_110.items():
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


async def _rows_110(c: asyncpg.Connection) -> dict[str, list[Any]]:
    """The rows of the 1.10 tables, as JSON without the columns 1.11 adds."""
    out = {}
    for table, order in TABLES_110.items():
        drop = NEW_COLUMNS.get(table, set())
        rows = await c.fetch(f"SELECT row_to_json(t)::text FROM {table} t ORDER BY {order}")  # noqa: S608
        out[table] = [{k: v for k, v in json.loads(r[0]).items() if k not in drop} for r in rows]
    return out


# ------------------------------------------------------------------ the 1.10 fixture
RESOLVED_WIN = {
    "template": {
        "id": "windows_server",
        "requires": {"source": "winrm", "feature": "infra_servers"},
    },
    "queries": [{"id": "os", "source": "winrm"}],
    "sensors": [{"id": "uptime"}],
}


async def _seed_110(c: asyncpg.Connection) -> dict[str, int]:
    ids: dict[str, int] = {}
    gid = await c.fetchval("INSERT INTO groups (name) VALUES ('Site') RETURNING id")
    for name, enabled in (("sw1", True), ("sw2", True), ("off-dev", False), ("srv1", True)):
        ids[name] = await c.fetchval(
            "INSERT INTO devices (group_id, name, host, enabled) VALUES ($1, $2, '192.0.2.1', $3) "
            "RETURNING id",
            gid,
            name,
            enabled,
        )

    async def sensor(key: str, dev: str, type_: str, cfg: dict[str, Any], origin: str | None,
                     enabled: bool = True, status: str = "up", message: str = "",
                     state: dict[str, Any] | None = None) -> int:  # fmt: skip
        sid = await c.fetchval(
            "INSERT INTO sensors (device_id, name, type, config, enabled, status, "
            "status_message, state, origin, interval_s) VALUES ($1, $2, $3, $4::jsonb, $5, $6, "
            "$7, $8::jsonb, $9, 120) RETURNING id",
            ids[dev],
            key,
            type_,
            json.dumps(cfg),
            enabled,
            status,
            message,
            json.dumps(state or {}),
            origin,
        )
        await c.execute(
            "INSERT INTO sensor_channels (sensor_id, key, unit, warning_max, down_max, "
            "last_value, status) VALUES ($1, 'value', 'ms', 33.5, 77, 12.25, $2)",
            sid,
            status if status in ("up", "warning", "down") else "unknown",
        )
        ids[key] = sid
        return sid

    # schema 1: cisco_ios on sw1 (one link), generic_ping on sw2
    await sensor("ping1", "sw1", "ping", {}, "template:cisco_ios")
    await sensor("if3", "sw1", "snmp_interface", {"if_index": 3}, "template:cisco_ios")
    await sensor("paused-if4", "sw1", "snmp_interface", {"if_index": 4}, "template:cisco_ios",
                 enabled=False, status="paused")  # fmt: skip
    await sensor("dup-ping", "sw1", "ping", {"count": 2}, "template:cisco_ios")  # same identity
    await sensor("noid", "sw1", "exporter", {"x": 1}, "template:cisco_ios")  # no identity
    await sensor("gone-tpl", "sw1", "ping", {}, "template:no_such_template")
    await sensor("manual", "sw1", "ping", {}, "manual")
    await sensor("legacy", "sw1", "ping", {}, None)
    await sensor("ping2", "sw2", "ping", {}, "template:generic_ping")
    await sensor("off-ping", "off-dev", "ping", {}, "template:generic_ping", status="paused")
    # a keep-in-sync row of sw1: one known row present, one missing (paused by the sync), one
    # ignored
    oid = "1.3.6.1.4.1.9.9.13.1.3.1.3"
    await sensor("temp1", "sw1", "snmp_custom", {"oid": f"{oid}.1"}, "template:cisco_ios")
    await sensor("temp2", "sw1", "snmp_custom", {"oid": f"{oid}.2"}, "template:cisco_ios",
                 enabled=False, status="paused", message="No longer present on the device",
                 state={"template_sync_missing": "2026-12-01T10:00:00+00:00"})  # fmt: skip
    await c.execute(
        "INSERT INTO device_template_sync (device_id, template_id, enabled, known, ignored, "
        "last_sync_at, last_result) VALUES ($1, 'cisco_ios', true, $2::jsonb, $3::jsonb, "
        "'2026-12-01T10:00:00+00:00', '{\"added\": 0}')",
        ids["sw1"],
        json.dumps([["snmp_custom", f"{oid}.1", None], ["snmp_custom", f"{oid}.2", None]]),
        json.dumps([["snmp_custom", f"{oid}.9", None]]),
    )
    # schema 2: an active binding whose area is OFF ("Feature off"), and a paused one
    for key, state in (("b_active", "active"), ("b_paused", "paused")):
        ids[key] = await c.fetchval(
            "INSERT INTO template_bindings (device_id, template_id, template_version, "
            "template_source, instance_key, params, resolved, resolved_digest, state) "
            "VALUES ($1, 'windows_server', 3, 'builtin', $2, '{\"p\": 1}', $3::jsonb, $4, $5) "
            "RETURNING id",
            ids["srv1"],
            key,
            json.dumps(RESOLVED_WIN),
            "a" * 64,
            state,
        )
    b = ids["b_active"]
    await sensor("uptime", "srv1", "win_query",
                 {"binding_id": b, "query": "os", "sensor": "uptime", "set": None,
                  "instance": None, "rollup": None},
                 "template:windows_server", status="unknown",
                 message="Feature off: infra_servers")  # fmt: skip
    await sensor("svc-a", "srv1", "win_query",
                 {"binding_id": b, "query": "svc", "sensor": None, "set": "services",
                  "instance": "a", "rollup": None}, "template:windows_server")  # fmt: skip
    await sensor("svc-a-dup", "srv1", "win_query",
                 {"binding_id": b, "query": "svc", "sensor": None, "set": "services",
                  "instance": "a", "rollup": None}, "template:windows_server")  # fmt: skip
    await sensor("detached", "srv1", "win_query",
                 {"binding_id": None, "query": "os", "sensor": "cpu",
                  "detached_snapshot": {"x": 1}}, "template:windows_server")  # fmt: skip
    status_cfg = {"binding_id": None, "query": "__status__", "source": "winrm"}
    await sensor("status", "srv1", "win_query", status_cfg, "auto")
    await sensor("in-paused", "srv1", "win_query",
                 {"binding_id": ids["b_paused"], "query": "os", "sensor": "uptime"},
                 "template:windows_server", status="unknown",
                 message="Template binding paused")  # fmt: skip
    set_id = await c.fetchval(
        "INSERT INTO infra_instance_sets (binding_id, device_id, set_key, auto_add, rules, "
        "max_instances, missing_policy, missing_days, sync_interval_s, capped) VALUES "
        "($1, $2, 'services', 'rules', '[{\"a\": 1}]', 50, 'pause_after_days', 9, 1800, true) "
        "RETURNING id",
        b,
        ids["srv1"],
    )
    await c.execute(
        "INSERT INTO infra_instances (set_id, key, label, attributes, present, first_seen, "
        "last_seen, missing_since, monitor, sensor_id) VALUES "
        "($1, 'a', 'Service A', '{\"k\": \"v\"}', true, now() - interval '2 days', now(), NULL, "
        "'auto', $2), ($1, 'b', 'Service B', '{}', false, now() - interval '9 days', "
        "now() - interval '1 day', now() - interval '1 day', 'off', NULL)",
        set_id,
        ids["svc-a"],
    )
    for key, value in (
        ("feature_infra_servers_enabled", "false"),
        ("default_interval_s", "60"),
    ):
        await c.execute("INSERT INTO settings (key, value) VALUES ($1, $2::jsonb)", key, value)
    await c.execute("INSERT INTO events (kind, message) VALUES ('system', 'a 1.10 event')")
    return ids


# ------------------------------------------------------------------ tests
@pytest.mark.parametrize("db", MODES, indirect=True)
async def test_up_down_up(db: tuple[str, Any, str]) -> None:
    url, engine, mode = db
    rev, before = await _to_before(engine, mode)
    from tests.test_template_sync_migration import _lineage

    assert rev in _lineage(migration_head())
    c = await asyncpg.connect(_plain(url))
    try:
        tables = await _tables(c)
        dump = await _dump(c)
        await _migrate(engine, "upgrade", rev)
        assert await _tables(c) == tables | NEW_TABLES
        # an empty install: a report row, no event, nothing to lose -> the downgrade runs
        assert await c.fetchval("SELECT count(*) FROM upgrade_reports") == 1
        assert await c.fetchval("SELECT count(*) FROM events") == 0
        await _migrate(engine, "downgrade", before)
        assert await _tables(c) == tables
        assert await _dump(c) == dump
        await _migrate(engine, "upgrade", rev)
        assert await _tables(c) == tables | NEW_TABLES
    finally:
        await c.close()


@pytest.mark.parametrize("db", MODES, indirect=True)
async def test_upgrade_with_110_data_and_exact_downgrade(
    db: tuple[str, Any, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    url, engine, mode = db
    rev, before = await _to_before(engine, mode)
    c = await asyncpg.connect(_plain(url))
    try:
        ids = await _seed_110(c)
        dump = await _dump(c)
        rows = await _rows_110(c)
        await _migrate(engine, "upgrade", rev)
        # no 1.10 value changed (the new columns aside); the only new rows of 1.10 tables are
        # the report event and the device-template links
        after = await _rows_110(c)
        for table in TABLES_110:
            if table in ("events", "template_bindings"):
                assert after[table][: len(rows[table])] == rows[table], table
                continue
            assert after[table] == rows[table], table
        assert len(after["events"]) == len(rows["events"]) + 1

        link = {
            r["template_id"] if r["schema"] == 1 else r["instance_key"]: r
            for r in await c.fetch("SELECT * FROM template_bindings ORDER BY id")
        }
        assert {k: v["schema"] for k, v in link.items()} == {
            "cisco_ios": 1, "generic_ping": 1, "b_active": 2, "b_paused": 2,
        }  # fmt: skip
        # one link per (device, template): generic_ping on sw2 and on the disabled device
        n_ping = await c.fetchval(
            "SELECT count(*) FROM template_bindings WHERE template_id = 'generic_ping'"
        )
        assert n_ping == 2
        s = {
            r["name"]: r
            for r in await c.fetch("SELECT name, link_id, item_key, overrides FROM sensors")
        }
        cisco = link["cisco_ios"]["id"]
        assert (s["ping1"]["link_id"], s["ping1"]["item_key"]) == (cisco, '["ping"]')
        assert (s["if3"]["link_id"], s["if3"]["item_key"]) == (cisco, '["snmp_interface",3]')
        assert s["paused-if4"]["link_id"] == cisco
        assert json.loads(s["ping1"]["overrides"]) == {
            "config": True, "impact": True, "interval_s": True, "name": True,
        }  # fmt: skip
        for name in ("dup-ping", "noid", "gone-tpl", "manual", "legacy", "svc-a-dup",
                     "detached", "status"):  # fmt: skip
            assert s[name]["link_id"] is None, name
        assert s["uptime"]["link_id"] == ids["b_active"]
        assert json.loads(s["uptime"]["item_key"]) == {"query": "os", "sensor": "uptime"}
        assert json.loads(s["svc-a"]["item_key"]) == {
            "query": "svc", "set": "services", "instance": "a",
        }  # fmt: skip
        assert s["in-paused"]["link_id"] == ids["b_paused"]
        assert json.loads(s["uptime"]["overrides"]) == {}
        assert await c.fetchval("SELECT count(*) FROM sensor_channels WHERE follow") == 0

        # discovery: the instance set and its instances 1:1, the keep-in-sync row of sw1
        rules = {r["kind"]: r for r in await c.fetch("SELECT * FROM discovery_rules")}
        ir = rules["instance_set"]
        assert (ir["link_id"], ir["item_key"], ir["auto_add"], ir["max_objects"]) == (
            ids["b_active"], "services", "rules", 50,
        )  # fmt: skip
        assert (ir["missing_policy"], ir["missing_days"], ir["sync_interval_s"]) == (
            "pause_after_days", 9, 1800,
        )  # fmt: skip
        assert (ir["keep_days"], ir["capped"], ir["legacy_source"]) == (0, True, "instance_set")
        objs = {
            r["key"]: r
            for r in await c.fetch(
                "SELECT * FROM discovered_objects WHERE rule_id = $1 ORDER BY key", ir["id"]
            )
        }
        assert set(objs) == {"a", "b"}
        assert (objs["a"]["sensor_id"], objs["a"]["present"], objs["a"]["monitor"]) == (
            ids["svc-a"], True, "auto",
        )  # fmt: skip
        assert (objs["b"]["present"], objs["b"]["monitor"]) == (False, "off")
        assert objs["b"]["missing_since"] is not None
        sr = rules["snmp_table"]
        assert (sr["link_id"], sr["auto_add"], sr["legacy_source"], sr["keep_days"]) == (
            cisco, "rules", "template_sync", 0,
        )  # fmt: skip
        sobj = {
            json.loads(r["key"])[1]: r
            for r in await c.fetch("SELECT * FROM discovered_objects WHERE rule_id = $1", sr["id"])
        }
        oid = "1.3.6.1.4.1.9.9.13.1.3.1.3"
        assert (sobj[f"{oid}.1"]["present"], sobj[f"{oid}.1"]["sensor_id"]) == (
            True, ids["temp1"],
        )  # fmt: skip
        assert (sobj[f"{oid}.2"]["present"], sobj[f"{oid}.2"]["sensor_id"]) == (
            False, ids["temp2"],
        )  # fmt: skip
        assert sobj[f"{oid}.2"]["missing_since"] is not None
        assert sobj[f"{oid}.9"]["monitor"] == "ignored"

        # the report and its one event (counts only: names are in the admin API)
        rep = json.loads(await c.fetchval("SELECT report FROM upgrade_reports"))
        standalone = {x["name"]: x["reason"] for x in rep["standalone"]}
        assert standalone == {
            "dup-ping": "duplicate_item",
            "noid": "no_identity",
            "gone-tpl": "template_missing",
            "svc-a-dup": "duplicate_item",
            "detached": "detached",
        }
        assert {x["link_id"]: x["reason"] for x in rep["paused_links"]} == {
            ids["b_active"]: "feature_off:infra_servers",
            ids["b_paused"]: "paused",
        }
        assert rep["protection_exceptions"] == []
        ev = await c.fetchrow(
            "SELECT e.kind, e.message FROM events e JOIN upgrade_reports r ON r.event_id = e.id"
        )
        assert ev["kind"] == "system"
        assert "5 template sensors stay standalone" in ev["message"]
        for name in ("dup-ping", "gone-tpl", "sw1"):
            assert name not in ev["message"]

        # downgrade: refused without NETMON_FORCE_DOWNGRADE=1, then exact
        monkeypatch.delenv("NETMON_FORCE_DOWNGRADE", raising=False)
        with pytest.raises(RuntimeError, match="downgrade refused"):
            await _migrate(engine, "downgrade", before)
        assert NEW_TABLES <= await _tables(c)
        monkeypatch.setenv("NETMON_FORCE_DOWNGRADE", "1")
        await _migrate(engine, "downgrade", before)
        got = await _dump(c)
        for key in dump:
            assert got[key] == dump[key], key
        assert not NEW_TABLES & await _tables(c)
        # and up again: the same links
        await _migrate(engine, "upgrade", rev)
        assert await c.fetchval("SELECT count(*) FROM template_bindings WHERE schema = 1") == 3
    finally:
        await c.close()


async def _collecting(c: asyncpg.Connection) -> dict[str, Any]:
    """What collects: the network scheduler's query (poller.scheduler.start) and, for binding
    sensors, the state the collector plan reads (binding state, device, sensor, area toggle)."""
    from netmon.poller.scheduler import UNSCHEDULED_TYPES

    net = {
        r[0]
        for r in await c.fetch(
            "SELECT s.name FROM sensors s JOIN devices d ON d.id = s.device_id "
            "WHERE s.enabled AND d.enabled AND NOT (s.type = ANY($1::text[]))",
            list(UNSCHEDULED_TYPES),
        )
    }
    infra = {
        r[0]
        for r in await c.fetch(
            "SELECT s.name FROM sensors s JOIN devices d ON d.id = s.device_id "
            "JOIN template_bindings b ON b.id::text = s.config->>'binding_id' "
            "LEFT JOIN settings st ON st.key = 'feature_' || "
            "(b.resolved #>> '{template,requires,feature}') || '_enabled' "
            "WHERE s.enabled AND d.enabled AND b.state = 'active' "
            "AND COALESCE(st.value = 'true'::jsonb, false)"
        )
    }
    states = {
        r[0]: tuple(r[1:])
        for r in await c.fetch(
            "SELECT name, enabled, status, status_message FROM sensors ORDER BY name"
        )
    }
    return {"network": net, "infra": infra, "states": states}


@pytest.mark.parametrize("db", MODES, indirect=True)
async def test_nothing_starts_or_stops(db: tuple[str, Any, str], tmp_path: Path) -> None:
    """Paused, "Feature off" and disabled sensors stay so; running ones keep running — after
    the migration and after the upgraded install started (template reload included; the start
    runs 0053 too: [1.11 stage D] what did not collect is held, see below)."""
    url, engine, mode = db
    rev, _before = await _to_before(engine, mode)
    c = await asyncpg.connect(_plain(url))
    runtime: Runtime | None = None
    try:
        await _seed_110(c)
        before = await _collecting(c)
        assert "paused-if4" not in before["network"] and "off-ping" not in before["network"]
        assert "ping1" in before["network"] and "uptime" not in before["infra"]
        await _migrate(engine, "upgrade", rev)
        assert await _collecting(c) == before
        settings = make_settings(
            url, tmp_path, **({"NETMON_DISABLE_TIMESCALE": "1"} if mode == "fallback" else {})
        )
        runtime = Runtime(settings)
        await runtime.start(run_poller=False, maintenance=False)
        # a start sets the last statuses back to unknown (as every start of 1.10 does): what
        # is collected, what is paused and every message stay
        got = await _collecting(c)

        def run_state(x: dict[str, Any]) -> dict[str, Any]:
            return {
                **x,
                "states": {k: (e, st == "paused", msg) for k, (e, st, msg) in x["states"].items()},
            }

        # [1.11 stage D] 0053: the detached sensor did not collect in 1.10 (no area ON: the
        # collector did not run); the area toggles are removed, so it is disabled and held
        # (netmon.infra.holds) instead of starting. Nothing else changes.
        want = run_state(before)
        e, p, msg = want["states"]["detached"]
        want["states"]["detached"] = (False, p, msg)
        assert run_state(got) == want
        held = {
            (r[0], r[1])
            for r in await c.fetch("SELECT kind, ref_id FROM upgrade_records ORDER BY 1, 2")
        }
        det = await c.fetchval("SELECT id FROM sensors WHERE name = 'detached'")
        b_active = await c.fetchval(
            "SELECT id FROM template_bindings WHERE instance_key = 'b_active'"
        )
        assert held == {("sensor", det), ("binding", b_active)}, held
        assert (
            await c.fetchval("SELECT state FROM template_bindings WHERE id = $1", b_active)
            == "paused"
        )
        assert await c.fetchval("SELECT count(*) FROM sensor_channels WHERE follow") == 0
    finally:
        if runtime is not None:
            await runtime.stop()
        await c.close()


def test_frozen_identity_and_item_keys() -> None:
    """The migration's frozen copies equal the live functions."""
    from alembic.script import ScriptDirectory

    from netmon.db.migrate import _alembic_config
    from netmon.links import keys
    from netmon.templates.apply import identity

    rev, _ = revision_of("LINKS-BASE")
    mod = ScriptDirectory.from_config(_alembic_config()).get_revision(rev).module
    cases = [
        ("ping", {}),
        ("snmp_interface", {"if_index": "7"}),
        ("snmp_interface", {"if_index": "x"}),
        ("snmp_disk", {"storage_descr": "/var ש"}),
        ("snmp_custom", {"oid": ".1.3.6.1.2", "percent_of_oid": ".1.3.6.1.3"}),
        ("snmp_walk_count", {"oid": "1.3", "count_values": [3, 1]}),
        ("http", {"url": "https://x/"}),
        ("tcp_port", {"port": 22}),
        ("dns", {"query_name": "a", "record_type": "A"}),
        ("exporter", {}),
    ]
    for type_, cfg in cases:
        assert mod.identity(type_, cfg) == identity(type_, cfg), type_
        key = identity(type_, cfg)
        live = keys.schema1_item_key(type_, cfg)
        assert live == (None if key is None else mod.item_key_of(key)), type_
    assert mod.S2_ITEM_KEY_SQL == keys.SCHEMA2_ITEM_KEY_SQL
    # a keep-in-sync key (a JSON list) maps to the same text as the sensor's identity
    assert keys.schema1_key_text(["snmp_custom", "1.3.6.1.1", None]) == keys.schema1_item_key(
        "snmp_custom", {"oid": "1.3.6.1.1"}
    )
