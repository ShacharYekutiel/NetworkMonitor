"""[infra, 1.8.1 merge] A database stamped by an earlier numbering of the migrations is refused,
never half-migrated (netmon.db.migrate.lineage_mismatch, docs/dev/infra-team.md § Migrations).

The infra line's provisional migrations were 0028_infra_teams … 0038_infra_sharepoint before the
1.8.1 merge and are 0031 … 0041 after it. A database built by the old numbering carries revision
ids this chain also has (`0038` is now `0038_infra_cluster`): Alembic alone would run 0039–0041
again (idempotent: no error) and stamp the head, and main's 0028–0030 would never run. The old
databases are rebuilt here from this chain: the same revision id, the old schema's markers.
"""

from __future__ import annotations

import contextlib
import os
from pathlib import Path

import asyncpg
import pytest

from netmon.db.migrate import SchemaRevisionMismatch, migration_head, run_migrations
from tests.conftest import requires_db
from tests.infra_helpers import (
    alembic_version,
    down_revision_of,
    migration_module,
    revision_of,
    scratch_database,
)

pytestmark = requires_db

TIMESCALE_OFF = os.environ.get("NETMON_DISABLE_TIMESCALE", "").lower() in ("1", "true", "yes")


async def _extension_version(url: str) -> str | None:
    conn = await asyncpg.connect(url)
    try:
        return await conn.fetchval(
            "SELECT extversion FROM pg_extension WHERE extname = 'timescaledb'"
        )
    finally:
        await conn.close()


async def _shape(url: str) -> tuple[str | None, int, int]:
    conn = await asyncpg.connect(url)
    try:
        rev = await conn.fetchval("SELECT version_num FROM alembic_version")
        tables = await conn.fetchval(
            "SELECT count(*) FROM information_schema.tables WHERE table_schema = 'public'"
        )
        cols = await conn.fetchval(
            "SELECT count(*) FROM information_schema.columns WHERE table_schema = 'public'"
        )
        return rev, int(tables), int(cols)
    finally:
        await conn.close()


async def _sql(url: str, *stmts: str) -> None:
    conn = await asyncpg.connect(url)
    try:
        for s in stmts:
            await conn.execute(s)
    finally:
        await conn.close()


async def test_old_infra_head_is_refused_and_left_unchanged() -> None:
    """The owner's test DB: old head `0038` (= old 0038_infra_sharepoint), every infra table,
    none of 1.8.1's schema. Start-up migration raises with the revision and "recreate", and
    changes nothing (revision, tables, columns)."""
    # the old head's id; this chain gives it to infra_cluster (`0038` at the 1.8.1 merge)
    old_head = revision_of("infra_cluster")
    async with scratch_database("lineage_old38") as (engine, url):
        await run_migrations(engine)  # every infra table, then the old numbering's shape:
        await _sql(
            url,
            "ALTER TABLE config_versions DROP COLUMN mask_rev",  # no 1.8.1 0029
            "DROP TABLE ingest_dropped_sources",  # no 1.8.1 0030
            f"UPDATE alembic_version SET version_num = '{old_head}'",
        )
        before = await _shape(url)
        with pytest.raises(SchemaRevisionMismatch) as err:
            await run_migrations(engine)
        msg = str(err.value)
        assert f"schema revision {old_head} is unknown" in msg and "Recreate the database" in msg
        assert "ingest_dropped_sources missing" in msg and "\n" not in msg  # the CLI's one line
        assert await _shape(url) == before  # never half-migrated
        with pytest.raises(SchemaRevisionMismatch):  # `netmon migrate --to` too
            await run_migrations(engine, target=migration_head())
        assert await _shape(url) == before


async def test_old_infra_first_revision_is_refused() -> None:
    """Old `0028` (= old 0028_infra_teams on top of 1.8.0): this chain's 0028 is 1.8.1's
    security migration; `teams` exists although 0031_infra_teams was never reached."""
    async with scratch_database("lineage_old28") as (engine, url):
        await run_migrations(engine, target="0028")
        await _sql(url, "CREATE TABLE teams (id integer PRIMARY KEY)")
        before = await _shape(url)
        with pytest.raises(SchemaRevisionMismatch, match="table teams present"):
            await run_migrations(engine)
        assert await _shape(url) == before


async def test_old_ops_revision_is_refused_and_left_unchanged() -> None:
    """[ops] 1.9.0 integration: an ops test build stamped `0031` (the ops line's provisional
    `0031_operations` on 1.8.1's `0030`) has the operations tables and no `teams`. This chain's
    `0031` is `infra_teams` and `operations` is after the infra head: refused, unchanged."""
    ops = migration_module("operations")
    assert ops.down_revision == revision_of("infra_sharepoint")  # after the infra head
    old_ops = revision_of("infra_teams")  # the id the ops line gave `operations`
    async with scratch_database("lineage_old_ops31") as (engine, url):
        await run_migrations(engine, target=down_revision_of("infra_teams"))  # 1.8.1's head
        await _sql(url, *ops.UPGRADE, *ops.SCHEDULED_UPGRADE)  # what the ops line's 0031 did
        await _sql(url, f"UPDATE alembic_version SET version_num = '{old_ops}'")
        before = await _shape(url)
        with pytest.raises(SchemaRevisionMismatch) as err:
            await run_migrations(engine)
        msg = str(err.value)
        assert "table teams missing" in msg and "table operations present" in msg
        assert "discovery_profiles.configured_by present" in msg
        assert await _shape(url) == before


async def test_phase4_0a_aws_revision_is_refused_and_left_unchanged() -> None:
    """[1.10.0] A phase4-0a test build stamped `0013` (its `0013_phase4_aws_connections` on
    1.4.2's `0012`) has `aws_connections`; this chain's `0013` is `premium` and the AWS
    connections are `0043_aws_connections` after the 1.9.0 head: refused, unchanged."""
    aws = migration_module("aws_connections")
    assert aws.down_revision == revision_of("operations")  # after the 1.9.0 head
    assert revision_of("v142") == "0012" and revision_of("premium") == "0013"
    async with scratch_database("lineage_p4_0a") as (engine, url):
        await run_migrations(engine, target="0012")  # 1.4.2's head (same id on both lines)
        await _sql(url, *aws.UPGRADE)  # what phase4-0a's 0013 created
        await _sql(url, "UPDATE alembic_version SET version_num = '0013'")
        before = await _shape(url)
        with pytest.raises(SchemaRevisionMismatch) as err:
            await run_migrations(engine)
        msg = str(err.value)
        assert "schema revision 0013 is unknown" in msg
        assert "table aws_connections present (migration 0043_aws_connections)" in msg
        assert await _shape(url) == before


async def test_databases_of_this_chain_pass() -> None:
    """Fresh, at main's head, at the head, and after a downgrade to main's head: no refusal."""
    main_head = down_revision_of("infra_teams")  # main's head under the infra chain
    async with scratch_database("lineage_ok") as (engine, url):
        await run_migrations(engine, target=main_head)
        await run_migrations(engine)
        assert await alembic_version(url) == migration_head()
        await run_migrations(engine, target=main_head)
        assert await alembic_version(url) == main_head
        await run_migrations(engine)
        assert await alembic_version(url) == migration_head()


async def test_startup_refuses_before_the_extension_update(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`Runtime.start` refuses an old-numbering database before anything touches it: the
    TimescaleDB extension update (`ALTER EXTENSION timescaledb UPDATE` when the server has a
    newer one) is not even attempted, and the extension version is unchanged."""
    from netmon.db import timescale
    from netmon.runtime import Runtime
    from tests.conftest import ingest_ports, make_settings

    async with scratch_database("lineage_start") as (engine, url):
        await run_migrations(engine)
        await timescale.bootstrap(engine, 90, disabled=TIMESCALE_OFF)
        await _sql(
            url,
            "ALTER TABLE config_versions DROP COLUMN mask_rev",
            "DROP TABLE ingest_dropped_sources",
            f"UPDATE alembic_version SET version_num = '{revision_of('infra_cluster')}'",
        )
        before = (await _shape(url), await _extension_version(url))
        calls: list[object] = []
        real = timescale.update_extension

        async def recording(*a: object, **k: object) -> str | None:
            calls.append((a, k))
            return await real(*a, **k)  # type: ignore[arg-type]

        monkeypatch.setattr(timescale, "update_extension", recording)
        settings = make_settings(
            url,
            tmp_path,
            NETMON_DISABLE_TIMESCALE="1" if TIMESCALE_OFF else "false",
            **ingest_ports(),
        )
        runtime = Runtime(settings)
        try:
            with pytest.raises(SchemaRevisionMismatch, match="Recreate the database"):
                await runtime.start(run_poller=False, maintenance=False)
        finally:
            with contextlib.suppress(Exception):
                await runtime.stop()
        assert calls == []  # the extension update was never attempted
        assert (await _shape(url), await _extension_version(url)) == before
