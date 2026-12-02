"""[grouping] Pending notification visibility (release 1.8.0, data-model "[grouping] Pending
notification visibility").

Pure bookkeeping: the alert engine records on each `alert_state` row *why* its problem
notification is not sent yet (`hold_reason`, `hold_since`, `hold_until`) at the places where it
already decides that, and writes one `notification_held` event per sensor and hold start. Nothing
here changes `due_at`, `sending_*` or any send decision (tests compare send times with the
bookkeeping on and off: `ENABLED`).

- `HoldLog`: collects the hold starts of one engine step and writes the merged events.
- `pending_for`: the read model (`PendingNotification`) for a page of sensors, one query."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import text

from netmon.services.serialize import iso

REASONS = ("rule_delay", "dependency", "grouping_window", "maintenance", "flapping", "backup_run")
EXACT = ("rule_delay", "dependency", "grouping_window")

# Internal kill switch of the whole bookkeeping (columns, events, WS). Never turned off in
# production; the "send times are identical with and without it" test flips it.
ENABLED = True

CLEAR = {"hold_reason": None, "hold_since": None, "hold_until": None}


def clear() -> dict[str, Any]:
    return dict(CLEAR) if ENABLED else {}


def start(
    current: str | None, reason: str, now: datetime, until: datetime | None
) -> dict[str, Any]:
    """Column values for a row entering `reason` (hold_since kept when the reason stays)."""
    if not ENABLED:
        return {}
    out: dict[str, Any] = {"hold_reason": reason, "hold_until": until}
    if current != reason:
        out["hold_since"] = now
    return out


@dataclass
class _Item:
    sensor_id: int
    device_id: int | None
    group_id: int | None
    sensor_name: str | None
    device_name: str | None
    status: str | None
    severity: str | None
    reason: str
    until: datetime | None
    cause_event_id: int | None
    incident_id: int | None = None
    rules: list[tuple[int, str, int]] = field(default_factory=list)  # (id, name, delay_s)
    window_s: int | None = None
    parent_name: str | None = None
    maint_name: str | None = None


class HoldLog:
    """Hold starts of one engine step (one transaction). `changed`: sensors whose pending
    notification may have changed (WS `sensor.pending` after the commit)."""

    def __init__(self, cfg: dict[str, Any] | None, now: datetime | None = None) -> None:
        cfg = cfg or {}
        self.now = now
        self.events_on = ENABLED and bool(cfg.get("alert_hold_events_enabled", True))
        self.tz = str(cfg.get("timezone") or "UTC")
        self.items: dict[tuple[int, str], _Item] = {}
        self.changed: set[tuple[int, int | None]] = set()

    def touch(self, sensor_id: int, device_id: int | None) -> None:
        if ENABLED:
            self.changed.add((int(sensor_id), device_id))

    def add(
        self,
        *,
        sensor_id: int,
        device_id: int | None,
        group_id: int | None,
        sensor_name: str | None,
        device_name: str | None,
        status: str | None,
        severity: str | None,
        reason: str,
        until: datetime | None,
        cause_event_id: int | None,
        rule: tuple[int, str, int] | None = None,
        incident_id: int | None = None,
        window_s: int | None = None,
        parent_name: str | None = None,
        maint_name: str | None = None,
    ) -> None:
        """A row of the sensor entered `reason` in this step (several rules: merged)."""
        if not ENABLED:
            return
        self.touch(sensor_id, device_id)
        if not self.events_on:
            return
        key = (int(sensor_id), reason)
        it = self.items.get(key)
        if it is None:
            it = self.items[key] = _Item(
                int(sensor_id),
                device_id,
                group_id,
                sensor_name,
                device_name,
                status,
                severity,
                reason,
                until,
                cause_event_id,
                incident_id,
                window_s=window_s,
                parent_name=parent_name,
                maint_name=maint_name,
            )
        elif until is not None and (it.until is None or until < it.until):
            it.until = until
        if rule is not None and rule[0] not in {r[0] for r in it.rules}:
            it.rules.append(rule)

    async def write(self, session: Any) -> list[Any]:
        """Insert the merged `notification_held` events (same transaction as the hold)."""
        from netmon.services import events as events_svc

        out = []
        for it in self.items.values():
            noise = None
            if it.cause_event_id is not None:  # [if-noise] follow the cause row's visibility
                noise = (
                    await session.execute(
                        text("SELECT noise FROM events WHERE id = :e"), {"e": it.cause_event_id}
                    )
                ).scalar()
            out.append(
                await events_svc.add_event(
                    session,
                    "notification_held",
                    held_message(it, self.tz, self.now)[:1000],
                    # the hold's time (the alert engine's clock, as its other events), not the
                    # commit's wall time: with the test clock the line otherwise sorted before
                    # the status change it belongs to
                    time=self.now,
                    sensor_id=it.sensor_id,
                    device_id=it.device_id,
                    group_id=it.group_id,
                    sensor_name=it.sensor_name,
                    device_name=it.device_name,
                    old_status=None,
                    new_status=it.status,
                    severity=it.severity,
                    hold_reason=it.reason,
                    hold_until=it.until,
                    incident_id=it.incident_id,
                    cause_event_id=it.cause_event_id,
                    noise=noise,
                )
            )
        self.items.clear()
        return out


def _local(
    dt: datetime | None, tz: str, fmt: str = "%H:%M:%S", today: datetime | None = None
) -> str:
    if dt is None:
        return ""
    try:
        local = dt.astimezone(ZoneInfo(tz))
    except (KeyError, ValueError, OSError):
        local = dt
    if today is not None:
        try:
            ref = today.astimezone(ZoneInfo(tz))
        except (KeyError, ValueError, OSError):
            ref = today
        if ref.date() != local.date():
            return local.strftime(f"%Y-%m-%d {fmt}")
    return local.strftime(fmt)


def _rules(rules: list[tuple[int, str, int]]) -> str:
    if len(rules) == 1:
        return f'rule "{rules[0][1]}"'
    return "rules " + ", ".join(f'"{r[1]}"' for r in rules)


def held_message(it: Any, tz: str, now: datetime | None = None) -> str:
    """The English event message (data-model table of `notification_held` messages)."""
    if it.reason == "rule_delay":
        delay = max((r[2] for r in it.rules), default=0)
        return (
            f"Notification held: rule delay of {delay} s ({_rules(it.rules)}), "
            f"due {_local(it.until, tz)}"
        )
    if it.reason == "dependency":
        return (
            f'Notification held: waiting for parent device "{it.parent_name or "?"}" to be '
            f"re-checked, due {_local(it.until, tz)}"
        )
    if it.reason == "grouping_window":
        return (
            "Notification held: collecting other failing sensors of this device for "
            f"{int(it.window_s or 0)} s (device incident #{it.incident_id}), "
            f"due {_local(it.until, tz)}"
        )
    if it.reason == "maintenance":
        name = f' ("{it.maint_name}")' if it.maint_name else ""
        if it.until is None:
            return f"Notification held: device in maintenance{name}, until the window ends"
        return (
            f"Notification held: device in maintenance{name}, until "
            f"{_local(it.until, tz, '%H:%M', today=now or datetime.now(it.until.tzinfo))}"
        )
    return "Notification held: port is flapping; sent when it stops (2b-3 flap suppression)"


# ------------------------------------------------------------------ read model
def _flap_end(rt: Any, sensor_id: int) -> datetime | None:
    """Earliest end of a port flap suppression: the port's last transition + flap_quiet_min."""
    fl = getattr(rt, "flapping", None)
    if fl is None:
        return None
    for port, ids in getattr(fl, "suppressed", {}).items():
        if sensor_id in ids:
            st = getattr(fl.tracker, "_ports", {}).get(port)
            last = getattr(st, "last_t", None)
            if last is None:
                return None
            from datetime import UTC

            return datetime.fromtimestamp(float(last) + float(fl.tracker.quiet_s), tz=UTC)
    return None


async def pending_for(
    session: Any, rt: Any, sensor_ids: Iterable[int], now: datetime | None = None
) -> dict[int, tuple[dict[str, Any] | None, list[dict[str, Any]]]]:
    """sensor id -> (summary `PendingNotification` | None, per-rule list) for the given sensors
    (one query for the rows; the grouping context of their devices in two more)."""
    from netmon.services import alert_grouping as grouping
    from netmon.services import settings as settings_svc

    ids = sorted({int(s) for s in sensor_ids})
    out: dict[int, tuple[dict[str, Any] | None, list[dict[str, Any]]]] = {
        sid: (None, []) for sid in ids
    }
    if not ids or not ENABLED:
        return out
    now = now or rt.clock.now()
    rows = (
        await session.execute(
            text(
                """
                SELECT s.rule_id, s.sensor_id, s.hold_reason, s.hold_since, s.hold_until,
                       s.incident_id, r.name AS rule_name, r.grouping_mode,
                       COALESCE((SELECT array_agg(rc.channel_id) FROM alert_rule_channels rc
                                 WHERE rc.rule_id = r.id), '{}') AS rule_channels,
                       se.device_id, se.type AS stype
                FROM alert_state s
                JOIN alert_rules r ON r.id = s.rule_id
                JOIN sensors se ON se.id = s.sensor_id
                WHERE s.sensor_id = ANY(:ids) AND s.hold_reason IS NOT NULL
                  AND s.status IN ('down','warning') AND se.ack_at IS NULL
                ORDER BY s.sensor_id, s.rule_id
                """
            ),
            {"ids": ids},
        )
    ).all()
    if not rows:
        return out
    devices = sorted({int(r.device_id) for r in rows})
    cfg = await settings_svc.get_all(session)
    eff = await grouping.effective(session, devices, grouping.glob_of(cfg))
    global_mode = str(cfg.get("alert_grouping_mode") or "wait")
    acc: dict[int, Any] = {}
    for i in await session.execute(
        text(
            "SELECT id, device_id, state, decide_at, notified_channel_ids, immediate_rule_ids "
            "FROM device_incidents WHERE accepting AND device_id = ANY(:d)"
        ),
        {"d": devices},
    ):
        acc[int(i.device_id)] = i
    maint = getattr(rt, "maintenance", None)
    per: dict[int, list[dict[str, Any]]] = {}
    for r in rows:
        until: datetime | None = r.hold_until
        exact = r.hold_reason in EXACT
        mw = None
        if r.hold_reason == "maintenance":
            w = maint.window_for(int(r.device_id)) if maint is not None else None
            until = w[2] if w is not None else None
            exact = until is not None
            mw = {"id": w[0], "name": w[1]} if w is not None else None
        elif r.hold_reason == "flapping":
            until = _flap_end(rt, int(r.sensor_id))
            exact = False
        e = eff.get(int(r.device_id))
        inc = acc.get(int(r.device_id))
        chans = set(r.rule_channels or [])
        mode = r.grouping_mode or global_mode
        nxt = "send"
        inc_id = r.incident_id if r.hold_reason == "grouping_window" else None
        ungrouped = r.stype in grouping.UNGROUPED_TYPES  # config_backup: never in an incident
        if (
            not ungrouped
            and inc is not None
            and inc.state == "notified"
            and chans
            and chans <= set(inc.notified_channel_ids or [])
        ):
            nxt = "join_incident"
            inc_id = int(inc.id)
        elif (
            r.hold_reason not in ("grouping_window", "backup_run")  # [backup-report] no incident
            and not ungrouped
            and e is not None
            and e.effective
            and e.w > 0
            and (
                mode == "wait"
                or (inc is not None and r.rule_id in list(inc.immediate_rule_ids or []))
            )
        ):
            nxt = "grouping_window"
        expected: datetime | None = None
        if nxt == "join_incident" or until is None:
            expected = None
        elif nxt == "send":
            expected = until
        else:
            assert e is not None
            expected = until + timedelta(seconds=e.w)
            if (
                inc is not None
                and inc.state in ("open", "growing")
                and inc.decide_at is not None
                and inc.decide_at > until
            ):
                expected = inc.decide_at
        per.setdefault(int(r.sensor_id), []).append(
            {
                "reason": r.hold_reason,
                "since": iso(r.hold_since),
                "until": iso(until),
                "until_exact": bool(exact),
                "next": nxt,
                "expected_send_at": iso(expected),
                "rules": [{"id": int(r.rule_id), "name": r.rule_name}],
                "incident_id": int(inc_id) if inc_id is not None else None,
                "maintenance_window": mw,
                "rule_id": int(r.rule_id),
                "rule_name": r.rule_name,
                "_exp": expected,
                "_until": until,
            }
        )
    far = datetime.max.replace(tzinfo=now.tzinfo)
    for sid, items in per.items():
        best = min(items, key=lambda x: (x["_exp"] or far, x["_until"] or far))
        summary = {
            k: v
            for k, v in best.items()
            if not k.startswith("_") and k not in ("rule_id", "rule_name")
        }
        summary["rules"] = [
            {"id": x["rule_id"], "name": x["rule_name"]}
            for x in items
            if x["reason"] == best["reason"] and x["_until"] == best["_until"]
        ]
        detail = [{k: v for k, v in x.items() if not k.startswith("_")} for x in items]
        out[sid] = (summary, detail)
    return out


async def broadcast_pending(rt: Any, changed: Iterable[tuple[int, int | None]]) -> None:
    """WS `sensor.pending` for sensors whose hold started, changed or ended (after a commit)."""
    items = sorted(set(changed))
    if not items or not ENABLED:
        return
    hub = getattr(rt, "hub", None)
    if hub is None:
        return
    async with rt.sessionmaker() as session:
        pend = await pending_for(session, rt, [s for s, _ in items])
    for sid, did in items:
        hub.broadcast(
            "sensor.pending",
            {"id": sid, "device_id": did, "pending_notification": pend.get(sid, (None, []))[0]},
        )
