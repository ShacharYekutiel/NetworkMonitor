"""Min-heap scheduler with bounded concurrency."""

from __future__ import annotations

import asyncio
import contextlib
import heapq
import logging
import random
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, cast

from sqlalchemy import select

from netmon.models import Device, Sensor
from netmon.poller import guard
from netmon.poller.processor import execute_check, persist
from netmon.poller.sensor_types import BINDING_ONLY_SOURCES, PASSIVE_TYPES
from netmon.services.sensors import build_context, effective_paused

if TYPE_CHECKING:
    from netmon.runtime import Runtime

log = logging.getLogger("netmon.poller.scheduler")
# Types this scheduler never runs: passive event sensors ([2b-3]) and [infra-F0] binding-only
# sensors (collected by the infrastructure collector from their binding's snapshot)
UNSCHEDULED_TYPES: tuple[str, ...] = (*PASSIVE_TYPES, *BINDING_ONLY_SOURCES)
# [1.10.0] ש7: the loop looks at the running checks at least this often (a cadence of the
# observation, not a limit: a check is never stopped by it)
STUCK_SWEEP_S = 10.0
# the check timeout of build_context (min(interval_s, 120)) before the context is built
DEFAULT_CHECK_TIMEOUT_S = 120.0


@dataclass
class _Entry:
    gen: int
    interval_s: int
    scheduled: float


class _SlotObserved:
    """[infra-F0] IT-X28: the concurrency semaphore, unchanged, plus a call when the slot is
    taken (the run starts): observation only."""

    def __init__(self, sem: asyncio.Semaphore, on_start: Callable[[], object]) -> None:
        self._sem = sem
        self._on_start = on_start

    async def __aenter__(self) -> None:
        await self._sem.acquire()
        self._on_start()

    async def __aexit__(self, *exc: object) -> None:
        self._sem.release()


class Scheduler:
    def __init__(self, rt: Runtime) -> None:
        self.rt = rt
        self._heap: list[tuple[float, int, int]] = []  # (when, sensor_id, gen)
        self._entries: dict[int, _Entry] = {}
        self._running: set[int] = set()
        # [1.10.0] ש7: running sensor -> (loop time its run started, its check timeout), and the
        # sensors in a "not finishing" episode -> scheduled runs skipped during it
        self._run_info: dict[int, tuple[float, float]] = {}
        self._episodes: dict[int, int] = {}
        self._last_sweep = float("-inf")
        self._followup: set[int] = set()  # [2b-1] run once more after the current run
        # [infra-F0] IT-X28 (observation only): sensors whose run was started by the loop and
        # has not got its concurrency slot yet -> scheduled loop time
        self._slot_wait: dict[int, float] = {}
        self._tasks: set[asyncio.Task[None]] = set()
        self._gen = 0
        self._wake = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self.running = False

    @property
    def scheduled_count(self) -> int:
        return len(self._entries)

    def _loop_time(self) -> float:
        return asyncio.get_running_loop().time()

    def _push(self, sensor_id: int, interval_s: int, when: float) -> None:
        self._gen += 1
        self._entries[sensor_id] = _Entry(self._gen, interval_s, when)
        heapq.heappush(self._heap, (when, sensor_id, self._gen))
        self._wake.set()

    async def start(self) -> None:
        async with self.rt.sessionmaker() as session:
            rows = await session.execute(
                select(Sensor.id, Sensor.interval_s)
                .join(Device, Device.id == Sensor.device_id)
                .where(
                    Sensor.enabled.is_(True),
                    Device.enabled.is_(True),
                    Sensor.type.not_in(UNSCHEDULED_TYPES),  # [2b-3] passive, [infra-F0] binding
                )
            )
            now = self._loop_time()
            for sid, interval in rows:
                self._push(sid, interval, now + random.uniform(0, min(interval, 30)))
        self.running = True
        guard.poller_started(datetime.now(UTC))  # [1.10.0] ש7: the stuck marker's reference
        self._task = asyncio.create_task(self._loop(), name="netmon-scheduler")
        log.info("Scheduler started with %d sensors", len(self._entries))

    async def stop(self, grace_s: float = 5.0) -> None:
        self.running = False
        guard.poller_stopped()
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task
        if self._tasks:
            _, pending = await asyncio.wait(self._tasks, timeout=grace_s)
            for t in pending:
                t.cancel()
        self._entries.clear()
        self._heap.clear()

    def remove(self, sensor_id: int) -> None:
        self._entries.pop(sensor_id, None)

    async def upsert(self, sensor_id: int) -> None:
        async with self.rt.sessionmaker() as session:
            row = (
                await session.execute(
                    select(Sensor.interval_s, Sensor.enabled, Device.enabled, Sensor.type)
                    .join(Device, Device.id == Sensor.device_id)
                    .where(Sensor.id == sensor_id)
                )
            ).first()
        if row is None or not row[1] or not row[2] or row[3] in UNSCHEDULED_TYPES:
            self.remove(sensor_id)
            return
        interval = int(row[0])
        entry = self._entries.get(sensor_id)
        now = self._loop_time()
        if entry is not None and entry.interval_s == interval:
            return
        self._push(sensor_id, interval, now + random.uniform(0.5, 2.0))

    async def reload_device(self, device_id: int) -> None:
        async with self.rt.sessionmaker() as session:
            ids = (
                (await session.execute(select(Sensor.id).where(Sensor.device_id == device_id)))
                .scalars()
                .all()
            )
        for sid in ids:
            await self.upsert(sid)

    def remove_many(self, sensor_ids: list[int]) -> None:
        for sid in sensor_ids:
            self.remove(sid)

    def run_soon(self, sensor_ids: list[int], jitter_s: float = 5.0) -> None:
        """[2b-1] One extra run of each sensor after a random 0..jitter_s delay. The regular
        schedule is not moved; a sensor that is running at that moment is skipped."""
        for sid in dict.fromkeys(sensor_ids):
            delay = random.uniform(0, jitter_s) if jitter_s > 0 else 0.0
            task = asyncio.create_task(self._soon(sid, delay))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    async def _soon(self, sensor_id: int, delay: float) -> None:
        if delay > 0:
            await asyncio.sleep(delay)
        if sensor_id in self._running:
            # a check is in flight (it may have started before the reason for this extra
            # run): run once more right after it
            self._followup.add(sensor_id)
            return
        self._running.add(sensor_id)
        self._mark_started(sensor_id)
        await self._run_one(sensor_id, remove_on_pause=False)

    async def idle(self) -> None:
        """Wait for in-flight checks (tests)."""
        while pending := [t for t in self._tasks if not t.done()]:
            await asyncio.gather(*pending, return_exceptions=True)

    async def _loop(self) -> None:
        while True:
            self._wake.clear()
            now = self._loop_time()
            while self._heap and self._heap[0][0] <= now:
                when, sid, gen = heapq.heappop(self._heap)
                entry = self._entries.get(sid)
                if entry is None or entry.gen != gen:
                    continue
                nxt = when + entry.interval_s
                if nxt <= now:
                    nxt = now + entry.interval_s
                entry.scheduled = nxt
                heapq.heappush(self._heap, (nxt, sid, gen))
                if sid in self._running:
                    self._skip(sid)
                    continue
                self._running.add(sid)
                self._mark_started(sid, entry.interval_s, now)
                self._slot_wait[sid] = when
                # [infra-F0] F0-09: the scheduled start as a wall-clock time (lag observation)
                scheduled_at = datetime.now(UTC) - timedelta(seconds=self._loop_time() - when)
                task = asyncio.create_task(self._run_one(sid, scheduled_at=scheduled_at))
                self._tasks.add(task)
                task.add_done_callback(self._tasks.discard)
            self._watch_running()
            timeout = None
            if self._heap:
                timeout = max(0.0, self._heap[0][0] - self._loop_time())
            if self._running:  # [1.10.0] ש7: look at the running checks again soon
                timeout = STUCK_SWEEP_S if timeout is None else min(timeout, STUCK_SWEEP_S)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), timeout)

    def waiting(self) -> list[tuple[int, float]]:
        """[infra-F0] IT-X28: runs due and not started, as (sensor id, age in seconds): started
        by the loop and still waiting for a concurrency slot (or for the check to begin).
        Observation only: nothing here changes when or whether a check runs."""
        try:
            now = self._loop_time()
        except RuntimeError:
            return []
        return [(sid, now - when) for sid, when in list(self._slot_wait.items()) if when < now]

    # ---------------------------------------------------------------- [1.10.0] ש7
    def _mark_started(
        self, sensor_id: int, interval_s: int | None = None, now: float | None = None
    ) -> None:
        timeout = (
            float(min(interval_s, DEFAULT_CHECK_TIMEOUT_S))
            if interval_s
            else DEFAULT_CHECK_TIMEOUT_S
        )
        self._run_info[sensor_id] = (self._loop_time() if now is None else now, timeout)

    def _limit(self, sensor_id: int) -> tuple[float, float] | None:
        """(age s, limit s) of a running sensor: limit = its check timeout + the margin."""
        info = self._run_info.get(sensor_id)
        if info is None:
            return None
        started, timeout = info
        return self._loop_time() - started, timeout + guard.config().stuck_margin_s

    def _overdue(self, sensor_id: int) -> tuple[float, float] | None:
        al = self._limit(sensor_id)
        return al if al is not None and al[0] > al[1] else None

    def _warn_episode(self, sensor_id: int, age: float, limit: float) -> None:
        if sensor_id in self._episodes:
            return
        self._episodes[sensor_id] = 0
        log.warning(
            "Sensor %s has been running for %.0f s, longer than its check timeout plus "
            "poll_stuck_margin_s (%.0f s); its scheduled runs are skipped until it finishes",
            sensor_id,
            age,
            limit,
        )

    def _watch_running(self) -> None:
        """One WARNING per episode for a run past its limit (observation only); at most once
        per second however often the loop wakes."""
        if not guard.config().stuck_watch or not self._running:
            return
        now = self._loop_time()
        if now - self._last_sweep < 1.0:
            return
        self._last_sweep = now
        for sid in list(self._running):
            over = self._overdue(sid)
            if over is not None:
                self._warn_episode(sid, *over)

    def _skip(self, sensor_id: int) -> None:
        """A scheduled run of a sensor that is still running is skipped (as before). In an
        episode (the run is past its limit) the first skip is a WARNING, later ones DEBUG."""
        over = self._overdue(sensor_id) if guard.config().stuck_watch else None
        if over is None:
            log.debug("Sensor %s still running; skipping this run", sensor_id)
            return
        self._warn_episode(sensor_id, *over)
        skipped = self._episodes[sensor_id]
        self._episodes[sensor_id] = skipped + 1
        if skipped == 0:
            log.warning(
                "Sensor %s still running after %.0f s; skipping this run (further skips are "
                "logged at DEBUG until it finishes)",
                sensor_id,
                over[0],
            )
        else:
            log.debug("Sensor %s still running; skipping this run", sensor_id)

    def _finished(self, sensor_id: int) -> None:
        info = self._run_info.pop(sensor_id, None)
        skipped = self._episodes.pop(sensor_id, None)
        if skipped is None:
            return
        age = self._loop_time() - info[0] if info is not None else 0.0
        log.info(
            "Sensor %s finished its run after %.0f s; %d scheduled run(s) were skipped. Its "
            "runs resume",
            sensor_id,
            age,
            skipped,
        )

    def stuck(self) -> list[tuple[int, float, float]]:
        """[1.10.0] ש7: sensors running longer than their check timeout plus
        `poll_stuck_margin_s`, as (sensor id, age s, limit s), oldest first. Observation only
        (next to `waiting()`); empty while `poll_stuck_watch_enabled` is OFF."""
        if not guard.config().stuck_watch:
            return []
        try:
            self._loop_time()
        except RuntimeError:
            return []
        out = []
        for sid in list(self._running):
            over = self._overdue(sid)
            if over is not None:
                out.append((sid, over[0], over[1]))
        out.sort(key=lambda x: (-x[1], x[0]))
        return out

    def _observe_lag(
        self, sensor_id: int, scheduled_at: datetime, started_at: datetime, values: dict
    ) -> None:
        """[infra-F0] F0-09: lag = actual start (after the concurrency slot) − scheduled start,
        handed to the in-memory load monitor; observation only, never changes the run."""
        load = getattr(self.rt, "infra_load", None)
        if load is None:
            return
        try:
            rows = sum(1 for v in (values or {}).values() if v is not None)
            load.observe(sensor_id, (started_at - scheduled_at).total_seconds(), rows)
        except Exception:  # noqa: BLE001 - a measurement never breaks a check
            log.debug("Lag observation failed", exc_info=True)

    async def _run_one(
        self, sensor_id: int, remove_on_pause: bool = True, scheduled_at: datetime | None = None
    ) -> None:
        try:
            async with self.rt.sessionmaker() as session:
                sensor = await session.get(Sensor, sensor_id)
                if sensor is None:
                    self.remove(sensor_id)
                    return
                device = await session.get(Device, sensor.device_id)
                if sensor.type in UNSCHEDULED_TYPES:
                    self.remove(sensor_id)
                    return
                if device is None or effective_paused(sensor, device):
                    if remove_on_pause:
                        self.remove(sensor_id)
                    return
                ctx = await build_context(session, sensor, device)
            info = self._run_info.get(sensor_id)
            if info is not None:  # [1.10.0] ש7: the check's own timeout
                self._run_info[sensor_id] = (info[0], float(ctx.timeout_s))
            sem = self.rt.semaphore
            if sem is None:
                self._slot_wait.pop(sensor_id, None)
            observed = (
                cast(
                    "asyncio.Semaphore",
                    _SlotObserved(sem, lambda: self._slot_wait.pop(sensor_id, None)),
                )
                if sem is not None
                else None
            )
            raw, duration, checked_at = await execute_check(ctx, observed)
            if scheduled_at is not None:
                self._observe_lag(sensor_id, scheduled_at, checked_at, raw.values)
            await persist(self.rt, sensor_id, raw, duration, checked_at)
        except asyncio.CancelledError:
            raise
        except guard.WriteGaveUp:
            pass  # [1.10.0] ש7: logged and counted by persist; released below
        except Exception:  # noqa: BLE001
            log.exception("Check of sensor %s failed", sensor_id)
        finally:
            self._slot_wait.pop(sensor_id, None)
            self._running.discard(sensor_id)
            self._finished(sensor_id)
            if sensor_id in self._followup:
                self._followup.discard(sensor_id)
                task = asyncio.create_task(self._soon(sensor_id, 0.0))
                self._tasks.add(task)
                task.add_done_callback(self._tasks.discard)
