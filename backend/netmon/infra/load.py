"""[infra-F0] F0-09 monitoring load (data-model § Lag measurement, visible degradation,
back-pressure; design § 3.9 product rule (a)).

- **Lag** per sensor run = actual start − scheduled start. The network poller's scheduler
  (`poller/scheduler.py`, observation only) and the infrastructure collector report every run
  here; nothing is written per run. Kept in memory: per sensor an EWMA (α = 0.2) and, per
  minute, a lag histogram (log-spaced buckets, ≤ 10 % relative error, fixed memory whatever
  the run rate) plus run and measurement-row counters.
- **Load state** `ok` / `degraded` / `overloaded`, evaluated at each completed minute from that
  minute's p95 against `infra_lag_warning_s` / `infra_lag_critical_s` (settings, read at each
  evaluation): `ok` → `degraded` after 5 consecutive minutes above the warning delay (straight
  to `overloaded` when the 5th is also above the critical delay); `degraded` → `overloaded` at
  a minute above the critical delay; back to `ok` after 10 consecutive minutes at or below the
  warning delay; `overloaded` → `degraded` after 10 consecutive minutes at or below the
  critical delay (hysteresis both ways).
- **Visible degradation**: every state change writes a `system` event and sends the
  `infra.load` WebSocket message to admins — **while at least one infrastructure area is ON**
  (OFF = the product behaves exactly as before: the measurement and `GET /api/infra/load` still
  work, but nothing new appears in the event log or on sockets). The collector stretches the
  binding sensors of priority classes inventory / capacity / certificate (×2 / ×4) while the
  state is not `ok`; each one shows its stretched interval (`Sensor.stretched_interval_s`).
  Network sensors are never stretched.
- **Runs due and not started** (IT-X28): a run is measured when it starts, so a collector or
  poller that starts nothing (every slot held by hung jobs) would show no lag. When a minute
  is closed, it also takes one sample per sensor run that is due and has not started (the
  collector's units past due and jobs waiting for a slot; the network scheduler's runs
  waiting for a slot), valued at its age; those sensors' EWMA follows (`slowest` names
  them). They are not counted as runs (`runs_per_s`).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

log = logging.getLogger("netmon.infra.load")

STATES = ("ok", "degraded", "overloaded")
EWMA_ALPHA = 0.2
DEGRADE_MINUTES = 5  # consecutive minutes above the warning delay before `degraded`
RECOVER_MINUTES = 10  # consecutive minutes below before stepping back (hysteresis)
WINDOW_MINUTES = 5  # the window of the p50 / p95 / max and rates reported by the API
KEEP_MINUTES = 15  # minutes of histograms kept in memory
TICK_S = 5.0  # how often minutes are closed and the stretched sensors refreshed
SLOWEST_COUNT = 10  # the banner names the 10 slowest sensors (data-model)
SLOWEST_MIN_LAG_S = 1.0  # a sensor less than this late is not "slow" (not listed)
SENSOR_FORGET_S = 2 * 86_400  # a sensor not seen for this long leaves the per-sensor table

# histogram: bucket 0 = lag ≤ 10 ms; bucket i ≥ 1 = (B0·R^(i-1), B0·R^i]
B0 = 0.01
RATIO = 1.1
_LOG_R = math.log(RATIO)


def bucket_of(lag_s: float) -> int:
    if lag_s <= B0:
        return 0
    return max(1, math.ceil(math.log(lag_s / B0) / _LOG_R - 1e-9))


def bucket_upper(i: int) -> float:
    return B0 * RATIO**i


@dataclass
class Minute:
    buckets: dict[int, int] = field(default_factory=dict)
    count: int = 0
    max_s: float = 0.0
    rows: int = 0

    def add(self, lag_s: float, n: int = 1) -> None:
        b = bucket_of(lag_s)
        self.buckets[b] = self.buckets.get(b, 0) + n
        self.count += n
        self.max_s = max(self.max_s, lag_s)


def percentile(minutes: Iterable[Minute], p: float) -> float:
    """p-quantile of the merged histograms (the bucket's upper edge, never above the
    observed maximum); 0 without samples."""
    merged: dict[int, int] = {}
    total = 0
    top = 0.0
    for m in minutes:
        total += m.count
        top = max(top, m.max_s)
        for b, n in m.buckets.items():
            merged[b] = merged.get(b, 0) + n
    if total == 0:
        return 0.0
    rank = max(1, math.ceil(p * total))
    seen = 0
    for b in sorted(merged):
        seen += merged[b]
        if seen >= rank:
            return min(bucket_upper(b), top) if b else min(B0, top)
    return top


@dataclass
class LoadState:
    """The state machine's memory (pure: `next_state`)."""

    state: str = "ok"
    above_warn: int = 0
    below_warn: int = 0
    below_crit: int = 0


def next_state(st: LoadState, p95: float, warn: float, crit: float) -> LoadState:
    """One completed minute with lag p95 `p95` (seconds)."""
    above_warn = st.above_warn + 1 if p95 > warn else 0
    below_warn = st.below_warn + 1 if p95 <= warn else 0
    below_crit = st.below_crit + 1 if p95 <= crit else 0
    state = st.state
    if state == "ok":
        if above_warn >= DEGRADE_MINUTES:
            state = "overloaded" if p95 > crit else "degraded"
    elif state == "degraded":
        if p95 > crit:
            state = "overloaded"
        elif below_warn >= RECOVER_MINUTES:
            state = "ok"
    elif state == "overloaded":
        if below_warn >= RECOVER_MINUTES:
            state = "ok"
        elif below_crit >= RECOVER_MINUTES:
            state = "degraded"
    return LoadState(state, above_warn, below_warn, below_crit)


def state_message(state: str, p95: float) -> str:
    delay = f"p95 delay {p95:.0f} s"
    if state == "degraded":
        return f"Monitoring is running late: {delay}"
    if state == "overloaded":
        return f"Monitoring is overloaded: {delay}"
    return f"Monitoring is on time again: {delay}"


_current: LoadMonitor | None = None


def current() -> LoadMonitor | None:
    return _current


def stretched_interval_s(sensor_id: int) -> int | None:
    """`Sensor.stretched_interval_s`: the interval a binding sensor is collected at while the
    system is degraded (null when not stretched)."""
    m = _current
    return m.stretched.get(sensor_id) if m is not None else None


class LoadMonitor:
    """Runtime component (registered with the features manager; runs whatever the toggles:
    `GET /api/infra/load` measures every sensor's lag)."""

    def __init__(self, rt: Any, clock: Callable[[], float] = time.time) -> None:
        self.features: tuple[str, ...] = ()  # [1.11 stage D] no area toggle any more
        self.rt = rt
        self.clock = clock
        self.started_at = clock()
        self.st = LoadState()
        self.since = self.started_at
        self.last_p95 = 0.0
        self._minutes: dict[int, Minute] = {}
        self._evaluated = int(self.started_at // 60) - 1  # last minute fed to the machine
        self._sensors: dict[int, list[float]] = {}  # id -> [ewma lag, last seen]
        self._rows_seen = 0  # collector rows already counted
        self.stretched: dict[int, int] = {}
        self.runs_total = 0  # cumulative (the load harness takes deltas)
        self.rows_total = 0
        self._task: asyncio.Task[None] | None = None

    @property
    def state(self) -> str:
        return self.st.state

    # ---------------------------------------------------------------- observation (sync)
    def waiting_samples(self) -> list[tuple[int | None, float]]:
        """[IT-X28] (sensor id or None, age s) of every run due and not started, from the
        collector and the network scheduler (observation only)."""
        out: list[tuple[int | None, float]] = []
        c = self._collector()
        fn = getattr(c, "waiting", None)
        if fn is not None:
            with contextlib.suppress(Exception):
                for ids, age in fn():
                    out += [(sid, age) for sid in ids] if ids else [(None, age)]
        sch = getattr(self.rt, "scheduler", None)
        fn = getattr(sch, "waiting", None)
        if fn is not None:
            with contextlib.suppress(Exception):
                out += [(sid, age) for sid, age in fn()]
        return out

    def _add_waiting(self, key: int, now: float) -> None:
        """[IT-X28] One sample per waiting run into minute `key` (not counted as runs)."""
        samples = self.waiting_samples()
        if not samples:
            return
        m = self._minutes.get(key)
        if m is None:
            m = self._minutes[key] = Minute()
        for sid, age in samples:
            lag = max(0.0, float(age))
            m.add(lag)
            if sid is None:
                continue
            e = self._sensors.get(sid)
            if e is None:
                self._sensors[sid] = [lag, now]
            else:
                e[0] = EWMA_ALPHA * lag + (1 - EWMA_ALPHA) * e[0]
                e[1] = now

    def _minute(self, now: float) -> Minute:
        key = int(now // 60)
        m = self._minutes.get(key)
        if m is None:
            m = self._minutes[key] = Minute()
        return m

    def observe(self, sensor_id: int | None, lag_s: float, rows: int = 0) -> None:
        """One sensor run that started `lag_s` after its scheduled time."""
        self.observe_many([sensor_id] if sensor_id is not None else [], lag_s, rows)

    def observe_many(self, sensor_ids: list[int], lag_s: float, rows: int = 0) -> None:
        """One collection that started `lag_s` late and serves these sensors: one run per
        sensor (one when it serves none, e.g. a set's query before its first sync)."""
        now = self.clock()
        lag = max(0.0, float(lag_s))
        m = self._minute(now)
        n = max(1, len(sensor_ids))
        m.add(lag, n)
        m.rows += max(0, int(rows))
        self.runs_total += n
        self.rows_total += max(0, int(rows))
        for sid in sensor_ids:
            e = self._sensors.get(sid)
            if e is None:
                self._sensors[sid] = [lag, now]
            else:
                e[0] = EWMA_ALPHA * lag + (1 - EWMA_ALPHA) * e[0]
                e[1] = now

    # ---------------------------------------------------------------- evaluation
    def _collector(self) -> Any:
        return getattr(self.rt, "infra_collector", None)

    def infra_on(self) -> bool:
        """At least one infrastructure area is ON (events, frames and the health key only
        then: OFF = exactly as before)."""
        return self._infra_on()

    def _infra_on(self) -> bool:
        """[1.11 stage D] infrastructure is in use: the collector's plan has a device (a link or
        a detached sensor). The area toggles are gone; a network-only installation stays
        exactly as before (no load events, frames or health key)."""
        from netmon.infra.bindings.service import infra_in_use

        return infra_in_use(self.rt)

    async def _thresholds(self) -> tuple[float, float]:
        from netmon.services import settings as settings_svc

        try:
            async with self.rt.sessionmaker() as session:
                warn = await settings_svc.get(session, "infra_lag_warning_s")
                crit = await settings_svc.get(session, "infra_lag_critical_s")
            return float(warn), float(crit)
        except Exception:  # noqa: BLE001 - the defaults apply
            d = settings_svc.defaults()
            return float(d["infra_lag_warning_s"]), float(d["infra_lag_critical_s"])

    def _collector_rows(self, now: float) -> None:
        c = self._collector()
        if c is None:
            return
        written = int(c.writer.stats.rows_written)
        delta = written - self._rows_seen
        self._rows_seen = written
        if delta > 0:
            self._minute(now).rows += delta
            self.rows_total += delta

    def refresh_stretched(self) -> None:
        c = self._collector()
        self.stretched = c.stretched() if c is not None and self.st.state != "ok" else {}

    async def tick(self, now: float | None = None) -> list[str]:
        """Close the completed minutes, feed them to the state machine, announce changes.
        Returns the states entered (tests)."""
        now = self.clock() if now is None else now
        self._collector_rows(now)
        cur = int(now // 60)
        entered: list[str] = []
        if self._evaluated < cur - 1:
            warn, crit = await self._thresholds()
            self._add_waiting(cur - 1, now)  # IT-X28: the minute just completed
            # a long gap (suspended host, clock jump) only needs the last minutes: older empty
            # minutes cannot change the outcome beyond saturating the counters
            first = max(self._evaluated + 1, cur - 1 - (RECOVER_MINUTES + DEGRADE_MINUTES))
            for key in range(first, cur):
                m = self._minutes.get(key)
                p95 = percentile([m], 0.95) if m is not None else 0.0
                before = self.st.state
                self.st = next_state(self.st, p95, warn, crit)
                self.last_p95 = p95
                if self.st.state != before:
                    self.since = (key + 1) * 60.0
                    entered.append(self.st.state)
                    await self._announce(self.st.state, p95)
            self._evaluated = cur - 1
            for key in [k for k in self._minutes if k < cur - KEEP_MINUTES]:
                del self._minutes[key]
            stale = now - SENSOR_FORGET_S
            for sid in [s for s, e in self._sensors.items() if e[1] < stale]:
                del self._sensors[sid]
        before_stretch = self.stretched
        self.refresh_stretched()
        if entered and self.st.state == "ok" or len(self.stretched) < len(before_stretch):
            c = self._collector()
            if c is not None:
                with contextlib.suppress(Exception):
                    c.load_changed()
        return entered

    async def _announce(self, state: str, p95: float) -> None:
        log.warning("Monitoring load: %s (p95 delay %.1f s)", state, p95)
        if not self._infra_on():
            return  # OFF = exactly as before: no new events, no new frames
        from netmon.services import events as events_svc

        await events_svc.write_system_event(self.rt, state_message(state, p95))
        hub = getattr(self.rt, "hub", None)
        if hub is not None:
            hub.broadcast("infra.load", {"state": state, "lag_p95_s": round(p95, 1)}, True)

    # ---------------------------------------------------------------- reads
    def snapshot(self, now: float | None = None) -> dict[str, Any]:
        """`InfraLoad` without the names of the slowest sensors (`load_out` adds them)."""
        now = self.clock() if now is None else now
        cur = int(now // 60)
        window = [m for k, m in self._minutes.items() if cur - WINDOW_MINUTES < k <= cur]
        runs = sum(m.count for m in window)
        rows = sum(m.rows for m in window)
        span = min(WINDOW_MINUTES * 60.0, max(1.0, now - self.started_at))
        span = max(1.0, min(span, now - (cur - WINDOW_MINUTES + 1) * 60.0))
        c = self._collector()
        stats = c.writer.stats if c is not None else None
        if stats is not None:
            queue, queue_max = int(c.writer.depth), int(stats.queue_max)
            failures = int(stats.write_failures)
        else:
            queue, queue_max, failures = 0, self._queue_max_default(), 0
        return {
            "state": self.st.state,
            "lag_p50_s": round(percentile(window, 0.5), 2),
            "lag_p95_s": round(percentile(window, 0.95), 2),
            "lag_max_s": round(max((m.max_s for m in window), default=0.0), 2),
            "runs_per_s": round(runs / span, 2),
            "result_queue": queue,
            "result_queue_max": queue_max,
            "rows_per_s": round(rows / span, 2),
            "write_failures": failures,
            "stretched_sensors": len(self.stretched),
            "since": datetime.fromtimestamp(self.since, UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }

    @staticmethod
    def _queue_max_default() -> int:
        from netmon.services import settings as settings_svc

        return int(settings_svc.defaults()["infra_result_queue_max"])

    def slowest_ids(self, n: int) -> list[tuple[int, float]]:
        items = [(sid, e[0]) for sid, e in self._sensors.items() if e[0] >= SLOWEST_MIN_LAG_S]
        items.sort(key=lambda x: (-x[1], x[0]))
        return items[:n]

    async def load_out(self, session: Any) -> dict[str, Any]:
        from sqlalchemy import select

        from netmon.models import Device, Sensor

        out = self.snapshot()
        cand = self.slowest_ids(SLOWEST_COUNT * 3)  # deleted sensors are skipped
        slowest: list[dict[str, Any]] = []
        if cand:
            rows = (
                await session.execute(
                    select(Sensor.id, Sensor.name, Device.name)
                    .join(Device, Device.id == Sensor.device_id)
                    .where(Sensor.id.in_([sid for sid, _ in cand]))
                )
            ).all()
            names = {r[0]: (r[1], r[2]) for r in rows}
            for sid, lag in cand:
                if sid in names and len(slowest) < SLOWEST_COUNT:
                    slowest.append(
                        {
                            "sensor_id": sid,
                            "name": names[sid][0],
                            "device_name": names[sid][1],
                            "lag_s": round(lag, 1),
                        }
                    )
        out["slowest"] = slowest
        await self._poll_guard_out(session, out)
        return out

    async def _poll_guard_out(self, session: Any, out: dict[str, Any]) -> None:
        """[1.10.0] ש7, next to the IT-X28 waiting runs: the network scheduler's runs that do
        not finish (`Scheduler.stuck()`, names joined at read time, deleted sensors skipped)
        and the result writes that gave up (`poller.guard`)."""
        from sqlalchemy import select

        from netmon.models import Device, Sensor
        from netmon.poller import guard

        out["poll_write_timeouts"] = guard.counters_out()
        stuck: list[tuple[int, float, float]] = []
        fn = getattr(getattr(self.rt, "scheduler", None), "stuck", None)
        if fn is not None:
            with contextlib.suppress(Exception):
                stuck = list(fn())
        runs: list[dict[str, Any]] = []
        if stuck:
            rows = (
                await session.execute(
                    select(Sensor.id, Sensor.name, Device.name)
                    .join(Device, Device.id == Sensor.device_id)
                    .where(Sensor.id.in_([sid for sid, _, _ in stuck]))
                )
            ).all()
            names = {r[0]: (r[1], r[2]) for r in rows}
            runs = [
                {
                    "sensor_id": sid,
                    "name": names[sid][0],
                    "device_name": names[sid][1],
                    "running_s": round(age, 1),
                    "limit_s": round(limit, 1),
                }
                for sid, age, limit in stuck
                if sid in names
            ]
        out["stuck_runs"] = runs

    # ---------------------------------------------------------------- lifecycle
    async def start(self, snapshot: Any = None) -> None:
        global _current
        _current = self
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._loop(), name="netmon-infra-load")

    async def feature_changed(self, name: str, on: bool) -> None:
        return None  # the measurement runs whatever the toggles

    async def stop(self) -> None:
        global _current
        if _current is self:
            _current = None
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task
            self._task = None

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(TICK_S)
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - the loop never dies
                log.exception("Monitoring load evaluation failed")
