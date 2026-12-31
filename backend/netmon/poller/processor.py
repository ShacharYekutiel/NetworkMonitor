"""ResultProcessor: thresholds, measurements, sensor/channel updates, status-change events."""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import insert, select, update
from sqlalchemy.exc import DBAPIError, IntegrityError

from netmon.models import Device, Event, Sensor
from netmon.poller import guard
from netmon.poller.checks import PLUGINS
from netmon.poller.types import CheckContext, CheckResult, EvaluatedResult, evaluate
from netmon.services import dependencies, status_codes
from netmon.services import events as events_svc
from netmon.services.sensors import channel_thresholds, effective_paused, lock_roots
from netmon.services.serialize import event_out, iso, now_utc

if TYPE_CHECKING:
    from netmon.runtime import Runtime

log = logging.getLogger("netmon.poller.processor")

measurements_table = None


def _measurements():  # type: ignore[no-untyped-def]
    global measurements_table
    if measurements_table is None:
        from sqlalchemy import Column, DateTime, Float, Integer, MetaData, String, Table

        measurements_table = Table(
            "measurements",
            MetaData(),
            Column("time", DateTime(timezone=True)),
            Column("sensor_id", Integer),
            Column("channel", String(64)),
            Column("value", Float),
        )
    return measurements_table


async def execute_check(
    ctx: CheckContext, semaphore: asyncio.Semaphore | None = None
) -> tuple[CheckResult, float, datetime]:
    """Run the plugin with the hard timeout. Returns (raw result, duration_ms, checked_at)."""
    plugin = PLUGINS[ctx.type]

    async def _run() -> CheckResult:
        try:
            return await asyncio.wait_for(plugin(ctx), timeout=ctx.timeout_s)
        except TimeoutError:
            return CheckResult(False, f"Check timed out after {ctx.timeout_s:g} s")
        except Exception as exc:  # noqa: BLE001
            log.exception("Check plugin %s crashed", ctx.type)
            return CheckResult(False, f"Internal check error: {exc}")

    checked_at = now_utc()
    start = time.perf_counter()
    if semaphore is not None:
        async with semaphore:
            checked_at = now_utc()
            start = time.perf_counter()
            raw = await _run()
    else:
        raw = await _run()
    return raw, (time.perf_counter() - start) * 1000.0, checked_at


async def persist(
    rt: Runtime, sensor_id: int, raw: CheckResult, duration_ms: float, checked_at: datetime
) -> EvaluatedResult | None:
    """Evaluate against the stored thresholds and persist in one short transaction.

    [1.10.0] ש7: the transaction has a lock timeout and a statement timeout (settings,
    `poller.guard`); a write that gives up is logged at WARNING, counted and raised as
    `guard.WriteGaveUp` (nothing of the check is stored; the caller releases the sensor)."""
    try:
        ev = await _persist(rt, sensor_id, raw, duration_ms, checked_at)
    except DBAPIError as exc:
        kind = guard.timeout_kind(exc)
        if kind is None:
            raise
        now = now_utc()
        gave_up = guard.write_gave_up(sensor_id, kind, now)
        guard.note_give_up(rt, sensor_id, kind, now)  # visible: event log, sensor page
        raise gave_up from None
    guard.write_ok(sensor_id)
    return ev


async def _persist(
    rt: Runtime, sensor_id: int, raw: CheckResult, duration_ms: float, checked_at: datetime
) -> EvaluatedResult | None:
    event: Event | None = None
    noise_decision = None
    confirmed: list[Event] = []
    recheck_parent: list[int] = []
    recheck_self = False
    async with rt.sessionmaker() as session:
        await guard.apply_write_timeouts(session)  # [1.10.0] ש7: bounded waits (setting)
        # [next] group -> device -> sensor, the order of a device / group delete (no deadlock
        # with a delete running while this check is written; services.sensors.lock_roots).
        # [1.9] The sensor FOR NO KEY UPDATE (a check changes no key): it still excludes other
        # writers of the sensor and a delete, but not the FOR KEY SHARE the alert engine /
        # existing-problems action take on the sensors whose alert rows they write (lock
        # order: services.sensors.lock_device_roots), so a check never waits for them.
        if not await lock_roots(session, [sensor_id]):
            return None
        sensor = (
            await session.execute(
                select(Sensor).where(Sensor.id == sensor_id).with_for_update(key_share=True)
            )
        ).scalar_one_or_none()
        if sensor is None:
            return None
        device = await session.get(Device, sensor.device_id)
        assert device is not None
        ev = evaluate(raw, channel_thresholds(sensor), duration_ms, checked_at)
        if effective_paused(sensor, device):
            # paused while the check was running: discard
            return ev
        if (
            ev.polled_oid is not None
            and str((sensor.config or {}).get("oid") or "").lstrip(".") != ev.polled_oid
        ):
            # [1.11 NET-259] re-pointed to its row while the check was running (its row was
            # found by name): the value read is another row's, its counter baseline too
            return None
        if (ev.config_update or {}).get("if_index") is not None:
            ev = await _interface_repoint(session, sensor, ev)
        if ev.status == "down":
            # [2b-1] a failing child of a down parent is unreachable, not down. A parent that
            # recovered at or after this check started counts as down for this check (the
            # failure may be the outage); the child is then re-checked.
            ps = await dependencies.parent_state(session, device)
            recent = (
                ps is not None
                and not ps.down
                and ps.last_change is not None
                and ps.last_change >= checked_at
                # a change stamped in the future (clock skew) never counts: it would make
                # every re-check "recent" again and loop
                and ps.last_change <= now_utc()
            )
            if ps is not None and (ps.down or recent):
                ev.status = "unreachable"
                ev.message = dependencies.unreachable_message(ps.name, ev.message)
                recheck_self = recent
            elif ps is not None and sensor.status != "down":
                # a new child problem while the parent looks up: re-check the parent now (the
                # child's alert is held until then, see AlertEngine)
                recheck_parent = ps.check_ids
        if ev.ok:
            rows = [
                {"time": checked_at, "sensor_id": sensor.id, "channel": c.key, "value": c.value}
                for c in ev.channels
                if c.value is not None
            ]
            if rows:
                await session.execute(insert(_measurements()), rows)
        by_key = {c.key: c for c in sensor.channels}
        flap = _oper_transition(sensor, by_key, ev)  # [2b-3] flapping input 2
        for c in ev.channels:
            row = by_key.get(c.key)
            if row is not None:
                row.last_value = c.value
                row.status = c.status
        old_status = sensor.status
        sensor.status = ev.status
        sensor.status_message = ev.message
        sensor.last_check_at = checked_at
        if ev.new_state is not None:
            sensor.state = ev.new_state
        if ev.config_update:
            sensor.config = {**sensor.config, **ev.config_update}
        if old_status != ev.status:
            sensor.last_status_change_at = checked_at
            event = await events_svc.add_status_change(
                session,
                sensor=sensor,
                device=device,
                old_status=old_status,
                new_status=ev.status,
                message=ev.message,
                time=checked_at,
                in_maintenance=rt.maintenance is not None
                and rt.maintenance.in_maintenance(device.id),
            )
            noise = getattr(rt, "event_noise", None)
            if noise is not None:  # [if-noise] debounce / flapping of the event-log row
                noise_decision = await noise.on_change(session, sensor, event, checked_at)
        elif getattr(rt, "event_noise", None) is not None:
            # [if-noise] a check that confirms a pending change shows its row
            confirmed = await rt.event_noise.on_same(session, sensor, checked_at)
        await session.commit()
        update = {
            "id": sensor.id,
            "device_id": sensor.device_id,
            "status": sensor.status,
            "status_message": sensor.status_message,
            **status_codes.field(
                "status_message_code", status_codes.sensor_code(sensor)
            ),  # [1.11 F]
            "last_check_at": iso(sensor.last_check_at),
            "status_changed": event is not None,
            "acknowledged": sensor.ack_at is not None,
            "channels": [{"key": c.key, "value": c.value, "status": c.status} for c in ev.channels],
        }
    rt.hub.broadcast("sensor.update", update)
    if ev.row_drift is not None and getattr(rt, "row_follow", None) is not None:
        # [1.11 NET-259] its row moved or is gone at its index: find it by name (spaced walks)
        g = ev.row_drift
        await rt.row_follow.request(sensor.device_id, g.template_id, g.column)
    if flap is not None and getattr(rt, "flapping", None) is not None:
        rt.flapping.transition(flap[0], flap[1], flap[2], flap[3])
    for shown in confirmed:  # [if-noise] the row was hidden until now (alerts already had it)
        rt.hub.broadcast("event.created", event_out(shown))
    if event is not None:
        # [if-noise] a hidden row still reaches alerts / cascade / rollup now (no delay)
        visible = noise_decision is None or noise_decision.visible
        events_svc.published(rt, [event], broadcast=visible)
        if noise_decision is not None:
            rt.event_noise.publish(event, noise_decision)
    if rt.scheduler is not None:
        if recheck_parent:
            rt.scheduler.run_soon(recheck_parent, jitter_s=0)
        if recheck_self:
            rt.scheduler.run_soon([sensor_id], jitter_s=dependencies.RECHECK_JITTER_S)
    return ev


async def _interface_repoint(session, sensor: Sensor, ev: EvaluatedResult) -> EvaluatedResult:  # type: ignore[no-untyped-def]
    """[1.11 x 1.10 fix] An `snmp_interface` sensor that follows its renumbered port by name
    (`services.if_identity`) takes the new ifIndex. A sensor of a template link takes the item
    key of the new ifIndex too (unique per link, `links.keys.schema1_item_key`), in this check's
    transaction. When another sensor of the link already holds that key and moves too (two
    ports swapped, a cycle), the chain of moves is re-pointed at once (`services.if_repoint`,
    from the names this check walked). When the holder stays, the re-point is refused: the
    sensor keeps its ifIndex and item key, nothing of this poll is stored (no value of a port
    that is not its own), the old counter baseline is kept, the status is `unknown` and the
    message says why (state `if_repoint_blocked`). The next poll tries again (the holder may
    have moved on). The rule is the one interface discovery uses for its `moved` interfaces
    (`links.discovery.interfaces.renumbered`): whichever
    re-points first, the other then finds the sensor at its port and changes nothing."""
    from netmon.links import keys
    from netmon.poller.checks.snmp_interface import BLOCKED_KEY, MISS_KEY, blocked_message

    if sensor.type != "snmp_interface" or sensor.link_id is None:
        return ev
    if not str(sensor.item_key or "").startswith('["snmp_interface",'):
        return ev  # not a schema-1 interface item (a service template's, or mid-move): as it is
    new_index = int(ev.config_update["if_index"])  # type: ignore[index]
    new_key = keys.schema1_item_key(sensor.type, {**(sensor.config or {}), "if_index": new_index})
    if new_key is None or new_key == sensor.item_key:
        return ev
    try:
        async with session.begin_nested():  # the unique (link_id, item_key) decides
            await session.execute(
                update(Sensor.__table__)  # type: ignore[arg-type]
                .where(Sensor.__table__.c.id == sensor.id)
                .values(item_key=new_key)
            )
    except IntegrityError:
        if ev.if_names:
            # [1.11] a swap / cycle: the chain of moves through this sensor, in one go
            # (services.if_repoint, the rule of the port inventory run)
            from netmon.services import if_repoint

            moves = await if_repoint.apply_chain(session, sensor.device_id, sensor.id, ev.if_names)
            if moves and sensor.id in moves:
                sensor.item_key = moves[sensor.id].new_key or sensor.item_key
                return ev
        old_index = (sensor.config or {}).get("if_index")
        log.info(
            "sensor %s: interface renumbered to ifIndex %s, held by another sensor of link %s: "
            "re-point refused",
            sensor.id,
            new_index,
            sensor.link_id,
        )
        state = {k: v for k, v in (sensor.state or {}).items() if k != MISS_KEY}
        ev.config_update = None
        ev.new_state = {**state, BLOCKED_KEY: new_index}
        ev.channels = []
        ev.status = "unknown"
        ev.message = blocked_message((sensor.config or {}).get("if_name"), new_index, old_index)
        return ev
    sensor.item_key = new_key
    return ev


def _oper_transition(sensor: Sensor, by_key: dict, ev: EvaluatedResult) -> tuple | None:
    """[2b-3] An snmp_interface `oper_status` change (1 <-> other) for config.if_index:
    (device_id, if_index, up, port name) or None."""
    if sensor.type != "snmp_interface" or not ev.ok:
        return None
    if (ev.config_update or {}).get("if_index") is not None:
        return (
            None  # [1.10 fix] re-pointed to its renumbered port: the last value was another port's
        )
    if (getattr(sensor, "state", None) or {}).get("if_moved") is not None:
        return None  # [1.11] re-pointed by the device-level re-point (services.if_repoint): idem
    row = by_key.get("oper_status")
    new = next((c.value for c in ev.channels if c.key == "oper_status"), None)
    if row is None or row.last_value is None or new is None:
        return None
    was_up, is_up = int(row.last_value) == 1, int(new) == 1
    if was_up == is_up:
        return None
    try:
        idx = int((sensor.config or {}).get("if_index"))
    except (TypeError, ValueError):
        return None
    return sensor.device_id, idx, is_up, (sensor.config or {}).get("if_name") or None
