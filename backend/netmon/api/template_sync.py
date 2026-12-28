"""[idea-S5] Keep a device template in sync (api.md "[idea-S5] Keep a device template in sync").
Admin only. No toggle: nothing happens until an admin turns sync on for a (device, template),
from a preview of what it would do; with sync OFF the device is exactly as before.

- `GET    /api/devices/{id}/template-sync`: the templates applied to the device (its sensors'
  origin) and those kept in sync, each with its state, last result and the sensors marked "new"
  or "missing".
- `POST   /api/devices/{id}/template-sync/{template_id}/preview`: what a sync would do now
  (read-only: SNMP gets / walks only; nothing is written).
- `PUT    /api/devices/{id}/template-sync/{template_id}` `{enabled, ignored?}`: ON runs the first
  sync at once (the preview's changes); OFF stops syncing (nothing is deleted or resumed).
- `POST   /api/devices/{id}/template-sync/{template_id}/run`: sync now (while ON).
- `POST   /api/devices/{id}/template-sync/{template_id}/acknowledge`: clear the "new" marks."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from netmon.api.deps import DB, RT, Admin, Audit, require_admin
from netmon.api.errors import ApiError, not_found
from netmon.models import Device, DeviceTemplateSync, Sensor
from netmon.services import audit
from netmon.services import template_sync as ts
from netmon.services.serialize import iso

router = APIRouter(dependencies=[Depends(require_admin)])
TEMPLATE_ID = r"^[a-z0-9][a-z0-9_.-]{0,63}$"


class SyncPut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool
    # identity keys (as the preview lists them) the sync must never add
    ignored: list[list[Any]] | None = Field(default=None, max_length=10_000)


async def _device(session: Any, device_id: int) -> Device:
    d = await session.get(Device, device_id)
    if d is None:
        raise not_found("Device")
    return d


def _name(template_id: str, lang: str = "en") -> str:
    from netmon.templates import registry

    t = registry.current().by_id.get(template_id)
    if t is None:
        return template_id
    n = t.get("name")
    if isinstance(n, dict):
        return str(n.get(lang) or n.get("en") or template_id)
    return str(n or template_id)


def _syncable(template_id: str) -> bool:
    from netmon.templates import registry

    t = registry.current().by_id.get(template_id)
    return bool(t) and any(e["kind"] == "snmp_table" for e in t["entries"])


@router.get("/api/devices/{device_id}/template-sync")
async def list_sync(device_id: int, _: Admin, session: DB) -> dict[str, Any]:
    await _device(session, device_id)
    rows = {
        r.template_id: r
        for r in (
            await session.execute(
                select(DeviceTemplateSync).where(DeviceTemplateSync.device_id == device_id)
            )
        ).scalars()
    }
    ids = sorted(set(await ts.applied_templates(session, device_id)) | set(rows))
    sensors = (
        (await session.execute(select(Sensor).where(Sensor.device_id == device_id))).scalars().all()
    )
    items = []
    for tid in ids:
        mine = [s for s in sensors if s.origin == ts.origin(tid)]
        r = rows.get(tid)
        items.append(
            {
                "template_id": tid,
                "name": _name(tid),
                "syncable": _syncable(tid),
                "enabled": bool(r and r.enabled),
                "last_sync_at": iso(r.last_sync_at) if r else None,
                "last_result": r.last_result if r else None,
                "ignored": len(r.ignored or []) if r else 0,
                "new": [
                    {"sensor_id": s.id, "name": s.name}
                    for s in mine
                    if (s.state or {}).get(ts.NEW_FLAG)
                ],  # fmt: skip
                "missing": [
                    {"sensor_id": s.id, "name": s.name}
                    for s in mine
                    if (s.state or {}).get(ts.MISSING_FLAG)
                ],  # fmt: skip
            }
        )
    return {"items": items}


@router.post("/api/devices/{device_id}/template-sync/{template_id}/preview")
async def preview_sync(device_id: int, template_id: str, _: Admin, rt: RT, session: DB) -> dict:
    await _device(session, device_id)
    return await ts.preview(rt, device_id, template_id)


@router.put("/api/devices/{device_id}/template-sync/{template_id}")
async def put_sync(
    device_id: int, template_id: str, body: SyncPut, _: Admin, rt: RT, session: DB, ctx: Audit
) -> dict[str, Any]:
    dev = await _device(session, device_id)
    dev_id, dev_name = dev.id, dev.name  # the session is rolled back below
    if body.enabled and not _syncable(template_id):
        raise ApiError(422, "nothing_to_sync", "This template has no table to keep in sync")
    before = await session.get(DeviceTemplateSync, (device_id, template_id))
    was = bool(before and before.enabled)
    await session.rollback()
    await ts.set_enabled(rt, device_id, template_id, body.enabled, body.ignored)
    async with rt.sessionmaker() as s2:
        await audit.record(
            s2,
            ctx,
            "device.template_sync_set",
            audit.entity("device", dev_id, dev_name, device_id=dev_id),
            {"template_id": [None, template_id], "enabled": [was, body.enabled],
             **({"ignored": [None, len(body.ignored)]} if body.ignored is not None else {})},
        )  # fmt: skip
        await s2.commit()
    result = None
    if body.enabled:
        result = await ts.run(rt, device_id, template_id, first=not was)
    return {"template_id": template_id, "enabled": body.enabled, "result": result}


@router.post("/api/devices/{device_id}/template-sync/{template_id}/run")
async def run_sync(device_id: int, template_id: str, _: Admin, rt: RT, session: DB) -> dict:
    await _device(session, device_id)
    row = await session.get(DeviceTemplateSync, (device_id, template_id))
    if row is None or not row.enabled:
        raise ApiError(409, "sync_off", "Keep in sync is off for this template on this device")
    await session.rollback()
    return await ts.run(rt, device_id, template_id)


@router.post("/api/devices/{device_id}/template-sync/{template_id}/acknowledge")
async def acknowledge_sync(device_id: int, template_id: str, _: Admin, rt: RT, session: DB) -> dict:
    await _device(session, device_id)
    await session.rollback()
    return {"acknowledged": await ts.acknowledge(rt, device_id, template_id)}
