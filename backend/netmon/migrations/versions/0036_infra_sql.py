"""[infra-S5] SQL Server (infrastructure line, slice S5).

- Table `infra_sql_sources` (one per `mssql_instance` binding: the instance facts read by the
  `about` query, the topology, the negotiated encryption, the privilege state of S1 decision 4
  applied to SQL logins (columns as `infra_storage_sources`) and the AG offers of owner item 22;
  data-model § [infra-S5]).
- `infra_relations.source` CHECK gains `db` (`member_of` replica device → AG service device).

No sensor type (`db_query` exists since `0030`), no event kind, no credential DDL. Plain DDL,
identical in both DB modes, idempotent. The upgrade changes no existing row (the new table is
empty, the wider CHECK accepts every old value).

`downgrade()`: deletes `infra_relations` rows of source `db`, turns `blocked` collection states
of source `db` into `failed` (both counts logged), restores the CHECK, drops the table. `db`
credentials are kept (as the other kinds).

Provisional number (data-model § [infra-F0] Migration numbering): renumbered by the architect to
follow main's head when a network release reaches main.

Revision ID: 0036
Revises: 0035 (infra_cluster)
Create Date: 2026-12-04
"""

from __future__ import annotations

import logging

import sqlalchemy as sa
from alembic import op

log = logging.getLogger("netmon.migrations")

revision = "0036"
down_revision = "0035"
branch_labels = None
depends_on = None

RELATION_SOURCES_0035 = ("vsphere", "manual", "winrm")
ADDED_RELATION_SOURCES = ("db",)
RELATION_SOURCES = RELATION_SOURCES_0035 + ADDED_RELATION_SOURCES
PRIVILEGE_STATES = ("not_checked", "read_only", "excess", "unknown")
TOPOLOGIES = ("standalone", "fci", "ag_replica", "fci_ag")
ENCRYPTIONS = ("mandatory", "strict")


def _q(items: tuple[str, ...]) -> str:
    return ",".join(f"'{i}'" for i in items)


def _source_check(sources: tuple[str, ...]) -> list[str]:
    return [
        "ALTER TABLE infra_relations DROP CONSTRAINT IF EXISTS infra_relations_source_check",
        "ALTER TABLE infra_relations ADD CONSTRAINT infra_relations_source_check "
        f"CHECK (source IN ({_q(sources)}))",
    ]


UPGRADE = [
    f"""
    CREATE TABLE IF NOT EXISTS infra_sql_sources (
        binding_id integer PRIMARY KEY REFERENCES template_bindings(id) ON DELETE CASCADE,
        product_version varchar(64) NULL,
        product_level varchar(32) NULL,
        edition varchar(128) NULL,
        engine_edition smallint NULL,
        host_os varchar(16) NULL,
        instance_name varchar(128) NULL,
        machine_name varchar(256) NULL,
        topology text NULL CONSTRAINT infra_sql_sources_topology_check
            CHECK (topology IN ({_q(TOPOLOGIES)})),
        encryption text NULL CONSTRAINT infra_sql_sources_encryption_check
            CHECK (encryption IN ({_q(ENCRYPTIONS)})),
        privilege_state text NOT NULL DEFAULT 'not_checked'
            CONSTRAINT infra_sql_sources_privilege_state_check
            CHECK (privilege_state IN ({_q(PRIVILEGE_STATES)})),
        privileges_excess jsonb NOT NULL DEFAULT '[]',
        privilege_notes jsonb NOT NULL DEFAULT '[]',
        privileges_digest char(64) NULL,
        privileges_checked_at timestamptz NULL,
        privilege_method text NULL,
        risk_accepted_digest char(64) NULL,
        risk_accepted_at timestamptz NULL,
        risk_accepted_by integer NULL REFERENCES users(id) ON DELETE SET NULL,
        ag_offers jsonb NOT NULL DEFAULT '[]'
    )
    """,
    *_source_check(RELATION_SOURCES),
]

DELETE_RELATIONS = "DELETE FROM infra_relations WHERE source = 'db'"
UNBLOCK = (
    "UPDATE infra_collection_state SET state = 'failed' WHERE source = 'db' AND state = 'blocked'"
)
DOWNGRADE = [
    DELETE_RELATIONS,
    UNBLOCK,
    *_source_check(RELATION_SOURCES_0035),
    "DROP TABLE IF EXISTS infra_sql_sources",
]


def upgrade() -> None:
    for stmt in UPGRADE:
        op.execute(stmt)


def downgrade() -> None:
    bind = op.get_bind()
    rel = bind.execute(sa.text(DELETE_RELATIONS)).rowcount
    blk = bind.execute(sa.text(UNBLOCK)).rowcount
    log.warning(
        "0036_infra_sql downgrade: %d db relation(s) deleted, %d blocked db collection state(s) "
        "-> failed",
        rel or 0,
        blk or 0,
    )
    for stmt in DOWNGRADE[2:]:
        op.execute(stmt)
