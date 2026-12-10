"""[1.10.0] Poll robustness (owner item ש7; architecture § 20, data-model § [1.10.0] Poll
robustness settings).

Three protections around the network poller, each a setting with a reason (owner rule: no
hard-coded ceilings), ON by default:

1. **Bounded result write.** `poller.processor.persist` sets `lock_timeout` and
   `statement_timeout` for its own transaction (`SET LOCAL` via `set_config(..., true)`), so a
   check whose write meets a lock another transaction holds indefinitely (idle in
   transaction, a stuck bulk delete) gives up instead of hanging. The give-up is logged at
   WARNING, counted (`counters`, shown in `GET /api/infra/load`) and the sensor is released for
   its next run. OFF (`poll_write_timeouts_enabled` false): the write runs exactly as before.
2. **Runs that do not finish** (`Scheduler.stuck()`): a sensor in the scheduler's running set
   longer than its check timeout plus `poll_stuck_margin_s` logs one WARNING per episode, the
   first skipped run of the episode is logged at WARNING (the others at DEBUG, as before), and
   the end of the episode logs one line. OFF (`poll_stuck_watch_enabled` false): DEBUG only,
   `stuck()` is empty.
3. **The "stuck" marker** on a sensor (`stuck_fields`): an enabled, scheduled sensor whose
   last check is older than `sensor_stuck_intervals` x its interval while this process's
   poller has been running at least that long. Additive keys `stuck: true` / `stuck_since`,
   present only while stuck; the status and every other field are unchanged. 0 = OFF.

The settings are cached here (`configure`: at start-up and after `PUT /api/settings`) so the
poller never reads a settings row per check.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from netmon.poller.sensor_types import BINDING_ONLY_SOURCES, PASSIVE_TYPES

log = logging.getLogger("netmon.poller.guard")

# setting key -> default. Reasons: REASONS; ranges: LIMITS (and the schema, SettingsPut).
DEFAULTS: dict[str, Any] = {
    "poll_write_timeouts_enabled": True,
    "poll_write_lock_timeout_ms": 5000,
    "poll_write_statement_timeout_s": 30,
    "poll_stuck_watch_enabled": True,
    "poll_stuck_margin_s": 60,
    "sensor_stuck_intervals": 3,
}
KEYS = tuple(DEFAULTS)
FLAGS = ("poll_write_timeouts_enabled", "poll_stuck_watch_enabled")
# integer key -> (minimum, maximum); `sensor_stuck_intervals` is 0 (OFF) or 2..max
LIMITS: dict[str, tuple[int, int]] = {
    "poll_write_lock_timeout_ms": (100, 600_000),
    "poll_write_statement_timeout_s": (1, 3600),
    "poll_stuck_margin_s": (0, 86_400),
    "sensor_stuck_intervals": (0, 1000),
}
STUCK_INTERVALS_MIN_ON = 2  # 1 interval would mark every sensor whose check is a moment late
REASONS: dict[str, str] = {
    "poll_write_timeouts_enabled": "a check's database write gives up instead of waiting "
    "without end on a lock another transaction holds; the sensor is released and the give-up "
    "counted (protection, ON)",
    "poll_write_lock_timeout_ms": "longest a check's write waits for a row lock; a write "
    "normally takes milliseconds, a longer lock belongs to a stuck or very long transaction",
    "poll_write_statement_timeout_s": "longest one statement of a check's write may run, the "
    "lock wait included",
    "poll_stuck_watch_enabled": "log a warning once when a check runs much longer than its "
    "timeout, and list such checks in the monitoring load (protection, ON)",
    "poll_stuck_margin_s": "time beyond a check's own timeout before its run counts as not "
    "finishing; covers the database write and a busy server",
    "sensor_stuck_intervals": "a sensor not checked for this many of its intervals shows as "
    "stuck (its status is kept); 0 = never shown",
}

# SQLSTATEs of the two give-ups (PostgreSQL appendix A)
SQLSTATE_LOCK = "55P03"  # lock_not_available (lock_timeout)
SQLSTATE_CANCEL = "57014"  # query_canceled (statement_timeout)

# `recent` of `InfraLoad.poll_write_timeouts` counts the give-ups of the monitoring load's window
# (infra.load.WINDOW_MINUTES, the same 5 minutes as its lag figures)
RECENT_MINUTES = 5

UNSCHEDULED = frozenset((*PASSIVE_TYPES, *BINDING_ONLY_SOURCES))


@dataclass
class Config:
    write_timeouts: bool = DEFAULTS["poll_write_timeouts_enabled"]
    lock_timeout_ms: int = DEFAULTS["poll_write_lock_timeout_ms"]
    statement_timeout_s: int = DEFAULTS["poll_write_statement_timeout_s"]
    stuck_watch: bool = DEFAULTS["poll_stuck_watch_enabled"]
    stuck_margin_s: int = DEFAULTS["poll_stuck_margin_s"]
    stuck_intervals: int = DEFAULTS["sensor_stuck_intervals"]


@dataclass
class Counters:
    """Result writes that gave up since the process started (`GET /api/infra/load`)."""

    write_timeouts: int = 0
    lock_timeouts: int = 0
    statement_timeouts: int = 0
    last_at: datetime | None = None
    # minute (epoch // 60) -> give-ups in it; only the last RECENT_MINUTES are kept
    minutes: dict[int, int] = field(default_factory=dict)


_cfg = Config()
counters = Counters()
_poller: dict[str, datetime | None] = {"since": None}


def _int(values: dict[str, Any], key: str) -> int:
    lo, hi = LIMITS[key]
    try:
        v = int(values.get(key, DEFAULTS[key]))
    except (TypeError, ValueError):
        return int(DEFAULTS[key])
    if not lo <= v <= hi:
        return int(DEFAULTS[key])
    if key == "sensor_stuck_intervals" and 0 < v < STUCK_INTERVALS_MIN_ON:
        return int(DEFAULTS[key])
    return v


def configure(values: dict[str, Any]) -> Config:
    """Take the settings (a `settings.get_all` dict); an out-of-range stored value reads as its
    default. Returns the configuration now in force."""
    global _cfg
    _cfg = Config(
        write_timeouts=bool(values.get("poll_write_timeouts_enabled", True)),
        lock_timeout_ms=_int(values, "poll_write_lock_timeout_ms"),
        statement_timeout_s=_int(values, "poll_write_statement_timeout_s"),
        stuck_watch=bool(values.get("poll_stuck_watch_enabled", True)),
        stuck_margin_s=_int(values, "poll_stuck_margin_s"),
        stuck_intervals=_int(values, "sensor_stuck_intervals"),
    )
    return _cfg


def config() -> Config:
    return _cfg


def reset() -> None:
    """Defaults and zero counters (tests)."""
    global _cfg
    _cfg = Config()
    counters.__init__()  # type: ignore[misc]


# ---------------------------------------------------------------- 1. bounded result write
async def apply_write_timeouts(session: Any) -> None:
    """`SET LOCAL lock_timeout / statement_timeout` for the session's transaction (opened by
    this statement); a no-op while the protection is OFF. `set_config(..., true)` is the
    transaction-local SET that takes bind parameters."""
    cfg = _cfg
    if not cfg.write_timeouts:
        return
    from sqlalchemy import text

    await session.execute(
        text(
            "SELECT set_config('lock_timeout', :lt, true), "
            "set_config('statement_timeout', :st, true)"
        ),
        {"lt": f"{cfg.lock_timeout_ms}ms", "st": f"{cfg.statement_timeout_s}s"},
    )


def timeout_kind(exc: BaseException) -> str | None:
    """ "lock" / "statement" when `exc` is a lock_timeout / statement_timeout give-up, else None."""
    orig = getattr(exc, "orig", None)
    for e in (exc, orig, getattr(orig, "__cause__", None)):
        state = getattr(e, "sqlstate", None) or getattr(e, "pgcode", None)
        if state == SQLSTATE_LOCK:
            return "lock"
        if state == SQLSTATE_CANCEL:
            return "statement"
    return None


class WriteGaveUp(Exception):  # noqa: N818 - the name says what happened
    """A check's result write gave up on a lock / statement timeout (already logged)."""

    def __init__(self, sensor_id: int, kind: str) -> None:
        super().__init__(f"sensor {sensor_id}: result write gave up ({kind} timeout)")
        self.sensor_id = sensor_id
        self.kind = kind


def write_gave_up(sensor_id: int, kind: str, now: datetime) -> WriteGaveUp:
    """Log (WARNING) and count one give-up; returns the exception to raise."""
    cfg = _cfg
    counters.write_timeouts += 1
    counters.last_at = now
    minute = int(now.timestamp() // 60)
    counters.minutes[minute] = counters.minutes.get(minute, 0) + 1
    for m in [m for m in counters.minutes if m <= minute - RECENT_MINUTES]:
        del counters.minutes[m]
    if kind == "lock":
        counters.lock_timeouts += 1
        log.warning(
            "The result of sensor %s was not saved: a database lock was held longer than %d ms "
            "(poll_write_lock_timeout_ms). The sensor is released and runs again at its next "
            "time; look for a transaction left open on the database",
            sensor_id,
            cfg.lock_timeout_ms,
        )
    else:
        counters.statement_timeouts += 1
        log.warning(
            "The result of sensor %s was not saved: the database write took longer than %d s "
            "(poll_write_statement_timeout_s). The sensor is released and runs again at its "
            "next time",
            sensor_id,
            cfg.statement_timeout_s,
        )
    return WriteGaveUp(sensor_id, kind)


def counters_out(now: datetime | None = None) -> dict[str, Any]:
    """`InfraLoad.poll_write_timeouts` (api.md § [1.10.0] Poll robustness): totals since the
    start and `recent`, the give-ups of the last RECENT_MINUTES minutes."""
    from netmon.services.serialize import iso, now_utc

    minute = int((now or now_utc()).timestamp() // 60)
    recent = sum(n for m, n in counters.minutes.items() if m > minute - RECENT_MINUTES)
    return {
        "recent": recent,
        "total": counters.write_timeouts,
        "lock": counters.lock_timeouts,
        "statement": counters.statement_timeouts,
        "last_at": iso(counters.last_at),
    }


# ---------------------------------------------------------------- 3. the "stuck" marker
def poller_started(at: datetime) -> None:
    _poller["since"] = at


def poller_stopped() -> None:
    _poller["since"] = None


def poller_since() -> datetime | None:
    return _poller["since"]


def stuck_since(
    *,
    enabled: bool,
    device_enabled: bool,
    status: str,
    type_: str,
    interval_s: int,
    last_check_at: datetime | None,
    now: datetime,
) -> datetime | None:
    """When the sensor became stuck, or None when it is not stuck. Never stuck: the marker
    OFF, no poller running in this process, a paused / disabled sensor or device, a type the
    poller does not schedule, a sensor never checked yet ("pending"). The reference is the
    last check, or the poller's start when later (a restart after a downtime does not mark
    every sensor until the poller had N intervals to check it)."""
    n = _cfg.stuck_intervals
    since = _poller["since"]
    if n <= 0 or since is None:
        return None
    if not enabled or not device_enabled or status == "paused" or type_ in UNSCHEDULED:
        return None
    if last_check_at is None:
        return None
    due = max(last_check_at, since) + timedelta(seconds=n * max(1, int(interval_s or 0)))
    return due if now >= due else None


def stuck_fields(
    s: Any, device_enabled: bool = True, now: datetime | None = None
) -> dict[str, Any]:
    """`Sensor.stuck` / `Sensor.stuck_since`, present only while the sensor is stuck (a
    sensor that is not stuck has neither key: its object is unchanged)."""
    if _cfg.stuck_intervals <= 0 or _poller["since"] is None:
        return {}
    from netmon.services.serialize import iso, now_utc

    at = stuck_since(
        enabled=bool(getattr(s, "enabled", True)),
        device_enabled=device_enabled,
        status=str(getattr(s, "status", "") or ""),
        type_=str(getattr(s, "type", "") or ""),
        interval_s=int(getattr(s, "interval_s", 0) or 0),
        last_check_at=getattr(s, "last_check_at", None),
        now=now or now_utc(),
    )
    return {} if at is None else {"stuck": True, "stuck_since": iso(at)}
