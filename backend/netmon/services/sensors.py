"""Sensor helpers shared by the API and the poller."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from netmon.models import Device, Event, Sensor, SensorChannel
from netmon.poller.sensor_types import PASSIVE_TYPES, THRESHOLD_KEYS, channel_unit, get_type
from netmon.poller.types import CheckContext
from netmon.services import events as events_svc
from netmon.services.serialize import now_utc


def build_channels(
    type_: str,
    overrides: dict[str, dict[str, float | None]],
    config: dict[str, Any] | None = None,
) -> list[SensorChannel]:
    tdef = get_type(type_)
    out = []
    for ch in tdef.channels:
        t = {k: getattr(ch, k) for k in THRESHOLD_KEYS}
        t.update(overrides.get(ch.key, {}))
        unit = channel_unit(type_, ch, config)
        out.append(SensorChannel(key=ch.key, unit=unit, status="unknown", last_value=None, **t))
    return out


def sync_channel_units(sensor: Sensor) -> None:
    """snmp_custom: keep the `value` channel unit equal to config.unit."""
    tdef = get_type(sensor.type)
    by_key = {c.key: c for c in sensor.channels}
    for ch in tdef.channels:
        row = by_key.get(ch.key)
        if row is not None:
            unit = channel_unit(sensor.type, ch, sensor.config)
            if row.unit != unit:
                row.unit = unit


def apply_channel_overrides(sensor: Sensor, overrides: dict[str, dict[str, float | None]]) -> None:
    """The user's thresholds. [1.11] A bound whose value changes makes the channel an override:
    it no longer follows the template (`netmon.links.thresholds`)."""
    from netmon.links import thresholds

    by_key = {c.key: c for c in sensor.channels}
    for key, vals in overrides.items():
        ch = by_key.get(key)
        if ch is None:
            continue
        before = thresholds.bounds_of(ch)
        for k, v in vals.items():
            setattr(ch, k, v)
        if ch.follow:
            ch.follow = thresholds.after_user_edit(True, before, thresholds.bounds_of(ch))


def channel_thresholds(sensor: Sensor) -> list[tuple[str, str, dict[str, float | None]]]:
    tdef = get_type(sensor.type)
    by_key = {c.key: c for c in sensor.channels}
    out = []
    for ch in tdef.channels:
        row = by_key.get(ch.key)
        if row is not None:
            t = {k: getattr(row, k) for k in THRESHOLD_KEYS}
            out.append((ch.key, row.unit, t))
        else:
            out.append((ch.key, ch.unit, {k: getattr(ch, k) for k in THRESHOLD_KEYS}))
    return out


def default_thresholds(
    type_: str,
    overrides: dict[str, dict[str, float | None]] | None = None,
    config: dict[str, Any] | None = None,
) -> list[tuple[str, str, dict[str, float | None]]]:
    tdef = get_type(type_)
    out = []
    for ch in tdef.channels:
        t = {k: getattr(ch, k) for k in THRESHOLD_KEYS}
        if overrides:
            t.update(overrides.get(ch.key, {}))
        out.append((ch.key, channel_unit(type_, ch, config), t))
    return out


async def effective_credentials(session: AsyncSession, device: Device) -> dict[str, Any]:
    """[profiles] The device's effective SNMP credentials (plaintext, in memory only) through
    the one resolver (`conn_profiles.resolve`): manual / profile / inherited / default. No
    cache: a profile edit applies at the next call."""
    from netmon.services import conn_profiles

    res = await conn_profiles.resolve_device(session, "snmp", device)
    out: dict[str, Any] = conn_profiles.effective(res)
    return out


async def effective_group_credentials(session: AsyncSession, group_id: int) -> dict[str, Any]:
    """[profiles] A group's effective SNMP credentials (discovery credential 0, import)."""
    from netmon.services import conn_profiles

    out: dict[str, Any] = conn_profiles.effective(
        await conn_profiles.resolve_group(session, "snmp", group_id)
    )
    return out


async def build_context(session: AsyncSession, sensor: Sensor, device: Device) -> CheckContext:
    creds = (
        await effective_credentials(session, device) if get_type(sensor.type).requires_snmp else {}
    )
    timeout = float(min(sensor.interval_s, 120))
    lang = await check_language(session, sensor.config)
    return CheckContext(
        sensor_id=sensor.id,
        type=sensor.type,
        config=dict(sensor.config),
        host=device.host,
        snmp=creds,
        state=dict(sensor.state or {}),
        timeout_s=timeout,
        lang=lang,
        row_guard=await _row_guard(session, sensor),
    )


async def _row_guard(session: AsyncSession, sensor: Sensor) -> Any:
    """[1.11 NET-259] The drift check of a template table sensor (services.row_follow), None
    for any other sensor and while `template_row_follow_s` is 0."""
    from netmon.services import row_follow

    guard = row_follow.guard_for(sensor)
    if guard is None:
        return None
    every = await row_follow.interval(session)
    if every <= 0:
        return None
    import dataclasses

    return dataclasses.replace(guard, every=every)


async def check_language(session: AsyncSession, config: dict[str, Any] | None) -> str:
    """[1.3.1] The language of a check's message texts: the server `default_language` for a
    sensor with a named value map (read only then), else "en"."""
    if not (config or {}).get("value_map_ref"):
        return "en"
    from netmon.services import settings as settings_svc

    return str(await settings_svc.get(session, "default_language") or "en")


async def lock_roots(
    session: AsyncSession, sensor_ids: list[int], *, dependents: bool = False
) -> set[int]:
    """[next] Lock order "root first": take FOR KEY SHARE on the groups, then the devices of
    `sensor_ids` (ascending ids), BEFORE the caller locks / updates the sensor rows.

    A status change INSERTs an event whose foreign keys take FOR KEY SHARE on its device and
    group. Taken after the sensor row lock, that inverts the order of a device / group delete
    (devices/groups row -> ON DELETE CASCADE -> sensors) and the two deadlock. FOR KEY SHARE
    conflicts only with a delete or a key change, not with an ordinary device / group update.
    Returns the ids of the sensors that still exist.

    [1.9] `dependents=True` (every sensor-delete path): also the groups / devices that DEPEND on
    these sensors (`dependency_sensor_id`, ON DELETE SET NULL), see `lock_device_roots`."""
    if not sensor_ids:
        return set()
    rows = (
        await session.execute(
            text(
                "SELECT s.id, s.device_id, d.group_id FROM sensors s "
                "JOIN devices d ON d.id = s.device_id WHERE s.id = ANY(:ids)"
            ),
            {"ids": list(sensor_ids)},
        )
    ).all()
    await _lock_groups_devices(
        session,
        {r.group_id for r in rows if r.group_id is not None},
        {r.device_id for r in rows},
        dependents_of=sensor_ids if dependents else (),
    )
    return {r.id for r in rows}


async def lock_device_roots(
    session: AsyncSession,
    device_ids: Iterable[int],
    group_ids: Iterable[int] = (),
    *,
    dependents_of: Iterable[int] = (),
) -> set[int]:
    """[next] `lock_roots` for a transaction that knows its devices, not its sensors: FOR KEY
    SHARE on the groups, then the devices (ascending ids), BEFORE the caller locks or updates
    any row that cascades from a device (sensors, alert_state, device_incidents, ...) and then
    writes a row with a foreign key to the device (an event, a device incident).

    Without it such a transaction holds a child row and waits for the device's FOR KEY SHARE
    while `DELETE FROM devices` holds the device row and waits for that child (its ON DELETE
    CASCADE): a deadlock (40P01). Returns the ids of the devices that still exist (a device
    deleted meanwhile is not locked: the caller writes no row that references it).

    [1.9] The one lock order of every transaction that touches alerting rows (the order in
    which the deletes cascade, root first):

        groups -> devices -> sensors -> device_incidents -> alert_state -> events / inserts

    1. groups, then devices: FOR KEY SHARE, ascending ids (this function, `lock_roots`);
    2. sensors, ascending ids, in ONE statement per transaction: FOR KEY SHARE when the
       transaction only writes rows that reference them (`lock_sensor_keys`: the alert engine,
       existing problems), FOR UPDATE / FOR NO KEY UPDATE when it changes them (acknowledge,
       poller, delete). Taken before any alert_state row of the sensor: `DELETE FROM sensors`
       locks the sensor and then its alert_state rows (ON DELETE CASCADE), so a writer holding
       such a row and only then taking the sensor's FOR KEY SHARE (an event's foreign key)
       deadlocks with it;
    3. device_incidents (and their members), FOR UPDATE ascending ids
       (`alerts.incidents.lock_incidents`). After the sensors: the engine holds its sensors'
       FOR KEY SHARE when it locks an incident, so the incident acknowledge locks the
       device's sensors FOR UPDATE first and only then the incident (incident first, it
       would hold the incident while waiting for a sensor the engine holds, and the engine
       would wait for that incident);
    4. alert_state rows, ascending (rule_id, sensor_id) or SKIP LOCKED;
    5. then the INSERTs / UPDATEs whose foreign keys take FOR KEY SHARE on rows of 1-3,
       which the transaction already holds.

    A transaction may skip levels but never goes back up: once it holds a row of one level it
    takes no new lock of a level above it.

    [1.9] `dependents_of` (sensor ids; every sensor-delete path passes the sensors it deletes):
    `devices.dependency_sensor_id` / `groups.dependency_sensor_id` reference sensors ON DELETE
    SET NULL, so `DELETE FROM sensors` also UPDATEs the OTHER groups / devices that depend on
    them (FOR NO KEY UPDATE, taken inside the DELETE, after the sensor row). They are locked
    here FOR NO KEY UPDATE, ascending ids, each level right after its roots (groups: roots, then
    dependents; devices: roots, then dependents). Without it a transaction that holds such a
    dependent row and then waits for the sensor delete deadlocked with it (DELETE /api/devices
    of the parent: `reset_dependents` first; POST /api/devices/dependencies). A device depends
    on one sensor, so two deletes of different sensors never share a dependent, and
    FOR NO KEY UPDATE does not conflict with the roots' FOR KEY SHARE.

    [infra] `group_ids`: more groups for the same step-1 statement (groups the caller creates
    devices in), locked with the devices' groups in one ascending pass (before any dependents
    of `dependents_of`)."""
    ids = sorted({int(d) for d in device_ids if d is not None})
    extra = {int(g) for g in group_ids if g is not None}
    if not ids:
        if extra:
            await _lock_groups_devices(session, extra, set(), dependents_of=dependents_of)
        return set()
    groups = (
        await session.execute(
            text("SELECT DISTINCT group_id FROM devices WHERE id = ANY(:d)"), {"d": ids}
        )
    ).scalars()
    return await _lock_groups_devices(
        session,
        {int(g) for g in groups if g is not None} | extra,
        set(ids),
        dependents_of=dependents_of,
    )


async def lock_sensor_keys(
    session: AsyncSession,
    sensor_ids: Iterable[int] = (),
    *,
    alerting_of_devices: Iterable[int] = (),
) -> set[int]:
    """[1.9] Level 2 of the lock order (`lock_device_roots`): FOR KEY SHARE on `sensor_ids`
    and on every sensor of `alerting_of_devices` that has an alert_state row, ascending ids,
    in one statement. Call it after `lock_device_roots` and before locking any alert_state
    row (or device incident) of these sensors. FOR KEY SHARE conflicts only with a delete (or
    a FOR UPDATE lock), not with a status / acknowledge update (FOR NO KEY UPDATE).

    Returns the ids of the sensors that still exist (a sensor deleted meanwhile is not locked;
    its alert_state rows went with it: the caller writes no row that references it)."""
    ids = sorted({int(s) for s in sensor_ids if s is not None})
    devs = sorted({int(d) for d in alerting_of_devices if d is not None})
    if not ids and not devs:
        return set()
    return {
        int(x)
        for x in (
            await session.execute(
                text(
                    "SELECT s.id FROM sensors s WHERE s.id = ANY(:s) OR (s.device_id = ANY(:d) "
                    "AND EXISTS (SELECT 1 FROM alert_state a WHERE a.sensor_id = s.id)) "
                    "ORDER BY s.id FOR KEY SHARE OF s"
                ),
                {"s": ids, "d": devs},
            )
        ).scalars()
    }


async def _lock_groups_devices(
    session: AsyncSession,
    group_ids: set[int],
    device_ids: set[int],
    *,
    dependents_of: Iterable[int] = (),
) -> set[int]:
    """Groups, then devices, each in ascending id order (FOR KEY SHARE); with `dependents_of`
    (sensor ids) each level is followed by its rows that depend on those sensors (FOR NO KEY
    UPDATE, ascending). Returns the devices locked (FOR KEY SHARE)."""
    deps = sorted({int(s) for s in dependents_of if s is not None})
    if group_ids:
        await session.execute(
            text("SELECT id FROM groups WHERE id = ANY(:g) ORDER BY id FOR KEY SHARE"),
            {"g": sorted(group_ids)},
        )
    if deps:
        await session.execute(
            text(
                "SELECT id FROM groups WHERE dependency_sensor_id = ANY(:s) "
                "ORDER BY id FOR NO KEY UPDATE"
            ),
            {"s": deps},
        )
    locked: set[int] = set()
    if device_ids:
        locked = {
            int(x)
            for x in (
                await session.execute(
                    text("SELECT id FROM devices WHERE id = ANY(:d) ORDER BY id FOR KEY SHARE"),
                    {"d": sorted(device_ids)},
                )
            ).scalars()
        }
    if deps:
        await session.execute(
            text(
                "SELECT id FROM devices WHERE dependency_sensor_id = ANY(:s) "
                "ORDER BY id FOR NO KEY UPDATE"
            ),
            {"s": deps},
        )
    return locked


def effective_paused(sensor: Sensor, device: Device) -> bool:
    return (not sensor.enabled) or (not device.enabled)


async def set_sensor_status(
    session: AsyncSession,
    sensor: Sensor,
    device: Device,
    new_status: str,
    message: str = "",
    in_maintenance: bool = False,
) -> Event | None:
    """Change a sensor's stored status (pause/resume) and write the status_change event."""
    if sensor.status == new_status:
        return None
    old = sensor.status
    now = now_utc()
    sensor.status = new_status
    sensor.status_message = message
    sensor.last_status_change_at = now
    if new_status in ("paused", "unknown"):
        for ch in sensor.channels:
            ch.status = "unknown"
    return await events_svc.add_status_change(
        session,
        sensor=sensor,
        device=device,
        old_status=old,
        new_status=new_status,
        message=message,
        time=now,
        in_maintenance=in_maintenance,
    )


async def sync_device_sensors_status(
    session: AsyncSession, device: Device, in_maintenance: bool = False
) -> list[Event]:
    """After a device enable/disable: set paused/unknown on its sensors."""
    sensors = (
        (await session.execute(select(Sensor).where(Sensor.device_id == device.id))).scalars().all()
    )
    out = []
    for s in sensors:
        target = (
            "paused"
            if effective_paused(s, device)
            else ("unknown" if s.status == "paused" else s.status)
        )
        if s.type in PASSIVE_TYPES:  # [2b-3] passive event sensors
            if target == "paused" and s.status != "paused":
                await session.execute(
                    text("DELETE FROM event_conditions WHERE sensor_id = :s"), {"s": s.id}
                )
            elif target == "unknown":
                target = "up"
        ev = await set_sensor_status(session, s, device, target, in_maintenance=in_maintenance)
        if ev is not None:
            out.append(ev)
    return out
