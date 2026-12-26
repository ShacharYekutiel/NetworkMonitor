"""[1.11 stage B] One device-kind field (owner decision H8; docs/design-1.11.md §7 stage B).

Tests find it by `PLACEHOLDER = "DEVICE-KIND"`; `revision` / `down_revision` below are the only
place the number is written.

upgrade (nothing starts or stops, no existing value changes):

- `devices.kind` text NOT NULL DEFAULT 'unknown' (router, switch, access_point, firewall,
  printer, nas, server, workstation, hypervisor, vm, storage, bmc, service, unknown),
  `devices.kind_source` text NOT NULL DEFAULT 'discovery' (discovery | infra | manual),
  `devices.kind_detected` text NULL (what discovery itself found).
- Backfill, batched (`batch_size`, as 0050): `kind` from the two old fields with the mapping of
  `netmon.links.kind.derive` (a frozen copy below; a test compares both): an `infra_kind`
  wins when the discovered class agrees with it (or is unknown) -> source `infra`; a class that
  contradicts it is ambiguous -> `unknown` (source `discovery`), listed in the upgrade report
  (`kind_ambiguous`) with one `system` event (counts only). Without `infra_kind` the kind is
  the identity's class (a router of a firewall vendor: `firewall`), else the port inventory's
  detected class, else `unknown`. `infra_kind` and `identity` are only read.

downgrade: refused while a manual kind (chosen in 1.11) is one the old fields cannot express
(e.g. `firewall`, or a class a later identify overwrote) unless NETMON_FORCE_DOWNGRADE=1: the
manual choice is lost, the old fields keep what was dual-written. Then the event and the report
key of this migration and the three columns are removed: `devices` comes back exactly.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from typing import Any

import sqlalchemy as sa
from alembic import op

revision = "0051"
down_revision = "0050"  # 0050_template_links (1.11 stage A)
branch_labels = None
depends_on = None

PLACEHOLDER = "DEVICE-KIND"
VERSION = "1.11"
DEFAULT_BATCH_SIZE = 1000

KINDS = (
    "router", "switch", "access_point", "firewall", "printer", "nas", "server", "workstation",
    "hypervisor", "vm", "storage", "bmc", "service", "unknown",
)  # fmt: skip
_IN = ", ".join(f"'{k}'" for k in KINDS)

UPGRADE = [
    "ALTER TABLE devices ADD COLUMN IF NOT EXISTS kind text NOT NULL DEFAULT 'unknown'",
    "ALTER TABLE devices ADD COLUMN IF NOT EXISTS kind_source text NOT NULL DEFAULT 'discovery'",
    "ALTER TABLE devices ADD COLUMN IF NOT EXISTS kind_detected text NULL",
    "ALTER TABLE devices DROP CONSTRAINT IF EXISTS devices_kind_check",
    f"ALTER TABLE devices ADD CONSTRAINT devices_kind_check CHECK (kind IN ({_IN}))",
    "ALTER TABLE devices DROP CONSTRAINT IF EXISTS devices_kind_source_check",
    "ALTER TABLE devices ADD CONSTRAINT devices_kind_source_check "
    "CHECK (kind_source IN ('discovery','infra','manual'))",
    "ALTER TABLE devices DROP CONSTRAINT IF EXISTS devices_kind_detected_check",
    f"ALTER TABLE devices ADD CONSTRAINT devices_kind_detected_check "
    f"CHECK (kind_detected IS NULL OR kind_detected IN ({_IN}))",
]

DOWNGRADE = [
    "ALTER TABLE devices DROP CONSTRAINT IF EXISTS devices_kind_detected_check",
    "ALTER TABLE devices DROP CONSTRAINT IF EXISTS devices_kind_source_check",
    "ALTER TABLE devices DROP CONSTRAINT IF EXISTS devices_kind_check",
    "ALTER TABLE devices DROP COLUMN IF EXISTS kind_detected",
    "ALTER TABLE devices DROP COLUMN IF EXISTS kind_source",
    "ALTER TABLE devices DROP COLUMN IF EXISTS kind",
]

# ------------------------------------------------------------------ frozen mapping
# Frozen copy of `netmon.links.kind` as of 1.11 (a test compares both).
DEVICE_CLASSES = (
    "router", "switch", "access_point", "printer", "nas", "server", "workstation", "unknown",
)  # fmt: skip
INFRA_KINDS = ("server", "hypervisor", "vm", "storage", "bmc", "service")
FIREWALL_VENDORS = frozenset({"fortinet", "paloalto", "checkpoint", "pfsense", "opnsense"})
LEGACY_CLASS = {
    "router": "router", "switch": "switch", "access_point": "access_point", "firewall": "router",
    "printer": "printer", "nas": "nas", "server": "server", "workstation": "workstation",
    "hypervisor": "server", "vm": "server", "storage": "nas", "bmc": "unknown",
    "service": "unknown", "unknown": "unknown",
}  # fmt: skip
COMPATIBLE = {
    "server": frozenset({"server"}),
    "hypervisor": frozenset({"server"}),
    "vm": frozenset({"server", "workstation"}),
    "storage": frozenset({"nas", "server"}),
    "bmc": frozenset(),
    "service": frozenset(),
}


def class_kind(device_class: Any, vendor: Any = None) -> str | None:
    if device_class is None:
        return None
    cls = str(device_class)
    if cls not in DEVICE_CLASSES:
        return "unknown"
    if cls == "router" and str(vendor or "").lower() in FIREWALL_VENDORS:
        return "firewall"
    return cls


def discovered(identity: Any, detected_class: str | None = None) -> str | None:
    if isinstance(identity, Mapping):
        return class_kind(identity.get("device_class") or "unknown", identity.get("vendor"))
    return class_kind(detected_class) if detected_class else None


def derive(
    infra_kind: str | None, identity: Any, detected_class: str | None = None
) -> tuple[str, bool]:
    found = discovered(identity, detected_class)
    if infra_kind is not None:
        ik = str(infra_kind)
        if ik not in INFRA_KINDS:
            return "unknown", True
        cls = LEGACY_CLASS[found] if found is not None else "unknown"
        if cls == "unknown" or cls in COMPATIBLE[ik]:
            return ik, False
        return "unknown", True
    return (found or "unknown"), False


def _batch_size() -> int:
    cfg = op.get_context().config
    raw = cfg.attributes.get("batch_size") if cfg is not None else None
    if raw is None:
        raw = os.environ.get("NETMON_MIGRATION_BATCH_SIZE")
    try:
        n = int(raw) if raw is not None else DEFAULT_BATCH_SIZE
    except (TypeError, ValueError):
        n = DEFAULT_BATCH_SIZE
    return n if n >= 1 else DEFAULT_BATCH_SIZE


# ------------------------------------------------------------------ upgrade
def upgrade() -> None:
    bind = op.get_bind()
    for stmt in UPGRADE:
        op.execute(sa.text(stmt))
    n = _batch_size()
    ambiguous: list[dict[str, Any]] = []
    last = 0
    while True:
        rows = bind.execute(
            sa.text(
                "SELECT d.id, d.name, d.infra_kind, d.identity, p.detected_class "
                "FROM devices d LEFT JOIN port_inventory_status p ON p.device_id = d.id "
                "WHERE d.id > :l ORDER BY d.id LIMIT :n"
            ),
            {"l": last, "n": n},
        ).all()
        if not rows:
            break
        updates = []
        for r in rows:
            ident = r.identity if isinstance(r.identity, dict) else None
            kind, amb = derive(r.infra_kind, ident, r.detected_class)
            source = "infra" if r.infra_kind is not None and not amb else "discovery"
            detected = discovered(ident) if ident is not None else None
            if amb:
                ambiguous.append(
                    {
                        "device_id": int(r.id),
                        "device_name": str(r.name),
                        "infra_kind": r.infra_kind,
                        "device_class": (ident or {}).get("device_class"),
                    }
                )
            if (kind, source, detected) != ("unknown", "discovery", None):
                updates.append({"id": r.id, "k": kind, "s": source, "dt": detected})
        if updates:
            bind.execute(
                sa.text(
                    "UPDATE devices SET kind = :k, kind_source = :s, kind_detected = :dt "
                    "WHERE id = :id"
                ),
                updates,
            )
        last = int(rows[-1].id)
    _report(bind, ambiguous)


def _report(bind: Any, ambiguous: list[dict[str, Any]]) -> None:
    """The ambiguous kinds in the 1.11 upgrade report (`kind_ambiguous`) and one `system`
    event (counts only) when there are any."""
    event_id = None
    if ambiguous:
        event_id = bind.execute(
            sa.text("INSERT INTO events (kind, message) VALUES ('system', :m) RETURNING id"),
            {
                "m": f"Upgrade to {VERSION}: {len(ambiguous)} devices have a device kind that "
                "could not be decided (their discovered class and their server kind disagree); "
                "they show as unknown until a kind is chosen. Nothing was started or stopped. "
                "Admins: see the upgrade report."
            },
        ).scalar()
    part = json.dumps({"kind_ambiguous": ambiguous, "kind_event_id": event_id})
    updated = bind.execute(
        sa.text(
            "UPDATE upgrade_reports SET report = report || CAST(:p AS jsonb) WHERE version = :v"
        ),
        {"p": part, "v": VERSION},
    ).rowcount
    if not updated:
        bind.execute(
            sa.text(
                "INSERT INTO upgrade_reports (version, report, event_id) "
                "VALUES (:v, CAST(:p AS jsonb), NULL)"
            ),
            {"v": VERSION, "p": part},
        )


# ------------------------------------------------------------------ downgrade
def _lost(bind: Any) -> int:
    """Manual kinds (chosen in 1.11) the old fields do not express."""
    has = bind.execute(
        sa.text(
            "SELECT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = "
            "current_schema() AND table_name = 'devices' AND column_name = 'kind_source')"
        )
    ).scalar()
    if not has:
        return 0
    lost = 0
    for r in bind.execute(
        sa.text(
            "SELECT d.kind, d.infra_kind, d.identity, p.detected_class FROM devices d "
            "LEFT JOIN port_inventory_status p ON p.device_id = d.id "
            "WHERE d.kind_source = 'manual'"
        )
    ):
        ident = r.identity if isinstance(r.identity, dict) else None
        if derive(r.infra_kind, ident, r.detected_class)[0] != r.kind:
            lost += 1
    return lost


def downgrade() -> None:
    bind = op.get_bind()
    lost = _lost(bind)
    if lost and os.environ.get("NETMON_FORCE_DOWNGRADE") != "1":
        raise RuntimeError(
            f"0051 downgrade refused: going back to 1.10 loses {lost} device kinds chosen in "
            "1.11 that the 1.10 fields cannot hold (e.g. firewall). The devices keep the server "
            "kind and class written with them. Set NETMON_FORCE_DOWNGRADE=1 to downgrade."
        )
    if bind.execute(sa.text("SELECT to_regclass('upgrade_reports')")).scalar():
        bind.execute(
            sa.text(
                "DELETE FROM events WHERE id IN (SELECT (report->>'kind_event_id')::bigint "
                "FROM upgrade_reports WHERE version = :v AND report ? 'kind_event_id' "
                "AND jsonb_typeof(report->'kind_event_id') = 'number')"
            ),
            {"v": VERSION},
        )
        bind.execute(
            sa.text(
                "UPDATE upgrade_reports SET report = report - 'kind_ambiguous' - 'kind_event_id' "
                "WHERE version = :v"
            ),
            {"v": VERSION},
        )
    for stmt in DOWNGRADE:
        op.execute(sa.text(stmt))
