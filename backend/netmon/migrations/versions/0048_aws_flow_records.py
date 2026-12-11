"""[1.10.0 search] VPC Flow Logs record store (architecture § 15.2.22, data-model
"[search] aws_flow_records" / "[search] Migration 0048_aws_flow_records").

Revision 0048 after the infrastructure line's `0047_credential_accounts` (numbers are taken in the
order migrations land on `aws`; the chain is confirmed at landing). Tests find it by
`PLACEHOLDER = "AWS-RAW"`; `revision` / `down_revision` below are the only place the number is
written.

upgrade (plain DDL, idempotent, identical in both database modes): the sequence
`aws_flow_records_id_seq`, the table `aws_flow_records` as a PLAIN EMPTY table with its CHECKs and
six indexes, and the catalog-only column `aws_flowlog_sources.raw_store boolean NOT NULL DEFAULT
false`. No row, setting, hypertable or aggregate is touched; every existing source keeps
`raw_store = false`, so ingest and every view are unchanged. The run-time bootstrap
(`netmon.aws.flowlogs.rawstore.bootstrap`) converts the empty table to a hypertable (TimescaleDB)
or a daily range-partitioned table (plain PostgreSQL) at the next start.

downgrade: refused while `aws_flow_records` holds a row or a source has `raw_store = true`, unless
NETMON_FORCE_DOWNGRADE=1 (the 0043 / 0045 / 0046 pattern: never a silent deletion); then the table
(with its partitions / chunks and Timescale jobs), the sequence and the column are dropped. The
`stats.raw` keys and the settings rows stay (ignored by the older code).
"""

from __future__ import annotations

import os

import sqlalchemy as sa
from alembic import op

revision = "0048"
down_revision = "0047"  # 0047_credential_accounts (the infrastructure line)
branch_labels = None
depends_on = None

PLACEHOLDER = "AWS-RAW"

# Frozen copy of the record-store DDL (rawstore.py keeps its own constant for the plain-PostgreSQL
# re-creation; tests compare both).
CREATE = [
    "CREATE SEQUENCE IF NOT EXISTS aws_flow_records_id_seq AS bigint",
    """
    CREATE TABLE IF NOT EXISTS aws_flow_records (
        id bigint NOT NULL DEFAULT nextval('aws_flow_records_id_seq'),
        start_ts timestamptz NOT NULL,
        end_ts timestamptz NOT NULL,
        source_id integer NOT NULL,
        exporter_id integer NOT NULL,
        if_index integer NOT NULL DEFAULT 0,
        src_ip inet NULL,
        dst_ip inet NULL,
        src_port integer NOT NULL DEFAULT 0
            CONSTRAINT aws_flow_records_src_port_check CHECK (src_port BETWEEN 0 AND 65535),
        dst_port integer NOT NULL DEFAULT 0
            CONSTRAINT aws_flow_records_dst_port_check CHECK (dst_port BETWEEN 0 AND 65535),
        protocol smallint NOT NULL DEFAULT 0
            CONSTRAINT aws_flow_records_protocol_check CHECK (protocol BETWEEN 0 AND 255),
        packets bigint NOT NULL DEFAULT 0,
        bytes bigint NOT NULL DEFAULT 0,
        action smallint NOT NULL,
        direction smallint NOT NULL,
        counted boolean NOT NULL,
        log_status smallint NOT NULL DEFAULT 0,
        tcp_flags smallint NULL,
        flow_direction smallint NULL,
        pkt_src_ip inet NULL,
        pkt_dst_ip inet NULL,
        CONSTRAINT aws_flow_records_status_check
            CHECK ((log_status = 0) = (src_ip IS NOT NULL AND dst_ip IS NOT NULL))
    )
    """,
    "CREATE INDEX IF NOT EXISTS ix_aws_flow_records_time "
    "ON aws_flow_records (start_ts DESC, id DESC)",
    "CREATE INDEX IF NOT EXISTS ix_aws_flow_records_eni "
    "ON aws_flow_records (exporter_id, if_index, start_ts)",
    "CREATE INDEX IF NOT EXISTS ix_aws_flow_records_src_ip ON aws_flow_records (src_ip, start_ts)",
    "CREATE INDEX IF NOT EXISTS ix_aws_flow_records_dst_ip ON aws_flow_records (dst_ip, start_ts)",
    "CREATE INDEX IF NOT EXISTS ix_aws_flow_records_src_port "
    "ON aws_flow_records (src_port, start_ts)",
    "CREATE INDEX IF NOT EXISTS ix_aws_flow_records_dst_port "
    "ON aws_flow_records (dst_port, start_ts)",
    "ALTER TABLE aws_flowlog_sources ADD COLUMN IF NOT EXISTS raw_store boolean NOT NULL "
    "DEFAULT false",
]


def upgrade() -> None:
    for stmt in CREATE:
        op.execute(stmt)


def downgrade() -> None:
    bind = op.get_bind()
    has_table = bind.execute(sa.text("SELECT to_regclass('aws_flow_records') IS NOT NULL")).scalar()
    rows = bool(
        has_table
        and bind.execute(sa.text("SELECT EXISTS (SELECT 1 FROM aws_flow_records)")).scalar()
    )
    has_col = bind.execute(
        sa.text(
            "SELECT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = "
            "current_schema() AND table_name = 'aws_flowlog_sources' AND column_name = "
            "'raw_store')"
        )
    ).scalar()
    n = (
        int(
            bind.execute(
                sa.text("SELECT count(*) FROM aws_flowlog_sources WHERE raw_store")
            ).scalar_one()
        )
        if has_col
        else 0
    )
    if (rows or n) and os.environ.get("NETMON_FORCE_DOWNGRADE") != "1":
        raise RuntimeError(
            f"0048 downgrade refused: {n} flow-log sources store records and the record store is "
            f"{'not empty' if rows else 'empty'}. Turn record storage off in Settings → AWS and "
            "wait for the retention, or set NETMON_FORCE_DOWNGRADE=1 to delete the stored records."
        )
    op.execute("DROP TABLE IF EXISTS aws_flow_records CASCADE")
    op.execute("DROP SEQUENCE IF EXISTS aws_flow_records_id_seq")
    op.execute("ALTER TABLE aws_flowlog_sources DROP COLUMN IF EXISTS raw_store")
