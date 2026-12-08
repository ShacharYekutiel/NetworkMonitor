"""[grouping] Per-device alert grouping: the device incident layer on top of `alert_state`
(release 1.8.0; data-model "[grouping] Engine rules" G1-G6).

`GroupCtx` is built by the alert engine inside its claim transaction (under the engine lock) for
the devices of the claimed rows and of the due incidents. It holds the loaded incidents, their
members and rows, the devices' sensors and the resolved grouping, and implements

- G1 (`g1`): a sendable row becomes due -> today's send, held for the window, or joined;
- G2 (`decide`): the decision at the end of the window (grouped / released);
- G3 (`escalate`) / G4 (`remind`): combined escalations and reminders;
- G5 (`recovery_channels`, `evaluate_recovery`): recoveries, partial recovery, final;
- G6 (`evaluate_update`): the single "no longer answers at all" update.

State changes are written at once in the claim transaction (`set_inc`, `set_row`,
`save_member`); incident messages are returned as `IncSend` objects that the engine sends
outside the lock and records with `apply_incident_results`. The pure helpers (`count`,
`partial_due`, `member_state`, `build_payload`) have no I/O.

A device whose grouping is not effective and that has no open incident never reaches this code
(`relevant`), so its notifications are exactly 1.7.0's."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any

from sqlalchemy import text

from netmon.alerts import holds
from netmon.services import alert_grouping as grouping
from netmon.services.serialize import iso

log = logging.getLogger("netmon.alerts.incidents")

PROBLEM = ("down", "warning")
COLLECTING = ("open", "growing")
NOTIFIED = ("notified", "partially_recovered")
ACTIVE = (*COLLECTING, *NOTIFIED)
LISTED = ("immediate", "grouped", "joined")
SENDING_STALE_S = 600
LIST_CAP = 200
OTHER_CAP = 50
STAGE_LABELS = {
    "incident_summary": "SUMMARY",
    "incident_update": "UPDATE",
    "incident_escalation": "ESCALATION",
    "incident_reminder": "REMINDER",
    "incident_partial_recovery": "PARTIALLY RECOVERED",
    "incident_recovery": "DEVICE RECOVERED",
}
KIND_LABELS = {"probably_down": "DEVICE PROBABLY DOWN", "multiple_problems": "MULTIPLE PROBLEMS"}
KIND_TEXT = {"probably_down": "Device probably down", "multiple_problems": "Multiple problems"}

INCIDENT_COLUMNS = (
    "id, device_id, state, close_reason, kind, accepting, min_sensors, window_s, join_max_age_s, "
    "opened_at, decide_at, notified_at, problem_since, immediate_rule_ids, notified_channel_ids, "
    "escalated_channel_ids, update_due_at, update_sent_at, reminders_sent, messages_sent, "
    "recovery_check_at, partial_since, partial_sent_at, closed_at, ack_at, ack_user_id, ack_by, "
    "ack_comment, sending_since, sending_stage"
)
MEMBER_COLUMNS = (
    "incident_id, sensor_id, sensor_name, sensor_type, role, joined_at, event_id, status, "
    "problem_since, incident_channel_ids, recovery_channel_ids, recovered_at, "
    "recovery_event_id, handed_over_to, acked_via_incident"
)
# the columns of an alert_state row as the engine plans it (claim and incident rows)
ROW_SELECT = """
    SELECT s.*, r.name AS rule_name, r.enabled AS rule_enabled,
           r.on_statuses, r.delay_s,
           (r.scope_mode = 'all') AS rule_all,
           (r.scope_mode = 'all' OR alert_rule_covers(r.id, s.sensor_id)) AS rule_covers,
           r.escalation_after_s, r.escalation_channel_ids, r.repeat_every_s,
           r.grouping_mode,
           COALESCE((SELECT array_agg(rc.channel_id ORDER BY rc.channel_id)
                     FROM alert_rule_channels rc
                     WHERE rc.rule_id = r.id), '{}') AS rule_channels,
           se.name AS sname, se.type AS stype, se.status AS sensor_status,
           se.status_message, se.ack_at, se.device_id,
           se.severity AS sensor_severity,
           d.name AS dname, d.host AS dhost, g.id AS gid, g.name AS gname
    FROM alert_state s
    JOIN alert_rules r ON r.id = s.rule_id
    JOIN sensors se ON se.id = s.sensor_id
    JOIN devices d ON d.id = se.device_id
    JOIN groups g ON g.id = d.group_id
"""


# the order in which the engine claims due rows; also the send order of rows of one pass
# (docs/data-model.md "[grouping] Send order"): rules with a chosen scope (`selected`) before rules
# for all sensors, so the more specific rule wins the per-channel dedupe; then rule id, sensor id
CLAIM_ORDER = "(r.scope_mode = 'all'), s.rule_id, s.sensor_id"


def claim_key(r: Any) -> tuple[int, int, int]:
    """CLAIM_ORDER in Python (rows released by an incident): `selected` rules first (False < True
    as in SQL), then rule id, then sensor id."""
    return (
        1 if getattr(r, "rule_all", True) else 0,
        int(r.rule_id),
        int(r.sensor_id),
    )


async def lock_incidents(session: Any, device_ids: Any, incident_ids: Any = ()) -> set[int]:
    """[1.9] Level 3 of the lock order (services.sensors.lock_device_roots): FOR UPDATE on the
    active device incidents of `device_ids` and on `incident_ids` (any state), ascending ids,
    AFTER the groups, devices and sensors and BEFORE any alert_state row. `GroupCtx.load`
    locks the same incidents again later (already held: no wait). Returns the ids locked."""
    devs = sorted({int(d) for d in device_ids if d is not None})
    ids = sorted({int(i) for i in incident_ids if i is not None})
    if not devs and not ids:
        return set()
    return {
        int(x)
        for x in (
            await session.execute(
                text(
                    "SELECT id FROM device_incidents WHERE (device_id = ANY(:d) AND state IN "
                    "('open','growing','notified','partially_recovered')) OR id = ANY(:i) "
                    "ORDER BY id FOR UPDATE"
                ),
                {"d": devs, "i": ids},
            )
        ).scalars()
    }


def ns(row: Any) -> SimpleNamespace:
    return SimpleNamespace(**dict(row._mapping))


def active(r: Any) -> bool:
    """The rule is enabled and matches the sensor, whose status is a problem it notifies."""
    return (
        bool(r.rule_enabled)
        and bool(r.rule_covers)  # [scope]
        and r.sensor_status in PROBLEM
        and r.sensor_status in list(r.on_statuses or [])
    )


def key_of(r: Any) -> tuple[int, int]:
    return (int(r.rule_id), int(r.sensor_id))


@dataclass
class Member:
    incident_id: int
    sensor_id: int
    sensor_name: str
    sensor_type: str
    role: str
    joined_at: datetime
    event_id: int | None
    status: str
    problem_since: datetime
    incident_channel_ids: list[int] = field(default_factory=list)
    recovery_channel_ids: list[int] = field(default_factory=list)
    recovered_at: datetime | None = None
    recovery_event_id: int | None = None
    handed_over_to: int | None = None
    acked_via_incident: bool = False

    @property
    def listed(self) -> bool:
        return self.role in LISTED


@dataclass
class Incident:
    row: SimpleNamespace
    members: dict[int, Member] = field(default_factory=dict)
    rows: dict[tuple[int, int], Any] = field(default_factory=dict)

    def __getattr__(self, name: str) -> Any:
        if name in ("row", "members", "rows"):
            raise AttributeError(name)
        return getattr(self.row, name)


@dataclass
class Directive:
    """G1's answer for a due, sendable row: `individual` (today's send to `channels`, or to
    every rule channel when None), `hold` (held for the decision; nothing else to plan) or
    `join` (silent on the covered channels; `channels` get the individual alert)."""

    action: str
    channels: list[int] | None = None
    updates: dict[str, Any] = field(default_factory=dict)


@dataclass
class IncSend:
    incident_id: int
    device_id: int
    stage: str
    seq: int
    payloads: dict[int, dict[str, Any]]
    routed_rows: dict[int, list[tuple[int, int]]] = field(default_factory=dict)
    routed_members: dict[int, list[int]] = field(default_factory=dict)
    recovery_members: dict[int, list[int]] = field(default_factory=dict)
    held_members: list[int] = field(default_factory=list)
    rows_inflight: list[tuple[int, int]] = field(default_factory=list)
    count: int = 0
    label: str = ""
    keys: dict[int, tuple[Any, ...]] = field(default_factory=dict)
    ok: list[int] = field(default_factory=list)
    names: dict[str, Any] = field(default_factory=dict)  # device_name / group_id (events)
    rule_names: dict[int, list[str]] = field(default_factory=dict)  # sensor -> rule names
    sensor_meta: dict[int, dict[str, Any]] = field(default_factory=dict)


# ------------------------------------------------------------------ pure helpers
def worst(statuses: list[str | None]) -> str | None:
    if "down" in statuses:
        return "down"
    if "warning" in statuses:
        return "warning"
    return None


def partial_due(latest_recovered: datetime, partial_since: datetime, window_s: int) -> datetime:
    """Sliding settle window (W after the latest recovery) capped at 10 W after the trigger."""
    w = timedelta(seconds=int(window_s))
    return min(latest_recovered + w, partial_since + 10 * w)


def member_state(
    m: Member, sensor: dict[str, Any] | None, rows: list[Any], now: datetime
) -> tuple[str, datetime | None, datetime | None]:
    """data-model G5 "Member state at evaluation": (state, when, effective).

    `recovering`: when = effective = the end of its recovery delay (up + the largest
    `delay_s` of its rules with `up`); `recovered`: when = its up time (`recovered_at`, shown
    in messages), effective = up + that delay, the moment its recovery became due (the
    partial-recovery settle window counts from here); else (state, None, None)."""
    if m.handed_over_to is not None:
        return "recovered", m.recovered_at, m.recovered_at
    if sensor is None:
        return "dropped", None, None
    st = sensor.get("status")
    if st in PROBLEM and any(r.status in PROBLEM and active(r) for r in rows):
        return "failing", None, None
    if st in ("unreachable", "paused", "unknown") and any(r.status == "suspended" for r in rows):
        return "suspended", None, None
    if st == "up":
        delay = max(
            (int(r.delay_s or 0) for r in rows if "up" in list(r.on_statuses or [])), default=0
        )
        since = sensor.get("last_status_change_at") or now
        end = since + timedelta(seconds=delay)
        if now < end:
            return "recovering", end, end
        return "recovered", since, end
    return "dropped", None, None


# ------------------------------------------------------------------ the pass context
class GroupCtx:
    def __init__(
        self,
        rt: Any,
        session: Any,
        now: datetime,
        cfg: dict[str, Any],
        maint: Any,
        flap_ids: set[int],
        hold_log: holds.HoldLog,
    ) -> None:
        self.rt = rt
        self.session = session
        self.now = now
        self.cfg = cfg
        self.maint = maint
        self.flap_ids = flap_ids
        self.holds = hold_log
        self.glob = grouping.glob_of(cfg)
        self.mode = str(cfg.get("alert_grouping_mode") or "wait")
        self.eff: dict[int, grouping.Effective] = {}
        self.incidents: dict[int, Incident] = {}
        self.by_device: dict[int, list[Incident]] = {}
        self.sensors: dict[int, dict[str, Any]] = {}
        self.dev_sensors: dict[int, list[int]] = {}
        self.devices: dict[int, dict[str, Any]] = {}
        self.channels: set[int] = set()
        self.sends: list[IncSend] = []
        self.extra: list[tuple[Any, Directive]] = []  # rows released for an individual send
        self.grouped_events: list[dict[str, Any]] = []
        self.changed_incidents: set[int] = set()
        self._w0: dict[int, set[int]] = {}
        self._esc_planned: dict[int, set[int]] = {}
        self._rem_planned: dict[int, set[int]] = {}
        self._handover: dict[int, list[Member]] = {}
        # incident channels of members of incidents that are no longer loaded (closed), for
        # claimed recovery rows that still point at them: (incident id, sensor id) -> channels
        self._closed_member_channels: dict[tuple[int, int], list[int]] = {}
        self.nlog: Any = None  # [notif-log] the pass's `notification_log.Batch` (engine)

    def skip(
        self,
        r: Any,
        reason: str,
        incident_id: int | None,
        channel: int | None = None,
        stage: str = "problem",
        **detail: Any,
    ) -> None:
        """[notif-log] a decision of the incident planner not to send r's notification."""
        if self.nlog is None:
            return
        from netmon.services import notification_log as nl

        d = {k: v for k, v in detail.items() if v is not None}
        if incident_id is not None:
            d.setdefault("incident_id", int(incident_id))
        self.nlog.add(
            time=self.now,
            outcome="skipped",
            stage=stage,
            reason=reason,
            channel_id=channel,
            **nl.row_ref(r, bool(self.cfg.get("_severity_on"))),
            incident_id=int(incident_id) if incident_id is not None else None,
            detail=d or None,
        )

    def skip_invalid(self, r: Any, incident_id: int | None, **detail: Any) -> None:
        """r is no longer sendable (`valid` false): its reason."""
        from netmon.services import notification_log as nl

        if not active(r):
            reason = nl.inactive_reason(r)
        elif r.ack_at is not None:
            reason = "acknowledged"
        else:
            reason = "flapping"
        self.skip(r, reason, incident_id, **detail)

    # ---------------------------------------------------------------- loading
    async def load(self, device_ids: set[int]) -> None:
        ids = sorted(device_ids)
        if not ids:
            return
        s = self.session
        self.eff = await grouping.effective(s, ids, self.glob)
        self.channels = {
            int(c)
            for c in (
                await s.execute(text("SELECT id FROM notification_channels WHERE enabled"))
            ).scalars()
        }
        for d in await s.execute(
            text(
                "SELECT d.id, d.name, d.host, d.enabled, g.id AS gid, g.name AS gname "
                "FROM devices d JOIN groups g ON g.id = d.group_id WHERE d.id = ANY(:d)"
            ),
            {"d": ids},
        ):
            self.devices[int(d.id)] = dict(d._mapping)
        for x in await s.execute(
            text(
                "SELECT id, device_id, name, type, enabled, sort_order, status, status_message, "
                "ack_at, severity, last_status_change_at FROM sensors WHERE device_id = ANY(:d) "
                "ORDER BY id"
            ),
            {"d": ids},
        ):
            m = dict(x._mapping)
            if not self.devices.get(int(x.device_id), {}).get("enabled", True):
                m["enabled"] = False
            self.sensors[int(x.id)] = m
            self.dev_sensors.setdefault(int(x.device_id), []).append(int(x.id))
        # lock the open incidents in ascending id order (a consistent lock order with the
        # acknowledge endpoints, which lock one incident and then its sensors)
        for i in await s.execute(
            text(
                f"SELECT {INCIDENT_COLUMNS} FROM device_incidents "  # noqa: S608
                "WHERE device_id = ANY(:d) AND state IN "
                "('open','growing','notified','partially_recovered') ORDER BY id FOR UPDATE"
            ),
            {"d": ids},
        ):
            self._add_incident(ns(i))
        if not self.incidents:
            return
        inc_ids = sorted(self.incidents)
        for m in await s.execute(
            text(
                f"SELECT {MEMBER_COLUMNS} FROM device_incident_members "  # noqa: S608
                "WHERE incident_id = ANY(:i) ORDER BY incident_id, sensor_id"
            ),
            {"i": inc_ids},
        ):
            mm = Member(**dict(m._mapping))
            mm.incident_channel_ids = list(mm.incident_channel_ids or [])
            mm.recovery_channel_ids = list(mm.recovery_channel_ids or [])
            self.incidents[int(m.incident_id)].members[int(m.sensor_id)] = mm

    async def load_rows(self, claimed: dict[tuple[int, int], Any]) -> None:
        """The alert_state rows of the loaded incidents (claimed rows are shared objects)."""
        # A recovery row can become due only after its incident closed: the final evaluation
        # reads the sensors' statuses, so a member whose `up` committed after the pass claimed its
        # rows is counted recovered and the incident closes, and its row is claimed by the next
        # pass. Its incident channels were told by the final message (G5: the individual recovery
        # goes only to the other notified channels), so they are looked up for closed incidents.
        gone = sorted(
            {
                (int(r.incident_id), int(r.sensor_id))
                for r in claimed.values()
                if getattr(r, "incident_id", None) is not None
                and r.status == "up"
                and int(r.incident_id) not in self.incidents
            }
        )
        if gone:
            for m in await self.session.execute(
                text(
                    "SELECT incident_id, sensor_id, incident_channel_ids "
                    "FROM device_incident_members WHERE (incident_id, sensor_id) IN "
                    "(SELECT * FROM unnest(CAST(:i AS bigint[]), CAST(:s AS integer[])))"
                ),
                {"i": [g[0] for g in gone], "s": [g[1] for g in gone]},
            ):
                self._closed_member_channels[(int(m.incident_id), int(m.sensor_id))] = [
                    int(c) for c in (m.incident_channel_ids or [])
                ]
        if not self.incidents:
            return
        for r in await self.session.execute(
            # the claim order (never the physical row order: it decides the send order of
            # rows released at the same instant)
            text(ROW_SELECT + " WHERE s.incident_id = ANY(:i) ORDER BY " + CLAIM_ORDER),
            {"i": sorted(self.incidents)},
        ):
            k = (int(r.rule_id), int(r.sensor_id))
            row = claimed.get(k) or ns(r)
            inc = self.incidents.get(int(r.incident_id))
            if inc is not None:
                inc.rows[k] = row

    def _add_incident(self, row: SimpleNamespace) -> Incident:
        row.immediate_rule_ids = list(row.immediate_rule_ids or [])
        row.notified_channel_ids = list(row.notified_channel_ids or [])
        row.escalated_channel_ids = list(row.escalated_channel_ids or [])
        inc = Incident(row)
        self.incidents[int(row.id)] = inc
        self.by_device.setdefault(int(row.device_id), []).append(inc)
        return inc

    # ---------------------------------------------------------------- queries
    def effective(self, did: int) -> bool:
        e = self.eff.get(did)
        return e is not None and e.effective

    def relevant(self, did: int) -> bool:
        return self.effective(did) or bool(self.by_device.get(did))

    def in_flight(self, inc: Incident) -> bool:
        ss = inc.sending_since
        return ss is not None and ss > self.now - timedelta(seconds=SENDING_STALE_S)

    def blocked(self, did: int) -> bool:
        """A grouped message of the device is being sent right now: its rows wait for the
        results (the covered channels are not known yet)."""
        return any(
            self.in_flight(i) and i.sending_stage in ("incident_problem", "incident_summary")
            for i in self.by_device.get(did, [])
        )

    def open_incidents(self, did: int) -> list[Incident]:
        return [i for i in self.by_device.get(did, []) if i.state in ACTIVE]

    def accepting(self, did: int) -> Incident | None:
        for i in self.open_incidents(did):
            if i.accepting:
                return i
        return None

    def member_incident(self, did: int, sid: int) -> Incident | None:
        cands = [
            i
            for i in self.open_incidents(did)
            if sid in i.members and i.members[sid].handed_over_to is None
        ]
        return max(cands, key=lambda i: int(i.id)) if cands else None

    def device_sensors(self, did: int) -> list[dict[str, Any]]:
        return [self.sensors[s] for s in self.dev_sensors.get(did, [])]

    def valid(self, r: Any) -> bool:
        """Still sendable at use: active, not acknowledged, not flap-suppressed."""
        return active(r) and r.ack_at is None and int(r.sensor_id) not in self.flap_ids

    def in_maint(self, did: int) -> bool:
        return bool(self.maint is not None and self.maint.in_maintenance(did))

    def count(self, inc: Incident) -> int:
        """Distinct sensors with a valid held row or a valid row sent immediately."""
        return len(
            {
                sid
                for (_, sid), r in inc.rows.items()
                if r.status in PROBLEM
                and int(getattr(r, "incident_id", 0) or 0) == int(inc.id)
                and self.valid(r)
            }
        )

    def mode_of(self, r: Any) -> str:
        return str(getattr(r, "grouping_mode", None) or self.mode)

    # ---------------------------------------------------------------- writes
    async def set_inc(self, inc: Incident, **cols: Any) -> None:
        for k, v in cols.items():
            setattr(inc.row, k, v)
        clauses = ", ".join(f"{k} = :{k}" for k in cols)
        await self.session.execute(
            text(
                f"UPDATE device_incidents SET {clauses}, updated_at = now() "  # noqa: S608
                "WHERE id = :_id"
            ),
            {**cols, "_id": inc.id},
        )
        self.changed_incidents.add(int(inc.id))

    async def set_row(self, r: Any, **cols: Any) -> None:
        for k, v in cols.items():
            setattr(r, k, v)
        if not cols:
            return
        clauses = ", ".join(f"{k} = :{k}" for k in cols)
        await self.session.execute(
            text(
                f"UPDATE alert_state SET {clauses}, updated_at = now() "  # noqa: S608
                "WHERE rule_id = :_r AND sensor_id = :_s"
            ),
            {**cols, "_r": r.rule_id, "_s": r.sensor_id},
        )

    async def save_member(self, m: Member) -> None:
        await self.session.execute(
            text(
                f"""
                INSERT INTO device_incident_members ({MEMBER_COLUMNS})
                VALUES (:incident_id, :sensor_id, :sensor_name, :sensor_type, :role, :joined_at,
                        :event_id, :status, :problem_since, :incident_channel_ids,
                        :recovery_channel_ids, :recovered_at, :recovery_event_id,
                        :handed_over_to, :acked_via_incident)
                ON CONFLICT (incident_id, sensor_id) DO UPDATE SET
                    sensor_name = EXCLUDED.sensor_name, role = EXCLUDED.role,
                    event_id = EXCLUDED.event_id, status = EXCLUDED.status,
                    problem_since = EXCLUDED.problem_since,
                    incident_channel_ids = EXCLUDED.incident_channel_ids,
                    recovery_channel_ids = EXCLUDED.recovery_channel_ids,
                    recovered_at = EXCLUDED.recovered_at,
                    recovery_event_id = EXCLUDED.recovery_event_id,
                    handed_over_to = EXCLUDED.handed_over_to,
                    acked_via_incident = EXCLUDED.acked_via_incident
                """  # noqa: S608
            ),
            {**m.__dict__},
        )
        self.changed_incidents.add(int(m.incident_id))

    async def _open(self, did: int, r: Any, w0: bool) -> Incident:
        e = self.eff[did]
        for old in self.open_incidents(did):  # at most one accepting incident per device
            if old.accepting:
                await self.set_inc(old, accepting=False)
        decide = self.now if w0 else self.now + timedelta(seconds=e.w)
        row = (
            await self.session.execute(
                text(
                    f"""
                    INSERT INTO device_incidents (device_id, state, accepting, min_sensors,
                        window_s, join_max_age_s, opened_at, decide_at, problem_since)
                    VALUES (:d, 'open', true, :n, :w, :a, :now, :decide, :ps)
                    RETURNING {INCIDENT_COLUMNS}
                    """  # noqa: S608
                ),
                {
                    "d": did,
                    "n": e.n,
                    "w": e.w,
                    "a": e.a_s,
                    "now": self.now,
                    "decide": decide,
                    "ps": r.problem_since,
                },
            )
        ).first()
        assert row is not None
        inc = self._add_incident(ns(row))
        self.changed_incidents.add(int(inc.id))
        for m in self._handover.pop(did, []):  # re-failures refused by the age limit
            m.handed_over_to = int(inc.id)
            await self.save_member(m)
        return inc

    # ---------------------------------------------------------------- G1
    def note_sendable(self, r: Any) -> None:
        """W = 0 needs to know how many sensors of the device are due in this pass."""
        self._w0.setdefault(int(r.device_id), set()).add(int(r.sensor_id))

    async def g1(self, r: Any) -> Directive | None:
        """A due, sendable problem row (active, not acknowledged, not in maintenance, not
        flapping). None = today's flow (grouping not involved)."""
        did, sid = int(r.device_id), int(r.sensor_id)
        if not self.relevant(did):
            return None
        rid = getattr(r, "incident_id", None)
        if r.primary_sent_at is not None and (rid is None or rid not in self.incidents):
            return None  # a problem notified individually changes its status: as today
        eff = self.effective(did)
        inc = self.member_incident(did, sid) or self.accepting(did)
        while inc is not None and inc.state in NOTIFIED:
            mem = inc.members.get(sid)
            new = (
                mem is None
                or mem.recovered_at is not None
                or mem.role in ("left", "released", "held")
            )
            if not new:
                break
            aged = int(inc.join_max_age_s) > 0 and self.now >= inc.opened_at + timedelta(
                seconds=int(inc.join_max_age_s)
            )
            if aged or (mem is None and not eff) or (mem is None and not inc.accepting):
                if inc.accepting:
                    await self.set_inc(inc, accepting=False)
                if mem is not None and aged:
                    self._handover.setdefault(did, []).append(mem)
                nxt = self.accepting(did)
                inc = nxt if nxt is not inc else None
                continue
            break
        if inc is None:
            if not eff:
                return None
            e = self.eff[did]
            if e.w == 0:
                if len(self._w0.get(did, ())) < e.n:
                    return None
                inc = await self._open(did, r, True)
            else:
                inc = await self._open(did, r, False)
        if inc.state in COLLECTING:
            return await self._collect(inc, r)
        return await self._join(inc, r)

    def _member(self, inc: Incident, r: Any, role: str) -> tuple[Member, bool]:
        sid = int(r.sensor_id)
        m = inc.members.get(sid)
        sensor = self.sensors.get(sid, {})
        if m is None:
            m = Member(
                incident_id=int(inc.id),
                sensor_id=sid,
                sensor_name=str(r.sname),
                sensor_type=str(r.stype),
                role=role,
                joined_at=self.now,
                event_id=r.event_id,
                status=str(r.status),
                problem_since=r.problem_since,
            )
            inc.members[sid] = m
            return m, True
        m.sensor_name = str(sensor.get("name") or m.sensor_name)
        m.event_id = r.event_id
        m.status = str(r.status)
        m.problem_since = r.problem_since
        return m, False

    async def _collect(self, inc: Incident, r: Any) -> Directive:
        k = key_of(r)
        inc.rows[k] = r
        m, _new = self._member(inc, r, "held")
        hold_clear = holds.clear()
        if self.mode_of(r) == "immediate" and int(r.rule_id) not in inc.immediate_rule_ids:
            await self.set_inc(inc, immediate_rule_ids=[*inc.immediate_rule_ids, int(r.rule_id)])
            m.role = "immediate"
            await self.save_member(m)
            r.incident_id = int(inc.id)
            r.incident_hold = False
            await self._recount(inc)
            return Directive("individual", None, {"incident_id": int(inc.id), **hold_clear})
        if m.role in ("left", "released"):
            m.role = "held"
        await self.save_member(m)
        esc = r.escalation_due_at
        if esc is not None and inc.decide_at is not None and esc < inc.decide_at:
            esc = inc.decide_at
        hold = holds.start(
            getattr(r, "hold_reason", None), "grouping_window", self.now, inc.decide_at
        )
        await self.set_row(
            r,
            incident_id=int(inc.id),
            incident_hold=True,
            due_at=None,
            escalation_due_at=esc,
            **hold,
        )
        if int(inc.window_s) > 0 and getattr(r, "_hold_prev", None) != "grouping_window":
            self.skip(  # [notif-log] the end is logged by the decision (grouped / released)
                r,
                "held_by_grouping",
                int(inc.id),
                until=iso(inc.decide_at),
                window_s=int(inc.window_s),
            )
            self.holds.add(
                **self._hold_args(r),
                reason="grouping_window",
                until=inc.decide_at,
                incident_id=int(inc.id),
                window_s=int(inc.window_s),
            )
        await self._recount(inc)
        return Directive("hold")

    def _hold_args(self, r: Any) -> dict[str, Any]:
        return {
            "sensor_id": int(r.sensor_id),
            "device_id": int(r.device_id),
            "group_id": int(r.gid),
            "sensor_name": r.sname,
            "device_name": r.dname,
            "status": r.status,
            "severity": r.sensor_severity if self.cfg.get("_severity_on") else None,
            "cause_event_id": r.event_id,
            "rule": (int(r.rule_id), str(r.rule_name), int(r.delay_s or 0)),
        }

    async def _recount(self, inc: Incident) -> None:
        if inc.state not in COLLECTING:
            return
        st = "growing" if self.count(inc) >= int(inc.min_sensors) else "open"
        if st != inc.state:
            await self.set_inc(inc, state=st)

    async def _join(self, inc: Incident, r: Any) -> Directive:
        sid = int(r.sensor_id)
        old = inc.members.get(sid)
        new_failure = (
            old is None or old.recovered_at is not None or old.role in ("left", "released", "held")
        )
        m, _ = self._member(inc, r, "joined")
        if m.role not in LISTED:
            m.role = "joined"
        m.recovered_at = None
        m.recovery_event_id = None
        m.handed_over_to = None
        rule_chans = [int(c) for c in (r.rule_channels or [])]
        notified = set(inc.notified_channel_ids)
        covered = [c for c in rule_chans if c in notified]
        other = [c for c in rule_chans if c not in notified]
        upd: dict[str, Any] = {"incident_id": int(inc.id), **holds.clear()}
        if covered:
            upd["notified_channel_ids"] = sorted(
                {*(int(c) for c in (r.notified_channel_ids or [])), *covered}
            )
            upd["primary_sent_at"] = r.primary_sent_at or self.now
            if r.repeat_every_s:
                upd["next_reminder_at"] = self.now + timedelta(seconds=int(r.repeat_every_s))
            m.incident_channel_ids = sorted({*m.incident_channel_ids, *covered})
            if "up" in list(r.on_statuses or []):
                m.recovery_channel_ids = sorted({*m.recovery_channel_ids, *covered})
        for c in covered:  # [notif-log]
            self.skip(r, "joined_incident", int(inc.id), c)
        if inc.ack_at is not None:  # covered by the incident acknowledgement
            for c in other:
                self.skip(r, "acknowledged", int(inc.id), c)
            other = []
            upd["escalation_due_at"] = None
            upd["next_reminder_at"] = None
        await self.save_member(m)
        r.incident_id = int(inc.id)
        inc.rows[key_of(r)] = r
        if new_failure:
            self.grouped_events.append(self._grouped_event(inc, r, [str(r.rule_name)]))
        return Directive("join", other, upd)

    def _grouped_event(self, inc: Incident, r: Any, rules: list[str]) -> dict[str, Any]:
        names = sorted(set(rules))
        rl = (
            f'rule "{names[0]}"'
            if len(names) == 1
            else "rules " + ", ".join(f'"{n}"' for n in names)
        )
        return {
            "sensor_id": int(r.sensor_id),
            "device_id": int(r.device_id),
            "group_id": int(r.gid),
            "sensor_name": r.sname,
            "device_name": r.dname,
            "new_status": r.status,
            "severity": r.sensor_severity if self.cfg.get("_severity_on") else None,
            "incident_id": int(inc.id),
            "cause_event_id": r.event_id,
            "message": (f"Grouped into device incident #{inc.id}: no separate notification ({rl})"),
        }

    # ---------------------------------------------------------------- G2
    def due_decisions(self) -> list[Incident]:
        return sorted(
            (
                i
                for i in self.incidents.values()
                if i.state in COLLECTING
                and i.decide_at is not None
                and i.decide_at <= self.now
                and not self.in_flight(i)
            ),
            key=lambda i: int(i.id),
        )

    async def decide(self, inc: Incident) -> None:
        did = int(inc.device_id)
        rows = [r for r in inc.rows.values() if int(getattr(r, "incident_id", 0) or 0) == inc.id]
        held = [r for r in rows if getattr(r, "incident_hold", False)]
        immediate = [r for r in rows if not getattr(r, "incident_hold", False)]
        if self.in_maint(did):  # G2.1
            w = self.maint.window_for(did) if self.maint is not None else None
            for r in held:
                prev = getattr(r, "hold_reason", None)
                await self.set_row(
                    r,
                    incident_hold=False,
                    incident_id=None,
                    maintenance_suppressed=True,
                    **holds.start(prev, "maintenance", self.now, None),
                )
                self.skip(
                    r,
                    "maintenance",
                    int(inc.id),
                    window=w[1] if w else None,
                    until=iso(w[2]) if w else None,
                )
                if prev != "maintenance":
                    self.holds.add(
                        **self._hold_args(r),
                        reason="maintenance",
                        until=w[2] if w else None,
                        maint_name=w[1] if w else None,
                    )
            for r in immediate:
                await self.set_row(r, incident_id=None)
            await self._close_members(inc, "released")
            await self._close(inc, "released", "maintenance")
            return
        if not self.effective(did):  # G2.2
            await self.release(inc, "grouping_off")
            return
        for r in held:  # G2.3 re-validate
            if not self.valid(r):
                self.skip_invalid(r, int(inc.id))
            if not active(r):
                if not list(r.notified_channel_ids or []):
                    await self.session.execute(
                        text("DELETE FROM alert_state WHERE rule_id = :r AND sensor_id = :s"),
                        {"r": r.rule_id, "s": r.sensor_id},
                    )
                    r.status = "_deleted"
                    r.incident_id = None
                else:
                    await self.set_row(r, incident_hold=False, incident_id=None, **holds.clear())
                self.holds.touch(int(r.sensor_id), did)
            elif r.ack_at is not None:
                await self.set_row(r, incident_hold=False, incident_id=None, **holds.clear())
                self.holds.touch(int(r.sensor_id), did)
            elif int(r.sensor_id) in self.flap_ids:
                prev = getattr(r, "hold_reason", None)
                await self.set_row(
                    r,
                    incident_hold=False,
                    incident_id=None,
                    flap_suppressed=True,
                    **holds.start(prev, "flapping", self.now, None),
                )
                if prev != "flapping":
                    self.holds.add(**self._hold_args(r), reason="flapping", until=None)
        valid_sids = {
            int(r.sensor_id)
            for r in rows
            if r.status in PROBLEM
            and int(getattr(r, "incident_id", 0) or 0) == inc.id
            and self.valid(r)
        }
        for sid, m in inc.members.items():
            if m.role in ("held", "immediate") and sid not in valid_sids:
                m.role = "left"
                await self.save_member(m)
        n = self.count(inc)
        if n == 0:  # G2.4
            for r in immediate:
                if int(getattr(r, "incident_id", 0) or 0) == inc.id:
                    await self.set_row(r, incident_id=None)
            await self._close_members(inc, "released")
            await self._close(inc, "released", "no_members")
            return
        if n < int(inc.min_sensors):  # G2.5
            await self.release(inc, "below_threshold")
            return
        await self._grouped(inc)  # G2.6

    async def release(self, inc: Incident, reason: str) -> None:
        """G2.5: every valid held row gets its normal individual problem send in this pass."""
        for r in sorted(inc.rows.values(), key=claim_key):  # released in the claim order
            if int(getattr(r, "incident_id", 0) or 0) != inc.id:
                continue
            if getattr(r, "incident_hold", False):
                if r.status in PROBLEM and self.valid(r) and not self.in_maint(int(r.device_id)):
                    r.incident_hold = False
                    r.incident_id = None
                    r.due_at = self.now
                    r._released = (int(inc.id), reason)  # [notif-log] detail of its send
                    self.extra.append(
                        (
                            r,
                            Directive(
                                "individual",
                                None,
                                {"incident_hold": False, "incident_id": None, **holds.clear()},
                            ),
                        )
                    )
                else:
                    if r.status in PROBLEM:  # [notif-log]
                        if self.in_maint(int(r.device_id)):
                            self.skip(r, "maintenance", int(inc.id))
                        elif not self.valid(r):
                            self.skip_invalid(r, int(inc.id))
                    await self.set_row(r, incident_hold=False, incident_id=None, **holds.clear())
                    self.holds.touch(int(r.sensor_id), int(r.device_id))
            else:
                await self.set_row(r, incident_id=None)
        await self._close_members(inc, "released")
        await self._close(inc, "released", reason)

    async def _close_members(self, inc: Incident, role: str) -> None:
        for m in inc.members.values():
            if m.role in ("held", "immediate"):
                m.role = role
                await self.save_member(m)

    async def _close(self, inc: Incident, state: str, reason: str) -> None:
        await self.set_inc(
            inc,
            state=state,
            close_reason=reason,
            accepting=False,
            decide_at=None,
            update_due_at=None,
            recovery_check_at=None,
            closed_at=self.now,
        )

    def _routing(
        self, inc: Incident, rows: list[Any], escalation: bool = False
    ) -> dict[int, list[Any]]:
        """channel -> the given rows routed to it (enabled channels only)."""
        out: dict[int, list[Any]] = {}
        for r in rows:
            chans = r.escalation_channel_ids if escalation else r.rule_channels
            for c in chans or []:
                if int(c) in self.channels:
                    out.setdefault(int(c), []).append(r)
        return out

    async def _grouped(self, inc: Incident) -> None:
        did = int(inc.device_id)
        rows = [
            r
            for r in inc.rows.values()
            if int(getattr(r, "incident_id", 0) or 0) == inc.id
            and r.status in PROBLEM
            and self.valid(r)
        ]
        held = [r for r in rows if getattr(r, "incident_hold", False)]
        immediate = [r for r in rows if not getattr(r, "incident_hold", False)]
        for r in rows:  # the member's problem as it is now (a held down -> warning)
            m = inc.members.get(int(r.sensor_id))
            if m is not None:
                m.status = str(r.status)
                m.event_id = r.event_id
        imm_chans: set[int] = set()
        already: dict[int, set[int]] = {}
        for r in immediate:
            got = {int(c) for c in (r.notified_channel_ids or [])}
            if getattr(r, "sending_since", None) is not None:
                got |= {int(c) for c in (r.rule_channels or [])}
            imm_chans |= got
            for c in got:
                already.setdefault(c, set()).add(int(r.sensor_id))
        kind = grouping.kind(self.device_sensors(did))
        routing = self._routing(inc, rows)
        seq = int(inc.messages_sent) + 1
        payloads: dict[int, dict[str, Any]] = {}
        routed_rows: dict[int, list[tuple[int, int]]] = {}
        routed_members: dict[int, list[int]] = {}
        recovery_members: dict[int, list[int]] = {}
        stages: set[str] = set()
        for c, crow in sorted(routing.items()):
            members = sorted({int(r.sensor_id) for r in crow})
            stage = "incident_summary" if c in imm_chans else "incident_problem"
            told = already.get(c, set())
            if stage == "incident_summary" and all(s in told for s in members):
                continue  # its only members were announced individually (T6)
            stages.add(stage)
            routed_rows[c] = [key_of(r) for r in crow]
            routed_members[c] = members
            recovery_members[c] = sorted(
                {int(r.sensor_id) for r in crow if "up" in list(r.on_statuses or [])}
            )
            payloads[c] = self.payload(
                inc,
                stage,
                [inc.members[s] for s in members if s in inc.members],
                crow,
                kind=kind,
                already=told,
                state_after="notified",
            )
        for r in held:
            rc = [int(c) for c in (r.rule_channels or [])]
            if not rc:  # [notif-log]
                self.skip(r, "rule_has_no_channels", int(inc.id))
            for c in rc:
                if c not in self.channels:
                    self.skip(r, "channel_disabled", int(inc.id), c)
            await self.set_row(
                r,
                incident_hold=False,
                sending_since=self.now if payloads else None,
                **holds.clear(),
            )
            self.holds.touch(int(r.sensor_id), did)
        held_members = sorted(
            {int(r.sensor_id) for r in held}
            - {s for s, m in inc.members.items() if m.role == "immediate"}
        )
        for s in {int(r.sensor_id) for r in rows}:
            m = inc.members.get(s)
            if m is not None:
                if s in held_members:
                    m.role = "grouped"
                await self.save_member(m)
        cols: dict[str, Any] = {
            "state": "notified",
            "notified_at": self.now,
            "decide_at": None,
            "kind": kind,
        }
        if payloads:
            stage_col = "incident_problem" if "incident_problem" in stages else "incident_summary"
            cols.update(messages_sent=seq, sending_since=self.now, sending_stage=stage_col)
        await self.set_inc(inc, **cols)
        rule_names: dict[int, list[str]] = {}
        for r in held:
            rule_names.setdefault(int(r.sensor_id), []).append(str(r.rule_name))
        meta = {int(r.sensor_id): self._event_meta(r) for r in held}
        if payloads:
            self.sends.append(
                IncSend(
                    int(inc.id),
                    did,
                    "incident_problem" if "incident_problem" in stages else "incident_summary",
                    seq,
                    payloads,
                    routed_rows,
                    routed_members,
                    recovery_members,
                    held_members,
                    [key_of(r) for r in held],
                    count=len({s for v in routed_members.values() for s in v}),
                    label=self._label("incident_problem", kind)
                    if "incident_problem" in stages
                    else "SUMMARY " + KIND_LABELS[kind],
                    rule_names=rule_names,
                    sensor_meta=meta,
                )
            )
        else:  # nothing to send (no enabled channel): the members are absorbed anyway
            for s in held_members:
                if s in meta:
                    self.grouped_events.append(
                        {**meta[s], "message": self._grouped_msg(inc, rule_names.get(s, []))}
                    )

    def _event_meta(self, r: Any) -> dict[str, Any]:
        return {
            "sensor_id": int(r.sensor_id),
            "device_id": int(r.device_id),
            "group_id": int(r.gid),
            "sensor_name": r.sname,
            "device_name": r.dname,
            "new_status": r.status,
            "severity": r.sensor_severity if self.cfg.get("_severity_on") else None,
            "incident_id": int(r.incident_id) if r.incident_id is not None else None,
            "cause_event_id": r.event_id,
        }

    @staticmethod
    def _grouped_msg(inc: Any, rules: list[str]) -> str:
        names = sorted(set(rules))
        rl = (
            f'rule "{names[0]}"'
            if len(names) == 1
            else "rules " + ", ".join(f'"{n}"' for n in names)
        )
        return f"Grouped into device incident #{inc.id}: no separate notification ({rl})"

    @staticmethod
    def _label(stage: str, kind: str | None) -> str:
        if stage == "incident_problem":
            return KIND_LABELS.get(kind or "multiple_problems", "MULTIPLE PROBLEMS")
        return STAGE_LABELS.get(stage, stage)

    # ---------------------------------------------------------------- payloads
    def payload(
        self,
        inc: Incident,
        stage: str,
        listed: list[Member],
        routing_rows: list[Any],
        *,
        kind: str | None,
        already: set[int] | None = None,
        state_after: str | None = None,
        previous_kind: str | None = None,
    ) -> dict[str, Any]:
        from netmon.chatack.service import decorate_payload

        did = int(inc.device_id)
        dev = self.devices.get(did, {})
        sens = self.device_sensors(did)
        sev_on = bool(self.cfg.get("_severity_on"))
        p = build_payload(
            inc=inc,
            stage=stage,
            listed=listed,
            sensors={int(s["id"]): s for s in sens},
            device={"id": did, "name": dev.get("name"), "host": dev.get("host")},
            group={"id": dev.get("gid"), "name": dev.get("gname")},
            rules=sorted({(int(r.rule_id), str(r.rule_name)) for r in routing_rows}),
            public_base_url=self.cfg.get("public_base_url"),
            now=self.now,
            kind=kind,
            previous_kind=previous_kind,
            already=already or set(),
            state_after=state_after or inc.state,
            sev_on=sev_on,
            after_maintenance=any(
                bool(getattr(r, "maintenance_suppressed", False)) for r in routing_rows
            ),
            after_flapping=any(bool(getattr(r, "flap_suppressed", False)) for r in routing_rows),
        )
        return decorate_payload(self.rt, p, self.cfg)

    # ---------------------------------------------------------------- G3 / G4
    def _member_rows(self, inc: Incident, sid: int) -> list[Any]:
        return [
            r
            for (_, s), r in inc.rows.items()
            if s == sid and int(getattr(r, "incident_id", 0) or 0) == inc.id
        ]

    def _sendable_member_rows(self, inc: Incident) -> list[Any]:
        did = int(inc.device_id)
        return [
            r
            for (_, sid), r in inc.rows.items()
            if int(getattr(r, "incident_id", 0) or 0) == inc.id
            and r.status in PROBLEM
            and self.valid(r)
            and not self.in_maint(did)
            and sid in inc.members
            and inc.members[sid].listed
        ]

    async def escalate(self, r: Any) -> bool:
        """G3. True when the row's escalation is handled by the incident (the caller consumes
        the row: `escalation_due_at = NULL`, `escalated_at = now`)."""
        inc = self.incidents.get(int(getattr(r, "incident_id", 0) or 0))
        if inc is None or inc.state not in NOTIFIED:
            return False
        m = inc.members.get(int(r.sensor_id))
        if m is None or not m.incident_channel_ids or not m.listed:
            return False
        if not self.valid(r) or self.in_maint(int(r.device_id)) or not r.escalation_after_s:
            return False
        planned = self._esc_planned.setdefault(int(inc.id), set())
        targets = [
            int(e)
            for e in (r.escalation_channel_ids or [])
            if int(e) not in inc.escalated_channel_ids
            and int(e) not in planned
            and int(e) in self.channels
        ]
        if not targets:
            return True
        pool = self._sendable_member_rows(inc)
        routing = self._routing(inc, pool, escalation=True)
        kind = grouping.kind(self.device_sensors(int(inc.device_id)))
        seq = int(inc.messages_sent) + 1
        payloads: dict[int, dict[str, Any]] = {}
        routed_rows: dict[int, list[tuple[int, int]]] = {}
        routed_members: dict[int, list[int]] = {}
        inflight: set[tuple[int, int]] = set()
        for e in targets:
            crow = routing.get(e, [])
            if not crow:
                continue
            planned.add(e)
            members = sorted({int(x.sensor_id) for x in crow})
            payloads[e] = self.payload(
                inc,
                "incident_escalation",
                [inc.members[s] for s in members],
                crow,
                kind=kind,
            )
            routed_rows[e] = [key_of(x) for x in crow]
            routed_members[e] = members
            for x in crow:
                inflight.add(key_of(x))
        # the other members' escalation timers are consumed when every channel they would
        # escalate to has been escalated now or before (else they escalate later, to the rest)
        done = set(inc.escalated_channel_ids) | planned
        for k in sorted(inflight):
            x = inc.rows.get(k)
            if x is None or x is r:
                continue
            cols: dict[str, Any] = {"sending_since": self.now}
            if {int(c) for c in (x.escalation_channel_ids or [])} <= done:
                cols.update(escalated_at=self.now, escalation_due_at=None)
            await self.set_row(x, **cols)
        if payloads:
            await self.set_inc(inc, messages_sent=seq, kind=kind)
            self.sends.append(
                IncSend(
                    int(inc.id),
                    int(inc.device_id),
                    "incident_escalation",
                    seq,
                    payloads,
                    routed_rows,
                    routed_members,
                    rows_inflight=sorted(inflight),
                    count=len({s for v in routed_members.values() for s in v}),
                    label="ESCALATION " + KIND_LABELS[kind],
                )
            )
            if key_of(r) in inflight:
                await self.set_row(r, sending_since=self.now)
        return True

    async def remind(self, r: Any) -> list[int] | None:
        """G4. None = today's handling; else the rule channels that still get the row's
        individual reminder (its channels that are not incident channels of the member)."""
        inc = self.incidents.get(int(getattr(r, "incident_id", 0) or 0))
        if inc is None or inc.state not in NOTIFIED:
            return None
        m = inc.members.get(int(r.sensor_id))
        if m is None or not m.listed:
            return None
        if not self.valid(r) or not r.repeat_every_s:
            return None
        if self.in_maint(int(r.device_id)):
            return None
        rule_chans = [int(c) for c in (r.rule_channels or [])]
        inc_chans = [c for c in rule_chans if c in m.incident_channel_ids]
        if not inc_chans:
            return None
        planned = self._rem_planned.setdefault(int(inc.id), set())
        pool = self._sendable_member_rows(inc)
        routing = self._routing(inc, pool)
        kind = grouping.kind(self.device_sensors(int(inc.device_id)))
        for c in inc_chans:
            if c in planned or c not in self.channels:
                continue
            planned.add(c)
            crow = [
                x
                for x in routing.get(c, [])
                if c in inc.members[int(x.sensor_id)].incident_channel_ids
            ]
            if not crow:
                continue
            members = sorted({int(x.sensor_id) for x in crow})
            seq = int(inc.messages_sent) + 1
            await self.set_inc(
                inc, messages_sent=seq, reminders_sent=int(inc.reminders_sent) + 1, kind=kind
            )
            for x in crow:
                await self.set_row(
                    x,
                    next_reminder_at=self.now + timedelta(seconds=int(x.repeat_every_s or 0))
                    if x.repeat_every_s
                    else x.next_reminder_at,
                    reminders_sent=int(x.reminders_sent or 0) + 1,
                )
            self.sends.append(
                IncSend(
                    int(inc.id),
                    int(inc.device_id),
                    "incident_reminder",
                    seq,
                    {
                        c: self.payload(
                            inc,
                            "incident_reminder",
                            [inc.members[s] for s in members],
                            crow,
                            kind=kind,
                        )
                    },
                    {c: [key_of(x) for x in crow]},
                    {c: members},
                    count=len(members),
                    label="REMINDER " + KIND_LABELS[kind],
                )
            )
        return [c for c in rule_chans if c not in inc_chans]

    # ---------------------------------------------------------------- G5
    def recovery_channels(self, r: Any) -> list[int] | None:
        """A due recovery row of a member: its individual recovery goes only to the channels
        that are not incident channels of the member (None = today's: every notified one)."""
        iid = int(getattr(r, "incident_id", 0) or 0)
        inc = self.incidents.get(iid)
        if inc is None:
            closed = self._closed_member_channels.get((iid, int(r.sensor_id)))
            if closed is None:
                return None
            return [int(c) for c in (r.notified_channel_ids or []) if int(c) not in closed]
        m = inc.members.get(int(r.sensor_id))
        if m is None:
            return None
        return [
            int(c) for c in (r.notified_channel_ids or []) if int(c) not in m.incident_channel_ids
        ]

    def due_recoveries(self) -> list[Incident]:
        return sorted(
            (
                i
                for i in self.incidents.values()
                if i.state in NOTIFIED
                and i.recovery_check_at is not None
                and i.recovery_check_at <= self.now
                and not self.in_flight(i)
            ),
            key=lambda i: int(i.id),
        )

    async def _recovered_event(self, sid: int) -> int | None:
        return (
            await self.session.execute(
                text(
                    "SELECT id FROM events WHERE kind = 'status_change' AND sensor_id = :s "
                    "AND new_status = 'up' ORDER BY time DESC, id DESC LIMIT 1"
                ),
                {"s": sid},
            )
        ).scalar()

    async def evaluate_recovery(self, inc: Incident) -> None:
        did = int(inc.device_id)
        states: dict[int, tuple[str, datetime | None]] = {}
        effective: dict[int, datetime | None] = {}
        for sid, m in inc.members.items():
            if not m.listed:
                continue
            st, at, eff = member_state(
                m, self.sensors.get(sid), self._member_rows(inc, sid), self.now
            )
            states[sid] = (st, at)
            effective[sid] = eff
            if st == "recovered" and m.handed_over_to is None and m.recovered_at != at:
                m.recovered_at = at
                m.recovery_event_id = await self._recovered_event(sid)
                await self.save_member(m)
        still = [s for s, (st, _) in states.items() if st in ("failing", "suspended", "recovering")]
        recovered = [s for s, (st, _) in states.items() if st == "recovered"]
        if not still:  # 1. final
            if not recovered:
                await self._close(inc, "released", "no_members")
                return
            seq = int(inc.messages_sent) + 1
            sends = self._recovery_sends(inc, "incident_recovery", recovered, [], seq)
            cols: dict[str, Any] = {
                "state": "recovered",
                "close_reason": "recovered",
                "accepting": False,
                "closed_at": self.now,
                "recovery_check_at": None,
                "update_due_at": None,
                "decide_at": None,
            }
            if sends is not None:
                cols.update(
                    messages_sent=seq, sending_since=self.now, sending_stage="incident_recovery"
                )
            await self.set_inc(inc, **cols)
            if sends is not None:
                self.sends.append(sends)
            return
        recovering = [s for s, (st, _) in states.items() if st == "recovering"]
        if inc.partial_sent_at is None and recovered and recovering:
            # 2a. a member is up but still inside its recovery delay: it is not known yet
            # whether it recovers (final message) or fails again; no partial decision before
            await self.set_inc(inc, recovery_check_at=self._next_recovering(states))
            return
        if inc.partial_sent_at is None and recovered:  # 2. partial recovery
            reach = grouping.reachability_sensor(self.device_sensors(did))
            trig_a = (
                inc.kind == "probably_down" and reach is not None and reach.get("status") == "up"
            )
            trig_b = len(still) < int(inc.min_sensors)
            if trig_a or trig_b:
                since = inc.partial_since or self.now
                if inc.partial_since is None:
                    await self.set_inc(inc, partial_since=since)
                # the settle window counts from the moment a recovery became due (up time +
                # its recovery delay), not from the up time
                latest = max(
                    (effective[s] for s in recovered if effective.get(s) is not None),
                    default=since,
                )
                due = partial_due(latest, since, int(inc.window_s))
                if self.now >= due:
                    seq = int(inc.messages_sent) + 1
                    sends = self._recovery_sends(
                        inc, "incident_partial_recovery", recovered, still, seq, reachable=trig_a
                    )
                    cols = {
                        "state": "partially_recovered",
                        "accepting": False,
                        "partial_sent_at": self.now,
                        "update_due_at": None,
                        "recovery_check_at": self._next_recovering(states),
                    }
                    if sends is not None:
                        cols.update(
                            messages_sent=seq,
                            sending_since=self.now,
                            sending_stage="incident_partial_recovery",
                        )
                    await self.set_inc(inc, **cols)
                    if sends is not None:
                        self.sends.append(sends)
                    return
                nxt = self._next_recovering(states)
                await self.set_inc(inc, recovery_check_at=min(due, nxt) if nxt else due)
                return
        await self.set_inc(inc, recovery_check_at=self._next_recovering(states))

    @staticmethod
    def _next_recovering(states: dict[int, tuple[str, datetime | None]]) -> datetime | None:
        ends = [at for st, at in states.values() if st == "recovering" and at is not None]
        return min(ends) if ends else None

    def _recovery_sends(
        self,
        inc: Incident,
        stage: str,
        recovered: list[int],
        still: list[int],
        seq: int,
        reachable: bool = False,
    ) -> IncSend | None:
        listed = [*recovered, *still]
        chans = sorted(
            {
                int(c)
                for s in listed
                for c in inc.members[s].recovery_channel_ids
                if int(c) in self.channels
            }
        )
        if not chans:
            return None
        payloads: dict[int, dict[str, Any]] = {}
        routed: dict[int, list[int]] = {}
        state_after = "recovered" if stage == "incident_recovery" else "partially_recovered"
        for c in chans:
            mems = [s for s in listed if c in inc.members[s].recovery_channel_ids]
            routed[c] = mems
            rows = [r for s in mems for r in self._member_rows(inc, s)]
            p = self.payload(
                inc,
                stage,
                [inc.members[s] for s in mems],
                rows,
                kind=inc.kind,
                state_after=state_after,
            )
            p["incident"]["reachable_again"] = bool(reachable)
            payloads[c] = p
        n_failing = len(still)
        label = STAGE_LABELS[stage]
        return IncSend(
            int(inc.id),
            int(inc.device_id),
            stage,
            seq,
            payloads,
            routed_members=routed,
            count=n_failing if stage == "incident_partial_recovery" else len(listed),
            label=label,
        )

    # ---------------------------------------------------------------- G6
    def due_updates(self) -> list[Incident]:
        return sorted(
            (
                i
                for i in self.incidents.values()
                if i.update_due_at is not None
                and i.update_due_at <= self.now
                and not self.in_flight(i)
            ),
            key=lambda i: int(i.id),
        )

    async def evaluate_update(self, inc: Incident) -> None:
        did = int(inc.device_id)
        await self.set_inc(inc, update_due_at=None)
        if (
            inc.state != "notified"
            or inc.update_sent_at is not None
            or inc.kind != "multiple_problems"
            or inc.ack_at is not None
            or self.in_maint(did)
        ):
            return
        if grouping.kind(self.device_sensors(did)) != "probably_down":
            return
        pool = self._sendable_member_rows(inc) + [
            r
            for (_, sid), r in inc.rows.items()
            if int(getattr(r, "incident_id", 0) or 0) == inc.id
            and r.status in PROBLEM
            and active(r)
            and sid in inc.members
            and inc.members[sid].listed
        ]
        seq = int(inc.messages_sent) + 1
        payloads: dict[int, dict[str, Any]] = {}
        routed: dict[int, list[int]] = {}
        for c in sorted(int(x) for x in inc.notified_channel_ids):
            if c not in self.channels:
                continue
            mems = sorted(
                {
                    int(r.sensor_id)
                    for r in pool
                    if c in inc.members[int(r.sensor_id)].incident_channel_ids
                }
            )
            if not mems:
                continue
            rows = [r for r in pool if int(r.sensor_id) in mems]
            routed[c] = mems
            payloads[c] = self.payload(
                inc,
                "incident_update",
                [inc.members[s] for s in mems],
                rows,
                kind="probably_down",
                previous_kind="multiple_problems",
            )
        if not payloads:
            return
        await self.set_inc(
            inc,
            update_sent_at=self.now,
            kind="probably_down",
            messages_sent=seq,
            sending_since=self.now,
            sending_stage="incident_update",
        )
        self.sends.append(
            IncSend(
                int(inc.id),
                did,
                "incident_update",
                seq,
                payloads,
                routed_members=routed,
                count=len({s for v in routed.values() for s in v}),
                label="UPDATE DEVICE PROBABLY DOWN",
            )
        )


# ------------------------------------------------------------------ payload (pure)
def build_payload(
    *,
    inc: Any,
    stage: str,
    listed: list[Member],
    sensors: dict[int, dict[str, Any]],
    device: dict[str, Any],
    group: dict[str, Any],
    rules: list[tuple[int, str]],
    public_base_url: str | None,
    now: datetime,
    kind: str | None,
    previous_kind: str | None,
    already: set[int],
    state_after: str,
    sev_on: bool,
    after_maintenance: bool,
    after_flapping: bool,
) -> dict[str, Any]:
    """The `device.incident` webhook payload of api.md § [grouping] Notification payload (also
    the input of the email / Telegram / Teams templates)."""
    from netmon.services.severity import RANK

    listed = sorted(listed, key=lambda m: (m.problem_since, m.sensor_id))
    items: list[dict[str, Any]] = []
    for m in listed:
        s = sensors.get(m.sensor_id)
        cur = s.get("status") if s else None
        item: dict[str, Any] = {
            "id": m.sensor_id,
            "name": (s or {}).get("name") or m.sensor_name,
            "type": m.sensor_type,
            "status": cur,
            "problem_status": m.status,
            "message": ((s or {}).get("status_message") or "") if cur in PROBLEM else "",
            "problem_since": iso(m.problem_since),
            "event_id": m.event_id,
            "recovered_at": iso(m.recovered_at),
            "already_notified": m.sensor_id in already,
            "acknowledged": bool(s and s.get("ack_at") is not None),
        }
        if sev_on:
            item["severity"] = (s or {}).get("severity") if cur in PROBLEM else None
        items.append(item)
    if stage in ("incident_partial_recovery", "incident_recovery"):
        # one snapshot for counts, message and texts: a listed member is recovered exactly
        # when the evaluation set its `recovered_at` (still failing / suspended: null)
        failing = [i for i in items if i["recovered_at"] is None]
    else:
        failing = [i for i in items if i["status"] in PROBLEM]
    recovered = [i for i in items if i not in failing]
    listed_ids = {m.sensor_id for m in listed}
    counted = grouping.counted_sensors(list(sensors.values()))
    other = [
        {"id": int(s["id"]), "name": s["name"], "type": s["type"], "status": s["status"]}
        for s in sorted(sensors.values(), key=lambda s: int(s["id"]))
        if s.get("status") in ("down", "warning", "unreachable") and int(s["id"]) not in listed_ids
    ][:OTHER_CAP]
    n = len(items)
    plural = "1 sensor" if n == 1 else f"{n} sensors"
    if stage == "incident_recovery":
        new_status: str | None = "up"
        message = f"Device recovered: {plural}"
    elif stage == "incident_partial_recovery":
        new_status = worst([i["status"] for i in failing]) or worst(
            [i["problem_status"] for i in failing]
        )
        message = f"Partially recovered: {len(failing)} of {plural} still failing"
    else:
        new_status = worst([i["status"] for i in failing]) or worst(
            [i["problem_status"] for i in items]
        )
        head = KIND_TEXT.get(kind or "multiple_problems", "Multiple problems")
        if stage == "incident_update":
            message = (
                f"Update: device probably down, it no longer answers at all: {plural} in a problem"
            )
        else:
            message = f"{head}: {plural} in a problem"
    url = None
    if public_base_url:
        url = f"{str(public_base_url).rstrip('/')}/devices/{device['id']}?incident={inc.id}"
    out: dict[str, Any] = {
        "event": "device.incident",
        "stage": stage,
        "after_maintenance": bool(after_maintenance),
        "after_flapping": bool(after_flapping),
        "problem_since": iso(inc.problem_since),
        "event_id": None,
        "time": iso(now),
        "old_status": None,
        "new_status": new_status,
        "message": message,
        "sensor": None,
        "device": device,
        "group": group,
        "rule": None,
        "url": url,
        "ack_url": None,
        "incident": {
            "id": int(inc.id),
            "kind": kind,
            "previous_kind": previous_kind,
            "state": state_after,
            "opened_at": iso(inc.opened_at),
            "notified_at": iso(inc.notified_at or now),
            "sensor_count": n,
            "failing_count": len(failing),
            "recovered_count": len(recovered),
            "device_sensor_count": len(counted),
            "device_problem_count": sum(1 for s in counted if s.get("status") in PROBLEM),
            "sensors": items[:LIST_CAP],
            "sensors_truncated": max(0, n - LIST_CAP),
            "other_problems": other,
            "rules": [{"id": rid, "name": name} for rid, name in rules],
        },
    }
    if sev_on:
        levels = [i.get("severity") for i in failing if i.get("severity")]
        out["severity"] = max(levels, key=lambda v: RANK.get(v, 0)) if levels else None
    return out


# ------------------------------------------------------------------ results
async def apply_incident_results(
    session: Any,
    s: IncSend,
    now: datetime,
    channels: dict[int, dict[str, Any]],
    *,
    alive: set[int] | None = None,
    alive_sensors: set[int] | None = None,
) -> list[Any]:
    """After sending (under the lock): rows, members and the incident record the successful
    channels; the in-flight markers are cleared. Returns the events written.

    `alive`: the devices the caller locked first (root first, services.sensors.
    lock_device_roots); None = not checked. A device deleted meanwhile gets no event (its
    incident, rows and members went with it). [1.9] `alive_sensors`: the same for the
    sensors (services.sensors.lock_sensor_keys): a deleted sensor gets no `alert_grouped`."""
    if alive is not None and int(s.device_id) not in alive:
        return []
    from netmon.services import events as events_svc

    ok = sorted(set(s.ok))
    out: list[Any] = []
    if s.stage in ("incident_problem", "incident_summary"):
        for c in ok:
            for rid, sid in s.routed_rows.get(c, []):
                await session.execute(
                    text(
                        """
                        UPDATE alert_state st SET
                            next_reminder_at = CASE
                                WHEN st.primary_sent_at IS NULL AND r.repeat_every_s IS NOT NULL
                                THEN CAST(:now AS timestamptz)
                                     + make_interval(secs => r.repeat_every_s)
                                ELSE st.next_reminder_at END,
                            primary_sent_at = COALESCE(st.primary_sent_at, :now),
                            notified_channel_ids = ARRAY(SELECT DISTINCT x FROM
                                unnest(st.notified_channel_ids || CAST(:c AS integer[])) x
                                ORDER BY x),
                            updated_at = now()
                        FROM alert_rules r
                        WHERE r.id = st.rule_id AND st.rule_id = :r AND st.sensor_id = :s
                          AND st.status IN ('down','warning')
                        """
                    ),
                    {"now": now, "c": [c], "r": rid, "s": sid},
                )
            for sid in s.routed_members.get(c, []):
                rec = [c] if sid in s.recovery_members.get(c, []) else []
                await session.execute(
                    text(
                        """
                        UPDATE device_incident_members SET
                            incident_channel_ids = ARRAY(SELECT DISTINCT x FROM
                                unnest(incident_channel_ids || CAST(:c AS integer[])) x
                                ORDER BY x),
                            recovery_channel_ids = ARRAY(SELECT DISTINCT x FROM
                                unnest(recovery_channel_ids || CAST(:rc AS integer[])) x
                                ORDER BY x)
                        WHERE incident_id = :i AND sensor_id = :s
                        """
                    ),
                    {"c": [c], "rc": rec, "i": s.incident_id, "s": sid},
                )
        if ok:
            await session.execute(
                text(
                    "UPDATE device_incidents SET notified_channel_ids = ARRAY(SELECT DISTINCT x "
                    "FROM unnest(notified_channel_ids || CAST(:c AS integer[])) x ORDER BY x) "
                    "WHERE id = :i"
                ),
                {"c": ok, "i": s.incident_id},
            )
        for sid in s.held_members:
            meta = s.sensor_meta.get(sid)
            if meta is None or (alive_sensors is not None and int(sid) not in alive_sensors):
                continue
            out.append(
                await events_svc.add_event(
                    session,
                    "alert_grouped",
                    GroupCtx._grouped_msg(
                        SimpleNamespace(id=s.incident_id), s.rule_names.get(sid, [])
                    )[:1000],
                    time=now,
                    sensor_id=meta["sensor_id"],
                    device_id=meta["device_id"],
                    group_id=meta["group_id"],
                    sensor_name=meta["sensor_name"],
                    device_name=meta["device_name"],
                    old_status=None,
                    new_status=meta["new_status"],
                    severity=meta["severity"],
                    incident_id=s.incident_id,
                    cause_event_id=meta["cause_event_id"],
                )
            )
    elif s.stage == "incident_escalation" and ok:
        await session.execute(
            text(
                "UPDATE device_incidents SET escalated_channel_ids = ARRAY(SELECT DISTINCT x "
                "FROM unnest(escalated_channel_ids || CAST(:c AS integer[])) x ORDER BY x) "
                "WHERE id = :i"
            ),
            {"c": ok, "i": s.incident_id},
        )
        for c in ok:
            for rid, sid in s.routed_rows.get(c, []):
                await session.execute(
                    text(
                        "UPDATE alert_state SET notified_channel_ids = ARRAY(SELECT DISTINCT x "
                        "FROM unnest(notified_channel_ids || CAST(:c AS integer[])) x "
                        "ORDER BY x) WHERE rule_id = :r AND sensor_id = :s"
                    ),
                    {"c": [c], "r": rid, "s": sid},
                )
    inflight = set(s.rows_inflight) | {k for v in s.routed_rows.values() for k in v}
    for rid, sid in sorted(inflight):
        await session.execute(
            text(
                "UPDATE alert_state SET sending_since = NULL WHERE rule_id = :r AND sensor_id = :s"
            ),
            {"r": rid, "s": sid},
        )
    await session.execute(
        text(
            "UPDATE device_incidents SET sending_since = NULL, sending_stage = NULL, "
            "updated_at = now() WHERE id = :i"
        ),
        {"i": s.incident_id},
    )
    if ok:
        dev = (
            await session.execute(
                text("SELECT d.id, d.name, d.group_id FROM devices d WHERE d.id = :d"),
                {"d": s.device_id},
            )
        ).first()
        names = ", ".join(channels[c]["name"] for c in ok if c in channels)
        any_payload = next(iter(s.payloads.values()))
        n = s.count
        what = "1 sensor" if n == 1 else f"{n} sensors"
        if s.stage == "incident_partial_recovery":  # the payload's own counts (one snapshot)
            total = int(any_payload["incident"]["sensor_count"])
            f = int(any_payload["incident"]["failing_count"])
            what = f"{f} of {total} sensors still failing"
        out.append(
            await events_svc.add_event(
                session,
                "notification_sent",
                f"Sent {s.label} (incident #{s.incident_id}, {what}) to {names}"[:1000],
                time=now,
                device_id=s.device_id,
                group_id=dev.group_id if dev else None,
                device_name=dev.name if dev else None,
                new_status=any_payload.get("new_status"),
                severity=any_payload.get("severity"),
                incident_id=s.incident_id,
            )
        )
    return out
