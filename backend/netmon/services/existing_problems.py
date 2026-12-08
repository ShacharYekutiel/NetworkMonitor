"""[existing] Existing problems when an alert rule is created or enabled (release 1.8.0).

docs/alert-existing-problems.md (decisions D1-D10), api.md / data-model.md "[existing]".

- `candidates`: the sensors a rule covers now, exactly as `apply_event` matches a status change to
  their current status (D1), split into existing problems and those the engine already handles
  through a live `alert_state` row (D2).
- `preview`: counts, devices (paginated) and the message estimates of both options (D6).
- `run_summary` (option b): one summary per enabled rule channel, no per-sensor state (D4).
- `run_notify` (option c): under the engine lock, writes the `alert_state` rows a rule that existed
  all along would have, due now; the engine sends them in its next pass (D5, D8).
Both actions are idempotent by `request_id` (table `alert_rule_existing_actions`, D7)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

from sqlalchemy import text

from netmon.alerts import engine as engine_mod
from netmon.alerts import holds
from netmon.api.errors import ApiError, not_found
from netmon.services import alert_grouping as grouping
from netmon.services import audit as audit_svc
from netmon.services import events as events_svc
from netmon.services import notification_log as nlog_svc
from netmon.services import rule_scope, secretbox
from netmon.services import settings as settings_svc
from netmon.services.serialize import iso

if TYPE_CHECKING:
    from netmon.runtime import Runtime

log = logging.getLogger("netmon.alerts.existing")

PROBLEM = ("down", "warning")
FLOOD_THRESHOLD = 20  # messages per channel (D6)
SUMMARY_DEVICES = 20  # devices listed in a summary (D9)
# [ops] the rows option (c) writes at most (D9) is the setting existing_problems_notify_max
# (was MAX_NOTIFY = 10000; 0 = no limit)
STALE_S = 600  # a running summary / an in-flight row older than this no longer counts
MAX_PARALLEL_SENDS = 8

# D2: a row the engine already handles (problem status and notified / due / held / suppressed /
# in flight). `{a}` = the alert_state alias; `:stale` = now - STALE_S.
LIVE_SQL = (
    "({a}.status IN ('down','warning') AND (cardinality({a}.notified_channel_ids) > 0 "
    "OR {a}.primary_sent_at IS NOT NULL OR {a}.due_at IS NOT NULL OR {a}.incident_hold "
    "OR {a}.maintenance_suppressed OR {a}.flap_suppressed "
    "OR ({a}.sending_since IS NOT NULL AND {a}.sending_since > :stale)))"
)


@dataclass
class Spec:
    """The rule fields that decide matching and the estimates (a stored rule or a draft)."""

    id: int | None
    name: str
    on_statuses: list[str]
    scope: rule_scope.Scope = field(default_factory=rule_scope.Scope)  # [scope]
    severities: list[str] = field(default_factory=list)
    channel_ids: list[int] = field(default_factory=list)
    escalation_after_s: int | None = None
    escalation_channel_ids: list[int] = field(default_factory=list)
    repeat_every_s: int | None = None
    grouping_mode: str | None = None
    enabled: bool = True

    @property
    def problem_statuses(self) -> list[str]:
        return [s for s in PROBLEM if s in self.on_statuses]

    @property
    def escalates(self) -> bool:
        return bool(self.escalation_after_s) and bool(self.escalation_channel_ids)


async def spec_of_rule(session: Any, rule_id: int, *, lock: bool = False) -> Spec | None:
    r = (
        await session.execute(
            text(
                "SELECT id, name, on_statuses, severities, escalation_after_s, "
                "escalation_channel_ids, repeat_every_s, grouping_mode, enabled, "
                "COALESCE((SELECT array_agg(rc.channel_id ORDER BY rc.channel_id) "
                "FROM alert_rule_channels rc WHERE rc.rule_id = r.id), '{}') AS channel_ids "
                "FROM alert_rules r WHERE id = :r" + (" FOR UPDATE" if lock else "")
            ),
            {"r": rule_id},
        )
    ).first()
    if r is None:
        return None
    scope = (await rule_scope.load(session, [int(r.id)])).get(int(r.id)) or rule_scope.Scope()
    return Spec(
        id=int(r.id),
        name=str(r.name),
        scope=scope,
        on_statuses=list(r.on_statuses or []),
        severities=list(r.severities or []),
        channel_ids=[int(c) for c in r.channel_ids or []],
        escalation_after_s=r.escalation_after_s,
        escalation_channel_ids=[int(c) for c in r.escalation_channel_ids or []],
        repeat_every_s=r.repeat_every_s,
        grouping_mode=r.grouping_mode,
        enabled=bool(r.enabled),
    )


# ---------------------------------------------------------------- matching (D1, D2)
@dataclass
class Found:
    existing: list[SimpleNamespace]
    already_handled: int


async def candidates(
    session: Any, rt: Any, spec: Spec, now: datetime, *, include_live: bool = False
) -> Found:
    """`include_live`: every sensor covered now (the `alert_rule_id` sensor filter)."""
    from netmon.services import severity as severity_svc

    sts = spec.problem_statuses
    if not sts:
        return Found([], 0)
    sev_on = severity_svc.enabled(rt)
    # [scope] the rule's scope (stored or draft), set-based
    cte, in_scope, scope_params = rule_scope.sensor_filter(spec.scope)
    rows = (
        await session.execute(
            text(
                cte
                + f"""
                SELECT se.id, se.name, se.type, se.status, se.status_message, se.ack_at,
                       se.severity, se.last_status_change_at, se.device_id,
                       d.name AS dname, d.host AS dhost, g.id AS gid, g.name AS gname,
                       {LIVE_SQL.format(a="st")} AS live
                FROM sensors se
                JOIN devices d ON d.id = se.device_id
                JOIN groups g ON g.id = d.group_id
                LEFT JOIN alert_state st ON st.rule_id = CAST(:rid AS integer)
                     AND st.sensor_id = se.id
                WHERE se.status = ANY(CAST(:sts AS text[]))
                  AND {in_scope}
                  AND (NOT CAST(:sevon AS boolean)
                       OR cardinality(CAST(:sevs AS text[])) = 0
                       OR se.severity IS NULL OR se.severity = ANY(CAST(:sevs AS text[])))
                ORDER BY se.device_id, se.id
                """  # noqa: S608 - fixed SQL
            ),
            {
                "rid": spec.id,
                "sts": sts,
                **scope_params,
                "sevon": sev_on,
                "sevs": list(spec.severities or []),
                "stale": now - timedelta(seconds=STALE_S),
            },
        )
    ).all()
    existing = [SimpleNamespace(**dict(r._mapping)) for r in rows if include_live or not r.live]
    return Found(existing, sum(1 for r in rows if r.live))


# ---------------------------------------------------------------- estimates (D6)
@dataclass
class Holds:
    acknowledged: set[int]
    in_maintenance: set[int]
    flapping: set[int]

    def deferred_or_never(self, sid: int) -> bool:
        return sid in self.acknowledged or sid in self.in_maintenance or sid in self.flapping


def holds_of(rt: Any, existing: list[SimpleNamespace]) -> Holds:
    maint = getattr(rt, "maintenance", None)
    flapping = getattr(rt, "flapping", None)
    flap_ids = set(flapping.suppressed_sensors) if flapping is not None else set()
    acked = {int(s.id) for s in existing if s.ack_at is not None}
    in_m = {
        int(s.id)
        for s in existing
        if int(s.id) not in acked and maint is not None and maint.in_maintenance(s.device_id)
    }
    flap = {int(s.id) for s in existing if int(s.id) in flap_ids} - acked - in_m
    return Holds(acked, in_m, flap)


def _chan(c: Any) -> dict[str, Any]:
    return {
        "channel_id": int(c.id),
        "name": str(c.name),
        "type": str(c.type),
        "messages": 0,
        "incident_messages": 0,
        "individual_messages": 0,
        "silent_joins": 0,
        "already_notified": 0,
    }


async def _channels(session: Any, ids: list[int]) -> list[Any]:
    if not ids:
        return []
    return list(
        (
            await session.execute(
                text(
                    "SELECT id, name, type FROM notification_channels "
                    "WHERE id = ANY(:ids) AND enabled ORDER BY id"
                ),
                {"ids": sorted(set(ids))},
            )
        ).all()
    )


async def estimate(
    session: Any, rt: Any, spec: Spec, existing: list[SimpleNamespace], hl: Holds, now: datetime
) -> dict[str, Any]:
    """Option (c) per channel with the engine's own inputs: a device grouped (≥ N sendable
    sensors, grouping effective) = 1 incident message (IMMEDIATE: + the first alert), a device
    with a notified accepting incident covering the channel = silent joins, else 1 per sensor."""
    cfg = await settings_svc.get_all(session)
    by_dev: dict[int, list[int]] = {}
    for s in existing:
        if not hl.deferred_or_never(int(s.id)):
            by_dev.setdefault(int(s.device_id), []).append(int(s.id))
    eff = await grouping.effective(session, set(by_dev), grouping.glob_of(cfg))
    mode = str(spec.grouping_mode or cfg.get("alert_grouping_mode") or "wait")
    incs: dict[int, Any] = {}
    collecting: dict[int, int] = {}
    if by_dev:
        for i in await session.execute(
            text(
                "SELECT id, device_id, state, opened_at, join_max_age_s, notified_channel_ids "
                "FROM device_incidents WHERE device_id = ANY(:d) AND accepting "
                "AND state IN ('open','growing','notified')"
            ),
            {"d": sorted(by_dev)},
        ):
            incs[int(i.device_id)] = i
        coll = [int(i.id) for i in incs.values() if i.state in ("open", "growing")]
        if coll:
            for c in await session.execute(
                text(
                    "SELECT incident_id, count(DISTINCT sensor_id) AS n FROM alert_state "
                    "WHERE incident_id = ANY(:i) AND status IN ('down','warning') "
                    "GROUP BY incident_id"
                ),
                {"i": coll},
            ):
                collecting[int(c.incident_id)] = int(c.n)

    # the engine sends a sensor's problem once per channel: a channel another rule already told
    # about the sensor's current problem (same status_change event) gets nothing. The same
    # persisted state the engine decides from (engine.told_channels), so the estimate is right
    # after a restart too
    told: dict[int, set[int]] = {}
    all_sids = sorted(s for sids in by_dev.values() for s in sids)
    if all_sids:
        cur = await _current(session, all_sids, spec.problem_statuses)
        pairs = {(sid, int(ev)) for sid, (ev, _) in cur.items() if ev is not None}
        for (sid, _), per_rule in (await engine_mod.told_channels(session, pairs)).items():
            for rid, chans in per_rule.items():
                if rid != spec.id:
                    told.setdefault(sid, set()).update(chans)

    def untold(sids: list[int], cid: int) -> int:
        return sum(1 for s in sids if cid not in told.get(s, set()))

    plan: dict[int, str] = {}  # device -> "join" | "grouped" | "individual"
    for did, sids in by_dev.items():
        e = eff.get(did)
        inc = incs.get(did)
        effective = e is not None and e.effective
        if inc is not None and inc.state == "notified" and effective:
            age = int(inc.join_max_age_s or 0)
            if age == 0 or now < inc.opened_at + timedelta(seconds=age):
                plan[did] = "join"
                continue
        extra = collecting.get(int(inc.id), 0) if inc is not None else 0
        if effective and e is not None and len(sids) + extra >= e.n:
            plan[did] = "grouped"
        else:
            plan[did] = "individual"

    def per_channel(chans: list[Any], *, escalation: bool) -> list[dict[str, Any]]:
        out = []
        for c in chans:
            x = _chan(c)
            cid = int(c.id)
            for did, sids in by_dev.items():
                k = len(sids) if escalation else untold(sids, cid)
                x["already_notified"] += len(sids) - k
                how = plan[did]
                if how == "join":
                    if escalation:  # the incident escalates once per channel (G3)
                        x["incident_messages"] += 1
                    elif cid in list(incs[did].notified_channel_ids or []):
                        x["silent_joins"] += len(sids)
                        x["already_notified"] -= len(sids) - k
                    else:
                        x["individual_messages"] += k
                elif how == "grouped":
                    x["already_notified"] -= len(sids) - k
                    x["incident_messages"] += 1
                    if mode == "immediate" and not escalation and k:
                        x["individual_messages"] += 1
                else:
                    x["individual_messages"] += k
            x["messages"] = x["incident_messages"] + x["individual_messages"]
            out.append(x)
        return out

    chans = per_channel(await _channels(session, spec.channel_ids), escalation=False)
    esc = None
    if spec.escalates:
        ech = per_channel(await _channels(session, spec.escalation_channel_ids), escalation=True)
        esc = {
            "after_s": int(spec.escalation_after_s or 0),
            "messages": sum(c["messages"] for c in ech),
            "channels": ech,
        }
    total = sum(c["messages"] for c in chans)
    mx = max((c["messages"] for c in chans), default=0)
    return {
        "messages": total,
        "max_per_channel": mx,
        "needs_flood_confirmation": mx > FLOOD_THRESHOLD,
        "channels": chans,
        "incidents": sum(1 for v in plan.values() if v == "grouped"),
        "individual_sensors": sum(len(by_dev[d]) for d, v in plan.items() if v == "individual"),
        "escalation": esc,
        "repeat_every_s": spec.repeat_every_s,
        "_grouped": {d for d, v in plan.items() if v == "grouped"},
    }


def devices_of(existing: list[SimpleNamespace]) -> list[dict[str, Any]]:
    """Per device: counts, sorted by problem count desc, name, id."""
    out: dict[int, dict[str, Any]] = {}
    for s in existing:
        d = out.setdefault(
            int(s.device_id),
            {
                "device_id": int(s.device_id),
                "device_name": str(s.dname),
                "host": str(s.dhost or ""),
                "group_id": int(s.gid),
                "group_name": str(s.gname),
                "sensor_count": 0,
                "down": 0,
                "warning": 0,
                "grouped": False,
            },
        )
        d["sensor_count"] += 1
        d[s.status] += 1
    return sorted(
        out.values(), key=lambda d: (-d["sensor_count"], d["device_name"].lower(), d["device_id"])
    )


async def preview(
    session: Any, rt: Any, spec: Spec, page_no: int = 1, page_size: int = 20
) -> dict[str, Any]:
    now = rt.clock.now()
    found = await candidates(session, rt, spec, now)
    ex = found.existing
    hl = holds_of(rt, ex)
    est = await estimate(session, rt, spec, ex, hl, now)
    grouped = est.pop("_grouped")
    devs = devices_of(ex)
    for d in devs:
        d["grouped"] = d["device_id"] in grouped
    page_size = max(1, min(100, int(page_size)))
    page_no = max(1, int(page_no))
    chans = await _channels(session, spec.channel_ids)
    summary_ch = []
    for c in chans:
        x = _chan(c)
        x["messages"] = 1
        summary_ch.append(x)
    last = None
    if spec.id is not None:
        last_row = (
            await session.execute(
                text(
                    "SELECT * FROM alert_rule_existing_actions WHERE rule_id = :r "
                    "ORDER BY created_at DESC, id DESC LIMIT 1"
                ),
                {"r": spec.id},
            )
        ).first()
        last = result_out(last_row) if last_row is not None else None
    return {
        "rule_id": spec.id,
        "sensor_count": len(ex),
        "device_count": len(devs),
        "by_status": {s: sum(1 for x in ex if x.status == s) for s in PROBLEM},
        "acknowledged": len(hl.acknowledged),
        "in_maintenance": len(hl.in_maintenance),
        "flapping": len(hl.flapping),
        "already_handled": found.already_handled,
        "devices": {
            "items": devs[(page_no - 1) * page_size : page_no * page_size],
            "total": len(devs),
            "page": page_no,
            "page_size": page_size,
        },
        "flood_threshold": FLOOD_THRESHOLD,
        "summary": {
            "messages": len(summary_ch),
            "channels": summary_ch,
            "listed_devices": min(len(devs), SUMMARY_DEVICES),
        },
        "notify": est,
        "last_action": last,
    }


# ---------------------------------------------------------------- results / records
def result_out(r: Any, *, replayed: bool = False) -> dict[str, Any]:
    res = r.result if isinstance(r.result, dict) else json.loads(r.result or "{}")
    return {
        "id": int(r.id),
        "request_id": str(r.request_id),
        "rule_id": r.rule_id,
        "rule_name": r.rule_name,
        "action": r.action,
        "state": r.state,
        "replayed": replayed,
        "created_at": iso(r.created_at),
        "finished_at": iso(r.finished_at),
        "actor": r.actor_name,
        "sensor_count": int(r.sensor_count),
        "device_count": int(r.device_count),
        "summary": res.get("summary"),
        "notify": res.get("notify"),
    }


def _empty_result(spec: Spec, request_id: str, action: str, actor: str) -> dict[str, Any]:
    return {
        "id": 0,
        "request_id": request_id,
        "rule_id": spec.id,
        "rule_name": spec.name,
        "action": action,
        "state": "done",
        "replayed": False,
        "created_at": None,
        "finished_at": None,
        "actor": actor,
        "sensor_count": 0,
        "device_count": 0,
        "summary": None,
        "notify": None,
    }


async def _begin(
    session: Any, rule_id: int, request_id: str, now: datetime
) -> tuple[Spec | None, dict[str, Any] | None]:
    """Lock the rule, then: a known request_id -> its stored result (replay) or 409; a running
    action of the rule -> 409; a missing / disabled rule -> 404 / 409."""
    spec = await spec_of_rule(session, rule_id, lock=True)
    prev = (
        await session.execute(
            text("SELECT * FROM alert_rule_existing_actions WHERE request_id = CAST(:q AS uuid)"),
            {"q": request_id},
        )
    ).first()
    if prev is not None:
        if prev.rule_id is not None and int(prev.rule_id) != rule_id:
            raise ApiError(409, "request_id_conflict", "This request id belongs to another rule")
        fresh = prev.created_at > now - timedelta(seconds=STALE_S)
        if prev.state == "running" and fresh:
            raise ApiError(409, "action_in_progress", "This action is still running")
        return spec, result_out(prev, replayed=True)
    if spec is None:
        raise not_found("Alert rule")
    if not spec.enabled:
        raise ApiError(409, "rule_disabled", "Enable the rule first")
    running = (
        await session.execute(
            text(
                "SELECT 1 FROM alert_rule_existing_actions WHERE rule_id = :r "
                "AND state = 'running' AND created_at > :fresh"
            ),
            {"r": rule_id, "fresh": now - timedelta(seconds=STALE_S)},
        )
    ).first()
    if running is not None:
        raise ApiError(409, "action_in_progress", "Another action of this rule is running")
    return spec, None


async def _record(
    session: Any,
    spec: Spec,
    request_id: str,
    action: str,
    state: str,
    user: Any,
    counts: tuple[int, int],
    result: dict[str, Any],
    now: datetime,
) -> int:
    row = (
        await session.execute(
            text(
                """
                INSERT INTO alert_rule_existing_actions (rule_id, rule_name, request_id, action,
                    state, actor_user_id, actor_name, sensor_count, device_count, result,
                    created_at, finished_at)
                VALUES (:r, :rn, CAST(:q AS uuid), :a, :st, :uid, :un, :sc, :dc,
                        CAST(:res AS jsonb), :now, :fin)
                ON CONFLICT (request_id) DO NOTHING RETURNING id
                """
            ),
            {
                "r": spec.id,
                "rn": spec.name[:128],
                "q": request_id,
                "a": action,
                "st": state,
                "uid": getattr(user, "id", None),
                "un": str(getattr(user, "username", "") or "system")[:64],
                "sc": counts[0],
                "dc": counts[1],
                "res": json.dumps(result),
                "now": now,
                "fin": now if state == "done" else None,
            },
        )
    ).first()
    if row is None:  # the same request committed meanwhile (cannot happen under the rule lock)
        raise ApiError(409, "action_in_progress", "This action is already being executed")
    return int(row.id)


def _actor(user: Any) -> str:
    return str(getattr(user, "username", "") or "system")


async def _audit(
    session: Any, ctx: Any, spec: Spec, action: str, request_id: str, extra: dict[str, Any]
) -> None:
    changes = {"action": [None, action], "request_id": [None, request_id]}
    changes.update({k: [None, v] for k, v in extra.items()})
    await audit_svc.record(
        session,
        ctx,
        "alert_rule.existing_problems",
        audit_svc.entity("alert_rule", spec.id, spec.name),
        changes,
    )


# ---------------------------------------------------------------- option (b): summary
def summary_payload(
    spec: Spec,
    existing: list[SimpleNamespace],
    hl: Holds,
    cfg: dict[str, Any],
    actor: str,
    now: datetime,
) -> dict[str, Any]:
    devs = devices_of(existing)
    listed = devs[:SUMMARY_DEVICES]
    down = sum(1 for s in existing if s.status == "down")
    warning = len(existing) - down
    base = cfg.get("public_base_url")
    url = None
    if isinstance(base, str) and base.strip() and spec.id is not None:
        url = f"{base.strip().rstrip('/')}/?rule={spec.id}#nm-problems"
    since = [s.last_status_change_at for s in existing if s.last_status_change_at is not None]
    n, m = len(existing), len(devs)
    return {
        "event": "rule.existing_problems",
        "stage": "existing_problems_summary",
        "after_maintenance": False,
        "after_flapping": False,
        "problem_since": iso(min(since)) if since else None,
        "event_id": None,
        "time": iso(now),
        "old_status": None,
        "new_status": "down" if down else "warning",
        "message": (
            f"{n} sensor{'s' if n != 1 else ''} on {m} device{'s' if m != 1 else ''} "
            f'{"are" if n != 1 else "is"} already in a problem state (rule "{spec.name}")'
        ),
        "sensor": None,
        "device": None,
        "group": None,
        "rule": {"id": spec.id, "name": spec.name},
        "url": url,
        "ack_url": None,
        "existing_problems": {
            "sensor_count": n,
            "device_count": m,
            "down": down,
            "warning": warning,
            "acknowledged": len(hl.acknowledged),
            "in_maintenance": len(hl.in_maintenance),
            "requested_by": actor,
            "devices": [
                {
                    "id": d["device_id"],
                    "name": d["device_name"],
                    "host": d["host"],
                    "group": {"id": d["group_id"], "name": d["group_name"]},
                    "sensor_count": d["sensor_count"],
                    "down": d["down"],
                    "warning": d["warning"],
                }
                for d in listed
            ],
            "devices_truncated": max(0, m - len(listed)),
        },
    }


async def run_summary(
    rt: Runtime, rule_id: int, request_id: str, user: Any, ctx: Any
) -> dict[str, Any]:
    from netmon.alerts import engine as engine_mod
    from netmon.alerts import templates

    now = rt.clock.now()
    actor = _actor(user)
    async with rt.sessionmaker() as session:
        spec, replay = await _begin(session, rule_id, request_id, now)
        if replay is not None:
            return replay
        assert spec is not None
        found = await candidates(session, rt, spec, now)
        ex = found.existing
        if not ex:
            return _empty_result(spec, request_id, "summary", actor)
        hl = holds_of(rt, ex)
        cfg = await settings_svc.get_all(session)
        all_chans = (
            await session.execute(
                text(
                    "SELECT id, name, type, config, enabled FROM notification_channels "
                    "WHERE id = ANY(:ids) ORDER BY id"
                ),
                {"ids": spec.channel_ids or [0]},
            )
        ).all()
        chans = [
            {
                "id": int(c.id),
                "name": c.name,
                "type": c.type,
                "config": secretbox.open_channel(c.type, c.id, c.config),
            }
            for c in all_chans
            if c.enabled
        ]
        # [notif-log] channels of the rule that are not sent to
        not_sent = {int(c.id): (c.name, c.type, "channel_disabled") for c in all_chans}
        for cid in spec.channel_ids or []:
            not_sent.setdefault(int(cid), (None, None, "channel_deleted"))
        payload = summary_payload(spec, ex, hl, cfg, actor, now)
        counts = (len(ex), payload["existing_problems"]["device_count"])
        action_id = await _record(
            session, spec, request_id, "summary", "running", user, counts, {}, now
        )
        await session.commit()

    sender = rt.alerts.sender if rt.alerts is not None else engine_mod.send_to_channel
    results: dict[int, str | None] = {}
    sem = asyncio.Semaphore(MAX_PARALLEL_SENDS)
    nbase: dict[str, Any] = {  # [notif-log]
        "stage": "existing_problems",
        "rule_id": spec.id,
        "rule_name": spec.name,
        **nlog_svc.payload_fields(payload),
    }
    ndetail = {"request_id": request_id, "sensor_count": counts[0], "device_count": counts[1]}
    entries = [
        nlog_svc.Entry(
            time=now,
            outcome="skipped",
            reason=reason,
            channel_id=cid,
            channel_name=name,
            channel_type=typ,
            detail=ndetail,
            **nbase,
        )
        for cid, (name, typ, reason) in sorted(not_sent.items())
        if cid not in {c["id"] for c in chans}
    ]

    async def one(ch: dict[str, Any]) -> None:
        async with sem:
            started = rt.clock.now()
            att = await nlog_svc.attempt(
                sender, ch, dict(payload), cfg["smtp"], cfg["default_language"]
            )
            fields = att.fields(nlog_svc.channel_secrets(ch["config"], cfg["smtp"]))
            entries.append(
                nlog_svc.Entry(
                    time=started,
                    **nlog_svc.channel_ref(ch),
                    **fields,
                    detail=ndetail,
                    **nbase,
                )
            )
            if att.ok:
                results[ch["id"]] = None
            else:  # recorded as a `notification` event
                exc = att.exc
                log.warning("Existing-problems summary via %s failed: %s", ch["name"], exc)
                results[ch["id"]] = str(exc) or exc.__class__.__name__

    token = templates.DISPLAY_TZ.set(str(cfg.get("timezone") or "UTC"))
    try:
        await asyncio.gather(*(one(c) for c in chans))
    finally:
        templates.DISPLAY_TZ.reset(token)

    out_ch = [
        {
            "channel_id": c["id"],
            "name": c["name"],
            "type": c["type"],
            "ok": results.get(c["id"]) is None,
        }
        for c in chans
    ]
    result = {"summary": {"channels": out_ch}, "notify": None}
    written = []
    async with rt.sessionmaker() as session:
        await session.execute(
            text(
                "UPDATE alert_rule_existing_actions SET state = 'done', finished_at = :now, "
                "result = CAST(:res AS jsonb) WHERE id = :i"
            ),
            {"now": rt.clock.now(), "res": json.dumps(result), "i": action_id},
        )
        ok_names = [c["name"] for c in out_ch if c["ok"]]
        if ok_names:
            written.append(
                await events_svc.add_event(
                    session,
                    "notification_sent",
                    (
                        f'Sent EXISTING PROBLEMS SUMMARY (rule "{spec.name}": '
                        f"{counts[0]} sensors on {counts[1]} devices) to "
                        f"{', '.join(ok_names)}; requested by {actor}"
                    )[:1000],
                    time=now,
                    new_status=payload["new_status"],
                )
            )
        for c in chans:
            err = results.get(c["id"])
            if err is not None:
                written.append(
                    await events_svc.add_event(
                        session,
                        "notification",
                        nlog_svc.failure_event_text(
                            c["name"], err, nlog_svc.channel_secrets(c["config"], cfg["smtp"])
                        ),
                        time=now,
                    )
                )
        try:  # [notif-log] in the same transaction as the events
            async with session.begin_nested():
                await nlog_svc.write(session, entries)
        except Exception:  # noqa: BLE001
            log.warning("Cannot write the notification log", exc_info=True)
            entries = []
        await _audit(
            session,
            ctx,
            spec,
            "summary",
            request_id,
            {"sensor_count": counts[0], "device_count": counts[1], "channels": ok_names},
        )
        await session.commit()
        row = (
            await session.execute(
                text("SELECT * FROM alert_rule_existing_actions WHERE id = :i"), {"i": action_id}
            )
        ).first()
    if written:
        events_svc.published(rt, written)
    nlog_svc.publish(rt, entries)
    return result_out(row)


# ---------------------------------------------------------------- option (c): notify as new
async def _current(
    session: Any, ids: list[int], sts: list[str]
) -> dict[int, tuple[int | None, datetime | None]]:
    """sensor -> (its current status_change event if it names the current status, the start
    of its current problem for the rule's statuses)."""
    out: dict[int, tuple[int | None, datetime | None]] = {}
    for r in await session.execute(
        text(
            """
            SELECT se.id, cur.id AS event_id, cur.new_status AS ev_status, se.status,
                   (SELECT min(e.time) FROM events e WHERE e.kind = 'status_change'
                      AND e.sensor_id = se.id AND e.new_status = ANY(CAST(:sts AS text[]))
                      AND e.time > COALESCE((
                          SELECT max(o.time) FROM events o WHERE o.kind = 'status_change'
                            AND o.sensor_id = se.id
                            AND NOT (o.new_status = ANY(CAST(:sts AS text[])))),
                        CAST('-infinity' AS timestamptz))) AS since
            FROM sensors se
            LEFT JOIN LATERAL (
                SELECT e.id, e.new_status FROM events e
                WHERE e.kind = 'status_change' AND e.sensor_id = se.id
                ORDER BY e.time DESC, e.id DESC LIMIT 1) cur ON true
            WHERE se.id = ANY(:ids)
            """
        ),
        {"ids": ids, "sts": sts},
    ):
        ev = int(r.event_id) if r.event_id is not None and r.ev_status == r.status else None
        out[int(r.id)] = (ev, r.since)
    return out


async def check_notify_max(session: Any, n: int) -> None:
    """[ops] `422 too_many_problems` above the setting `existing_problems_notify_max`."""
    limit = int(await settings_svc.get(session, "existing_problems_notify_max"))
    if limit > 0 and n > limit:
        raise ApiError(422, "too_many_problems", f"{n} existing problems (at most {limit})")


async def check_action(
    rt: Runtime,
    session: Any,
    rule_id: int,
    request_id: str,
    action: str,
    *,
    confirm_flood: bool,
    expected_messages: int | None,
) -> Spec:
    """[ops] The action's 4xx checks without doing anything (the `alert_rule.existing_problems`
    operation answers them before it exists): unknown / disabled rule, a request id of another
    rule or still running, another action of the rule running, too many problems, flood
    confirmation, preview changed. The action itself checks again under its locks."""
    now = rt.clock.now()
    spec = await spec_of_rule(session, rule_id)
    prev = (
        await session.execute(
            text("SELECT * FROM alert_rule_existing_actions WHERE request_id = CAST(:q AS uuid)"),
            {"q": request_id},
        )
    ).first()
    if prev is not None:
        if prev.rule_id is not None and int(prev.rule_id) != rule_id:
            raise ApiError(409, "request_id_conflict", "This request id belongs to another rule")
        if prev.state == "running" and prev.created_at > now - timedelta(seconds=STALE_S):
            raise ApiError(409, "action_in_progress", "This action is still running")
        if spec is None:
            raise not_found("Alert rule")
        return spec  # a replay: the action answers with the stored result
    if spec is None:
        raise not_found("Alert rule")
    if not spec.enabled:
        raise ApiError(409, "rule_disabled", "Enable the rule first")
    running = (
        await session.execute(
            text(
                "SELECT 1 FROM alert_rule_existing_actions WHERE rule_id = :r "
                "AND state = 'running' AND created_at > :fresh"
            ),
            {"r": rule_id, "fresh": now - timedelta(seconds=STALE_S)},
        )
    ).first()
    if running is not None:
        raise ApiError(409, "action_in_progress", "Another action of this rule is running")
    if action != "notify":
        return spec
    ex = (await candidates(session, rt, spec, now)).existing
    if not ex:
        return spec
    await check_notify_max(session, len(ex))
    est = await estimate(session, rt, spec, ex, holds_of(rt, ex), now)
    est.pop("_grouped", None)
    details = [{"messages": est["messages"], "max_per_channel": est["max_per_channel"]}]
    if est["needs_flood_confirmation"] and not confirm_flood:
        raise ApiError(
            409,
            "flood_confirmation_required",
            f"This sends up to {est['max_per_channel']} messages to one channel "
            f"(more than {FLOOD_THRESHOLD}); confirm explicitly",
            details,
        )
    if expected_messages is not None and est["messages"] > expected_messages:
        raise ApiError(
            409,
            "preview_changed",
            f"The action would now send {est['messages']} messages, more than confirmed",
            details,
        )
    return spec


async def run_notify(
    rt: Runtime,
    rule_id: int,
    request_id: str,
    user: Any,
    ctx: Any,
    *,
    confirm_flood: bool,
    expected_messages: int | None,
) -> dict[str, Any]:
    from netmon.services import dependencies
    from netmon.services.sensors import lock_device_roots, lock_sensor_keys

    actor = _actor(user)
    engine = rt.alerts
    lock = engine.exclusive() if engine is not None else contextlib.nullcontext()
    written = []
    log_: holds.HoldLog | None = None
    async with lock:  # D8: no status change / pass / acknowledge meanwhile
        now = rt.clock.now()
        async with rt.sessionmaker() as session:
            spec, replay = await _begin(session, rule_id, request_id, now)
            if replay is not None:
                return replay
            assert spec is not None
            # [1.9] lock order: the rule (above); then root first (services.sensors.
            # lock_device_roots): the candidates' groups and devices FOR KEY SHARE, their
            # sensors FOR KEY SHARE, and only then the rule's alert_state rows of those sensors
            # (ascending) and the upserts (ascending). The upserts and the held events take FOR
            # KEY SHARE on the sensors / devices through their foreign keys; with the rows
            # locked first, a concurrent `DELETE FROM devices` / `DELETE FROM sensors` (row ->
            # ON DELETE CASCADE -> alert_state) waited for a row this transaction held while
            # it waited for the delete: 40P01. The candidates are read without a lock first,
            # then again under the locks, kept to the sensors locked (a sensor that became a
            # problem in between gets its row from the engine's status change, queued behind
            # the engine lock this action holds).
            first = await candidates(session, rt, spec, now)
            if not first.existing:
                return _empty_result(spec, request_id, "notify", actor)
            await lock_device_roots(session, {int(s.device_id) for s in first.existing})
            locked = await lock_sensor_keys(session, [int(s.id) for s in first.existing])
            await session.execute(
                text(
                    "SELECT sensor_id FROM alert_state WHERE rule_id = :r "
                    "AND sensor_id = ANY(:s) ORDER BY sensor_id FOR UPDATE"
                ),
                {"r": rule_id, "s": sorted(locked)},
            )
            found = await candidates(session, rt, spec, now)
            ex = [s for s in found.existing if int(s.id) in locked]
            if not ex:
                return _empty_result(spec, request_id, "notify", actor)
            await check_notify_max(session, len(ex))
            hl = holds_of(rt, ex)
            est = await estimate(session, rt, spec, ex, hl, now)
            est.pop("_grouped")
            details = [{"messages": est["messages"], "max_per_channel": est["max_per_channel"]}]
            if est["needs_flood_confirmation"] and not confirm_flood:
                raise ApiError(
                    409,
                    "flood_confirmation_required",
                    f"This sends up to {est['max_per_channel']} messages to one channel "
                    f"(more than {FLOOD_THRESHOLD}); confirm explicitly",
                    details,
                )
            if expected_messages is not None and est["messages"] > expected_messages:
                raise ApiError(
                    409,
                    "preview_changed",
                    f"The action would now send {est['messages']} messages, more than confirmed",
                    details,
                )
            cfg = await settings_svc.get_all(session)
            log_ = holds.HoldLog(cfg, now)
            cur = await _current(session, sorted(int(s.id) for s in ex), spec.problem_statuses)
            # the dependency hold of a child's DOWN, counted from its own failure (D5); the
            # hold length is the parent's re-check interval (parent_hold(t) = t + hold)
            dep: dict[int, tuple[timedelta, str | None]] = {}
            for did in sorted({int(x.device_id) for x in ex if x.status == "down"}):
                until, parent = await dependencies.parent_hold(session, did, now)
                if until is not None:
                    dep[did] = (until - now, parent)
            esc_s = int(spec.escalation_after_s or 0) if spec.escalates else 0
            created = 0
            for s in sorted(ex, key=lambda x: int(x.id)):
                sid = int(s.id)
                ev_id, since = cur.get(sid, (None, None))
                since = since or s.last_status_change_at or now
                due, reason = now, None
                hold = dep.get(int(s.device_id)) if s.status == "down" else None
                if hold is not None and since + hold[0] > now:
                    due = since + hold[0]
                    if holds.ENABLED:
                        reason = "dependency"
                        log_.add(
                            sensor_id=sid,
                            device_id=int(s.device_id),
                            group_id=int(s.gid),
                            sensor_name=s.name,
                            device_name=s.dname,
                            status=s.status,
                            severity=s.severity,
                            reason="dependency",
                            until=due,
                            cause_event_id=ev_id,
                            rule=(int(rule_id), spec.name, 0),
                            parent_name=hold[1],
                        )
                res = await session.execute(
                    text(
                        f"""
                        INSERT INTO alert_state AS a (rule_id, sensor_id, status, event_id,
                            problem_since, due_at, escalation_due_at, severity,
                            hold_reason, hold_since, hold_until)
                        VALUES (:r, :s, :st, :e, :since, :due, :esc, :sev, :hr, :hs, :hu)
                        ON CONFLICT (rule_id, sensor_id) DO UPDATE SET
                            status = EXCLUDED.status, event_id = EXCLUDED.event_id,
                            severity = EXCLUDED.severity,
                            problem_since = EXCLUDED.problem_since, due_at = EXCLUDED.due_at,
                            primary_sent_at = NULL,
                            escalation_due_at = EXCLUDED.escalation_due_at,
                            escalated_at = NULL, next_reminder_at = NULL, reminders_sent = 0,
                            maintenance_suppressed = false, flap_suppressed = false,
                            incident_hold = false, hold_reason = EXCLUDED.hold_reason,
                            hold_since = EXCLUDED.hold_since, hold_until = EXCLUDED.hold_until,
                            updated_at = now()
                        WHERE NOT {LIVE_SQL.format(a="a")}
                        RETURNING a.sensor_id
                        """  # noqa: S608 - fixed SQL
                    ),
                    {
                        "r": rule_id,
                        "s": sid,
                        "st": s.status,
                        "e": ev_id,
                        "since": since,
                        "due": due,
                        "esc": now + timedelta(seconds=esc_s) if esc_s else None,
                        "sev": s.severity,
                        "hr": reason,
                        "hs": now if reason else None,
                        "hu": due if reason else None,
                        "stale": now - timedelta(seconds=STALE_S),
                    },
                )
                if res.first() is not None:
                    created += 1
            m = est["channels"]
            result = {
                "summary": None,
                "notify": {
                    "rows_created": created,
                    "messages": est["messages"],
                    "channels": m,
                    "acknowledged": len(hl.acknowledged),
                    "in_maintenance": len(hl.in_maintenance),
                    "flapping": len(hl.flapping),
                },
            }
            n_dev = len({int(s.device_id) for s in ex})
            action_id = await _record(
                session, spec, request_id, "notify", "done", user, (len(ex), n_dev), result, now
            )
            written.append(
                await events_svc.add_event(
                    session,
                    "system",
                    (
                        f'Existing problems of rule "{spec.name}" queued as new problems by '
                        f"{actor}: {len(ex)} sensors on {n_dev} devices"
                    )[:1000],
                    time=now,
                )
            )
            written += await log_.write(session)
            await _audit(
                session,
                ctx,
                spec,
                "notify",
                request_id,
                {
                    "sensor_count": len(ex),
                    "device_count": n_dev,
                    "channels": [c["name"] for c in m],
                    "messages": est["messages"],
                },
            )
            await session.commit()
            row = (
                await session.execute(
                    text("SELECT * FROM alert_rule_existing_actions WHERE id = :i"),
                    {"i": action_id},
                )
            ).first()
    if written:
        events_svc.published(rt, written)
    if log_ is not None and log_.changed:
        with contextlib.suppress(Exception):
            await holds.broadcast_pending(rt, log_.changed)
    if engine is not None:
        engine.notify()
    return result_out(row)
