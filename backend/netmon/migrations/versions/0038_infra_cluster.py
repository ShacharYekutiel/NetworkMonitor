"""[infra-S4] Windows Server Failover Clustering (infrastructure line, slice S4).

- Table `infra_cluster_sources` (one per `windows_failover_cluster` binding: cluster facts, the
  node collection order, the node that served the last collection, per-node failures for the
  retry clock, the node preview's confirmation and pending choice; data-model § [infra-S4]).
  S4-06 adds `created_nodes` (the node devices this cluster created: an unbind deletes / pauses
  only those; linked devices are only unlinked) and `node_notices` (`{"<node name>": "added" |
  "evicted"}`: a new or evicted node is announced once).
- `infra_relations.source` CHECK gains `winrm` (`member_of` node device → cluster device).
- `infra_query_cursors.query_id` widened to `varchar(64)` (per-node cursors
  `<query id>@<device id>`).

Plain DDL, identical in both DB modes, idempotent. The upgrade changes no existing row (the new
table is empty, the widened CHECK and column accept every old value).

`downgrade()`: deletes `infra_relations` rows of source `winrm` and the cursors whose `query_id`
is longer than 32 (both counts logged), restores the CHECK and the column, drops the table.

Provisional number (data-model § [infra-F0] Migration numbering): renumbered by the architect to
follow main's head when a network release reaches main.

Revision ID: 0038
Revises: 0037 (infra_windows)
Create Date: 2026-12-04
"""

from __future__ import annotations

import logging

import sqlalchemy as sa
from alembic import op

log = logging.getLogger("netmon.migrations")

revision = "0038"
down_revision = "0037"
branch_labels = None
depends_on = None

RELATION_SOURCES_0032 = ("vsphere", "manual")
ADDED_RELATION_SOURCES = ("winrm",)
RELATION_SOURCES = RELATION_SOURCES_0032 + ADDED_RELATION_SOURCES
CURSOR_ID_LEN_0033 = 32
CURSOR_ID_LEN = 64


def _q(items: tuple[str, ...]) -> str:
    return ",".join(f"'{i}'" for i in items)


def _source_check(sources: tuple[str, ...]) -> list[str]:
    return [
        "ALTER TABLE infra_relations DROP CONSTRAINT IF EXISTS infra_relations_source_check",
        "ALTER TABLE infra_relations ADD CONSTRAINT infra_relations_source_check "
        f"CHECK (source IN ({_q(sources)}))",
    ]


UPGRADE = [
    """
    CREATE TABLE IF NOT EXISTS infra_cluster_sources (
        binding_id integer PRIMARY KEY REFERENCES template_bindings(id) ON DELETE CASCADE,
        cluster_name varchar(256) NULL,
        cluster_fqdn varchar(256) NULL,
        functional_level integer NULL,
        quorum_type varchar(64) NULL,
        node_order jsonb NOT NULL DEFAULT '[]',
        collection_device_id integer NULL REFERENCES devices(id) ON DELETE SET NULL,
        node_failures jsonb NOT NULL DEFAULT '{}',
        nodes_confirmed_at timestamptz NULL,
        pending_nodes jsonb NULL,
        last_update_at timestamptz NULL,
        created_nodes jsonb NOT NULL DEFAULT '[]',
        node_notices jsonb NOT NULL DEFAULT '{}'
    )
    """,
    # S4-06 (a database at the first cut of this provisional revision gains them too)
    "ALTER TABLE infra_cluster_sources "
    "ADD COLUMN IF NOT EXISTS created_nodes jsonb NOT NULL DEFAULT '[]'",
    "ALTER TABLE infra_cluster_sources "
    "ADD COLUMN IF NOT EXISTS node_notices jsonb NOT NULL DEFAULT '{}'",
    *_source_check(RELATION_SOURCES),
    f"ALTER TABLE infra_query_cursors ALTER COLUMN query_id TYPE varchar({CURSOR_ID_LEN})",
]

DELETE_RELATIONS = "DELETE FROM infra_relations WHERE source = 'winrm'"
DELETE_CURSORS = f"DELETE FROM infra_query_cursors WHERE length(query_id) > {CURSOR_ID_LEN_0033}"
DOWNGRADE = [
    DELETE_RELATIONS,
    DELETE_CURSORS,
    *_source_check(RELATION_SOURCES_0032),
    f"ALTER TABLE infra_query_cursors ALTER COLUMN query_id TYPE varchar({CURSOR_ID_LEN_0033})",
    "DROP TABLE IF EXISTS infra_cluster_sources",
]


def upgrade() -> None:
    for stmt in UPGRADE:
        op.execute(stmt)


def downgrade() -> None:
    bind = op.get_bind()
    rel = bind.execute(sa.text(DELETE_RELATIONS)).rowcount
    cur = bind.execute(sa.text(DELETE_CURSORS)).rowcount
    log.warning(
        "0038_infra_cluster downgrade: %d winrm relation(s) and %d per-node cursor(s) deleted",
        rel or 0,
        cur or 0,
    )
    for stmt in DOWNGRADE[2:]:
        op.execute(stmt)
