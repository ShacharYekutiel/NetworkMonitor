"""[1.11 stage D] Fewer toggles (docs/design-1.11.md §3 rules 4-5, §5, §7 row D; owner H1, H2,
H6 of 2026-12-27).

Tests find it by `PLACEHOLDER = "FEWER-TOGGLES"`; `revision` / `down_revision` below are the
only place the number is written.

upgrade (nothing starts or stops; the 1.10 `feature_*` and protection rows are only read):

- Protections 13 -> 8: new table `protection_exceptions (key, area, from_key)`. Each old key of
  a merged group (`MERGED`) stored OFF becomes one exception of its merged key for its area, so
  the area keeps its 1.10 behaviour; the merged keys themselves get no row (default ON). The old
  rows stay as they are (read for a downgrade only).
- The five area toggles and the management-cmdlets toggle are removed. New table
  `upgrade_records (kind, ref_id, reason)`:
  * `binding`: an active schema-2 link whose area was OFF (its sensors read "Feature off") is
    paused (`state = 'paused'`), reason `area_switch_removed` (one event per device);
  * `sensor`: when no area was ON, the 1.10 collector did not run at all, so each enabled
    detached sensor (`config.detached_snapshot`, no binding) is disabled (same reason);
  * `accepted` / `created`: see below.
- Exchange management cmdlets: new table `sensor_risk_acceptances (sensor_id, risk, ...)`.
  Where option B ran in 1.10 (`infra_applications` and `infra_mgmt_cmdlets` ON and the
  organisation opted in), the risk is accepted (`origin = 'upgrade'`) on the device's
  PowerShell collection sensor (record `accepted`); a device without one gets it (record
  `created`). The 1.10 opt-in column is only read.
- The 1.11 upgrade report gains `protection_exceptions` (the exceptions), `area_holds` (links and
  sensors paused) and `cmdlets_accepted`; one `system` event for the exceptions, one per device
  for the holds, their ids in the report (`stage_d_event_ids`).

downgrade: refused while 1.11 changed something a downgrade loses or would weaken, unless
NETMON_FORCE_DOWNGRADE=1 (the 0043-0052 house rule): a merged protection stored, an exception an
admin ended (going back would turn that protection OFF again for the area), or a cmdlet
acceptance an admin gave or withdrew. Then the held links are active again and the held sensors
enabled (only those still as the upgrade left them), the created status sensors deleted, the
events and report keys of this migration removed, the merged keys' rows deleted and the three
tables dropped: every 1.10 table comes back exactly.
"""

from __future__ import annotations

import json
import os
from typing import Any

import sqlalchemy as sa
from alembic import op

revision = "0053"
down_revision = "0052"  # 0052_discovery_runtime (1.11 stage C)
branch_labels = None
depends_on = None

PLACEHOLDER = "FEWER-TOGGLES"
VERSION = "1.11"
HELD = "area_switch_removed"
AREAS = (
    "infra_servers",
    "infra_virtualization",
    "infra_storage",
    "infra_hardware",
    "infra_applications",
)
# frozen copy of netmon.services.settings.MERGED_PROTECTIONS (a test compares both)
MERGED: dict[str, tuple[str, str]] = {
    "infra_vsphere_block_excess_privileges": ("infra_block_excess_privileges", "vsphere"),
    "infra_storage_block_excess_privileges": ("infra_block_excess_privileges", "storage"),
    "infra_winrm_block_excess_privileges": ("infra_block_excess_privileges", "winrm"),
    "infra_sql_block_excess_privileges": ("infra_block_excess_privileges", "sql"),
    "infra_mgmt_cmdlets_block_excess": ("infra_block_excess_privileges", "exchange_cmdlets"),
    "infra_winrm_https_only": ("infra_encrypted_transport_only", "winrm"),
    "infra_exchange_psrp_https_only": ("infra_encrypted_transport_only", "exchange_psrp"),
}
MERGED_KEYS = ("infra_block_excess_privileges", "infra_encrypted_transport_only")
STATUS_QUERY = "collector.status"

UPGRADE = [
    """
    CREATE TABLE IF NOT EXISTS protection_exceptions (
        key text NOT NULL CONSTRAINT protection_exceptions_key_check
            CHECK (key IN ('infra_block_excess_privileges', 'infra_encrypted_transport_only')),
        area text NOT NULL,
        from_key text NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now(),
        PRIMARY KEY (key, area)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS upgrade_records (
        kind text NOT NULL CONSTRAINT upgrade_records_kind_check
            CHECK (kind IN ('binding', 'sensor', 'accepted', 'created')),
        ref_id integer NOT NULL,
        reason text NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now(),
        PRIMARY KEY (kind, ref_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS sensor_risk_acceptances (
        sensor_id integer NOT NULL REFERENCES sensors(id) ON DELETE CASCADE,
        risk text NOT NULL CONSTRAINT sensor_risk_acceptances_risk_check
            CHECK (risk IN ('mgmt_cmdlets')),
        accepted_by integer NULL REFERENCES users(id) ON DELETE SET NULL,
        accepted_by_name text NULL,
        origin text NOT NULL CONSTRAINT sensor_risk_acceptances_origin_check
            CHECK (origin IN ('upgrade', 'user')),
        accepted_at timestamptz NOT NULL DEFAULT now(),
        PRIMARY KEY (sensor_id, risk)
    )
    """,
]
DOWNGRADE = [
    "DROP TABLE IF EXISTS sensor_risk_acceptances",
    "DROP TABLE IF EXISTS upgrade_records",
    "DROP TABLE IF EXISTS protection_exceptions",
]


def _setting(bind: Any, key: str) -> Any:
    row = bind.execute(sa.text("SELECT value FROM settings WHERE key = :k"), {"k": key}).first()
    return None if row is None else row.value


def _on(bind: Any, key: str) -> bool:
    return _setting(bind, key) is True


def upgrade() -> None:
    bind = op.get_bind()
    for stmt in UPGRADE:
        op.execute(sa.text(stmt))
    report: dict[str, Any] = {
        "protection_exceptions": [],
        "area_holds": [],
        "cmdlets_accepted": [],
        "stage_d_event_ids": [],
    }
    _exceptions(bind, report)
    area_on = {a: _on(bind, f"feature_{a}_enabled") for a in AREAS}
    _hold_bindings(bind, area_on, report)
    if not any(area_on.values()):
        _hold_detached(bind, report)
    if area_on["infra_applications"] and _on(bind, "feature_infra_mgmt_cmdlets_enabled"):
        _accept_cmdlets(bind, report)
    _events(bind, report)
    part = json.dumps(report, ensure_ascii=False)
    updated = bind.execute(
        sa.text(
            "UPDATE upgrade_reports SET report = report || CAST(:p AS jsonb) WHERE version = :v"
        ),
        {"p": part, "v": VERSION},
    ).rowcount
    if not updated and (report["protection_exceptions"] or report["area_holds"]):
        bind.execute(
            sa.text(
                "INSERT INTO upgrade_reports (version, report, event_id) "
                "VALUES (:v, CAST(:p AS jsonb), NULL)"
            ),
            {"v": VERSION, "p": part},
        )


def _exceptions(bind: Any, report: dict[str, Any]) -> None:
    for old, (merged, area) in MERGED.items():
        if _setting(bind, old) is not False:
            continue  # absent or ON: the merged key (ON) is the same behaviour
        bind.execute(
            sa.text(
                "INSERT INTO protection_exceptions (key, area, from_key) VALUES (:k, :a, :f) "
                "ON CONFLICT DO NOTHING"
            ),
            {"k": merged, "a": area, "f": old},
        )
        report["protection_exceptions"].append({"key": merged, "area": area, "from_key": old})


def _hold_bindings(bind: Any, area_on: dict[str, bool], report: dict[str, Any]) -> None:
    rows = bind.execute(
        sa.text(
            "SELECT b.id, b.device_id, d.name AS device_name, b.template_id, "
            "b.resolved #>> '{template,requires,feature}' AS feature "
            "FROM template_bindings b JOIN devices d ON d.id = b.device_id "
            "WHERE b.schema = 2 AND b.state = 'active' ORDER BY b.id"
        )
    ).all()
    for r in rows:
        if r.feature not in AREAS or area_on[r.feature]:
            continue
        bind.execute(
            sa.text("UPDATE template_bindings SET state = 'paused' WHERE id = :b"), {"b": r.id}
        )
        bind.execute(
            sa.text(
                "INSERT INTO upgrade_records (kind, ref_id, reason) VALUES ('binding', :b, :r) "
                "ON CONFLICT DO NOTHING"
            ),
            {"b": r.id, "r": HELD},
        )
        report["area_holds"].append(
            {
                "kind": "link",
                "link_id": int(r.id),
                "device_id": int(r.device_id),
                "device_name": str(r.device_name),
                "template_id": str(r.template_id),
                "area": str(r.feature),
            }
        )


def _hold_detached(bind: Any, report: dict[str, Any]) -> None:
    rows = bind.execute(
        sa.text(
            "SELECT s.id, s.name, s.device_id, d.name AS device_name FROM sensors s "
            "JOIN devices d ON d.id = s.device_id "
            "WHERE s.enabled AND s.config ? 'detached_snapshot' "
            "AND jsonb_typeof(s.config->'detached_snapshot') = 'object' "
            "AND jsonb_typeof(s.config->'binding_id') IS DISTINCT FROM 'number' ORDER BY s.id"
        )
    ).all()
    for r in rows:
        bind.execute(sa.text("UPDATE sensors SET enabled = false WHERE id = :s"), {"s": r.id})
        bind.execute(
            sa.text(
                "INSERT INTO upgrade_records (kind, ref_id, reason) VALUES ('sensor', :s, :r) "
                "ON CONFLICT DO NOTHING"
            ),
            {"s": r.id, "r": HELD},
        )
        report["area_holds"].append(
            {
                "kind": "sensor",
                "sensor_id": int(r.id),
                "sensor_name": str(r.name),
                "device_id": int(r.device_id),
                "device_name": str(r.device_name),
            }
        )


def _accept_cmdlets(bind: Any, report: dict[str, Any]) -> None:
    if not bind.execute(sa.text("SELECT to_regclass('infra_exchange_orgs')")).scalar():
        return
    rows = bind.execute(
        sa.text(
            "SELECT DISTINCT b.device_id, d.enabled AS device_enabled FROM infra_exchange_orgs o "
            "JOIN template_bindings b ON b.id = o.binding_id "
            "JOIN devices d ON d.id = b.device_id WHERE o.cmdlets_opt_in ORDER BY b.device_id"
        )
    ).all()
    for r in rows:
        sid = bind.execute(
            sa.text(
                "SELECT id FROM sensors WHERE device_id = :d AND config->>'query' = :q "
                "AND config->>'source' = 'psrp' ORDER BY id LIMIT 1"
            ),
            {"d": r.device_id, "q": STATUS_QUERY},
        ).scalar()
        if sid is None:  # deleted by an admin: put it back, else option B would stop
            sid = bind.execute(
                sa.text(
                    "INSERT INTO sensors (device_id, name, type, config, interval_s, enabled, "
                    "status, status_message, state, sort_order, ack_comment, origin) VALUES "
                    "(:d, 'PowerShell collection', 'win_query', CAST(:c AS jsonb), 60, true, "
                    ":st, '', '{}', 0, '', 'auto') RETURNING id"
                ),
                {
                    "d": r.device_id,
                    "c": json.dumps({"binding_id": None, "query": STATUS_QUERY, "source": "psrp"}),
                    "st": "unknown" if r.device_enabled else "paused",
                },
            ).scalar()
            bind.execute(
                sa.text(
                    "INSERT INTO sensor_channels (sensor_id, key, unit, status, down_min) "
                    "VALUES (:s, 'ok', '', 'unknown', 1), (:s, 'duration_ms', 'ms', 'unknown', "
                    "NULL)"
                ),
                {"s": sid},
            )
            bind.execute(
                sa.text(
                    "INSERT INTO upgrade_records (kind, ref_id, reason) "
                    "VALUES ('created', :s, 'mgmt_cmdlets')"
                ),
                {"s": sid},
            )
        bind.execute(
            sa.text(
                "INSERT INTO sensor_risk_acceptances (sensor_id, risk, origin) "
                "VALUES (:s, 'mgmt_cmdlets', 'upgrade') ON CONFLICT DO NOTHING"
            ),
            {"s": sid},
        )
        bind.execute(
            sa.text(
                "INSERT INTO upgrade_records (kind, ref_id, reason) "
                "VALUES ('accepted', :s, 'mgmt_cmdlets') ON CONFLICT DO NOTHING"
            ),
            {"s": sid},
        )
        report["cmdlets_accepted"].append({"device_id": int(r.device_id), "sensor_id": int(sid)})


def _event(bind: Any, message: str, device_id: int | None = None) -> int:
    return int(
        bind.execute(
            sa.text(
                "INSERT INTO events (kind, device_id, message) VALUES ('system', :d, :m) "
                "RETURNING id"
            ),
            {"d": device_id, "m": message},
        ).scalar()
    )


def _events(bind: Any, report: dict[str, Any]) -> None:
    ids = report["stage_d_event_ids"]
    exc = report["protection_exceptions"]
    if exc:
        areas = ", ".join(f"{x['area']} ({x['from_key']})" for x in exc)
        ids.append(
            _event(
                bind,
                f"Upgrade to {VERSION}: the protections were merged (13 -> 8). {len(exc)} areas "
                f"keep the setting they had because it was turned off: {areas}. Nothing was "
                "started or stopped. Admins: see Settings > Protections.",
            )
        )
    by_device: dict[int, list[dict[str, Any]]] = {}
    for h in report["area_holds"]:
        by_device.setdefault(int(h["device_id"]), []).append(h)
    for device_id, holds in sorted(by_device.items()):
        links = sum(1 for h in holds if h["kind"] == "link")
        sensors = len(holds) - links
        what = " and ".join(
            p
            for p in (
                f"{links} template links" if links else "",
                f"{sensors} detached sensors" if sensors else "",
            )
            if p
        )
        ids.append(
            _event(
                bind,
                f"Upgrade to {VERSION}: the area switches were removed. {what} on "
                f"{holds[0]['device_name']} collected nothing in 1.10 (their area was off) and "
                "stay paused. Resume them to collect.",
                device_id,
            )
        )


# ------------------------------------------------------------------ downgrade
def _lost(bind: Any) -> list[str]:
    """What going back to 1.10 loses or weakens (empty: an exact downgrade loses nothing)."""
    if not bind.execute(sa.text("SELECT to_regclass('protection_exceptions')")).scalar():
        return []
    out: list[str] = []
    stored = bind.execute(
        sa.text("SELECT key, value FROM settings WHERE key = ANY(:k)"), {"k": list(MERGED_KEYS)}
    ).all()
    changed = [r.key for r in stored if r.value is not True]
    if changed:
        out.append(f"merged protections turned off ({', '.join(sorted(changed))})")
    have = {
        (r.key, r.area)
        for r in bind.execute(sa.text("SELECT key, area FROM protection_exceptions"))
    }
    ended = [
        old
        for old, (merged, area) in MERGED.items()
        if _setting(bind, old) is False and (merged, area) not in have
    ]
    if ended:
        out.append(
            "protection exceptions ended in 1.11 (1.10 would turn these protections off "
            f"again: {', '.join(ended)})"
        )
    user = int(
        bind.execute(
            sa.text("SELECT count(*) FROM sensor_risk_acceptances WHERE origin = 'user'")
        ).scalar_one()
    )
    withdrawn = int(
        bind.execute(
            sa.text(
                "SELECT count(*) FROM upgrade_records r WHERE r.kind = 'accepted' AND NOT EXISTS "
                "(SELECT 1 FROM sensor_risk_acceptances a WHERE a.sensor_id = r.ref_id)"
            )
        ).scalar_one()
    )
    if user or withdrawn:
        out.append(f"management cmdlet acceptances changed in 1.11 ({user} given, {withdrawn} "
                   "withdrawn)")  # fmt: skip
    return out


def downgrade() -> None:
    bind = op.get_bind()
    lost = _lost(bind)
    if lost and os.environ.get("NETMON_FORCE_DOWNGRADE") != "1":
        raise RuntimeError(
            "0053 downgrade refused: going back to 1.10 loses what 1.11 changed: "
            + "; ".join(lost)
            + ". 1.10 then uses its own switches and protections exactly as they were before "
            "the upgrade. Set NETMON_FORCE_DOWNGRADE=1 to downgrade."
        )
    if bind.execute(sa.text("SELECT to_regclass('upgrade_records')")).scalar():
        bind.execute(
            sa.text(
                "UPDATE template_bindings SET state = 'active' WHERE state = 'paused' AND id IN "
                "(SELECT ref_id FROM upgrade_records WHERE kind = 'binding')"
            )
        )
        bind.execute(
            sa.text(
                "UPDATE sensors SET enabled = true WHERE NOT enabled AND id IN "
                "(SELECT ref_id FROM upgrade_records WHERE kind = 'sensor')"
            )
        )
        bind.execute(
            sa.text(
                "DELETE FROM sensors WHERE id IN "
                "(SELECT ref_id FROM upgrade_records WHERE kind = 'created')"
            )
        )
    if bind.execute(sa.text("SELECT to_regclass('upgrade_reports')")).scalar():
        bind.execute(
            sa.text(
                "DELETE FROM events WHERE id IN (SELECT jsonb_array_elements_text("
                "report->'stage_d_event_ids')::bigint FROM upgrade_reports WHERE version = :v "
                "AND jsonb_typeof(report->'stage_d_event_ids') = 'array')"
            ),
            {"v": VERSION},
        )
        bind.execute(
            sa.text(
                "UPDATE upgrade_reports SET report = (report - 'area_holds' - 'cmdlets_accepted' "
                "- 'stage_d_event_ids') || '{\"protection_exceptions\": []}'::jsonb "
                "WHERE version = :v"
            ),
            {"v": VERSION},
        )
    bind.execute(sa.text("DELETE FROM settings WHERE key = ANY(:k)"), {"k": list(MERGED_KEYS)})
    for stmt in DOWNGRADE:
        op.execute(sa.text(stmt))
