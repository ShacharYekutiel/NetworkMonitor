"""[infra-S3] S3-08 Windows servers (data-model § `infra_winrm_hosts`; api.md `WinrmHost`).

- **Row lifecycle**: one row per device with a `winrm` binding — created with its first `winrm`
  binding (`binding_created`), deleted with its last (`binding_deleted`); the device's delete
  cascades.
- **Report store**: the shared privilege rules (`netmon.infra.privileges.store`, source
  `WINRM`, keyed by device) plus the OS facts, the account kind and the notes the check reports
  (`apply_report`, `apply_result` for the F0 writer).
- **`WinrmHost` out**: a page of hosts in one statement (device, acceptance user, the
  `windows_server` binding and its `uptime` / `pending_reboot` sensors for the header fields:
  `last_boot`, `uptime_s`, `pending_reboot`), plus one statement for the page's collection
  states and their credential labels. Never the username or a secret."""

from __future__ import annotations

import base64
import json
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import text

from netmon.infra.privileges import state as pstate
from netmon.infra.privileges import store

SRC = pstate.WINRM
SERVER_TEMPLATE = "windows_server"
NOTES = ("uac_filtered",)
ACCOUNT_KINDS = ("domain", "local", "service")
REBOOT_REASONS = ("component_servicing", "windows_update", "file_rename_operations")
STATES = ("blocked", "excess", "unknown")
# a binding with at least one `winrm` query (its snapshot's sources)
WINRM_BINDING_SQL = (
    "EXISTS (SELECT 1 FROM jsonb_array_elements(COALESCE(b.resolved->'queries', '[]'::jsonb)) q "
    "WHERE q->>'source' = 'winrm')"
)


def is_winrm(resolved: Mapping[str, Any] | None) -> bool:
    from netmon.infra.bindings import resolve

    return "winrm" in resolve.sources(resolved or {})


# ---------------------------------------------------------------- lifecycle
async def binding_created(session: Any, b: Any) -> None:
    """The first `winrm` binding of a device creates its row (later ones keep it)."""
    if is_winrm(b.resolved):
        await session.execute(
            text(
                "INSERT INTO infra_winrm_hosts (device_id) VALUES (:d) "
                "ON CONFLICT (device_id) DO NOTHING"
            ),
            {"d": b.device_id},
        )


async def binding_deleted(session: Any, device_id: int, binding_id: int) -> None:
    """The last `winrm` binding of a device (`binding_id` is going) deletes its row."""
    await session.execute(
        text(
            "DELETE FROM infra_winrm_hosts h WHERE h.device_id = :d AND NOT EXISTS ("  # noqa: S608
            "SELECT 1 FROM template_bindings b WHERE b.device_id = :d AND b.id <> :b "
            f"AND {WINRM_BINDING_SQL})"
        ),
        {"d": device_id, "b": binding_id},
    )


# ---------------------------------------------------------------- report store
def extra_of(rep: Mapping[str, Any]) -> dict[str, Any]:
    """The `infra_winrm_hosts` columns a report carries (absent keys leave the stored value)."""
    out: dict[str, Any] = {"privilege_notes": [n for n in rep.get("notes") or [] if n in NOTES]}
    acc = rep.get("account")
    kind = acc.get("kind") if isinstance(acc, Mapping) else rep.get("account_kind")
    if kind in ACCOUNT_KINDS:
        out["account_kind"] = kind
    about = rep.get("about")
    if isinstance(about, Mapping):
        if about.get("caption"):
            out["os_caption"] = str(about["caption"])[:256]
        if about.get("version"):
            out["os_version"] = str(about["version"])[:64]
        if about.get("product_type") in (1, 2, 3):
            out["product_type"] = int(about["product_type"])
    return out


async def has_row(session: Any, device_id: int) -> bool:
    return (
        await session.execute(
            text("SELECT 1 FROM infra_winrm_hosts WHERE device_id = :d"), {"d": device_id}
        )
    ).first() is not None


async def apply_report(session: Any, rt: Any, dev: Any, rep: Mapping[str, Any]) -> dict[str, Any]:
    """Store a check's report on the device's row (none: the device has no `winrm` binding any
    more — nothing is stored)."""
    if not await has_row(session, dev.id):
        return {"blocking": False, "warnings_changed": False}
    return await store.apply_report(session, rt, SRC, dev.id, dev, rep, extra_of(rep))


async def apply_result(session: Any, rt: Any, dev: Any, res: Any) -> bool:
    """F0 writer hook for a `winrm` result: whether the device's warning mark changed."""
    rep = dict(((res.facts or {}).get("privileges")) or {})
    if not rep.get("checked"):
        return False
    rep.pop("checked", None)
    out = await apply_report(session, rt, dev, rep)
    return bool(out["warnings_changed"])


# ---------------------------------------------------------------- WinrmHost out
def encode_cursor(name: str, device_id: int) -> str:
    raw = json.dumps([name, device_id]).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_cursor(cursor: str) -> tuple[str, int]:
    from netmon.api.errors import ApiError

    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
        name, did = json.loads(raw)
        return str(name), int(did)
    except Exception:  # noqa: BLE001
        raise ApiError(400, "invalid_cursor", "Malformed cursor") from None


PAGE_SQL = f"""
SELECT h.*, d.name AS device_name, u.username AS accepted_by_name,
       wb.id AS wb_id, wb.resolved AS wb_resolved, wb.detected_version AS wb_version,
       wb.version_status AS wb_status, wb.detected_facts AS wb_facts,
       up.status AS up_status, up.enabled AS up_enabled, up.last_check_at AS up_at,
       up.value AS up_value,
       pr.status AS pr_status, pr.enabled AS pr_enabled, pr.last_check_at AS pr_at,
       pr.ch AS pr_channels
FROM infra_winrm_hosts h
JOIN devices d ON d.id = h.device_id
LEFT JOIN users u ON u.id = h.risk_accepted_by
LEFT JOIN LATERAL (
    SELECT b.id, b.resolved, b.detected_version, b.version_status, b.detected_facts
    FROM template_bindings b
    WHERE b.device_id = h.device_id AND b.template_id = '{SERVER_TEMPLATE}'
    ORDER BY b.id LIMIT 1) wb ON true
LEFT JOIN LATERAL (
    SELECT s.status, s.enabled, s.last_check_at, c.last_value AS value
    FROM sensors s JOIN sensor_channels c ON c.sensor_id = s.id AND c.key = 'uptime'
    WHERE wb.id IS NOT NULL AND s.device_id = h.device_id
      AND s.config->>'binding_id' = wb.id::text AND s.config->>'sensor' = 'uptime'
    ORDER BY s.id LIMIT 1) up ON true
LEFT JOIN LATERAL (
    SELECT s.status, s.enabled, s.last_check_at,
           jsonb_object_agg(c.key, c.last_value) AS ch
    FROM sensors s JOIN sensor_channels c ON c.sensor_id = s.id
    WHERE wb.id IS NOT NULL AND s.device_id = h.device_id
      AND s.config->>'binding_id' = wb.id::text AND s.config->>'sensor' = 'pending_reboot'
    GROUP BY s.id ORDER BY s.id LIMIT 1) pr ON true
"""  # noqa: S608 - code constants only


def _usable(status: Any, enabled: Any, at: Any, value: Any) -> bool:
    """A header sensor counts while enabled, collected and neither paused nor unknown."""
    return (
        bool(enabled)
        and status not in (None, "paused", "unknown")
        and at is not None
        and (value is not None)
    )


def header_fields(r: Any, now: datetime) -> dict[str, Any]:
    """`last_boot`, `uptime_s`, `pending_reboot` of one page row (api.md `WinrmHost`)."""
    from netmon.services.serialize import iso

    last_boot = uptime = None
    if _usable(r.up_status, r.up_enabled, r.up_at, r.up_value):
        boot = r.up_at - timedelta(seconds=float(r.up_value))
        last_boot = iso(boot)
        uptime = max(0, int((now - boot).total_seconds()))
    pending = None
    ch = dict(r.pr_channels or {})
    if _usable(r.pr_status, r.pr_enabled, r.pr_at, ch.get("pending")):
        pending = {
            "pending": float(ch["pending"]) >= 1,
            "reasons": [k for k in REBOOT_REASONS if (ch.get(k) or 0) >= 1],
            "checked_at": iso(r.pr_at),
        }
    return {"last_boot": last_boot, "uptime_s": uptime, "pending_reboot": pending}


async def page(
    session: Any,
    rt: Any,
    *,
    admin: bool,
    device_ids: Sequence[int] | None = None,
    q: str | None = None,
    state: str | None = None,
    after: tuple[str, int] | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    """`WinrmHost[]` ordered by device name, id: one statement for the rows and their header
    fields, one for the page's collection states (with the protection setting and the support
    context read once)."""
    from netmon.services import settings as settings_svc

    protection = bool(await settings_svc.get(session, SRC.protection_key))
    where: list[str] = []
    params: dict[str, Any] = {"n": limit}
    if device_ids is not None:
        where.append("h.device_id = ANY(:ids)")
        params["ids"] = list(device_ids)
    if q:
        where.append("(d.name ILIKE :q OR d.host ILIKE :q)")
        params["q"] = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    if state == "excess":
        where.append("h.privilege_state = 'excess'")
    elif state == "unknown":
        where.append("h.privilege_state = 'unknown'")
    elif state == "blocked":
        if not protection:
            return []
        where.append(
            "h.privilege_state = 'excess' AND h.risk_accepted_digest IS DISTINCT FROM "
            "h.privileges_digest"
        )
    if after is not None:
        where.append("(d.name, d.id) > (:an, :ai)")
        params["an"], params["ai"] = after
    sql = PAGE_SQL + (" WHERE " + " AND ".join(where) if where else "")
    sql += " ORDER BY d.name, d.id LIMIT :n"
    rows = (await session.execute(text(sql), params)).all()
    return await _out(session, rt, rows, admin=admin, protection=protection)


async def _out(
    session: Any, rt: Any, rows: Sequence[Any], *, admin: bool, protection: bool
) -> list[dict[str, Any]]:
    from netmon.infra import credentials as cr
    from netmon.infra import texts
    from netmon.infra.bindings import version as ver
    from netmon.infra.servers import servers_on
    from netmon.infra.storage.sources import privileges_out
    from netmon.services.serialize import iso

    if not rows:
        return []
    now = rt.clock.now()
    states = {
        int(s.device_id): s
        for s in (
            await session.execute(
                text(
                    "SELECT * FROM infra_collection_state WHERE source = 'winrm' "
                    "AND device_id = ANY(:ids)"
                ),
                {"ids": [int(r.device_id) for r in rows]},
            )
        ).all()
    }
    labels = await cr.credential_labels(
        session, {s.credential_ref for s in states.values()} - {None}
    )
    sctx = await ver.support_ctx(session, now) if any(r.wb_id for r in rows) else None
    out = []
    for r in rows:
        rep = {
            "state": r.privilege_state,
            "method": r.privilege_method,
            "excess": r.privileges_excess or [],
            "digest": r.privileges_digest,
            "checked_at": iso(r.privileges_checked_at),
            "notes": r.privilege_notes or [],
        }
        accepted = r.risk_accepted_digest
        blocking_now = pstate.blocking(rep, accepted, protection)
        st = states.get(int(r.device_id))
        status = support = None
        if r.wb_id is not None and sctx is not None:
            status, support = ver.support_view(
                r.wb_resolved or {}, r.wb_version, r.wb_status, sctx, facts=r.wb_facts
            )
        out.append(
            {
                "device_id": int(r.device_id),
                "device_name": r.device_name,
                "os": {
                    "caption": r.os_caption,
                    "version": r.os_version,
                    "product_type": r.product_type,
                },
                **header_fields(r, now),
                "version_status": status,
                "support": support,
                "account_kind": r.account_kind,
                "privileges": privileges_out(rep, blocking_now, admin),
                "risk": {
                    "accepted": accepted is not None,
                    "accepted_at": iso(r.risk_accepted_at),
                    "accepted_by": r.accepted_by_name,
                    "digest": accepted,
                    "current": accepted is not None and accepted == rep["digest"],
                },
                "stale": not servers_on(rt) or st is None or st.state != "ok" or blocking_now,
                "collection": (
                    texts.state_out(st._mapping, labels, now=now)  # noqa: SLF001
                    if st is not None
                    else None
                ),
            }
        )
    return out


async def one(session: Any, rt: Any, device_id: int, *, admin: bool) -> dict[str, Any] | None:
    items = await page(session, rt, admin=admin, device_ids=[device_id], limit=1)
    return items[0] if items else None
