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
from sqlalchemy import select, text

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
    """[1.11 H7] A template that includes others: when any template of its tree has a table."""
    from netmon.templates import registry

    t = registry.current().by_id.get(template_id)
    if t is None:
        return False
    return any(ts.has_tables(registry.current().by_id.get(i)) for i in ts.tree_syncable(t["id"]))


async def _parents(session: Any, device_id: int) -> dict[str, Any]:
    """[1.11 H7] template id -> its link of the device's schema-1 links (both parents with an
    include tree and child links), for the list's `includes` / `included_by`."""
    rows = (
        await session.execute(
            text(
                "SELECT b.id, b.template_id, b.parent_link_id, b.state, p.template_id AS parent "
                "FROM template_bindings b LEFT JOIN template_bindings p ON p.id = b.parent_link_id "
                "WHERE b.device_id = :d AND b.schema = 1 AND b.instance_key = ''"
            ),
            {"d": device_id},
        )
    ).all()
    return {str(r.template_id): r for r in rows}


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
    # [1.11 H7] a parent linked to the device is listed even without sensors of its own
    from netmon.templates import includes, registry

    by_id = registry.current().by_id
    links = await _parents(session, device_id)
    parents = {
        tid for tid, r in links.items() if r.parent_link_id is None and ts._parent(tid) is not None
    }
    # [1.11 H7] a row kept by an unlink (`enabled` false, no link, no sensor from it any more) is
    # neither a template the sensors came from nor one kept in sync: not listed. The row stays
    # (its `ignored` rows hold for a new link); nothing is deleted.
    applied = set(await ts.applied_templates(session, device_id))
    kept = {tid for tid, r in rows.items() if r.enabled or tid in links}
    ids = sorted(applied | kept | parents)
    sensors = (
        (await session.execute(select(Sensor).where(Sensor.device_id == device_id))).scalars().all()
    )
    items = []
    for tid in ids:
        mine = [s for s in sensors if s.origin == ts.origin(tid)]
        r = rows.get(tid)
        extra: dict[str, Any] = {}
        if tid in by_id and includes.includes(by_id[tid]):
            extra["includes"] = [i for i in ts.tree_syncable(tid) if i != tid]
        link = links.get(tid)
        if link is not None and link.parent_link_id is not None:
            extra["included_by"] = link.parent
            extra["included"] = link.state != "paused"
        if link is not None and link.state == "paused":  # never synced while paused
            extra["paused"] = True
        items.append(
            {
                **extra,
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
    # [1.11 H7] a parent's keep-in-sync is its tree's: every included template with a table too
    tree = [i for i in ts.tree_syncable(template_id) if i != template_id]
    was_tree: dict[str, bool] = {}
    for cid in tree:
        async with rt.sessionmaker() as s0:
            r0 = await s0.get(DeviceTemplateSync, (device_id, cid))
            was_tree[cid] = bool(r0 and r0.enabled)
        await ts.set_enabled(rt, device_id, cid, body.enabled, None)
    async with rt.sessionmaker() as s2:
        await audit.record(
            s2,
            ctx,
            "device.template_sync_set",
            audit.entity("device", dev_id, dev_name, device_id=dev_id),
            {"template_id": [None, template_id], "enabled": [was, body.enabled],
             **({"ignored": [None, len(body.ignored)]} if body.ignored is not None else {}),
             **({"includes": [None, tree]} if tree else {})},
        )  # fmt: skip
        await s2.commit()
    result = None
    if body.enabled:
        result = await ts.run(rt, device_id, template_id, first=not was)
        if tree:
            result["includes"] = [
                await ts.run(rt, device_id, cid, first=not was_tree[cid]) for cid in tree
            ]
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
