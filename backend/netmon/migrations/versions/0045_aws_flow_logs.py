"""[1.10.0] Phase 4 part 2 — VPC Flow Logs (architecture § 15.2, data-model § "[1.10.0] Phase 4,
part 2: VPC Flow Logs").

Provisional number: the design names this `0045_aws_flow_logs` after the infrastructure line's
`0044_aws_inventory`. That migration is not on this branch yet, so `down_revision` is "0043" here
and is set at landing (tests find this migration by `PLACEHOLDER = "P4-FL"`, never by number).

upgrade (plain SQL, idempotent; every new table is a plain table in both database modes):
1. `aws_flowlog_sources`, `aws_flowlog_objects`, `aws_flowlog_cwl_tail`, `aws_flow_interfaces`,
   `aws_flow_addresses` with their indexes;
2. `flow_exporters`: `kind` (existing rows: `device` from the default), `ext_key`, `cloud_key`,
   `action`, `account_id`, `region`, `vpc_id`, `source_id`; `address` nullable, its uniqueness
   moved from the constraint to a partial unique index on device exporters; the protocols check
   re-created with `vpc_flow_log`.
No settings row is written (defaults come from code; the feature is OFF).

downgrade: refused while sources or cloud exporters exist unless NETMON_FORCE_DOWNGRADE=1; then
the cloud exporters' 1-minute rows (and fallback hourly rows) and the exporters are deleted, the
columns / constraints / indexes dropped, `address NOT NULL` + `flow_exporters_address_key`
restored, the five tables dropped.

Revision ID: 0045
Revises: 0043 (provisional; 0044_aws_inventory at landing)
Create Date: 2026-12-09
"""

import os

import sqlalchemy as sa
from alembic import op

revision = "0045"
# down_revision set at landing: the next free number after 0044_aws_inventory
down_revision = "0043"
branch_labels = None
depends_on = None

PLACEHOLDER = "P4-FL"

OLD_PROTOCOLS = "'netflow5','netflow9','ipfix','sflow5'"
NEW_PROTOCOLS = OLD_PROTOCOLS + ",'vpc_flow_log'"
TABLES = (
    "aws_flow_addresses",
    "aws_flow_interfaces",
    "aws_flowlog_cwl_tail",
    "aws_flowlog_objects",
    "aws_flowlog_sources",
)
MINUTE_TABLES = ("flow_if_1m", "flow_app_1m", "flow_host_1m", "flow_conv_1m")
HOURLY_TABLES = ("flow_if_1h", "flow_app_1h", "flow_host_1h")

CREATE = [
    """
    CREATE TABLE IF NOT EXISTS aws_flowlog_sources (
        id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        name varchar(128) NOT NULL CONSTRAINT aws_flowlog_sources_name_key UNIQUE,
        enabled boolean NOT NULL DEFAULT false,
        destination text NOT NULL CONSTRAINT aws_flowlog_sources_destination_value_check
            CHECK (destination IN ('s3', 'cwl')),
        connection_id integer NULL REFERENCES aws_connections(id) ON DELETE RESTRICT,
        access jsonb NOT NULL
            DEFAULT '{"mode": "direct", "role_arn": null, "external_id": null}'::jsonb,
        region varchar(32) NOT NULL,
        bucket varchar(63) NULL,
        bucket_owner char(12) NULL,
        prefix varchar(512) NOT NULL DEFAULT '',
        layout text NOT NULL DEFAULT 'auto' CONSTRAINT aws_flowlog_sources_layout_check
            CHECK (layout IN ('auto', 'plain', 'hive')),
        hourly boolean NULL,
        log_accounts text[] NOT NULL DEFAULT '{}',
        log_regions text[] NOT NULL DEFAULT '{}',
        flow_log_ids text[] NOT NULL DEFAULT '{}',
        log_group varchar(512) NULL,
        stream_prefix varchar(512) NULL,
        fields text[] NULL,
        kms_key_arn varchar(2048) NULL,
        lookback_h integer NOT NULL DEFAULT 6
            CONSTRAINT aws_flowlog_sources_lookback_h_check CHECK (lookback_h BETWEEN 1 AND 168),
        max_records_per_poll integer NOT NULL DEFAULT 2000000
            CONSTRAINT aws_flowlog_sources_max_records_check
            CHECK (max_records_per_poll BETWEEN 10000 AND 100000000),
        cwl_overlap_s integer NOT NULL DEFAULT 1200
            CONSTRAINT aws_flowlog_sources_overlap_check
            CHECK (cwl_overlap_s BETWEEN 120 AND 21600),
        cwl_safety_s integer NOT NULL DEFAULT 60
            CONSTRAINT aws_flowlog_sources_safety_check CHECK (cwl_safety_s BETWEEN 10 AND 600),
        cwl_tail_s integer NOT NULL DEFAULT 300
            CONSTRAINT aws_flowlog_sources_tail_check CHECK (cwl_tail_s BETWEEN 10 AND 3600),
        cwl_slice_s integer NOT NULL DEFAULT 300
            CONSTRAINT aws_flowlog_sources_slice_check CHECK (cwl_slice_s BETWEEN 10 AND 3600),
        detected jsonb NOT NULL DEFAULT '{}'::jsonb,
        cursor jsonb NOT NULL DEFAULT '{}'::jsonb,
        stats jsonb NOT NULL DEFAULT '{}'::jsonb,
        health text NOT NULL DEFAULT 'disabled' CONSTRAINT aws_flowlog_sources_health_check
            CHECK (health IN ('ok', 'warning', 'error', 'disabled')),
        health_reasons text[] NOT NULL DEFAULT '{}',
        dirty_hours timestamptz[] NOT NULL DEFAULT '{}',
        last_test jsonb NULL,
        created_at timestamptz NOT NULL DEFAULT now(),
        updated_at timestamptz NOT NULL DEFAULT now(),
        CONSTRAINT aws_flowlog_sources_tail_safety_check CHECK (cwl_tail_s >= cwl_safety_s),
        CONSTRAINT aws_flowlog_sources_destination_check CHECK (
            (destination = 's3' AND bucket IS NOT NULL AND bucket_owner IS NOT NULL
             AND log_group IS NULL)
            OR (destination = 'cwl' AND log_group IS NOT NULL AND bucket IS NULL))
    )""",
    "CREATE INDEX IF NOT EXISTS ix_aws_flowlog_sources_connection_id "
    "ON aws_flowlog_sources (connection_id)",
    """
    CREATE TABLE IF NOT EXISTS aws_flowlog_objects (
        source_id integer NOT NULL REFERENCES aws_flowlog_sources(id) ON DELETE CASCADE,
        key varchar(1024) NOT NULL,
        etag varchar(80) NOT NULL,
        size bigint NOT NULL,
        key_time timestamptz NOT NULL,
        state text NOT NULL CONSTRAINT aws_flowlog_objects_state_check
            CHECK (state IN ('done', 'failed', 'skipped')),
        reason text NULL CONSTRAINT aws_flowlog_objects_reason_check
            CHECK (reason IN ('too_old', 'unsupported_format', 'too_large', 'format_unusable',
                              'read_error', 'gzip_error', 'aws_error')),
        records integer NOT NULL DEFAULT 0,
        attempts smallint NOT NULL DEFAULT 0,
        retry_at timestamptz NULL,
        processed_at timestamptz NOT NULL,
        PRIMARY KEY (source_id, key)
    )""",
    "CREATE INDEX IF NOT EXISTS ix_aws_flowlog_objects_time "
    "ON aws_flowlog_objects (source_id, key_time)",
    "CREATE INDEX IF NOT EXISTS ix_aws_flowlog_objects_failed "
    "ON aws_flowlog_objects (source_id, retry_at) WHERE state = 'failed'",
    """
    CREATE TABLE IF NOT EXISTS aws_flowlog_cwl_tail (
        source_id integer NOT NULL REFERENCES aws_flowlog_sources(id) ON DELETE CASCADE,
        event_hash bigint NOT NULL,
        ingestion_ms bigint NOT NULL,
        PRIMARY KEY (source_id, event_hash)
    )""",
    "CREATE INDEX IF NOT EXISTS ix_aws_flowlog_cwl_tail_ingestion "
    "ON aws_flowlog_cwl_tail (source_id, ingestion_ms)",
    """
    CREATE TABLE IF NOT EXISTS aws_flow_interfaces (
        cloud_key varchar(128) NOT NULL,
        eni_id varchar(32) NOT NULL,
        if_index integer NOT NULL CONSTRAINT aws_flow_interfaces_if_index_check
            CHECK (if_index >= 1),
        vpc_id varchar(32) NULL,
        subnet_id varchar(32) NULL,
        instance_id varchar(32) NULL,
        account_id char(12) NULL,
        region varchar(32) NULL,
        resolved_by text NULL CONSTRAINT aws_flow_interfaces_resolved_by_check
            CHECK (resolved_by IN ('record', 'flow_log', 'lookup')),
        first_seen timestamptz NOT NULL,
        last_seen timestamptz NOT NULL,
        PRIMARY KEY (cloud_key, eni_id),
        CONSTRAINT aws_flow_interfaces_if_index_key UNIQUE (cloud_key, if_index)
    )""",
    "CREATE INDEX IF NOT EXISTS ix_aws_flow_interfaces_subnet ON aws_flow_interfaces (subnet_id)",
    "CREATE INDEX IF NOT EXISTS ix_aws_flow_interfaces_eni ON aws_flow_interfaces (eni_id)",
    "CREATE INDEX IF NOT EXISTS ix_aws_flow_interfaces_vpc ON aws_flow_interfaces (vpc_id)",
    """
    CREATE TABLE IF NOT EXISTS aws_flow_addresses (
        cloud_key varchar(128) NOT NULL,
        ip inet NOT NULL,
        eni_id varchar(32) NOT NULL,
        origin text NOT NULL CONSTRAINT aws_flow_addresses_origin_check
            CHECK (origin IN ('record', 'learned', 'lookup')),
        last_seen timestamptz NOT NULL,
        PRIMARY KEY (cloud_key, ip)
    )""",
    "CREATE INDEX IF NOT EXISTS ix_aws_flow_addresses_eni ON aws_flow_addresses "
    "(cloud_key, eni_id)",
]

EXPORTER_COLUMNS = [
    "ALTER TABLE flow_exporters ADD COLUMN IF NOT EXISTS kind text NOT NULL DEFAULT 'device'",
    "ALTER TABLE flow_exporters ADD COLUMN IF NOT EXISTS ext_key varchar(160) NULL",
    "ALTER TABLE flow_exporters ADD COLUMN IF NOT EXISTS cloud_key varchar(128) NULL",
    "ALTER TABLE flow_exporters ADD COLUMN IF NOT EXISTS action text NULL",
    "ALTER TABLE flow_exporters ADD COLUMN IF NOT EXISTS account_id char(12) NULL",
    "ALTER TABLE flow_exporters ADD COLUMN IF NOT EXISTS region varchar(32) NULL",
    "ALTER TABLE flow_exporters ADD COLUMN IF NOT EXISTS vpc_id varchar(32) NULL",
    "ALTER TABLE flow_exporters ADD COLUMN IF NOT EXISTS source_id integer NULL "
    "REFERENCES aws_flowlog_sources(id) ON DELETE SET NULL",
    "ALTER TABLE flow_exporters ALTER COLUMN address DROP NOT NULL",
    "ALTER TABLE flow_exporters DROP CONSTRAINT IF EXISTS flow_exporters_address_key",
    "CREATE UNIQUE INDEX IF NOT EXISTS ux_flow_exporters_address ON flow_exporters (address) "
    "WHERE kind = 'device'",
    "CREATE UNIQUE INDEX IF NOT EXISTS ux_flow_exporters_ext_key ON flow_exporters (ext_key) "
    "WHERE ext_key IS NOT NULL",
    "CREATE INDEX IF NOT EXISTS ix_flow_exporters_cloud_key ON flow_exporters (cloud_key)",
    "CREATE INDEX IF NOT EXISTS ix_flow_exporters_vpc_id ON flow_exporters (vpc_id)",
    "ALTER TABLE flow_exporters DROP CONSTRAINT IF EXISTS flow_exporters_protocols_check",
    "ALTER TABLE flow_exporters ADD CONSTRAINT flow_exporters_protocols_check "
    f"CHECK (protocols <@ ARRAY[{NEW_PROTOCOLS}]::text[])",
]
# (name, definition): added only when missing (pg_constraint), so a re-run is a no-op
EXPORTER_CHECKS = [
    ("flow_exporters_kind_check", "CHECK (kind IN ('device', 'aws_vpc', 'aws_unresolved'))"),
    ("flow_exporters_address_kind_check", "CHECK ((kind = 'device') = (address IS NOT NULL))"),
    ("flow_exporters_ext_key_kind_check", "CHECK ((kind = 'device') = (ext_key IS NULL))"),
    ("flow_exporters_action_check", "CHECK (action IN ('accept', 'reject'))"),
    ("flow_exporters_action_kind_check", "CHECK ((kind = 'device') = (action IS NULL))"),
]


def _has_constraint(bind, name: str) -> bool:  # type: ignore[no-untyped-def]
    return (
        bind.execute(
            sa.text(
                "SELECT 1 FROM pg_constraint WHERE conname = :n "
                "AND conrelid = to_regclass('flow_exporters')"
            ),
            {"n": name},
        ).first()
        is not None
    )


def upgrade() -> None:
    for stmt in CREATE:
        op.execute(stmt)
    for stmt in EXPORTER_COLUMNS:
        op.execute(stmt)
    bind = op.get_bind()
    for name, definition in EXPORTER_CHECKS:
        if not _has_constraint(bind, name):
            op.execute(f"ALTER TABLE flow_exporters ADD CONSTRAINT {name} {definition}")


def _relkind(bind, name: str) -> str | None:  # type: ignore[no-untyped-def]
    row = bind.execute(
        sa.text(
            "SELECT c.relkind FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE c.relname = :n AND n.nspname = current_schema()"
        ),
        {"n": name},
    ).first()
    return str(row[0]) if row is not None else None


def downgrade() -> None:
    bind = op.get_bind()
    force = os.environ.get("NETMON_FORCE_DOWNGRADE") == "1"
    has_sources = bind.execute(sa.text("SELECT to_regclass('aws_flowlog_sources')")).scalar()
    has_kind = bind.execute(
        sa.text(
            "SELECT 1 FROM information_schema.columns WHERE table_name = 'flow_exporters' "
            "AND column_name = 'kind'"
        )
    ).first()
    sources = (
        bind.execute(sa.text("SELECT count(*) FROM aws_flowlog_sources")).scalar_one()
        if has_sources is not None
        else 0
    )
    cloud = (
        bind.execute(
            sa.text("SELECT count(*) FROM flow_exporters WHERE kind <> 'device'")
        ).scalar_one()
        if has_kind is not None
        else 0
    )
    if (sources or cloud) and not force:
        raise RuntimeError(
            f"0045 downgrade refused: {sources} VPC flow-log sources and {cloud} cloud exporters "
            "with their flow data exist. Delete the sources in Settings → AWS (the data expires "
            "with the flow retention), or set NETMON_FORCE_DOWNGRADE=1 to delete the cloud flow "
            "data."
        )
    if has_kind is not None and cloud:
        tables = list(MINUTE_TABLES) + [t for t in HOURLY_TABLES if _relkind(bind, t) == "r"]
        for table in tables:
            op.execute(
                f"DELETE FROM {table} WHERE exporter_id IN "  # noqa: S608
                "(SELECT id FROM flow_exporters WHERE kind <> 'device')"
            )
        op.execute("DELETE FROM flow_exporters WHERE kind <> 'device'")
    for name, _ in EXPORTER_CHECKS:
        op.execute(f"ALTER TABLE flow_exporters DROP CONSTRAINT IF EXISTS {name}")
    for idx in (
        "ux_flow_exporters_address",
        "ux_flow_exporters_ext_key",
        "ix_flow_exporters_cloud_key",
        "ix_flow_exporters_vpc_id",
    ):
        op.execute(f"DROP INDEX IF EXISTS {idx}")
    for col in ("source_id", "vpc_id", "region", "account_id", "action", "cloud_key", "ext_key",
                "kind"):  # fmt: skip
        op.execute(f"ALTER TABLE flow_exporters DROP COLUMN IF EXISTS {col}")
    op.execute("ALTER TABLE flow_exporters ALTER COLUMN address SET NOT NULL")
    if not _has_constraint(bind, "flow_exporters_address_key"):
        op.execute(
            "ALTER TABLE flow_exporters ADD CONSTRAINT flow_exporters_address_key UNIQUE (address)"
        )
    op.execute(
        "ALTER TABLE flow_exporters DROP CONSTRAINT IF EXISTS flow_exporters_protocols_check"
    )
    op.execute(
        "ALTER TABLE flow_exporters ADD CONSTRAINT flow_exporters_protocols_check "
        f"CHECK (protocols <@ ARRAY[{OLD_PROTOCOLS}]::text[])"
    )
    for table in TABLES:
        op.execute(f"DROP TABLE IF EXISTS {table}")
