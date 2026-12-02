"""[backup-report] One report per configuration backup run (release 1.8.0).

- `config_backup_runs`: one row per run (a scheduled pass, or a manual run over several
  devices): kind, start, the latest time its report is held (`deadline`), devices and counts.
- `alert_state.backup_run_id` (FK ON DELETE SET NULL): the run whose report carries the row's
  problem / recovery notification; with `hold_reason = 'backup_run'` the row is held (its
  `due_at` is the run's deadline) until the run ends.
- `hold_reason` gains `backup_run` (alert_state and events check constraints).
- Settings keys `config_backup_run_report` (default true) and the new default 1 of
  `config_backup_fail_threshold` are code defaults (no rows written).

Plain DDL in both modes (none of the tables is a hypertable). Idempotent.

`downgrade()`: held rows are released (hold cleared; their `due_at` stays, so they are sent
individually), the column, the table and the `backup_run` hold reason are dropped, and the
settings row `config_backup_run_report` is deleted.

Revision ID: 0027
Revises: 0026 (notification send log)
Create Date: 2026-12-01
"""

from __future__ import annotations

from alembic import op

revision = "0027"
down_revision = "0026"
branch_labels = None
depends_on = None

OLD_REASONS = "'rule_delay','dependency','grouping_window','maintenance','flapping'"
NEW_REASONS = OLD_REASONS + ",'backup_run'"


def _reasons(values: str) -> list[str]:
    return [
        "ALTER TABLE alert_state DROP CONSTRAINT IF EXISTS alert_state_hold_reason_check",
        "ALTER TABLE alert_state ADD CONSTRAINT alert_state_hold_reason_check "
        f"CHECK (hold_reason IN ({values}))",
        "ALTER TABLE events DROP CONSTRAINT IF EXISTS events_hold_reason_check",
        "ALTER TABLE events ADD CONSTRAINT events_hold_reason_check "
        f"CHECK (hold_reason IN ({values}))",
    ]


UPGRADE = [
    """
    CREATE TABLE IF NOT EXISTS config_backup_runs (
        id bigserial PRIMARY KEY,
        kind text NOT NULL CHECK (kind IN ('schedule','manual')),
        started_at timestamptz NOT NULL,
        deadline timestamptz NOT NULL,
        device_count integer NOT NULL DEFAULT 0,
        attempted integer NOT NULL DEFAULT 0,
        failed integer NOT NULL DEFAULT 0,
        ended_at timestamptz NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS ix_config_backup_runs_open ON config_backup_runs (deadline) "
    "WHERE ended_at IS NULL",
    "ALTER TABLE alert_state ADD COLUMN IF NOT EXISTS backup_run_id bigint NULL",
    "ALTER TABLE alert_state DROP CONSTRAINT IF EXISTS alert_state_backup_run_id_fkey",
    "ALTER TABLE alert_state ADD CONSTRAINT alert_state_backup_run_id_fkey FOREIGN KEY "
    "(backup_run_id) REFERENCES config_backup_runs(id) ON DELETE SET NULL",
    "CREATE INDEX IF NOT EXISTS ix_alert_state_backup_run ON alert_state (backup_run_id) "
    "WHERE backup_run_id IS NOT NULL",
    *_reasons(NEW_REASONS),
]

DOWNGRADE = [
    "UPDATE alert_state SET hold_reason = NULL, hold_since = NULL, hold_until = NULL "
    "WHERE hold_reason = 'backup_run'",
    "UPDATE events SET hold_reason = NULL WHERE hold_reason = 'backup_run'",
    *_reasons(OLD_REASONS),
    "ALTER TABLE alert_state DROP CONSTRAINT IF EXISTS alert_state_backup_run_id_fkey",
    "DROP INDEX IF EXISTS ix_alert_state_backup_run",
    "ALTER TABLE alert_state DROP COLUMN IF EXISTS backup_run_id",
    "DROP TABLE IF EXISTS config_backup_runs",
    "DELETE FROM settings WHERE key = 'config_backup_run_report'",
]


def upgrade() -> None:
    for stmt in UPGRADE:
        op.execute(stmt)


def downgrade() -> None:
    for stmt in DOWNGRADE:
        op.execute(stmt)
