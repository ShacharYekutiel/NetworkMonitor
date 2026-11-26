"""[prefs] Per-account UI preferences (release 1.7.0).

`users.preferences` (jsonb NOT NULL DEFAULT '{}'): the UI preferences of the account (theme,
topology map options, table layouts, ...), so they follow the user between computers and
browsers instead of living in one browser's localStorage. The allowed keys and their types are a
whitelist in `netmon/services/preferences.py`; `PATCH /api/auth/me` merges a partial object key by
key.

`users` is not a hypertable in either mode (TimescaleDB or NETMON_DISABLE_TIMESCALE=1); adding a
column with a constant default is catalog-only (no table rewrite). Idempotent. `downgrade()` drops
the column (the saved options are lost; an older UI reads the browsers' old localStorage values
again).

Numbering: the connection-profiles release shipped first (1.6.0, `0019_connection_profiles`);
the noise revisions follow it as 0020 / 0021 and this one is 0022.

Revision ID: 0022 (data-model "[prefs] users.preferences").
Revises: 0021
Create Date: 2026-11-26
"""

from __future__ import annotations

from alembic import op

revision = "0022"
down_revision = "0021"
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
