"""[infra-S1] Migration `infra_vmware` (provisional 0032): up / down / up in the suite's DB mode,
the tables, CHECKs and unique indexes of data-model § [infra-S1], an upgrade of a populated
previous head that changes no row, and a downgrade that maps `infra` → `none`, `blocked` →
`failed` and deletes condition sensors, follow windows and `infra_object_change` events (the
`0031` CHECKs could not be restored otherwise). Statements are idempotent in both directions.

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
    migration_module,
    revision_of,
    scratch_database,
)

pytestmark = requires_db

SLUG = "infra_vmware"
NEW_TABLES = {
    "infra_objects",
    "infra_relations",
    "infra_vsphere_sources",
    "infra_inventory_conditions",
    "infra_promotion_rules",
}
NEW_COLUMNS = {
    ("template_bindings", "via_binding_id"),
    ("template_bindings", "object_ref"),
    ("maintenance_windows", "infra_follow"),
}
SENSOR = (
    "INSERT INTO sensors (device_id, name, type, config, status, status_message) "
    "VALUES ($1, $2, $3, $4::jsonb, 'unknown', '') RETURNING id"
)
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
    """Every row of every table, restricted to the given columns (the previous head's)."""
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
    """Previous-head rows touching every table the migration alters: devices / groups in each
    dependency mode, a binding, collection states in each state, a maintenance window, events."""
    gid = await conn.fetchval(
        "INSERT INTO groups (name, dependency_mode) VALUES ('g', 'none') RETURNING id"
    )
    did = await conn.fetchval(
        "INSERT INTO devices (group_id, name, host) VALUES ($1, 'vc1', '10.0.0.1') RETURNING id",
        gid,
    )
    d2 = await conn.fetchval(
        "INSERT INTO devices (group_id, name, host, dependency_mode, dependency_device_id) "
        "VALUES ($1, 'sw', '10.0.0.2', 'device', $2) RETURNING id",
        gid,
        did,
    )
    sid = await conn.fetchval(SENSOR, did, "Ping", "ping", "{}")
    bid = await conn.fetchval(BINDING, did, "acme_app")
    for i, state in enumerate(("ok", "failed", "backoff", "disabled")):
        await conn.execute(
            "INSERT INTO infra_collection_state (device_id, source, state) VALUES ($1, $2, $3)",
            did,
            f"src{i}",
            state,
        )
    await conn.execute(
        "INSERT INTO maintenance_windows (name, scope, device_id, kind, starts_at, ends_at) "
        "VALUES ('patch', 'device', $1, 'once', now(), now() + interval '1 hour')",
        d2,
    )
    for kind in ("status_change", "infra_sync"):
        await conn.execute(
            "INSERT INTO events (time, device_id, sensor_id, kind, message) "
            "VALUES (now(), $1, $2, $3, 'm')",
            did,
            sid,
            kind,
        )
    return {"group": gid, "device": did, "device2": d2, "sensor": sid, "binding": bid}


async def _constraints(conn: asyncpg.Connection, ids: dict[str, int]) -> dict[str, int]:
    """Every CHECK and unique index of the slice; leaves rows the downgrade must handle."""
    gid, vc = ids["group"], ids["device"]
    vcb = await conn.fetchval(BINDING, vc, "vmware_vcenter")
    host = await conn.fetchval(
        "INSERT INTO devices (group_id, name, host, infra_kind) "
        "VALUES ($1, 'esx1', '10.0.1.1', 'hypervisor') RETURNING id",
        gid,
    )
    vm = await conn.fetchval(
        "INSERT INTO devices (group_id, name, host, infra_kind, dependency_mode) "
        "VALUES ($1, 'web01', '10.0.2.1', 'vm', 'infra') RETURNING id",
        gid,
    )
    # dependency_mode: `infra` accepted on devices and groups, old values still accepted
    for mode in ("inherit", "none", "infra"):
        await conn.execute("UPDATE groups SET dependency_mode = $1 WHERE id = $2", mode, gid)
    await conn.execute("UPDATE groups SET dependency_mode = 'none' WHERE id = $1", gid)
    gi = await conn.fetchval(
        "INSERT INTO groups (name, dependency_mode) VALUES ('vms', 'infra') RETURNING id"
    )
    for table, rid in (("devices", vm), ("groups", gid)):
        with pytest.raises(asyncpg.CheckViolationError, match=f"{table}_dependency_mode_check"):
            await conn.execute(f"UPDATE {table} SET dependency_mode = 'cloud' WHERE id = $1", rid)
    # template_bindings: via binding and object ref both or neither
    hb = await conn.fetchval(
        "INSERT INTO template_bindings (device_id, template_id, template_version, "
        "template_source, resolved, resolved_digest, via_binding_id, object_ref) "
        "VALUES ($1, 'vmware_esxi_host', 1, 'builtin', '{}', repeat('a', 64), $2, 'host-12') "
        "RETURNING id",
        host,
        vcb,
    )
    for stmt in (
        "UPDATE template_bindings SET object_ref = NULL WHERE id = $1",
        "UPDATE template_bindings SET via_binding_id = NULL WHERE id = $1",
    ):
        with pytest.raises(asyncpg.CheckViolationError, match="template_bindings_via_check"):
            await conn.execute(stmt, hb)
    with pytest.raises(asyncpg.CheckViolationError, match="template_bindings_via_check"):
        await conn.execute(
            "UPDATE template_bindings SET object_ref = 'host-1' WHERE id = $1", ids["binding"]
        )
    # collection state: `blocked` accepted
    await conn.execute(
        "INSERT INTO infra_collection_state (device_id, source, state) "
        "VALUES ($1, 'vsphere', 'blocked')",
        vc,
    )
    with pytest.raises(asyncpg.CheckViolationError):
        await conn.execute("UPDATE infra_collection_state SET state = 'stuck'")
    # maintenance windows: follow window
    win = await conn.fetchval(
        "INSERT INTO maintenance_windows (name, scope, device_id, kind, starts_at, ends_at, "
        "infra_follow) VALUES ('Host maintenance mode: esx1', 'device', $1, 'once', now(), "
        "now() + interval '1 hour', 'host') RETURNING id",
        host,
    )
    assert (
        await conn.fetchval("SELECT count(*) FROM maintenance_windows WHERE infra_follow IS NULL")
        == 1
    )
    with pytest.raises(asyncpg.CheckViolationError, match="maintenance_windows_infra_follow"):
        await conn.execute("UPDATE maintenance_windows SET infra_follow = 'vm' WHERE id = $1", win)
    # infra_objects
    obj = (
        "INSERT INTO infra_objects (binding_id, source_device_id, type, ref, name, first_seen, "
        "last_seen, device_id) VALUES ($1, $2, $3, $4, $5, now(), now(), $6) RETURNING id"
    )
    host_obj = await conn.fetchval(obj, vcb, vc, "host", "host-12", "esx1", host)
    vm_obj = await conn.fetchval(obj, vcb, vc, "vm", "vm-62", "web01", vm)
    cl_obj = await conn.fetchval(obj, vcb, vc, "cluster", "domain-c7", "cl1", None)
    ds_obj = await conn.fetchval(obj, vcb, vc, "datastore", "datastore-1", "ds1", None)
    row = await conn.fetchrow("SELECT * FROM infra_objects WHERE id = $1", vm_obj)
    assert row["attributes"] == "{}" and row["conditions"] == "{}" and row["deleted_at"] is None
    with pytest.raises(asyncpg.UniqueViolationError, match="ux_infra_objects_ref"):
        await conn.fetchval(obj, vcb, vc, "vm", "vm-62", "dup", None)
    with pytest.raises(asyncpg.UniqueViolationError, match="ux_infra_objects_device"):
        await conn.fetchval(obj, vcb, vc, "vm", "vm-63", "other", vm)  # one device, one object
    await conn.fetchval(obj, vcb, vc, "vm", "vm-64", "a", None)  # many objects without device
    await conn.fetchval(obj, vcb, vc, "folder", "group-v1", "vm", None)
    with pytest.raises(asyncpg.CheckViolationError, match="infra_objects_type_check"):
        await conn.fetchval(obj, vcb, vc, "volume", "vol-1", "v", None)
    # infra_relations
    rel = (
        "INSERT INTO infra_relations (from_device_id, kind, to_device_id, to_object_id, source, "
        "binding_id) VALUES ($1, $2, $3, $4, $5, $6) RETURNING id"
    )
    await conn.fetchval(rel, vm, "runs_on", host, host_obj, "vsphere", vcb)
    await conn.fetchval(rel, host, "member_of", vc, cl_obj, "vsphere", vcb)
    await conn.fetchval(rel, vm, "uses_storage", None, ds_obj, "vsphere", vcb)
    with pytest.raises(asyncpg.UniqueViolationError, match="ux_infra_relations_runs_on"):
        await conn.fetchval(rel, vm, "runs_on", vc, None, "vsphere", vcb)  # one host per device
    with pytest.raises(asyncpg.UniqueViolationError, match="ux_infra_relations"):
        await conn.fetchval(rel, vm, "uses_storage", None, ds_obj, "vsphere", vcb)
    with pytest.raises(asyncpg.CheckViolationError, match="infra_relations_target_check"):
        await conn.fetchval(rel, vm, "member_of", None, None, "vsphere", vcb)
    with pytest.raises(asyncpg.CheckViolationError, match="infra_relations_self_check"):
        await conn.fetchval(rel, vm, "member_of", vm, None, "vsphere", vcb)
    with pytest.raises(asyncpg.CheckViolationError, match="infra_relations_kind_check"):
        await conn.fetchval(rel, vm, "depends_on", host, None, "vsphere", vcb)
    with pytest.raises(asyncpg.CheckViolationError, match="infra_relations_source_check"):
        await conn.fetchval(rel, vm, "member_of", host, None, "lldp", vcb)
    await conn.fetchval(rel, vm, "member_of", host, None, "manual", None)
    # infra_vsphere_sources
    await conn.execute("INSERT INTO infra_vsphere_sources (binding_id) VALUES ($1)", vcb)
    src = await conn.fetchrow("SELECT * FROM infra_vsphere_sources WHERE binding_id = $1", vcb)
    assert src["hosts_auto_add"] is True and src["privilege_state"] == "not_checked"
    assert src["privileges_excess"] == "[]" and src["inventory_counts"] == "{}"
    assert src["hosts_confirmed_at"] is None
    assert src["pending_hosts"] is None  # [S1-14] bind-time host choice, NULL by default
    with pytest.raises(asyncpg.UniqueViolationError):
        await conn.execute("INSERT INTO infra_vsphere_sources (binding_id) VALUES ($1)", vcb)
    with pytest.raises(asyncpg.CheckViolationError, match="privilege_state_check"):
        await conn.execute("UPDATE infra_vsphere_sources SET privilege_state = 'admin'")
    for state in ("read_only", "excess", "unknown"):
        await conn.execute("UPDATE infra_vsphere_sources SET privilege_state = $1", state)
    # infra_inventory_conditions + a condition sensor
    cond_sensor = await conn.fetchval(
        SENSOR,
        vc,
        "Unexpected power-off",
        "vsphere",
        f'{{"binding_id": {vcb}, "query": "inventory.condition", '
        '"condition": "power_off_unexpected"}',
    )
    await conn.fetchval(
        SENSOR, vc, "Datastores", "vsphere", f'{{"binding_id": {vcb}, "query": "datastores"}}'
    )
    cond = (
        "INSERT INTO infra_inventory_conditions (binding_id, condition, enabled, params, "
        "sensor_id) VALUES ($1, $2, true, '{}', $3)"
    )
    await conn.execute(cond, vcb, "power_off_unexpected", cond_sensor)
    for c in ("snapshot_age", "tools_not_running", "heartbeat_lost", "guest_disk_full"):
        await conn.execute(cond, vcb, c, None)
    with pytest.raises(asyncpg.UniqueViolationError):
        await conn.execute(cond, vcb, "snapshot_age", None)
    with pytest.raises(asyncpg.CheckViolationError, match="condition_check"):
        await conn.execute(cond, vcb, "cpu_high", None)
    # infra_promotion_rules
    rule = (
        "INSERT INTO infra_promotion_rules (binding_id, name, match, group_id, "
        "definition_digest) VALUES ($1, $2, '{\"power\": [\"on\"]}', $3, repeat('d', 64)) "
        "RETURNING id"
    )
    rid = await conn.fetchval(rule, vcb, "Web VMs", gi)
    r = await conn.fetchrow("SELECT * FROM infra_promotion_rules WHERE id = $1", rid)
    assert r["enabled"] is False and r["add_ping"] is True and r["templates"] == "[]"
    assert r["sort_order"] == 0 and r["previewed_digest"] is None
    with pytest.raises(asyncpg.UniqueViolationError, match="ux_infra_promotion_rules_name"):
        await conn.fetchval(rule, vcb, "web vms", gi)
    await conn.execute("DELETE FROM groups WHERE id = $1", gi)  # SET NULL, rule kept
    assert await conn.fetchval("SELECT group_id FROM infra_promotion_rules") is None
    # the new event kind
    await conn.execute(
        "INSERT INTO events (time, device_id, kind, message) "
        "VALUES (now(), $1, 'infra_object_change', 'VM web01: powered off')",
        vc,
    )
    # cascades: a device delete clears its object link (SET NULL) and its relations
    scratch = await conn.fetchval(
        "INSERT INTO devices (group_id, name, host) VALUES ($1, 'tmp', 'h') RETURNING id", gid
    )
    await conn.execute("UPDATE infra_objects SET device_id = $1 WHERE id = $2", scratch, ds_obj)
    await conn.fetchval(rel, scratch, "runs_on", host, host_obj, "vsphere", vcb)
    await conn.execute("DELETE FROM devices WHERE id = $1", scratch)
    assert await conn.fetchval("SELECT device_id FROM infra_objects WHERE id = $1", ds_obj) is None
    assert (
        await conn.fetchval(
            "SELECT count(*) FROM infra_relations WHERE from_device_id = $1", scratch
        )
        == 0
    )
    # cascades: a binding delete removes everything of it (a throw-away vCenter binding)
    vc2 = await conn.fetchval(BINDING, ids["device2"], "vmware_vcenter")
    o2 = await conn.fetchval(obj, vc2, ids["device2"], "datastore", "datastore-9", "ds9", None)
    await conn.fetchval(rel, vm, "uses_storage", None, o2, "vsphere", vc2)
    hb2 = await conn.fetchval(
        "INSERT INTO template_bindings (device_id, template_id, template_version, "
        "template_source, resolved, resolved_digest, via_binding_id, object_ref) "
        "VALUES ($1, 'vmware_esxi_host', 1, 'builtin', '{}', repeat('a', 64), $2, 'host-9') "
        "RETURNING id",
        vm,
        vc2,
    )
    await conn.execute("INSERT INTO infra_vsphere_sources (binding_id) VALUES ($1)", vc2)
    await conn.execute("DELETE FROM template_bindings WHERE id = $1", vc2)
    assert await conn.fetchval("SELECT count(*) FROM infra_objects WHERE binding_id = $1", vc2) == 0
    assert (
        await conn.fetchval("SELECT count(*) FROM infra_relations WHERE to_object_id = $1", o2) == 0
    )
    assert await conn.fetchval("SELECT count(*) FROM template_bindings WHERE id = $1", hb2) == 0
    assert (
        await conn.fetchval("SELECT count(*) FROM infra_vsphere_sources WHERE binding_id = $1", vc2)
        == 0
    )
    return {"vm": vm, "host": host, "window": win, "cond_sensor": cond_sensor}


async def test_up_down_up(rt: Any) -> None:
    off = bool(rt.settings.netmon_disable_timescale)
    rev = revision_of(SLUG)
    prev = down_revision_of(SLUG)
    assert prev == revision_of("infra_kiosk_display")  # the chain D1 -> this
    module = migration_module(SLUG)
    async with scratch_database("s1m") as (engine, url):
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
            assert all(c in cols[t] for t, c in NEW_COLUMNS)
            for table, old in cols_before.items():  # nothing dropped
                assert set(old) <= set(cols[table]), table
            # the upgrade changes no existing row; the new columns are NULL
            assert await _snapshot(conn, cols_before) == before
            assert (
                await conn.fetchval(
                    "SELECT count(*) FROM template_bindings "
                    "WHERE via_binding_id IS NOT NULL OR object_ref IS NOT NULL"
                )
                == 0
            )
            assert (
                await conn.fetchval(
                    "SELECT count(*) FROM maintenance_windows WHERE infra_follow IS NOT NULL"
                )
                == 0
            )
            for t in NEW_TABLES:
                assert await conn.fetchval(f"SELECT count(*) FROM {t}") == 0, t
            made = await _constraints(conn, ids)
            for stmt in module.UPGRADE:  # idempotent up, rows kept
                await conn.execute(stmt)
            assert await conn.fetchval("SELECT count(*) FROM infra_relations") == 4
        finally:
            await conn.close()

        await migrate_to(engine, prev, timescale_disabled=off)
        assert await alembic_version(url) == prev
        conn = await asyncpg.connect(url)
        try:
            cols = await _columns(conn)
            assert not NEW_TABLES & set(cols)
            assert not any(c in cols[t] for t, c in NEW_COLUMNS)
            # `infra` → `none` (no suppression), `blocked` → `failed`
            vm = await conn.fetchrow("SELECT * FROM devices WHERE id = $1", made["vm"])
            assert vm["dependency_mode"] == "none" and vm["dependency_device_id"] is None
            assert (
                await conn.fetchval("SELECT count(*) FROM groups WHERE dependency_mode = 'infra'")
                == 0
            )
            states = await conn.fetch(
                "SELECT source, state FROM infra_collection_state ORDER BY source"
            )
            assert {r["source"]: r["state"] for r in states}["vsphere"] == "failed"
            assert "blocked" not in {r["state"] for r in states}
            # condition sensor, follow window and new-kind event gone; everything else kept
            assert (
                await conn.fetchval(
                    "SELECT count(*) FROM sensors WHERE id = $1", made["cond_sensor"]
                )
                == 0
            )
            assert (
                await conn.fetchval(
                    "SELECT count(*) FROM sensors WHERE config->>'query' = 'datastores'"
                )
                == 1
            )
            assert (
                await conn.fetchval(
                    "SELECT count(*) FROM maintenance_windows WHERE id = $1", made["window"]
                )
                == 0
            )
            assert await conn.fetchval("SELECT count(*) FROM maintenance_windows") == 1
            assert (
                await conn.fetchval(
                    "SELECT count(*) FROM events WHERE kind = 'infra_object_change'"
                )
                == 0
            )
            assert await conn.fetchval("SELECT count(*) FROM events") == 2
            # the previous head's rows are as they were
            seeded = await _snapshot(
                conn, {t: cols_before[t] for t in ("events", "maintenance_windows", "sensors")}
            )
            assert seeded["events"] == before["events"]
            assert seeded["maintenance_windows"] == before["maintenance_windows"]
            # the 0031 CHECKs are back
            for stmt in (
                "UPDATE devices SET dependency_mode = 'infra'",
                "UPDATE groups SET dependency_mode = 'infra'",
                "UPDATE infra_collection_state SET state = 'blocked'",
            ):
                with pytest.raises(asyncpg.CheckViolationError):
                    await conn.execute(stmt)
            with pytest.raises(asyncpg.CheckViolationError, match="events_kind_check"):
                await conn.execute(
                    "INSERT INTO events (time, kind, message) "
                    "VALUES (now(), 'infra_object_change', 'm')"
                )
            for stmt in module.DOWNGRADE:  # idempotent down
                await conn.execute(stmt)
        finally:
            await conn.close()

        await migrate_to(engine, rev, timescale_disabled=off)  # up again
        assert await alembic_version(url) == rev
        conn = await asyncpg.connect(url)
        try:
            cols = await _columns(conn)
            assert NEW_TABLES <= set(cols)
            assert all(c in cols[t] for t, c in NEW_COLUMNS)
            await conn.execute(
                "UPDATE devices SET dependency_mode = 'infra' WHERE id = $1", made["vm"]
            )
        finally:
            await conn.close()


def test_models_match_the_migration() -> None:
    """The ORM constants and CHECK texts list the same values as the migration."""
    from netmon.models import infra as m_infra
    from netmon.models import infra_vmware as m

    module = migration_module(SLUG)
    assert m.OBJECT_TYPES == module.OBJECT_TYPES
    assert m.RELATION_KINDS == module.RELATION_KINDS
    # [infra-S4] 0035 adds `winrm`, [infra-S5] 0036 adds `db`, [infra-S6] 0037 adds `ldap`
    assert m.RELATION_SOURCES == migration_module("infra_exchange").RELATION_SOURCES
    assert module.RELATION_SOURCES == migration_module("infra_cluster").RELATION_SOURCES_0032
    assert m.PRIVILEGE_STATES == module.PRIVILEGE_STATES
    assert m.CONDITIONS == module.CONDITIONS
    assert m_infra.COLLECTION_STATES == module.COLLECTION_STATES_0032
    tables = {
        t.name: t
        for t in (
            m.InfraObject.__table__,
            m.InfraRelation.__table__,
            m.InfraVsphereSource.__table__,
            m.InfraInventoryCondition.__table__,
            m.InfraPromotionRule.__table__,
        )
    }
    assert set(tables) == NEW_TABLES
    ddl = "\n".join(str(s) for s in module.UPGRADE)
    for t in tables.values():
        assert f"CREATE TABLE IF NOT EXISTS {t.name} (" in ddl
        for ix in t.indexes:
            assert f" {ix.name} ON {t.name}" in ddl, ix.name
        for col in t.columns:
            assert f"\n        {col.name} " in ddl, (t.name, col.name)
