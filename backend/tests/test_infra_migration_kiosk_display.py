"""[dash-D1] Migration `infra_kiosk_display` (provisional 0031; owner decision 2026-12-03):
up / down / up in the suite's DB mode, the columns' defaults and CHECKs, an upgrade that
changes no existing value, idempotent DDL in both directions.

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

NEW = {"display", "viewport_w", "viewport_h"}


async def _columns(conn: asyncpg.Connection) -> set[str]:
    rows = await conn.fetch(
        "SELECT column_name FROM information_schema.columns WHERE table_name = 'kiosk_screens'"
    )
    return {r["column_name"] for r in rows}


async def _screen(conn: asyncpg.Connection, name: str) -> int:
    return int(
        await conn.fetchval(
            "INSERT INTO kiosk_screens (name, token_hash, token_prefix, allowed_sources, widgets, "
            "language) VALUES ($1, $2, 'nmk_abcdefgh', ARRAY['10.0.0.0/8'], ARRAY['summary'], "
            "'en') RETURNING id",
            name,
            name.ljust(64, "0")[:64],
        )
    )


async def _snapshot(conn: asyncpg.Connection) -> list[dict[str, Any]]:
    rows = await conn.fetch("SELECT * FROM kiosk_screens ORDER BY id")
    return [{k: v for k, v in dict(r).items() if k not in NEW} for r in rows]


async def test_up_down_up(rt: Any) -> None:
    off = bool(rt.settings.netmon_disable_timescale)
    rev = revision_of("infra_kiosk_display")
    prev = down_revision_of("infra_kiosk_display")
    assert prev == revision_of("infra_foundations")  # the chain F0 -> this
    async with scratch_database("kdisp") as (engine, url):
        await migrate_to(engine, prev, timescale_disabled=off)
        conn = await asyncpg.connect(url)
        try:
            sid = await _screen(conn, "wall")
            before = await _snapshot(conn)
            assert not NEW & await _columns(conn)
        finally:
            await conn.close()

        await migrate_to(engine, rev, timescale_disabled=off)
        assert await alembic_version(url) == rev
        conn = await asyncpg.connect(url)
        try:
            assert NEW <= await _columns(conn)
            assert await _snapshot(conn) == before  # nothing else changed
            row = await conn.fetchrow("SELECT * FROM kiosk_screens WHERE id = $1", sid)
            assert row["display"] == "fit"
            assert row["viewport_w"] is None and row["viewport_h"] is None
            await conn.execute(
                "UPDATE kiosk_screens SET display = 'scroll', viewport_w = 1920, "
                "viewport_h = 1080 WHERE id = $1",
                sid,
            )
            for bad in (
                "UPDATE kiosk_screens SET display = 'zoom'",
                "UPDATE kiosk_screens SET viewport_w = NULL",  # both or neither
                "UPDATE kiosk_screens SET viewport_w = 50",
                "UPDATE kiosk_screens SET viewport_h = 30000",
            ):
                with pytest.raises(asyncpg.CheckViolationError):
                    await conn.execute(bad)
            for stmt in migration_module("infra_kiosk_display").UPGRADE:  # idempotent up
                await conn.execute(stmt)
            assert (await conn.fetchrow("SELECT display FROM kiosk_screens"))["display"] == "scroll"
        finally:
            await conn.close()

        await migrate_to(engine, prev, timescale_disabled=off)
        assert await alembic_version(url) == prev
        conn = await asyncpg.connect(url)
        try:
            assert not NEW & await _columns(conn)
            assert await _snapshot(conn) == before
            for stmt in migration_module("infra_kiosk_display").DOWNGRADE:  # idempotent down
                await conn.execute(stmt)
        finally:
            await conn.close()

        await migrate_to(engine, rev, timescale_disabled=off)  # up again
        assert await alembic_version(url) == rev
        conn = await asyncpg.connect(url)
        try:
            assert NEW <= await _columns(conn)
            assert (await conn.fetchrow("SELECT display FROM kiosk_screens"))["display"] == "fit"
        finally:
            await conn.close()
