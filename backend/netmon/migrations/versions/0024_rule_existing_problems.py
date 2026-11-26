"""[existing] Existing problems when an alert rule is created or enabled (release 1.8.0).

One table, `alert_rule_existing_actions`: one row per executed "send a summary" / "notify as
new problems" action (the idempotency key `request_id`, the in-flight marker of a summary and
the history shown by the preview). Option "do nothing" writes nothing. docs/data-model.md
"[existing]".

Plain DDL, identical in TimescaleDB and plain PostgreSQL mode, idempotent; no settings rows; the
`events` kind check is unchanged (the action uses the kinds `notification_sent`, `notification`,
`system`).

Numbering: planned as `0023` on `0022_alert_grouping`; renumbered at the 1.8.0 integration after
release 1.7.0 (`0022_user_preferences`): per-device alert grouping is `0023`, this one is `0024`.

Revision ID: 0024
Revises: 0023 (per-device alert grouping)
"""

from __future__ import annotations

from alembic import op

revision = "0024"
down_revision = "0023"
branch_labels = None
depends_on = None

UPGRADE = [
    """
    CREATE TABLE IF NOT EXISTS alert_rule_existing_actions (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        rule_id integer NULL REFERENCES alert_rules(id) ON DELETE SET NULL,
        rule_name varchar(128) NOT NULL,
        request_id uuid NOT NULL UNIQUE,
        action text NOT NULL CHECK (action IN ('summary','notify')),
        state text NOT NULL CHECK (state IN ('running','done')),
        actor_user_id integer NULL REFERENCES users(id) ON DELETE SET NULL,
        actor_name varchar(64) NOT NULL DEFAULT '',
        sensor_count integer NOT NULL DEFAULT 0,
        device_count integer NOT NULL DEFAULT 0,
        result jsonb NOT NULL DEFAULT '{}',
        created_at timestamptz NOT NULL DEFAULT now(),
        finished_at timestamptz NULL
    )""",
    "CREATE INDEX IF NOT EXISTS ix_alert_rule_existing_actions_rule "
    "ON alert_rule_existing_actions (rule_id, created_at DESC)",
]

DOWNGRADE = ["DROP TABLE IF EXISTS alert_rule_existing_actions"]


def upgrade() -> None:
    for stmt in UPGRADE:
        op.execute(stmt)


def downgrade() -> None:
    for stmt in DOWNGRADE:
        op.execute(stmt)
