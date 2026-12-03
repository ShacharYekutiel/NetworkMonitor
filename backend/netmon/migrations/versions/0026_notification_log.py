"""[notif-log] Notification send log (release 1.8.0).

- `notification_log`: one row per delivery attempt to one channel (`sent` / `failed`) and per
  decision not to send (`skipped`, with a reason code). Names (channel, rule, sensor, device) and
  the channel type are snapshots; the ids carry no foreign key, so a row survives the deletion of
  what it names (data-model "[notif-log]").
- Settings keys `notification_log_retention_days` / `notification_log_unmatched` have code
  defaults (no settings rows).

A plain table in both modes, like its neighbours `events` and `audit_log` (not a hypertable):
the retention job deletes old rows in batches. Idempotent.

`downgrade()`: drops the table and the two settings rows (if an admin saved them).

Revision ID: 0026
Revises: 0025 (multi-sensor rule scope)
Create Date: 2026-12-01
"""

from __future__ import annotations

from alembic import op

revision = "0026"
down_revision = "0025"
branch_labels = None
depends_on = None

UPGRADE = [
    """
    CREATE TABLE IF NOT EXISTS notification_log (
        id bigserial PRIMARY KEY,
        time timestamptz NOT NULL,
        outcome text NOT NULL CHECK (outcome IN ('sent','failed','skipped')),
        stage text NOT NULL,
        reason text NULL,
        channel_id integer NULL,
        channel_name text NULL,
        channel_type text NULL,
        rule_id integer NULL,
        rule_name text NULL,
        sensor_id integer NULL,
        sensor_name text NULL,
        device_id integer NULL,
        device_name text NULL,
        old_status text NULL,
        new_status text NULL,
        severity text NULL,
        duration_ms integer NULL,
        transport_status text NULL,
        error_class text NULL,
        error text NULL,
        attempt smallint NOT NULL DEFAULT 1,
        will_retry boolean NOT NULL DEFAULT false,
        incident_id bigint NULL,
        event_id bigint NULL,
        detail jsonb NULL,
        CONSTRAINT notification_log_reason_check
            CHECK ((outcome = 'skipped') = (reason IS NOT NULL))
    )
    """,
    "CREATE INDEX IF NOT EXISTS ix_notification_log_time ON notification_log (time DESC, id DESC)",
    "CREATE INDEX IF NOT EXISTS ix_notification_log_channel "
    "ON notification_log (channel_id, time DESC)",
    "CREATE INDEX IF NOT EXISTS ix_notification_log_channel_sent "
    "ON notification_log (channel_id, time DESC) WHERE outcome = 'sent'",
    "CREATE INDEX IF NOT EXISTS ix_notification_log_channel_failed "
    "ON notification_log (channel_id, time DESC) WHERE outcome = 'failed'",
    "CREATE INDEX IF NOT EXISTS ix_notification_log_rule ON notification_log (rule_id, time DESC)",
    "CREATE INDEX IF NOT EXISTS ix_notification_log_sensor "
    "ON notification_log (sensor_id, time DESC)",
    "CREATE INDEX IF NOT EXISTS ix_notification_log_device "
    "ON notification_log (device_id, time DESC)",
    "CREATE INDEX IF NOT EXISTS ix_notification_log_incident "
    "ON notification_log (incident_id) WHERE incident_id IS NOT NULL",
]

DOWNGRADE = [
    "DROP TABLE IF EXISTS notification_log",
    "DELETE FROM settings WHERE key IN "
    "('notification_log_retention_days', 'notification_log_unmatched')",
]


def upgrade() -> None:
    for stmt in UPGRADE:
        op.execute(stmt)


def downgrade() -> None:
    for stmt in DOWNGRADE:
        op.execute(stmt)
