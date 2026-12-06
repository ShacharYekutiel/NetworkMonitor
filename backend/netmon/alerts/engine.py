"""AlertEngine: persisted alert state (`alert_state`), problem / recovery / escalation /
reminder notifications.

[2b-1] The event path only upserts `alert_state` rows and wakes the loop; one loop sends every
due notification (docs/data-model.md "Alert state, escalation, reminders, ack"). No in-memory
timers: the state survives restarts. Time comes from `rt.clock`."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time as time_mod
from collections import OrderedDict
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from sqlalchemy import text

from netmon.alerts import holds, incidents, templates
from netmon.alerts.email import send_email
from netmon.alerts.telegram import send_telegram
from netmon.alerts.webhook import send_webhook
from netmon.services import events as events_svc
from netmon.services import notification_log as nlog_svc
from netmon.services import secretbox
from netmon.services import settings as settings_svc
from netmon.services.serialize import iso, now_utc

if TYPE_CHECKING:
    from netmon.runtime import Runtime

log = logging.getLogger("netmon.alerts")

PROBLEM = ("down", "warning")
LOOP_MAX_S = 30.0
BATCH = 500
SENDING_STALE_S = 600  # an in-flight marker older than this is ignored
MAX_PARALLEL_SENDS = 16
LOG_FLUSH_S = 1.0  # [notif-log] buffered status-change rows: written at the latest after this
LOG_FLUSH_N = 500  # ... or once this many are buffered
ABSENT: Any = object()  # build_payload: no `severity` key (feature OFF)
STAGE_EVENTS = {
    "problem": "sensor.status_changed",
    "recovery": "sensor.status_changed",
    "escalation": "sensor.escalation",
    "reminder": "sensor.reminder",
}


def should_fire(old_status: str | None, new_status: str | None) -> bool:
    """Whether a transition can open/change/recover a problem at all (Phase 1 helper; an `up`
    additionally needs a previously notified problem, see alert_state)."""
    if new_status not in ("down", "warning", "up"):
        return False
    return new_status != old_status


def build_payload(
    event: dict[str, Any] | None,
    sensor: dict[str, Any] | None,
    device: dict[str, Any] | None,
    group: dict[str, Any] | None,
    rule: dict[str, Any] | None,
    public_base_url: str | None,
    test_time: str | None = None,
    *,
    stage: str | None = None,
    after_maintenance: bool = False,
    problem_since: str | None = None,
    after_flapping: bool = False,
    severity: Any = ABSENT,
) -> dict[str, Any]:
    """[severity] `severity` is added (as the last key) only when given, i.e. while the
    feature `alert_severity` is ON; without it the payload is byte-identical to before."""
    if event is None:
        return {
            "event": "test",
            "stage": None,
            "after_maintenance": False,
            "after_flapping": False,
            "problem_since": None,
            "event_id": None,
            "time": test_time,
            "old_status": None,
            "new_status": None,
            "message": "Test notification",
            "sensor": None,
            "device": None,
            "group": None,
            "rule": None,
            "url": None,
            "ack_url": None,  # [3]
        }
    url = None
    if public_base_url and event.get("sensor_id") is not None:
        url = f"{public_base_url.rstrip('/')}/sensors/{event['sensor_id']}"
    stage = stage or ("recovery" if event.get("new_status") == "up" else "problem")
    return {
        "event": STAGE_EVENTS.get(stage, "sensor.status_changed"),
        "stage": stage,
        "after_maintenance": bool(after_maintenance),
        "after_flapping": bool(after_flapping),  # [2b-3]
        "problem_since": problem_since,
        "event_id": event["id"],
        "time": event["time"],
        "old_status": event["old_status"],
        "new_status": event["new_status"],
        "message": event["message"],
        "sensor": sensor,
        "device": device,
        "group": group,
        "rule": rule,
        "url": url,
        "ack_url": None,  # [3] chat_ack (decorate_payload)
        **({} if severity is ABSENT else {"severity": severity}),
    }


async def send_to_channel(
    channel: dict[str, Any], payload: dict[str, Any], smtp: dict[str, Any], lang: str
) -> dict[str, Any] | None:
    """Raises SmtpError / WebhookError / TelegramError / TeamsError.

    [3] chat_ack: `payload["ack_token"]` (internal, never sent) and `payload["ack_url"]` are set
    by `netmon.chatack.service.decorate_payload` while `chat_ack` is ON; each channel type uses
    them per its config (`ack_buttons` / `ack_link`).

    [3b] Returns a delivery receipt for the AI note follow-up (§ 14.8.3): telegram `{"chat_id",
    "message_id", "text", "parse_mode", "reply_markup"}`, email `{"message_id", "subject",
    "to"}`, teams `{}`, webhook None."""
    from netmon.chatack.service import channel_payload, telegram_markup

    payload = channel_payload(channel, payload)
    if channel["type"] == "teams":  # [2b-3]
        from netmon.alerts import teams

        await teams.send(channel["config"], payload, lang)
        return {}
    if channel["type"] == "telegram":
        cfg = channel["config"]
        parse_mode = cfg.get("parse_mode", "HTML")
        text_ = templates.telegram_text(payload, lang, parse_mode)
        markup = telegram_markup(cfg, payload, lang)
        sent = await send_telegram(cfg, text_, parse_mode, markup)
        if not isinstance(sent, dict) or sent.get("message_id") is None:
            return {}
        return {
            "chat_id": str((sent.get("chat") or {}).get("id") or cfg.get("chat_id") or ""),
            "message_id": sent.get("message_id"),
            "text": text_,
            "parse_mode": parse_mode,
            "reply_markup": markup,
        }
    if channel["type"] == "email":
        to = list(channel["config"].get("to") or [])
        subject = templates.subject(payload, lang)
        msg_id = await send_email(
            smtp,
            to,
            subject,
            templates.text_body(payload, lang),
            templates.html_body(payload, lang),
        )
        return {"message_id": msg_id, "subject": subject, "to": to}
    await send_webhook(channel["config"], payload)
    return None


@dataclass
class _Send:
    stage: str
    channels: list[int]
    payload: dict[str, Any]
    keys: dict[int, tuple[Any, ...]] = field(default_factory=dict)
    ok: list[int] = field(default_factory=list)
    detail: dict[str, Any] | None = None  # [notif-log] the log rows' `detail`


@dataclass
class _Plan:
    rule_id: int
    sensor_id: int
    updates: dict[str, Any] = field(default_factory=dict)
    delete: bool = False
    sends: list[_Send] = field(default_factory=list)
    event_id: int | None = None
    delete_after: bool = False
    # channels another rule already told about this problem (same sensor and status-change
    # event, persisted in its alert_state row): its problem send skips them
    told: set[int] = field(default_factory=set)
    told_by: dict[int, int] = field(default_factory=dict)  # [notif-log] channel -> rule


async def told_channels(
    session: Any, pairs: set[tuple[int, int]]
) -> dict[tuple[int, int], dict[int, set[int]]]:
    """(sensor id, status-change event id) -> {rule id: the rule's own channels its alert_state
    row has already sent this problem to}. "Same event, same channel -> once" across rules
    (data-model "One notification is sent per (rule, channel)") is decided from this persisted
    state, so it holds after a restart; the existing-problems estimate (`already_notified`)
    reads the same function. Escalation-only channels do not count: the row's
    `notified_channel_ids` intersected with the rule's channels, problem sent
    (`primary_sent_at`)."""
    out: dict[tuple[int, int], dict[int, set[int]]] = {}
    if not pairs:
        return out
    ordered = sorted(pairs)
    for t in await session.execute(
        text(
            """
            SELECT a.sensor_id, a.event_id, a.rule_id, array_agg(c.channel_id) AS chans
            FROM alert_state a
            JOIN unnest(CAST(:s AS integer[]), CAST(:e AS bigint[])) AS k(sid, eid)
              ON k.sid = a.sensor_id AND k.eid = a.event_id
            JOIN alert_rule_channels c
              ON c.rule_id = a.rule_id AND c.channel_id = ANY(a.notified_channel_ids)
            WHERE a.primary_sent_at IS NOT NULL
            GROUP BY a.sensor_id, a.event_id, a.rule_id
            """
        ),
        {"s": [p[0] for p in ordered], "e": [p[1] for p in ordered]},
    ):
        key = (int(t.sensor_id), int(t.event_id))
        out.setdefault(key, {})[int(t.rule_id)] = {int(c) for c in t.chans or []}
    return out


# the due rows of a claim (incidents.ROW_SELECT aliases: s = alert_state, se = sensors)
_CLAIM_WHERE = """
    WHERE (s.due_at <= :now OR s.escalation_due_at <= :now OR s.next_reminder_at <= :now)
      AND (s.sending_since IS NULL OR s.sending_since < :stale)
      AND (:ready OR (s.status = 'up' AND s.due_at <= :now))
"""


async def _load_events(session: Any, events: dict[int, dict[str, Any]], ids: list[Any]) -> None:
    """The status-change events of the rows to plan (their payload's `old_status`, `time`,
    `message`), added to `events` (ids already there are skipped)."""
    want = sorted({int(i) for i in ids if i is not None and int(i) not in events})
    if not want:
        return
    for e in await session.execute(
        text(
            "SELECT id, time, sensor_id, device_id, group_id, sensor_name, "
            "device_name, old_status, new_status, message, severity FROM events "
            "WHERE id = ANY(:ids)"
        ),
        {"ids": want},
    ):
        events[e.id] = {
            "id": e.id,
            "time": iso(e.time),
            "sensor_id": e.sensor_id,
            "device_id": e.device_id,
            "group_id": e.group_id,
            "sensor_name": e.sensor_name,
            "device_name": e.device_name,
            "old_status": e.old_status,
            "new_status": e.new_status,
            "message": e.message,
            "severity": e.severity,
        }


class AlertEngine:
    def __init__(self, rt: Runtime) -> None:
        self.rt = rt
        self._sent: OrderedDict[tuple[Any, ...], bool] = OrderedDict()
        self._tasks: set[asyncio.Task[None]] = set()
        self._lock = asyncio.Lock()
        self._wake = asyncio.Event()
        self._loop_task: asyncio.Task[None] | None = None
        self._failures = 0
        self._passes_in_flight = 0
        self._no_passes = asyncio.Event()
        self._no_passes.set()
        # [notif-log] skipped rows of the status-change path, written with the next pass
        self._log_buf: list[nlog_svc.Entry] = []
        self._log_buf_since: float | None = None  # monotonic time of the oldest buffered row
        # test hook: called with (channel, payload, smtp, lang) instead of real sending
        self.sender = send_to_channel

    # ---------------------------------------------------------------- lifecycle
    def start(self) -> None:
        if self._loop_task is None:
            self._loop_task = asyncio.create_task(self._loop(), name="netmon-alerts")

    async def stop(self) -> None:
        if self._loop_task is not None:
            self._loop_task.cancel()
            with contextlib.suppress(BaseException):
                await self._loop_task
            self._loop_task = None
        for t in list(self._tasks):
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await t
        with contextlib.suppress(Exception):  # [notif-log] buffered rows at shutdown
            await self._flush_log(force=True)

    def notify(self) -> None:
        self._wake.set()

    async def idle(self) -> None:
        """Wait until the event path is idle, then process everything due now (tests)."""
        while pending := [t for t in self._tasks if not t.done()]:
            # only pending tasks: awaiting already-finished ones does not yield to the loop,
            # so their done-callbacks (which empty the set) would never run
            await asyncio.gather(*pending, return_exceptions=True)
        await self.run_once()
        while self._passes_in_flight:  # e.g. the background loop sending right now
            await self._no_passes.wait()
            await self.run_once()  # its results may have made more rows due
        await self._flush_log(force=True)  # [notif-log]

    @contextlib.asynccontextmanager
    async def exclusive(self) -> AsyncIterator[None]:
        """[existing] The engine lock: no status change, claim / results of a pass, acknowledge
        or maintenance re-arm runs meanwhile (docs/alert-existing-problems.md D8)."""
        async with self._lock:
            yield

    def _spawn(self, coro: Any) -> None:
        task = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    # ---------------------------------------------------------------- event path
    def on_status_change(self, event: dict[str, Any], time: datetime | None = None) -> None:
        if event.get("sensor_id") is None:
            return
        if event.get("new_status") == event.get("old_status"):
            return
        # [backup-report] the device's open backup run at the change (the run may end before
        # the change is applied: its release waits for this task)
        run = None
        cb = getattr(self.rt, "configbackup", None)
        if cb is not None and hasattr(cb, "run_for") and event.get("device_id") is not None:
            run = cb.run_for(int(event["device_id"]))
        self._spawn(self._handle(event, time, run))

    async def _handle(
        self,
        event: dict[str, Any],
        time: datetime | None,
        run: tuple[int, datetime] | None = None,
    ) -> None:
        from netmon.services import dependencies

        t = time or _parse(event.get("time")) or now_utc()
        log_: holds.HoldLog | None = None
        changed: set[int] = set()
        try:
            async with self._lock:
                async with self.rt.sessionmaker() as session:
                    # [next] root first: apply_event locks the sensor's alert_state rows (and
                    # its device's incidents) and then INSERTs events / incidents referencing
                    # the device; a device delete cascades the other way (services.sensors.
                    # lock_device_roots). [1.9] Then the sensor (a sensor delete cascades to
                    # its alert_state rows; the held events reference it), then the device's
                    # incidents, then the rows (the order documented in lock_device_roots).
                    from netmon.services.sensors import lock_device_roots, lock_sensor_keys

                    alive = await lock_device_roots(session, [event.get("device_id")])
                    if not await lock_sensor_keys(session, [event["sensor_id"]]):
                        return  # deleted meanwhile: its rows went with it (nothing to apply)
                    await incidents.lock_incidents(session, alive)
                    min_due = None
                    parent_name = None
                    if event.get("new_status") == "down" and event.get("device_id") is not None:
                        # a child's DOWN waits until its parent has been re-checked
                        min_due, parent_name = await dependencies.parent_hold(
                            session, event["device_id"], t
                        )
                    cfg = await settings_svc.get_all(session)
                    log_ = holds.HoldLog(cfg, t)
                    notif: list[nlog_svc.Entry] = []  # [notif-log] buffered, see _claim
                    backup_run = await self._backup_run_of(session, event, run)
                    changed = await apply_event(
                        session,
                        event,
                        t,
                        min_due=min_due,
                        hold_log=log_,
                        parent_name=parent_name,
                        notif=notif,
                        unmatched=bool(cfg.get("notification_log_unmatched", True)),
                        backup_run=backup_run,
                    )
                    held = await log_.write(session)
                    await session.commit()
                    if notif:
                        if not self._log_buf:
                            self._log_buf_since = time_mod.monotonic()
                        self._log_buf.extend(notif)
                if held:
                    events_svc.published(self.rt, held)
        except Exception:  # noqa: BLE001 - e.g. the sensor was deleted meanwhile
            log.exception("Cannot update alert state for event %s", event.get("id"))
        await self._after_commit(log_, changed)
        self.notify()

    async def _backup_run_of(
        self, session: Any, event: dict[str, Any], run: tuple[int, datetime] | None
    ) -> tuple[int, datetime] | None:
        """[backup-report] `run` when the event is a change of a `config_backup` sensor (its
        device was in that open backup run at the change: the notification joins the report)."""
        if run is None:
            return None
        stype = (
            await session.execute(
                text("SELECT type FROM sensors WHERE id = :s"), {"s": event["sensor_id"]}
            )
        ).scalar()
        return run if stype == "config_backup" else None

    async def release_backup_run(self, run_id: int) -> int:
        """[backup-report] The run ended: its held rows become due together (per rule: the
        latest held change + the rule's delay, at the earliest now), so one pass sends one
        report per (rule, channel). Waits for status changes still being applied."""
        while pending := [t for t in self._tasks if not t.done()]:
            await asyncio.gather(*pending, return_exceptions=True)
        now = self.rt.clock.now()
        async with self._lock:
            async with self.rt.sessionmaker() as session:
                res = await session.execute(
                    text(
                        """
                        UPDATE alert_state s SET
                            due_at = GREATEST(CAST(:now AS timestamptz),
                                              x.mx + make_interval(secs => r.delay_s)),
                            hold_reason = NULL, hold_since = NULL, hold_until = NULL,
                            updated_at = now()
                        FROM (SELECT rule_id, max(hold_since) AS mx FROM alert_state
                              WHERE backup_run_id = :run AND hold_reason = 'backup_run'
                              GROUP BY rule_id) x, alert_rules r
                        WHERE s.backup_run_id = :run AND s.hold_reason = 'backup_run'
                          AND x.rule_id = s.rule_id AND r.id = s.rule_id
                        RETURNING s.sensor_id
                        """
                    ),
                    {"now": now, "run": int(run_id)},
                )
                touched = {int(x[0]) for x in res}
                await session.commit()
        if touched:
            log_ = holds.HoldLog(None)
            for sid in touched:
                log_.touch(sid, None)
            await self._after_commit(log_, set())
        self.notify()
        return len(touched)

    async def _after_commit(self, log_: holds.HoldLog | None, incident_ids: set[int]) -> None:
        """[grouping] WS `sensor.pending` / `device_incident.updated` after a commit."""
        try:
            if log_ is not None and log_.changed:
                await holds.broadcast_pending(self.rt, log_.changed)
            if incident_ids:
                from netmon.services import device_incidents

                await device_incidents.broadcast(self.rt, incident_ids)
        except Exception:  # noqa: BLE001 - only live updates
            log.debug("Live update after an alert step failed", exc_info=True)

    def request_acknowledged(self, sensor_id: int) -> None:
        """Non-blocking for request handlers (processed in the background)."""
        self._spawn(self.acknowledged(sensor_id))

    def request_unacknowledged(self, sensor_id: int) -> None:
        self._spawn(self.unacknowledged(sensor_id))

    def request_left_maintenance(self) -> None:
        self._spawn(self.left_maintenance())

    async def acknowledged(self, sensor_id: int) -> None:
        held = ", incident_hold = false" + (
            ", hold_reason = NULL, hold_since = NULL, hold_until = NULL" if holds.ENABLED else ""
        )
        device_id = None
        entries: list[nlog_svc.Entry] = []
        async with self._lock:
            async with self.rt.sessionmaker() as session:
                # [notif-log] problems whose notification was not sent yet are cancelled
                now = self.rt.clock.now()
                for x in await session.execute(
                    text(
                        "SELECT s.rule_id, r.name AS rule_name, s.sensor_id, se.name AS sname, "
                        "se.device_id, d.name AS dname, s.status, s.event_id, s.incident_id, "
                        "s.severity FROM alert_state s JOIN alert_rules r ON r.id = s.rule_id "
                        "JOIN sensors se ON se.id = s.sensor_id "
                        "JOIN devices d ON d.id = se.device_id WHERE s.sensor_id = :s "
                        "AND s.status IN ('down','warning') AND s.primary_sent_at IS NULL "
                        "AND (s.due_at IS NOT NULL OR s.incident_hold) ORDER BY s.rule_id"
                    ),
                    {"s": sensor_id},
                ):
                    entries.append(
                        nlog_svc.Entry(
                            time=now,
                            outcome="skipped",
                            stage="problem",
                            reason="acknowledged",
                            **{**nlog_svc.row_ref(x), "severity": x.severity},
                            incident_id=x.incident_id,
                        )
                    )
                res = await session.execute(
                    text(
                        "UPDATE alert_state SET due_at = NULL, escalation_due_at = NULL, "
                        f"next_reminder_at = NULL{held}, updated_at = now() "  # noqa: S608
                        "WHERE sensor_id = :s AND status IN ('down','warning')"
                    ),
                    {"s": sensor_id},
                )
                # [grouping] an acknowledged held member leaves the collecting incident
                left = await session.execute(
                    text(
                        "UPDATE device_incident_members m SET role = 'left' "
                        "FROM device_incidents i WHERE i.id = m.incident_id "
                        "AND i.state IN ('open','growing') AND m.sensor_id = :s "
                        "AND m.role = 'held' RETURNING m.incident_id"
                    ),
                    {"s": sensor_id},
                )
                left_ids = {int(x[0]) for x in left}
                left_ids |= await recount_collecting(session, incident_ids=left_ids)
                device_id = (
                    await session.execute(
                        text("SELECT device_id FROM sensors WHERE id = :s"), {"s": sensor_id}
                    )
                ).scalar()
                try:
                    async with session.begin_nested():
                        await nlog_svc.write(session, entries)
                except Exception:  # noqa: BLE001
                    log.warning("Cannot write the notification log", exc_info=True)
                    entries = []
                await session.commit()
        nlog_svc.publish(self.rt, entries)
        if res.rowcount or left_ids:
            log_ = holds.HoldLog(None)
            log_.touch(sensor_id, device_id)
            await self._after_commit(log_, left_ids)

    async def unacknowledged(self, sensor_id: int) -> None:
        now = self.rt.clock.now()
        async with self._lock:
            async with self.rt.sessionmaker() as session:
                # reminders resume; a problem notification that the ack prevented (delay not
                # over yet) is sent now; an escalation that never happened restarts from now
                await session.execute(
                    text(
                        """
                        UPDATE alert_state s SET
                            next_reminder_at = CASE WHEN r.repeat_every_s IS NOT NULL
                                THEN CAST(:now AS timestamptz)
                                     + make_interval(secs => r.repeat_every_s)
                                ELSE s.next_reminder_at END,
                            due_at = CASE WHEN s.primary_sent_at IS NULL
                                THEN CAST(:now AS timestamptz) ELSE s.due_at END,
                            escalation_due_at = CASE
                                WHEN s.escalated_at IS NULL AND r.escalation_after_s IS NOT NULL
                                     AND cardinality(r.escalation_channel_ids) > 0
                                THEN CAST(:now AS timestamptz)
                                     + make_interval(secs => r.escalation_after_s)
                                ELSE s.escalation_due_at END,
                            updated_at = now()
                        FROM alert_rules r
                        WHERE r.id = s.rule_id AND s.sensor_id = :s
                          AND s.status IN ('down','warning')
                        """
                    ),
                    {"s": sensor_id, "now": now},
                )
                await session.commit()
        self.notify()

    async def left_maintenance(self) -> None:
        """Rows whose notification was suppressed by maintenance and whose device is no longer
        in maintenance: re-arm the problem notification (sent once, `after_maintenance`) and
        restart the escalation timer from now."""
        maint = getattr(self.rt, "maintenance", None)
        now = self.rt.clock.now()
        async with self._lock:
            async with self.rt.sessionmaker() as session:
                rows = await _lock_suppressed(
                    session, "s.maintenance_suppressed AND s.status IN ('down','warning')", {}
                )
                n = 0
                for r in rows:
                    if maint is not None and maint.in_maintenance(r.device_id):
                        continue
                    active = _active(r.enabled, r.on_statuses, r.rule_covers, r)
                    if active and r.ack_at is None:
                        esc = None
                        if (
                            r.escalation_after_s
                            and list(r.escalation_channel_ids or [])
                            and r.escalated_at is None
                            and r.escalation_due_at is None
                        ):
                            esc = now + timedelta(seconds=int(r.escalation_after_s))
                        # the problem was already sent before the window: no second DOWN
                        resend = r.primary_sent_at is None
                        due = r.due_at if r.due_at is not None else (now if resend else None)
                        await session.execute(
                            text(
                                "UPDATE alert_state SET due_at = :due, "
                                "escalation_due_at = COALESCE(:esc, escalation_due_at), "
                                "maintenance_suppressed = :keep, "
                                "updated_at = now() WHERE rule_id = :r AND sensor_id = :s"
                            ),
                            {
                                "due": due,
                                "esc": esc,
                                "keep": resend,  # the marker for `after_maintenance`
                                "r": r.rule_id,
                                "s": r.sensor_id,
                            },
                        )
                    else:
                        await session.execute(
                            text(
                                "UPDATE alert_state SET maintenance_suppressed = false, "
                                "updated_at = now() WHERE rule_id = :r AND sensor_id = :s"
                            ),
                            {"r": r.rule_id, "s": r.sensor_id},
                        )
                    n += 1
                await session.commit()
        if n:
            self.notify()

    async def left_flapping(self, sensor_ids: list[int] | None, all_rows: bool = False) -> None:
        """[2b-3] A port stopped flapping (or the feature was turned off): its suppressed rows
        that are still active and not acknowledged are re-armed once, like leaving
        maintenance (problem sent once with `after_flapping`, escalation restarted)."""
        if not all_rows and not sensor_ids:
            return
        now = self.rt.clock.now()
        maint = getattr(self.rt, "maintenance", None)
        cond = "" if all_rows else " AND s.sensor_id = ANY(:ids)"
        async with self._lock:
            async with self.rt.sessionmaker() as session:
                rows = await _lock_suppressed(
                    session,
                    f"s.flap_suppressed AND s.status IN ('down','warning'){cond}",
                    {} if all_rows else {"ids": list(sensor_ids or [])},
                )
                n = 0
                for r in rows:
                    key = {"r": r.rule_id, "s": r.sensor_id}
                    active = _active(r.enabled, r.on_statuses, r.rule_covers, r)
                    in_maint = bool(maint is not None and maint.in_maintenance(r.device_id))
                    if active and r.ack_at is None and not in_maint:
                        esc = None
                        if (
                            r.escalation_after_s
                            and list(r.escalation_channel_ids or [])
                            and r.escalated_at is None
                        ):
                            esc = now + timedelta(seconds=int(r.escalation_after_s))
                        resend = r.primary_sent_at is None
                        due = r.due_at if r.due_at is not None else (now if resend else None)
                        await session.execute(
                            text(
                                "UPDATE alert_state SET due_at = :due, "
                                "escalation_due_at = COALESCE(:esc, escalation_due_at), "
                                "flap_suppressed = :keep, updated_at = now() "
                                "WHERE rule_id = :r AND sensor_id = :s"
                            ),
                            {**key, "due": due, "esc": esc, "keep": resend},
                        )
                    else:
                        await session.execute(
                            text(
                                "UPDATE alert_state SET flap_suppressed = false, "
                                "updated_at = now() WHERE rule_id = :r AND sensor_id = :s"
                            ),
                            key,
                        )
                    n += 1
                await session.commit()
        if n:
            self.notify()

    # ---------------------------------------------------------------- loop
    async def recover_inflight(self) -> int:
        """Startup: rows whose send was interrupted by the previous process (marker still
        set) are re-armed, so every notification is delivered at least once.

        Only markers of the previous process: a pass of this process that is sending right
        now (e.g. `idle()` before the loop started) is waited for, so its markers are never
        taken for interrupted ones (an incident message would be sent twice)."""
        while True:
            while self._passes_in_flight:
                await self._no_passes.wait()
            await self._lock.acquire()
            if not self._passes_in_flight:
                break
            self._lock.release()
        now = self.rt.clock.now()
        try:
            async with self.rt.sessionmaker() as session:
                n_inc = await _recover_incidents(session, now)  # [grouping] before the rows
                res = await session.execute(
                    text(
                        """
                        UPDATE alert_state SET
                            due_at = CASE
                                WHEN status IN ('down','warning') AND primary_sent_at IS NULL
                                     OR status = 'up'
                                THEN COALESCE(due_at, :now) ELSE due_at END,
                            escalation_due_at = CASE
                                WHEN escalated_at IS NOT NULL AND escalated_at >= sending_since
                                THEN :now ELSE escalation_due_at END,
                            escalated_at = CASE
                                WHEN escalated_at IS NOT NULL AND escalated_at >= sending_since
                                THEN NULL ELSE escalated_at END,
                            sending_since = NULL, updated_at = now()
                        WHERE sending_since IS NOT NULL
                        """
                    ),
                    {"now": now},
                )
                await session.commit()
        finally:
            self._lock.release()
        n = res.rowcount or 0
        if n:
            log.warning("Re-armed %d notification(s) interrupted by a restart", n)
        if n_inc:
            log.warning("Re-armed %d device incident message(s) interrupted by a restart", n_inc)
        return n

    async def _loop(self) -> None:
        try:
            await self.recover_inflight()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception("Cannot re-arm interrupted notifications")
        while True:
            backoff = 0.0
            try:
                await self.run_once()
                if self._failures:
                    log.info("Alert loop recovered after %d failed iteration(s)", self._failures)
                self._failures = 0
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                self._failures += 1
                if self._failures == 1:
                    log.exception("Alert loop iteration failed; retrying with backoff")
                else:
                    log.debug("Alert loop iteration failed again", exc_info=True)
                backoff = min(LOOP_MAX_S, 0.5 * 2 ** min(self._failures, 6))
            timeout = LOOP_MAX_S
            try:
                nxt = await self._next_due()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                nxt = None
            if self._log_buf:  # [notif-log] buffered rows are written within LOG_FLUSH_S
                timeout = min(timeout, LOG_FLUSH_S)
            if nxt is not None:
                # never spin: something overdue that could not be processed waits a bit
                timeout = min(timeout, max(0.05, (nxt - self.rt.clock.now()).total_seconds()))
            if backoff:
                timeout = backoff
            changed = self.rt.clock.changed
            if not self._wake.is_set():
                waiters = [
                    asyncio.ensure_future(self._wake.wait()),
                    asyncio.ensure_future(changed.wait()),
                ]
                try:
                    await asyncio.wait(
                        waiters, timeout=timeout + 0.01, return_when=asyncio.FIRST_COMPLETED
                    )
                finally:
                    for w in waiters:
                        w.cancel()
            self._wake.clear()

    async def _next_due(self) -> datetime | None:
        async with self.rt.sessionmaker() as session:
            return (
                await session.execute(
                    text(
                        "SELECT least((SELECT least(min(due_at), min(escalation_due_at), "
                        "min(next_reminder_at)) FROM alert_state), "
                        # [grouping] the incidents' decision / update / recovery evaluation
                        "(SELECT least(min(decide_at), min(update_due_at), "
                        "min(recovery_check_at)) FROM device_incidents))"
                    )
                )
            ).scalar()

    async def run_once(self) -> int:
        """Process every due row once. Returns the number of rows handled."""
        total = 0
        while True:
            n = await self._pass()
            total += n
            if n < BATCH:
                break
        return total

    async def _pass(self) -> int:
        """Claim and plan the due rows (and the due device incidents) and apply the state
        changes under the lock, send outside it (rows / incidents are marked in flight), then
        record the results under the lock."""
        maint = getattr(self.rt, "maintenance", None)
        self._pass_begin()  # from the claim on: idle() waits for it
        try:
            async with self._lock:
                claimed = await self._claim(maint)
        except BaseException:
            self._pass_end()
            raise
        if claimed is None:
            self._pass_end()
            await self._flush_log()
            return 0
        plans, rows, channels, cfg, now, isends, after = claimed
        log_, inc_ids, n_claimed, chinfo = after
        sendlog = _SendLog(chinfo, now)  # [notif-log]
        try:
            await self._send_all(plans, channels, cfg, rows, isends, sendlog)
        finally:
            sent_events: list[Any] = []
            entries: list[nlog_svc.Entry] = []
            try:
                async with self._lock:
                    async with self.rt.sessionmaker() as session:
                        # [next] root first, as in the claim: the results UPDATE alert_state /
                        # device_incidents rows and then INSERT events referencing their
                        # devices; a device deleted meanwhile gets no event (its rows are gone)
                        from netmon.services.sensors import lock_device_roots, lock_sensor_keys

                        alive = await lock_device_roots(
                            session,
                            {int(r.device_id) for r in rows} | {int(s.device_id) for s in isends},
                        )
                        # [1.9] then the sensors (their rows are updated below, the events
                        # reference them; a sensor deleted meanwhile gets no event), then the
                        # incidents, then the rows (services.sensors.lock_device_roots)
                        alive_sensors = await lock_sensor_keys(
                            session,
                            {int(r.sensor_id) for r in rows}
                            | {int(m) for s in isends for m in s.held_members},
                            alerting_of_devices=alive,
                        )
                        await incidents.lock_incidents(
                            session, alive, {s.incident_id for s in isends}
                        )
                        try:  # [notif-log] attempts and channel-level skips of this pass
                            entries = sendlog.entries(plans, rows, isends, channels, cfg)
                            async with session.begin_nested():
                                await nlog_svc.write(session, entries)
                        except Exception:  # noqa: BLE001 - never blocks the results
                            log.warning("Cannot write the notification log", exc_info=True)
                            entries = []
                        for p in plans:
                            await _apply_results(session, p, now)
                        for s in isends:  # [grouping]
                            sent_events += await incidents.apply_incident_results(
                                session, s, now, channels, alive=alive, alive_sensors=alive_sensors
                            )
                            inc_ids.add(s.incident_id)
                        sent_events += await _notification_sent_events(
                            session,
                            plans,
                            rows,
                            channels,
                            now,
                            alive=alive,
                            alive_sensors=alive_sensors,
                        )
                        await session.commit()
                if sent_events:
                    events_svc.published(self.rt, sent_events)
                nlog_svc.publish(self.rt, entries)
                await self._after_commit(log_, inc_ids)  # (idle() waits for it too)
            finally:
                self._pass_end()
        return n_claimed

    def _take_log(self, force: bool = False) -> list[nlog_svc.Entry]:
        """[notif-log] The buffered status-change rows, when they are due to be written: always
        with a pass that writes its own rows, else after LOG_FLUSH_S or LOG_FLUSH_N rows (a
        burst of status changes is written in one statement)."""
        if not self._log_buf:
            return []
        age = time_mod.monotonic() - (self._log_buf_since or 0.0)
        if not force and age < LOG_FLUSH_S and len(self._log_buf) < LOG_FLUSH_N:
            return []
        buf, self._log_buf, self._log_buf_since = self._log_buf, [], None
        return buf

    async def _flush_log(self, force: bool = False) -> None:
        """[notif-log] Buffered status-change rows when no pass claimed anything."""
        buf = self._take_log(force)
        if buf:
            await nlog_svc.log_entries(self.rt, buf)

    def _pass_begin(self) -> None:
        self._passes_in_flight += 1
        self._no_passes.clear()

    def _pass_end(self) -> None:
        self._passes_in_flight -= 1
        if self._passes_in_flight <= 0:
            self._passes_in_flight = 0
            self._no_passes.set()

    async def _claim(self, maint: Any) -> Any:
        now = self.rt.clock.now()
        # never decide "not in maintenance" before the tracker evaluated once: until then
        # only recoveries are processed (the other rows stay due)
        ready = maint is not None and bool(getattr(maint, "initialized", False))
        stale = now - timedelta(seconds=SENDING_STALE_S)
        params: dict[str, Any] = {"now": now, "lim": BATCH, "ready": ready, "stale": stale}
        async with self.rt.sessionmaker() as session:
            from netmon.services.sensors import lock_device_roots, lock_sensor_keys

            # [next] root first (services.sensors.lock_device_roots): this transaction locks
            # alert_state / device_incidents rows and then INSERTs rows with foreign keys to
            # their devices (device incidents, events). Locking the children first inverts the
            # order of `DELETE FROM devices` (device row -> ON DELETE CASCADE -> sensors ->
            # alert_state, device_incidents) and the two deadlock (40P01). So: the devices of
            # the candidates (read without a lock), FOR KEY SHARE on their groups and them,
            # then the claim, restricted to those devices (a row of another device that
            # became due in between is claimed by the next pass).
            cand = {
                int(d)
                for d in (
                    await session.execute(
                        text(
                            "SELECT DISTINCT c.device_id FROM ("
                            + incidents.ROW_SELECT
                            + _CLAIM_WHERE
                            + " ORDER BY "
                            + incidents.CLAIM_ORDER
                            + " LIMIT :lim) c"
                        ),
                        params,
                    )
                ).scalars()
            }
            due_devices: list[int] = []
            if ready:  # [grouping] incidents whose decision / update / recovery check is due
                due_devices = [
                    int(d)
                    for d in (
                        await session.execute(
                            text(
                                "SELECT DISTINCT device_id FROM device_incidents "
                                "WHERE state IN ('open','growing','notified',"
                                "'partially_recovered') AND (decide_at <= :now "
                                "OR update_due_at <= :now OR recovery_check_at <= :now) "
                                "AND (sending_since IS NULL OR sending_since < :stale)"
                            ),
                            {"now": now, "stale": stale},
                        )
                    ).scalars()
                ]
            locked = await lock_device_roots(session, cand | set(due_devices))
            due_devices = sorted(d for d in due_devices if d in locked)
            # [1.9] then the sensors whose alert_state rows this claim may lock or update (a
            # sensor delete cascades to them; the events reference the sensors), then the
            # devices' incidents, and only then the rows (services.sensors.lock_device_roots)
            await lock_sensor_keys(session, alerting_of_devices=locked)
            await incidents.lock_incidents(session, locked)
            raw = (
                (
                    await session.execute(
                        text(
                            incidents.ROW_SELECT
                            + _CLAIM_WHERE
                            + " AND se.device_id = ANY(:devs) ORDER BY "
                            + incidents.CLAIM_ORDER
                            + " LIMIT :lim FOR UPDATE OF s SKIP LOCKED"
                        ),
                        {**params, "devs": sorted(locked)},
                    )
                ).all()
                if locked
                else []
            )
            rows = [incidents.ns(r) for r in raw]
            n_claimed = len(rows)
            if not rows and not due_devices:
                return None
            events: dict[int, dict[str, Any]] = {}
            await _load_events(session, events, [r.event_id for r in rows])
            cfg = await settings_svc.get_all(session)
            from netmon.services import severity as severity_svc

            cfg = {**cfg, "_severity_on": severity_svc.enabled(self.rt)}
            flapping = getattr(self.rt, "flapping", None)
            flap_ids = set(flapping.suppressed_sensors) if flapping is not None else set()
            log_ = holds.HoldLog(cfg, now)
            ctx = incidents.GroupCtx(self.rt, session, now, cfg, maint, flap_ids, log_)
            batch = nlog_svc.Batch()  # [notif-log] decisions of this claim
            ctx.nlog = batch
            await ctx.load({int(r.device_id) for r in rows} | set(due_devices))
            await ctx.load_rows({incidents.key_of(r): r for r in rows})
            # rows of a device whose grouped message is being sent wait for its results
            rows = [r for r in rows if not ctx.blocked(int(r.device_id))]

            def flags(r: Any) -> tuple[bool, bool]:
                return (
                    bool(maint and maint.in_maintenance(r.device_id)),
                    r.sensor_id in flap_ids,
                )

            def due(v: datetime | None) -> bool:
                return v is not None and v <= now

            for r in rows:
                if _problem_branch(r, now, *flags(r)) == "send" and not _ungrouped(r):
                    ctx.note_sendable(r)
            extra: dict[tuple[int, int], dict[str, Any]] = {}
            for r in rows:  # [grouping] G1 / G3 / G4 / G5 per row (in today's order)
                k = incidents.key_of(r)
                x: dict[str, Any] = extra.setdefault(k, {})
                if (
                    r.status in PROBLEM
                    and due(r.due_at)
                    and _problem_branch(r, now, *flags(r)) == "send"
                    and not _ungrouped(r)  # config_backup: at once / run report, never grouped
                ):
                    d = await ctx.g1(r)
                    x["directive"] = d
                    if d is not None:
                        for col, v in d.updates.items():
                            setattr(r, col, v)
                        if d.action == "hold":
                            continue
                elif r.status == "up" and due(r.due_at) and not _ungrouped(r):
                    x["rec_chans"] = ctx.recovery_channels(r)
                if (
                    r.status not in PROBLEM
                    or getattr(r, "incident_hold", False)
                    or not ready
                    or _ungrouped(r)
                ):
                    continue
                if due(r.escalation_due_at):
                    x["esc_done"] = await ctx.escalate(r)
                if due(r.next_reminder_at):
                    x["rem_chans"] = await ctx.remind(r)
            plans = [
                self._plan(
                    r,
                    now,
                    events,
                    cfg,
                    *flags(r),
                    hold_log=log_,
                    batch=batch,
                    **extra.get(incidents.key_of(r), {}),
                )
                for r in rows
            ]
            if ready:  # [grouping] decisions (after the rows: a row due now is included)
                for inc in ctx.due_decisions():
                    await ctx.decide(inc)
                for inc in ctx.due_updates():
                    await ctx.evaluate_update(inc)
                for inc in ctx.due_recoveries():
                    await ctx.evaluate_recovery(inc)
            # released rows were held (due_at NULL), so they were not claimed above: their
            # status-change events are loaded now, or today's payload would lose `old_status`,
            # the event's `time` and `message` (1.7.0 payload, alert-grouping.md test 45)
            await _load_events(session, events, [r.event_id for r, _ in ctx.extra])
            for r, d in ctx.extra:  # released below the threshold: today's individual send
                rows.append(r)
                plans.append(
                    self._plan(
                        r, now, events, cfg, False, False, directive=d, hold_log=log_, batch=batch
                    )
                )
            for s in ctx.sends:
                dev = ctx.devices.get(s.device_id, {})
                s.names = {"device_name": dev.get("name"), "group_id": dev.get("gid")}
            chan_ids = sorted(
                {c for p in plans for s in p.sends for c in s.channels}
                | {c for s in ctx.sends for c in s.payloads}
            )
            channels: dict[int, dict[str, Any]] = {}
            chinfo: dict[int, tuple[str, str, bool]] = {}  # [notif-log] also disabled ones
            if chan_ids:
                for ch in await session.execute(
                    text(
                        "SELECT id, name, type, config, enabled FROM notification_channels "
                        "WHERE id = ANY(:ids)"
                    ),
                    {"ids": chan_ids},
                ):
                    chinfo[int(ch.id)] = (str(ch.name), str(ch.type), bool(ch.enabled))
                    if not ch.enabled:
                        continue
                    channels[ch.id] = {
                        "id": ch.id,
                        "name": ch.name,
                        "type": ch.type,
                        # [1.4.2] secrets decrypted only for the send
                        "config": secretbox.open_channel(ch.type, ch.id, ch.config),
                    }
            told = await told_channels(
                session,
                {
                    (int(p.sensor_id), int(p.event_id))
                    for p in plans
                    if p.event_id is not None
                    and any(s.stage.startswith("problem") for s in p.sends)
                },
            )
            told_rules: set[int] = set()
            for p, r in zip(plans, rows, strict=True):
                if _in_run(r) and any(s.stage.startswith(("problem", "recovery")) for s in p.sends):
                    p.updates["backup_run_id"] = None  # [backup-report] the report is planned
                if p.event_id is not None:
                    for rid, chans in told.get((int(p.sensor_id), int(p.event_id)), {}).items():
                        if rid != p.rule_id:
                            p.told |= chans
                            for c in chans:
                                p.told_by.setdefault(int(c), int(rid))
                            told_rules.add(int(rid))
                if p.sends:
                    p.updates["sending_since"] = now  # in flight: counts as notified
                await _apply_state(session, p)
            written = []
            for ev in ctx.grouped_events:  # [grouping] silent joins
                msg = ev.pop("message")
                written.append(
                    await events_svc.add_event(
                        session, "alert_grouped", msg[:1000], time=now, old_status=None, **ev
                    )
                )
            written += await log_.write(session)
            run_ids = sorted({int(r.backup_run_id) for r in rows if _in_run(r)})
            if run_ids:  # [backup-report] the runs and the devices' last errors (2 queries)
                cfg = {**cfg, **await _run_meta(session, run_ids, rows)}
            if told_rules:  # [notif-log] names of the rules that already told a channel
                cfg = {
                    **cfg,
                    "_told_names": {
                        int(x.id): str(x.name)
                        for x in await session.execute(
                            text("SELECT id, name FROM alert_rules WHERE id = ANY(:i)"),
                            {"i": sorted(told_rules)},
                        )
                    },
                }
            # [notif-log] this claim's decisions and the buffered status-change rows: one insert
            entries = self._take_log(force=True) + batch.entries
            try:
                async with session.begin_nested():
                    await nlog_svc.write(session, entries)
            except Exception:  # noqa: BLE001 - never blocks a send
                log.warning("Cannot write the notification log", exc_info=True)
                entries = []
            await session.commit()
        if written:
            events_svc.published(self.rt, written)
        nlog_svc.publish(self.rt, entries)
        return (
            plans,
            rows,
            channels,
            cfg,
            now,
            ctx.sends,
            (log_, ctx.changed_incidents, n_claimed, chinfo),
        )

    def _plan(
        self,
        r: Any,
        now: datetime,
        events: dict[int, dict[str, Any]],
        cfg: dict[str, Any],
        in_maint: bool,
        in_flap: bool = False,
        *,
        directive: incidents.Directive | None = None,
        esc_done: bool = False,
        rem_chans: list[int] | None = None,
        rec_chans: list[int] | None = None,
        hold_log: holds.HoldLog | None = None,
        batch: nlog_svc.Batch | None = None,
    ) -> _Plan:
        """[grouping] `directive`: G1's answer for a sendable problem row (None = today's
        send); `esc_done`: the escalation was handled by the device incident (G3);
        `rem_chans`: the channels that still get the individual reminder (G4); `rec_chans`:
        the channels of an individual recovery (G5). Hold bookkeeping: `hold_log`."""
        p = _Plan(r.rule_id, r.sensor_id, event_id=r.event_id)
        if directive is not None and directive.action == "hold":
            return p  # held for the incident's decision (written by the incident planner)
        if getattr(r, "incident_hold", False) and r.status in PROBLEM:
            return p  # held: no escalation / reminder before the grouped message
        active = _active(r.rule_enabled, r.on_statuses, r.rule_covers, r)
        acked = r.ack_at is not None
        notified = list(r.notified_channel_ids or [])
        rule_chans = list(r.rule_channels or [])
        ctx = {
            "sensor": {"id": r.sensor_id, "name": r.sname, "type": r.stype},
            "device": {"id": r.device_id, "name": r.dname, "host": r.dhost},
            "group": {"id": r.gid, "name": r.gname},
            "rule": {"id": r.rule_id, "name": r.rule_name},
        }
        event = events.get(r.event_id) if r.event_id is not None else None
        if event is None:
            event = {
                "id": r.event_id,
                "time": iso(r.problem_since),
                "sensor_id": r.sensor_id,
                "old_status": None,
                "new_status": r.status if r.status in ("down", "warning", "up") else None,
                "message": r.status_message or "",
            }

        sev_on = bool(cfg.get("_severity_on"))

        def skip(
            reason: str, stage: str = "problem", channel: int | None = None, **detail: Any
        ) -> None:
            """[notif-log] a decision not to send (written in the claim transaction)."""
            if batch is None:
                return
            batch.add(
                time=now,
                outcome="skipped",
                stage=stage,
                reason=reason,
                channel_id=channel,
                **nlog_svc.row_ref(r, sev_on),
                old_status=event.get("old_status"),
                incident_id=nlog_svc._int(getattr(r, "incident_id", None)),
                detail={k: v for k, v in detail.items() if v is not None} or None,
            )

        sev: Any = ABSENT
        if cfg.get("_severity_on"):
            # [severity] the problem's current severity; a recovery names the severity of
            # the problem that recovered (alert_state keeps it)
            if r.status in PROBLEM:
                sev = r.sensor_severity or r.severity or event.get("severity")
            else:
                sev = r.severity

        def payload(stage: str, after: bool = False, flap: bool = False) -> dict[str, Any]:
            from netmon.chatack.service import decorate_payload

            return decorate_payload(
                self.rt,
                build_payload(
                    event,
                    ctx["sensor"],
                    ctx["device"],
                    ctx["group"],
                    ctx["rule"],
                    cfg.get("public_base_url"),
                    stage=stage,
                    after_maintenance=after,
                    problem_since=iso(r.problem_since),
                    after_flapping=flap,
                    severity=sev,
                ),
                cfg,
            )

        def due(v: datetime | None) -> bool:
            return v is not None and v <= now

        def hold(reason: str, until: datetime | None, maint_name: str | None = None) -> None:
            """[grouping] the row's problem notification is held (bookkeeping only)."""
            prev = getattr(r, "hold_reason", None)
            p.updates.update(holds.start(prev, reason, now, None))
            if hold_log is not None and prev != reason:
                hold_log.add(
                    sensor_id=int(r.sensor_id),
                    device_id=r.device_id,
                    group_id=r.gid,
                    sensor_name=r.sname,
                    device_name=r.dname,
                    status=r.status,
                    severity=r.sensor_severity if cfg.get("_severity_on") else None,
                    reason=reason,
                    until=until,
                    cause_event_id=r.event_id,
                    rule=(int(r.rule_id), str(r.rule_name), int(r.delay_s or 0)),
                    maint_name=maint_name,
                )

        def unhold() -> None:
            if getattr(r, "hold_reason", None) is not None:
                p.updates.update(holds.clear())
                if hold_log is not None:
                    hold_log.touch(int(r.sensor_id), r.device_id)

        if r.status in PROBLEM and due(r.due_at):
            p.updates["due_at"] = None
            if not active:
                skip(nlog_svc.inactive_reason(r))
                unhold()
                if not notified:
                    p.delete = True
            elif acked:
                skip("acknowledged")
                unhold()
            elif in_maint:
                p.updates["maintenance_suppressed"] = True
                maint = getattr(self.rt, "maintenance", None)
                w = maint.window_for(r.device_id) if maint is not None else None
                skip("maintenance", window=w[1] if w else None, until=iso(w[2]) if w else None)
                hold("maintenance", w[2] if w else None, w[1] if w else None)
            elif in_flap:  # [2b-3] a flapping port: like maintenance, re-armed when it ends
                skip("flapping")
                p.updates["flap_suppressed"] = True
                hold("flapping", None)
            else:
                after = bool(r.maintenance_suppressed)
                flap = bool(getattr(r, "flap_suppressed", False))
                stage_key = "problem:after" if after else ("problem:flap" if flap else "problem")
                chans = rule_chans
                if directive is not None:  # [grouping] immediate / joined / released
                    p.updates.update(directive.updates)
                    if directive.channels is not None:
                        chans = list(directive.channels)
                unhold()
                if not rule_chans:
                    skip("rule_has_no_channels")
                if chans:
                    detail: dict[str, Any] = {}
                    if after:
                        detail["after_maintenance"] = True
                    if flap:
                        detail["after_flapping"] = True
                    rel = getattr(r, "_released", None)
                    if rel is not None:  # [grouping] released by its device incident
                        detail["released_from_incident"] = rel[0]
                        detail["release_reason"] = rel[1]
                    p.sends.append(
                        _Send(
                            stage_key,
                            chans,
                            payload("problem", after, flap),
                            detail=detail or None,
                        )
                    )
                p.updates["maintenance_suppressed"] = False
                if flap:
                    p.updates["flap_suppressed"] = False
                if r.repeat_every_s and (chans or directive is None):
                    p.updates["next_reminder_at"] = now + timedelta(seconds=int(r.repeat_every_s))
        elif r.status == "up" and due(r.due_at):
            if r.sensor_status == "up":
                chans = notified if rec_chans is None else list(rec_chans)
                for c in notified:
                    if c not in chans:  # [grouping] the incident's recovery covers it
                        skip("covered_by_incident", "recovery", int(c))
                p.updates["due_at"] = None
                if chans:
                    p.sends.append(_Send("recovery", chans, payload("recovery")))
                    p.delete_after = True  # deleted once sent (at-least-once across restarts)
                else:  # [grouping] only incident channels: the incident sends the recovery
                    p.delete = True
            else:
                p.updates["due_at"] = None
        if p.delete or p.delete_after:
            return p
        if r.status not in PROBLEM:
            # defensive: no escalation/reminder outside a problem (and no stale due_at)
            for col in ("due_at", "escalation_due_at", "next_reminder_at"):
                if due(getattr(r, col)):
                    p.updates[col] = None
            return p
        if due(r.escalation_due_at):
            p.updates["escalation_due_at"] = None
            esc_chans = list(r.escalation_channel_ids or [])
            if esc_done:  # [grouping] G3: the incident escalated (or consumed) it
                p.updates["escalated_at"] = now
            elif active and not acked and r.escalation_after_s and esc_chans:
                if in_flap and not in_maint:
                    skip("flapping", "escalation")
                    p.updates["flap_suppressed"] = True
                elif in_maint:
                    skip("maintenance", "escalation")
                    p.updates["maintenance_suppressed"] = True
                else:
                    p.sends.append(_Send("escalation", esc_chans, payload("escalation")))
                    p.updates["escalated_at"] = now
            elif esc_chans and r.escalation_after_s:
                skip("acknowledged" if active else nlog_svc.inactive_reason(r), "escalation")
        if due(r.next_reminder_at):
            if active and not acked and r.repeat_every_s:
                chans = rule_chans if rem_chans is None else list(rem_chans)
                n_rem = int(r.reminders_sent) + 1
                if not in_maint and not in_flap and chans:
                    stage = f"reminder:{n_rem}"
                    p.sends.append(
                        _Send(stage, chans, payload("reminder"), detail={"reminder": n_rem})
                    )
                elif in_maint:
                    skip("maintenance", "reminder", reminder=n_rem)
                elif in_flap:
                    skip("flapping", "reminder", reminder=n_rem)
                p.updates["next_reminder_at"] = now + timedelta(seconds=int(r.repeat_every_s))
            else:
                if r.repeat_every_s:
                    skip("acknowledged" if active else nlog_svc.inactive_reason(r), "reminder")
                p.updates["next_reminder_at"] = None
        return p

    async def _send_all(
        self,
        plans: list[_Plan],
        channels: dict[int, dict[str, Any]],
        cfg: dict[str, Any],
        rows: list[Any],
        isends: list[incidents.IncSend] | None = None,
        sendlog: _SendLog | None = None,
    ) -> None:
        sl = sendlog if sendlog is not None else _SendLog({}, self.rt.clock.now())
        jobs: dict[tuple[Any, ...], tuple[dict[str, Any], dict[str, Any], Any]] = {}
        # [backup-report] (run, rule, stage, channel) -> its members (key, plan, send, row)
        agg: dict[tuple[int, int, str, int], list[tuple[Any, ...]]] = {}
        agg_of: dict[tuple[Any, ...], list[tuple[Any, ...]]] = {}
        for p, r in zip(plans, rows, strict=True):
            for s in p.sends:
                ref = r.event_id if r.event_id is not None else iso(r.problem_since)
                for cid in s.channels:
                    if cid not in channels:
                        sl.skip_row(r, s, cid, sl.missing(cid), cfg)
                        continue
                    key = (p.sensor_id, ref, s.stage, cid)
                    s.keys[cid] = key
                    if s.stage.startswith("problem") and cid in p.told:
                        self._sent[key] = True  # another rule told it (persisted): sent once
                        other = p.told_by.get(cid)
                        sl.skip_row(
                            r,
                            s,
                            cid,
                            "dedupe_same_channel",
                            cfg,
                            other_rule_id=other,
                            other_rule_name=(cfg.get("_told_names") or {}).get(other),
                        )
                        continue
                    if key in jobs or key in agg_of:
                        o = sl.owner.get(key)
                        orow = o[3] if o is not None and o[0] == "plan" else None
                        sl.skip_row(
                            r,
                            s,
                            cid,
                            "dedupe_same_channel",
                            cfg,
                            other_rule_id=nlog_svc._int(getattr(orow, "rule_id", None)),
                            other_rule_name=getattr(orow, "rule_name", None),
                        )
                        continue
                    if key in self._sent:
                        sl.skip_row(
                            r, s, cid, "already_attempted", cfg, previous_ok=self._sent[key]
                        )
                        continue
                    sl.owner[key] = ("plan", p, s, r)
                    base = s.stage.split(":", 1)[0]
                    if _in_run(r) and base in ("problem", "recovery"):  # [backup-report]
                        g = agg.setdefault((int(r.backup_run_id), int(p.rule_id), base, cid), [])
                        g.append((key, p, s, r))
                        agg_of[key] = g
                        continue
                    jobs[key] = (channels[cid], s.payload, r)
        run_jobs = self._run_report_jobs(agg, jobs, channels, cfg, sl)
        for isend in isends or []:  # [grouping] one payload per channel
            ref_row = _IncRef(isend)
            for cid, ipayload in isend.payloads.items():
                if cid not in channels:
                    sl.skip_incident(isend, cid, sl.missing(cid), cfg)
                    continue
                key = ("incident", isend.incident_id, isend.stage, isend.seq, cid)
                isend.keys[cid] = key
                if key in self._sent or key in jobs:
                    if key in self._sent:
                        sl.skip_incident(
                            isend, cid, "already_attempted", cfg, previous_ok=self._sent[key]
                        )
                    continue
                jobs[key] = (channels[cid], ipayload, ref_row)
                sl.owner[key] = ("inc", isend, cid, None)
        results: dict[tuple[Any, ...], bool] = {}
        receipts: dict[tuple[Any, ...], Any] = {}  # [3b] AI note follow-up
        if jobs:
            sem = asyncio.Semaphore(MAX_PARALLEL_SENDS)
            token = templates.DISPLAY_TZ.set(str(cfg.get("timezone") or "UTC"))
            # [severity] the admin option, only while the feature is ON
            sev_token = templates.SUBJECT_SEVERITY.set(
                bool(cfg.get("severity_in_subject")) and bool(cfg.get("_severity_on"))
            )
            try:
                # [grouping] one channel's messages of this pass go out one after the other in
                # the job order (claimed rows in the claim order, released rows, incident
                # messages): a user never gets them shuffled; channels are sent concurrently
                by_channel: dict[int, list[tuple[tuple[Any, ...], Any]]] = {}
                for k, j in jobs.items():
                    by_channel.setdefault(int(j[0]["id"]), []).append((k, j))

                async def one_channel(items: list[tuple[tuple[Any, ...], Any]]) -> None:
                    async with sem:
                        for key, (channel, payload, r) in items:
                            rec = None if isinstance(r, _IncRef) else receipts
                            results[key] = await self._send_one(
                                channel, payload, cfg, r, rec, key, sl.attempts
                            )

                await asyncio.gather(*(one_channel(v) for _, v in sorted(by_channel.items())))
            finally:
                templates.SUBJECT_SEVERITY.reset(sev_token)
                templates.DISPLAY_TZ.reset(token)
            for key, ok in results.items():
                self._sent[key] = ok
            for ckey, mkeys in run_jobs.items():  # [backup-report] the members share the result
                for mk in mkeys:
                    self._sent[mk] = bool(results.get(ckey, self._sent.get(ckey, False)))
            while len(self._sent) > 20000:
                self._sent.popitem(last=False)
        for p in plans:
            for s in p.sends:
                s.ok = [cid for cid, key in s.keys.items() if self._sent.get(key, False)]
        for isend in isends or []:
            isend.ok = [cid for cid, key in isend.keys.items() if self._sent.get(key, False)]
        ai = getattr(self.rt, "ai_features", None)  # [3b] AI notes after the send (§ 14.8.3)
        if ai is not None and receipts:
            try:
                ai.after_alert_sends(plans, rows, channels, receipts)
            except Exception:  # noqa: BLE001 - the alert is already delivered
                log.exception("Queuing AI notes failed")

    def _run_report_jobs(
        self,
        agg: dict[tuple[int, int, str, int], list[tuple[Any, ...]]],
        jobs: dict[tuple[Any, ...], tuple[dict[str, Any], dict[str, Any], Any]],
        channels: dict[int, dict[str, Any]],
        cfg: dict[str, Any],
        sl: _SendLog,
    ) -> dict[tuple[Any, ...], list[tuple[Any, ...]]]:
        """[backup-report] One job per (run, rule, stage, channel) with 2+ devices (one device:
        its own message). Returns combined key -> member keys."""
        from netmon.alerts import backup_report

        out: dict[tuple[Any, ...], list[tuple[Any, ...]]] = {}
        for (run_id, rule_id, base, cid), group in agg.items():
            if len(group) == 1:
                key, _p, s, r = group[0]
                jobs[key] = (channels[cid], s.payload, r)
                continue
            stage = "backup_run_report" if base == "problem" else "backup_run_recovery"
            ckey = ("backup_run", run_id, rule_id, stage, cid)
            mkeys = [m[0] for m in group]
            out[ckey] = mkeys
            first = group[0][3]
            payload = backup_report.build_payload(
                [(m[3], m[2].payload) for m in group],
                stage=stage,
                run=(cfg.get("_runs") or {}).get(run_id),
                status=cfg.get("_cb_status") or {},
                rule=(rule_id, str(first.rule_name)),
                public_base_url=cfg.get("public_base_url"),
                now=sl.now,
                sev_on=bool(cfg.get("_severity_on")),
            )
            sl.run_report(ckey, group, payload, cfg)
            if ckey in self._sent:
                continue  # already attempted by this process: the members share its result
            jobs[ckey] = (channels[cid], payload, _RunRef())
        return out

    async def _send_one(
        self,
        channel: dict[str, Any],
        payload: dict[str, Any],
        cfg: dict[str, Any],
        r: Any,
        receipts: dict[tuple[Any, ...], Any] | None = None,
        key: tuple[Any, ...] | None = None,
        attempts: dict[tuple[Any, ...], tuple[datetime, nlog_svc.Attempt]] | None = None,
    ) -> bool:
        started = self.rt.clock.now()
        att = await nlog_svc.attempt(
            self.sender, channel, payload, cfg["smtp"], cfg["default_language"]
        )
        if attempts is not None and key is not None:  # [notif-log]
            attempts[key] = (started, att)
        if att.ok:
            if receipts is not None and key is not None:
                receipts[key] = att.receipt
            return True
        exc = att.exc
        log.warning("Notification via %s failed: %s", channel["name"], exc)
        extra = {"incident_id": r.incident_id} if isinstance(r, _IncRef) else {}
        await events_svc.write_notification_event(
            self.rt,
            nlog_svc.failure_event_text(
                channel["name"],
                str(exc) or type(exc).__name__,
                nlog_svc.channel_secrets(channel.get("config"), cfg.get("smtp")),
            ),
            sensor_id=r.sensor_id,
            device_id=r.device_id,
            group_id=r.gid,
            sensor_name=r.sname,
            device_name=r.dname,
            time=self.rt.clock.now(),
            **extra,
        )
        return False

    # ---------------------------------------------------------------- [grouping]
    async def members_changed(self, device_ids: list[int] | None = None) -> None:
        """A rule or a sensor was deleted: the notified incidents (of the devices) evaluate
        their members again now (a member without rows is dropped; no members -> closed)."""
        now = self.rt.clock.now()
        cond = "" if device_ids is None else " AND device_id = ANY(:d)"
        async with self._lock:
            async with self.rt.sessionmaker() as session:
                await session.execute(
                    text(
                        "UPDATE device_incidents SET recovery_check_at = :now, updated_at = now() "
                        "WHERE state IN ('notified','partially_recovered')"  # noqa: S608
                        f"{cond}"
                    ),
                    {"now": now, **({} if device_ids is None else {"d": list(device_ids)})},
                )
                await session.commit()
        self.notify()

    async def grouping_changed(self, device_ids: list[int] | set[int] | None) -> None:
        """The resolved grouping of some devices (None: all) may have changed (global switch,
        group / device override, a move in the tree): collecting incidents of devices whose
        grouping is no longer effective are released at once (decided now, reason
        `grouping_off`); notified ones stop accepting new sensors and run to their end. N, W
        and A changes never touch an existing incident (snapshotted)."""
        from netmon.services import alert_grouping as grouping

        now = self.rt.clock.now()
        changed: set[int] = set()
        async with self._lock:
            async with self.rt.sessionmaker() as session:
                cond = "" if device_ids is None else " AND device_id = ANY(:d)"
                params = {} if device_ids is None else {"d": sorted(set(device_ids))}
                incs = (
                    await session.execute(
                        text(
                            "SELECT id, device_id, state, accepting, decide_at "
                            "FROM device_incidents WHERE state IN ('open','growing','notified',"
                            f"'partially_recovered'){cond} ORDER BY id FOR UPDATE"  # noqa: S608
                        ),
                        params,
                    )
                ).all()
                if incs:
                    cfg = await settings_svc.get_all(session)
                    eff = await grouping.effective(
                        session, {int(i.device_id) for i in incs}, grouping.glob_of(cfg)
                    )
                    for i in incs:
                        e = eff.get(int(i.device_id))
                        if e is not None and e.effective:
                            continue
                        if i.state in ("open", "growing"):
                            if i.decide_at is None or i.decide_at > now:
                                await session.execute(
                                    text(
                                        "UPDATE device_incidents SET decide_at = :now, "
                                        "updated_at = now() WHERE id = :i"
                                    ),
                                    {"now": now, "i": i.id},
                                )
                                changed.add(int(i.id))
                        elif i.accepting:
                            await session.execute(
                                text(
                                    "UPDATE device_incidents SET accepting = false, "
                                    "updated_at = now() WHERE id = :i"
                                ),
                                {"i": i.id},
                            )
                            changed.add(int(i.id))
                    await session.commit()
        await self._after_commit(None, changed)
        if changed:
            self.notify()


class _IncRef:
    """The `r` of a job of an incident send (failure event fields)."""

    def __init__(self, s: incidents.IncSend) -> None:
        self.incident_id = s.incident_id
        self.sensor_id = None
        self.sname = None
        self.device_id = s.device_id
        self.dname = (s.names or {}).get("device_name")
        self.gid = (s.names or {}).get("group_id")


class _RunRef:
    """[backup-report] The `r` of a run report job (failure event fields)."""

    sensor_id = None
    sname = None
    device_id = None
    dname = None
    gid = None


class _SendLog:
    """[notif-log] The log rows of one pass's send phase: channel-level skips found while the
    jobs are built, and one `sent` / `failed` row per attempt (written with the results)."""

    def __init__(self, chinfo: dict[int, tuple[str, str, bool]], now: datetime) -> None:
        self.chinfo = chinfo
        self.now = now
        self.skips: list[nlog_svc.Entry] = []
        self.attempts: dict[tuple[Any, ...], tuple[datetime, nlog_svc.Attempt]] = {}
        self.owner: dict[tuple[Any, ...], tuple[str, Any, Any, Any]] = {}

    def missing(self, cid: int) -> str:
        return "channel_disabled" if int(cid) in self.chinfo else "channel_deleted"

    def _chan(self, cid: int, channels: dict[int, dict[str, Any]] | None = None) -> dict[str, Any]:
        if channels is not None and cid in channels:
            return nlog_svc.channel_ref(channels[cid])
        info = self.chinfo.get(int(cid))
        return {
            "channel_id": int(cid),
            "channel_name": info[0] if info else None,
            "channel_type": info[1] if info else None,
        }

    @staticmethod
    def _row(r: Any, s: _Send, cfg: dict[str, Any]) -> dict[str, Any]:
        out = nlog_svc.row_ref(r, bool(cfg.get("_severity_on")))
        out.update({k: v for k, v in nlog_svc.payload_fields(s.payload).items() if v is not None})
        out["incident_id"] = nlog_svc._int(getattr(r, "incident_id", None))
        return out

    @staticmethod
    def _inc(isend: incidents.IncSend, cid: int) -> dict[str, Any]:
        payload = isend.payloads.get(cid) or {}
        inc = payload.get("incident") or {}
        sids = isend.routed_members.get(cid) or [int(x["id"]) for x in inc.get("sensors") or []]
        detail = {
            "sensor_count": inc.get("sensor_count", len(sids)),
            "sensor_ids": list(sids)[: nlog_svc.MAX_IDS],
            "rules": list(inc.get("rules") or [])[:20],
        }
        return {
            "device_id": int(isend.device_id),
            "device_name": (isend.names or {}).get("device_name"),
            "incident_id": int(isend.incident_id),
            **nlog_svc.payload_fields(payload),
            "detail": detail,
        }

    def skip_row(
        self, r: Any, s: _Send, cid: int, reason: str, cfg: dict[str, Any], **detail: Any
    ) -> None:
        d = {**(s.detail or {}), **{k: v for k, v in detail.items() if v is not None}}
        self.skips.append(
            nlog_svc.Entry(
                time=self.now,
                outcome="skipped",
                stage=s.stage.split(":", 1)[0],
                reason=reason,
                **self._chan(cid),
                **self._row(r, s, cfg),
                detail=d or None,
            )
        )

    def run_report(
        self,
        ckey: tuple[Any, ...],
        group: list[tuple[Any, ...]],
        payload: dict[str, Any],
        cfg: dict[str, Any],
    ) -> None:
        """[backup-report] the members' rows (`in_backup_run_report`) and the report's owner."""
        cid = int(ckey[-1])
        run_id, stage = int(ckey[1]), str(ckey[3])
        for _key, _p, s, r in group:
            self.skip_row(r, s, cid, "in_backup_run_report", cfg, run_id=run_id, report=stage)
        self.owner[ckey] = ("run", payload, group, None)

    def skip_incident(
        self, isend: incidents.IncSend, cid: int, reason: str, cfg: dict[str, Any], **detail: Any
    ) -> None:
        f = self._inc(isend, cid)
        f["detail"] = {**f["detail"], **detail}
        self.skips.append(
            nlog_svc.Entry(
                time=self.now,
                outcome="skipped",
                stage=isend.stage,
                reason=reason,
                **self._chan(cid),
                **f,
            )
        )

    def entries(
        self,
        plans: list[_Plan],
        rows: list[Any],
        isends: list[incidents.IncSend] | None,
        channels: dict[int, dict[str, Any]],
        cfg: dict[str, Any],
    ) -> list[nlog_svc.Entry]:
        out = list(self.skips)
        smtp = cfg.get("smtp") or {}
        for key, (kind, a, b, r) in self.owner.items():
            got = self.attempts.get(key)
            if got is None:
                continue
            started, att = got
            cid = int(key[-1])
            secrets = nlog_svc.channel_secrets((channels.get(cid) or {}).get("config"), smtp)
            fields = att.fields(secrets)
            if kind == "plan":
                s = b
                base = self._row(r, s, cfg)
                stage = s.stage.split(":", 1)[0]
                detail = dict(s.detail or {})
            elif kind == "run":  # [backup-report] one row per (rule, channel) report
                payload, group = a, b
                first = group[0][3]
                base = {
                    "rule_id": int(first.rule_id),
                    "rule_name": first.rule_name,
                    **nlog_svc.payload_fields(payload),
                }
                stage = str(payload["stage"])
                detail = {
                    "run_id": (payload.get("run") or {}).get("id"),
                    "device_count": payload.get("count"),
                    "attempted": (payload.get("run") or {}).get("attempted"),
                    "device_ids": [d["id"] for d in payload.get("devices") or []][
                        : nlog_svc.MAX_IDS
                    ],
                    "sensor_ids": [int(m[3].sensor_id) for m in group][: nlog_svc.MAX_IDS],
                    "reasons": {x["code"]: x["count"] for x in payload.get("reasons") or []},
                }
            else:
                isend = a
                base = self._inc(isend, cid)
                detail = base.pop("detail")
                stage = isend.stage
            if isinstance(att.receipt, dict) and att.receipt.get("subject"):
                detail["subject"] = str(att.receipt["subject"])[:200]
            out.append(
                nlog_svc.Entry(
                    time=started,
                    stage=stage,
                    **self._chan(cid, channels),
                    **base,
                    **fields,
                    detail=detail or None,
                )
            )
        return out


def _ungrouped(r: Any) -> bool:
    """A row of a sensor type that per-device grouping never holds, collects, joins or counts
    (`alert_grouping.UNGROUPED_TYPES`: config_backup)."""
    from netmon.services.alert_grouping import UNGROUPED_TYPES

    return getattr(r, "stype", None) in UNGROUPED_TYPES


def _in_run(r: Any) -> bool:
    """[backup-report] A config_backup row whose notification belongs to a run report."""
    return getattr(r, "backup_run_id", None) is not None and getattr(r, "stype", None) == (
        "config_backup"
    )


async def _run_meta(session: Any, run_ids: list[int], rows: list[Any]) -> dict[str, Any]:
    runs = {
        int(x.id): dict(x._mapping)
        for x in await session.execute(
            text(
                "SELECT id, kind, started_at, ended_at, device_count, attempted, failed "
                "FROM config_backup_runs WHERE id = ANY(:i)"
            ),
            {"i": run_ids},
        )
    }
    dids = sorted({int(r.device_id) for r in rows if _in_run(r)})
    status = {
        int(x.device_id): (x.last_error, x.last_message)
        for x in await session.execute(
            text(
                "SELECT device_id, last_error, last_message FROM config_backup_status "
                "WHERE device_id = ANY(:d)"
            ),
            {"d": dids},
        )
    }
    return {"_runs": runs, "_cb_status": status}


def _problem_branch(r: Any, now: datetime, in_maint: bool, in_flap: bool) -> str | None:
    """Which branch of step 1 a due problem row takes: `inactive`, `acked`, `maint`, `flap`
    or `send` (None: not a due problem)."""
    if r.status not in PROBLEM or r.due_at is None or r.due_at > now:
        return None
    if getattr(r, "incident_hold", False):
        return None
    if not _active(r.rule_enabled, r.on_statuses, r.rule_covers, r):
        return "inactive"
    if r.ack_at is not None:
        return "acked"
    if in_maint:
        return "maint"
    if in_flap:
        return "flap"
    return "send"


STAGE_LABELS = {"escalation": "ESCALATION", "reminder": "REMINDER", "recovery": "RECOVERED"}


async def _notification_sent_events(
    session: Any,
    plans: list[_Plan],
    rows: list[Any],
    channels: dict[int, dict[str, Any]],
    now: datetime,
    *,
    alive: set[int] | None = None,
    alive_sensors: set[int] | None = None,
) -> list[Any]:
    """[2b-3] One `notification_sent` event per successful send stage per rule (the device
    timeline needs them). `alive` / `alive_sensors`: the devices / sensors locked by the
    caller (None: no filter); a deleted device or sensor gets no event."""
    out = []
    for p, r in zip(plans, rows, strict=True):
        if alive is not None and int(r.device_id) not in alive:
            continue
        if alive_sensors is not None and int(r.sensor_id) not in alive_sensors:
            continue
        for snd in p.sends:
            if not snd.ok:
                continue
            stage = snd.stage.split(":", 1)[0]
            payload = snd.payload
            label = STAGE_LABELS.get(stage) or str(payload.get("new_status") or "").upper()
            names = ", ".join(channels[c]["name"] for c in snd.ok if c in channels)
            msg = f'Sent {label} to {names} (rule "{r.rule_name}")'
            out.append(
                await events_svc.add_event(
                    session,
                    "notification_sent",
                    msg[:1000],
                    time=now,
                    sensor_id=r.sensor_id,
                    device_id=r.device_id,
                    group_id=r.gid,
                    sensor_name=r.sname,
                    device_name=r.dname,
                    old_status=payload.get("old_status"),
                    new_status=payload.get("new_status"),
                    severity=payload.get("severity"),  # [severity] null while OFF
                )
            )
    return out


def _active(enabled: bool, on_statuses: Any, covers: Any, r: Any) -> bool:
    """Still active: the rule is enabled and matches the sensor (`covers`: its scope covers
    the sensor now, [scope]), and the sensor's current status is down/warning and in the
    rule's statuses."""
    return (
        bool(enabled)
        and bool(covers)
        and r.sensor_status in PROBLEM
        and r.sensor_status in list(on_statuses or [])
    )


async def _apply_state(session: Any, p: _Plan) -> None:
    """Before sending (under the lock): the planned state changes (due columns, deletes,
    escalated_at, reminder count). The send results are recorded by _apply_results."""
    key = {"r": p.rule_id, "s": p.sensor_id}
    if p.delete:
        await session.execute(
            text("DELETE FROM alert_state WHERE rule_id = :r AND sensor_id = :s"), key
        )
        return
    sets = dict(p.updates)
    reminders = sum(1 for s in p.sends if s.stage.startswith("reminder"))
    clauses = [f"{k} = :{k}" for k in sets]
    params: dict[str, Any] = {**key, **sets}
    if reminders:
        clauses.append("reminders_sent = reminders_sent + :rem")
        params["rem"] = reminders
    if not clauses:
        return
    clauses.append("updated_at = now()")
    await session.execute(
        text(
            f"UPDATE alert_state SET {', '.join(clauses)} "  # noqa: S608 - fixed column names
            "WHERE rule_id = :r AND sensor_id = :s"
        ),
        params,
    )


async def _apply_results(session: Any, p: _Plan, now: datetime) -> None:
    """After sending: successful channels join notified_channel_ids (the row may have moved
    on meanwhile, e.g. to `up`: its recovery then reaches these channels too)."""
    if p.delete:
        return
    key = {"r": p.rule_id, "s": p.sensor_id}
    if p.delete_after:
        # the recovery was sent; unless a new problem replaced the row meanwhile
        await session.execute(
            text(
                "DELETE FROM alert_state WHERE rule_id = :r AND sensor_id = :s "
                "AND status = 'up' AND event_id IS NOT DISTINCT FROM CAST(:eid AS bigint)"
            ),
            {**key, "eid": p.event_id},
        )
        await session.execute(
            text(
                "UPDATE alert_state SET sending_since = NULL WHERE rule_id = :r AND sensor_id = :s"
            ),
            key,
        )
        return
    added: list[int] = []
    primary = False
    for s in p.sends:
        if not s.ok:
            continue
        added += s.ok
        primary = primary or s.stage.startswith("problem")
    if not p.sends:
        return
    clauses = ["sending_since = NULL"]
    params: dict[str, Any] = {**key, "added": sorted(set(added))}
    if added:
        clauses.append(
            "notified_channel_ids = ARRAY(SELECT DISTINCT x FROM "
            "unnest(notified_channel_ids || CAST(:added AS integer[])) x ORDER BY x)"
        )
    if primary:
        # only for the same problem (a new problem may have replaced the row meanwhile)
        clauses.append(
            "primary_sent_at = CASE WHEN event_id IS NOT DISTINCT FROM CAST(:eid AS bigint) "
            "THEN COALESCE(primary_sent_at, :now) ELSE primary_sent_at END"
        )
        params["now"] = now
        params["eid"] = p.event_id
    if not clauses:
        return
    clauses.append("updated_at = now()")
    await session.execute(
        text(
            f"UPDATE alert_state SET {', '.join(clauses)} "  # noqa: S608 - fixed column names
            "WHERE rule_id = :r AND sensor_id = :s"
        ),
        params,
    )


async def _lock_suppressed(session: Any, where: str, params: dict[str, Any]) -> list[Any]:
    """[1.9] The suppressed rows a "left maintenance" / "left flapping" pass re-arms (`where`
    on `alert_state s`), locked in the order of services.sensors.lock_device_roots: their
    devices (with the groups) FOR KEY SHARE, their sensors FOR KEY SHARE (ascending ids), then
    the rows FOR UPDATE in ascending (rule_id, sensor_id). Before 1.9 the rows were locked
    first, in the plan's order, and a `DELETE devices` cascading over the same rows in its own
    order (sensor by sensor) deadlocked with the pass. The engine's own writers are serialized
    by its in-process lock, so the candidates cannot change between the two statements; a row
    of a device / sensor deleted meanwhile is skipped (it is gone)."""
    from netmon.services.sensors import lock_device_roots, lock_sensor_keys

    cand = (
        await session.execute(
            text(
                "SELECT DISTINCT s.sensor_id, se.device_id FROM alert_state s "  # noqa: S608
                f"JOIN sensors se ON se.id = s.sensor_id WHERE {where}"
            ),
            params,
        )
    ).all()
    if not cand:
        return []
    devices = await lock_device_roots(session, {int(c.device_id) for c in cand})
    sensors = await lock_sensor_keys(
        session, [int(c.sensor_id) for c in cand if c.device_id in devices]
    )
    if not sensors:
        return []
    return list(
        (
            await session.execute(
                text(
                    "SELECT s.rule_id, s.sensor_id, s.due_at, s.escalated_at, "  # noqa: S608
                    "s.escalation_due_at, s.primary_sent_at, se.status AS sensor_status, "
                    "se.ack_at, se.device_id, r.enabled, r.on_statuses, "
                    "(r.scope_mode = 'all' OR alert_rule_covers(r.id, s.sensor_id)) "
                    "AS rule_covers, r.escalation_after_s, "
                    "r.escalation_channel_ids FROM alert_state s "
                    "JOIN sensors se ON se.id = s.sensor_id "
                    "JOIN alert_rules r ON r.id = s.rule_id "
                    f"WHERE {where} AND s.sensor_id = ANY(:locked_sensors) "
                    "ORDER BY s.rule_id, s.sensor_id FOR UPDATE OF s"
                ),
                {**params, "locked_sensors": sorted(sensors)},
            )
        ).all()
    )


async def apply_event(
    session: Any,
    event: dict[str, Any],
    t: datetime,
    *,
    min_due: datetime | None = None,
    hold_log: holds.HoldLog | None = None,
    parent_name: str | None = None,
    notif: list[nlog_svc.Entry] | None = None,
    unmatched: bool = True,
    backup_run: tuple[int, datetime] | None = None,
) -> set[int]:
    """The `status_change` table of docs/data-model.md: upsert/suspend/delete the sensor's
    alert_state rows for event E (sensor X, new status S, time t).

    A row whose notification is being sent right now (`sending_since`, younger than
    SENDING_STALE_S) counts as notified. `min_due`: a new problem is not due before this
    (a child waiting for its parent's re-check).

    [grouping] Also the hold bookkeeping (`rule_delay` / `dependency`, `notification_held`
    events through `hold_log`; never a send decision), the held rows of a collecting device
    incident (a change within the problem keeps them held), the recovery evaluation of member
    incidents (G5) and the "no longer answers at all" update trigger (G6). Returns the ids of
    the device incidents it changed (WS)."""
    sid = event["sensor_id"]
    status = event["new_status"]
    eid = event.get("id")
    # [severity] stored with the event while the feature is ON (NULL otherwise: then a rule's
    # `severities` are not looked at, the matching is exactly as before)
    severity = event.get("severity")
    rows = {
        r.rule_id: r
        for r in (
            await session.execute(
                text(
                    "SELECT s.rule_id, s.status, cardinality(s.notified_channel_ids) AS n, "
                    "s.due_at, s.primary_sent_at, s.backup_run_id, "
                    "s.escalated_at, s.escalation_due_at, s.problem_since, s.sending_since, "
                    "s.incident_id, s.incident_hold, s.hold_reason, s.hold_since, "
                    "r.name AS rule_name, "
                    "r.enabled, r.on_statuses, r.delay_s, r.escalation_after_s, "
                    "r.escalation_channel_ids FROM alert_state s "
                    "JOIN alert_rules r ON r.id = s.rule_id WHERE s.sensor_id = :s "
                    "ORDER BY s.rule_id FOR UPDATE OF s"  # [1.9] ascending primary key
                ),
                {"s": sid},
            )
        ).all()
    }
    changed = await _incident_hooks(session, event, t, rows, min_due)
    old = event.get("old_status")

    def skip(reason: str, stage: str, rule: Any = None, **detail: Any) -> None:
        """[notif-log] a decision not to send, buffered (written with the next pass)."""
        if notif is None:
            return
        notif.append(
            nlog_svc.Entry(
                time=t,
                outcome="skipped",
                stage=stage,
                reason=reason,
                rule_id=int(rule[0]) if rule else None,
                rule_name=str(rule[1]) if rule else None,
                sensor_id=int(sid),
                sensor_name=event.get("sensor_name"),
                device_id=event.get("device_id"),
                device_name=event.get("device_name"),
                old_status=old,
                new_status=status,
                severity=severity,
                event_id=eid,
                detail={k: v for k, v in detail.items() if v is not None} or None,
            )
        )

    async def covering() -> list[Any]:
        """Every rule whose scope covers the sensor (enabled or not)."""
        return list(
            (
                await session.execute(
                    text(
                        "SELECT id, name, enabled, on_statuses, severities, delay_s, "
                        "escalation_after_s, escalation_channel_ids FROM alert_rules "
                        "WHERE scope_mode = 'all' OR alert_rule_covers(id, :s) ORDER BY id"
                    ),
                    {"s": sid},
                )
            ).all()
        )

    def held(rule: Any, reason: str, until: datetime) -> None:
        if hold_log is not None:
            hold_log.add(
                sensor_id=int(sid),
                device_id=event.get("device_id"),
                group_id=event.get("group_id"),
                sensor_name=event.get("sensor_name"),
                device_name=event.get("device_name"),
                status=status,
                severity=severity,
                reason=reason,
                until=until,
                cause_event_id=eid,
                rule=(int(rule.id), str(rule.name), int(rule.delay_s or 0)),
                parent_name=parent_name,
            )

    if status in PROBLEM:
        # [notif-log] every covering rule in one query (was: only the matching ones); the
        # matching is the same as the former SQL filter: enabled, the status in on_statuses,
        # no severity / no severity filter / the severity listed
        rules = []
        cover = await covering()
        for rule in cover:
            if not rule.enabled:
                skip("rule_disabled", "problem", (rule.id, rule.name))
            elif status not in list(rule.on_statuses or []):
                skip(
                    "status_not_in_rule",
                    "problem",
                    (rule.id, rule.name),
                    rule_statuses=list(rule.on_statuses or []),
                )
            elif (
                severity is not None
                and list(rule.severities or [])
                and severity not in list(rule.severities or [])
            ):
                skip(
                    "severity_filtered",
                    "problem",
                    (rule.id, rule.name),
                    rule_severities=list(rule.severities or []),
                )
            else:
                rules.append(rule)
        if not cover and unmatched and old not in PROBLEM:
            skip("no_matching_rule", "problem")
        matching = set()
        for rule in rules:
            matching.add(rule.id)
            due = t + timedelta(seconds=int(rule.delay_s or 0))
            row = rows.get(rule.id)
            if row is None or row.status not in PROBLEM:
                reason = "rule_delay" if int(rule.delay_s or 0) > 0 else None
                if min_due is not None and due < min_due:
                    due = min_due
                    reason = "dependency"
                if not holds.ENABLED:
                    reason = None
                esc = None
                if rule.escalation_after_s and list(rule.escalation_channel_ids or []):
                    esc = t + timedelta(seconds=int(rule.escalation_after_s))
                run_id = None
                if backup_run is not None:  # [backup-report] held for the run report
                    run_id, deadline = backup_run
                    due, reason = max(due, deadline), "backup_run"
                    if esc is not None:
                        esc = max(esc, deadline)
                await session.execute(
                    text(
                        """
                        INSERT INTO alert_state (rule_id, sensor_id, status, event_id,
                            problem_since, due_at, escalation_due_at, severity,
                            hold_reason, hold_since, hold_until, backup_run_id)
                        VALUES (:r, :s, :st, :e, :t, :due, :esc, :sev, :hr, :hs, :hu, :br)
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
                            backup_run_id = EXCLUDED.backup_run_id,
                            updated_at = now()
                        """
                    ),
                    {
                        "r": rule.id,
                        "s": sid,
                        "st": status,
                        "e": eid,
                        "t": t,
                        "due": due,
                        "esc": esc,
                        "sev": severity,
                        "hr": reason,
                        "hs": t if reason else None,
                        "hu": due if reason else None,
                        "br": run_id,
                    },
                )
                if reason == "backup_run":
                    if hold_log is not None:
                        hold_log.touch(sid, event.get("device_id"))
                elif reason is not None:
                    held(rule, reason, due)
                elif row is not None and row.hold_reason is not None and hold_log is not None:
                    hold_log.touch(sid, event.get("device_id"))
            elif row.incident_hold or row.hold_reason == "backup_run":
                # [grouping] held for a collecting incident ([backup-report] or for the run
                # report): stays held (the decision sends it
                # with the current status); the hold columns are unchanged
                await session.execute(
                    text(
                        "UPDATE alert_state SET status = :st, event_id = :e, "
                        "severity = :sev, updated_at = now() "
                        "WHERE rule_id = :r AND sensor_id = :s"
                    ),
                    {"r": rule.id, "s": sid, "st": status, "e": eid, "sev": severity},
                )
            else:
                # change within the problem; an escalation lost while the status did not
                # match the rule is re-armed (measured from problem_since)
                esc = None
                if (
                    row.escalated_at is None
                    and row.escalation_due_at is None
                    and rule.escalation_after_s
                    and list(rule.escalation_channel_ids or [])
                ):
                    esc = max(
                        row.problem_since + timedelta(seconds=int(rule.escalation_after_s)), t
                    )
                reason = "rule_delay" if int(rule.delay_s or 0) > 0 and holds.ENABLED else None
                hold_sql = ""
                hold_params: dict[str, Any] = {}
                if holds.ENABLED:
                    hold_sql = ", hold_reason = :hr, hold_since = :hs, hold_until = :hu"
                    hold_params = {
                        "hr": reason,
                        "hs": (row.hold_since if row.hold_reason == reason else t)
                        if reason
                        else None,
                        "hu": due if reason else None,
                    }
                await session.execute(
                    text(
                        "UPDATE alert_state SET status = :st, event_id = :e, due_at = :due, "
                        "escalation_due_at = COALESCE(:esc, escalation_due_at), "
                        f"severity = :sev{hold_sql}, "  # noqa: S608 - fixed column names
                        "updated_at = now() WHERE rule_id = :r AND sensor_id = :s"
                    ),
                    {
                        "r": rule.id,
                        "s": sid,
                        "st": status,
                        "e": eid,
                        "due": due,
                        "esc": esc,
                        "sev": severity,
                        **hold_params,
                    },
                )
                if reason is not None and row.hold_reason != reason:
                    held(rule, reason, due)
                elif reason is None and row.hold_reason is not None and hold_log is not None:
                    hold_log.touch(sid, event.get("device_id"))
        for rid in rows:
            if rid not in matching:
                await session.execute(
                    text(
                        "UPDATE alert_state SET due_at = NULL, incident_hold = false, "
                        f"{_HOLD_CLEAR}updated_at = now() "  # noqa: S608
                        "WHERE rule_id = :r AND sensor_id = :s"
                    ),
                    {"r": rid, "s": sid},
                )
                if rows[rid].hold_reason is not None and hold_log is not None:
                    hold_log.touch(sid, event.get("device_id"))
        return changed | await recount_collecting(session, rows)
    if notif is not None and not rows:
        # [notif-log] no row: no rule handled the problem. A recovery from a problem without
        # any covering rule is `no_matching_rule`; a child that becomes unreachable because
        # its parent is down is `dependency_parent_down` for every rule that would notify DOWN
        if status == "up" and old in PROBLEM and unmatched and not await covering():
            skip("no_matching_rule", "recovery")
        elif status == "unreachable" and old != "unreachable":
            for rule in await covering():
                if rule.enabled and "down" in list(rule.on_statuses or []):
                    skip(
                        "dependency_parent_down",
                        "problem",
                        (rule.id, rule.name),
                        parent=parent_name,
                    )
    for rid, row in rows.items():
        key = {"r": rid, "s": sid}
        ref = (rid, row.rule_name)
        if row.hold_reason is not None and hold_log is not None:
            hold_log.touch(sid, event.get("device_id"))
        sending = row.sending_since is not None and row.sending_since > t - timedelta(
            seconds=SENDING_STALE_S
        )
        if status == "unreachable" and row.status in PROBLEM and not row.n and not sending:
            # [notif-log] the problem was never sent (e.g. held for the parent's re-check)
            skip("dependency_parent_down", "problem", ref, parent=parent_name)
        if not row.n and not sending:
            if status == "up" and row.status in PROBLEM:
                # [notif-log] the problem was never sent, so neither is its recovery
                if row.incident_hold:
                    skip(
                        "held_by_grouping",
                        "recovery",
                        ref,
                        incident_id=row.incident_id,
                        ended="recovered_before_decision",
                    )
                elif row.due_at is not None and row.due_at > t and row.primary_sent_at is None:
                    skip("delay_not_elapsed_then_recovered", "recovery", ref, until=iso(row.due_at))
                else:
                    skip("problem_not_notified", "recovery", ref)
            await session.execute(
                text("DELETE FROM alert_state WHERE rule_id = :r AND sensor_id = :s"), key
            )
        elif (
            status == "up"
            and backup_run is not None
            and row.enabled
            and "up" in list(row.on_statuses or [])
        ):
            # [backup-report] the recovery joins the run's report (held until the run ends)
            run_id, deadline = backup_run
            await session.execute(
                text(
                    "UPDATE alert_state SET status = 'up', event_id = :e, due_at = :due, "
                    "escalation_due_at = NULL, next_reminder_at = NULL, "
                    "maintenance_suppressed = false, incident_hold = false, "
                    "hold_reason = 'backup_run', hold_since = :t, hold_until = :due, "
                    "backup_run_id = :br, updated_at = now() "
                    "WHERE rule_id = :r AND sensor_id = :s"
                ),
                {
                    **key,
                    "e": eid,
                    "t": t,
                    "due": max(t + timedelta(seconds=int(row.delay_s or 0)), deadline),
                    "br": run_id,
                },
            )
        elif status == "up":
            if not (row.enabled and "up" in list(row.on_statuses or [])):
                skip(  # [notif-log] the problem was sent; its recovery is not
                    "rule_disabled" if not row.enabled else "status_not_in_rule",
                    "recovery",
                    ref,
                    rule_statuses=None if not row.enabled else list(row.on_statuses or []),
                )
            if row.enabled and "up" in list(row.on_statuses or []):
                await session.execute(
                    text(
                        # problem_since keeps the start of the problem (recovery payloads)
                        "UPDATE alert_state SET status = 'up', event_id = :e, "
                        "due_at = :due, escalation_due_at = NULL, next_reminder_at = NULL, "
                        "maintenance_suppressed = false, incident_hold = false, "
                        f"{_HOLD_CLEAR}updated_at = now() "  # noqa: S608
                        "WHERE rule_id = :r AND sensor_id = :s"
                    ),
                    {
                        **key,
                        "e": eid,
                        "due": t + timedelta(seconds=int(row.delay_s or 0)),
                    },
                )
            else:
                await session.execute(
                    text("DELETE FROM alert_state WHERE rule_id = :r AND sensor_id = :s"), key
                )
        else:  # unreachable / paused / unknown
            await session.execute(
                text(
                    "UPDATE alert_state SET status = 'suspended', due_at = NULL, "
                    "escalation_due_at = NULL, next_reminder_at = NULL, incident_hold = false, "
                    f"{_HOLD_CLEAR}updated_at = now() "  # noqa: S608
                    "WHERE rule_id = :r AND sensor_id = :s"
                ),
                key,
            )
    return changed | await recount_collecting(session, rows)


async def recount_collecting(
    session: Any, rows: dict[int, Any] | None = None, *, incident_ids: set[int] | None = None
) -> set[int]:
    """[grouping] A collecting incident is `growing` while at least N members are counted
    and falls back to `open` when members leave (recovered, acknowledged, deleted)."""
    ids = set(incident_ids or set())
    for r in (rows or {}).values():
        if getattr(r, "incident_id", None) is not None:
            ids.add(int(r.incident_id))
    if not ids:
        return set()
    res = await session.execute(
        text(
            """
            UPDATE device_incidents i SET state = x.st, updated_at = now()
            FROM (
                SELECT i2.id, CASE WHEN (
                    SELECT count(DISTINCT s.sensor_id) FROM alert_state s
                    JOIN sensors se ON se.id = s.sensor_id
                    JOIN alert_rules r ON r.id = s.rule_id
                    WHERE s.incident_id = i2.id AND s.status IN ('down','warning')
                      AND se.status IN ('down','warning') AND se.ack_at IS NULL
                      AND r.enabled AND se.status = ANY(r.on_statuses)
                ) >= i2.min_sensors THEN 'growing' ELSE 'open' END AS st
                FROM device_incidents i2
                WHERE i2.id = ANY(:i) AND i2.state IN ('open','growing')
            ) x
            WHERE i.id = x.id AND i.state <> x.st
            RETURNING i.id
            """
        ),
        {"i": sorted(ids)},
    )
    return {int(r[0]) for r in res}


_HOLD_CLEAR = "hold_reason = NULL, hold_since = NULL, hold_until = NULL, "


async def _incident_hooks(
    session: Any,
    event: dict[str, Any],
    t: datetime,
    rows: dict[int, Any],
    min_due: datetime | None,
) -> set[int]:
    """[grouping] G5: any status change of a member of a notified / partially recovered
    incident schedules its recovery evaluation. G6: a `down` of the device's reachability
    sensor (or the last sensor going down) on a notified "multiple problems" incident
    schedules the update at that sensor's own due time + W."""
    sid = int(event["sensor_id"])
    status = event.get("new_status")
    changed: set[int] = set()
    members = (
        await session.execute(
            text(
                "SELECT i.id, i.recovery_check_at FROM device_incident_members m "
                "JOIN device_incidents i ON i.id = m.incident_id WHERE m.sensor_id = :s "
                "AND i.state IN ('notified','partially_recovered') "
                "AND m.role IN ('immediate','grouped','joined') ORDER BY i.id"
            ),
            {"s": sid},
        )
    ).all()
    for m in members:
        delay = 0
        if status == "up":
            delay = max(
                (
                    int(r.delay_s or 0)
                    for r in rows.values()
                    if r.incident_id == m.id and "up" in list(r.on_statuses or [])
                ),
                default=0,
            )
        at = t + timedelta(seconds=max(delay, 0))
        if m.recovery_check_at is None or at < m.recovery_check_at:
            await session.execute(
                text(
                    "UPDATE device_incidents SET recovery_check_at = :at, updated_at = now() "
                    "WHERE id = :i"
                ),
                {"at": at, "i": m.id},
            )
            changed.add(int(m.id))
    did = event.get("device_id")
    if status != "down" or did is None:
        return changed
    cand = (
        await session.execute(
            text(
                "SELECT id, window_s, accepting, update_due_at FROM device_incidents "
                "WHERE device_id = :d AND state = 'notified' AND update_sent_at IS NULL "
                "AND kind = 'multiple_problems' ORDER BY id"
            ),
            {"d": did},
        )
    ).all()
    if not cand:
        return changed
    from netmon.services import alert_grouping as grouping

    sensors = [
        dict(x._mapping)
        for x in await session.execute(
            text(
                "SELECT s.id, s.type, s.enabled AND d.enabled AS enabled, s.sort_order, s.status "
                "FROM sensors s JOIN devices d ON d.id = s.device_id WHERE s.device_id = :d"
            ),
            {"d": did},
        )
    ]
    reach = grouping.reachability_sensor(sensors)
    is_reach = reach is not None and int(reach["id"]) == sid
    live = grouping.counted_sensors(sensors)
    all_down = len(live) >= 2 and all(s.get("status") == "down" for s in live)
    if not (is_reach or all_down):
        return changed
    delays = (
        await session.execute(
            text(
                "SELECT max(delay_s) FROM alert_rules WHERE enabled "
                "AND (scope_mode = 'all' OR alert_rule_covers(id, :s)) "
                "AND 'down' = ANY(on_statuses)"
            ),
            {"s": sid},
        )
    ).scalar()
    t_ping = t + timedelta(seconds=int(delays or 0))
    if min_due is not None and t_ping < min_due:
        t_ping = min_due
    for i in cand:
        if not i.accepting:
            member = (
                await session.execute(
                    text(
                        "SELECT 1 FROM device_incident_members WHERE incident_id = :i "
                        "AND sensor_id = :s AND role IN ('immediate','grouped','joined')"
                    ),
                    {"i": i.id, "s": int(reach["id"]) if reach else -1},
                )
            ).first()
            if member is None:
                continue
        if i.update_due_at is None:
            await session.execute(
                text(
                    "UPDATE device_incidents SET update_due_at = :at, updated_at = now() "
                    "WHERE id = :i"
                ),
                {"at": t_ping + timedelta(seconds=int(i.window_s)), "i": i.id},
            )
            changed.add(int(i.id))
    return changed


async def _recover_incidents(session: Any, now: datetime) -> int:
    """[grouping] Startup, before the rows: incident messages interrupted by a restart are
    re-armed (a grouped message is decided and sent again as a grouped message)."""
    incs = (
        await session.execute(
            text(
                "SELECT id, state, sending_since, sending_stage, update_sent_at, "
                "partial_sent_at, closed_at, immediate_rule_ids FROM device_incidents "
                "WHERE sending_since IS NOT NULL ORDER BY id FOR UPDATE"
            )
        )
    ).all()
    for i in incs:
        stage = i.sending_stage
        if stage in ("incident_problem", "incident_summary"):
            res = await session.execute(
                text(
                    "UPDATE alert_state SET incident_hold = true, due_at = NULL, "
                    "sending_since = NULL, hold_reason = 'grouping_window', "
                    "hold_since = :now, hold_until = :now, updated_at = now() "
                    "WHERE incident_id = :i AND primary_sent_at IS NULL "
                    "AND status IN ('down','warning') AND NOT (rule_id = ANY(:imm)) "
                    "RETURNING sensor_id"
                ),
                {"i": i.id, "now": now, "imm": list(i.immediate_rule_ids or [])},
            )
            sids = sorted({int(x[0]) for x in res})
            if sids:
                await session.execute(
                    text(
                        "UPDATE device_incident_members SET role = 'held' "
                        "WHERE incident_id = :i AND sensor_id = ANY(:s) AND role = 'grouped'"
                    ),
                    {"i": i.id, "s": sids},
                )
            await session.execute(
                text(
                    "UPDATE device_incidents SET state = 'growing', decide_at = :now, "
                    "notified_at = NULL WHERE id = :i"
                ),
                {"i": i.id, "now": now},
            )
        elif stage == "incident_update":  # (the update only follows "multiple problems")
            await session.execute(
                text(
                    "UPDATE device_incidents SET update_sent_at = NULL, update_due_at = :now, "
                    "kind = 'multiple_problems' WHERE id = :i AND update_sent_at = sending_since"
                ),
                {"i": i.id, "now": now},
            )
        elif stage in ("incident_partial_recovery", "incident_recovery"):
            await session.execute(
                text(
                    """
                    UPDATE device_incidents SET
                        recovery_check_at = :now,
                        state = CASE
                            WHEN state = 'recovered' AND closed_at = sending_since
                            THEN CASE WHEN partial_sent_at IS NOT NULL
                                       AND partial_sent_at <> sending_since
                                      THEN 'partially_recovered' ELSE 'notified' END
                            WHEN state = 'partially_recovered' AND partial_sent_at = sending_since
                            THEN 'notified'
                            ELSE state END,
                        close_reason = CASE WHEN state = 'recovered' AND closed_at = sending_since
                            THEN NULL ELSE close_reason END,
                        closed_at = CASE WHEN state = 'recovered' AND closed_at = sending_since
                            THEN NULL ELSE closed_at END,
                        partial_sent_at = CASE WHEN partial_sent_at = sending_since
                            THEN NULL ELSE partial_sent_at END
                    WHERE id = :i
                    """
                ),
                {"i": i.id, "now": now},
            )
        await session.execute(
            text(
                "UPDATE device_incidents SET sending_since = NULL, sending_stage = NULL, "
                "updated_at = now() WHERE id = :i"
            ),
            {"i": i.id},
        )
    return len(incs)


def _parse(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
