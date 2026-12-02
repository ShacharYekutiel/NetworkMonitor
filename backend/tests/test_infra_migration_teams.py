"""[teams-T] Migration `infra_teams` (provisional 0028): up / down / up in the suite's DB mode,
columns / defaults / CHECKs exactly as scoped-permissions.md § 9.1 (compared with that section's
SQL), unique lower(name), upgrade from the previous head with data changes nothing else.

Revisions are found by slug (tests/infra_helpers.py), never hard-coded."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import asyncpg
import pytest

from netmon.db.migrate import migration_head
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

DOC = Path(__file__).resolve().parents[2] / "docs" / "scoped-permissions.md"

# PostgreSQL's spelling (format_type) of the types § 9.1 uses
_TYPE_ALIASES = {"timestamptz": "timestamp with time zone", "varchar": "character varying"}


def _split_top(body: str) -> list[str]:
    """Split a CREATE TABLE body on the commas that are not inside parentheses."""
    items, depth, cur = [], 0, ""
    for ch in body:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        if ch == "," and depth == 0:
            items.append(cur)
            cur = ""
        else:
            cur += ch
    items.append(cur)
    return [i.strip() for i in items if i.strip()]


def _doc_table(table: str) -> dict[str, dict[str, Any]]:
    """Columns of `CREATE TABLE <table>` in scoped-permissions § 9.1:
    name -> {type, nullable, default (SQL text or None)}."""
    text = DOC.read_text(encoding="utf-8")
    section = text.split("### 9.1", 1)[1].split("### 9.2", 1)[0]
    section = re.sub(r"--[^\n]*", "", section)  # SQL comments
    m = re.search(rf"CREATE TABLE {table} \((.*?)\);", section, re.S)
    assert m, f"CREATE TABLE {table} not found in {DOC}"
    cols: dict[str, dict[str, Any]] = {}
    pk: list[str] = []
    for item in _split_top(m.group(1)):
        words = item.split()
        if words[0].upper() == "PRIMARY":  # table-level key: its columns are NOT NULL
            pk = re.findall(r"[a-z_]+", item.split("(", 1)[1])
            continue
        if words[0].upper() in {"CHECK", "UNIQUE", "CONSTRAINT"}:
            continue
        # several columns may share a line: "last_directory_check_at timestamptz NULL"
        name, rest = words[0], " ".join(words[1:])
        tm = re.match(r"([a-z]+(?:\(\d+\))?(?:\[\])?)", rest)
        assert tm, item
        typ = tm.group(1)
        base = re.match(r"[a-z]+", typ).group(0)  # type: ignore[union-attr]
        typ = typ.replace(base, _TYPE_ALIASES.get(base, base), 1)
        dm = re.search(r"DEFAULT ('[^']*'|\S+)", rest)
        cols[name] = {
            "type": typ,
            "nullable": "NOT NULL" not in rest and "PRIMARY KEY" not in rest,
            "default": dm.group(1) if dm else None,
        }
    for name in pk:
        cols[name]["nullable"] = False
    return cols


async def _db_table(conn: asyncpg.Connection, table: str) -> dict[str, dict[str, Any]]:
    rows = await conn.fetch(
        "SELECT a.attname, format_type(a.atttypid, a.atttypmod) AS typ, a.attnotnull, "
        "pg_get_expr(d.adbin, d.adrelid) AS dflt, a.attidentity::text AS attidentity "
        "FROM pg_attribute a LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid "
        "AND d.adnum = a.attnum WHERE a.attrelid = $1::regclass AND a.attnum > 0 "
        "AND NOT a.attisdropped ORDER BY a.attnum",
        table,
    )
    out = {}
    for r in rows:
        dflt = r["dflt"]
        if dflt is not None:
            dflt = re.sub(r"::[a-z ]+(\[\])?$", "", dflt)  # '{}'::cidr[] -> '{}'
        out[r["attname"]] = {
            "type": r["typ"],
            "nullable": not r["attnotnull"],
            "default": dflt,
            "identity": r["attidentity"],
        }
    return out


async def _tables(conn: asyncpg.Connection) -> set[str]:
    rows = await conn.fetch("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
    return {r["tablename"] for r in rows}


async def _check_schema(conn: asyncpg.Connection) -> None:
    for table in ("teams", "team_members"):
        want = _doc_table(table)
        got = await _db_table(conn, table)
        assert list(got) == list(want), (table, list(got), list(want))
        for col, spec in want.items():
            g = got[col]
            assert g["type"] == spec["type"], (table, col, g, spec)
            assert g["nullable"] == spec["nullable"], (table, col, g, spec)
            if col == "id":
                assert g["identity"] == "a"  # GENERATED ALWAYS
            else:
                assert g["default"] == spec["default"], (table, col, g, spec)
    idx = {
        r["indexname"]: r["indexdef"]
        for r in await conn.fetch(
            "SELECT indexname, indexdef FROM pg_indexes WHERE tablename IN ('teams','team_members')"
        )
    }
    assert "UNIQUE" in idx["ux_teams_name"] and "lower((name)::text)" in idx["ux_teams_name"]
    assert "(user_id)" in idx["ix_team_members_user"]
    fks = {
        r["conname"]: r["def"]
        for r in await conn.fetch(
            "SELECT conname, pg_get_constraintdef(oid) AS def FROM pg_constraint "
            "WHERE conrelid = 'team_members'::regclass AND contype IN ('f','p')"
        )
    }
    defs = sorted(fks.values())
    assert any("REFERENCES teams(id) ON DELETE CASCADE" in d for d in defs), defs
    assert any("REFERENCES users(id) ON DELETE CASCADE" in d for d in defs), defs
    assert "PRIMARY KEY (team_id, user_id)" in defs, defs


async def _check_constraints(conn: asyncpg.Connection) -> None:
    uid = await conn.fetchval(
        "INSERT INTO users (username, role, source) VALUES ('u1', 'viewer', 'ldap') RETURNING id"
    )
    tid = await conn.fetchval(
        "INSERT INTO teams (name, source) VALUES ('Ops', 'local') RETURNING id"
    )
    row = await conn.fetchrow("SELECT * FROM teams WHERE id = $1", tid)
    assert row["description"] == ""
    assert row["outside_visibility"] == "inherit"
    assert row["allowed_cidrs"] == []
    assert row["directory_missing"] is False
    assert row["directory_ref"] is None and row["last_directory_check_at"] is None
    with pytest.raises(asyncpg.UniqueViolationError):
        await conn.execute("INSERT INTO teams (name, source) VALUES ('ops', 'ldap')")
    with pytest.raises(asyncpg.CheckViolationError):
        await conn.execute("INSERT INTO teams (name, source) VALUES ('x', 'kerberos')")
    with pytest.raises(asyncpg.CheckViolationError):
        await conn.execute(
            "INSERT INTO teams (name, source, outside_visibility) VALUES ('y', 'local', 'all')"
        )
    with pytest.raises(asyncpg.GeneratedAlwaysError):
        await conn.execute("INSERT INTO teams (id, name, source) VALUES (99, 'z', 'local')")
    await conn.execute(
        "INSERT INTO team_members (team_id, user_id, origin) VALUES ($1, $2, 'manual')", tid, uid
    )
    with pytest.raises(asyncpg.UniqueViolationError):
        await conn.execute(
            "INSERT INTO team_members (team_id, user_id, origin) VALUES ($1, $2, 'directory')",
            tid,
            uid,
        )
    with pytest.raises(asyncpg.CheckViolationError):
        await conn.execute(
            "INSERT INTO team_members (team_id, user_id, origin) VALUES ($1, $2, 'sync')", tid, uid
        )
    # deleting the user cascades his rows; deleting the team cascades the rest
    uid2 = await conn.fetchval(
        "INSERT INTO users (username, role, source) VALUES ('u2', 'viewer', 'ldap') RETURNING id"
    )
    await conn.execute(
        "INSERT INTO team_members (team_id, user_id, origin) VALUES ($1, $2, 'manual')", tid, uid2
    )
    await conn.execute("DELETE FROM users WHERE id = $1", uid)
    assert await conn.fetchval("SELECT count(*) FROM team_members") == 1
    await conn.execute("DELETE FROM teams WHERE id = $1", tid)
    assert await conn.fetchval("SELECT count(*) FROM team_members") == 0
    await conn.execute("DELETE FROM users WHERE id = $1", uid2)


def test_doc_parser_reads_section_9_1() -> None:
    cols = _doc_table("teams")
    assert cols["name"] == {"type": "character varying(128)", "nullable": False, "default": None}
    assert cols["allowed_cidrs"]["type"] == "cidr[]"
    assert cols["allowed_cidrs"]["default"] == "'{}'"
    assert cols["directory_missing"] == {"type": "boolean", "nullable": False, "default": "false"}
    assert list(_doc_table("team_members")) == ["team_id", "user_id", "origin", "synced_at"]


def test_revision_helpers() -> None:
    rev = revision_of("infra_teams")
    assert down_revision_of("infra_teams") != rev
    with pytest.raises(AssertionError):
        revision_of("no_such_migration")


async def test_migration_infra_teams_up_down_up(rt) -> None:  # type: ignore[no-untyped-def]
    disabled = bool(rt.settings.netmon_disable_timescale)
    rev, down = revision_of("infra_teams"), down_revision_of("infra_teams")
    async with scratch_database("it_teams") as (engine, url):
        # the previous head, with data
        await migrate_to(engine, down, timescale_disabled=disabled)
        conn = await asyncpg.connect(url)
        try:
            assert "teams" not in await _tables(conn)
            gid = await conn.fetchval("INSERT INTO groups (name) VALUES ('g') RETURNING id")
            await conn.execute(
                "INSERT INTO devices (group_id, name, host) VALUES ($1, 'd', 'h')", gid
            )
            await conn.execute(
                "INSERT INTO users (username, role, source) VALUES ('keep', 'admin', 'ldap')"
            )
            before_tables = await _tables(conn)
            before_settings = await conn.fetchval("SELECT count(*) FROM settings")
        finally:
            await conn.close()

        # up to this migration: the tables exist exactly as § 9.1, nothing else changed
        await migrate_to(engine, rev, timescale_disabled=disabled)
        conn = await asyncpg.connect(url)
        try:
            assert await alembic_version(url) == rev
            assert await _tables(conn) == before_tables | {"teams", "team_members"}
            assert await conn.fetchval("SELECT count(*) FROM settings") == before_settings
            assert await conn.fetchval("SELECT count(*) FROM users") == 1
            assert await conn.fetchval("SELECT count(*) FROM devices") == 1
            await _check_schema(conn)
            await _check_constraints(conn)
            await conn.execute("INSERT INTO teams (name, source) VALUES ('Kept', 'local')")
        finally:
            await conn.close()

        # running the DDL again is harmless (idempotent)
        mod = migration_module("infra_teams")
        conn = await asyncpg.connect(url)
        try:
            for stmt in mod.UPGRADE:
                await conn.execute(stmt)
            assert await conn.fetchval("SELECT count(*) FROM teams") == 1
        finally:
            await conn.close()

        # down: both tables gone, the rest intact
        await migrate_to(engine, down, timescale_disabled=disabled)
        conn = await asyncpg.connect(url)
        try:
            assert await alembic_version(url) == down
            assert await _tables(conn) == before_tables
            assert await conn.fetchval("SELECT count(*) FROM users") == 1
            assert await conn.fetchval("SELECT count(*) FROM devices") == 1
            # the downgrade DDL is idempotent too
            for stmt in mod.DOWNGRADE:
                await conn.execute(stmt)
        finally:
            await conn.close()

        # up again, to this version's head
        await migrate_to(engine, None, timescale_disabled=disabled)
        conn = await asyncpg.connect(url)
        try:
            assert await alembic_version(url) == migration_head()
            assert {"teams", "team_members"} <= await _tables(conn)
            assert await conn.fetchval("SELECT count(*) FROM teams") == 0
            await _check_schema(conn)
        finally:
            await conn.close()
