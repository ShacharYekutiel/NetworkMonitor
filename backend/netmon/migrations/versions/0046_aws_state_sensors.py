"""[1.10] AWS state sensors (architecture § 15.2.7): the sensor type `aws_tgw_attachment`.

Revision 0046 after `0045_aws_flow_logs` (numbers are taken in the order migrations land on
`aws`). Tests find it by `PLACEHOLDER = "AWS-SENSOR"`; `revision` / `down_revision` below are the
only place the number is written.

upgrade: `sensors_type_check` rewritten with the full list (= `SENSOR_TYPES_ORDER`): the new type
after `new_mac`, before the nine binding-only types. Plain DDL, idempotent, identical in both
database modes; no row and no setting is touched (the type is usable only while the feature
`aws_inventory` is ON).

downgrade: refused while `aws_tgw_attachment` sensors exist unless NETMON_FORCE_DOWNGRADE=1
(the 0043 / 0045 precedent: never a silent deletion); then those sensors are deleted (their
channel rows cascade; measurements age out with the retention) and the CHECK of `0045` restored.
"""

from __future__ import annotations

import os

import sqlalchemy as sa
from alembic import op

revision = "0046"
down_revision = "0045"
branch_labels = None
depends_on = None

PLACEHOLDER = "AWS-SENSOR"

NETWORK_TYPES = (
    "ping", "snmp_system", "snmp_cpu", "snmp_memory", "snmp_interface", "http", "tcp_port",
    "dns", "snmp_custom", "snmp_disk", "snmp_walk_count", "trap", "syslog", "port_flap",
    "config_backup", "new_mac",
)  # fmt: skip
AWS_TYPES = ("aws_tgw_attachment",)
BINDING_ONLY_TYPES = (
    "win_query", "ssh_query", "exporter", "vsphere", "redfish", "ipmi", "storage_api",
    "db_query", "app_probe",
)  # fmt: skip


def _check(types: tuple[str, ...]) -> list[str]:
    items = ",".join(f"'{t}'" for t in types)
    return [
        "ALTER TABLE sensors DROP CONSTRAINT IF EXISTS sensors_type_check",
        f"ALTER TABLE sensors ADD CONSTRAINT sensors_type_check CHECK (type IN ({items}))",
    ]


def upgrade() -> None:
    for stmt in _check(NETWORK_TYPES + AWS_TYPES + BINDING_ONLY_TYPES):
        op.execute(stmt)


def downgrade() -> None:
    bind = op.get_bind()
    n = bind.execute(
        sa.text("SELECT count(*) FROM sensors WHERE type = 'aws_tgw_attachment'")
    ).scalar_one()
    if n and os.environ.get("NETMON_FORCE_DOWNGRADE") != "1":
        raise RuntimeError(
            f"0046 downgrade refused: {n} AWS transit gateway attachment sensors exist. Delete "
            "them first (or set NETMON_FORCE_DOWNGRADE=1 to delete them with the downgrade)."
        )
    op.execute("DELETE FROM sensors WHERE type = 'aws_tgw_attachment'")
    for stmt in _check(NETWORK_TYPES + BINDING_ONLY_TYPES):
        op.execute(stmt)
