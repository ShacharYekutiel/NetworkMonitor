"""[1.8.1] Senders whose syslog / traps were dropped by `ingest_unknown_sources = "drop"`.

- `ingest_dropped_sources`: one row per source address (the dimension of the Unknown sources
  list): `first_seen`, `last_seen`, `syslog_count`, `trap_count` (messages dropped). Nothing of
  the message content (no payload, community, hostname). Written by
  `netmon.ingest.dropped.DroppedSources` in batches (aggregated in memory, flushed at an
  interval), capped at `ingest_dropped_sources_max` rows (oldest `last_seen` evicted), expired
  with the trap / syslog retention. Plain table in both modes (not a hypertable).

Schema only. Idempotent. `downgrade()` drops the table (1.8.0 never reads it).

Revision ID: 0030
Revises: 0029
Create Date: 2026-12-02
"""

from __future__ import annotations

from alembic import op

revision = "0030"
down_revision = "0029"
branch_labels = None
depends_on = None

UPGRADE = [
    """
    CREATE TABLE IF NOT EXISTS ingest_dropped_sources (
        source_ip inet PRIMARY KEY,
        first_seen timestamptz NOT NULL,
        last_seen timestamptz NOT NULL,
        syslog_count bigint NOT NULL DEFAULT 0,
        trap_count bigint NOT NULL DEFAULT 0
    )
    """,
    "CREATE INDEX IF NOT EXISTS ingest_dropped_sources_last_seen "
    "ON ingest_dropped_sources (last_seen)",
]
DOWNGRADE = [
    "DROP TABLE IF EXISTS ingest_dropped_sources",
]


def upgrade() -> None:
    for stmt in UPGRADE:
        op.execute(stmt)


def downgrade() -> None:
    for stmt in DOWNGRADE:
        op.execute(stmt)
