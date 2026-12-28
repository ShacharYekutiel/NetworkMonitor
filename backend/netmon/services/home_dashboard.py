"""Today's home page data (`GET /api/dashboard`), shared by the endpoint, the dashboards' scoped
built-in blocks and the kiosk ([dash-D1] api.md § Built-in blocks and the Overview).

`build(session, rt, principal, scope=None)` is the body of `api/dashboard.py`, moved here
unchanged (task D1-B5; a golden test proves the endpoint's JSON identical). With no scope and a
user principal it runs exactly the queries the endpoint always ran. A `scope` (a group id: the
group and its subgroups) or a kiosk principal with a `scope_group_id` restricts every part to
the devices of those groups; a kiosk principal never reveals sensor configuration and hides
device hosts unless the screen has `show_addresses`.

Shared contract: the network line keeps owning this content; a change to today's home page is
made here and so reaches the endpoint, the Overview's scoped blocks and the kiosk alike.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from netmon.models import Device, Event, Sensor
from netmon.services import severity as severity_svc
from netmon.services.dependencies import effective_parent
from netmon.services.serialize import event_out, sensor_out
from netmon.services.status import empty_counts, load_inventory


def _restriction(inv: Any, principal: Any, scope: int | None) -> tuple[set[int], set[int]] | None:
    """(groups, devices) the build is restricted to; None = everything (today's endpoint)."""
    allowed = principal.allowed_groups(inv) if principal is not None else None
    if scope is None and allowed is None:
        return None
    groups = set(inv.groups) if allowed is None else set(allowed)
    if scope is not None:
        groups &= set(inv.descendants(scope)) if scope in inv.groups else set()
    devices = {d for d, info in inv.devices.items() if info["group_id"] in groups}
    return groups, devices


async def build(
    session: AsyncSession, rt: Any, principal: Any, scope: int | None = None
) -> dict[str, Any]:
    inv = await load_inventory(session)
    maint = rt.maintenance
    kiosk = bool(getattr(principal, "is_kiosk", False))
    reveal = bool(getattr(principal, "is_admin", False)) and not kiosk
    limit = _restriction(inv, principal, scope)
    groups_in, devices_in = limit if limit is not None else (set(inv.groups), set(inv.devices))
    sensors_in = (
        list(inv.sensors.values())
        if limit is None
        else [s for s in inv.sensors.values() if s["device_id"] in devices_in]
    )
    sensor_counts = empty_counts()
    for s in sensors_in:
        sensor_counts[s["status"]] += 1
        sensor_counts["total"] += 1
    device_counts = empty_counts()
    for did in inv.devices:
        if limit is not None and did not in devices_in:
            continue
        device_counts[inv.device_status[did]] += 1
        device_counts["total"] += 1
    ev_q = select(Event).where(Event.kind == "status_change", Event.noise.is_(None))  # [if-noise]
    if limit is not None:
        ev_q = ev_q.where(Event.device_id.in_(sorted(devices_in) or [0]))
    events = (
        await session.execute(ev_q.order_by(Event.time.desc(), Event.id.desc()).limit(20))
    ).scalars()
    sev = case({"down": 0, "warning": 1}, value=Sensor.status, else_=2)
    sev_on = severity_svc.enabled(rt)
    order = [sev, Sensor.last_status_change_at.asc().nulls_first(), Sensor.id]
    if sev_on:  # [severity] highest severity first, then the Phase 1 order
        order.insert(0, case(severity_svc.RANK, value=Sensor.severity, else_=0).desc())
    prob_q = (
        select(Sensor, Device)
        .join(Device, Device.id == Sensor.device_id)
        .where(Sensor.status.in_(["down", "warning"]), Sensor.ack_at.is_(None))
    )
    ack_q = (
        select(Sensor, Device)
        .join(Device, Device.id == Sensor.device_id)
        .where(Sensor.status.in_(["down", "warning"]), Sensor.ack_at.isnot(None))
    )
    if limit is not None:
        prob_q = prob_q.where(Device.id.in_(sorted(devices_in) or [0]))
        ack_q = ack_q.where(Device.id.in_(sorted(devices_in) or [0]))
    problems = (await session.execute(prob_q.order_by(*order).limit(20))).all()
    # [1.8.1] the exact number behind problem_sensors (the list stays capped at 20)
    problem_count = int(
        (await session.execute(select(func.count()).select_from(prob_q.subquery()))).scalar_one()
    )
    acked = (await session.execute(ack_q.order_by(sev, Sensor.ack_at.asc(), Sensor.id))).all()

    from netmon.api.sensors import grouping_fields

    grp = await grouping_fields(rt, session, [s.id for s, _ in [*problems, *acked]])

    def out(s: Sensor, d: Device) -> dict:
        o = sensor_out(
            s,
            d.name,
            d.group_id,
            device_enabled=bool(d.enabled),  # [1.10.0] ש7
            reveal_secrets=reveal,
            in_maintenance=bool(maint is not None and maint.in_maintenance(d.id)),
            grouping=grp.get(s.id),  # [grouping] covered by an incident / held notification
        )
        if kiosk:  # a wall screen shows no configuration (it may hold addresses)
            o["config"] = {}
        return o

    show_host = not kiosk or bool(getattr(principal, "show_addresses", False))
    unreachable = []
    for did in sorted(
        (
            d
            for d in inv.devices
            if inv.device_status[d] == "unreachable" and (limit is None or d in devices_in)
        ),
        key=lambda d: (inv.devices[d]["name"].lower(), d),
    )[:50]:
        eff = effective_parent(inv, did)
        unreachable.append(
            {
                "id": did,
                "name": inv.devices[did]["name"],
                "host": inv.devices[did]["host"] if show_host else None,
                "parent_device_id": eff.device_id if eff else None,
                "parent_device_name": inv.devices[eff.device_id]["name"] if eff else None,
            }
        )
    if limit is None:
        maintenance = {
            "active_window_ids": maint.active_window_ids() if maint is not None else [],
            "device_count": len(maint.covered_device_ids()) if maint is not None else 0,
        }
    else:  # the windows that cover a device of the scope
        covered = [d for d in (maint.covered_device_ids() if maint else []) if d in devices_in]
        windows = {w[0] for d in covered if (w := maint.window_for(d)) is not None}
        maintenance = {"active_window_ids": sorted(windows), "device_count": len(covered)}
    return {
        "sensor_counts": sensor_counts,
        "device_counts": device_counts,
        "group_count": len(inv.groups) if limit is None else len(groups_in),
        "recent_events": [event_out(e) for e in events],
        "problem_sensors": [out(s, d) for s, d in problems],
        "problem_count": problem_count,  # [1.8.1]
        "acknowledged_sensors": [out(s, d) for s, d in acked[:20]],
        "acknowledged_count": len(acked),
        "unreachable_devices": unreachable,
        "maintenance": maintenance,
        # [severity] counts of the current problems per severity (null while the feature is off)
        "severity_counts": severity_svc.count_problems(sensors_in) if sev_on else None,
        "severity_counts_unacknowledged": (
            severity_svc.count_problems(sensors_in, unacknowledged=True) if sev_on else None
        ),
    }
