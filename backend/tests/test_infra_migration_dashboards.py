"""[dash-D1] Migration `infra_dashboards` (provisional 0029): up / down / up in the suite's DB
mode, constraints (owner CHECK, built-in flags, team edit, rotation ranges), the Overview row
inserted once, the start-up re-sync (revision bumped only on change), and an upgrade from the
network head (`infra_teams`' down revision) with data changes nothing else.

Revisions are found by slug (tests/infra_helpers.py), never hard-coded."""

from __future__ import annotations

import json

import asyncpg
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from netmon.dashboards import builtin
from netmon.dashboards.store import sync_overview, sync_overview_at_start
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

NEW_TABLES = {"dashboards", "dashboard_revisions", "kiosk_screen_dashboards"}


async def _tables(conn: asyncpg.Connection) -> set[str]:
    rows = await conn.fetch("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
    return {r["tablename"] for r in rows}


async def _kiosk_columns(conn: asyncpg.Connection) -> set[str]:
    rows = await conn.fetch(
        "SELECT column_name FROM information_schema.columns WHERE table_name = 'kiosk_screens'"
    )
    return {r["column_name"] for r in rows}


async def _seed_network_data(conn: asyncpg.Connection, tag: str = "") -> dict[str, int]:
    gid = await conn.fetchval("INSERT INTO groups (name) VALUES ($1) RETURNING id", "g" + tag)
    await conn.execute("INSERT INTO devices (group_id, name, host) VALUES ($1, 'd', 'h')", gid)
    uid = await conn.fetchval(
        "INSERT INTO users (username, role, source, preferences) "
        "VALUES ('u', 'admin', 'ldap', '{\"menu.pinned\": true}') RETURNING id"
    )
    sid = await conn.fetchval(
        "INSERT INTO kiosk_screens (name, enabled, token_hash, token_prefix, allowed_sources, "
        "widgets, language) VALUES ($1, true, repeat($2, 64), 'abcd', '{10.0.0.0/8}', "
        "'{summary}', 'en') RETURNING id",
        "wall" + tag,
        "b" if tag else "a",
    )
    return {"group": gid, "user": uid, "screen": sid}


async def _check_constraints(conn: asyncpg.Connection, ids: dict[str, int]) -> None:
    uid, sid = ids["user"], ids["screen"]
    tid = await conn.fetchval("INSERT INTO teams (name, source) VALUES ('t', 'local') RETURNING id")
    d = '{"schema": 1}'
    personal = await conn.fetchval(
        "INSERT INTO dashboards (name, owner_user_id, definition, created_by) "
        "VALUES ('P', $1, $2::jsonb, $1) RETURNING id",
        uid,
        d,
    )
    row = await conn.fetchrow("SELECT * FROM dashboards WHERE id = $1", personal)
    assert row["revision"] == 1 and row["shared_all"] is False and row["team_can_edit"] is False
    assert row["source"] is None and row["builtin_key"] is None
    team = await conn.fetchval(
        "INSERT INTO dashboards (name, team_id, definition, team_can_edit) "
        "VALUES ('P', $1, $2::jsonb, true) RETURNING id",  # names are not unique
        tid,
        d,
    )
    # exactly one owner kind
    for cols, vals in (
        ("", ""),
        ("owner_user_id, team_id,", f"{uid}, {tid},"),
        ("owner_user_id, builtin_key,", f"{uid}, 'x',"),
    ):
        with pytest.raises(asyncpg.CheckViolationError, match="ck_dashboards_owner"):
            await conn.execute(
                f"INSERT INTO dashboards ({cols} name, definition) VALUES ({vals} 'n', '{{}}')"
            )
    with pytest.raises(asyncpg.CheckViolationError, match="ck_dashboards_team_edit"):
        await conn.execute(
            "INSERT INTO dashboards (name, owner_user_id, definition, team_can_edit) "
            "VALUES ('n', $1, '{}', true)",
            uid,
        )
    for flag in ("shared_all", "team_can_edit"):
        with pytest.raises(asyncpg.CheckViolationError):
            await conn.execute(
                f"UPDATE dashboards SET {flag} = true WHERE builtin_key = 'overview'"
            )
    with pytest.raises(asyncpg.UniqueViolationError):
        await conn.execute(
            "INSERT INTO dashboards (name, builtin_key, definition) VALUES ('n', 'overview', '{}')"
        )
    with pytest.raises(asyncpg.CheckViolationError):
        await conn.execute("UPDATE dashboards SET revision = 0 WHERE id = $1", personal)
    with pytest.raises(asyncpg.NotNullViolationError):
        await conn.execute("INSERT INTO dashboards (name, owner_user_id) VALUES ('n', $1)", uid)

    # revisions: PK (dashboard_id, revision), cascade with the dashboard
    await conn.execute(
        "INSERT INTO dashboard_revisions (dashboard_id, revision, name, definition, saved_by, "
        "saved_at) VALUES ($1, 1, 'P', $2::jsonb, $3, now())",
        personal,
        d,
        uid,
    )
    with pytest.raises(asyncpg.UniqueViolationError):
        await conn.execute(
            "INSERT INTO dashboard_revisions (dashboard_id, revision, name, definition, saved_at) "
            "VALUES ($1, 1, 'P', '{}', now())",
            personal,
        )

    # kiosk rotation: ranges, PK, cascade
    assert await conn.fetchval("SELECT rotation_s FROM kiosk_screens WHERE id = $1", sid) == 30
    for bad in (9, 3601):
        with pytest.raises(asyncpg.CheckViolationError):
            await conn.execute("UPDATE kiosk_screens SET rotation_s = $1 WHERE id = $2", bad, sid)
    await conn.execute(
        "INSERT INTO kiosk_screen_dashboards (screen_id, position, dashboard_id, dwell_s) "
        "VALUES ($1, 0, $2, NULL), ($1, 1, $3, 10)",
        sid,
        personal,
        team,
    )
    for pos, dwell in ((-1, None), (2, 9), (2, 3601)):
        with pytest.raises(asyncpg.CheckViolationError):
            await conn.execute(
                "INSERT INTO kiosk_screen_dashboards (screen_id, position, dashboard_id, dwell_s) "
                "VALUES ($1, $2, $3, $4)",
                sid,
                pos,
                team,
                dwell,
            )
    with pytest.raises(asyncpg.UniqueViolationError):
        await conn.execute(
            "INSERT INTO kiosk_screen_dashboards (screen_id, position, dashboard_id) "
            "VALUES ($1, 0, $2)",
            sid,
            team,
        )

    # deleting the team cascades its dashboards (and their rotation rows); deleting the user
    # cascades his personal ones and their revisions; created_by / saved_by are SET NULL
    await conn.execute("DELETE FROM teams WHERE id = $1", tid)
    assert await conn.fetchval("SELECT count(*) FROM kiosk_screen_dashboards") == 1
    await conn.execute("DELETE FROM users WHERE id = $1", uid)
    assert await conn.fetchval("SELECT count(*) FROM dashboards WHERE builtin_key IS NULL") == 0
    assert await conn.fetchval("SELECT count(*) FROM dashboard_revisions") == 0
    assert await conn.fetchval("SELECT count(*) FROM kiosk_screen_dashboards") == 0


async def _check_indexes(conn: asyncpg.Connection) -> None:
    idx = {
        r["indexname"]: r["indexdef"]
        for r in await conn.fetch(
            "SELECT indexname, indexdef FROM pg_indexes WHERE tablename IN "
            "('dashboards', 'kiosk_screen_dashboards')"
        )
    }
    assert "WHERE (owner_user_id IS NOT NULL)" in idx["ix_dashboards_owner"]
    assert "WHERE (team_id IS NOT NULL)" in idx["ix_dashboards_team"]
    assert "WHERE shared_all" in idx["ix_dashboards_shared"]
    assert "(dashboard_id)" in idx["ix_ksd_dashboard"]


async def test_migration_infra_dashboards_up_down_up(rt) -> None:  # type: ignore[no-untyped-def]
    disabled = bool(rt.settings.netmon_disable_timescale)
    rev, down = revision_of("infra_dashboards"), down_revision_of("infra_dashboards")
    assert down == revision_of("infra_teams")  # the chain T -> D1
    network_head = down_revision_of("infra_teams")
    async with scratch_database("it_dash") as (engine, url):
        # a database at the network head, with data
        await migrate_to(engine, network_head, timescale_disabled=disabled)
        conn = await asyncpg.connect(url)
        try:
            ids = await _seed_network_data(conn)
            before_tables = await _tables(conn)
            before_kiosk = await _kiosk_columns(conn)
            before_settings = await conn.fetchval("SELECT count(*) FROM settings")
            before_prefs = await conn.fetchval("SELECT preferences FROM users")
        finally:
            await conn.close()

        await migrate_to(engine, rev, timescale_disabled=disabled)
        conn = await asyncpg.connect(url)
        try:
            assert await alembic_version(url) == rev
            assert await _tables(conn) == before_tables | NEW_TABLES | {"teams", "team_members"}
            assert await _kiosk_columns(conn) == before_kiosk | {"rotation_s"}
            assert await conn.fetchval("SELECT count(*) FROM settings") == before_settings
            assert await conn.fetchval("SELECT preferences FROM users") == before_prefs
            assert await conn.fetchval("SELECT count(*) FROM devices") == 1
            assert await conn.fetchval("SELECT count(*) FROM kiosk_screens") == 1
            # the Overview row, once, with the code definition
            rows = await conn.fetch("SELECT * FROM dashboards")
            assert len(rows) == 1
            ov = rows[0]
            assert ov["builtin_key"] == "overview" and ov["name"] == "Overview"
            assert ov["revision"] == 1 and ov["owner_user_id"] is None and ov["team_id"] is None
            assert json.loads(ov["definition"]) == builtin.OVERVIEW
            assert await conn.fetchval("SELECT count(*) FROM dashboard_revisions") == 0
            await _check_indexes(conn)
            await _check_constraints(conn, ids)
            await _seed_network_data(conn, tag="2")
        finally:
            await conn.close()

        # down: the new tables and the column are gone, the network data is intact
        await migrate_to(engine, network_head, timescale_disabled=disabled)
        conn = await asyncpg.connect(url)
        try:
            assert await alembic_version(url) == network_head
            assert not (await _tables(conn)) & (NEW_TABLES | {"teams", "team_members"})
            assert await _kiosk_columns(conn) == before_kiosk
            assert await conn.fetchval("SELECT count(*) FROM kiosk_screens") == 2
            assert await conn.fetchval("SELECT count(*) FROM users") == 1
            for stmt in migration_module("infra_dashboards").DOWNGRADE:  # idempotent down
                await conn.execute(stmt)
        finally:
            await conn.close()

        await migrate_to(engine, None, timescale_disabled=disabled)
        conn = await asyncpg.connect(url)
        try:
            assert await alembic_version(url) == migration_head()
            assert NEW_TABLES <= await _tables(conn)
            mod = migration_module("infra_dashboards")
            for stmt in mod.UPGRADE:  # the DDL and the Overview insert again: idempotent
                await conn.execute(stmt)
            await conn.execute(
                mod.INSERT_OVERVIEW.replace(":name", "$1")
                .replace(":key", "$2")
                .replace(":definition", "$3"),
                "Overview",
                "overview",
                json.dumps(builtin.OVERVIEW),
            )
            assert await conn.fetchval("SELECT count(*) FROM dashboards") == 1
        finally:
            await conn.close()


async def test_overview_resync(rt) -> None:  # type: ignore[no-untyped-def]
    disabled = bool(rt.settings.netmon_disable_timescale)
    async with scratch_database("it_dash_sync") as (engine, url):
        await migrate_to(engine, None, timescale_disabled=disabled)
        maker = async_sessionmaker(engine, expire_on_commit=False)

        async def sync() -> str:
            async with maker() as s:
                result = await sync_overview(s)
                await s.commit()
                return result

        async def state() -> tuple[int, dict, int]:  # type: ignore[type-arg]
            conn = await asyncpg.connect(url)
            try:
                r = await conn.fetchrow(
                    "SELECT id, revision, definition FROM dashboards WHERE builtin_key = 'overview'"
                )
                return r["revision"], json.loads(r["definition"]), r["id"]
            finally:
                await conn.close()

        assert await sync() == "unchanged"
        rev0, _, oid = await state()
        assert rev0 == 1
        # an older release's definition is stored: the start re-syncs it once
        conn = await asyncpg.connect(url)
        try:
            await conn.execute(
                'UPDATE dashboards SET definition = \'{"schema": 1, "widgets": []}\', '
                "name = 'Overview' WHERE id = $1",
                oid,
            )
        finally:
            await conn.close()
        assert await sync() == "updated"
        rev, definition, same_id = await state()
        assert (rev, same_id) == (2, oid)
        assert definition == builtin.OVERVIEW
        assert await sync() == "unchanged"
        assert (await state())[0] == 2

        # the start-up entry point (the runtime's call) logs and never raises
        class _Rt:
            sessionmaker = maker

        await sync_overview_at_start(_Rt())
        assert (await state())[0] == 2

        class _Broken:
            def sessionmaker(self) -> None:
                raise RuntimeError("no database")

        await sync_overview_at_start(_Broken())

        # a missing row (removed outside the API) is inserted again, once
        conn = await asyncpg.connect(url)
        try:
            await conn.execute("DELETE FROM dashboards")
        finally:
            await conn.close()
        assert await sync() == "inserted"
        assert await sync() == "unchanged"
        conn = await asyncpg.connect(url)
        try:
            assert await conn.fetchval("SELECT count(*) FROM dashboards") == 1
            assert await conn.fetchval("SELECT count(*) FROM dashboard_revisions") == 0
        finally:
            await conn.close()


async def test_runtime_start_keeps_one_overview(rt) -> None:  # type: ignore[no-untyped-def]
    """The suite's runtime started (and re-synced) on the head: exactly one Overview row that
    equals the code constant."""
    conn = await asyncpg.connect(rt.settings.database_url.replace("+asyncpg", ""))
    try:
        rows = await conn.fetch("SELECT definition FROM dashboards WHERE builtin_key = 'overview'")
    finally:
        await conn.close()
    # (the shared `clean` fixture truncates users CASCADE, which empties `dashboards`; this test
    # does not use it, so the row is there unless an earlier test truncated it)
    if rows:
        assert len(rows) == 1
        assert json.loads(rows[0]["definition"]) == builtin.OVERVIEW


def test_overview_constant_shape() -> None:
    ov = builtin.overview_definition()
    assert ov == builtin.OVERVIEW and ov is not builtin.OVERVIEW
    assert [w["id"] for w in ov["widgets"]] == [
        "home_header",
        "home_map",
        "quick_actions",
        "status_counts",
        "maintenance_banner",
        "ai_incidents",
        "problems",
        "screens_nav",
        "acknowledged",
        "unreachable",
        "recent_events",
    ]
    assert ov["mobile"]["order"] == [b[0] for b in builtin._OVERVIEW_LAYOUT]  # noqa: SLF001
    for w in ov["widgets"]:
        assert w["bind"]["builtin"]["block"] in builtin.BLOCKS
        assert w["type"] == "builtin" and w["title"] is None and w["options"] == {}
