"""Programmatic Alembic upgrade."""

from __future__ import annotations

import logging
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from alembic.util.exc import CommandError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from netmon.config import PACKAGE_DIR

log = logging.getLogger("netmon.db.migrate")


def _alembic_config() -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", str(PACKAGE_DIR / "migrations"))
    return cfg


def newer_database_revision(sync_conn, cfg: Config) -> str | None:  # type: ignore[no-untyped-def]
    """[1.4.1] The revision stored in the database when this version's migration scripts do not
    know it, i.e. the database was migrated by a NEWER release (the automatic container rollback
    after a failed deploy starts the previous image on the already migrated database).
    None = the database is at a known revision, or has no version table yet."""
    current = MigrationContext.configure(sync_conn).get_current_revision()
    if current is None:
        return None
    try:
        known = ScriptDirectory.from_config(cfg).get_revision(current)
    except CommandError:
        return current
    return None if known is not None else current


def migration_head() -> str:
    """This version's head revision (from the migration scripts, never hard-coded)."""
    head = ScriptDirectory.from_config(_alembic_config()).get_current_head()
    assert head is not None
    return head


def revision_reaches(rev: str | None, base: str) -> bool:
    """True when `rev` is a revision of this version at or after `base` (`base` is `rev` or
    one of its ancestors). False for None and for a revision this version does not know (a
    database migrated by a newer release)."""
    if rev is None:
        return False
    script = ScriptDirectory.from_config(_alembic_config())
    try:
        if script.get_revision(rev) is None:
            return False
        return any(r.revision == base for r in script.iterate_revisions(rev, "base"))
    except CommandError:
        return False


def current_revision(sync_conn) -> str | None:  # type: ignore[no-untyped-def]
    return MigrationContext.configure(sync_conn).get_current_revision()


class SchemaRevisionMismatch(RuntimeError):
    """The database's recorded revision does not describe its schema (see `lineage_mismatch`)."""


# [infra, 1.8.1 merge] Lineage markers: (migration file slug, table, column or None) — a schema
# object that migration creates and its downgrade removes, so on a database of this chain it
# exists exactly when the recorded revision reaches that migration. The infra line renumbers
# its provisional migrations at every main merge (data-model § [infra-F0] Migration numbering):
# a database stamped by an earlier numbering (e.g. `0038` = the old `0038_infra_sharepoint`,
# which this chain calls `0038_infra_cluster`) would otherwise be "upgraded" past main's
# migrations it never ran, silently. Slugs, not numbers: they survive the next renumbering.
LINEAGE_MARKERS: tuple[tuple[str, str, str | None], ...] = (
    ("config_mask_rev", "config_versions", "mask_rev"),  # 1.8.1
    ("dropped_sources", "ingest_dropped_sources", None),  # 1.8.1
    ("infra_teams", "teams", None),  # first infra migration
    # [ops] 1.9.0 integration: `0042_operations` (was `0031` on the ops line; an ops test build
    # stamped `0031` has no `teams` and has these, so it is refused as another numbering)
    ("operations", "operations", None),
    ("operations", "operation_failures", None),
    ("operations", "operation_results", None),
    ("operations", "discovery_profiles", "configured_by"),  # [ops-sched]
    ("operations", "reports", "configured_by"),  # [ops-sched]
    # [1.10.0] `0043_aws_connections` (was `0013_phase4_aws_connections` on the phase4-0a branch,
    # after 1.4.2's 0012; a phase4-0a test database stamped `0013` has this table and is refused)
    # [1.11 stage I] `0055_cloud_layer` renames the AWS tables in place: a marker table is present
    # under either name ("old|new"; the rename keeps the object, so the lineage is the same)
    ("aws_connections", "aws_connections|cloud_connections", None),
    # [1.10.0] `0044_aws_inventory` (numbers are taken in the order migrations land on `aws`)
    ("aws_inventory", "aws_accounts|cloud_accounts", None),
    # [1.10.0] part 2: `0045_aws_flow_logs` (after 0044_aws_inventory; a database stamped by
    # another numbering of the flow-log migration is refused unchanged)
    ("aws_flow_logs", "aws_flowlog_sources|cloud_traffic_sources", None),
    # [idea-S9] shared credential accounts (a database stamped by another numbering is refused)
    ("credential_accounts", "credential_accounts", None),
    # [1.10.0 search] `0048_aws_flow_records`: the column, not the table (the plain-PostgreSQL
    # bootstrap re-creates the table, so only the column is created by the migration alone)
    ("aws_flow_records", "aws_flowlog_sources|cloud_traffic_sources", "raw_store"),
    # [idea-S5] device templates kept in sync
    ("template_sync", "device_template_sync", None),
    # [1.11 stage A] template links for both schemas
    ("template_links", "discovery_rules", None),
    # [1.11 stage I] the shared cloud layer
    ("cloud_layer", "cloud_devices", None),
)


def _revision_by_slug(script: ScriptDirectory, slug: str) -> str | None:
    for sc in script.walk_revisions():
        name = Path(sc.path).name
        if name.endswith(f"_{slug}.py") and name[:4].isdigit():
            return sc.revision
    return None


def _marker_present(sync_conn, table: str, column: str | None) -> bool:  # type: ignore[no-untyped-def]
    if "|" in table:  # [1.11 stage I] a table renamed by a later migration: either name
        return any(_marker_present(sync_conn, t, column) for t in table.split("|"))
    if column is None:
        sql = "SELECT to_regclass(:t) IS NOT NULL"
        return bool(sync_conn.execute(text(sql), {"t": f"public.{table}"}).scalar())
    sql = (
        "SELECT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = 'public' "
        "AND table_name = :t AND column_name = :c)"
    )
    return bool(sync_conn.execute(text(sql), {"t": table, "c": column}).scalar())


def lineage_mismatch(sync_conn, cfg: Config) -> str | None:  # type: ignore[no-untyped-def]
    """[infra, 1.8.1 merge] None when the database's recorded revision agrees with its schema;
    otherwise why not (the database was migrated by another numbering of the migrations). A
    database without a version table, or at a revision these scripts do not know (a newer
    release: `newer_database_revision`), is not judged here. Read-only."""
    current = current_revision(sync_conn)
    if current is None:
        return None
    script = ScriptDirectory.from_config(cfg)
    try:
        if script.get_revision(current) is None:
            return None
        reached = {r.revision for r in script.iterate_revisions(current, "base")}
    except CommandError:
        return None
    wrong: list[str] = []
    for slug, table, column in LINEAGE_MARKERS:
        rev = _revision_by_slug(script, slug)
        if rev is None:
            continue
        names = table.split("|")
        found = [t for t in names if _marker_present(sync_conn, t, column)]
        present = bool(found)
        if (rev in reached) != present:
            shown = found[0] if found else names[0]  # the name the database has (1.10's if none)
            obj = f"{shown}.{column}" if column else f"table {shown}"
            state = "missing" if rev in reached else "present"
            wrong.append(f"{obj} {state} (migration {rev}_{slug})")
    if not wrong:
        return None
    return (
        f"The database's schema revision {current} is unknown to this version: it is stamped "
        f"{current} but its schema is not this version's {current} ({'; '.join(wrong)}). It was "
        "migrated by another numbering of the migrations (e.g. an infra test build before its "
        "migrations were renumbered). Nothing was changed. Recreate the database (docker compose "
        "down -v, or a new empty database) or restore a dump made by this release line."
    )


def _refuse_mismatch(sync_conn, cfg: Config) -> None:  # type: ignore[no-untyped-def]
    mismatch = lineage_mismatch(sync_conn, cfg)
    if mismatch is not None:
        log.error("%s", mismatch)
        raise SchemaRevisionMismatch(mismatch)


async def check_lineage(engine: AsyncEngine) -> None:
    """[infra, 1.8.1 merge] Raise `SchemaRevisionMismatch` when the database was stamped by
    another numbering of the migrations (`lineage_mismatch`). Read-only (catalog and
    `alembic_version` reads, rolled back): start-up calls it before any step that may write,
    the TimescaleDB extension update included, so a refused database is left exactly as it
    was. Needs no TimescaleDB object, so it can run before the extension update."""
    cfg = _alembic_config()
    async with engine.connect() as conn:
        await conn.run_sync(lambda sc: _refuse_mismatch(sc, cfg))


async def db_revision(engine: AsyncEngine) -> str | None:
    async with engine.connect() as conn:
        return await conn.run_sync(current_revision)


async def run_migrations(
    engine: AsyncEngine,
    *,
    secret_key: str | None = None,
    target: str | None = None,
    data_dir: str | Path | None = None,
    batch_size: int | None = None,
) -> None:
    """Upgrade to this version's head. A database that is ahead of this version is left as it
    is (with a warning) instead of failing with "Can't locate revision": migrations are
    forward-only and additive, so the previous release keeps running on the newer schema after
    a rollback (ops/sync.sh never restores the database automatically).

    [1.4.2] `secret_key` is handed to data migrations that encrypt / decrypt stored secrets
    (0012). `target` (`netmon migrate --to REV`) upgrades or downgrades to that revision.

    [infra, 1.8.1 merge] Raises `SchemaRevisionMismatch` (nothing changed) when the recorded
    revision does not describe the schema (`lineage_mismatch`): start-up fails loudly.

    [1.11] `data_dir` (the user template directory is `<data_dir>/templates`) and `batch_size`
    (the setting `NETMON_MIGRATION_BATCH_SIZE`: rows per backfill batch) are handed to the data
    migrations that need them (0050)."""
    cfg = _alembic_config()

    def _upgrade(sync_conn) -> None:  # type: ignore[no-untyped-def]
        cfg.attributes["connection"] = sync_conn
        cfg.attributes["secret_key"] = secret_key
        cfg.attributes["data_dir"] = str(data_dir) if data_dir is not None else None
        cfg.attributes["batch_size"] = batch_size
        # [infra, 1.8.1 merge] a database stamped by another numbering of the migrations is
        # refused before anything runs (never half-migrated, never started on silently)
        _refuse_mismatch(sync_conn, cfg)
        if target is not None:
            script = ScriptDirectory.from_config(cfg)
            current = current_revision(sync_conn)
            goal = script.get_revision(target)
            if goal is None:
                raise CommandError(f"unknown revision {target!r}")
            ancestors = (
                {r.revision for r in script.iterate_revisions(current, "base")}
                if current
                else set()
            )
            if current and goal.revision in ancestors and goal.revision != current:
                command.downgrade(cfg, goal.revision)
            else:
                command.upgrade(cfg, goal.revision)
            return
        ahead = newer_database_revision(sync_conn, cfg)
        if ahead is not None:
            head = ScriptDirectory.from_config(cfg).get_current_head()
            log.warning(
                "The database is at migration %s, which this version does not know (its head "
                "is %s): it was migrated by a newer release. Starting without migrating; "
                "deploy the newer release again, or restore a pre-deploy dump (ops/restore.sh).",
                ahead,
                head,
            )
            return
        command.upgrade(cfg, "head")

    async with engine.connect() as conn:
        await conn.run_sync(_upgrade)
        await conn.commit()
