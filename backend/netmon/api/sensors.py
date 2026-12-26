"""Sensors, sensor types, run/test, history."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Query, Request, Response
from sqlalchemy import Select, func, select

from netmon.api.common import csv_list, merge_snmp
from netmon.api.deps import DB, RT, Admin, Audit, Page, Viewer
from netmon.api.errors import ApiError, not_found, validation_error
from netmon.api.events import list_events_impl
from netmon.ingest.event_sensors import IDLE_MESSAGES
from netmon.models import Device, Sensor
from netmon.poller.processor import execute_check, persist
from netmon.poller.sensor_types import (
    FEATURE_TYPES,
    SENSOR_TYPES,
    SENSOR_TYPES_ORDER,
    default_sensor_name,
    get_type,
    is_passive,
    validate_channel_overrides,
    validate_config,
)
from netmon.poller.snmp_client import DEFAULT_SNMP
from netmon.poller.types import SEVERITY, CheckContext, evaluate
from netmon.schemas import (
    AcknowledgeIn,
    BulkDeleteIn,
    BulkEventNoiseIn,
    BulkImpactIn,
    BulkSeverityIn,
    SensorCreate,
    SensorPatch,
    SensorTestIn,
)
from netmon.services import audit, secretbox
from netmon.services import events as events_svc
from netmon.services import history as history_svc
from netmon.services import noise_override as noise_ov
from netmon.services import settings as settings_svc
from netmon.services import severity as severity_svc
from netmon.services.retention import delete_sensor_measurements
from netmon.services.sensors import (
    apply_channel_overrides,
    build_channels,
    build_context,
    default_thresholds,
    effective_credentials,
    lock_roots,
    set_sensor_status,
    sync_channel_units,
)
from netmon.services.serialize import check_result_out, page, sensor_out, status_cause_of
from netmon.services.status import load_inventory

router = APIRouter()


# [infra-F0] the five infrastructure area toggles (data-model § [infra-F0] Settings keys)
INFRA_AREA_FEATURES = (
    "infra_servers",
    "infra_virtualization",
    "infra_storage",
    "infra_hardware",
    "infra_applications",
)


def _binding_channel_overrides(s: Sensor, channels: Any) -> dict[str, dict[str, float | None]]:
    """[infra-F0] Threshold overrides of a binding sensor: its channel rows (created from the
    binding's snapshot) are its channels; same rules and messages as the fixed types."""
    from netmon.poller.sensor_types import THRESHOLD_KEYS

    keys = {c.key for c in s.channels}
    if not isinstance(channels, list):
        raise ApiError(
            422,
            "validation_error",
            "channels must be a list",
            [{"loc": ["body", "channels"], "msg": "must be a list"}],
        )
    errors: list[dict[str, Any]] = []
    out: dict[str, dict[str, float | None]] = {}
    for i, entry in enumerate(channels):
        loc: list[Any] = ["body", "channels", i]
        if not isinstance(entry, dict) or not isinstance(entry.get("key"), str):
            errors.append({"loc": loc, "msg": "must be an object with a key"})
            continue
        if entry["key"] not in keys:
            errors.append({"loc": [*loc, "key"], "msg": f"unknown channel {entry['key']!r}"})
            continue
        for k, v in entry.items():
            if k == "key":
                continue
            if k not in THRESHOLD_KEYS:
                errors.append({"loc": [*loc, k], "msg": "unknown field"})
            elif v is not None and (isinstance(v, bool) or not isinstance(v, (int, float))):
                errors.append({"loc": [*loc, k], "msg": "must be a number or null"})
            else:
                out.setdefault(entry["key"], {})[k] = float(v) if v is not None else None
    if errors:
        raise ApiError(422, "validation_error", "Invalid channel thresholds", errors)
    return out


def _binding_error() -> ApiError:
    return ApiError(
        422,
        "binding_only_sensor_type",
        "Sensors of this type are created by binding a service template to the device",
    )


def _type_on(rt: Any, type_: str) -> bool:
    """[1.10] a feature-owned type (FEATURE_TYPES) exists only while its feature is ON."""
    feature = FEATURE_TYPES.get(type_)
    return feature is None or bool(rt.features.enabled(feature))


def _require_type_on(rt: Any, type_: str) -> None:
    if not _type_on(rt, type_):
        raise ApiError(
            409, "feature_disabled", "This sensor type needs a feature that is turned off",
            [{"feature": FEATURE_TYPES[type_]}],
        )  # fmt: skip


@router.get("/api/sensor-types")
async def sensor_types(_: Viewer, rt: RT) -> dict:
    from netmon.poller.value_maps import api_value_maps

    # [infra-F0] binding-only types are listed only while an infrastructure area is ON: with
    # every area OFF the list is exactly today's (they cannot exist then)
    infra_on = any(rt.features.enabled(f) for f in INFRA_AREA_FEATURES)
    return {
        "items": [
            SENSOR_TYPES[t].to_api()
            for t in SENSOR_TYPES_ORDER
            if (infra_on or not SENSOR_TYPES[t].binding_only) and _type_on(rt, t)
        ],
        "value_maps": api_value_maps(),  # [1.3.1] named value maps (texts en/he)
    }


async def _sensor_full(session: DB, sensor_id: int) -> tuple[Sensor, Device]:
    s = await session.get(Sensor, sensor_id)
    if s is None:
        raise not_found("Sensor")
    d = await session.get(Device, s.device_id)
    assert d is not None
    return s, d


def _out(
    s: Sensor,
    d: Device,
    reveal: bool = True,
    maint: Any = None,
    eff: Any = None,
    grouping: dict[str, Any] | None = None,
) -> dict:
    return sensor_out(
        s,
        d.name,
        d.group_id,
        reveal_secrets=reveal,
        in_maintenance=bool(maint is not None and maint.in_maintenance(d.id)),
        effective_noise=eff,
        grouping=grouping,
        device_enabled=bool(d.enabled),  # [1.10.0] ש7
    )


async def grouping_fields(
    rt: Any, session: Any, ids: list[int], detail: bool = False
) -> dict[int, dict[str, Any]]:
    """[grouping] device_incident_id / pending_notification (+ the per-rule list on the
    detail endpoint) for a page of sensors."""
    from netmon.services import device_incidents

    out = await device_incidents.sensor_fields(session, rt, ids)
    if not detail:
        for v in out.values():
            v.pop("pending_notifications", None)
    return out


async def _effective(rt: Any, session: Any, ids: list[int]) -> dict[int, Any]:
    """[if-noise] effective event noise values of the sensors (one batch)."""
    return await noise_ov.effective_for_sensors(session, ids, noise_ov.glob_of(rt))


async def _out1(
    rt: Any, session: Any, s: Sensor, d: Device, reveal: bool = True, detail: bool = False
) -> dict:
    eff = (await _effective(rt, session, [s.id])).get(s.id)
    grp = (await grouping_fields(rt, session, [s.id], detail=detail)).get(s.id)
    return _out(s, d, reveal, rt.maintenance, eff, grp)


@router.get("/api/sensors")
async def list_sensors(
    user: Viewer,
    rt: RT,
    session: DB,
    pg: Page,
    device_id: int | None = None,
    group_id: int | None = None,
    status: str | None = None,
    type: str | None = None,  # noqa: A002
    q: str | None = Query(default=None, max_length=255),
    acknowledged: bool | None = None,
    severity: str | None = None,  # [severity] csv of levels (current problem severity)
    sort: str | None = Query(default=None, pattern="^(default|severity)$"),
    alert_rule_id: int | None = None,  # [existing] sensors the rule matches now
) -> dict:
    only: list[int] | None = None
    if alert_rule_id is not None:
        from netmon.services import existing_problems as ep

        spec = await ep.spec_of_rule(session, alert_rule_id)
        only = []
        if spec is not None:
            found = await ep.candidates(session, rt, spec, rt.clock.now(), include_live=True)
            only = [int(x.id) for x in found.existing]
    return await sensors_page(
        session,
        pg.page,
        pg.page_size,
        only=only,
        device_id=device_id,
        group_id=group_id,
        status=csv_list(status),
        types=csv_list(type),
        q=q,
        reveal=user.role == "admin",
        acknowledged=acknowledged,
        maint=rt.maintenance,
        severities=severity_svc.parse_levels(csv_list(severity), ["query", "severity"]),
        sort=sort,
        noise_glob=noise_ov.glob_of(rt),
        rt=rt,
    )


async def sensors_page(
    session: DB,
    page_no: int,
    page_size: int,
    *,
    device_id: int | None = None,
    group_id: int | None = None,
    status: list[str] | None = None,
    types: list[str] | None = None,
    q: str | None = None,
    reveal: bool = True,
    acknowledged: bool | None = None,
    maint: Any = None,
    severities: list[str] | None = None,
    sort: str | None = None,
    noise_glob: dict[str, Any] | None = None,
    rt: Any = None,
    only: list[int] | None = None,
) -> dict:
    stmt = select(Sensor, Device).join(Device, Device.id == Sensor.device_id)
    if only is not None:  # [existing] `alert_rule_id`
        stmt = stmt.where(Sensor.id.in_(only or [0]))
    if severities:
        stmt = stmt.where(Sensor.severity.in_(severities))
    if acknowledged is not None:
        stmt = stmt.where(Sensor.ack_at.isnot(None) if acknowledged else Sensor.ack_at.is_(None))
    if device_id is not None:
        stmt = stmt.where(Sensor.device_id == device_id)
    if group_id is not None:
        inv = await load_inventory(session)
        if group_id not in inv.groups:
            return page([], 0, page_no, page_size)
        stmt = stmt.where(Device.group_id.in_(inv.descendants(group_id)))
    if status:
        stmt = stmt.where(Sensor.status.in_(status))
    if types:
        stmt = stmt.where(Sensor.type.in_(types))
    if q:
        stmt = stmt.where(Sensor.name.ilike(f"%{q}%"))
    total = (await session.execute(select(func.count()).select_from(stmt.subquery()))).scalar_one()
    if sort == "severity":  # [severity] highest first, then the "worst first" order
        from sqlalchemy import case

        rank = case(severity_svc.RANK, value=Sensor.severity, else_=0)
        sev = case(SEVERITY, value=Sensor.status, else_=0)
        stmt = stmt.order_by(
            rank.desc(),
            sev.desc(),
            Sensor.last_status_change_at.asc().nulls_first(),
            Device.name,
            Sensor.name,
            Sensor.id,
        )
    elif status:
        from sqlalchemy import case

        sev = case(SEVERITY, value=Sensor.status, else_=0)
        stmt = stmt.order_by(
            sev.desc(), Sensor.last_status_change_at.asc().nulls_first(), Device.name, Sensor.name
        )
    else:
        stmt = stmt.order_by(Device.name, Sensor.sort_order, Sensor.name, Sensor.id)
    rows = (await session.execute(stmt.offset((page_no - 1) * page_size).limit(page_size))).all()
    eff: dict[int, Any] = {}
    if noise_glob is not None and rows:  # [if-noise]
        eff = await noise_ov.effective_for_sensors(session, [s.id for s, _ in rows], noise_glob)
    grp: dict[int, dict[str, Any]] = {}
    if rt is not None and rows:  # [grouping]
        grp = await grouping_fields(rt, session, [s.id for s, _ in rows])
    return page(
        [_out(s, d, reveal, maint, eff.get(s.id), grp.get(s.id)) for s, d in rows],
        total,
        page_no,
        page_size,
    )


SENSOR_AUDIT_FIELDS = (
    "name",
    "type",
    "device_id",
    "config",
    "interval_s",
    "enabled",
    "sort_order",
    "impact",  # [1.3]
    "severity_down",  # [severity]
    "severity_warning",
    # [if-noise] event noise overrides
    "noise_debounce",
    "noise_flap",
    "noise_debounce_polls",
    "noise_debounce_min_s",
)


def sensor_audit_values(s: Sensor) -> dict[str, Any]:
    """[2b-3] Audited sensor fields (channel overrides as key → limits)."""
    out: dict[str, Any] = {k: getattr(s, k) for k in SENSOR_AUDIT_FIELDS}
    out["channels"] = {
        str(c.get("key")): {k: v for k, v in c.items() if k != "key"}
        for c in (s.channels or [])
        if isinstance(c, dict)
    }
    return out


def sensor_entity(s: Sensor) -> audit.Entity:
    return audit.entity("sensor", s.id, s.name, device_id=s.device_id)


async def check_sensor_egress(type_: str, config: dict[str, Any], host: str | None) -> None:
    """[1.4.1] Early field error for an HTTP sensor URL the SSRF egress filter refuses (the
    filter itself is enforced when the check runs, on every redirect hop)."""
    if type_ != "http":
        return
    from netmon.poller.checks.http import host_for_url
    from netmon.util import egress

    url = str(config.get("url") or "")
    if host:
        url = url.replace("{host}", host_for_url(host))
    reason = await egress.url_block_reason(url)
    if reason:
        raise validation_error(["body", "config", "url"], reason)


@router.post("/api/sensors", status_code=201)
async def create_sensor(body: SensorCreate, _: Admin, rt: RT, session: DB, ctx: Audit) -> dict:
    s = await create_one(rt, session, ctx, body)
    s, device = await _sensor_full(session, s.id)
    return await _out1(rt, session, s, device)


async def create_one(rt: Any, session: Any, ctx: Any, body: SensorCreate) -> Sensor:
    """[ops] The one sensor-create path (`POST /api/sensors`, the `sensors.create_many`
    kind per item): validation, audit `sensor.create`, commit, scheduler upsert,
    `config_changed`. Raises the endpoint's `ApiError`s."""
    tdef = get_type(body.type)
    if tdef.binding_only:  # [infra-F0]
        raise _binding_error()
    _require_type_on(rt, tdef.type)  # [1.10]
    device = await session.get(Device, body.device_id)
    if device is None:
        raise validation_error(["body", "device_id"], "device does not exist")
    passive = tdef.passive  # [2b-3] event sensor: one per device and type
    if passive:
        exists = (
            await session.execute(
                select(Sensor.id).where(Sensor.device_id == device.id, Sensor.type == tdef.type)
            )
        ).first()
        if exists is not None:
            raise ApiError(
                409,
                "conflict",
                "The device already has an event sensor of this type",
                [{"field": "type"}],
            )
        device.event_sensor_optout = [t for t in device.event_sensor_optout or [] if t != tdef.type]
    cfg = validate_config(tdef.type, {} if passive else body.config)
    await check_sensor_egress(tdef.type, cfg, device.host)
    overrides = {} if passive else validate_channel_overrides(tdef.type, body.channels)
    interval = (
        60
        if passive
        else body.interval_s or int(await settings_svc.get(session, "default_interval_s"))
    )
    impact = body.impact  # [1.3] interface sensors default by port importance
    if impact is None:
        impact = "critical"
        if tdef.type == "snmp_interface":
            from netmon.services.impact import interface_impact, sensor_if_index

            impact = await interface_impact(session, device.id, sensor_if_index(cfg))
    s = Sensor(
        device_id=device.id,
        impact=impact,
        severity_down=body.severity_down,  # [severity]
        severity_warning=body.severity_warning,
        name=(body.name or "").strip() or default_sensor_name(tdef.type, cfg),
        type=tdef.type,
        config=cfg,
        interval_s=interval,
        enabled=body.enabled,
        status=(
            ("up" if passive else "unknown") if (body.enabled and device.enabled) else "paused"
        ),
        status_message=IDLE_MESSAGES.get(tdef.type, "") if passive else "",
        state={},
        sort_order=body.sort_order,
        channels=build_channels(tdef.type, overrides, cfg),
        origin="manual",  # [template-switch]
    )
    if body.event_noise is not None and not passive:  # [if-noise] polled sensors only
        noise_ov.apply(s, body.event_noise.changes())
    if passive:
        for ch in s.channels:
            ch.last_value, ch.status = 0.0, s.status if s.status == "up" else "unknown"
    session.add(s)
    await session.flush()
    await audit.record(
        session, ctx, "sensor.create", sensor_entity(s), audit.created(sensor_audit_values(s))
    )
    await session.commit()
    if rt.scheduler:
        await rt.scheduler.upsert(s.id)
    rt.config_changed("sensor", s.id, "created")
    return s


@router.get("/api/sensors/{sensor_id}")
async def get_sensor(sensor_id: int, user: Viewer, rt: RT, session: DB) -> dict:
    s, d = await _sensor_full(session, sensor_id)
    out = await _out1(rt, session, s, d, user.role == "admin", detail=True)
    # [1.10.0] ש7: the last check result that could not be saved (detail only, additive)
    from netmon.poller.guard import write_failed_fields

    out.update(write_failed_fields(s))
    # [1.10.0] owner item 3: `status_cause` / `status_hints` while the message is a connection
    # failure (the detail endpoint only; absent otherwise)
    out.update(status_cause_of(s, d.host))
    return out


@router.patch("/api/sensors/{sensor_id}")
async def patch_sensor(
    sensor_id: int, body: SensorPatch, _: Admin, rt: RT, session: DB, ctx: Audit
) -> dict:
    s, d = await _sensor_full(session, sensor_id)
    before = sensor_audit_values(s)
    fields = body.model_fields_set
    if is_passive(s.type):  # [2b-3] event sensors: name, enabled, sort_order ([1.3] impact)
        fields = fields & {
            "name",
            "enabled",
            "sort_order",
            "impact",
            "severity_down",  # [severity]
            "severity_warning",
        }
    if SENSOR_TYPES[s.type].binding_only and (  # [infra-F0] config / type follow the binding
        ("type" in fields and body.type is not None and body.type != s.type)
        or ("config" in fields and body.config is not None and body.config != s.config)
    ):
        raise _binding_error()
    if SENSOR_TYPES[s.type].binding_only:
        fields = fields - {"config", "type"}  # unchanged values: nothing to apply
    if "type" in fields and body.type is not None and body.type != s.type:
        raise ApiError(400, "invalid_sensor_type", "The sensor type cannot be changed")
    if "config" in fields and body.config is not None:
        old = dict(s.config)
        s.config = validate_config(s.type, body.config, base=dict(s.config))
        await check_sensor_egress(s.type, s.config, d.host)
        if s.type == "snmp_interface" and s.config.get("if_index") != old.get("if_index"):
            s.state = {}  # different interface: counters are no longer comparable
        if s.type == "snmp_custom":
            changed = any(
                s.config.get(k) != old.get(k) for k in ("oid", "value_type", "percent_of_oid")
            )
            # absent percent_base = "total" (2b-1 sensors): sending "total" is no change
            if (s.config.get("percent_base") or "total") != (old.get("percent_base") or "total"):
                changed = True
            if changed:
                s.state = {}
            sync_channel_units(s)
    if "channels" in fields and body.channels is not None:
        if SENSOR_TYPES[s.type].binding_only:  # [infra-F0] the channels are the snapshot's
            apply_channel_overrides(s, _binding_channel_overrides(s, body.channels))
        else:
            apply_channel_overrides(s, validate_channel_overrides(s.type, body.channels))
    if "name" in fields and body.name:
        s.name = body.name.strip()
    if "interval_s" in fields and body.interval_s is not None:
        s.interval_s = body.interval_s
    if "sort_order" in fields and body.sort_order is not None:
        s.sort_order = body.sort_order
    if "impact" in fields and body.impact is not None:
        s.impact = body.impact  # [1.3]
    for key in ("severity_down", "severity_warning"):  # [severity] null clears
        if key in fields:
            setattr(s, key, getattr(body, key))
    noise_changed = False  # [if-noise] overrides (polled sensors; ignored for event sensors)
    if "event_noise" in fields and body.event_noise is not None:
        noise_changed = noise_ov.apply(s, body.event_noise.changes())
    evs = []
    if "enabled" in fields and body.enabled is not None and body.enabled != s.enabled:
        s.enabled = body.enabled
        target = "paused" if not (s.enabled and d.enabled) else "unknown"
        if is_passive(s.type):
            # pausing clears the conditions; resuming starts from `up`
            if rt.event_sensors is not None:
                await rt.event_sensors.clear_in_session(session, s)
            if target == "unknown":
                target = "up"
        ev = await set_sensor_status(
            session,
            s,
            d,
            target,
            in_maintenance=rt.maintenance is not None and rt.maintenance.in_maintenance(d.id),
        )
        if ev is not None:
            evs.append(ev)
    changes = audit.diff(before, sensor_audit_values(s))
    if changes:
        await audit.record(session, ctx, "sensor.update", sensor_entity(s), changes)
    if s.link_id is not None:  # [1.11 stage B] a template field the user changed: an override
        from netmon.links.device_links import OVERRIDABLE

        marked = {f: True for f in OVERRIDABLE if f in changes}
        if marked and any(not (s.overrides or {}).get(f) for f in marked):
            s.overrides = {**(s.overrides or {}), **marked}
    await session.commit()
    events_svc.published(rt, evs)
    if {"impact", "severity_down", "severity_warning"} & set(changes):
        await severity_svc.reresolve_now(rt, ctx, sensor_ids=[s.id], reason=_reason(changes))
        await session.refresh(s)
    if noise_changed and rt.event_noise is not None:
        await rt.event_noise.release()  # [if-noise] OFF now: shown / settled at once
    s, d = await _sensor_full(session, sensor_id)
    if rt.scheduler:
        await rt.scheduler.upsert(s.id)
    rt.config_changed("sensor", s.id, "updated")
    return await _out1(rt, session, s, d)


def _locked_sensors(ids: list[int]) -> Select[tuple[Sensor]]:
    """`SELECT ... FOR UPDATE` of the sensors of a bulk operation, locked in ascending id
    order: two concurrent bulk operations on overlapping sets then wait for each other
    instead of deadlocking (without ORDER BY the lock order is the scan's row order)."""
    return select(Sensor).where(Sensor.id.in_(ids)).order_by(Sensor.id).with_for_update()


# ---------------------------------------------------------------- [ops] shared bulk work
# The synchronous endpoints below and the operation kinds `sensors.bulk_*`
# (netmon.operations.kinds.sensors) run the same functions over the same locked rows: the
# endpoint over all ids in one transaction, the kind over batches of
# `operations_sensor_batch_size`, each its own transaction.
async def sync_ceiling(session: Any, n: int, kind: str, what: str = "sensors") -> None:
    """[ops] The former fixed `max_length=1000` of a synchronous bulk endpoint, now the setting
    `sensor_bulk_sync_max`: above it `422` naming the operation kind that has no ceiling."""
    mx = int(await settings_svc.get(session, "sensor_bulk_sync_max"))
    if n > mx:
        raise ApiError(
            422,
            "validation_error",
            f"At most {mx} {what} per request; use POST /api/operations (kind {kind}) for more",
            [
                {
                    "loc": ["body", "sensor_ids"],
                    "msg": f"at most {mx} items",
                    "max": mx,
                    "use_kind": kind,
                }
            ],
        )


async def impact_rows(
    session: Any, ctx: Any, rows: list[Sensor], impact: str
) -> tuple[list[int], set[int]]:
    """Set the impact of the locked `rows` (one `sensor.update` audit row per changed sensor).
    Returns (changed sensor ids, their devices). The caller commits, then `impact_after`."""
    devices: set[int] = set()
    changed: list[int] = []
    for s in rows:
        if s.impact == impact:
            continue
        devices.add(s.device_id)
        changed.append(s.id)
        await audit.record(
            session, ctx, "sensor.update", sensor_entity(s), {"impact": [s.impact, impact]}
        )
        s.impact = impact
    return changed, devices


async def impact_after(rt: Any, ctx: Any, changed: list[int], devices: set[int]) -> None:
    for device_id in sorted(devices):  # one message per device, not per sensor
        rt.config_changed("device", device_id, "updated")
    if changed:  # [severity] the impact is an input of the mapping
        await severity_svc.reresolve_now(rt, ctx, sensor_ids=changed, reason="impact")


async def severity_rows(
    session: Any, ctx: Any, rows: list[Sensor], values: dict[str, Any]
) -> tuple[list[int], set[int]]:
    """Set / clear the severity overrides in `values` (only the keys sent)."""
    changed: list[int] = []
    devices: set[int] = set()
    for s in rows:
        diff = {k: [getattr(s, k), v] for k, v in values.items() if getattr(s, k) != v}
        if not diff:
            continue
        await audit.record(session, ctx, "sensor.update", sensor_entity(s), diff)
        for k, (_old, new) in diff.items():
            setattr(s, k, new)
        changed.append(s.id)
        devices.add(s.device_id)
    return changed, devices


async def severity_after(rt: Any, ctx: Any, changed: list[int], devices: set[int]) -> None:
    for device_id in sorted(devices):
        rt.config_changed("device", device_id, "updated")
    if changed:
        await severity_svc.reresolve_now(rt, ctx, sensor_ids=changed, reason="override")


async def noise_rows(
    session: Any, ctx: Any, rows: list[Sensor], changes: dict[str, Any]
) -> tuple[list[int], set[int], int]:
    """Set the event noise overrides; event sensors are skipped. Returns (changed, devices,
    skipped event sensors)."""
    changed: list[int] = []
    devices: set[int] = set()
    skipped = 0
    for s in rows:
        if is_passive(s.type):
            skipped += 1
            continue
        before = noise_ov.audit_values(s)
        if not noise_ov.apply(s, changes):
            continue
        await audit.record(
            session,
            ctx,
            "sensor.update",
            sensor_entity(s),
            audit.diff(before, noise_ov.audit_values(s)),
        )
        changed.append(s.id)
        devices.add(s.device_id)
    return changed, devices, skipped


async def noise_after(rt: Any, devices: set[int]) -> None:
    """After the commit of `noise_rows` (the caller releases `rt.event_noise` once)."""
    for device_id in sorted(devices):
        rt.config_changed("device", device_id, "updated")


def severity_keys(body: Any) -> list[str]:
    return [k for k in ("severity_down", "severity_warning") if k in body.model_fields_set]


# ---------------------------------------------------------------- [1.3] bulk impact
@router.post("/api/sensors/bulk-impact")
async def bulk_impact(body: BulkImpactIn, _: Admin, rt: RT, session: DB, ctx: Audit) -> dict:
    """Set the impact of up to `sensor_bulk_sync_max` sensors (one `sensor.update` audit row
    per changed sensor). Unknown ids -> 422 (nothing changed)."""
    await sync_ceiling(session, len(body.sensor_ids), "sensors.bulk_impact")
    ids = sorted(set(body.sensor_ids))
    rows = (await session.execute(_locked_sensors(ids))).scalars().all()
    missing = sorted(set(ids) - {s.id for s in rows})
    if missing:
        raise validation_error(["body", "sensor_ids"], f"unknown sensor ids: {missing[:20]}")
    changed, devices = await impact_rows(session, ctx, list(rows), body.impact)
    await session.commit()
    await impact_after(rt, ctx, changed, devices)
    return {"updated": len(changed)}


def _reason(changes: dict[str, Any]) -> str:
    """[severity] audit `reason` of a re-resolution."""
    return "override" if {"severity_down", "severity_warning"} & set(changes) else "impact"


# ---------------------------------------------------------------- [severity] bulk override
@router.post("/api/sensors/bulk-severity")
async def bulk_severity(body: BulkSeverityIn, _: Admin, rt: RT, session: DB, ctx: Audit) -> dict:
    """Set / clear the severity overrides of up to `sensor_bulk_sync_max` sensors (one
    `sensor.update` audit row per changed sensor; active problems re-resolved). Unknown ids ->
    422 (nothing changed). Omitted keys keep each sensor's value; at least one is required."""
    await sync_ceiling(session, len(body.sensor_ids), "sensors.bulk_severity")
    keys = severity_keys(body)
    if not keys:
        raise validation_error(["body"], "give severity_down and/or severity_warning")
    ids = sorted(set(body.sensor_ids))
    rows = (await session.execute(_locked_sensors(ids))).scalars().all()
    missing = sorted(set(ids) - {s.id for s in rows})
    if missing:
        raise validation_error(["body", "sensor_ids"], f"unknown sensor ids: {missing[:20]}")
    values = {k: getattr(body, k) for k in keys}
    changed, devices = await severity_rows(session, ctx, list(rows), values)
    await session.commit()
    await severity_after(rt, ctx, changed, devices)
    return {"updated": len(changed)}


# ---------------------------------------------------------------- [if-noise] bulk overrides
@router.post("/api/sensors/bulk-event-noise")
async def bulk_event_noise(
    body: BulkEventNoiseIn, _: Admin, rt: RT, session: DB, ctx: Audit
) -> dict:
    """Set the event noise overrides of up to `sensor_bulk_sync_max` sensors (omitted keys keep
    each sensor's value; one `sensor.update` audit row per changed sensor). Event sensors (trap
    / syslog / ...) are skipped: the protections only apply to polled sensors. Unknown ids ->
    422."""
    await sync_ceiling(session, len(body.sensor_ids), "sensors.bulk_event_noise")
    ids = sorted(set(body.sensor_ids))
    rows = (await session.execute(_locked_sensors(ids))).scalars().all()
    missing = sorted(set(ids) - {s.id for s in rows})
    if missing:
        raise validation_error(["body", "sensor_ids"], f"unknown sensor ids: {missing[:20]}")
    changed, devices, _skipped = await noise_rows(
        session, ctx, list(rows), body.event_noise.changes()
    )
    await session.commit()
    if changed and rt.event_noise is not None:
        await rt.event_noise.release()
    await noise_after(rt, devices)
    return {"updated": len(changed)}


# ---------------------------------------------------------------- bulk delete
@router.post("/api/sensors/bulk-delete")
async def bulk_delete(body: BulkDeleteIn, _: Admin, rt: RT, session: DB, ctx: Audit) -> dict:
    """Delete up to `sensor_bulk_sync_max` sensors with their history, in one transaction (one
    `sensor.delete` audit row per sensor, as the single DELETE). Unknown ids -> 422 (nothing
    deleted)."""
    await sync_ceiling(session, len(body.sensor_ids), "sensors.bulk_delete")
    ids = sorted(set(body.sensor_ids))
    # [1.9] root first (services.sensors.lock_device_roots): groups, devices (each with the
    # groups / devices that depend on these sensors: their ON DELETE SET NULL), then the sensors
    await lock_roots(session, ids, dependents=True)
    rows = (await session.execute(_locked_sensors(ids))).scalars().all()
    missing = sorted(set(ids) - {s.id for s in rows})
    if missing:
        raise validation_error(["body", "sensor_ids"], f"unknown sensor ids: {missing[:20]}")
    devices = await delete_rows(session, ctx, list(rows))
    await session.commit()
    await after_delete(rt, devices, ids)
    return {"deleted": len(ids)}


async def delete_rows(
    session: Any, ctx: Any, rows: list[Sensor], *, reason: str | None = None
) -> list[int]:
    """The one sensor-delete path (single, bulk, [1.8.1] port mark removed): a `sensor.delete`
    audit row per sensor (`reason` e.g. `port_mark_removed`), the event-sensor opt-out, the
    delete. The caller commits, then calls `after_delete`. Returns the devices touched."""
    for s in sorted(rows, key=lambda x: x.id):
        await audit.record(
            session,
            ctx,
            "sensor.delete",
            sensor_entity(s),
            audit.deleted(sensor_audit_values(s)),
            reason=reason,
        )
        if is_passive(s.type):  # [2b-3] a deleted event sensor is not re-created
            dev = await session.get(Device, s.device_id)
            if dev is not None and s.type not in (dev.event_sensor_optout or []):
                dev.event_sensor_optout = [*(dev.event_sensor_optout or []), s.type]
        await session.delete(s)
    return sorted({s.device_id for s in rows})


async def after_delete(rt: Any, device_ids: list[int], ids: list[int]) -> None:
    """After the commit of `delete_rows`: incidents, scheduler, history, WebSocket."""
    if rt.alerts is not None:  # [grouping] deleted members are dropped from their incidents
        await rt.alerts.members_changed(device_ids)
    if rt.scheduler:
        for sensor_id in ids:
            rt.scheduler.remove(sensor_id)
    rt.spawn(delete_sensor_measurements(rt, ids))
    for sensor_id in ids:
        rt.config_changed("sensor", sensor_id, "deleted")


# ---------------------------------------------------------------- [2b-1] acknowledge
def _ack_ws(rt: RT, s: Sensor) -> None:
    from netmon.services.serialize import acknowledgement_out

    rt.hub.broadcast(
        "sensor.ack",
        {"id": s.id, "device_id": s.device_id, "acknowledgement": acknowledgement_out(s)},
    )


@router.post("/api/sensors/{sensor_id}/acknowledge")
async def acknowledge(
    sensor_id: int,
    user: Admin,
    rt: RT,
    session: DB,
    ctx: Audit,
    body: AcknowledgeIn | None = None,
) -> dict:
    body = body or AcknowledgeIn()
    # [next] root first (group -> device -> sensor): the event written below takes FOR KEY
    # SHARE on the device; after the sensor lock that deadlocks with a device delete
    await lock_roots(session, [sensor_id])
    s = (
        await session.execute(select(Sensor).where(Sensor.id == sensor_id).with_for_update())
    ).scalar_one_or_none()
    if s is None:
        raise not_found("Sensor")
    d = await session.get(Device, s.device_id)
    assert d is not None
    if s.status not in ("down", "warning"):
        raise ApiError(
            409,
            "not_acknowledgeable",
            f"Only down or warning sensors can be acknowledged (status is {s.status})",
        )
    comment = body.comment.strip()
    s.ack_at = rt.clock.now()
    s.ack_user_id = user.id
    s.ack_by = user.username
    s.ack_comment = comment
    s.ack_status = s.status
    ev = await events_svc.add_event(
        session,
        "acknowledge",
        f"Acknowledged by {user.username}" + (f": {comment}" if comment else ""),
        sensor_id=s.id,
        device_id=d.id,
        group_id=d.group_id,
        sensor_name=s.name,
        device_name=d.name,
        old_status=s.status,
        new_status=s.status,
        in_maintenance=rt.maintenance is not None and rt.maintenance.in_maintenance(d.id),
    )
    await audit.record(
        session,
        ctx,
        "sensor.acknowledge",
        sensor_entity(s),
        {"status": [s.status, s.status], "comment": [None, comment]},
    )
    await session.commit()
    events_svc.published(rt, [ev])
    _ack_ws(rt, s)
    if rt.alerts is not None:
        rt.alerts.request_acknowledged(s.id)
    rt.request_rollup()
    return await _out1(rt, session, s, d)


@router.delete("/api/sensors/{sensor_id}/acknowledge")
async def unacknowledge(sensor_id: int, user: Admin, rt: RT, session: DB, ctx: Audit) -> dict:
    # [next] root first (group -> device -> sensor): the event written below takes FOR KEY
    # SHARE on the device; after the sensor lock that deadlocks with a device delete
    await lock_roots(session, [sensor_id])
    s = (
        await session.execute(select(Sensor).where(Sensor.id == sensor_id).with_for_update())
    ).scalar_one_or_none()
    if s is None:
        raise not_found("Sensor")
    d = await session.get(Device, s.device_id)
    assert d is not None
    if s.ack_at is None:
        return await _out1(rt, session, s, d)
    events_svc.clear_ack(s)
    ev = await events_svc.add_event(
        session,
        "acknowledge",
        f"Acknowledgement removed by {user.username}",
        sensor_id=s.id,
        device_id=d.id,
        group_id=d.group_id,
        sensor_name=s.name,
        device_name=d.name,
        old_status=s.status,
        new_status=s.status,
        in_maintenance=rt.maintenance is not None and rt.maintenance.in_maintenance(d.id),
    )
    await audit.record(session, ctx, "sensor.unacknowledge", sensor_entity(s))
    await session.commit()
    events_svc.published(rt, [ev])
    _ack_ws(rt, s)
    if rt.alerts is not None:
        rt.alerts.request_unacknowledged(s.id)
    rt.request_rollup()
    return await _out1(rt, session, s, d)


@router.delete("/api/sensors/{sensor_id}", status_code=204)
async def delete_sensor(sensor_id: int, _: Admin, rt: RT, session: DB, ctx: Audit) -> Response:
    # [1.9] the lock order of every alerting writer (services.sensors.lock_device_roots):
    # group, device, then the sensor FOR UPDATE; the DELETE then cascades to its alert_state
    # rows. Those writers take the sensor's FOR KEY SHARE before its rows, so whichever comes
    # second waits at the sensor row holding nothing the other one needs. The groups / devices
    # that depend on the sensor (ON DELETE SET NULL) are locked with the roots.
    await lock_roots(session, [sensor_id], dependents=True)
    s = (await session.execute(_locked_sensors([sensor_id]))).scalar_one_or_none()
    if s is None:
        raise not_found("Sensor")
    devices = await delete_rows(session, ctx, [s])
    await session.commit()
    await after_delete(rt, devices, [sensor_id])
    return Response(status_code=204)


def _passive_error() -> ApiError:
    return ApiError(
        409, "sensor_passive", "Event sensors are passive: they are driven by traps and syslog"
    )


@router.post("/api/sensors/test")
async def test_sensor(body: SensorTestIn, _: Admin, rt: RT, session: DB) -> dict:
    tdef = get_type(body.type)
    if tdef.binding_only:  # [infra-F0]
        raise _binding_error()
    _require_type_on(rt, tdef.type)  # [1.10]
    if tdef.passive:
        raise _passive_error()
    cfg = validate_config(tdef.type, body.config)
    overrides = validate_channel_overrides(tdef.type, body.channels)
    creds: dict[str, Any] = {}
    if body.device_id is not None:
        device = await session.get(Device, body.device_id)
        if device is None:
            raise validation_error(["body", "device_id"], "device does not exist")
        host = device.host
        if tdef.requires_snmp:
            if body.snmp_credentials is not None:
                from netmon.services import conn_profiles

                # [profiles] merged over the device's own manual data only (never over the
                # dormant data of a device in mode profile)
                own = (
                    None
                    if "snmp" in await conn_profiles.node_state(session, "device", device.id)
                    else device.snmp_credentials
                )
                creds = {
                    **DEFAULT_SNMP,
                    **merge_snmp(
                        body.snmp_credentials, secretbox.open_snmp(own, "device", device.id)
                    ),
                }
            else:
                creds = await effective_credentials(session, device)
    elif body.host:
        host = body.host
        if tdef.requires_snmp:
            if body.snmp_credentials is not None:
                creds = {**DEFAULT_SNMP, **merge_snmp(body.snmp_credentials, None)}
            else:
                creds = dict(DEFAULT_SNMP)
    else:
        raise validation_error(["body", "device_id"], "device_id or host is required")
    from netmon.services.sensors import check_language

    lang = await check_language(session, cfg)  # [1.3.1]
    await session.close()
    ctx = CheckContext(None, tdef.type, cfg, host, creds, {}, timeout_s=60.0, lang=lang)
    raw, duration, checked_at = await execute_check(ctx, rt.semaphore)
    ev = evaluate(raw, default_thresholds(tdef.type, overrides, cfg), duration, checked_at)
    return check_result_out(ev, host)


@router.post("/api/sensors/{sensor_id}/run")
async def run_sensor(sensor_id: int, _: Admin, rt: RT, session: DB) -> dict:
    s, d = await _sensor_full(session, sensor_id)
    if is_passive(s.type):
        raise _passive_error()
    if not (s.enabled and d.enabled):
        raise ApiError(
            409, "sensor_paused", "The sensor or its device is paused; resume it to run a check"
        )
    ctx = await build_context(session, s, d)
    await session.close()
    raw, duration, checked_at = await execute_check(ctx, rt.semaphore)
    from netmon.poller.guard import WriteGaveUp

    try:
        ev = await persist(rt, sensor_id, raw, duration, checked_at)
    except WriteGaveUp as exc:  # [1.10.0] ש7: logged and counted by persist
        raise ApiError(
            503,
            "check_not_saved",
            "The check ran but its result could not be saved: the sensor is locked by another "
            "database change. Try again shortly",
            [{"reason": f"{exc.kind}_timeout"}],
        ) from None
    if ev is None:
        raise not_found("Sensor")
    return check_result_out(ev, ctx.host)


def _parse_dt(value: str, loc: str) -> datetime:
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00").replace(" ", "+"))
    except ValueError as exc:
        raise validation_error(["query", loc], "must be an ISO-8601 timestamp") from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt


@router.get("/api/sensors/{sensor_id}/history")
async def sensor_history(
    sensor_id: int,
    request: Request,
    _: Viewer,
    rt: RT,
    session: DB,
    range: str | None = None,  # noqa: A002
    channels: str | None = None,
) -> dict:
    s, _d = await _sensor_full(session, sensor_id)
    q_from, q_to = request.query_params.get("from"), request.query_params.get("to")
    if q_from or q_to:
        if not (q_from and q_to):
            raise validation_error(["query", "from"], "from and to must be given together")
        start, end = _parse_dt(q_from, "from"), _parse_dt(q_to, "to")
        if end <= start:
            raise validation_error(["query", "to"], "must be after from")
    else:
        r = range or "24h"
        if r not in history_svc.RANGES:
            raise validation_error(["query", "range"], "must be one of 1h, 24h, 7d, 30d")
        start, end = history_svc.range_bounds(r, datetime.now(UTC))
    tdef = SENSOR_TYPES[s.type]
    units = {c.key: c.unit for c in s.channels}
    wanted = csv_list(channels)
    chan_list = [(c.key, units.get(c.key, c.unit)) for c in tdef.channels]
    if wanted:
        unknown = [w for w in wanted if w not in units]
        if unknown:
            raise validation_error(["query", "channels"], f"unknown channel(s): {unknown}")
        chan_list = [c for c in chan_list if c[0] in wanted]
    return await history_svc.query_history(
        session,
        timescale=rt.timescale_enabled,
        sensor_id=sensor_id,
        channels=chan_list,
        start=start,
        end=end,
    )


@router.get("/api/sensors/{sensor_id}/events")
async def sensor_events(
    sensor_id: int,
    _: Viewer,
    session: DB,
    pg: Page,
    kind: str | None = None,
    status: str | None = None,
    since: str | None = None,
    until: str | None = None,
    severity: str | None = None,  # [severity]
    sort: str | None = Query(default=None, pattern="^(time|severity)$"),
    noise: str | None = Query(default=None, pattern="^(hide|include|only)$"),  # [if-noise]
) -> dict:
    if await session.get(Sensor, sensor_id) is None:
        raise not_found("Sensor")
    return await list_events_impl(
        session,
        pg,
        sensor_id=sensor_id,
        kind=kind,
        status=status,
        since=since,
        until=until,
        severity=severity,
        sort=sort,
        noise=noise,
    )
