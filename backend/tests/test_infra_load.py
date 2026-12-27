"""[infra-F0] F0-09: lag measurement, load states, stretching, `GET /api/infra/load`,
`infra.load` / system events (data-model § Lag measurement, visible degradation,
back-pressure)."""

from __future__ import annotations

import asyncio
import heapq
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.clock import FakeClock
from netmon.infra import load as ld
from netmon.infra.collector.interface import ResolvedQuery
from netmon.infra.collector.runtime import InfraCollector, Unit
from netmon.infra.collector.writer import Target
from netmon.poller import scheduler as sched_mod
from netmon.poller.scheduler import Scheduler
from netmon.poller.types import CheckResult
from tests.conftest import make_device, make_sensor, requires_db

START = datetime(2026, 11, 5, 12, 0, tzinfo=UTC)
INFRA_KEYS = {
    "state",
    "lag_p50_s",
    "lag_p95_s",
    "lag_max_s",
    "runs_per_s",
    "result_queue",
    "result_queue_max",
    "rows_per_s",
    "write_failures",
    "stretched_sensors",
    "slowest",
    "since",
    # [1.10.0] ש7 (api.md § [1.10.0] Poll robustness): additive, next to the waiting runs
    "stuck_runs",
    "poll_write_timeouts",
}


def _clock() -> tuple[FakeClock, Any]:
    fc = FakeClock(START)
    return fc, (lambda: fc.now().timestamp())


# ---------------------------------------------------------------- histogram (pure)
def test_buckets_cover_every_lag_within_ten_percent() -> None:
    for v in (0.0, 0.005, 0.011, 0.5, 1.0, 29.9, 30.0, 45.2, 3600.0, 86_400.0, 7 * 86_400.0):
        b = ld.bucket_of(v)
        up = ld.bucket_upper(b)
        assert up >= v
        if v > ld.B0:
            assert ld.bucket_upper(b - 1) < v  # the right bucket
            assert up <= v * ld.RATIO + 1e-9  # ≤ 10 % above


def test_lag_histogram_percentiles_with_the_test_clock() -> None:
    fc, clock = _clock()
    m = ld.LoadMonitor(SimpleNamespace(), clock=clock)
    # 100 runs in one minute: lags 1..100 s
    for i in range(1, 101):
        m.observe(i, float(i))
    snap = m.snapshot()
    assert snap["lag_max_s"] == 100.0
    assert 50 <= snap["lag_p50_s"] <= 55.0
    assert 95 <= snap["lag_p95_s"] <= 100.0
    # rates over the time elapsed since start (60 s floor of the window below)
    fc.advance(59)
    assert m.snapshot()["runs_per_s"] == pytest.approx(100 / 59, rel=0.02)
    # a later minute: still inside the 5-minute window
    fc.advance(120)
    m.observe(1, 0.0)
    snap = m.snapshot()
    assert snap["lag_max_s"] == 100.0 and snap["lag_p50_s"] >= 50
    # 6 minutes later the old minute left the window
    fc.advance(6 * 60)
    m.observe(1, 2.0)
    snap = m.snapshot()
    assert snap["lag_max_s"] == 2.0 and snap["lag_p95_s"] == 2.0


def test_percentile_empty_and_small() -> None:
    assert ld.percentile([], 0.95) == 0.0
    mm = ld.Minute()
    mm.add(0.001)
    assert ld.percentile([mm], 0.95) == 0.001  # never above the observed maximum
    mm.add(12.0, 99)
    assert 12.0 <= ld.percentile([mm], 0.5) <= 12.0  # clamped to max


def test_observe_many_counts_one_run_per_sensor_and_ewma() -> None:
    _, clock = _clock()
    m = ld.LoadMonitor(SimpleNamespace(), clock=clock)
    m.observe_many([1, 2, 3], 10.0)
    m.observe_many([], 10.0)  # a set query with no sensor yet: one run
    assert sum(x.count for x in m._minutes.values()) == 4  # noqa: SLF001
    m.observe(1, 0.0)
    assert m._sensors[1][0] == pytest.approx(8.0)  # 0.2·0 + 0.8·10 # noqa: SLF001
    assert m._sensors[2][0] == 10.0  # noqa: SLF001
    assert [sid for sid, _ in m.slowest_ids(10)] == [2, 3, 1]
    m.observe(9, 0.5)  # below SLOWEST_MIN_LAG_S: not "slow"
    assert 9 not in [sid for sid, _ in m.slowest_ids(10)]


# ---------------------------------------------------------------- state machine (pure)
def _run(st: ld.LoadState, p95s: list[float], warn: float = 30, crit: float = 120) -> list[str]:
    out = []
    for p in p95s:
        st = ld.next_state(st, p, warn, crit)
        out.append(st.state)
    return out


def test_state_ok_to_degraded_after_five_minutes() -> None:
    assert _run(ld.LoadState(), [40] * 4) == ["ok"] * 4
    assert _run(ld.LoadState(), [40] * 5)[-1] == "degraded"
    # a single minute below resets the count
    assert _run(ld.LoadState(), [40, 40, 40, 40, 10, 40, 40, 40, 40]) == ["ok"] * 9
    # exactly the warning delay is not above it
    assert _run(ld.LoadState(), [30] * 6)[-1] == "ok"


def test_state_overloaded_and_hysteresis() -> None:
    # 5 minutes above warning, the 5th above critical -> straight to overloaded
    assert _run(ld.LoadState(), [40, 40, 40, 40, 130])[-1] == "overloaded"
    st = ld.LoadState()
    seq = _run(st, [40] * 5 + [130])
    assert seq[4] == "degraded" and seq[5] == "overloaded"
    # overloaded -> degraded only after 10 minutes at or below critical (still above warning)
    seq = _run(ld.LoadState("overloaded"), [60] * 10)
    assert seq[:9] == ["overloaded"] * 9 and seq[9] == "degraded"
    # -> ok only after 10 minutes at or below warning (9 are not enough)
    seq = _run(ld.LoadState("overloaded"), [5] * 10)
    assert seq[:9] == ["overloaded"] * 9 and seq[9] == "ok"
    seq = _run(ld.LoadState("degraded"), [5] * 9 + [40] + [5] * 10)
    assert "ok" not in seq[:19] and seq[19] == "ok"
    # threshold settings are honoured (not hard-coded)
    assert _run(ld.LoadState(), [8] * 5, warn=5, crit=10)[-1] == "degraded"


# ---------------------------------------------------------------- stretching (collector)
def _unit(key: str, pclass: str, sensors: list[int], interval: int = 60) -> Unit:
    q = ResolvedQuery(binding_id=1, query_id=key, kind="synthetic", fields={}, timeout_s=5.0)
    return Unit(
        key=("b", 1, key),
        device_id=1,
        source="http",
        binding_id=1,
        query=q,
        interval_s=interval,
        priority_class=pclass,
        targets=[Target(s, "sensor", key, 1) for s in sensors],
    )


def _collector(state: str) -> InfraCollector:
    rt = SimpleNamespace(infra_load=SimpleNamespace(state=state))
    c = InfraCollector(rt, clock=lambda: 1000.0)
    for u in (
        _unit("inv", "inventory", [1, 2]),
        _unit("cap", "capacity", [3]),
        _unit("cert", "certificate", [4], interval=3600),
        _unit("avail", "availability", [5]),
        _unit("perf", "performance", [6]),
    ):
        c.plan.units[u.key] = u
        c._due[u.key] = 1000.0  # noqa: SLF001
        heapq.heappush(c._heap, (1000.0, u.key))  # noqa: SLF001
    return c


def test_stretching_only_inventory_capacity_certificate() -> None:
    assert _collector("ok").stretched() == {}
    assert _collector("degraded").stretched() == {1: 120, 2: 120, 3: 120, 4: 7200}
    assert _collector("overloaded").stretched() == {1: 240, 2: 240, 3: 240, 4: 14_400}


def test_stretched_due_times_and_recovery() -> None:
    c = _collector("overloaded")
    groups = c.due_groups(1000.0)
    assert len(groups) == 1  # one job for the (device, source)
    due = {k[2]: t for k, t in c._due.items()}  # noqa: SLF001
    assert due == {
        "inv": 1240.0,
        "cap": 1240.0,
        "cert": 1000 + 14_400,
        "avail": 1060.0,
        "perf": 1060.0,
    }
    # the load eases: a stretched query is due at most one normal interval from now
    c.rt.infra_load.state = "ok"
    c.load_changed()
    due = {k[2]: t for k, t in c._due.items()}  # noqa: SLF001
    assert due["inv"] == 1060.0 and due["cert"] == 1000 + 3600 and due["avail"] == 1060.0


def test_stretched_interval_field_reads_the_monitor() -> None:
    m = ld.LoadMonitor(SimpleNamespace(), clock=lambda: 0.0)
    prev = ld._current  # noqa: SLF001
    try:
        ld._current = m  # noqa: SLF001
        m.stretched = {7: 240}
        assert ld.stretched_interval_s(7) == 240
        assert ld.stretched_interval_s(8) is None
    finally:
        ld._current = prev  # noqa: SLF001


async def test_collector_run_reports_lag_per_sensor() -> None:
    fc, clock = _clock()
    mon = ld.LoadMonitor(SimpleNamespace(), clock=clock)
    rt = SimpleNamespace(infra_load=mon)
    c = InfraCollector(rt, clock=lambda: 1000.0)
    assert not c.report_load  # a test clock does not feed the server's measurement
    assert InfraCollector(rt).report_load
    c.report_load = True

    async def fake_collect(gk: Any, units: Any) -> Any:
        return None

    async def fake_enqueue(gk: Any, units: Any, result: Any) -> None:
        return None

    c._collect = fake_collect  # type: ignore[method-assign] # noqa: SLF001
    c._enqueue = fake_enqueue  # type: ignore[method-assign] # noqa: SLF001
    u = _unit("inv", "inventory", [11, 12])
    await c._run_group((1, "http"), [u], 970.0)  # noqa: SLF001 - started 30 s late
    assert sum(m.count for m in mon._minutes.values()) == 2  # noqa: SLF001
    assert mon._sensors[11][0] == 30.0 and mon._sensors[12][0] == 30.0  # noqa: SLF001


# ---------------------------------------------------------------- with the database
@requires_db
async def test_network_scheduler_reports_lag_and_is_never_stretched(
    rt: Any, admin: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    dev = await make_device(admin, name="lag-dev")
    s = await make_sensor(admin, dev["id"], "ping", name="Ping", interval_s=60)
    mon = ld.LoadMonitor(rt)
    mon.st = ld.LoadState("overloaded")
    monkeypatch.setattr(rt, "infra_load", mon)

    async def fake_check(ctx: Any, sem: Any) -> Any:
        return (
            CheckResult(True, "", {"latency_ms": 1.0, "packet_loss_pct": 0}),
            1.0,
            datetime.now(UTC),
        )

    monkeypatch.setattr(sched_mod, "execute_check", fake_check)
    sch = Scheduler(rt)
    loop_now = asyncio.get_running_loop().time()
    sch._push(s["id"], 60, loop_now - 12.0)  # noqa: SLF001 - due 12 s ago
    task = asyncio.create_task(sch._loop())  # noqa: SLF001
    try:
        for _ in range(100):
            await asyncio.sleep(0.05)
            if s["id"] in mon._sensors:  # noqa: SLF001
                break
        await sch.idle()
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    lag = mon._sensors[s["id"]][0]  # noqa: SLF001
    assert 12.0 <= lag < 20.0
    m = next(iter(mon._minutes.values()))  # noqa: SLF001
    assert m.count == 1 and m.rows == 2
    # the network sensor's next run is one interval after the scheduled one, never stretched
    entry = sch._entries[s["id"]]  # noqa: SLF001
    assert entry.scheduled == pytest.approx(loop_now - 12.0 + 60, abs=0.01)


@requires_db
async def test_get_infra_load_shape_roles_and_off(
    rt: Any, admin: httpx.AsyncClient, viewer: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    mon = ld.LoadMonitor(rt)
    monkeypatch.setattr(rt, "infra_load", mon)  # sensor ids are reused after a TRUNCATE
    for f in mon.features:
        assert not rt.features.enabled(f)  # every infra area OFF: still available
    dev = await make_device(admin, name="slow-dev")
    s = await make_sensor(admin, dev["id"], "ping", name="Slow ping")
    rt.infra_load.observe(s["id"], 42.0, 2)
    rt.infra_load.observe(999_999, 99.0)  # a deleted sensor is skipped
    r = await admin.get("/api/infra/load")
    assert r.status_code == 200, r.text
    body = r.json()
    assert set(body) == INFRA_KEYS
    assert body["state"] in ld.STATES
    assert body["result_queue_max"] >= 100 and body["write_failures"] == 0
    assert body["slowest"][0] == {
        "sensor_id": s["id"],
        "name": "Slow ping",
        "device_name": "slow-dev",
        "lag_s": 42.0,
    }
    assert all(x["sensor_id"] != 999_999 for x in body["slowest"])
    assert body["since"].endswith("Z")
    assert (await viewer.get("/api/infra/load")).status_code == 403


@contextmanager
def _in_use(rt: Any) -> Iterator[None]:
    """[1.11 stage D] infrastructure in use (the collector's plan has a device)."""
    from netmon.infra.bindings import service as svc

    real = svc.infra_in_use
    svc.infra_in_use = lambda _rt: True  # type: ignore[assignment]
    try:
        yield
    finally:
        svc.infra_in_use = real  # type: ignore[assignment]


async def _events(rt: Any) -> list[str]:
    async with rt.sessionmaker() as session:
        rows = await session.execute(
            text("SELECT message FROM events WHERE kind = 'system' ORDER BY id")
        )
        return [r[0] for r in rows]


@requires_db
async def test_state_change_events_and_frames_only_while_infra_on(
    rt: Any, admin: httpx.AsyncClient
) -> None:
    q: asyncio.Queue = asyncio.Queue()
    rt.hub.listeners.append(q)
    try:
        before = await _events(rt)
        fc, clock = _clock()
        mon = ld.LoadMonitor(rt, clock=clock)
        # OFF: 5 late minutes -> degraded, measured, but no event and no frame
        for _ in range(5):
            mon.observe(1, 45.0)
            fc.advance(60)
            await mon.tick()
        assert mon.state == "degraded"
        assert await _events(rt) == before
        assert not [m for m in _drain(q) if m["type"] == "infra.load"]
        # in use ([1.11 stage D] no area toggle: the collector's plan has a device): the next
        # change writes one system event and one admins-only frame
        with _in_use(rt):
            mon.observe(1, 150.0)
            fc.advance(60)
            assert await mon.tick() == ["overloaded"]
        after = await _events(rt)
        assert after[len(before) :] == ["Monitoring is overloaded: p95 delay 150 s"]
        frames = [m for m in _drain(q) if m["type"] == "infra.load"]
        assert len(frames) == 1
        assert frames[0]["data"] == {"state": "overloaded", "lag_p95_s": 150.0}
        assert frames[0]["admin_only"] is True
        assert mon.snapshot()["since"] == fc.now().strftime("%Y-%m-%dT%H:%M:00Z")
    finally:
        rt.hub.listeners.remove(q)


@requires_db
async def test_thresholds_come_from_settings(rt: Any, admin: httpx.AsyncClient) -> None:
    r = await admin.put(
        "/api/settings", json={"infra_lag_warning_s": 5, "infra_lag_critical_s": 10}
    )
    assert r.status_code == 200, r.text
    try:
        fc, clock = _clock()
        mon = ld.LoadMonitor(rt, clock=clock)
        for _ in range(5):
            mon.observe(1, 8.0)
            fc.advance(60)
            await mon.tick()
        assert mon.state == "degraded"
    finally:
        await admin.put(
            "/api/settings", json={"infra_lag_warning_s": 30, "infra_lag_critical_s": 120}
        )


@requires_db
async def test_gap_and_idle_minutes_recover(rt: Any) -> None:
    fc, clock = _clock()
    mon = ld.LoadMonitor(rt, clock=clock)
    mon.st = ld.LoadState("overloaded")
    fc.advance(3 * 86_400)  # a long gap: idle minutes count as on time
    assert await mon.tick() == ["ok"]
    assert len(mon._minutes) == 0  # noqa: SLF001


def _drain(q: asyncio.Queue) -> list[dict[str, Any]]:
    out = []
    while not q.empty():
        out.append(q.get_nowait())
    return out


# ---------------------------------------------------------------- IT-X28 runs due, not started
def _gk_unit(dev: int, sensors: list[int], interval: int = 60) -> Unit:
    q = ResolvedQuery(binding_id=dev, query_id="q", kind="synthetic", fields={}, timeout_s=5.0)
    return Unit(
        key=("b", dev, "q"),
        device_id=dev,
        source="http",
        binding_id=dev,
        query=q,
        interval_s=interval,
        priority_class="availability",
        targets=[Target(s, "sensor", "q", dev) for s in sensors],
    )


async def test_stalled_collector_turns_degraded_and_names_the_waiting_sensors() -> None:
    """Concurrency 1 held by a hung job: nothing starts, so no run reports lag; the waiting
    runs are sampled at each minute close -> late after 5 evaluated minutes, `slowest`
    names them, and they are not counted as runs. OFF: no event, no frame."""
    from netmon.infra.collector.runtime import Plan

    fc, clock = _clock()
    rt = SimpleNamespace(features=None, hub=None)
    mon = ld.LoadMonitor(rt, clock=clock)
    c = InfraCollector(rt, clock=clock)
    rt.infra_collector = c
    c.report_load = True
    c.running = True
    c.settings["infra_first_collection_spread_s"] = 0
    c._sem = asyncio.Semaphore(1)  # noqa: SLF001
    await c._sem.acquire()  # noqa: SLF001 - the hung job holds the only slot
    plan = Plan()
    for dev, sids in ((1, [21, 22]), (2, [23])):
        u = _gk_unit(dev, sids)
        plan.units[u.key] = u
    c.install_plan(plan)
    tasks: list[asyncio.Task[Any]] = []
    try:
        states: list[str] = []
        for minute in range(6):
            for gk, units, due in c.due_groups():
                tasks.append(asyncio.create_task(c._run_group(gk, units, due)))  # noqa: SLF001
            await asyncio.sleep(0)
            assert c._slot_wait  # noqa: SLF001 - jobs wait for the slot
            fc.advance(60)
            states += await mon.tick()
            if minute < 4:
                assert mon.state == "ok", minute
        # the 5th late minute leaves `ok`; its p95 (~300 s) is above the critical delay
        # (120 s), so straight to `overloaded` (data-model § Load state)
        assert states == ["overloaded"]
        assert {sid for sid, _ in mon.slowest_ids(10)} == {21, 22, 23}
        assert mon.runs_total == 0  # waiting runs are samples, not runs
        assert mon.snapshot()["lag_p95_s"] > 30
    finally:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    assert c._slot_wait == {}  # noqa: SLF001 - a cancelled waiter leaves nothing behind
    # a stopped collector reports nothing waiting
    c.running = False
    assert c.waiting() == []


async def test_one_slow_target_among_many_on_time_stays_ok() -> None:
    fc, clock = _clock()
    rt = SimpleNamespace(features=None, hub=None)
    mon = ld.LoadMonitor(rt, clock=clock)
    c = InfraCollector(rt, clock=clock)
    rt.infra_collector = c
    c.report_load = True
    c.running = True
    c._slot_wait[1] = ([99], clock() - 600)  # noqa: SLF001 - one job stuck for 10 min
    for _ in range(12):
        mon.observe_many(list(range(1, 101)), 0.2)  # 100 sensors on time each minute
        fc.advance(60)
        assert await mon.tick() == []
    assert mon.state == "ok"
    assert mon.slowest_ids(10)[0][0] == 99  # still named as the slowest


def test_test_clock_collector_reports_nothing_waiting() -> None:
    c = InfraCollector(SimpleNamespace(), clock=lambda: 1000.0)
    c.running = True
    c._slot_wait[1] = ([5], 10.0)  # noqa: SLF001
    assert c.waiting() == []  # report_load is off with a test clock (as for lag)


@requires_db
async def test_network_scheduler_runs_waiting_for_a_slot_are_sampled(
    rt: Any, admin: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every slot busy: the started-but-waiting run is reported with its age; once the slot is
    free it runs at the same time as before (observation only) and nothing is left waiting."""
    dev = await make_device(admin, name="slot-dev")
    s = await make_sensor(admin, dev["id"], "ping", name="Ping", interval_s=60)
    sem = asyncio.Semaphore(1)
    monkeypatch.setattr(rt, "semaphore", sem)
    mon = ld.LoadMonitor(rt)
    monkeypatch.setattr(rt, "infra_load", mon)
    ran: list[float] = []

    async def fake_check(ctx: Any, slot: Any) -> Any:
        async with slot:
            ran.append(asyncio.get_running_loop().time())
            return (
                CheckResult(True, "", {"latency_ms": 1.0, "packet_loss_pct": 0}),
                1.0,
                datetime.now(UTC),
            )

    monkeypatch.setattr(sched_mod, "execute_check", fake_check)
    await sem.acquire()  # every slot busy
    sch = Scheduler(rt)
    monkeypatch.setattr(rt, "scheduler", sch)
    loop_now = asyncio.get_running_loop().time()
    sch._push(s["id"], 60, loop_now - 12.0)  # noqa: SLF001 - due 12 s ago
    task = asyncio.create_task(sch._loop())  # noqa: SLF001
    try:
        for _ in range(100):
            await asyncio.sleep(0.02)
            if sch.waiting():
                break
        (sid, age), *rest = sch.waiting()
        assert sid == s["id"] and 12.0 <= age < 20.0 and rest == []
        assert (s["id"], pytest.approx(age, abs=1.0)) in mon.waiting_samples()
        sem.release()
        await sch.idle()
        assert len(ran) == 1 and sch.waiting() == []
        entry = sch._entries[s["id"]]  # noqa: SLF001 - scheduling unchanged
        assert entry.scheduled == pytest.approx(loop_now - 12.0 + 60, abs=0.01)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


# ---------------------------------------------------------------- IT-X22 health details
HEALTH_KEYS_BEFORE = {  # GET /api/health/details as built before IT-X22
    "status",
    "version",
    "database",
    "timescale",
    "poller",
    "sensors_scheduled",
    "uptime_s",
    "test_mode",
    "trgm",
    "ingest",
    "flows_rollup",
    "kerberos",
    "assistant",
}


@requires_db
async def test_health_details_infra_load_word(
    rt: Any, admin: httpx.AsyncClient, viewer: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    mon = ld.LoadMonitor(rt)
    monkeypatch.setattr(rt, "infra_load", mon)
    dev = await make_device(admin, name="health-secret-dev")
    s = await make_sensor(admin, dev["id"], "ping", name="Health secret sensor", interval_s=60)
    mon.observe(s["id"], 500.0)  # a slow sensor the answer must not name
    # no infrastructure in use: exactly the keys of before
    body = (await viewer.get("/api/health/details")).json()
    assert set(body) == HEALTH_KEYS_BEFORE
    # in use ([1.11 stage D]): the state word, following the state; `status` unchanged
    with _in_use(rt):
        for state in ("ok", "degraded", "overloaded"):
            mon.st = ld.LoadState(state)
            r = await viewer.get("/api/health/details")
            body = r.json()
            assert set(body) == HEALTH_KEYS_BEFORE | {"infra_load"}
            assert body["infra_load"] == state and body["status"] == "ok"
            assert "secret" not in r.text
    assert "infra_load" not in (await viewer.get("/api/health/details")).json()
