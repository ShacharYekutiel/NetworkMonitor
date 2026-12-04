"""[infra-S6] Exchange Server (infrastructure line, slice S6 and S6b).

- Table `infra_exchange_orgs` (one per `exchange_org` binding: the organisation read through
  LDAP, the versions seen, the PSRP server order, the members this organisation's confirm
  created, the member notices, the per-server PSRP failures for display, the option-B opt-in
  (`cmdlets_opt_in` + `_by` / `_at`) and the privilege state of S1 decision 4 applied to the
  cmdlet account (columns as `infra_storage_sources`); data-model § [infra-S6]). One binding per
  organisation GUID (`ux_infra_exchange_orgs_org_guid`; NULLs distinct).
- `infra_relations.source` CHECK gains `ldap` (`member_of` Exchange server device → the
  organisation service device).

No sensor type (`app_probe` / `win_query` exist since `0030`), no event kind (vendor events use
`infra_vendor_event`), no credential DDL. Plain DDL, identical in both DB modes, idempotent. The
upgrade changes no existing row (the new table is empty, the wider CHECK accepts every old value;
`cmdlets_opt_in` defaults to false).

`downgrade()`: deletes `infra_relations` rows of source `ldap`, turns `blocked` collection states
of source `psrp` into `failed` (both counts logged), restores the CHECK, drops the table. `ldap`
and `psrp` credentials are kept (as the other kinds).

Provisional number (data-model § [infra-F0] Migration numbering): renumbered by the architect to
follow main's head when a network release reaches main.

Revision ID: 0037
Revises: 0036 (infra_sql)
Create Date: 2026-12-04
"""

from __future__ import annotations

import logging

import sqlalchemy as sa
from alembic import op

log = logging.getLogger("netmon.migrations")

revision = "0037"
down_revision = "0036"
branch_labels = None
depends_on = None

RELATION_SOURCES_0036 = ("vsphere", "manual", "winrm", "db")
ADDED_RELATION_SOURCES = ("ldap",)
RELATION_SOURCES = RELATION_SOURCES_0036 + ADDED_RELATION_SOURCES
PRIVILEGE_STATES = ("not_checked", "read_only", "excess", "unknown")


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
    CREATE TABLE IF NOT EXISTS infra_exchange_orgs (
        binding_id integer PRIMARY KEY REFERENCES template_bindings(id) ON DELETE CASCADE,
        org_name varchar(256) NULL,
        org_guid uuid NULL,
        versions_seen jsonb NOT NULL DEFAULT '[]',
        server_order jsonb NOT NULL DEFAULT '[]',
        created_members jsonb NOT NULL DEFAULT '[]',
        member_notices jsonb NOT NULL DEFAULT '[]',
        server_failures jsonb NOT NULL DEFAULT '{{}}',
        cmdlets_opt_in boolean NOT NULL DEFAULT false,
        cmdlets_opt_in_by integer NULL REFERENCES users(id) ON DELETE SET NULL,
        cmdlets_opt_in_at timestamptz NULL,
        privilege_state text NOT NULL DEFAULT 'not_checked'
            CONSTRAINT infra_exchange_orgs_privilege_state_check
            CHECK (privilege_state IN ({_q(PRIVILEGE_STATES)})),
        privileges_excess jsonb NOT NULL DEFAULT '[]',
        privilege_notes jsonb NOT NULL DEFAULT '[]',
        privileges_digest char(64) NULL,
        privileges_checked_at timestamptz NULL,
        privilege_method text NULL,
        risk_accepted_digest char(64) NULL,
        risk_accepted_at timestamptz NULL,
        risk_accepted_by integer NULL REFERENCES users(id) ON DELETE SET NULL
    )
    """,
    "CREATE UNIQUE INDEX IF NOT EXISTS ux_infra_exchange_orgs_org_guid "
    "ON infra_exchange_orgs (org_guid)",
    *_source_check(RELATION_SOURCES),
]

DELETE_RELATIONS = "DELETE FROM infra_relations WHERE source = 'ldap'"
UNBLOCK = (
    "UPDATE infra_collection_state SET state = 'failed' WHERE source = 'psrp' AND state = 'blocked'"
)
DOWNGRADE = [
    DELETE_RELATIONS,
    UNBLOCK,
    *_source_check(RELATION_SOURCES_0036),
    "DROP TABLE IF EXISTS infra_exchange_orgs",
]


def upgrade() -> None:
    for stmt in UPGRADE:
        op.execute(stmt)


def downgrade() -> None:
    bind = op.get_bind()
    rel = bind.execute(sa.text(DELETE_RELATIONS)).rowcount
    blk = bind.execute(sa.text(UNBLOCK)).rowcount
    log.warning(
        "0037_infra_exchange downgrade: %d ldap relation(s) deleted, %d blocked psrp collection "
        "state(s) -> failed",
        rel or 0,
        blk or 0,
    )
    for stmt in DOWNGRADE[2:]:
        op.execute(stmt)
