"""[1.11 stage B] "Add sensor" by device kind, with candidates discovered from the device
(`netmon.links.sensor_kinds`): `GET /api/devices/{id}/sensor-catalog` and
`GET /api/devices/{id}/sensor-catalog/candidates` (admin). The candidates read the device with
the existing read-only readers only (SNMP interface / storage tables) or the instances a set's
sync already found; a candidate is created with the existing paths (`POST /api/sensors`, the
instance monitor endpoint)."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query
from sqlalchemy import select

from netmon.api.deps import DB, RT, Admin
from netmon.api.device_kind import _device
from netmon.api.errors import ApiError, not_found, validation_error
from netmon.links import device_links as dl
from netmon.links import sensor_kinds as sk
from netmon.models import Device, Sensor

router = APIRouter()

Source = Literal["snmp_interfaces", "snmp_storage", "instance_set"]


def _creatable(rt: Any) -> list[Any]:
    from netmon.api.sensors import _type_on
    from netmon.poller.sensor_types import SENSOR_TYPES, SENSOR_TYPES_ORDER

    return [
        SENSOR_TYPES[t]
        for t in SENSOR_TYPES_ORDER
        if not SENSOR_TYPES[t].binding_only and _type_on(rt, t)
    ]


@router.get("/api/devices/{device_id}/sensor-catalog")
async def sensor_catalog(
    device_id: int,
    _: Admin,
    rt: RT,
    session: DB,
    include_all: Annotated[bool, Query(alias="all")] = False,
) -> dict[str, Any]:
    from netmon.infra.bindings import service as svc
    from netmon.models.infra import InfraInstanceSet, TemplateBinding

    d = await _device(session, device_id)
    kind = d.kind or "unknown"
    types = _creatable(rt)
    fit = set(sk.fitting(kind, [t.type for t in types]))
    have = set(
        (await session.execute(select(Sensor.type).where(Sensor.device_id == d.id))).scalars()
    )
    items = [
        sk.type_item(t, t.type in fit, bool(t.passive) and t.type in have)
        for t in types
        if include_all or t.type in fit
    ]
    sets: list[dict[str, Any]] = []
    if svc.infra_on(rt):
        rows = await session.execute(
            select(InfraInstanceSet, TemplateBinding)
            .join(TemplateBinding, TemplateBinding.id == InfraInstanceSet.binding_id)
            .where(InfraInstanceSet.device_id == d.id)
            .order_by(InfraInstanceSet.id)
        )
        for sr, b in rows.all():
            if not dl.visible(rt, b):
                continue
            spec = next(
                (s for s in (b.resolved or {}).get("instance_sets") or [] if s["id"] == sr.set_key),
                {},
            )
            sets.append(
                {
                    "set_id": int(sr.id),
                    "link_id": int(b.id),
                    "template_id": str(b.template_id),
                    "set_key": str(sr.set_key),
                    "name": spec.get("name") or {"en": sr.set_key, "he": sr.set_key},
                    "auto_add": str(sr.auto_add),
                    "last_sync_at": sr.last_sync_at.isoformat() if sr.last_sync_at else None,
                }
            )
    return {"device_id": d.id, "kind": kind, "types": items, "instance_sets": sets}


@router.get("/api/devices/{device_id}/sensor-catalog/candidates")
async def sensor_candidates(
    device_id: int,
    source: Annotated[Source, Query()],
    _: Admin,
    rt: RT,
    session: DB,
    set_id: Annotated[int | None, Query(ge=1)] = None,
) -> dict[str, Any]:
    """Read-only toward the device: an SNMP walk with the device's effective credentials
    (`502 snmp_error` as the 1.10 enumerations), or the instances a set's sync found."""
    from netmon.poller.snmp_client import SnmpError
    from netmon.services.sensors import effective_credentials
    from netmon.services.snmp_enum import enumerate_interfaces, enumerate_storage

    d = await _device(session, device_id)
    if source == "instance_set":
        return await _set_candidates(session, rt, d, set_id)
    if source == "snmp_interfaces":
        existing_i: dict[int, int] = {}
        for s in (
            await session.execute(
                select(Sensor)
                .where(Sensor.device_id == d.id, Sensor.type == "snmp_interface")
                .order_by(Sensor.id)
            )
        ).scalars():
            try:
                existing_i.setdefault(int(s.config.get("if_index")), s.id)
            except (TypeError, ValueError):
                pass
    else:
        existing_s: dict[str, int] = {}
        for s in (
            await session.execute(
                select(Sensor)
                .where(Sensor.device_id == d.id, Sensor.type == "snmp_disk")
                .order_by(Sensor.id)
            )
        ).scalars():
            descr = s.config.get("storage_descr")
            if isinstance(descr, str):
                existing_s.setdefault(descr, s.id)
    creds = await effective_credentials(session, d)
    host, did = d.host, d.id
    await session.close()  # no transaction stays open while the device answers
    try:
        async with rt.semaphore:
            if source == "snmp_interfaces":
                items = sk.interface_candidates(
                    did, await enumerate_interfaces(host, creds), existing_i
                )
            else:
                items = sk.storage_candidates(did, await enumerate_storage(host, creds), existing_s)
    except SnmpError as exc:
        raise ApiError(502, "snmp_error", f"SNMP enumeration failed: {exc}") from exc
    return {"device_id": did, "source": source, "type": _TYPE[source], "items": items}


_TYPE = {"snmp_interfaces": "snmp_interface", "snmp_storage": "snmp_disk"}


async def _set_candidates(session: Any, rt: Any, d: Device, set_id: int | None) -> dict[str, Any]:
    from netmon.infra.bindings import service as svc
    from netmon.models.infra import InfraInstance, InfraInstanceSet, TemplateBinding

    if set_id is None:
        raise validation_error(["query", "set_id"], "required for source instance_set")
    svc.require_infra(rt)
    sr = await session.get(InfraInstanceSet, set_id)
    if sr is None or sr.device_id != d.id:
        raise not_found("Instance set")
    b = await session.get(TemplateBinding, sr.binding_id)
    if b is None:
        raise not_found("Instance set")
    svc.require_feature(rt, svc.feature_of(b.resolved))
    rows = (
        (
            await session.execute(
                select(InfraInstance)
                .where(InfraInstance.set_id == sr.id)
                .order_by(InfraInstance.label, InfraInstance.id)
            )
        )
        .scalars()
        .all()
    )
    return {
        "device_id": d.id,
        "source": "instance_set",
        "type": None,
        "set_id": int(sr.id),
        "link_id": int(b.id),
        "items": sk.instance_candidates(int(sr.id), list(rows)),
    }
