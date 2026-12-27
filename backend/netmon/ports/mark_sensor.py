"""[1.8.1] The interface sensor of a port the user marks important (api.md "[1.8.1] Important
port: automatic interface sensor").

With the settings key `important_port_auto_sensor` ON (the default), the manual importance of a
port (`PUT /api/devices/{id}/ports/{if_index}/importance`) also manages the port's
`snmp_interface` sensor:

- marked **important** (`true`): the port's interface sensor is created as the device's template
  defines it (type, channel overrides, interval, name = the port name, as a template apply makes
  it) with impact `critical`; a device without a template that defines interfaces gets the generic
  SNMP template's interface sensor. An existing sensor of the port is kept (never a second one)
  and its impact raised to `critical`.
- the mark **removed** (`true` -> `false`): every interface sensor of the port is deleted (with its
  history), also one a template created, through the manual sensor-delete path.
- `true` -> **auto** (`null`): the sensors stay when the criteria alone make the port important
  (`description` and the counted criteria), else they are deleted as above.

Only the manual mark acts: a port important by the criteria alone gets nothing, and `false` /
`null` set from any other state changes no sensor. No SNMP: the sensor is built from the stored
port inventory row, so an unreachable device still gets its sensor (it reports what it reports).
Nothing is ever sent to the device. With the key OFF the mark behaves as in 1.8.0."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select

from netmon.models import Device, Sensor
from netmon.ports.importance import ALWAYS, DeviceImportance, device_importance, load_overrides

SETTING = "important_port_auto_sensor"
GENERIC_TEMPLATE = "generic_snmp"
REASON_MARK = "port_marked_important"
REASON_UNMARK = "port_mark_removed"
TEMPLATE_PREFIX = "template:"


async def enabled(session: Any) -> bool:
    from netmon.services import settings as settings_svc

    return bool(await settings_svc.get(session, SETTING))


async def marked_ports(session: Any, device_id: int) -> set[int]:
    """The ifIndexes the user marked important, when the automatic sensor is ON (template
    apply keeps their sensors); empty when OFF (1.8.0 behaviour)."""
    if not await enabled(session):
        return set()
    return {i for i, v in (await load_overrides(session, device_id)).items() if v}


async def port_sensors(session: Any, device_id: int, if_index: int) -> list[Sensor]:
    """The device's `snmp_interface` sensors of one ifIndex (normally one), by id. [1.10 fix]
    A sensor belongs to the port it follows by name (services.if_identity, against the stored
    port inventory), also before its next poll re-points it."""
    from netmon.ports.read import stored_names
    from netmon.services.if_identity import target_index

    rows = (
        (
            await session.execute(
                select(Sensor)
                .where(Sensor.device_id == device_id, Sensor.type == "snmp_interface")
                .order_by(Sensor.id)
            )
        )
        .scalars()
        .all()
    )
    if not rows:
        return []
    names = await stored_names(session, device_id)
    return [s for s in rows if target_index(s.config, names) == int(if_index)]


def criteria_important(imp: DeviceImportance | None, if_index: int) -> bool:
    """The port is important without the user's mark (counted criteria / description)."""
    if imp is None:
        return False
    return any(
        r != "marked" and (r in imp.criteria or r in ALWAYS)
        for r in imp.reasons.get(int(if_index), [])
    )


async def interface_template(session: Any, device_id: int) -> tuple[str, dict[str, Any], bool]:
    """(template id, its `snmp_interfaces` entry, from the device's own template) used for a new
    interface sensor. The device's template = the most recently applied one (`sensors.origin`
    `template:<id>`, highest sensor id first) that still exists and defines interfaces; else the
    generic SNMP template."""
    from netmon.templates.builtin import get_template

    seen: set[str] = set()
    for origin in (
        await session.execute(
            select(Sensor.origin)
            .where(Sensor.device_id == device_id, Sensor.origin.like(f"{TEMPLATE_PREFIX}%"))
            .order_by(Sensor.id.desc())
        )
    ).scalars():
        tid = str(origin)[len(TEMPLATE_PREFIX) :]
        if tid in seen:
            continue
        seen.add(tid)
        t = get_template(tid)
        entry = _iface_entry(t)
        if entry is not None:
            return tid, entry, True
    entry = _iface_entry(get_template(GENERIC_TEMPLATE))
    return GENERIC_TEMPLATE, entry or {"kind": "snmp_interfaces"}, False


def _iface_entry(t: dict[str, Any] | None) -> dict[str, Any] | None:
    if t is None:
        return None
    return next((e for e in t.get("entries", []) if e.get("kind") == "snmp_interfaces"), None)


def _ref(s: Sensor, **extra: Any) -> dict[str, Any]:
    return {"sensor_id": s.id, "name": s.name, **extra}


@dataclass
class Effect:
    """What the mark does to the port's sensors (`PortSensorEffect`)."""

    auto_sensor: bool
    dry_run: bool
    sensor_created: dict[str, Any] | None = None
    impact_raised: list[dict[str, Any]] = field(default_factory=list)
    sensor_deleted: list[dict[str, Any]] = field(default_factory=list)
    sensor_kept: list[dict[str, Any]] = field(default_factory=list)
    # private: what to build / change
    _create: dict[str, Any] | None = None
    _raise: list[Sensor] = field(default_factory=list)
    _delete: list[Sensor] = field(default_factory=list)

    def delete_ids(self) -> list[int]:
        """The sensors this effect deletes (their dependents are locked with the roots)."""
        return sorted(s.id for s in self._delete)

    def out(self) -> dict[str, Any]:
        return {
            "auto_sensor": self.auto_sensor,
            "dry_run": self.dry_run,
            "sensor_created": self.sensor_created,
            "impact_raised": self.impact_raised,
            "sensor_deleted": self.sensor_deleted,
            "sensor_kept": self.sensor_kept,
        }


async def plan(
    session: Any,
    device_id: int,
    port: Any,
    old: bool | None,
    new: bool | None,
    *,
    dry_run: bool,
) -> Effect:
    """The effect of changing the port's manual importance from `old` to `new` (nothing
    written). `port`: its `switch_ports` row (if_index, name, descr)."""
    eff = Effect(auto_sensor=await enabled(session), dry_run=dry_run)
    if not eff.auto_sensor:
        return eff
    idx = int(port.if_index)
    if new is True:  # (also a repeated `true`: makes sure the sensor exists)
        sensors = await port_sensors(session, device_id, idx)
        if sensors:
            eff._raise = [s for s in sensors if s.impact != "critical"]
            eff.impact_raised = [_ref(s, old_impact=s.impact) for s in eff._raise]
            eff.sensor_kept = [_ref(s) for s in sensors if s.impact == "critical"]
            return eff
        tid, entry, own = await interface_template(session, device_id)
        name = (port.name or port.descr or f"Interface {idx}")[:128]
        eff._create = {
            "if_index": idx,
            "template_id": tid,
            "entry": entry,
            "own": own,
            "name": name,
        }
        eff.sensor_created = {
            "sensor_id": None,
            "name": name,
            "impact": "critical",
            "template_id": tid,
            "device_template": own,
        }
        return eff
    if old is not True:
        return eff  # only removing the user's "important" mark deletes
    sensors = await port_sensors(session, device_id, idx)
    if not sensors:
        return eff
    keep = new is None and criteria_important(await device_importance(session, device_id), idx)
    if keep:
        eff.sensor_kept = [_ref(s) for s in sensors]
    else:
        eff._delete = sensors
        eff.sensor_deleted = [_ref(s) for s in sensors]
    return eff


async def apply(
    session: Any, ctx: Any, device: Device, eff: Effect
) -> Callable[[Any], Awaitable[None]]:
    """Carry out a planned effect in the caller's transaction (audited with the mark's actor and
    `reason`). Returns the after-commit step (scheduler, history, WebSocket, severity).

    [1.9] The caller holds the device's roots (`services.sensors.lock_device_roots`, with
    `dependents_of=eff.delete_ids()`) since before its first write, before any row of the
    device (lock order groups -> devices -> sensors -> ...); the sensors are then locked
    FOR UPDATE in ascending id order."""
    from netmon.api.sensors import _locked_sensors, delete_rows, sensor_audit_values, sensor_entity
    from netmon.poller.sensor_types import validate_channel_overrides, validate_config
    from netmon.services import audit
    from netmon.services import settings as settings_svc
    from netmon.services.sensors import build_channels

    created: Sensor | None = None
    raised_ids: list[int] = []
    deleted_ids: list[int] = []
    if eff._create is not None:
        c = eff._create
        cfg = validate_config("snmp_interface", {"if_index": c["if_index"], "if_name": c["name"]})
        overrides = validate_channel_overrides("snmp_interface", c["entry"].get("channels") or [])
        interval = c["entry"].get("interval_s") or int(
            await settings_svc.get(session, "default_interval_s")
        )
        next_sort = (
            await session.execute(
                select(Sensor.sort_order)
                .where(Sensor.device_id == device.id)
                .order_by(Sensor.sort_order.desc())
                .limit(1)
            )
        ).scalar()
        created = Sensor(
            device_id=device.id,
            impact="critical",
            name=c["name"],
            type="snmp_interface",
            config=cfg,
            interval_s=int(interval),
            enabled=True,
            status="unknown" if device.enabled else "paused",
            status_message="",
            state={},
            sort_order=(next_sort if next_sort is not None else -1) + 1,
            channels=build_channels("snmp_interface", overrides, cfg),
            # as a template apply makes it; the generic fallback counts as a default sensor
            origin=f"{TEMPLATE_PREFIX}{c['template_id']}" if c["own"] else "auto",
        )
        session.add(created)
        if c["own"]:  # [1.11] dual-write: the sensor belongs to the device's template link
            from netmon.links.schema1 import attach as attach_link
            from netmon.templates import registry

            await attach_link(
                session, device.id, registry.current().by_id.get(c["template_id"]), [created]
            )
        await session.flush()
        await audit.record(
            session,
            ctx,
            "sensor.create",
            sensor_entity(created),
            audit.created(sensor_audit_values(created)),
            reason=REASON_MARK,
        )
        assert eff.sensor_created is not None
        eff.sensor_created["sensor_id"] = created.id
    if eff._raise:
        ids = sorted(s.id for s in eff._raise)
        for s in (await session.execute(_locked_sensors(ids))).scalars().all():
            if s.impact == "critical":
                continue
            await audit.record(
                session,
                ctx,
                "sensor.update",
                sensor_entity(s),
                {"impact": [s.impact, "critical"]},
                reason=REASON_MARK,
            )
            s.impact = "critical"
            raised_ids.append(s.id)
    if eff._delete:
        ids = sorted(s.id for s in eff._delete)
        rows = list((await session.execute(_locked_sensors(ids))).scalars().all())
        await delete_rows(session, ctx, rows, reason=REASON_UNMARK)
        deleted_ids = [s.id for s in rows]
        eff.sensor_deleted = [d for d in eff.sensor_deleted if d["sensor_id"] in deleted_ids]

    async def after(rt: Any) -> None:
        from netmon.api.sensors import after_delete
        from netmon.services import severity as severity_svc

        if created is not None:
            if rt.scheduler:
                await rt.scheduler.upsert(created.id)
            rt.config_changed("sensor", created.id, "created")
        if raised_ids:
            rt.config_changed("device", device.id, "updated")
            await severity_svc.reresolve_now(rt, ctx, sensor_ids=raised_ids, reason="impact")
        if deleted_ids:
            await after_delete(rt, [device.id], deleted_ids)

    return after
