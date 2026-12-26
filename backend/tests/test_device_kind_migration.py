"""[1.11 stage B] Migration of the one device-kind field (`PLACEHOLDER = "DEVICE-KIND"`), on
TimescaleDB and plain PostgreSQL: up / down / up; the stage A 1.10 fixture (plus devices of every
kind source) upgraded to the head and downgraded to 1.10 byte for byte; the backfill mapping, the
ambiguous kinds in the upgrade report; the downgrade refusal for a manual kind 1.10 cannot hold."""

from __future__ import annotations

import json
from typing import Any

import asyncpg
import pytest

from tests import test_links_migration as _lm
from tests.conftest import _plain, migration_head, requires_db, revision_of
from tests.test_links_migration import (
    MODES,
    NEW_TABLES,
    _dump,
    _migrate,
    _rows_110,
    _seed_110,
    _tables,
    _to_before,
)

pytestmark = requires_db

kdb = _lm.db  # an empty database of its own per DB mode (the stage A fixture)

KIND_COLUMNS = {"kind", "kind_source", "kind_detected"}


def _ident(cls: str, vendor: str | None = None) -> str:
    return json.dumps({"device_class": cls, "vendor": vendor, "snmp_ok": True})


async def _seed_kinds(c: asyncpg.Connection) -> dict[str, int]:
    """Devices of every mapping case (the stage A fixture's devices have neither field)."""
    gid = await c.fetchval("SELECT min(id) FROM groups") or await c.fetchval(
        "INSERT INTO groups (name) VALUES ('Kinds') RETURNING id"
    )
    ids: dict[str, int] = {}
    rows = [
        ("k-fw", None, _ident("router", "fortinet")),
        ("k-router", None, _ident("router", "cisco")),
        ("k-printer", None, _ident("printer")),
        ("k-srv", "server", _ident("server")),
        ("k-vm", "vm", None),
        ("k-amb", "server", _ident("switch")),  # contradicts: ambiguous
        ("k-amb2", "bmc", _ident("printer")),  # contradicts: ambiguous
        ("k-detected", None, None),  # the port inventory detected a switch
        ("k-none", None, None),
    ]
    for name, infra, identity in rows:
        ids[name] = await c.fetchval(
            "INSERT INTO devices (group_id, name, host, infra_kind, identity) "
            "VALUES ($1, $2, '192.0.2.9', $3, $4::jsonb) RETURNING id",
            gid,
            name,
            infra,
            identity,
        )
    await c.execute(
        "INSERT INTO port_inventory_status (device_id, detected_class, detected_at) "
        "VALUES ($1, 'switch', now())",
        ids["k-detected"],
    )
    return ids


async def _dump_all(c: asyncpg.Connection) -> dict[str, Any]:
    out = await _dump(c)
    for table, order in (("port_inventory_status", "device_id"),):
        out[f"{table}.rows"] = [
            r[0]
            for r in await c.fetch(f"SELECT t::text FROM {table} t ORDER BY {order}")  # noqa: S608
        ]
    return out


@pytest.mark.parametrize("kdb", MODES, indirect=True)
async def test_up_down_up(kdb: tuple[str, Any, str]) -> None:
    url, engine, mode = kdb
    await _to_before(engine, mode)
    rev, before = revision_of("DEVICE-KIND")
    links_rev, _ = revision_of("LINKS-BASE")
    assert before == links_rev
    c = await asyncpg.connect(_plain(url))
    try:
        await _migrate(engine, "upgrade", before)
        dump = await _dump_all(c)
        report = await c.fetchval("SELECT report::text FROM upgrade_reports")
        await _migrate(engine, "upgrade", rev)
        cols = {
            r[0]
            for r in await c.fetch(
                "SELECT column_name FROM information_schema.columns WHERE table_name = 'devices'"
            )
        }
        assert KIND_COLUMNS <= cols
        await _migrate(engine, "downgrade", before)
        assert await _dump_all(c) == dump
        assert await c.fetchval("SELECT report::text FROM upgrade_reports") == report
        await _migrate(engine, "upgrade", rev)
        from tests.test_template_sync_migration import _lineage

        assert rev in _lineage(migration_head())
    finally:
        await c.close()


@pytest.mark.parametrize("kdb", MODES, indirect=True)
async def test_backfill_and_exact_downgrade_to_110(
    kdb: tuple[str, Any, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    url, engine, mode = kdb
    _rev, before_links = await _to_before(engine, mode)
    rev, _ = revision_of("DEVICE-KIND")
    c = await asyncpg.connect(_plain(url))
    try:
        await _seed_110(c)
        ids = await _seed_kinds(c)
        dump = await _dump_all(c)
        rows = await _rows_110(c)
        await _migrate(engine, "upgrade", rev)
        # no 1.10 device value changed (only the new columns)
        after = await _rows_110(c)
        drop = KIND_COLUMNS
        assert [{k: v for k, v in r.items() if k not in drop} for r in after["devices"]] == rows[
            "devices"
        ]
        got = {
            r["name"]: (r["kind"], r["kind_source"], r["kind_detected"])
            for r in await c.fetch("SELECT name, kind, kind_source, kind_detected FROM devices")
        }
        assert got["k-fw"] == ("firewall", "discovery", "firewall")
        assert got["k-router"] == ("router", "discovery", "router")
        assert got["k-printer"] == ("printer", "discovery", "printer")
        assert got["k-srv"] == ("server", "infra", "server")
        assert got["k-vm"] == ("vm", "infra", None)
        assert got["k-amb"] == ("unknown", "discovery", "switch")
        assert got["k-amb2"] == ("unknown", "discovery", "printer")
        assert got["k-detected"] == ("switch", "discovery", None)
        assert got["k-none"] == ("unknown", "discovery", None)
        assert got["sw1"] == ("unknown", "discovery", None)
        # the ambiguous kinds are in the upgrade report, with one event (counts only)
        rep = json.loads(await c.fetchval("SELECT report FROM upgrade_reports"))
        amb = {x["device_name"]: x for x in rep["kind_ambiguous"]}
        assert set(amb) == {"k-amb", "k-amb2"}
        assert amb["k-amb"] == {
            "device_id": ids["k-amb"], "device_name": "k-amb", "infra_kind": "server",
            "device_class": "switch",
        }  # fmt: skip
        msg = await c.fetchval(
            "SELECT message FROM events WHERE id = $1", int(rep["kind_event_id"])
        )
        assert msg.startswith("Upgrade to 1.11: 2 devices") and "k-amb" not in msg
        # the API view of the report
        from netmon.links.report import out

        row = await c.fetchrow("SELECT version, created_at, report, event_id FROM upgrade_reports")

        class R:
            version, created_at, event_id = row["version"], row["created_at"], row["event_id"]
            report = json.loads(row["report"])

        view = out(R)
        assert view["device_kinds"]["ambiguous"]["count"] == 2
        # down to 1.10 (0050's own refusal needs the force for its device-template links)
        monkeypatch.setenv("NETMON_FORCE_DOWNGRADE", "1")
        await _migrate(engine, "downgrade", before_links)
        got_dump = await _dump_all(c)
        for key in dump:
            assert got_dump[key] == dump[key], key
        assert not NEW_TABLES & await _tables(c)
    finally:
        await c.close()


@pytest.mark.parametrize("kdb", MODES, indirect=True)
async def test_downgrade_refused_for_a_manual_kind_110_cannot_hold(
    kdb: tuple[str, Any, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    url, engine, mode = kdb
    await _to_before(engine, mode)
    rev, before = revision_of("DEVICE-KIND")
    c = await asyncpg.connect(_plain(url))
    try:
        ids = await _seed_kinds(c)
        await _migrate(engine, "upgrade", rev)
        # a manual kind the old fields express (dual-written) is no loss
        await c.execute(
            "UPDATE devices SET kind = 'server', kind_source = 'manual' WHERE id = $1",
            ids["k-srv"],
        )
        monkeypatch.delenv("NETMON_FORCE_DOWNGRADE", raising=False)
        await _migrate(engine, "downgrade", before)
        await _migrate(engine, "upgrade", rev)
        await c.execute(
            "UPDATE devices SET kind = 'firewall', kind_source = 'manual' WHERE id = $1",
            ids["k-router"],
        )
        with pytest.raises(RuntimeError, match="0051 downgrade refused"):
            await _migrate(engine, "downgrade", before)
        assert await c.fetchval("SELECT kind FROM devices WHERE id = $1", ids["k-router"]) == (
            "firewall"
        )
        monkeypatch.setenv("NETMON_FORCE_DOWNGRADE", "1")
        await _migrate(engine, "downgrade", before)
        cols = {
            r[0]
            for r in await c.fetch(
                "SELECT column_name FROM information_schema.columns WHERE table_name = 'devices'"
            )
        }
        assert not KIND_COLUMNS & cols
    finally:
        await c.close()
