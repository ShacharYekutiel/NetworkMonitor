"""[ops] My operations: one row per long user action, its per-item failure details and
([ops-sched]) who configured a schedule.

- `operations`: owner, kind (registry key, no CHECK), state machine, progress, counters, exact
  failure count, sanitized error, result reference, export file, timestamps. Plain table in
  both database modes (never a hypertable).
- `operation_results`: per-item results of `template.apply` / `discovery.import` (the lists
  their old synchronous responses held; the first `operations_result_details_max`, the count
  `operations.results_total` exact).
- `operation_failures`: per-item failure details (only the first
  `operations_failure_details_max` of an operation; `operations.failures_total` stays exact).
- [ops-sched] `configured_by` on `discovery_profiles` and `reports` (SCHEDULED_UPGRADE /
  SCHEDULED_DOWNGRADE: separate lists so the option can be dropped on its own).

Schema only (no data to convert). Idempotent. `downgrade()` drops both tables and the two
columns; the exports directory is left on disk (the previous release never reads it).

The revision id below is provisional (data-model.md § [ops] Migration): it is the only place
the number appears.

Revision ID: 0042
Revises: 0041 (infra_sharepoint, the infra line head)
Create Date: 2026-12-03
"""

from __future__ import annotations

from alembic import op

revision = "0042"
down_revision = "0041"
branch_labels = None
depends_on = None

STATES = "'queued','running','succeeded','partial','failed','cancelled','interrupted'"
ERROR_CODES = (
    "'restart','shutdown','feature_off','timeout','cap_reached','target_gone','conflict',"
    "'export_space','subsystem','internal'"
)
FILE_STATES = "'building','ready','expired','removed'"

UPGRADE = [
    f"""
    CREATE TABLE IF NOT EXISTS operations (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        user_id integer NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        kind text NOT NULL,
        origin text NOT NULL DEFAULT 'user'
            CONSTRAINT operations_origin_check CHECK (origin IN ('user','schedule')),
        request_id uuid NULL,
        params jsonb NOT NULL DEFAULT '{{}}'::jsonb,
        input jsonb NULL,
        target_type text NULL,
        target_id bigint NULL,
        target_name text NULL,
        state text NOT NULL CONSTRAINT operations_state_check CHECK (state IN ({STATES})),
        progress_done bigint NOT NULL DEFAULT 0,
        progress_total bigint NULL,
        counters jsonb NOT NULL DEFAULT '{{}}'::jsonb,
        failures_total bigint NOT NULL DEFAULT 0,
        failures_stored integer NOT NULL DEFAULT 0,
        results_total bigint NOT NULL DEFAULT 0,
        results_stored integer NOT NULL DEFAULT 0,
        warnings jsonb NOT NULL DEFAULT '[]'::jsonb,
        warnings_total integer NOT NULL DEFAULT 0,
        error_code text NULL
            CONSTRAINT operations_error_code_check CHECK (error_code IN ({ERROR_CODES})),
        error text NULL,
        result_type text NULL,
        result_id bigint NULL,
        result_key text NULL,
        file_name text NULL,
        file_path text NULL,
        file_media_type text NULL,
        file_size bigint NULL,
        file_state text NULL
            CONSTRAINT operations_file_state_check CHECK (file_state IN ({FILE_STATES})),
        file_expires_at timestamptz NULL,
        cancel_requested_at timestamptz NULL,
        created_at timestamptz NOT NULL DEFAULT now(),
        started_at timestamptz NULL,
        updated_at timestamptz NOT NULL DEFAULT now(),
        finished_at timestamptz NULL,
        seen_at timestamptz NULL,
        dismissed_at timestamptz NULL,
        CONSTRAINT operations_finished_check
            CHECK ((finished_at IS NULL) = (state IN ('queued','running')))
    )
    """,
    "CREATE INDEX IF NOT EXISTS ix_operations_user_active "
    "ON operations (user_id, id DESC) WHERE finished_at IS NULL",
    "CREATE INDEX IF NOT EXISTS ix_operations_user_finished "
    "ON operations (user_id, finished_at DESC, id DESC) WHERE finished_at IS NOT NULL",
    "CREATE INDEX IF NOT EXISTS ix_operations_unseen ON operations (user_id) "
    "WHERE finished_at IS NOT NULL AND seen_at IS NULL AND dismissed_at IS NULL",
    "CREATE INDEX IF NOT EXISTS ix_operations_user_id ON operations (user_id, id DESC)",
    "CREATE INDEX IF NOT EXISTS ix_operations_finished "
    "ON operations (finished_at) WHERE finished_at IS NOT NULL",
    "CREATE INDEX IF NOT EXISTS ix_operations_file_expiry "
    "ON operations (file_expires_at) WHERE file_state = 'ready'",
    "CREATE UNIQUE INDEX IF NOT EXISTS ux_operations_request "
    "ON operations (user_id, request_id) WHERE request_id IS NOT NULL",
    """
    CREATE TABLE IF NOT EXISTS operation_failures (
        operation_id bigint NOT NULL REFERENCES operations(id) ON DELETE CASCADE,
        seq integer NOT NULL,
        item_type text NULL,
        item_id bigint NULL,
        item_name text NOT NULL,
        code text NOT NULL,
        message text NULL,
        PRIMARY KEY (operation_id, seq)
    )
    """,
    # per-item results of the kinds whose old response listed every item (template.apply,
    # discovery.import); a database made by an earlier draft of this migration gets the columns
    "ALTER TABLE operations ADD COLUMN IF NOT EXISTS results_total bigint NOT NULL DEFAULT 0",
    "ALTER TABLE operations ADD COLUMN IF NOT EXISTS results_stored integer NOT NULL DEFAULT 0",
    # [ops] x [infra-S7] warnings of a finished operation (1.9.0 integration; same reason)
    "ALTER TABLE operations ADD COLUMN IF NOT EXISTS warnings jsonb NOT NULL DEFAULT '[]'::jsonb",
    "ALTER TABLE operations ADD COLUMN IF NOT EXISTS warnings_total integer NOT NULL DEFAULT 0",
    """
    CREATE TABLE IF NOT EXISTS operation_results (
        operation_id bigint NOT NULL REFERENCES operations(id) ON DELETE CASCADE,
        seq integer NOT NULL,
        outcome text NOT NULL,
        item_type text NULL,
        item_id bigint NULL,
        item_name text NOT NULL,
        code text NULL,
        message text NULL,
        detail jsonb NOT NULL DEFAULT '{}'::jsonb,
        PRIMARY KEY (operation_id, seq)
    )
    """,
    "CREATE INDEX IF NOT EXISTS ix_operation_results_outcome "
    "ON operation_results (operation_id, outcome, seq)",
]

# [ops-sched] who saved a schedule (architecture § 18.10 removes exactly these two lists)
SCHEDULED_UPGRADE = [
    "ALTER TABLE discovery_profiles ADD COLUMN IF NOT EXISTS configured_by integer NULL "
    "REFERENCES users(id) ON DELETE SET NULL",
    "ALTER TABLE reports ADD COLUMN IF NOT EXISTS configured_by integer NULL "
    "REFERENCES users(id) ON DELETE SET NULL",
]
SCHEDULED_DOWNGRADE = [
    "ALTER TABLE discovery_profiles DROP COLUMN IF EXISTS configured_by",
    "ALTER TABLE reports DROP COLUMN IF EXISTS configured_by",
]

DOWNGRADE = [
    "DROP TABLE IF EXISTS operation_results",
    "DROP TABLE IF EXISTS operation_failures",
    "DROP TABLE IF EXISTS operations",
]


def upgrade() -> None:
    for stmt in (*UPGRADE, *SCHEDULED_UPGRADE):
        op.execute(stmt)


def downgrade() -> None:
    for stmt in (*SCHEDULED_DOWNGRADE, *DOWNGRADE):
        op.execute(stmt)
