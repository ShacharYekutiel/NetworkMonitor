"""[teams-T] Teams, membership only (infrastructure line, slice T).

- `teams`: every column exactly as scoped-permissions.md § 9.1 (`outside_visibility` and
  `allowed_cidrs` are created with their § 9.1 defaults and are dormant in this slice).
- `ux_teams_name`: unique `lower(name)`.
- `team_members`: every column exactly as § 9.1, plus `ix_team_members_user (user_id)` (the
  "my teams" lookup, data-model § [teams-T] `team_members`).

No settings rows (`feature_teams_enabled` and `teams_ldap_max_groups_per_login` are code
defaults). Plain DDL, identical in both DB modes (none of the tables is a hypertable).
Idempotent.

`downgrade()`: drops `team_members`, then `teams` (`0032_infra_dashboards`, which references
`teams`, is already downgraded: Alembic order guarantees it).

Provisional number (data-model § [infra-F0] Migration numbering): renumbered by the architect
to follow main's head when a network release reaches main (0028 -> 0031 at the 1.8.1
merge, after main's 0028_security_181 / 0029_config_mask_rev / 0030_dropped_sources).

Revision ID: 0031
Revises: 0030 (dropped unknown senders, 1.8.1)
Create Date: 2026-12-02
"""

from __future__ import annotations

from alembic import op

revision = "0031"
down_revision = "0030"
branch_labels = None
depends_on = None

UPGRADE = [
    """
    CREATE TABLE IF NOT EXISTS teams (
        id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        name varchar(128) NOT NULL,
        description text NOT NULL DEFAULT '',
        source text NOT NULL CHECK (source IN ('local','ldap','oidc')),
        directory_ref varchar(1024) NULL,
        directory_sid varchar(184) NULL,
        outside_visibility text NOT NULL DEFAULT 'inherit'
            CHECK (outside_visibility IN ('inherit','hidden','read_only')),
        allowed_cidrs cidr[] NOT NULL DEFAULT '{}',
        last_directory_check_at timestamptz NULL,
        directory_missing boolean NOT NULL DEFAULT false,
        created_at timestamptz NOT NULL DEFAULT now(),
        updated_at timestamptz NOT NULL DEFAULT now()
    )
    """,
    "CREATE UNIQUE INDEX IF NOT EXISTS ux_teams_name ON teams (lower(name))",
    """
    CREATE TABLE IF NOT EXISTS team_members (
        team_id integer REFERENCES teams(id) ON DELETE CASCADE,
        user_id integer REFERENCES users(id) ON DELETE CASCADE,
        origin text NOT NULL CHECK (origin IN ('manual','directory')),
        synced_at timestamptz NULL,
        PRIMARY KEY (team_id, user_id)
    )
    """,
    "CREATE INDEX IF NOT EXISTS ix_team_members_user ON team_members (user_id)",
]

DOWNGRADE = [
    "DROP TABLE IF EXISTS team_members",
    "DROP TABLE IF EXISTS teams",
]


def upgrade() -> None:
    for stmt in UPGRADE:
        op.execute(stmt)


def downgrade() -> None:
    for stmt in DOWNGRADE:
        op.execute(stmt)
