"""[infra-S2] NetApp ONTAP (infrastructure line, slice S2).

- Table `infra_storage_sources` (one per `netapp_ontap` binding: cluster facts and the privilege
  state of S1 decision 4 applied to storage; data-model § [infra-S2]).
- Table `infra_query_cursors` (the F0 `cursor` of a query, stored).
- `events_kind_check` + `infra_vendor_event` (append-only).

No sensor type (`storage_api` exists since `0030`), no node-credential DDL (`kind` is a pattern
CHECK). No settings rows (the keys are code defaults). Plain DDL, identical in both DB modes (no
hypertable), idempotent. The upgrade changes no existing row: new tables empty, the widened CHECK
accepts every old value.

`downgrade()`: deletes the events of kind `infra_vendor_event` (explicitly, the count logged
at warning level on `netmon.migrations` — network-lead condition), drops both tables and restores
`events_kind_check` to its `0032` list. Credentials of kind `storage_api` are kept (as `0032`
keeps `vsphere` ones); sensors of `netapp_ontap` bindings are ordinary F0 rows and stay.

Provisional number (data-model § [infra-F0] Migration numbering): renumbered by the architect to
follow main's head when a network release reaches main.

Revision ID: 0033
Revises: 0032 (infra_vmware)
Create Date: 2026-12-04
"""

from __future__ import annotations

import logging

import sqlalchemy as sa
from alembic import op

log = logging.getLogger("netmon.migrations")

revision = "0033"
down_revision = "0032"
branch_labels = None
depends_on = None


def _q(items: tuple[str, ...]) -> str:
    return ",".join(f"'{i}'" for i in items)


# the list of `0032_infra_vmware`
EVENT_KINDS_0032 = (
    "status_change",
    "notification",
    "system",
    "discovery",
    "acknowledge",
    "maintenance",
    "notification_sent",
    "port_change",
    "config_change",
    "new_device",
    "sensor_flapping",
    "alert_grouped",
    "notification_held",
    "infra_sync",
    "infra_collection",
    "infra_attr_change",
    "infra_binding_version",
    "infra_object_change",
)
S2_EVENT_KINDS = ("infra_vendor_event",)
EVENT_KINDS_0033 = EVENT_KINDS_0032 + S2_EVENT_KINDS

PRIVILEGE_STATES = ("not_checked", "read_only", "excess", "unknown")
ACCOUNT_SCOPES = ("cluster", "svm")


def _events_check(kinds: tuple[str, ...]) -> list[str]:
    return [
        "ALTER TABLE events DROP CONSTRAINT IF EXISTS events_kind_check",
        f"ALTER TABLE events ADD CONSTRAINT events_kind_check CHECK (kind IN ({_q(kinds)}))",
    ]


UPGRADE = [
    *_events_check(EVENT_KINDS_0033),
    f"""
    CREATE TABLE IF NOT EXISTS infra_storage_sources (
        binding_id integer PRIMARY KEY REFERENCES template_bindings(id) ON DELETE CASCADE,
        vendor text NOT NULL,
        cluster_uuid varchar(64) NULL,
        cluster_name varchar(256) NULL,
        account_scope text NULL CONSTRAINT infra_storage_sources_account_scope_check
            CHECK (account_scope IN ({_q(ACCOUNT_SCOPES)})),
        account_svm varchar(256) NULL,
        privilege_state text NOT NULL DEFAULT 'not_checked'
            CONSTRAINT infra_storage_sources_privilege_state_check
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
    """
    CREATE TABLE IF NOT EXISTS infra_query_cursors (
        binding_id integer NOT NULL REFERENCES template_bindings(id) ON DELETE CASCADE,
        query_id varchar(32) NOT NULL,
        cursor jsonb NOT NULL,
        updated_at timestamptz NOT NULL DEFAULT now(),
        PRIMARY KEY (binding_id, query_id)
    )
    """,
]

# network-lead condition (1): the vendor events are deleted explicitly and the count is logged
DELETE_VENDOR_EVENTS = f"DELETE FROM events WHERE kind IN ({_q(S2_EVENT_KINDS)})"
DOWNGRADE = [
    DELETE_VENDOR_EVENTS,
    "DROP TABLE IF EXISTS infra_query_cursors",
    "DROP TABLE IF EXISTS infra_storage_sources",
    *_events_check(EVENT_KINDS_0032),
]


def upgrade() -> None:
    for stmt in UPGRADE:
        op.execute(stmt)


def downgrade() -> None:
    n = op.get_bind().execute(sa.text(DELETE_VENDOR_EVENTS)).rowcount
    log.warning(
        "0033_infra_netapp downgrade: deleted %d event(s) of kind infra_vendor_event", n or 0
    )
    for stmt in DOWNGRADE[1:]:
        op.execute(stmt)
