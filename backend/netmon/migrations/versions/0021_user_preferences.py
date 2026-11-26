"""[1.6.0 prefs] Per-account UI preferences.

`users.preferences` (jsonb NOT NULL DEFAULT '{}'): the UI view options of the account (first the
four topology map options), so they follow the user between computers and browsers instead of
living in one browser's localStorage. The allowed keys and their types are a whitelist in
`netmon/services/preferences.py`; `PATCH /api/auth/me` merges a partial object key by key.

`users` is not a hypertable in either mode (TimescaleDB or NETMON_DISABLE_TIMESCALE=1); adding a
column with a constant default is catalog-only (no table rewrite). Idempotent. `downgrade()` drops
the column (the saved options are lost; the 1.5.x/1.6.0-before UI keeps its localStorage copy).

Numbering: releases 1.7.0 (currently `0021_connection_profiles`) and 1.8.0 (currently
`0022_alert_grouping`) are developed on top of 0020 and will be renumbered after this revision at
integration (0022 / 0023, down_revision chained accordingly).

Revision ID: 0021 (data-model "[1.6.0 prefs] users.preferences").
Revises: 0020
Create Date: 2026-11-26
"""

from __future__ import annotations

from alembic import op

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None

UPGRADE = [
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS preferences jsonb NOT NULL DEFAULT '{}'::jsonb",
]
DOWNGRADE = ["ALTER TABLE users DROP COLUMN IF EXISTS preferences"]


def upgrade() -> None:
    for stmt in UPGRADE:
        op.execute(stmt)


def downgrade() -> None:
    for stmt in DOWNGRADE:
        op.execute(stmt)
