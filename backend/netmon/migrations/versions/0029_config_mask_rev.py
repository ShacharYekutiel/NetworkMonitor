"""[1.8.1] Config backup masking revision per stored version.

- `config_versions.mask_rev` smallint NOT NULL DEFAULT 0: the masking revision
  (`netmon.configbackup.masking.MASK_REV`) a version was written or re-masked with. Existing
  rows get 0; new rows are written with the current revision. Rows with `masked = true` and a
  lower revision are re-masked after start-up by `netmon.configbackup.remask` (a background
  task, not this migration: a large history must not hold up the start-up).

Schema only (ADD COLUMN with a constant default: no table rewrite). Plain table in both modes
(not a hypertable). Idempotent.

`downgrade()` drops the column. Content already re-masked stays masked (1.8.0 reads it as any
other masked version; its first backup may then record one "changed" version where its rules
mask less than the stored text).

Revision ID: 0029
Revises: 0028
Create Date: 2026-12-02
"""

from __future__ import annotations

from alembic import op

revision = "0029"
down_revision = "0028"
branch_labels = None
depends_on = None

UPGRADE = [
    "ALTER TABLE config_versions ADD COLUMN IF NOT EXISTS mask_rev smallint NOT NULL DEFAULT 0",
]
DOWNGRADE = [
    "ALTER TABLE config_versions DROP COLUMN IF EXISTS mask_rev",
]


def upgrade() -> None:
    for stmt in UPGRADE:
        op.execute(stmt)


def downgrade() -> None:
    for stmt in DOWNGRADE:
        op.execute(stmt)
