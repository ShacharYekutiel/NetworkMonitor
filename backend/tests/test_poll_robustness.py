"""[1.10.0] ש7 poll robustness (architecture § 20, api.md § [1.10.0] Poll robustness,
data-model § [1.10.0] Poll robustness settings; `netmon.poller.guard`).

1. A result write that meets a lock held by another connection gives up after
   `poll_write_lock_timeout_ms` (or `poll_write_statement_timeout_s`), logs one WARNING, counts it
   and releases the sensor; OFF waits like before.
2. A run that stays in the scheduler's running set longer than its timeout plus the margin logs
   one WARNING per episode (first skip WARNING, then DEBUG, one line at the end).
3. `Scheduler.stuck()` lists it; `GET /api/infra/load` shows it next to the waiting runs.
4. A sensor not checked within N intervals carries `stuck: true` / `stuck_since` (additive; the
   status and every other key unchanged); paused, disabled, pending and OFF never.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import asyncpg
import httpx
import pytest

from netmon.poller import guard
from netmon.poller import scheduler as sched_mod
from netmon.poller.processor import persist
from netmon.poller.scheduler import Scheduler
from netmon.poller.types import CheckResult
from netmon.runtime import Runtime
from netmon.services.serialize import iso
from tests.conftest import _plain, make_device, make_sensor, requires_db

GUARD_LOG = "netmon.poller.guard"
SCHED_LOG = "netmon.poller.scheduler"


@pytest.fixture(autouse=True)
def _guard_defaults() -> Iterator[None]:
    guard.reset()
    guard.poller_stopped()
    yield
    guard.reset()
    guard.poller_stopped()


def _ok() -> CheckResult:
    return CheckResult(True, "", {"latency_ms": 1.0, "packet_loss_pct": 0})


class _RowLock:
    """A real row lock held by another connection, idle in transaction (the hazard)."""

    def __init__(self, rt: Runtime) -> None:
        self.rt = rt
        self.conn: asyncpg.Connection | None = None
        self.tx: Any = None

    async def hold(self, query: str, *args: Any) -> None:
        self.conn = await asyncpg.connect(_plain(self.rt.settings.database_url))
        self.tx = self.conn.transaction()
        await self.tx.start()
        await self.conn.fetch(query, *args)

    async def release(self) -> None:
        if self.conn is not None:
            await self.tx.rollback()
            await self.conn.close()
            self.conn = None


@pytest.fixture
async def row_lock(rt: Runtime) -> AsyncIterator[_RowLock]:
    lock = _RowLock(rt)
    yield lock
    await lock.release()


async def _sensor_row(rt: Runtime, sid: int) -> Any:
    conn = await asyncpg.connect(_plain(rt.settings.database_url))
    try:
        return await conn.fetchrow("SELECT status, last_check_at FROM sensors WHERE id = $1", sid)
    finally:
        await conn.close()


# ---------------------------------------------------------------- pure parts
def test_defaults_reasons_and_ranges() -> None:
    from netmon.services import settings as settings_svc

    assert guard.DEFAULTS == {
        "poll_write_timeouts_enabled": True,
        "poll_write_lock_timeout_ms": 5000,
        "poll_write_statement_timeout_s": 30,
        "poll_stuck_watch_enabled": True,
        "poll_stuck_margin_s": 60,
        "sensor_stuck_intervals": 3,
        "poll_write_failure_event_every_s": 3600,  # [1.10.0] was WRITE_FAILURE_EVENT_EVERY_S
    }
    assert set(guard.REASONS) == set(guard.DEFAULTS)  # every setting has its reason
    assert all(len(r) > 20 for r in guard.REASONS.values())
    for k, v in guard.DEFAULTS.items():
        assert settings_svc.defaults()[k] == v
        if k in guard.LIMITS:
            lo, hi = guard.LIMITS[k]
            assert lo <= v <= hi


def test_configure_ignores_out_of_range_values() -> None:
    cfg = guard.configure(
        {
            "poll_write_timeouts_enabled": False,
            "poll_write_lock_timeout_ms": 5,  # below 100
            "poll_write_statement_timeout_s": "x",
            "poll_stuck_watch_enabled": False,
            "poll_stuck_margin_s": 0,
            "sensor_stuck_intervals": 1,  # 1 is not allowed (0 or 2..)
        }
    )
    assert cfg.write_timeouts is False and cfg.stuck_watch is False
    assert cfg.lock_timeout_ms == 5000 and cfg.statement_timeout_s == 30
    assert cfg.stuck_margin_s == 0 and cfg.stuck_intervals == 3
    assert guard.configure({"sensor_stuck_intervals": 0}).stuck_intervals == 0


def test_stuck_since_rules() -> None:
    now = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
    base = dict(
        enabled=True,
        device_enabled=True,
        status="up",
        type_="ping",
        interval_s=60,
        last_check_at=now - timedelta(minutes=10),
        now=now,
    )
    assert guard.stuck_since(**base) is None  # no poller in this process
    guard.poller_started(now - timedelta(hours=1))
    assert guard.stuck_since(**base) == now - timedelta(minutes=7)  # last check + 3 x 60 s
    assert guard.stuck_since(**{**base, "last_check_at": now - timedelta(seconds=179)}) is None
    assert guard.stuck_since(**{**base, "last_check_at": None}) is None  # pending
    assert guard.stuck_since(**{**base, "enabled": False}) is None
    assert guard.stuck_since(**{**base, "device_enabled": False}) is None
    assert guard.stuck_since(**{**base, "status": "paused"}) is None
    assert guard.stuck_since(**{**base, "type_": "syslog"}) is None  # passive: not polled
    # the poller started after the last check: it gets N intervals from its own start
    guard.poller_started(now - timedelta(seconds=100))
    assert guard.stuck_since(**base) is None
    guard.poller_started(now - timedelta(seconds=200))
    assert guard.stuck_since(**base) == now - timedelta(seconds=20)
    guard.configure({"sensor_stuck_intervals": 0})  # OFF
    assert guard.stuck_since(**base) is None


# ---------------------------------------------------------------- 1. bounded result write
@requires_db
async def test_lock_held_by_another_connection_gives_up_and_releases_the_sensor(
    rt: Runtime,
    admin: httpx.AsyncClient,
    row_lock: _RowLock,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def fake_check(ctx: Any, sem: Any) -> Any:
        return _ok(), 1.0, datetime.now(UTC)

    monkeypatch.setattr(sched_mod, "execute_check", fake_check)
    guard.configure({"poll_write_lock_timeout_ms": 300})
    dev = await make_device(admin, name="locked")
    s = await make_sensor(admin, dev["id"], "ping", name="Ping")
    await row_lock.hold("SELECT id FROM sensors WHERE id = $1 FOR UPDATE", s["id"])
    sch = Scheduler(rt)
    sch._running.add(s["id"])  # noqa: SLF001 - as the loop does before the task
    sch._mark_started(s["id"], 60)  # noqa: SLF001
    caplog.set_level(logging.WARNING, logger=GUARD_LOG)
    t0 = asyncio.get_running_loop().time()
    await asyncio.wait_for(sch._run_one(s["id"]), 10)  # noqa: SLF001
    assert asyncio.get_running_loop().time() - t0 < 5  # gave up, did not hang
    assert s["id"] not in sch._running  # noqa: SLF001 - released for its next run
    assert sch._run_info == {}  # noqa: SLF001
    assert guard.counters.write_timeouts == 1 and guard.counters.lock_timeouts == 1
    warns = [r for r in caplog.records if r.name == GUARD_LOG and r.levelno == logging.WARNING]
    assert len(warns) == 1 and "300 ms" in warns[0].getMessage()
    assert (await _sensor_row(rt, s["id"]))["last_check_at"] is None  # nothing stored
    out = guard.counters_out()
    assert out["total"] == 1 and out["lock"] == 1 and out["recent"] == 1
    # the lock goes away: the next run is written
    await row_lock.release()
    sch._running.add(s["id"])  # noqa: SLF001
    await asyncio.wait_for(sch._run_one(s["id"]), 10)  # noqa: SLF001
    row = await _sensor_row(rt, s["id"])
    assert row["status"] == "up" and row["last_check_at"] is not None


@requires_db
async def test_device_lock_and_statement_timeout(
    rt: Runtime, admin: httpx.AsyncClient, row_lock: _RowLock
) -> None:
    """The root lock (device FOR UPDATE, e.g. a stuck delete) is bounded too; with a long lock
    timeout the statement timeout ends the wait."""
    guard.configure({"poll_write_lock_timeout_ms": 600_000, "poll_write_statement_timeout_s": 1})
    dev = await make_device(admin, name="locked-dev")
    s = await make_sensor(admin, dev["id"], "ping", name="Ping")
    await row_lock.hold("SELECT id FROM devices WHERE id = $1 FOR UPDATE", dev["id"])
    with pytest.raises(guard.WriteGaveUp) as ei:
        await asyncio.wait_for(persist(rt, s["id"], _ok(), 1.0, datetime.now(UTC)), 10)
    assert ei.value.kind == "statement"
    assert guard.counters.statement_timeouts == 1 and guard.counters.write_timeouts == 1


@requires_db
async def test_off_waits_for_the_lock_as_before(
    rt: Runtime, admin: httpx.AsyncClient, row_lock: _RowLock
) -> None:
    guard.configure({"poll_write_timeouts_enabled": False, "poll_write_lock_timeout_ms": 100})
    dev = await make_device(admin, name="off")
    s = await make_sensor(admin, dev["id"], "ping", name="Ping")
    await row_lock.hold("SELECT id FROM sensors WHERE id = $1 FOR UPDATE", s["id"])
    task = asyncio.create_task(persist(rt, s["id"], _ok(), 1.0, datetime.now(UTC)))
    await asyncio.sleep(1.0)
    assert not task.done()  # waits (today's behaviour)
    await row_lock.release()
    ev = await asyncio.wait_for(task, 10)
    assert ev is not None and ev.status == "up"
    assert guard.counters.write_timeouts == 0
    assert await _system_events(rt) == []  # OFF: no event, no field
    assert "last_write_failed_at" not in (await admin.get(f"/api/sensors/{s['id']}")).json()


@requires_db
async def test_healthy_write_unchanged_and_timeouts_are_local(
    rt: Runtime, admin: httpx.AsyncClient
) -> None:
    """ON and nothing held: the check is written as before; the timeouts are transaction-local
    (the pooled connection does not keep them)."""
    dev = await make_device(admin, name="healthy")
    s = await make_sensor(admin, dev["id"], "ping", name="Ping")
    ev = await persist(rt, s["id"], _ok(), 1.0, datetime.now(UTC))
    assert ev is not None and ev.status == "up"
    async with rt.sessionmaker() as session:
        from sqlalchemy import text

        lt = (await session.execute(text("SHOW lock_timeout"))).scalar_one()
        await guard.apply_write_timeouts(session)
        inside = (await session.execute(text("SHOW lock_timeout"))).scalar_one()
        await session.rollback()
        after = (await session.execute(text("SHOW lock_timeout"))).scalar_one()
    assert inside == "5s" and lt == after and after != "5s"
    assert guard.counters.write_timeouts == 0


@requires_db
async def test_run_now_answers_503_when_the_write_gives_up(
    rt: Runtime,
    admin: httpx.AsyncClient,
    row_lock: _RowLock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from netmon.api import sensors as api_sensors

    async def fake_check(ctx: Any, sem: Any) -> Any:
        return _ok(), 1.0, datetime.now(UTC)

    monkeypatch.setattr(api_sensors, "execute_check", fake_check)
    guard.configure({"poll_write_lock_timeout_ms": 200})
    dev = await make_device(admin, name="run-now")
    s = await make_sensor(admin, dev["id"], "ping", name="Ping")
    await row_lock.hold("SELECT id FROM sensors WHERE id = $1 FOR UPDATE", s["id"])
    r = await admin.post(f"/api/sensors/{s['id']}/run")
    assert r.status_code == 503, r.text
    body = r.json()["error"]
    assert body["code"] == "check_not_saved"
    assert body["details"] == [{"reason": "lock_timeout"}]
    await row_lock.release()
    r = await admin.post(f"/api/sensors/{s['id']}/run")
    assert r.status_code == 200, r.text


# ---------------------------------------------------------------- 2 / 3. runs that do not finish
@requires_db
async def test_episode_warning_once_stuck_list_and_recovery(
    rt: Runtime,
    admin: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    gate = asyncio.Event()

    async def hung_check(ctx: Any, sem: Any) -> Any:
        await gate.wait()
        return _ok(), 1.0, datetime.now(UTC)

    monkeypatch.setattr(sched_mod, "execute_check", hung_check)
    dev = await make_device(admin, name="hung")
    s = await make_sensor(admin, dev["id"], "ping", name="Ping", interval_s=30)
    sid = s["id"]
    sch = Scheduler(rt)
    now = asyncio.get_running_loop().time()
    sch._push(sid, 30, now - 1)  # noqa: SLF001 - due now
    caplog.set_level(logging.DEBUG, logger=SCHED_LOG)
    loop_task = asyncio.create_task(sch._loop())  # noqa: SLF001
    try:
        for _ in range(100):
            await asyncio.sleep(0.02)
            if sid in sch._running and sch._run_info[sid][1] == 30.0:  # noqa: SLF001
                break
        assert sch._run_info[sid][1] == 30.0  # noqa: SLF001 - the check's timeout (ctx)
        assert sch.stuck() == []  # within its timeout + margin
        sch._skip(sid)  # noqa: SLF001 - a skip while healthy: DEBUG as before
        assert not [r for r in caplog.records if r.levelno >= logging.WARNING]
        # the run started 1000 s ago (timeout 30 + margin 60 = 90 s)
        started = asyncio.get_running_loop().time() - 1000
        sch._run_info[sid] = (started, 30.0)  # noqa: SLF001
        stuck = sch.stuck()
        assert [(x[0], x[2]) for x in stuck] == [(sid, 90.0)] and stuck[0][1] >= 1000
        for _ in range(3):
            sch._watch_running()  # noqa: SLF001
            sch._skip(sid)  # noqa: SLF001
        # the loop's own pass and skip (the entry is due again)
        sch._push(sid, 30, asyncio.get_running_loop().time() - 1)  # noqa: SLF001
        sch._wake.set()  # noqa: SLF001
        await asyncio.sleep(0.1)
        warns = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
        assert len(warns) == 2, warns  # once per episode: the episode and its first skip
        assert "longer than its check timeout" in warns[0] and "90 s" in warns[0]
        assert "skipping this run" in warns[1]
        assert sch._episodes[sid] >= 4  # noqa: SLF001 - skips counted
        # the run ends: one line, the list is empty, the next episode warns again
        caplog.clear()
        gate.set()
        await sch.idle()
        assert sid not in sch._running and sch.stuck() == []  # noqa: SLF001
        infos = [r.getMessage() for r in caplog.records if r.levelno == logging.INFO]
        assert len(infos) == 1 and "finished its run" in infos[0] and "resume" in infos[0]
        assert sch._episodes == {} and sch._run_info == {}  # noqa: SLF001
    finally:
        gate.set()
        loop_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await loop_task
        await sch.idle()


async def test_stuck_watch_off_is_debug_only(caplog: pytest.LogCaptureFixture) -> None:
    guard.configure({"poll_stuck_watch_enabled": False})
    sch = Scheduler(None)  # type: ignore[arg-type] - no runtime needed for the bookkeeping
    sch._running.add(7)  # noqa: SLF001
    sch._run_info[7] = (asyncio.get_running_loop().time() - 10_000, 10.0)  # noqa: SLF001
    caplog.set_level(logging.DEBUG, logger=SCHED_LOG)
    sch._watch_running()  # noqa: SLF001
    sch._skip(7)  # noqa: SLF001
    assert sch.stuck() == []
    levels = [r.levelno for r in caplog.records if r.name == SCHED_LOG]
    assert levels == [logging.DEBUG]
    assert sch._episodes == {}  # noqa: SLF001
    sch._finished(7)  # noqa: SLF001
    assert [r.levelno for r in caplog.records if r.name == SCHED_LOG] == [logging.DEBUG]


@requires_db
async def test_infra_load_lists_stuck_runs_and_write_timeouts(
    rt: Runtime, admin: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from netmon.infra import load as ld

    monkeypatch.setattr(rt, "infra_load", ld.LoadMonitor(rt))
    dev = await make_device(admin, name="sw-1")
    s = await make_sensor(admin, dev["id"], "ping", name="Ping")

    class FakeScheduler:
        def stuck(self) -> list[tuple[int, float, float]]:
            return [(s["id"], 250.04, 180.0), (999_999, 500.0, 90.0)]  # deleted: skipped

    monkeypatch.setattr(rt, "scheduler", FakeScheduler())
    guard.write_gave_up(s["id"], "lock", datetime.now(UTC))
    body = (await admin.get("/api/infra/load")).json()
    assert body["stuck_runs"] == [
        {
            "sensor_id": s["id"],
            "name": "Ping",
            "device_name": "sw-1",
            "running_s": 250.0,
            "limit_s": 180.0,
        }
    ]
    pwt = body["poll_write_timeouts"]
    assert pwt["total"] == 1 and pwt["lock"] == 1 and pwt["statement"] == 0
    assert pwt["recent"] == 1 and isinstance(pwt["last_at"], str)
    monkeypatch.setattr(rt, "scheduler", None)
    body = (await admin.get("/api/infra/load")).json()
    assert body["stuck_runs"] == []


# ---------------------------------------------------------------- 4. the "stuck" marker
async def _set_checked(rt: Runtime, sid: int, at: datetime | None, status: str = "up") -> None:
    conn = await asyncpg.connect(_plain(rt.settings.database_url))
    try:
        await conn.execute(
            "UPDATE sensors SET last_check_at = $1, status = $2 WHERE id = $3", at, status, sid
        )
    finally:
        await conn.close()


@requires_db
async def test_stuck_marker_in_the_sensor_api(rt: Runtime, admin: httpx.AsyncClient) -> None:
    dev = await make_device(admin, name="core")
    s = await make_sensor(admin, dev["id"], "ping", name="Ping", interval_s=60)
    other = await make_sensor(admin, dev["id"], "ping", name="Ping 2", interval_s=60)
    sid = s["id"]
    last = datetime.now(UTC).replace(microsecond=0) - timedelta(minutes=10)
    await _set_checked(rt, sid, last, "down")
    await _set_checked(rt, other["id"], datetime.now(UTC))
    before = (await admin.get(f"/api/sensors/{sid}")).json()
    assert "stuck" not in before and "stuck_since" not in before  # no poller here
    guard.poller_started(datetime.now(UTC) - timedelta(hours=1))
    got = (await admin.get(f"/api/sensors/{sid}")).json()
    assert got["stuck"] is True and got["stuck_since"] == iso(last + timedelta(seconds=180))
    # additive only: every other key and value as before (the status stays `down`)
    assert {k: v for k, v in got.items() if k not in ("stuck", "stuck_since")} == before
    assert got["status"] == "down"
    items = (await admin.get(f"/api/sensors?device_id={dev['id']}")).json()["items"]
    marks = {i["id"]: (i.get("stuck"), i.get("stuck_since")) for i in items}
    assert marks == {sid: (True, got["stuck_since"]), other["id"]: (None, None)}
    # pending (never checked) is not stuck
    await _set_checked(rt, sid, None, "unknown")
    assert "stuck" not in (await admin.get(f"/api/sensors/{sid}")).json()
    await _set_checked(rt, sid, last)
    # paused sensor / disabled device: never stuck
    r = await admin.patch(f"/api/sensors/{sid}", json={"enabled": False})
    assert r.status_code == 200 and "stuck" not in r.json()
    await admin.patch(f"/api/sensors/{sid}", json={"enabled": True})
    await _set_checked(rt, sid, last)
    assert (await admin.get(f"/api/sensors/{sid}")).json()["stuck"] is True
    await admin.patch(f"/api/devices/{dev['id']}", json={"enabled": False})
    await _set_checked(rt, sid, last)  # keep the old check; the device stays disabled
    assert "stuck" not in (await admin.get(f"/api/sensors/{sid}")).json()
    await admin.patch(f"/api/devices/{dev['id']}", json={"enabled": True})
    await _set_checked(rt, sid, last)
    # N from the settings (PUT applies at once); 0 = OFF
    r = await admin.put("/api/settings", json={"sensor_stuck_intervals": 20})
    assert r.status_code == 200, r.text
    assert "stuck" not in (await admin.get(f"/api/sensors/{sid}")).json()  # 10 min < 20 min
    r = await admin.put("/api/settings", json={"sensor_stuck_intervals": 0})
    assert "stuck" not in (await admin.get(f"/api/sensors/{sid}")).json()
    r = await admin.put("/api/settings", json={"sensor_stuck_intervals": 3})
    assert (await admin.get(f"/api/sensors/{sid}")).json()["stuck"] is True


@requires_db
async def test_scheduler_start_and_stop_set_the_reference(
    rt: Runtime, admin: httpx.AsyncClient
) -> None:
    sch = Scheduler(rt)
    try:
        await sch.start()
        since = guard.poller_since()
        assert since is not None and abs((datetime.now(UTC) - since).total_seconds()) < 5
    finally:
        await sch.stop()
    assert guard.poller_since() is None


# ---------------------------------------------------------------- settings
@requires_db
async def test_settings_validation_and_apply(rt: Runtime, admin: httpx.AsyncClient) -> None:
    s = (await admin.get("/api/settings")).json()
    assert {k: s[k] for k in guard.KEYS} == guard.DEFAULTS
    for bad in (
        {"sensor_stuck_intervals": 1},
        {"sensor_stuck_intervals": 1001},
        {"sensor_stuck_intervals": -1},
        {"poll_write_lock_timeout_ms": 99},
        {"poll_write_lock_timeout_ms": 600_001},
        {"poll_write_statement_timeout_s": 0},
        {"poll_stuck_margin_s": 86_401},
    ):
        r = await admin.put("/api/settings", json=bad)
        assert r.status_code == 422, (bad, r.text)
    new = {
        "poll_write_timeouts_enabled": False,
        "poll_write_lock_timeout_ms": 2500,
        "poll_write_statement_timeout_s": 10,
        "poll_stuck_watch_enabled": False,
        "poll_stuck_margin_s": 0,
        "sensor_stuck_intervals": 5,
        "poll_write_failure_event_every_s": 3600,
    }
    r = await admin.put("/api/settings", json=new)
    assert r.status_code == 200, r.text
    assert {k: r.json()[k] for k in guard.KEYS} == new
    cfg = guard.config()
    assert (cfg.write_timeouts, cfg.lock_timeout_ms, cfg.statement_timeout_s) == (False, 2500, 10)
    assert (cfg.stuck_watch, cfg.stuck_margin_s, cfg.stuck_intervals) == (False, 0, 5)
    s = (await admin.get("/api/settings")).json()
    assert {k: s[k] for k in guard.KEYS} == new


# ---------------------------------------------------------------- visible data loss (follow-up)
async def _system_events(rt: Runtime) -> list[Any]:
    await rt.drain()
    conn = await asyncpg.connect(_plain(rt.settings.database_url))
    try:
        return await conn.fetch(
            "SELECT kind, message, sensor_id, device_id, sensor_name, device_name FROM events "
            "WHERE kind = 'system' AND message LIKE 'The result of a check of %' ORDER BY id"
        )
    finally:
        await conn.close()


async def _give_up(rt: Runtime, sid: int) -> None:
    with pytest.raises(guard.WriteGaveUp):
        await asyncio.wait_for(persist(rt, sid, _ok(), 1.0, datetime.now(UTC)), 10)


@requires_db
async def test_give_up_writes_one_system_event_per_episode(
    rt: Runtime, admin: httpx.AsyncClient, row_lock: _RowLock
) -> None:
    guard.configure({"poll_write_lock_timeout_ms": 300})
    dev = await make_device(admin, name="busy-sw")
    s = await make_sensor(admin, dev["id"], "ping", name="Ping")
    sid = s["id"]
    want = (
        "The result of a check of Ping on busy-sw could not be saved: the database was busy "
        "(lock wait over 300 ms). The sensor will run again at its next time."
    )
    # FOR UPDATE: the event row's foreign-key check would wait for the same lock, so the event
    # is written with the names only
    await row_lock.hold("SELECT id FROM sensors WHERE id = $1 FOR UPDATE", sid)
    await _give_up(rt, sid)
    await _give_up(rt, sid)  # same episode: no second event
    evs = await _system_events(rt)
    assert [dict(e) for e in evs] == [
        {
            "kind": "system",
            "message": want,
            "sensor_id": None,
            "device_id": None,
            "sensor_name": "Ping",
            "device_name": "busy-sw",
        }
    ]
    assert guard.counters.write_timeouts == 2  # every give-up is still counted
    await row_lock.release()
    # a successful write ends the episode; a new one within the hour: rate-limited
    assert await persist(rt, sid, _ok(), 1.0, datetime.now(UTC)) is not None
    # FOR NO KEY UPDATE blocks the check's write but not the event's foreign keys: linked
    await row_lock.hold("SELECT id FROM sensors WHERE id = $1 FOR NO KEY UPDATE", sid)
    await _give_up(rt, sid)
    assert len(await _system_events(rt)) == 1
    guard._event_at[sid] -= timedelta(seconds=guard.config().write_failure_event_every_s + 1)  # noqa: SLF001
    await row_lock.release()
    assert await persist(rt, sid, _ok(), 1.0, datetime.now(UTC)) is not None
    await row_lock.hold("SELECT id FROM sensors WHERE id = $1 FOR NO KEY UPDATE", sid)
    await _give_up(rt, sid)
    evs = await _system_events(rt)
    assert len(evs) == 2
    assert evs[1]["message"] == want and evs[1]["sensor_id"] == sid
    assert evs[1]["device_id"] == dev["id"]
    # the event log shows it; it is not an alert (no notification rows, no status change)
    r = await admin.get("/api/events", params={"kind": "system"})
    assert r.status_code == 200 and want in [e["message"] for e in r.json()["items"]]


@requires_db
async def test_last_write_failed_at_on_the_detail_only(
    rt: Runtime, admin: httpx.AsyncClient, row_lock: _RowLock
) -> None:
    guard.configure({"poll_write_lock_timeout_ms": 200})
    dev = await make_device(admin, name="detail-sw")
    s = await make_sensor(admin, dev["id"], "ping", name="Ping")
    sid = s["id"]
    before = (await admin.get(f"/api/sensors/{sid}")).json()
    listed = (await admin.get(f"/api/sensors?device_id={dev['id']}")).json()
    assert "last_write_failed_at" not in before
    await row_lock.hold("SELECT id FROM sensors WHERE id = $1 FOR NO KEY UPDATE", sid)
    await _give_up(rt, sid)
    await row_lock.release()
    got = (await admin.get(f"/api/sensors/{sid}")).json()
    at = got.pop("last_write_failed_at")
    assert at == iso(guard._write_failed[sid])  # noqa: SLF001
    assert got == before  # additive only
    # the list endpoint is unchanged
    assert (await admin.get(f"/api/sensors?device_id={dev['id']}")).json() == listed
    # protection OFF: no field
    guard.configure({"poll_write_timeouts_enabled": False})
    assert "last_write_failed_at" not in (await admin.get(f"/api/sensors/{sid}")).json()
    guard.configure({"poll_write_lock_timeout_ms": 200})
    assert "last_write_failed_at" in (await admin.get(f"/api/sensors/{sid}")).json()
    # the next successful write clears it
    assert await persist(rt, sid, _ok(), 1.0, datetime.now(UTC)) is not None
    assert "last_write_failed_at" not in (await admin.get(f"/api/sensors/{sid}")).json()
    # a successful check stamped after the give-up also hides it (whatever wrote it)
    guard._write_failed[sid] = datetime.now(UTC) - timedelta(hours=1)  # noqa: SLF001
    assert "last_write_failed_at" not in (await admin.get(f"/api/sensors/{sid}")).json()
