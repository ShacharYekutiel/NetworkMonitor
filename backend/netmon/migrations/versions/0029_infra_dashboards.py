"""[dash-D1] Dashboard builder (infrastructure line, slice D1).

- `dashboards`: personal (`owner_user_id`), team (`team_id`) or built-in (`builtin_key`)
  dashboards; exactly one owner kind (`ck_dashboards_owner`), `team_can_edit` only on team
  dashboards, the built-in row never shared / team-editable.
- `dashboard_revisions`: the saved states kept for "restore" (pruned by the API).
- `kiosk_screen_dashboards` and `kiosk_screens.rotation_s`: kiosk rotation.
- The Overview row (`builtin_key 'overview'`) is inserted when absent, with the code constant
  `netmon.dashboards.builtin.OVERVIEW`; it is re-synced from code at every start.

No settings rows (feature toggle and limits are code defaults). Plain DDL, identical in both
DB modes, idempotent.

`downgrade()`: drops `kiosk_screen_dashboards`, `kiosk_screens.rotation_s`,
`dashboard_revisions`, `dashboards` (user-built dashboards are lost). The preference keys in
`users.preferences` stay (an older release's whitelist ignores them).

Provisional number (data-model § [infra-F0] Migration numbering).

Revision ID: 0029
Revises: 0028 (teams)
Create Date: 2026-12-02
"""

from __future__ import annotations

import json

import sqlalchemy as sa
from alembic import op

revision = "0029"
down_revision = "0028"
branch_labels = None
depends_on = None

UPGRADE = [
    """
    CREATE TABLE IF NOT EXISTS dashboards (
        id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        name varchar(128) NOT NULL,
        owner_user_id integer NULL REFERENCES users(id) ON DELETE CASCADE,
        team_id integer NULL REFERENCES teams(id) ON DELETE CASCADE,
        builtin_key varchar(48) NULL CONSTRAINT dashboards_builtin_key_key UNIQUE,
        shared_all boolean NOT NULL DEFAULT false,
        team_can_edit boolean NOT NULL DEFAULT false,
        definition jsonb NOT NULL,
        source jsonb NULL,
        revision integer NOT NULL DEFAULT 1 CONSTRAINT dashboards_revision_check
            CHECK (revision >= 1),
        created_by integer NULL REFERENCES users(id) ON DELETE SET NULL,
        updated_by integer NULL REFERENCES users(id) ON DELETE SET NULL,
        created_at timestamptz NOT NULL DEFAULT now(),
        updated_at timestamptz NOT NULL DEFAULT now(),
        CONSTRAINT ck_dashboards_owner
            CHECK (num_nonnulls(owner_user_id, team_id, builtin_key) = 1),
        CONSTRAINT ck_dashboards_team_edit CHECK (NOT team_can_edit OR team_id IS NOT NULL),
        CONSTRAINT ck_dashboards_builtin_flags
            CHECK (builtin_key IS NULL OR (NOT shared_all AND NOT team_can_edit))
    )
    """,
    "CREATE INDEX IF NOT EXISTS ix_dashboards_owner ON dashboards (owner_user_id) "
    "WHERE owner_user_id IS NOT NULL",
    "CREATE INDEX IF NOT EXISTS ix_dashboards_team ON dashboards (team_id) "
    "WHERE team_id IS NOT NULL",
    "CREATE INDEX IF NOT EXISTS ix_dashboards_shared ON dashboards (id) WHERE shared_all",
    """
    CREATE TABLE IF NOT EXISTS dashboard_revisions (
        dashboard_id integer REFERENCES dashboards(id) ON DELETE CASCADE,
        revision integer NOT NULL,
        name varchar(128) NOT NULL,
        definition jsonb NOT NULL,
        saved_by integer NULL REFERENCES users(id) ON DELETE SET NULL,
        saved_at timestamptz NOT NULL,
        PRIMARY KEY (dashboard_id, revision)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS kiosk_screen_dashboards (
        screen_id integer REFERENCES kiosk_screens(id) ON DELETE CASCADE,
        position smallint NOT NULL CONSTRAINT kiosk_screen_dashboards_position_check
            CHECK (position >= 0),
        dashboard_id integer REFERENCES dashboards(id) ON DELETE CASCADE,
        dwell_s integer NULL CONSTRAINT kiosk_screen_dashboards_dwell_s_check
            CHECK (dwell_s BETWEEN 10 AND 3600),
        PRIMARY KEY (screen_id, position)
    )
    """,
    "CREATE INDEX IF NOT EXISTS ix_ksd_dashboard ON kiosk_screen_dashboards (dashboard_id)",
    "ALTER TABLE kiosk_screens ADD COLUMN IF NOT EXISTS rotation_s integer NOT NULL DEFAULT 30 "
    "CONSTRAINT kiosk_screens_rotation_s_check CHECK (rotation_s BETWEEN 10 AND 3600)",
]

INSERT_OVERVIEW = (
    "INSERT INTO dashboards (name, builtin_key, definition) "
    "VALUES (:name, :key, CAST(:definition AS jsonb)) "
    "ON CONFLICT (builtin_key) DO NOTHING"
)

DOWNGRADE = [
    "DROP TABLE IF EXISTS kiosk_screen_dashboards",
    "ALTER TABLE kiosk_screens DROP COLUMN IF EXISTS rotation_s",
    "DROP TABLE IF EXISTS dashboard_revisions",
    "DROP TABLE IF EXISTS dashboards",
]


def upgrade() -> None:
    from netmon.dashboards.builtin import OVERVIEW, OVERVIEW_KEY, OVERVIEW_NAME

    for stmt in UPGRADE:
        op.execute(stmt)
    op.execute(
        sa.text(INSERT_OVERVIEW).bindparams(
            name=OVERVIEW_NAME, key=OVERVIEW_KEY, definition=json.dumps(OVERVIEW)
        )
    )


def downgrade() -> None:
    for stmt in DOWNGRADE:
        op.execute(stmt)
