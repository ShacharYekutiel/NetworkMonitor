"""[idea-S9] Shared credential accounts: one login (username + write-only password) that
connection profiles of the kinds `winrm` / `ldap` / `psrp` / `db` may take instead of their own.

Tests find it by `PLACEHOLDER = "CRED-ACCOUNTS"`; `revision` / `down_revision` below are the only
place the number is written (the coordinator gives the numbers in landing order).

upgrade: the new table `credential_accounts` and a case-insensitive unique index on its name.
Nothing else is touched: no existing table, no row, no setting. A profile names its account in
its own JSONB `data` (`account_id`); existing profiles have none and are read exactly as before.

downgrade: refused while accounts exist unless NETMON_FORCE_DOWNGRADE=1 (the 0043 / 0044 / 0045
/ 0046 precedent: configuration is never deleted silently); then the table is dropped. Profiles
that used an account keep the login they were given last (the account's username / password are
copied, sealed, into every profile that uses it), so they keep working on the older release.
"""

from __future__ import annotations

import os

import sqlalchemy as sa
from alembic import op

revision = "0047"
down_revision = "0046"
branch_labels = None
depends_on = None

PLACEHOLDER = "CRED-ACCOUNTS"

UPGRADE = (
    """
    CREATE TABLE IF NOT EXISTS credential_accounts (
        id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        name varchar(128) NOT NULL,
        description text NOT NULL DEFAULT '',
        data jsonb NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now(),
        updated_at timestamptz NOT NULL DEFAULT now()
    )""",
    "CREATE UNIQUE INDEX IF NOT EXISTS ux_credential_accounts_name "
    "ON credential_accounts (lower(name))",
)
DOWNGRADE = ("DROP TABLE IF EXISTS credential_accounts",)


def upgrade() -> None:
    for stmt in UPGRADE:
        op.execute(sa.text(stmt))


def downgrade() -> None:
    bind = op.get_bind()
    exists = bind.execute(sa.text("SELECT to_regclass('credential_accounts')")).scalar()
    n = (
        bind.execute(sa.text("SELECT count(*) FROM credential_accounts")).scalar_one()
        if exists
        else 0
    )
    if n and os.environ.get("NETMON_FORCE_DOWNGRADE") != "1":
        raise RuntimeError(
            f"0047 downgrade refused: {n} shared credential accounts exist. Delete them in "
            "Settings → Connection profiles (or set NETMON_FORCE_DOWNGRADE=1 to drop them with "
            "the downgrade; the profiles keep their last login)."
        )
    for stmt in DOWNGRADE:
        op.execute(sa.text(stmt))
