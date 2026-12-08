"""[infra-S7] SharePoint Server (infrastructure line, slice S7).

- Table `infra_sharepoint_farms` (one per `sharepoint_farm` binding: the farm GUID read from the
  seed's `…\\Secure\\ConfigDb` `Id` at bind, the seed device (display only), the members this
  farm's confirm created, the member notices, the builds seen; data-model § [infra-S7]). One
  binding per farm (`ux_infra_sharepoint_farms_farm_id`, partial: `WHERE farm_id IS NOT NULL`).

No sensor type (`win_query` / `app_probe` exist since `0033`), no event kind, no relation-source
change (`member_of` farm members use source `winrm`, in the CHECK since `0038`), no privilege
columns (the farm uses no account). Plain DDL, identical in both DB modes, idempotent. The
upgrade changes no existing row (the new table is empty).

`downgrade()`: deletes the `infra_relations` rows whose `binding_id` is a `sharepoint_farm`
binding (count logged), drops the index and the table. Nothing else is touched (the bindings,
devices and `winrm` relations of other slices stay).

Provisional number (data-model § [infra-F0] Migration numbering): renumbered by the architect to
follow main's head when a network release reaches main.

Revision ID: 0041
Revises: 0040 (infra_exchange)
Create Date: 2026-12-04
"""

from __future__ import annotations

import logging

import sqlalchemy as sa
from alembic import op

log = logging.getLogger("netmon.migrations")

revision = "0041"
down_revision = "0040"
branch_labels = None
depends_on = None

FARM_TEMPLATE = "sharepoint_farm"
INDEX = "ux_infra_sharepoint_farms_farm_id"

UPGRADE = [
    """
    CREATE TABLE IF NOT EXISTS infra_sharepoint_farms (
        binding_id integer PRIMARY KEY REFERENCES template_bindings(id) ON DELETE CASCADE,
        farm_id uuid NULL,
        seed_device_id integer NULL REFERENCES devices(id) ON DELETE SET NULL,
        created_members jsonb NOT NULL DEFAULT '[]',
        member_notices jsonb NOT NULL DEFAULT '[]',
        builds_seen jsonb NOT NULL DEFAULT '[]'
    )
    """,
    f"CREATE UNIQUE INDEX IF NOT EXISTS {INDEX} "
    "ON infra_sharepoint_farms (farm_id) WHERE farm_id IS NOT NULL",
]

DELETE_RELATIONS = (
    "DELETE FROM infra_relations WHERE binding_id IN "
    f"(SELECT id FROM template_bindings WHERE template_id = '{FARM_TEMPLATE}')"
)
DOWNGRADE = [
    DELETE_RELATIONS,
    f"DROP INDEX IF EXISTS {INDEX}",
    "DROP TABLE IF EXISTS infra_sharepoint_farms",
]


def upgrade() -> None:
    for stmt in UPGRADE:
        op.execute(stmt)


def downgrade() -> None:
    bind = op.get_bind()
    rel = bind.execute(sa.text(DELETE_RELATIONS)).rowcount
    log.warning("0041_infra_sharepoint downgrade: %d sharepoint_farm relation(s) deleted", rel or 0)
    for stmt in DOWNGRADE[1:]:
        op.execute(stmt)
