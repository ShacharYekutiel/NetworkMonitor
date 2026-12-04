"""Helpers of the infrastructure line's tests ([teams-T], [dash-D1], [infra-F0]).

Our migrations carry provisional numbers that are renumbered when a network release reaches
main (docs/dev/infra-team.md § Migrations): tests never hard-code a revision; they find it by
the migration file's slug (the file name without its number, e.g. `infra_teams` for
`0028_infra_teams.py`).
"""

from __future__ import annotations

import contextlib
import re
import secrets
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import asyncpg
from alembic.script import Script, ScriptDirectory
from sqlalchemy.ext.asyncio import AsyncEngine

from netmon.db import timescale
from netmon.db.engine import make_engine
from netmon.db.migrate import _alembic_config, run_migrations
from tests.conftest import TEST_DATABASE_URL, _plain, db_url_for

_SLUG = re.compile(r"^[0-9]+_(?P<slug>.+)\.py$")


def _script(slug: str) -> Script:
    found = [
        sc
        for sc in ScriptDirectory.from_config(_alembic_config()).walk_revisions()
        if (m := _SLUG.match(Path(sc.path).name)) and m.group("slug") == slug
    ]
    if len(found) != 1:
        raise AssertionError(f"expected one migration with slug {slug!r}, found {len(found)}")
    return found[0]


def revision_of(slug: str) -> str:
    """Revision id of the migration whose file is `<number>_<slug>.py`."""
    return _script(slug).revision


def down_revision_of(slug: str) -> str:
    """`down_revision` of that migration (the revision a downgrade of it lands on)."""
    down = _script(slug).down_revision
    assert isinstance(down, str), down
    return down


def migration_module(slug: str) -> Any:
    """The loaded migration module (its `UPGRADE` / `DOWNGRADE` statement lists)."""
    return _script(slug).module


# ------------------------------------------------------------------ throw-away databases
@contextlib.asynccontextmanager
async def scratch_database(prefix: str) -> AsyncIterator[tuple[AsyncEngine, str]]:
    """A new empty database (dropped on exit): yields (async engine, plain asyncpg URL).
    Migrate it with `migrate_to(engine, rev, timescale_disabled)`."""
    assert TEST_DATABASE_URL
    name = f"netmon_test_{prefix}_{secrets.token_hex(3)}"
    admin = await asyncpg.connect(_plain(TEST_DATABASE_URL))
    await admin.execute(f'CREATE DATABASE "{name}"')
    url = db_url_for(name)
    engine = make_engine(url.replace("postgresql://", "postgresql+asyncpg://"))
    try:
        yield engine, _plain(url)
    finally:
        await engine.dispose()
        await admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        await admin.close()


async def migrate_to(engine: AsyncEngine, target: str | None, *, timescale_disabled: bool) -> None:
    """Upgrade (or downgrade) to `target` (None = head); bootstraps the measurements storage in
    the suite's DB mode the first time (as `Runtime.start` does)."""
    await run_migrations(engine, target=target)
    await timescale.bootstrap(engine, 90, disabled=timescale_disabled)


async def alembic_version(url: str) -> str | None:
    conn = await asyncpg.connect(url)
    try:
        return await conn.fetchval("SELECT version_num FROM alembic_version")
    finally:
        await conn.close()
