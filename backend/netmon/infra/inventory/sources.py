"""[infra-S1] Feature gate of every [infra-S1] route, and what a device shows of the vSphere
inventory (api.md § [infra-S1] Type changes, `Device`):

- `infra_source` — on a device linked to an inventory object (a promoted VM, a host device);
- `infra_warnings` — the vCenter device's permanent privilege mark (data-model
  § `infra_vsphere_sources`, owner decision 4).

Both keys are present only when they carry something and only while `infra_virtualization` is
ON (OFF: the device object is exactly today's, and no query is made)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sqlalchemy import text

from netmon.infra.privileges import state as _state
from netmon.services.features import feature_error

FEATURE = "infra_virtualization"
WARNING_ORDER = _state.WARNING_ORDER


# ------------------------------------------------------------------ feature gate
def vsphere_on(rt: Any) -> bool:
    features = getattr(rt, "features", None)
    return bool(features is not None and features.enabled(FEATURE))


def require_vsphere(rt: Any) -> None:
    """`409 feature_disabled` with `details: [{"feature": "infra_virtualization"}]` while the
    feature is OFF (every [infra-S1] endpoint, whatever the other infra areas)."""
    if not vsphere_on(rt):
        raise feature_error(FEATURE)


# ------------------------------------------------------------------ warning marks (pure)
# [infra-S2] S2-07: the rules live in the shared `netmon.infra.privileges.state` (S1 behaviour
# unchanged); the names stay importable from here
warning_of = _state.warning_of
sort_warnings = _state.sort_warnings


# ------------------------------------------------------------------ device keys
def _iso(dt: Any) -> str | None:
    from netmon.services.serialize import iso

    return iso(dt)


async def device_extras(session: Any, rt: Any, device_ids: list[int]) -> dict[int, dict[str, Any]]:
    """device id → the [infra-S1] keys to add to its `Device` object (only devices that have
    one). Two statements for any number of devices (none while the feature is OFF)."""
    if not device_ids:
        return {}
    out: dict[int, dict[str, Any]] = {}
    if not vsphere_on(rt):  # [infra-S2] the marks of storage sources (S2-07) still apply
        for did, ws in (await _warnings(session, list(device_ids), rt)).items():
            out.setdefault(did, {})["infra_warnings"] = ws
        return out
    rows = await session.execute(
        text(
            "SELECT o.device_id, o.id, o.binding_id, o.source_device_id, sd.name AS source_name, "
            "o.type, o.ref, o.deleted_at FROM infra_objects o "
            "JOIN devices sd ON sd.id = o.source_device_id "
            "WHERE o.device_id = ANY(:ids) AND o.type IN ('vm', 'host')"
        ),
        {"ids": list(device_ids)},
    )
    for r in rows:
        out.setdefault(int(r.device_id), {})["infra_source"] = {
            "binding_id": int(r.binding_id),
            "source_device_id": int(r.source_device_id),
            "source_name": r.source_name,
            "object_id": int(r.id),
            "type": r.type,
            "ref": r.ref,
            "exists": r.deleted_at is None,
            "deleted_at": _iso(r.deleted_at),
        }
    for did, ws in (await _warnings(session, list(device_ids), rt)).items():
        out.setdefault(did, {})["infra_warnings"] = ws
    return out


async def _warnings(
    session: Any, device_ids: list[int] | None, rt: Any = None
) -> dict[int, list[str]]:
    """device id → its non-empty warning list (`device_ids` None: every device). One statement
    over every source table whose feature is ON ([infra-S2] S2-07: vSphere and storage sources,
    one `UNION ALL`); `rt` None: the vSphere table only."""
    from netmon.infra.privileges import store

    if rt is None:
        return await store.warnings(session, [_state.VSPHERE], device_ids)
    return await store.device_warnings(session, rt, device_ids)


async def tree_warnings(session: Any, rt: Any) -> dict[int, list[str]]:
    """[S1-07c] `TreeDevice.infra_warnings` of `GET /api/tree`: device id → non-empty list, for
    every device in one statement; `{}` without a query while the feature is OFF. Live tree
    frames never carry the list: a change of it (a privilege check or an acceptance, S1-09)
    sends the existing `config.changed` device frame, which makes the tree reload.

    [1.11 stage D] the area toggles are removed: no statement while no infrastructure is in
    use (`infra_in_use`, read in memory), so a network-only tree is byte-identical as before."""
    from netmon.infra.bindings.service import infra_in_use

    if not infra_in_use(rt):
        return {}
    return await _warnings(session, None, rt)


# ------------------------------------------------------------------ [S1-09] privilege state
async def source_row(session: Any, binding_id: int) -> Any:
    return (
        await session.execute(
            text("SELECT * FROM infra_vsphere_sources WHERE binding_id = :b"), {"b": binding_id}
        )
    ).first()


async def apply_report(
    session: Any, rt: Any, binding_id: int, dev: Any, rep: dict[str, Any]
) -> dict[str, Any]:
    """Store a privilege check's report on the source row (data-model § `infra_vsphere_sources`
    "Privilege check and the block"); [infra-S2] S2-07: the shared rules and statement
    (`netmon.infra.privileges.store.apply_report`), behaviour unchanged. Returns
    `{"blocking", "warnings_changed"}` for the caller's after-commit work."""
    from netmon.infra.privileges import store

    return await store.apply_report(session, rt, _state.VSPHERE, binding_id, dev, rep)


def _as_report(row: Any) -> dict[str, Any]:
    return {
        "state": row.privilege_state,
        "digest": row.privileges_digest,
        "excess": row.privileges_excess or [],
    }


ABOUT_SOURCES = ("vmware_vcenter", "vmware_esxi_host")


async def apply_about(session: Any, res: Any) -> None:
    """Every successful `about` row of a vSphere source binding (a vCenter, a standalone ESXi
    host; not a host collected through its vCenter) keeps `infra_vsphere_sources.api_type` and
    the binding's `detected_facts.build` current (api.md `VsphereSource.api_type` / `build`).
    Writes only when a value changed (`IS DISTINCT FROM`)."""
    for q in res.results or []:
        rows = list(getattr(q, "rows", None) or [])
        if getattr(q, "status", None) != "ok" or not rows or "api_type" not in rows[0]:
            continue
        row = rows[0]
        api_type = str(row.get("api_type") or "") or None
        build = str(row.get("build") or "") or None
        p = {"b": int(q.binding_id), "t": api_type, "bd": build, "k": list(ABOUT_SOURCES)}
        await session.execute(
            text(
                "INSERT INTO infra_vsphere_sources AS s (binding_id, api_type) "
                "SELECT b.id, CAST(:t AS text) FROM template_bindings b WHERE b.id = :b "
                "AND b.via_binding_id IS NULL AND b.template_id = ANY(:k) "
                "ON CONFLICT (binding_id) DO UPDATE SET api_type = EXCLUDED.api_type "
                "WHERE s.api_type IS DISTINCT FROM EXCLUDED.api_type"
            ),
            p,
        )
        await session.execute(
            text(
                "UPDATE template_bindings SET detected_facts = COALESCE(detected_facts, "
                "'{}'::jsonb) || jsonb_build_object('build', CAST(:bd AS text)) "
                "WHERE id = :b AND via_binding_id IS NULL AND template_id = ANY(:k) "
                "AND (detected_facts ->> 'build') IS DISTINCT FROM CAST(:bd AS text)"
            ),
            {k: p[k] for k in ("b", "bd", "k")},
        )


async def apply_result(session: Any, rt: Any, dev: Any, res: Any) -> bool:
    """The F0 writer's hook for a `vsphere` result: the `about` row (`apply_about`), and
    `facts["privileges"]` with a check that ran now. Returns whether the device's warning mark
    changed (→ `config.changed`)."""
    await apply_about(session, res)
    rep = dict(((res.facts or {}).get("privileges")) or {})
    if not rep.get("checked"):
        return False
    rep.pop("checked", None)
    from netmon.infra.inventory.writer import binding_of

    bid = await binding_of(session, dev.id)
    if bid is None:
        return False
    out = await apply_report(session, rt, bid, dev, rep)
    return bool(out["warnings_changed"])


def message_l10n(rep: Mapping[str, Any]) -> dict[str, str]:
    state = rep.get("state")
    if state == "excess":
        ids = [str(e.get("privilege")) for e in rep.get("excess") or []]
        shown = ", ".join(ids[:5]) + ("…" if len(ids) > 5 else "")
        return {
            "en": f"The account has {len(ids)} privileges beyond read: {shown}",
            "he": f"לחשבון יש {len(ids)} הרשאות מעבר לקריאה: {shown}",
        }
    if state == "unknown":
        return {
            "en": "Privileges could not be read on this version",
            "he": "לא ניתן לקרוא את ההרשאות בגרסה זו",
        }
    if state == "read_only":
        return {"en": "The account has read rights only", "he": "לחשבון הרשאות קריאה בלבד"}
    return {"en": "Privileges not checked yet", "he": "ההרשאות עוד לא נבדקו"}


def privileges_out(
    rep: Mapping[str, Any], blocking_now: bool, admin: bool = True
) -> dict[str, Any]:
    """api.md `PrivilegeReport` (`excess` only for admins)."""
    return {
        "state": rep.get("state") or "not_checked",
        "method": rep.get("method"),
        "excess": list(rep.get("excess") or []) if admin else [],
        "digest": rep.get("digest"),
        "checked_at": rep.get("checked_at"),
        "blocking": bool(blocking_now),
        "message_l10n": message_l10n(rep),
        "notes": [],  # [infra-S2] PrivilegeReport.notes: storage only (`broad_read`)
    }


# ------------------------------------------------------------------ VsphereSource
VSPHERE_TEMPLATES = ("vmware_vcenter", "vmware_esxi_host")


async def vsphere_binding(session: Any, binding_id: int) -> Any:
    """The binding of an [infra-S1] `{binding_id}` path: `404` when missing, `422
    not_vsphere_binding` when not a `vmware_vcenter` / standalone `vmware_esxi_host` one."""
    from netmon.api.errors import ApiError, not_found
    from netmon.infra.inventory import locks
    from netmon.models.infra import TemplateBinding

    # [infra-S1] QA D1: every /api/infra/vsphere/{id} route takes the source's lock first (a
    # binding delete waits for it; a deleted one is 404)
    await locks.lock_binding_roots(session, [binding_id])
    b = await session.get(TemplateBinding, binding_id, populate_existing=True)
    if b is None:
        raise not_found("Binding")
    if b.template_id not in VSPHERE_TEMPLATES or b.via_binding_id is not None:
        raise ApiError(
            422,
            "not_vsphere_binding",
            "Not a vCenter or standalone ESXi binding",
            [{"binding_id": binding_id}],
        )
    return b


async def vsphere_source_out(
    session: Any, rt: Any, b: Any, *, admin: bool = True
) -> dict[str, Any]:
    """api.md `VsphereSource` of one binding (S1-09 / S1-10)."""
    from netmon.infra import credentials as cr
    from netmon.infra import texts
    from netmon.infra.vsphere import privileges
    from netmon.models import Device
    from netmon.services import settings as settings_svc
    from netmon.services.serialize import iso

    src = await source_row(session, b.id)
    dev = await session.get(Device, b.device_id)
    protection = bool(await settings_svc.get(session, "infra_vsphere_block_excess_privileges"))
    host_cap = int(await settings_svc.get(session, "infra_vsphere_host_device_cap"))
    promote_cap = int(await settings_svc.get(session, "infra_vm_autopromote_cap"))
    agg = (
        await session.execute(
            text(
                "SELECT count(*) FILTER (WHERE type = 'host' AND device_id IS NOT NULL) AS hosts, "
                "count(*) FILTER (WHERE type = 'host' AND device_id IS NOT NULL "
                "AND deleted_at IS NOT NULL) AS removed_hosts, "
                "count(*) FILTER (WHERE type = 'vm' AND device_id IS NOT NULL) AS promoted "
                "FROM infra_objects WHERE binding_id = :b"
            ),
            {"b": b.id},
        )
    ).one()
    state = (
        await session.execute(
            text(
                "SELECT * FROM infra_collection_state WHERE device_id = :d AND source = 'vsphere'"
            ),
            {"d": b.device_id},
        )
    ).first()
    rep: dict[str, Any] = (
        {
            "state": src.privilege_state,
            "method": src.privilege_method,
            "excess": src.privileges_excess or [],
            "digest": src.privileges_digest,
            "checked_at": iso(src.privileges_checked_at),
        }
        if src is not None
        else {"state": "not_checked", "method": None, "excess": [], "digest": None}
    )
    accepted = src.risk_accepted_digest if src is not None else None
    by = None
    if src is not None and src.risk_accepted_by is not None:
        by = (
            await session.execute(
                text("SELECT username FROM users WHERE id = :u"), {"u": src.risk_accepted_by}
            )
        ).scalar_one_or_none()
    group_name = None
    if src is not None and src.hosts_group_id is not None:
        group_name = (
            await session.execute(
                text("SELECT name FROM groups WHERE id = :g"), {"g": src.hosts_group_id}
            )
        ).scalar_one_or_none()
    counts = dict((src.inventory_counts if src is not None else None) or {})
    collection = None
    if state is not None:
        labels = await cr.credential_labels(session, {state.credential_ref} - {None})
        collection = texts.state_out(state._mapping, labels, now=rt.clock.now())  # noqa: SLF001
    blocking_now = privileges.blocking(rep, accepted, protection)
    facts = b.detected_facts or {}
    from netmon.infra.inventory import hosts

    host_plan = await hosts.preview(session, b.id)
    from netmon.infra.bindings import version as ver

    # ESXi finding 5: `support` as on every other source (api.md `Binding.support`), and the
    # version status computed at read time with it (a stored status goes stale with the date)
    sctx = await ver.support_ctx(session, rt.clock.now())
    status, support = ver.support_view(
        b.resolved or {}, b.detected_version, b.version_status, sctx, facts=b.detected_facts
    )
    return {
        "binding_id": b.id,
        "device_id": b.device_id,
        "device_name": dev.name if dev is not None else "",
        "api_type": src.api_type if src is not None else None,
        "version": b.detected_version,
        "build": facts.get("build") if isinstance(facts, dict) else None,
        "version_status": status,
        "support": support,
        "privileges": privileges_out(rep, blocking_now, admin),
        "risk": {
            "accepted": accepted is not None,
            "accepted_at": iso(src.risk_accepted_at) if src is not None else None,
            "accepted_by": by,
            "digest": accepted,
            "current": accepted is not None and accepted == rep.get("digest"),
        },
        "hosts": {
            "confirmed": src is not None and src.hosts_confirmed_at is not None,
            "group_id": src.hosts_group_id if src is not None else None,
            "group_name": group_name,
            "auto_add": bool(src.hosts_auto_add) if src is not None else True,
            "devices": int(agg.hosts),
            "not_added_limit": host_plan.out()["over_cap"],
            "needs_decision": hosts.needs_decision(host_plan),
            "removed_with_device": int(agg.removed_hosts),
            "cap": host_cap,
        },
        "counts": {
            **{
                k: int(counts.get(k, 0)) for k in ("vm", "template", "host", "cluster", "datastore")
            },
            "removed_vm": int(counts.get("removed_vm", 0)),
            "removed_template": int(counts.get("removed_template", 0)),
            "promoted_vm": int(agg.promoted),
        },
        "promote_cap": promote_cap,
        "stale": (not vsphere_on(rt) or state is None or state.state != "ok" or blocking_now),
        "last_update_at": iso(src.last_update_at) if src is not None else None,
        "collection": collection,
    }
