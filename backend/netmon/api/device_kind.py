"""[1.11 stage B] The one device-kind field (owner decision H8; `netmon.links.kind`):
`GET /api/devices/{id}/kind` (viewer) and `PUT /api/devices/{id}/kind` (admin). Additive: the
`Device` object is unchanged (the kind is read here)."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict

from netmon.api.deps import DB, RT, Admin, Audit, Viewer
from netmon.api.errors import not_found
from netmon.links import kind as kind_svc
from netmon.models import Device

router = APIRouter()

Kind = Literal[
    "router", "switch", "access_point", "firewall", "printer", "nas", "server", "workstation",
    "hypervisor", "vm", "storage", "bmc", "service", "unknown",
]  # fmt: skip


class KindIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # null = give the kind back to discovery
    kind: Kind | None


async def _device(session: Any, device_id: int) -> Device:
    d = await session.get(Device, device_id)
    if d is None:
        raise not_found("Device")
    return d


# ---------------------------------------------------------------- device kind
@router.get("/api/devices/{device_id}/kind")
async def get_kind(device_id: int, _: Viewer, session: DB) -> dict[str, Any]:
    return kind_svc.view(await _device(session, device_id))


@router.put("/api/devices/{device_id}/kind")
async def put_kind(
    device_id: int, body: KindIn, _: Admin, rt: RT, session: DB, ctx: Audit
) -> dict[str, Any]:
    from netmon.api.devices import device_entity
    from netmon.services import audit

    d = await _device(session, device_id)
    before_class = (d.identity or {}).get("device_class") if d.identity else None
    if body.kind is None:
        changes = kind_svc.set_discovery(d)
    else:
        changes = kind_svc.set_manual(d, body.kind)
    if changes:
        await audit.record(session, ctx, "device.update", device_entity(d), changes)
    await session.commit()
    await session.refresh(d)
    out = kind_svc.view(d)
    if changes:
        if rt.scheduler:
            await rt.scheduler.reload_device(d.id)
        after_class = (d.identity or {}).get("device_class") if d.identity else None
        if after_class != before_class and rt.ports is not None:
            rt.ports.mark_due(d.id)  # the port / ARP eligibility follows the class (auto)
        rt.config_changed("device", d.id, "updated")
    return out
