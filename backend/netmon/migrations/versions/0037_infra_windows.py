"""[infra-S3] Windows servers over WinRM (infrastructure line, slice S3).

- Table `infra_winrm_hosts` (one per device with a `winrm` binding: the host facts and the
  privilege state of S1 decision 4 applied to WinRM accounts; data-model § [infra-S3]).
- Table `infra_vendor_event_fields` (structured fields of vendor events: one row per
  `infra_vendor_event`, cascaded with it; reading S3-F3) and its two indexes.

No sensor type (`win_query` exists since `0033`), no event kind, no credential DDL. Plain DDL,
identical in both DB modes (`events` is not a hypertable), idempotent. The upgrade changes no
existing row.

`downgrade()`: `infra_collection_state` rows of source `winrm` in state `blocked` become
`failed` (as S1's downgrade does; the count logged), then both tables are dropped (vendor events
keep their message text). `winrm` credentials are kept (as `vsphere` / `storage_api`).

Provisional number (data-model § [infra-F0] Migration numbering): renumbered by the architect to
follow main's head when a network release reaches main.

Revision ID: 0037
Revises: 0036 (infra_netapp)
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

PRIVILEGE_STATES = ("not_checked", "read_only", "excess", "unknown")
PRODUCT_TYPES = (1, 2, 3)
ACCOUNT_KINDS = ("domain", "local", "service")
LEVELS = ("info", "warning", "critical")


def _q(items: tuple[str, ...]) -> str:
    return ",".join(f"'{i}'" for i in items)


UPGRADE = [
    f"""
    CREATE TABLE IF NOT EXISTS infra_winrm_hosts (
        device_id integer PRIMARY KEY REFERENCES devices(id) ON DELETE CASCADE,
        os_caption varchar(256) NULL,
        os_version varchar(64) NULL,
        product_type smallint NULL CONSTRAINT infra_winrm_hosts_product_type_check
            CHECK (product_type IN ({",".join(str(p) for p in PRODUCT_TYPES)})),
        account_kind text NULL CONSTRAINT infra_winrm_hosts_account_kind_check
            CHECK (account_kind IN ({_q(ACCOUNT_KINDS)})),
        privilege_state text NOT NULL DEFAULT 'not_checked'
            CONSTRAINT infra_winrm_hosts_privilege_state_check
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
    f"""
    CREATE TABLE IF NOT EXISTS infra_vendor_event_fields (
        event_id bigint PRIMARY KEY REFERENCES events(id) ON DELETE CASCADE,
        device_id integer NOT NULL,
        time timestamptz NOT NULL,
        channel varchar(128) NULL,
        source varchar(256) NULL,
        name varchar(128) NULL,
        subject varchar(256) NULL,
        level text NOT NULL CONSTRAINT infra_vendor_event_fields_level_check
            CHECK (level IN ({_q(LEVELS)}))
    )
    """,
    "CREATE INDEX IF NOT EXISTS ix_ivef_device_channel_time ON infra_vendor_event_fields "
    "(device_id, lower(channel), time DESC, event_id DESC)",
    "CREATE INDEX IF NOT EXISTS ix_ivef_device_source_time ON infra_vendor_event_fields "
    "(device_id, lower(source), time DESC, event_id DESC)",
]

UNBLOCK = (
    "UPDATE infra_collection_state SET state = 'failed' "
    "WHERE source = 'winrm' AND state = 'blocked'"
)
DOWNGRADE = [
    UNBLOCK,
    "DROP TABLE IF EXISTS infra_vendor_event_fields",
    "DROP TABLE IF EXISTS infra_winrm_hosts",
]


def upgrade() -> None:
    for stmt in UPGRADE:
        op.execute(stmt)


def downgrade() -> None:
    n = op.get_bind().execute(sa.text(UNBLOCK)).rowcount
    log.warning(
        "0037_infra_windows downgrade: %d blocked winrm collection state(s) -> failed", n or 0
    )
    for stmt in DOWNGRADE[1:]:
        op.execute(stmt)
