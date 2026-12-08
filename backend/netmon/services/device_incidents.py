"""[grouping] Device incidents for the API: serialization (`DeviceIncident`, members, refs),
the WS `device_incident.updated` broadcast, and the incident acknowledge / unacknowledge
(UI, chat link, Telegram button; api.md "[grouping] Endpoints")."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import timedelta
from typing import Any

from sqlalchemy import text

from netmon.services.serialize import event_out, iso

ACTIVE = ("open", "growing", "notified", "partially_recovered")
CLOSED = ("recovered", "released")
LISTED = ("immediate", "grouped", "joined")
PROBLEM = ("down", "warning")
ROLE_ORDER = {"immediate": 0, "grouped": 0, "joined": 0, "held": 1, "released": 2, "left": 3}


class IncidentError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


async def _members(session: Any, ids: list[int]) -> dict[int, list[dict[str, Any]]]:
    out: dict[int, list[dict[str, Any]]] = {i: [] for i in ids}
    if not ids:
        return out
    for m in await session.execute(
        text(
            """
            SELECT m.*, s.id IS NOT NULL AS exists, s.name AS cur_name, s.status AS cur_status,
                   s.ack_at, s.severity AS cur_severity
            FROM device_incident_members m LEFT JOIN sensors s ON s.id = m.sensor_id
            WHERE m.incident_id = ANY(:i)
            """
        ),
        {"i": ids},
    ):
        out[int(m.incident_id)].append(dict(m._mapping))
    return out


def _member_out(m: dict[str, Any]) -> dict[str, Any]:
    return {
        "sensor_id": m["sensor_id"],
        "sensor_name": m["cur_name"] or m["sensor_name"],
        "sensor_type": m["sensor_type"],
        "exists": bool(m["exists"]),
        "role": m["role"],
        "status": m["cur_status"],
        "problem_status": m["status"],
        "joined_at": iso(m["joined_at"]),
        "problem_since": iso(m["problem_since"]),
        "event_id": m["event_id"],
        "recovered_at": iso(m["recovered_at"]),
        "handed_over_to": m["handed_over_to"],
        "incident_channel_ids": list(m["incident_channel_ids"] or []),
        "acknowledged": m["ack_at"] is not None,
        "acked_via_incident": bool(m["acked_via_incident"]),
        "severity": m["cur_severity"] if m["cur_status"] in PROBLEM else None,
    }


def _counts(members: list[dict[str, Any]]) -> tuple[int, int, int, str | None]:
    from netmon.services.severity import RANK

    listed = [m for m in members if m["role"] in LISTED]
    failing = [m for m in listed if m["handed_over_to"] is None and m["cur_status"] in PROBLEM]
    recovered = [
        m
        for m in listed
        if m["handed_over_to"] is not None
        or m["recovered_at"] is not None
        or m["cur_status"] == "up"
    ]
    sev = [m["cur_severity"] for m in failing if m["cur_severity"]]
    top = max(sev, key=lambda v: RANK.get(v, 0)) if sev else None
    return len(listed), len(failing), len(recovered), top


def ref_out(row: Any, members: list[dict[str, Any]]) -> dict[str, Any]:
    n, f, _, _ = _counts(members)
    return {
        "id": int(row.id),
        "state": row.state,
        "kind": row.kind,
        "member_count": n,
        "failing_count": f,
    }


def incident_out(
    row: Any,
    members: list[dict[str, Any]],
    *,
    detail: bool = False,
    messages: list[Any] | None = None,
) -> dict[str, Any]:
    n, f, rc, sev = _counts(members)
    joins_until = None
    if row.accepting and row.state == "notified" and int(row.join_max_age_s) > 0:
        joins_until = iso(row.opened_at + timedelta(seconds=int(row.join_max_age_s)))
    out: dict[str, Any] = {
        "id": int(row.id),
        "device_id": int(row.device_id),
        "device_name": row.device_name,
        "group_id": row.group_id,
        "group_name": row.group_name,
        "state": row.state,
        "active": row.state in ACTIVE,
        "accepting": bool(row.accepting),
        "joins_until": joins_until,
        "kind": row.kind,
        "close_reason": row.close_reason,
        "min_sensors": int(row.min_sensors),
        "window_s": int(row.window_s),
        "join_max_age_h": int(row.join_max_age_s) // 3600,
        "opened_at": iso(row.opened_at),
        "decide_at": iso(row.decide_at),
        "notified_at": iso(row.notified_at),
        "update_sent_at": iso(row.update_sent_at),
        "partial_sent_at": iso(row.partial_sent_at),
        "closed_at": iso(row.closed_at),
        "problem_since": iso(row.problem_since),
        "member_count": n,
        "failing_count": f,
        "recovered_count": rc,
        "acknowledgement": (
            {"by": row.ack_by, "at": iso(row.ack_at), "comment": row.ack_comment or ""}
            if row.ack_at is not None
            else None
        ),
        "severity": sev,
        "notified_channel_ids": list(row.notified_channel_ids or []),
    }
    if detail:
        ordered = sorted(
            members,
            key=lambda m: (ROLE_ORDER.get(m["role"], 9), m["joined_at"], m["sensor_id"]),
        )
        out["members"] = [_member_out(m) for m in ordered]
        out["messages"] = [event_out(e) for e in messages or []]
    return out


SELECT = """
    SELECT i.*, d.name AS device_name, d.group_id, g.name AS group_name
    FROM device_incidents i JOIN devices d ON d.id = i.device_id
    JOIN groups g ON g.id = d.group_id
"""


async def load(session: Any, ids: Iterable[int]) -> dict[int, dict[str, Any]]:
    """id -> DeviceIncident (no members / messages)."""
    ids = sorted({int(i) for i in ids})
    if not ids:
        return {}
    rows = (await session.execute(text(SELECT + " WHERE i.id = ANY(:i)"), {"i": ids})).all()
    mem = await _members(session, [int(r.id) for r in rows])
    return {int(r.id): incident_out(r, mem[int(r.id)]) for r in rows}


async def detail(session: Any, incident_id: int) -> dict[str, Any] | None:
    from sqlalchemy import select

    from netmon.models import Event

    row = (await session.execute(text(SELECT + " WHERE i.id = :i"), {"i": incident_id})).first()
    if row is None:
        return None
    mem = await _members(session, [incident_id])
    msgs = (
        await session.execute(
            select(Event)
            .where(Event.incident_id == incident_id)
            .order_by(Event.time.desc(), Event.id.desc())
            .limit(500)
        )
    ).scalars()
    return incident_out(row, mem[incident_id], detail=True, messages=list(msgs))


async def device_refs(session: Any, device_ids: Iterable[int]) -> dict[int, dict[str, Any]]:
    """device id -> DeviceIncidentRef: the accepting incident, else the newest active one."""
    ids = sorted({int(d) for d in device_ids})
    if not ids:
        return {}
    rows = (
        await session.execute(
            text(
                "SELECT DISTINCT ON (device_id) id, device_id, state, kind FROM device_incidents "
                "WHERE device_id = ANY(:d) AND state IN ('open','growing','notified',"
                "'partially_recovered') ORDER BY device_id, accepting DESC, id DESC"
            ),
            {"d": ids},
        )
    ).all()
    mem = await _members(session, [int(r.id) for r in rows])
    return {int(r.device_id): ref_out(r, mem[int(r.id)]) for r in rows}


async def sensor_incidents(session: Any, sensor_ids: Iterable[int]) -> dict[int, int]:
    """sensor id -> the active incident it is a listed member of (newest)."""
    ids = sorted({int(s) for s in sensor_ids})
    if not ids:
        return {}
    rows = await session.execute(
        text(
            "SELECT DISTINCT ON (m.sensor_id) m.sensor_id, m.incident_id "
            "FROM device_incident_members m JOIN device_incidents i ON i.id = m.incident_id "
            "WHERE m.sensor_id = ANY(:s) AND m.role IN ('immediate','grouped','joined') "
            "AND m.handed_over_to IS NULL AND i.state IN ('open','growing','notified',"
            "'partially_recovered') ORDER BY m.sensor_id, m.incident_id DESC"
        ),
        {"s": ids},
    )
    return {int(r.sensor_id): int(r.incident_id) for r in rows}


async def sensor_fields(
    session: Any, rt: Any, sensor_ids: Iterable[int]
) -> dict[int, dict[str, Any]]:
    """sensor id -> {device_incident_id, pending_notification, pending_notifications}."""
    from netmon.alerts import holds

    ids = sorted({int(s) for s in sensor_ids})
    if not ids:
        return {}
    inc = await sensor_incidents(session, ids)
    pend = await holds.pending_for(session, rt, ids)
    return {
        sid: {
            "device_incident_id": inc.get(sid),
            "pending_notification": pend.get(sid, (None, []))[0],
            "pending_notifications": pend.get(sid, (None, []))[1],
        }
        for sid in ids
    }


async def broadcast(rt: Any, ids: Iterable[int]) -> None:
    hub = getattr(rt, "hub", None)
    if hub is None:
        return
    async with rt.sessionmaker() as session:
        out = await load(session, ids)
    for i in sorted(out):
        hub.broadcast("device_incident.updated", out[i])


# ------------------------------------------------------------------ acknowledge
async def _lock_incident_roots(session: Any, incident_id: int) -> None:
    """[next] Root first: FOR KEY SHARE on the incident's group and device BEFORE the incident
    and its sensors are locked. (Un)acknowledging then UPDATEs the sensors and INSERTs events
    referencing the device; with the device taken last, a concurrent `DELETE FROM devices`
    (device row -> ON DELETE CASCADE -> sensors, device_incidents) holds the device and waits
    for those rows while this transaction holds them and waits for the device: 40P01. An
    incident never changes its device, so the unlocked read is enough.

    [1.9] Then the sensors, BEFORE the incident (the order of services.sensors.
    lock_device_roots: groups -> devices -> sensors -> device_incidents -> alert_state): the
    alert engine holds FOR KEY SHARE on its sensors when it locks the device's incidents, so an
    acknowledge holding the incident while waiting for a sensor FOR UPDATE deadlocks with it.
    Every sensor of the device FOR UPDATE, ascending: the members are a subset, and only the
    engine (which needs the incident lock) changes them, so the set cannot be missed."""
    from netmon.services.sensors import lock_device_roots

    did = (
        await session.execute(
            text("SELECT device_id FROM device_incidents WHERE id = :i"), {"i": incident_id}
        )
    ).scalar()
    if did is not None and await lock_device_roots(session, [int(did)]):
        await session.execute(
            text("SELECT id FROM sensors WHERE device_id = :d ORDER BY id FOR UPDATE"),
            {"d": int(did)},
        )


async def acknowledge(
    rt: Any,
    session: Any,
    incident_id: int,
    *,
    user_id: int | None,
    username: str,
    comment: str,
    ctx: Any,
    via: str | None = None,
) -> bool:
    """data-model "[grouping] Acknowledge". Commits. Returns True when something changed.
    Raises IncidentError (404 / 409)."""
    from netmon.services import audit
    from netmon.services import events as events_svc
    from netmon.services.serialize import acknowledgement_out

    await _lock_incident_roots(session, incident_id)
    row = (
        await session.execute(
            text(
                "SELECT i.id, i.device_id, i.state, i.ack_at, i.ack_comment, d.name AS dname, "
                "d.group_id FROM device_incidents i JOIN devices d ON d.id = i.device_id "
                "WHERE i.id = :i FOR UPDATE OF i"
            ),
            {"i": incident_id},
        )
    ).first()
    if row is None:
        raise IncidentError(404, "not_found", "Device incident not found")
    if row.state in CLOSED:
        raise IncidentError(409, "incident_closed", "The device incident is closed")
    # its sensors (locked FOR UPDATE above, before the incident: _lock_incident_roots)
    sensors = (
        await session.execute(
            text(
                "SELECT s.id, s.name, s.status, s.ack_at FROM sensors s "
                "JOIN device_incident_members m ON m.sensor_id = s.id AND m.incident_id = :i "
                "WHERE m.role NOT IN ('left','released') AND m.handed_over_to IS NULL "
                "ORDER BY s.id"
            ),
            {"i": incident_id},
        )
    ).all()
    in_problem = [s for s in sensors if s.status in PROBLEM]
    if not in_problem:
        raise IncidentError(
            409, "not_acknowledgeable", "No sensor of this device incident is down or warning"
        )
    now = rt.clock.now()
    comment = (comment or "").strip()[:1000]
    if via is not None and row.ack_at is not None:
        return False  # chat: already acknowledged -> unchanged
    acked: list[int] = []
    evs = []
    maint = getattr(rt, "maintenance", None)
    in_maint = bool(maint is not None and maint.in_maintenance(int(row.device_id)))
    for s in in_problem:
        if s.ack_at is not None:
            continue
        await session.execute(
            text(
                "UPDATE sensors SET ack_at = :t, ack_user_id = :u, ack_by = :b, "
                "ack_comment = :c, ack_status = status WHERE id = :s"
            ),
            {"t": now, "u": user_id, "b": username, "c": comment, "s": s.id},
        )
        await session.execute(
            text(
                "UPDATE device_incident_members SET acked_via_incident = true "
                "WHERE incident_id = :i AND sensor_id = :s"
            ),
            {"i": incident_id, "s": s.id},
        )
        evs.append(
            await events_svc.add_event(
                session,
                "acknowledge",
                f"Acknowledged by {username} (device incident #{incident_id})"
                + (f": {comment}" if comment else ""),
                sensor_id=s.id,
                device_id=int(row.device_id),
                group_id=row.group_id,
                sensor_name=s.name,
                device_name=row.dname,
                old_status=s.status,
                new_status=s.status,
                in_maintenance=in_maint,
                incident_id=incident_id,
            )
        )
        acked.append(int(s.id))
    old_comment = row.ack_comment if row.ack_at is not None else None
    await session.execute(
        text(
            "UPDATE device_incidents SET ack_at = :t, ack_user_id = :u, ack_by = :b, "
            "ack_comment = :c, updated_at = now() WHERE id = :i"
        ),
        {"t": now, "u": user_id, "b": username, "c": comment, "i": incident_id},
    )
    changes: dict[str, Any] = {"comment": [old_comment, comment], "sensor_ids": [None, acked]}
    if via is not None:
        changes["via"] = [None, via]
    await audit.record(
        session,
        ctx,
        "device_incident.acknowledge",
        audit.entity("device_incident", incident_id, row.dname, device_id=int(row.device_id)),
        changes,
    )
    await session.commit()
    events_svc.published(rt, evs)
    from netmon.models import Sensor

    for sid in acked:
        # re-read: the device may have been deleted right after the commit (no refresh error)
        s = await session.get(Sensor, sid, populate_existing=True)
        if s is not None:
            rt.hub.broadcast(
                "sensor.ack",
                {"id": s.id, "device_id": s.device_id, "acknowledgement": acknowledgement_out(s)},
            )
        if rt.alerts is not None:
            rt.alerts.request_acknowledged(sid)
    # joiners covered by the incident acknowledgement: their timers are cleared
    await _clear_incident_timers(rt, incident_id)
    rt.request_rollup()
    await broadcast(rt, [incident_id])
    return True


async def _clear_incident_timers(rt: Any, incident_id: int) -> None:
    async with rt.sessionmaker() as session:
        await session.execute(
            text(
                "UPDATE alert_state SET escalation_due_at = NULL, next_reminder_at = NULL, "
                "updated_at = now() WHERE incident_id = :i AND status IN ('down','warning')"
            ),
            {"i": incident_id},
        )
        await session.commit()


async def unacknowledge(
    rt: Any, session: Any, incident_id: int, *, username: str, ctx: Any
) -> bool:
    from netmon.services import audit
    from netmon.services import events as events_svc

    await _lock_incident_roots(session, incident_id)
    row = (
        await session.execute(
            text(
                "SELECT i.id, i.device_id, i.state, i.ack_at, i.ack_comment, d.name AS dname, "
                "d.group_id FROM device_incidents i JOIN devices d ON d.id = i.device_id "
                "WHERE i.id = :i FOR UPDATE OF i"
            ),
            {"i": incident_id},
        )
    ).first()
    if row is None:
        raise IncidentError(404, "not_found", "Device incident not found")
    if row.state in CLOSED:
        raise IncidentError(409, "incident_closed", "The device incident is closed")
    if row.ack_at is None:
        return False
    sensors = (
        await session.execute(
            text(
                "SELECT s.id, s.name, s.status, s.ack_at FROM sensors s "
                "JOIN device_incident_members m ON m.sensor_id = s.id AND m.incident_id = :i "
                "WHERE m.acked_via_incident ORDER BY s.id"  # locked: _lock_incident_roots
            ),
            {"i": incident_id},
        )
    ).all()
    removed: list[int] = []
    evs = []
    for s in sensors:
        await session.execute(
            text(
                "UPDATE device_incident_members SET acked_via_incident = false "
                "WHERE incident_id = :i AND sensor_id = :s"
            ),
            {"i": incident_id, "s": s.id},
        )
        if s.ack_at is None:
            continue
        await session.execute(
            text(
                "UPDATE sensors SET ack_at = NULL, ack_user_id = NULL, ack_by = NULL, "
                "ack_comment = '', ack_status = NULL WHERE id = :s"
            ),
            {"s": s.id},
        )
        evs.append(
            await events_svc.add_event(
                session,
                "acknowledge",
                f"Acknowledgement removed by {username} (device incident #{incident_id})",
                sensor_id=s.id,
                device_id=int(row.device_id),
                group_id=row.group_id,
                sensor_name=s.name,
                device_name=row.dname,
                old_status=s.status,
                new_status=s.status,
                incident_id=incident_id,
            )
        )
        removed.append(int(s.id))
    await session.execute(
        text(
            "UPDATE device_incidents SET ack_at = NULL, ack_user_id = NULL, ack_by = NULL, "
            "ack_comment = '', updated_at = now() WHERE id = :i"
        ),
        {"i": incident_id},
    )
    await audit.record(
        session,
        ctx,
        "device_incident.unacknowledge",
        audit.entity("device_incident", incident_id, row.dname, device_id=int(row.device_id)),
        {"comment": [row.ack_comment, None], "sensor_ids": [removed, None]},
    )
    await session.commit()
    events_svc.published(rt, evs)
    for sid in removed:
        rt.hub.broadcast(
            "sensor.ack", {"id": sid, "device_id": int(row.device_id), "acknowledgement": None}
        )
        if rt.alerts is not None:
            rt.alerts.request_unacknowledged(sid)
    # the members that joined under the acknowledgement get their timers again
    await _rearm_joiners(rt, incident_id)
    rt.request_rollup()
    await broadcast(rt, [incident_id])
    return True


async def _rearm_joiners(rt: Any, incident_id: int) -> None:
    now = rt.clock.now()
    async with rt.sessionmaker() as session:
        await session.execute(
            text(
                """
                UPDATE alert_state s SET
                    next_reminder_at = CASE WHEN r.repeat_every_s IS NOT NULL
                        AND s.next_reminder_at IS NULL AND s.primary_sent_at IS NOT NULL
                        THEN CAST(:now AS timestamptz) + make_interval(secs => r.repeat_every_s)
                        ELSE s.next_reminder_at END,
                    escalation_due_at = CASE WHEN s.escalated_at IS NULL
                        AND s.escalation_due_at IS NULL AND r.escalation_after_s IS NOT NULL
                        AND cardinality(r.escalation_channel_ids) > 0
                        THEN CAST(:now AS timestamptz) + make_interval(secs => r.escalation_after_s)
                        ELSE s.escalation_due_at END,
                    updated_at = now()
                FROM alert_rules r, sensors se
                WHERE r.id = s.rule_id AND se.id = s.sensor_id AND s.incident_id = :i
                  AND s.status IN ('down','warning') AND se.ack_at IS NULL
                """
            ),
            {"i": incident_id, "now": now},
        )
        await session.commit()
    if rt.alerts is not None:
        rt.alerts.notify()
