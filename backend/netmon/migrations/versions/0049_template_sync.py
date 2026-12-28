"""[idea-S5] Keep a device template in sync: one row per (device, template) the user chose to keep
in sync after applying it.

Tests find it by `PLACEHOLDER = "TEMPLATE-SYNC"`; `revision` / `down_revision` below are the only
place the number is written (the coordinator gives the numbers in landing order: 0049 after the
ops lead's 0048).

upgrade: the new table `device_template_sync` (cascades with the device). Nothing else is touched:
no existing table, row or setting. The sensors a sync adds are ordinary template sensors
(`origin = template:<id>`); its marks ("new", "missing") are flags in `sensors.state`.

downgrade: refused while rows exist unless NETMON_FORCE_DOWNGRADE=1 (configuration is never
deleted silently); then the table is dropped. Sensors keep working; a sensor a sync paused stays
paused with its message (resume or delete it by hand), a "new" mark is no longer shown.
"""

from __future__ import annotations

import os

import sqlalchemy as sa
from alembic import op

revision = "0049"
down_revision = "0048"  # 0048_aws_flow_records (1.10.0 search)
branch_labels = None
depends_on = None

PLACEHOLDER = "TEMPLATE-SYNC"

UPGRADE = (
    """
    CREATE TABLE IF NOT EXISTS device_template_sync (
        device_id integer NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
        template_id varchar(64) NOT NULL,
        enabled boolean NOT NULL DEFAULT false,
        known jsonb NOT NULL DEFAULT '[]'::jsonb,
        ignored jsonb NOT NULL DEFAULT '[]'::jsonb,
        last_sync_at timestamptz NULL,
        last_result jsonb NULL,
        created_at timestamptz NOT NULL DEFAULT now(),
        updated_at timestamptz NOT NULL DEFAULT now(),
        PRIMARY KEY (device_id, template_id)
    )""",
    "CREATE INDEX IF NOT EXISTS ix_device_template_sync_due "
    "ON device_template_sync (last_sync_at) WHERE enabled",
)
DOWNGRADE = ("DROP TABLE IF EXISTS device_template_sync",)


def upgrade() -> None:
    for stmt in UPGRADE:
        op.execute(sa.text(stmt))


def downgrade() -> None:
    bind = op.get_bind()
    exists = bind.execute(sa.text("SELECT to_regclass('device_template_sync')")).scalar()
    n = (
        bind.execute(sa.text("SELECT count(*) FROM device_template_sync")).scalar_one()
        if exists
        else 0
    )
    if n and os.environ.get("NETMON_FORCE_DOWNGRADE") != "1":
        raise RuntimeError(
            f"0049 downgrade refused: {n} device templates are kept in sync. Turn their sync "
            "off and remove them on the devices (or set NETMON_FORCE_DOWNGRADE=1)."
        )
    for stmt in DOWNGRADE:
        op.execute(sa.text(stmt))
