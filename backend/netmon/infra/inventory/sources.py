"""[infra-S1] Feature gate of every [infra-S1] route, and what a device shows of the vSphere
inventory (api.md § [infra-S1] Type changes, `Device`):

- `infra_source` — on a device linked to an inventory object (a promoted VM, a host device);
- `infra_warnings` — the vCenter device's permanent privilege mark (data-model
  § `infra_vsphere_sources`, owner decision 4).

Both keys are present only when they carry something and only while `infra_virtualization` is
ON (OFF: the device object is exactly today's, and no query is made)."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from sqlalchemy import text

from netmon.services.features import feature_error

FEATURE = "infra_virtualization"
WARNING_ORDER = ("excess_privileges_accepted", "excess_privileges", "privileges_unknown")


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
def warning_of(
    state: str | None, digest: str | None, accepted: str | None, block_switch: bool
) -> str | None:
    """The mark one vSphere source puts on its device:
    - `excess` with an acceptance in force (accepted digest = current digest) →
      `excess_privileges_accepted`;
    - `excess`, not accepted, the protection OFF (collection runs anyway) → `excess_privileges`;
    - `excess`, not accepted, the protection ON → none (collection is blocked; the
      collection-status sensor says so);
    - `unknown` → `privileges_unknown`; anything else → none."""
    if state == "unknown":
        return "privileges_unknown"
    if state != "excess":
        return None
    if digest is not None and accepted == digest:
        return "excess_privileges_accepted"
    return None if block_switch else "excess_privileges"


def sort_warnings(marks: Iterable[str]) -> list[str]:
    found = set(marks)
    return [w for w in WARNING_ORDER if w in found]


# ------------------------------------------------------------------ device keys
def _iso(dt: Any) -> str | None:
    from netmon.services.serialize import iso

    return iso(dt)


async def device_extras(session: Any, rt: Any, device_ids: list[int]) -> dict[int, dict[str, Any]]:
    """device id → the [infra-S1] keys to add to its `Device` object (only devices that have
    one). Two statements for any number of devices (none while the feature is OFF)."""
    if not device_ids or not vsphere_on(rt):
        return {}
    out: dict[int, dict[str, Any]] = {}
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
    marks = (
        await session.execute(
            text(
                "SELECT b.device_id, s.privilege_state, s.privileges_digest, "
                "s.risk_accepted_digest FROM infra_vsphere_sources s "
                "JOIN template_bindings b ON b.id = s.binding_id "
                "WHERE b.device_id = ANY(:ids) AND s.privilege_state IN ('excess', 'unknown')"
            ),
            {"ids": list(device_ids)},
        )
    ).all()
    if marks:
        from netmon.services import settings as settings_svc

        switch = bool(await settings_svc.get(session, "infra_vsphere_block_excess_privileges"))
        per: dict[int, set[str]] = {}
        for m in marks:
            w = warning_of(m.privilege_state, m.privileges_digest, m.risk_accepted_digest, switch)
            if w is not None:
                per.setdefault(int(m.device_id), set()).add(w)
        for did, ws in per.items():
            out.setdefault(did, {})["infra_warnings"] = sort_warnings(ws)
    return out
