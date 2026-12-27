"""Devices and SNMP interface enumeration."""

from __future__ import annotations

from fastapi import APIRouter, Query, Response
from sqlalchemy import or_, select, text, update

from netmon.api.common import apply_credentials, commit_or_conflict, csv_list
from netmon.api.deps import DB, RT, Admin, Audit, Page, Viewer
from netmon.api.errors import ApiError, not_found, validation_error
from netmon.api.groups import grouping_glob
from netmon.infra.inventory import sources as infra_sources
from netmon.models import Device, Group, Sensor
from netmon.poller.sensor_types import AUTO_SENSOR_TYPES, default_sensor_name, validate_config
from netmon.poller.snmp_client import SnmpError
from netmon.schemas import CopyFromProfileIn, DependencyBulkIn, DeviceCreate, DevicePatch
from netmon.services import (
    alert_grouping,
    audit,
    conn_profiles,
    device_incidents,
    if_identity,
    secretbox,
)
from netmon.services import dependencies as deps
from netmon.services import events as events_svc
from netmon.services import noise_override as noise_ov
from netmon.services import settings as settings_svc
from netmon.services.retention import delete_sensor_measurements
from netmon.services.sensors import (
    build_channels,
    effective_credentials,
    sync_device_sensors_status,
)
from netmon.services.serialize import device_out, page
from netmon.services.snmp_enum import enumerate_interfaces, enumerate_storage
from netmon.services.status import load_inventory

router = APIRouter()


def check_driver(driver_id: str | None) -> str | None:
    """[3] config_backup_driver override: null/"" = automatic; unknown ids -> 422."""
    from netmon.configbackup import drivers

    if not driver_id:
        return None
    if drivers.get(driver_id) is None:
        raise validation_error(["body", "config_backup_driver"], "unknown config backup driver")
    return driver_id


DEVICE_AUDIT_FIELDS = (
    "name",
    "host",
    "group_id",
    "description",
    "enabled",
    "sort_order",
    "snmp_credentials",
    "port_inventory",
    "arp_collect",
    "dependency_mode",
    "dependency_device_id",
    "dependency_sensor_id",
    "source_addresses",  # [2b-3]
    # [3] (encrypted ssh_credentials fields are redacted by the audit)
    "ssh_credentials",
    "config_backup",
    "config_backup_driver",
    "newdev_excluded_ports",
    # [if-noise] event noise overrides
    "noise_debounce",
    "noise_flap",
    "noise_debounce_polls",
    "noise_debounce_min_s",
    # [grouping] alert grouping overrides
    "alert_grouping",
    "alert_grouping_min_sensors",
    "alert_grouping_window_s",
    "alert_grouping_join_max_age_h",
    "infra_kind",  # [infra-F0]
)


def device_audit_values(d: Device) -> dict:
    """[2b-3] Audited device fields (secrets in snmp_credentials are redacted by the audit)."""
    out = {}
    for k in DEVICE_AUDIT_FIELDS:
        if hasattr(d, k):
            v = getattr(d, k)
            out[k] = [str(x) for x in v] if k == "source_addresses" and v is not None else v
    if out.get("snmp_credentials") is not None:  # [1.4.2] compare plaintext, audit masks it
        out["snmp_credentials"] = secretbox.open_snmp(out["snmp_credentials"], "device", d.id)
    return out


async def device_audit_full(session: DB, d: Device) -> dict:
    """[profiles] device_audit_values plus `<kind>_mode` / `<kind>_profile`."""
    state = await conn_profiles.node_state(session, "device", d.id)
    return {**device_audit_values(d), **conn_profiles.audit_modes(d, state)}


def device_entity(d: Device) -> audit.Entity:
    return audit.entity("device", d.id, d.name, device_id=d.id)


@router.get("/api/devices")
async def list_devices(
    _: Viewer,
    rt: RT,
    session: DB,
    pg: Page,
    group_id: int | None = None,
    status: str | None = None,
    q: str | None = Query(default=None, max_length=255),
) -> dict:
    stmt = select(Device)
    if group_id is not None:
        stmt = stmt.where(Device.group_id == group_id)
    if q:
        like = f"%{q}%"
        stmt = stmt.where(or_(Device.name.ilike(like), Device.host.ilike(like)))
    rows = (await session.execute(stmt.order_by(Device.name, Device.id))).scalars().all()
    inv = await load_inventory(session)
    statuses = csv_list(status)
    if statuses:
        rows = [d for d in rows if inv.device_status.get(d.id) in statuses]
    total = len(rows)
    sliced = rows[pg.offset : pg.offset + pg.page_size]
    glob = noise_ov.glob_of(rt)
    gglob = await grouping_glob(session)
    refs = await device_incidents.device_refs(session, [d.id for d in sliced])
    infra = await infra_sources.device_extras(session, rt, [d.id for d in sliced])  # [infra-S1]
    return page(
        [
            {
                **device_out(d, inv, rt.maintenance, glob, gglob, refs.get(d.id)),
                **infra.get(d.id, {}),
            }
            for d in sliced
        ],
        total,
        pg.page,
        pg.page_size,
    )


async def _dout(rt: RT, session: DB, d: Device) -> dict:
    refs = await device_incidents.device_refs(session, [d.id])
    out = device_out(
        d,
        await load_inventory(session),
        rt.maintenance,
        noise_ov.glob_of(rt),
        await grouping_glob(session),
        refs.get(d.id),
    )
    # [infra-S1] `infra_source` / `infra_warnings`, present only when set (feature ON)
    return {**out, **(await infra_sources.device_extras(session, rt, [d.id])).get(d.id, {})}


@router.post("/api/devices", status_code=201)
async def create_device(body: DeviceCreate, _: Admin, rt: RT, session: DB, ctx: Audit) -> dict:
    if await session.get(Group, body.group_id) is None:
        raise validation_error(["body", "group_id"], "group does not exist")
    bad = [t for t in body.auto_sensors if t not in AUTO_SENSOR_TYPES]
    if bad:
        raise validation_error(
            ["body", "auto_sensors"],
            f"only {sorted(AUTO_SENSOR_TYPES)} can be created automatically",
        )
    # [1.9] root first: the parent device(s) FOR KEY SHARE before the new row
    await deps.lock_dependency_roots(session, [body.dependency], groups=[body.group_id])
    dep = ("inherit", None, None)
    if body.dependency is not None:
        dep = await deps.validated_dependency(session, body.dependency, ["body", "dependency"])
    d = Device(
        group_id=body.group_id,
        name=body.name.strip(),
        host=body.host,
        description=body.description,
        enabled=body.enabled,
        snmp_credentials=None,  # [1.4.2] set after the flush: the row id is part of the AAD
        sort_order=body.sort_order,
        port_inventory=body.port_inventory,
        arp_collect=body.arp_collect,
        source_addresses=list(body.source_addresses),  # [2b-3]
        ssh_credentials=None,  # [3] / [profiles] set below (api.md request-mode table)
        config_backup=body.config_backup,
        config_backup_driver=check_driver(body.config_backup_driver),
        newdev_excluded_ports=list(body.newdev_excluded_ports),
        infra_kind=body.infra_kind,  # [infra-F0]
    )
    deps.apply_dependency(d, dep)
    if body.event_noise is not None:  # [if-noise]
        noise_ov.apply(d, body.event_noise.changes())
    if body.alert_grouping is not None:  # [grouping]
        alert_grouping.apply(d, body.alert_grouping.changes())
    session.add(d)
    await session.flush()
    await apply_credentials(session, body, d, "device", rt.secret_key, create=True)
    await deps.check_no_cycle(session)
    interval = int(await settings_svc.get(session, "default_interval_s"))
    created: list[Sensor] = []
    for i, type_ in enumerate(dict.fromkeys(body.auto_sensors)):
        cfg = validate_config(type_, {})
        s = Sensor(
            device_id=d.id,
            name=default_sensor_name(type_, cfg),
            type=type_,
            config=cfg,
            interval_s=interval,
            enabled=True,
            status="unknown" if d.enabled else "paused",
            status_message="",
            state={},
            sort_order=i,
            channels=build_channels(type_, {}),
            origin="auto",  # [template-switch] the default sensors
        )
        session.add(s)
        created.append(s)
    await audit.record(
        session,
        ctx,
        "device.create",
        device_entity(d),
        audit.created(
            {
                **(await device_audit_full(session, d)),
                "auto_sensors": list(dict.fromkeys(body.auto_sensors)),
            }
        ),
    )
    await commit_or_conflict(session)
    await session.refresh(d)
    if rt.scheduler:
        for s in created:
            await rt.scheduler.upsert(s.id)
    rt.config_changed("device", d.id, "created")
    for s in created:
        rt.config_changed("sensor", s.id, "created")
    return await _dout(rt, session, d)


@router.get("/api/devices/{device_id}")
async def get_device(device_id: int, _: Viewer, rt: RT, session: DB) -> dict:
    d = await session.get(Device, device_id)
    if d is None:
        raise not_found("Device")
    return await _dout(rt, session, d)


@router.patch("/api/devices/{device_id}")
async def patch_device(
    device_id: int, body: DevicePatch, _: Admin, rt: RT, session: DB, ctx: Audit
) -> dict:
    fields = body.model_fields_set
    # [1.9] root first: the parents (current and new), the device and the target group
    # FOR KEY SHARE before the row is written (a move flushes it first, and every later
    # write of the row re-checks its foreign keys, the parent's included)
    await deps.lock_dependency_roots(
        session,
        [body.dependency if "dependency" in fields else None],
        devices=[device_id],
        groups=[body.group_id if "group_id" in fields else None],
    )
    d = await session.get(Device, device_id)
    if d is None:
        raise not_found("Device")
    before = await device_audit_full(session, d)
    check_cycle = False
    moved = False  # [if-noise] another group: the sensors may inherit other overrides
    identity_changed = False  # [2b-2] host / credentials: class detection must run again
    flags_changed = False
    warnings: list[dict] = []  # [infra-S7] NL-V 5 move warnings
    if "group_id" in fields and body.group_id is not None and body.group_id != d.group_id:
        if await session.get(Group, body.group_id) is None:
            raise validation_error(["body", "group_id"], "group does not exist")
        d.group_id = body.group_id
        check_cycle = True
        moved = True
        from netmon.infra.bindings import vhost_guard  # [infra-S7] NL-V 5: the inherited credential

        await session.flush()  # never refused: a warning (the credential is not sent)
        warnings = await vhost_guard.vhost_move_warnings(session, device_ids=[d.id])
    if "dependency" in fields and body.dependency is not None:
        deps.apply_dependency(
            d, await deps.validated_dependency(session, body.dependency, ["body", "dependency"])
        )
        check_cycle = True
    if "name" in fields and body.name:
        d.name = body.name.strip()
    if "host" in fields and body.host and body.host != d.host:
        d.host = body.host
        identity_changed = True
        # another host: stored interface counters are no longer comparable
        await session.execute(
            update(Sensor)
            .where(Sensor.device_id == d.id, Sensor.type == "snmp_interface")
            .values(state={})
        )
    if "description" in fields and body.description is not None:
        d.description = body.description
    if "sort_order" in fields and body.sort_order is not None:
        d.sort_order = body.sort_order
    # [profiles] SNMP / SSH: manual, profile or inherit (api.md request-mode table)
    if "snmp" in await apply_credentials(session, body, d, "device", rt.secret_key, create=False):
        identity_changed = True
    if "source_addresses" in fields and body.source_addresses is not None:  # [2b-3]
        d.source_addresses = list(body.source_addresses)
    # [3] config backup / new-device alerts
    if "config_backup" in fields and body.config_backup is not None:
        d.config_backup = body.config_backup
    if "config_backup_driver" in fields:
        d.config_backup_driver = check_driver(body.config_backup_driver)
    if "newdev_excluded_ports" in fields and body.newdev_excluded_ports is not None:
        d.newdev_excluded_ports = list(body.newdev_excluded_ports)
    if "infra_kind" in fields:  # [infra-F0] null clears
        d.infra_kind = body.infra_kind
    # [if-noise] overrides; a move to another group changes what the sensors inherit
    noise_changed = moved
    if "event_noise" in fields and body.event_noise is not None:
        noise_changed = noise_ov.apply(d, body.event_noise.changes()) or noise_changed
    grouping_changed = moved  # [grouping]
    if "alert_grouping" in fields and body.alert_grouping is not None:
        grouping_changed = (
            alert_grouping.apply(d, body.alert_grouping.changes()) or grouping_changed
        )
    for key in ("port_inventory", "arp_collect"):  # [2b-2]
        value = getattr(body, key)
        if key in fields and value is not None and value != getattr(d, key):
            setattr(d, key, value)
            flags_changed = True
    if identity_changed:
        await session.execute(
            text("UPDATE port_inventory_status SET detected_at = NULL WHERE device_id = :d"),
            {"d": d.id},
        )
    if check_cycle:
        await deps.check_no_cycle(session)
    evs = []
    enabled_changed = "enabled" in fields and body.enabled is not None and body.enabled != d.enabled
    if enabled_changed:
        d.enabled = bool(body.enabled)
        await session.flush()
        evs = await sync_device_sensors_status(
            session,
            d,
            in_maintenance=rt.maintenance is not None and rt.maintenance.in_maintenance(d.id),
        )
    changes = audit.diff(before, await device_audit_full(session, d))
    if changes:
        await audit.record(session, ctx, "device.update", device_entity(d), changes)
    await commit_or_conflict(session)
    await session.refresh(d)
    events_svc.published(rt, evs)
    if rt.scheduler:
        await rt.scheduler.reload_device(d.id)
    if (flags_changed or identity_changed or enabled_changed) and rt.ports is not None:
        rt.ports.mark_due(d.id)
    if noise_changed and rt.event_noise is not None:
        await rt.event_noise.release()  # [if-noise] an override now OFF holds nothing back
    if (grouping_changed or enabled_changed) and rt.alerts is not None:
        await rt.alerts.grouping_changed([d.id])  # [grouping] collecting incident released
    rt.config_changed("device", d.id, "updated")
    return {**await _dout(rt, session, d), "warnings": warnings}


@router.post("/api/devices/{device_id}/credentials/{kind}/copy-from-profile")
async def device_copy_from_profile(
    device_id: int, kind: str, body: CopyFromProfileIn, _: Admin, rt: RT, session: DB, ctx: Audit
) -> dict:
    """[profiles] The device becomes `manual` with a copy of the profile's data."""
    from netmon.api.groups import copy_from_profile

    d = await session.get(Device, device_id)
    if d is None:
        raise not_found("Device")
    before = await device_audit_full(session, d)
    await copy_from_profile(session, kind, body, d, "device", rt.secret_key)
    await audit.record(
        session,
        ctx,
        "device.update",
        device_entity(d),
        audit.diff(before, await device_audit_full(session, d)),
        reason="copy_from_profile",
    )
    await commit_or_conflict(session)
    await session.refresh(d)
    if rt.scheduler:
        await rt.scheduler.reload_device(d.id)
    rt.config_changed("device", d.id, "updated")
    return device_out(d, await load_inventory(session), rt.maintenance)


@router.post("/api/devices/dependencies")
async def bulk_dependencies(
    body: DependencyBulkIn, _: Admin, rt: RT, session: DB, ctx: Audit
) -> dict:
    """[2b-1] Atomic bulk apply; cycles are checked on the final state."""
    # [1.9] root first: every parent (current and new) and the devices FOR KEY SHARE before
    # the first dependent row is updated (a device delete of a parent holds it FOR UPDATE and
    # then updates its dependents)
    await deps.lock_dependency_roots(
        session, [i.dependency for i in body.items], devices=[i.device_id for i in body.items]
    )
    updated: list[int] = []
    for i, item in enumerate(body.items):
        d = await session.get(Device, item.device_id)
        if d is None:
            raise validation_error(["body", "items", i, "device_id"], "device does not exist")
        values = await deps.validated_dependency(
            session, item.dependency, ["body", "items", i, "dependency"]
        )
        if (d.dependency_mode, d.dependency_device_id, d.dependency_sensor_id) != values:
            before = device_audit_values(d)
            deps.apply_dependency(d, values)
            updated.append(d.id)
            await audit.record(
                session,
                ctx,
                "device.update",
                device_entity(d),
                audit.diff(before, device_audit_values(d)),
            )
    await deps.check_no_cycle(session)
    await commit_or_conflict(session)
    for did in updated:
        rt.config_changed("device", did, "updated")
    return {"updated": updated}


@router.post("/api/devices/{device_id}/identify")
async def identify(device_id: int, _: Admin, rt: RT, session: DB) -> dict:
    """[2b-1] Re-identify: probe, fingerprint, classify, suggest a template; stored."""
    from netmon.discovery.identify import identify_device

    d = await session.get(Device, device_id)
    if d is None:
        raise not_found("Device")
    creds = await effective_credentials(session, d)
    host = d.host
    await session.close()
    identity = await identify_device(rt, host, creds)
    async with rt.sessionmaker() as s2:
        dev = await s2.get(Device, device_id)
        if dev is None:
            raise not_found("Device")
        dev.identity = identity
        await s2.commit()
    rt.config_changed("device", device_id, "updated")
    return identity


@router.delete("/api/devices/{device_id}", status_code=204)
async def delete_device(device_id: int, _: Admin, rt: RT, session: DB, ctx: Audit) -> Response:
    # [1.9] root first: the device row before its dependents (`reset_dependents`) and the
    # cascade. Taken after them, it waited for a sensor delete holding the device's FOR KEY
    # SHARE while that delete waited for a dependent row in its ON DELETE SET NULL (40P01).
    locked = await session.execute(
        text("SELECT id FROM devices WHERE id = :d FOR UPDATE"), {"d": device_id}
    )
    if locked.scalar() is None:
        raise not_found("Device")
    d = await session.get(Device, device_id)
    if d is None:
        raise not_found("Device")
    await audit.record(
        session, ctx, "device.delete", device_entity(d), audit.deleted(device_audit_values(d))
    )
    sensor_ids = list(
        (await session.execute(select(Sensor.id).where(Sensor.device_id == device_id))).scalars()
    )
    dependents = await deps.reset_dependents(session, device_id)
    await session.delete(d)
    await session.commit()
    if rt.scheduler:
        rt.scheduler.remove_many(sensor_ids)
    rt.spawn(delete_sensor_measurements(rt, sensor_ids))
    from netmon.api.ingest import detach_device  # [2b-3] traps/syslog -> unknown source

    rt.spawn(detach_device(rt, device_id))
    rt.config_changed("device", device_id, "deleted")
    for did in dependents:
        rt.config_changed("device", did, "updated")
    return Response(status_code=204)


@router.get("/api/devices/{device_id}/snmp/interfaces")
async def snmp_interfaces(device_id: int, _: Admin, rt: RT, session: DB) -> dict:
    d = await session.get(Device, device_id)
    if d is None:
        raise not_found("Device")
    creds = await effective_credentials(session, d)
    sensors = [
        (s.id, dict(s.config or {}))
        for s in (
            await session.execute(
                select(Sensor).where(Sensor.device_id == device_id, Sensor.type == "snmp_interface")
            )
        ).scalars()
    ]
    await session.close()
    try:
        async with rt.semaphore:
            items = await enumerate_interfaces(d.host, creds)
    except SnmpError as exc:
        raise ApiError(502, "snmp_error", f"SNMP enumeration failed: {exc}") from exc
    # [1.10 fix] "already has a sensor" only where a sensor really follows the port (by its
    # stored name when the device renumbered its interfaces; services.if_identity)
    existing = if_identity.sensors_by_port(
        sensors,
        {it["if_index"]: (it["name"], it["descr"]) for it in items},
    )
    for it in items:
        it["existing_sensor_id"] = existing.get(it["if_index"])
    return {"items": items}


@router.get("/api/devices/{device_id}/snmp/storage")
async def snmp_storage(device_id: int, _: Admin, rt: RT, session: DB) -> dict:
    d = await session.get(Device, device_id)
    if d is None:
        raise not_found("Device")
    creds = await effective_credentials(session, d)
    existing: dict[str, int] = {}
    for s in (
        await session.execute(
            select(Sensor)
            .where(Sensor.device_id == device_id, Sensor.type == "snmp_disk")
            .order_by(Sensor.id)
        )
    ).scalars():
        descr = s.config.get("storage_descr")
        if isinstance(descr, str):
            existing.setdefault(descr, s.id)
    await session.close()
    try:
        async with rt.semaphore:
            items = await enumerate_storage(d.host, creds)
    except SnmpError as exc:
        raise ApiError(502, "snmp_error", f"SNMP enumeration failed: {exc}") from exc
    for it in items:
        it["existing_sensor_id"] = existing.get(it["descr"])
    return {"items": items}
