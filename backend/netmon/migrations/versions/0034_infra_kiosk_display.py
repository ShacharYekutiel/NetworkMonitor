"""[dash-D1] Kiosk screens: how a dashboard taller than the screen is shown (owner decision
2026-12-03), and the screen size the kiosk last reported.

- `kiosk_screens.display` text NOT NULL DEFAULT 'fit' — `fit` (scale the dashboard to fit the
  screen, never clipped) or `scroll` (slow scroll down and back).
- `kiosk_screens.viewport_w` / `viewport_h` integer NULL — the CSS-pixel viewport the kiosk page
  last reported (both NULL until it reports; written only while the feature `dashboards` is ON).

Plain DDL, identical in both DB modes (`kiosk_screens` is not a hypertable), idempotent. The
upgrade changes no existing value (every screen reads `fit`, viewport unknown).

`downgrade()`: drops the three columns (the setting and the reported sizes are lost).

Provisional number (data-model § [infra-F0] Migration numbering): renumbered by the architect to
follow main's head when a network release reaches main.

Revision ID: 0034
Revises: 0033 (infra foundations)
Create Date: 2026-12-03
"""

from __future__ import annotations

from alembic import op

revision = "0034"
down_revision = "0033"
branch_labels = None
depends_on = None

UPGRADE = [
    "ALTER TABLE kiosk_screens ADD COLUMN IF NOT EXISTS display text NOT NULL DEFAULT 'fit' "
    "CONSTRAINT kiosk_screens_display_check CHECK (display IN ('fit', 'scroll'))",
    "ALTER TABLE kiosk_screens ADD COLUMN IF NOT EXISTS viewport_w integer",
    "ALTER TABLE kiosk_screens ADD COLUMN IF NOT EXISTS viewport_h integer",
    "ALTER TABLE kiosk_screens DROP CONSTRAINT IF EXISTS kiosk_screens_viewport_check",
    "ALTER TABLE kiosk_screens ADD CONSTRAINT kiosk_screens_viewport_check CHECK ("
    "(viewport_w IS NULL) = (viewport_h IS NULL) AND (viewport_w IS NULL OR "
    "(viewport_w BETWEEN 100 AND 20000 AND viewport_h BETWEEN 100 AND 20000)))",
]

DOWNGRADE = [
    "ALTER TABLE kiosk_screens DROP COLUMN IF EXISTS viewport_h",
    "ALTER TABLE kiosk_screens DROP COLUMN IF EXISTS viewport_w",
    "ALTER TABLE kiosk_screens DROP COLUMN IF EXISTS display",
]


def upgrade() -> None:
    for stmt in UPGRADE:
        op.execute(stmt)


def downgrade() -> None:
    for stmt in DOWNGRADE:
        op.execute(stmt)
