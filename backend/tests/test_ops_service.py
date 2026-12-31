"""[ops] The operations service (netmon.operations.service): migration 0031, start / progress /
finish, the flush loop (one UPDATE per interval for every operation), throttled owner-only
frames, failure details, detached handles, the startup sweep, the shutdown and the measured
cost of progress()."""

from __future__ import annotations

import asyncio
import importlib.util
import secrets
import time
import tracemalloc
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import asyncpg
import pytest
from sqlalchemy import event, text

from netmon.db.engine import make_engine
from netmon.db.migrate import migration_head, run_migrations
from netmon.operations import FileSpec, ResultRef, Target, registry, sanitize
from netmon.operations.service import OperationsService
from netmon.runtime import Runtime
from tests.conftest import TEST_DATABASE_URL, _plain, db_url_for, requires_db

pytestmark = requires_db


# ---------------------------------------------------------------------------- helpers
@pytest.fixture
async def ops(rt: Runtime, admin: Any) -> AsyncIterator[OperationsService]:
    """The live service with fast intervals; leftovers finished afterwards."""
    svc: OperationsService = rt.operations
    saved = (svc.flush_interval_s, svc.frame_interval_s, svc.failure_details_max)
    svc.flush_interval_s, svc.frame_interval_s = 0.2, 0.05
    svc.stats = dict.fromkeys(svc.stats, 0)
    yield svc
    for h in svc.live_handles():
        await h.finish("failed")
    svc.flush_interval_s, svc.frame_interval_s, svc.failure_details_max = saved


async def user_id(rt: Runtime, name: str = "admin") -> int:
    async with rt.sessionmaker() as s:
        return int(
            (
                await s.execute(text("SELECT id FROM users WHERE username = :n"), {"n": name})
            ).scalar()
        )


async def add_user(rt: Runtime, name: str, role: str = "admin") -> int:
    async with rt.sessionmaker() as s:
        uid = (
            await s.execute(
                text(
                    "INSERT INTO users (username, password_hash, role, language, is_active, "
                    "token_version, source, preferences) "
                    "VALUES (:n, 'x', :r, 'en', true, 0, 'local', '{}') "
                    "RETURNING id"
                ),
                {"n": name, "r": role},
            )
        ).scalar()
        await s.commit()
    return int(uid)


async def row(rt: Runtime, op_id: int) -> Any:
    async with rt.sessionmaker() as s:
        return (await s.execute(text("SELECT * FROM operations WHERE id = :i"), {"i": op_id})).one()


def frames(rt: Runtime) -> asyncio.Queue[dict[str, Any]]:
    q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=1_000_000)
    rt.hub.listeners.append(q)
    return q


def drain(q: asyncio.Queue[dict[str, Any]], type_: str | None = None) -> list[dict[str, Any]]:
    out = []
    while not q.empty():
        m = q.get_nowait()
        if type_ is None or m["type"] == type_:
            out.append(m)
    return out


class StatementCounter:
    def __init__(self, rt: Runtime, needle: str) -> None:
        self.n = 0
        self.needle = needle
        self.engine = rt.engine.sync_engine  # type: ignore[union-attr]

    def __enter__(self) -> StatementCounter:
        event.listen(self.engine, "before_cursor_execute", self._on)
        return self

    def __exit__(self, *a: Any) -> None:
        event.remove(self.engine, "before_cursor_execute", self._on)

    def _on(self, conn: Any, cursor: Any, statement: str, *a: Any) -> None:
        if self.needle in statement:
            self.n += 1


# ---------------------------------------------------------------------------- migration
def _alembic(engine_conn: Any, action: str, rev: str) -> None:
    from alembic import command

    from netmon.db.migrate import _alembic_config

    cfg = _alembic_config()
    cfg.attributes["connection"] = engine_conn
    getattr(command, action)(cfg, rev)


def _ops_migration() -> Any:
    """The migration that creates `operations` (found by content: its number is provisional)."""
    versions = Path(registry.__file__).parents[1] / "migrations" / "versions"
    for p in sorted(versions.glob("*.py")):
        if "CREATE TABLE IF NOT EXISTS operations (" in p.read_text():
            spec = importlib.util.spec_from_file_location(f"m_{p.stem}", p)
            assert spec is not None and spec.loader is not None
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            return mod
    raise AssertionError("no operations migration")


@pytest.mark.parametrize("mode", ["timescale", "fallback"])
async def test_migration_up_down_up(mode: str, rt: Runtime) -> None:
    from netmon.db import timescale

    assert TEST_DATABASE_URL
    if mode == "timescale" and rt.settings.netmon_disable_timescale:
        pytest.skip("suite runs in forced fallback mode")
    mig = _ops_migration()
    name = f"netmon_test_ops_{secrets.token_hex(3)}"
    admin = await asyncpg.connect(_plain(TEST_DATABASE_URL))
    await admin.execute(f'CREATE DATABASE "{name}"')
    engine = make_engine(db_url_for(name).replace("postgresql://", "postgresql+asyncpg://"))
    url = _plain(db_url_for(name))

    async def q(sql: str) -> Any:
        conn = await asyncpg.connect(url)
        try:
            return await conn.fetchval(sql)
        finally:
            await conn.close()

    try:
        await run_migrations(engine)
        enabled = await timescale.bootstrap(engine, 90, disabled=(mode == "fallback"))
        if mode == "timescale" and not enabled:
            pytest.skip("TimescaleDB not available")
        assert await q("SELECT to_regclass('operations') IS NOT NULL")
        assert await q("SELECT to_regclass('operation_failures') IS NOT NULL")
        assert await q("SELECT to_regclass('ux_operations_request') IS NOT NULL")
        assert await q("SELECT to_regclass('operation_results') IS NOT NULL")
        assert await q("SELECT to_regclass('ix_operation_results_outcome') IS NOT NULL")
        n_cols = (
            "SELECT count(*) FROM information_schema.columns WHERE column_name = 'configured_by' "
            "AND table_name IN ('discovery_profiles', 'reports')"
        )
        assert await q(n_cols) == 2
        # a plain table in both modes
        if mode == "timescale":
            assert not await q(
                "SELECT EXISTS (SELECT 1 FROM timescaledb_information.hypertables "
                "WHERE hypertable_name = 'operations')"
            )
        conn = await asyncpg.connect(url)
        try:
            uid = await conn.fetchval(
                "INSERT INTO users (username, password_hash, role, language, is_active, "
                "token_version, source) VALUES ('user1', 'x', 'admin', 'en', true, 0, 'local') "
                "RETURNING id"
            )
            await conn.execute(
                "INSERT INTO operations (user_id, kind, state) VALUES ($1, 'x', 'running')", uid
            )
            with pytest.raises(asyncpg.CheckViolationError):  # finished_at <-> state
                await conn.execute(
                    "INSERT INTO operations (user_id, kind, state) VALUES ($1, 'x', 'failed')", uid
                )
            with pytest.raises(asyncpg.CheckViolationError):
                await conn.execute(
                    "INSERT INTO operations (user_id, kind, state, error_code) "
                    "VALUES ($1, 'x', 'running', 'nope')",
                    uid,
                )
        finally:
            await conn.close()
        async with engine.connect() as c:
            await c.run_sync(lambda sc: _alembic(sc, "downgrade", mig.down_revision))
            await c.commit()
        assert not await q("SELECT to_regclass('operations') IS NOT NULL")
        assert not await q("SELECT to_regclass('operation_results') IS NOT NULL")
        assert await q(n_cols) == 0
        await run_migrations(engine)  # up again
        assert await q("SELECT to_regclass('operations') IS NOT NULL")
        conn = await asyncpg.connect(url)
        try:  # idempotent: the statements again over the existing objects
            for stmt in (*mig.UPGRADE, *mig.SCHEDULED_UPGRADE):
                await conn.execute(stmt)
            assert await conn.fetchval("SELECT version_num FROM alembic_version") == (
                migration_head()
            )
        finally:
            await conn.close()
    finally:
        await engine.dispose()
        await admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        await admin.close()


# ---------------------------------------------------------------------------- units
def test_registry_is_complete() -> None:
    # [1.10.0 search] + export.flow_records_csv; [on-prem] + export.flow_conversations_csv;
    # [exposure] + export.flow_exposure_csv
    assert len(registry.KINDS) == 28
    api_kinds = {k for k, v in registry.KINDS.items() if v.api}
    assert api_kinds == {
        "discovery.import",
        "sensors.bulk_impact",
        "sensors.bulk_severity",
        "sensors.bulk_event_noise",
        "sensors.bulk_delete",
        "sensors.create_many",
        "event_rules.enable_many",
        "tree.move",
        "template.apply",
        "alert_rule.existing_problems",
        "export.audit_csv",
        "export.config_zip",
        "export.ports_csv",
        "export.assistant_table",
        "export.flow_records_csv",  # [1.10.0 search]
        "export.flow_conversations_csv",  # [1.10.0 search, on-prem]
        "export.flow_exposure_csv",  # [1.10.0 search, exposure]
    }
    for k in registry.KINDS.values():
        assert k.unit is None or k.unit in registry.UNITS
        assert k.result_type is None or k.result_type in registry.RESULT_TYPES
        assert (k.handler is not None) == k.api
        if k.rerun and not k.api:
            assert k.rerun_handler
    assert not registry.KINDS["export.ports_csv"].admin
    assert registry.KINDS["export.assistant_table"].session


def test_sanitize() -> None:
    err = sanitize.error_text(
        "POST https://user:pw@hooks.example.test/services/T000/B000/abcdefSECRET?x=1 failed; "
        "community public-test password=hunter2-test\x07"
    )
    assert err is not None
    assert "abcdefSECRET" not in err and "pw@" not in err and "hunter2-test" not in err
    assert "public-test" not in err
    assert "https://hooks.example.test/…" in err
    assert "\x07" not in err
    assert len(sanitize.error_text("x" * 5000) or "") == 1000
    assert len(sanitize.message_text("y" * 5000) or "") == 500
    assert sanitize.name("token ring\x00 switch") == "token ring switch"
    p = sanitize.params(
        ("a", "b", "c", "d"), {"a": "z" * 300, "b": [1], "c": 3, "x": "no", "d": None}
    )
    assert p == {"a": "z" * 199 + "…", "c": 3, "d": None}
    assert sanitize.counters(("ok",), {"ok": 3, "bad": 1, "x": "y"}) == {"ok": 3}
    assert sanitize.exception_text(KeyError("secret-value")) == "KeyError"


# ---------------------------------------------------------------------------- lifecycle
async def test_start_progress_finish(rt: Runtime, ops: OperationsService) -> None:
    uid = await user_id(rt)
    other = await add_user(rt, "other")
    q = frames(rt)
    h = await ops.start(
        user_id=uid,
        kind="topology.refresh",
        params={"secret": "public-test", "x": 1},
        total=10,
    )
    assert h.id is not None and not h.detached
    r = await row(rt, h.id)
    assert r.state == "running" and r.params == {} and r.started_at is not None
    upd = drain(q, "operation.update")
    assert len(upd) == 1 and upd[0]["user_id"] == uid
    assert upd[0]["data"]["id"] == h.id
    op = upd[0]["data"]["operation"]
    assert op["progress"] == {"done": 0, "total": 10, "unit": "devices"}
    assert op["cancellable"] is False  # topology.refresh: no cancel
    for _ in range(5):
        h.progress(add=1, inc={"ok": 1, "nope": 3})
    h.fail_item(name="sw1", code="timeout", message="no answer from 192.0.2.1", item_type="device")
    await ops.flush()
    r = await row(rt, h.id)
    assert (r.progress_done, r.counters, r.failures_total, r.failures_stored) == (
        5,
        {"ok": 5},
        1,
        1,
    )
    h.set_result(ResultRef("topology"))
    await h.finish("partial", counters={"ok": 4, "failed": 1})
    await h.finish("succeeded")  # ignored
    r = await row(rt, h.id)
    assert r.state == "partial" and r.finished_at is not None and r.result_type == "topology"
    assert r.counters == {"ok": 4, "failed": 1}
    assert ops.get(h.id) is None
    await asyncio.sleep(0.15)
    msgs = drain(q)
    assert all(m.get("user_id") == uid for m in msgs)  # owner only
    assert not any(m.get("user_id") == other for m in msgs)
    last = [m for m in msgs if m["type"] == "operation.update"][-1]["data"]["operation"]
    assert last["state"] == "partial" and last["finished_at"] is not None
    summ = [m for m in msgs if m["type"] == "operations.summary"]
    assert summ and summ[-1]["data"] == {
        "user_id": uid,
        "summary": {
            "running": 0,
            "queued": 0,
            "unseen": 1,
            "unseen_failed": 0,
            "unseen_partial": 1,
        },
    }
    async with rt.sessionmaker() as s:
        f = (await s.execute(text("SELECT * FROM operation_failures"))).one()
    assert (f.seq, f.item_name, f.code, f.item_type) == (1, "sw1", "timeout", "device")


async def test_queued_running_cancel_and_discard(rt: Runtime, ops: OperationsService) -> None:
    uid = await user_id(rt)
    q = frames(rt)
    h = await ops.start(
        user_id=uid,
        kind="discovery.scan",
        queued=True,
        target=Target("discovery_profile", 3, "HQ\x00"),
    )
    r = await row(rt, h.id)
    assert r.state == "queued" and r.started_at is None and r.target_name == "HQ"
    h.running()
    await asyncio.sleep(0.1)  # the loop writes the state change at once
    assert (await row(rt, h.id)).state == "running"
    called = []
    h.on_cancel(lambda: called.append(1))
    assert h.can_cancel()
    await ops.request_cancel(h)
    assert called == [1] and h.cancel_requested
    assert (await row(rt, h.id)).cancel_requested_at is not None
    await h.finish("cancelled")
    assert (await row(rt, h.id)).state == "cancelled"
    h2 = await ops.start(user_id=uid, kind="ports.refresh")
    drain(q)
    await h2.discard()
    async with rt.sessionmaker() as s:
        assert (
            await s.execute(text("SELECT count(*) FROM operations WHERE id = :i"), {"i": h2.id})
        ).scalar() == 0
    rem = drain(q, "operation.removed")
    assert rem and rem[0]["data"] == {"ids": [h2.id], "finished_before": None}


async def test_failure_details_cap(rt: Runtime, ops: OperationsService) -> None:
    uid = await user_id(rt)
    ops.failure_details_max = 3
    h = await ops.start(user_id=uid, kind="sensors.bulk_delete", total=10)
    for i in range(10):
        h.fail_item(name=f"s{i}", code="batch_failed", item_type="sensor", item_id=i)
    await h.finish(h.outcome())
    r = await row(rt, h.id)
    assert (r.state, r.failures_total, r.failures_stored) == ("failed", 10, 3)
    async with rt.sessionmaker() as s:
        seqs = [
            x[0]
            for x in await s.execute(
                text("SELECT seq FROM operation_failures WHERE operation_id = :i ORDER BY seq"),
                {"i": h.id},
            )
        ]
    assert seqs == [1, 2, 3]


async def test_detached_when_the_database_fails(rt: Runtime, ops: OperationsService) -> None:
    uid = await user_id(rt)

    class Broken:
        def __call__(self) -> Any:
            raise OSError("database down")

    saved = ops.rt.sessionmaker
    ops.rt.sessionmaker = Broken()  # type: ignore[assignment]
    try:
        h = await ops.start(user_id=uid, kind="topology.refresh")
        assert h.id is None and h.detached
        h.progress(1, 2)
        h.fail_item(name="x", code="y")
        h.running()
        await h.finish("succeeded")
        await h.discard()
        with pytest.raises(OSError):
            await ops.start(user_id=uid, kind="topology.refresh", strict=True)
    finally:
        ops.rt.sessionmaker = saved
    with pytest.raises(ValueError):
        await ops.start(user_id=uid, kind="no.such.kind")


async def test_finish_retried_by_flush(
    rt: Runtime, ops: OperationsService, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A finish whose writes all fail stays `running` in the database until a flush retries it.

    The flush loop is the one that retries: it may run as soon as the database is back, so the
    test holds the service's write lock (every flush takes it) while it reads the row, and makes
    the loop try a flush at that moment (it then waits for the lock). Before, the loop could
    win the race and the row already read `succeeded` (failed 1 run in 4)."""
    import netmon.operations.service as svc_mod

    uid = await user_id(rt)
    h = await ops.start(user_id=uid, kind="topology.refresh")
    saved = ops.rt.sessionmaker

    def broken() -> Any:
        raise OSError("down")

    # no waits between the finish attempts (only this module's delay, not asyncio.sleep itself)
    monkeypatch.setattr(svc_mod, "FINISH_RETRY_DELAY_S", 0.0)
    ops.rt.sessionmaker = broken  # type: ignore[assignment]
    try:
        await h.finish("succeeded")
    finally:
        async with ops._lock:  # noqa: SLF001 - before the database is back: no flush can write
            ops.rt.sessionmaker = saved
            ops._urgent = True  # noqa: SLF001 - the loop flushes at once ...
            ops._wake.set()  # noqa: SLF001
            end = time.monotonic() + 10
            while ops._urgent:  # noqa: ASYNC110, SLF001 - ... and now waits for the lock
                assert time.monotonic() < end, "the flush loop did not run"
                await asyncio.sleep(0.01)
            assert (await row(rt, h.id)).state == "running"
    await ops.flush()  # the loop's flush (or this one) writes the kept finish
    assert (await row(rt, h.id)).state == "succeeded"


async def test_startup_sweep_and_stop(rt: Runtime, ops: OperationsService) -> None:
    uid = await user_id(rt)
    # a row left by a crash
    async with rt.sessionmaker() as s:
        crashed = (
            await s.execute(
                text(
                    "INSERT INTO operations (user_id, kind, state, file_state, file_path) "
                    "VALUES (:u, 'export.audit_csv', 'running', 'building', '999999.csv') "
                    "RETURNING id"
                ),
                {"u": uid},
            )
        ).scalar()
        await s.commit()
    ops.store.ensure()
    (ops.store.root / "999999.csv.part").write_bytes(b"x")
    (ops.store.root / "123.csv").write_bytes(b"orphan")
    fresh = OperationsService(rt)
    fresh.active_max_per_user = 0  # many operations of one user
    await fresh.start_sweep()
    try:
        r = await row(rt, crashed)
        assert (r.state, r.error_code, r.file_state) == ("interrupted", "restart", None)
        assert not list(ops.store.root.iterdir())
        assert ops.store.root.stat().st_mode & 0o777 == 0o700
        # graceful stop: subsystems that cancel internally do not read as "you cancelled it"
        a = await fresh.start(user_id=uid, kind="discovery.scan")
        b = await fresh.start(user_id=uid, kind="topology.refresh")
        c = await fresh.start(user_id=uid, kind="syslog.cleanup")
        fresh.stopping = True
        await a.finish("cancelled")
        await b.finish("failed", error="Cancelled by shutdown")
    finally:
        await fresh.stop()
    for h in (a, b, c):
        r = await row(rt, h.id)
        assert (r.state, r.error_code, r.error) == ("interrupted", "shutdown", None)


async def test_background_run_and_export_slots(rt: Runtime, ops: OperationsService) -> None:
    uid = await user_id(rt)
    ops.exports_concurrency = 1
    gate = asyncio.Event()
    seen: list[int] = []

    async def work(h: Any) -> None:
        seen.append(h.id)
        h.progress(1, 1)
        await gate.wait()

    a = await ops.start(user_id=uid, kind="export.audit_csv", queued=True)
    b = await ops.start(user_id=uid, kind="export.audit_csv", queued=True)
    await ops.run(a, work, slot="exports")
    await ops.run(b, work, slot="exports")
    await asyncio.sleep(0.1)
    assert seen == [a.id] and b.state == "queued" and a.state == "running"
    await ops.request_cancel(b)  # a queued export: cancelled without starting
    await asyncio.sleep(0.05)
    assert b.finished and b.state == "cancelled"
    gate.set()
    await asyncio.sleep(0.1)
    assert a.state == "succeeded"

    async def boom(h: Any) -> None:
        raise RuntimeError("password=hunter2-test")

    c = await ops.start(user_id=uid, kind="sensors.bulk_delete")
    await ops.run(c, boom)
    # poll for the stored failure: a fixed short sleep was not always enough on a loaded CI runner
    for _ in range(100):
        r = await row(rt, c.id)
        if r.state != "running":
            break
        await asyncio.sleep(0.05)
    assert (r.state, r.error_code, r.error) == ("failed", "internal", "RuntimeError")


# ---------------------------------------------------------------------------- cost
async def test_progress_cost_one_operation(rt: Runtime, ops: OperationsService) -> None:
    """100 000 progress() calls on one operation: O(1) memory, one UPDATE per flush interval,
    at most one frame per frame interval (measured with the production defaults)."""
    ops.flush_interval_s, ops.frame_interval_s = 2.0, 0.5
    uid = await user_id(rt)
    q = frames(rt)
    h = await ops.start(user_id=uid, kind="sensors.bulk_impact", total=100_000)
    drain(q)
    tracemalloc.start()
    with StatementCounter(rt, "UPDATE operations AS o") as upd:
        t0 = time.monotonic()
        cpu = 0.0
        snap0 = tracemalloc.take_snapshot()
        for _chunk in range(100):
            c0 = time.perf_counter()
            for _ in range(1000):
                h.progress(add=1, inc={"updated": 1})
            cpu += time.perf_counter() - c0
            await asyncio.sleep(0.04)  # ~4 s of work, the loop runs in between
        snap1 = tracemalloc.take_snapshot()
        elapsed = time.monotonic() - t0
        await ops.flush()
    grown = sum(s.size_diff for s in snap1.compare_to(snap0, "filename"))
    tracemalloc.stop()
    n_frames = len(drain(q, "operation.update"))
    await h.finish("succeeded")
    r = await row(rt, h.id)
    assert r.progress_done == 100_000 and r.counters == {"updated": 100_000}
    per_call_us = cpu / 100_000 * 1e6
    print(
        f"\n[ops-perf] one op: 100000 progress() in {elapsed:.2f}s wall, "
        f"{per_call_us:.2f} us/call, {upd.n} UPDATE statements, {n_frames} frames, "
        f"memory growth {grown} bytes"
    )
    assert upd.n <= elapsed / 2.0 + 2
    assert n_frames <= elapsed / 0.5 + 2
    assert per_call_us < 50
    assert grown < 256 * 1024  # nothing per call is kept


async def test_progress_cost_200_operations(rt: Runtime, ops: OperationsService) -> None:
    """200 concurrent operations of 20 users: one UPDATE per flush covers all of them; frames
    ≤ one per operation per interval; summaries ≤ one per user per interval."""
    ops.flush_interval_s, ops.frame_interval_s = 2.0, 0.5
    uids = [await add_user(rt, f"user{i:02d}") for i in range(20)]
    q = frames(rt)
    handles = [
        await ops.start(user_id=uids[i % 20], kind="sensors.bulk_delete", total=1000)
        for i in range(200)
    ]
    drain(q)
    with StatementCounter(rt, "UPDATE operations AS o") as upd:
        t0 = time.monotonic()
        for _step in range(60):
            for h in handles:
                for _ in range(10):
                    h.progress(add=1, inc={"deleted": 1})
            await asyncio.sleep(0.05)
        elapsed = time.monotonic() - t0
    msgs = drain(q)
    n_frames = sum(1 for m in msgs if m["type"] == "operation.update")
    by_op: dict[int, int] = {}
    for m in msgs:
        if m["type"] == "operation.update":
            by_op[m["data"]["id"]] = by_op.get(m["data"]["id"], 0) + 1
    t1 = time.monotonic()
    with StatementCounter(rt, "UPDATE operations SET state") as fin:
        for h in handles:
            await h.finish("succeeded")
    await asyncio.sleep(0.6)
    # summaries are throttled per user by wall-clock time (one per frame_interval_s), so the
    # bound scales with how long the 200 sequential finishes took (a loaded runner spreads them)
    summ_window = time.monotonic() - t1
    n_summ = len(drain(q, "operations.summary"))
    print(
        f"\n[ops-perf] 200 ops x 600 progress() (120000 calls) in {elapsed:.2f}s: "
        f"{upd.n} batched UPDATE statements, {n_frames} progress frames "
        f"(max {max(by_op.values())} per op), {fin.n} finish UPDATEs, {n_summ} summary frames "
        f"after 200 finishes of 20 users in {summ_window:.2f}s"
    )
    assert upd.n <= elapsed / 2.0 + 2
    assert max(by_op.values()) <= elapsed / 0.5 + 2
    assert fin.n == 200
    assert n_summ <= 20 * (summ_window / 0.5 + 2)
    async with rt.sessionmaker() as s:
        assert (
            await s.execute(
                text(
                    "SELECT count(*) FROM operations WHERE state = 'succeeded' "
                    "AND progress_done = 600"
                )
            )
        ).scalar() == 200


async def test_item_results(rt: Runtime, ops: OperationsService) -> None:
    """add_result: memory until the flush (one INSERT), the kind's outcomes and detail keys
    only, the first `operations_result_details_max` stored, `results_total` exact."""
    uid = await user_id(rt)
    saved = ops.result_details_max
    ops.result_details_max = 3
    try:
        h = await ops.start(user_id=uid, kind="discovery.import", total=5)
        with StatementCounter(rt, "INSERT INTO operation_results") as ins:
            for i in range(5):
                h.add_result(
                    outcome="created",
                    name=f"sw{i}",
                    item_type="device",
                    item_id=i + 1,
                    detail={
                        "result_id": 100 + i,
                        "ip": f"192.0.2.{i}",
                        "snmp_mode": "profile",
                        "snmp_profile_name": "Campus",
                        "community": "public-test",  # not whitelisted: dropped
                        "sensors_skipped": [
                            {
                                "name": "Gi1",
                                "type": "snmp_interface",
                                "reason": "exists",
                                "message": "password=hunter2-test",
                            }
                        ]
                        * 300,
                        "sensors_skipped_total": 300,
                    },
                )
            h.add_result(outcome="bogus", name="x")  # not an outcome of the kind: dropped
            h.add_result(
                outcome="failed",
                name="192.0.2.9",
                item_type="discovery_result",
                item_id=9,
                code="device_exists",
                message="exists",
                detail={"device_id": 4},
            )
            await ops.flush()
            assert ins.n == 1
        assert (h.results_total, h.results_stored) == (6, 3)
        r = await row(rt, h.id)
        assert (r.results_total, r.results_stored) == (6, 3)
        async with rt.sessionmaker() as s:
            rows = (
                await s.execute(
                    text("SELECT * FROM operation_results WHERE operation_id = :i ORDER BY seq"),
                    {"i": h.id},
                )
            ).all()
        assert [x.seq for x in rows] == [1, 2, 3] and rows[0].outcome == "created"
        d = rows[0].detail
        assert "community" not in d and d["snmp_profile_name"] == "Campus"
        assert len(d["sensors_skipped"]) == 200 and d["sensors_skipped_total"] == 300
        assert "hunter2-test" not in str(d)
        await h.finish("succeeded")
        # a kind without item results ignores them
        t = await ops.start(user_id=uid, kind="topology.refresh")
        t.add_result(outcome="created", name="x")
        assert t.results_total == 0
        await t.finish("succeeded")
    finally:
        ops.result_details_max = saved


# ---------------------------------------------------------------------------- review fixes
async def test_deleted_owner_does_not_poison_the_flush(rt: Runtime, ops: OperationsService) -> None:
    """R1: a user deleted while their operation runs: their rows cascade, the flush keeps
    writing everyone else's progress, the orphaned handle stops, its finish is dropped."""
    keep_uid = await user_id(rt)
    gone_uid = await add_user(rt, "leaving")
    a = await ops.start(user_id=gone_uid, kind="discovery.import", total=10)
    b = await ops.start(user_id=keep_uid, kind="sensors.bulk_delete", total=10)
    async with rt.sessionmaker() as s:
        await s.execute(text("DELETE FROM users WHERE id = :u"), {"u": gone_uid})
        await s.commit()
    a.fail_item(name="x", code="timeout")
    a.add_result(outcome="created", name="sw1")
    a.progress(3)
    b.fail_item(name="s1", code="batch_failed")
    b.progress(5)
    await ops.flush()
    r = await row(rt, b.id)
    assert (r.progress_done, r.failures_total) == (5, 1)  # the other user's work is written
    assert a.gone and a.finished and a.cancel_requested and ops.get(a.id) is None
    await a.finish("succeeded")  # dropped silently
    b.progress(6)
    await ops.flush()
    assert (await row(rt, b.id)).progress_done == 6
    # a finish that failed earlier and whose row is gone is dropped by the retry, not retried
    c_uid = await add_user(rt, "leaving2")
    c = await ops.start(user_id=c_uid, kind="topology.refresh")
    async with rt.sessionmaker() as s:
        await s.execute(text("DELETE FROM users WHERE id = :u"), {"u": c_uid})
        await s.commit()
    await c.finish("succeeded")  # 0 rows: dropped, not queued for retries
    assert c.gone and ops._unfinished == []  # noqa: SLF001
    await b.finish("succeeded")
    # the API's delete hook stops the handles at once
    d_uid = await add_user(rt, "leaving3")
    d = await ops.start(user_id=d_uid, kind="topology.refresh")
    ops.user_deleted(d_uid)
    assert d.gone and ops.get(d.id) is None


async def test_finish_retries_release_the_lock(rt: Runtime, ops: OperationsService) -> None:
    """R2: while a finish waits between attempts (database down) the lock is free."""
    uid = await user_id(rt)
    h = await ops.start(user_id=uid, kind="topology.refresh")
    saved = ops.rt.sessionmaker

    def broken() -> Any:
        raise OSError("down")

    ops.rt.sessionmaker = broken  # type: ignore[assignment]
    try:
        task = asyncio.create_task(h.finish("succeeded"))
        await asyncio.sleep(0.2)  # first attempt failed, now sleeping 0.5 s
        assert not task.done()
        await asyncio.wait_for(ops._lock.acquire(), 0.1)  # noqa: SLF001 - free
        ops._lock.release()  # noqa: SLF001
        await task
    finally:
        ops.rt.sessionmaker = saved
    assert h in ops._unfinished  # noqa: SLF001
    await ops.flush()
    assert (await row(rt, h.id)).state == "succeeded"


async def test_stop_writes_every_operation_in_one_statement(
    rt: Runtime, ops: OperationsService
) -> None:
    """R2: shutdown finishes the remaining operations with one UPDATE, bounded in time even
    when the database is down."""
    uid = await user_id(rt)
    fresh = OperationsService(rt)
    fresh.active_max_per_user = 0  # many operations of one user
    await fresh.start_sweep()
    hs = [await fresh.start(user_id=uid, kind="discovery.scan", total=10) for _ in range(30)]
    for i, h in enumerate(hs):
        h.progress(i)
    with StatementCounter(rt, "error_code = 'shutdown'") as upd:
        await fresh.stop()
    assert upd.n == 1
    async with rt.sessionmaker() as s:
        rows = (
            await s.execute(
                text("SELECT state, error_code, progress_done FROM operations WHERE id = ANY(:i)"),
                {"i": [h.id for h in hs]},
            )
        ).all()
    assert {(r.state, r.error_code) for r in rows} == {("interrupted", "shutdown")}
    assert sorted(r.progress_done for r in rows) == list(range(30))
    # database down: stop() still returns quickly (one attempt, no retries)
    down = OperationsService(rt)
    down.active_max_per_user = 0  # many operations of one user
    await down.start_sweep()
    more = [await down.start(user_id=uid, kind="discovery.scan") for _ in range(20)]
    saved = down.rt.sessionmaker

    def broken() -> Any:
        raise OSError("down")

    down.rt.sessionmaker = broken  # type: ignore[assignment]
    t0 = time.monotonic()
    try:
        await down.stop()
    finally:
        down.rt.sessionmaker = saved
    assert time.monotonic() - t0 < 5
    assert all(h.finished for h in more)
    async with rt.sessionmaker() as s:  # the next start's sweep marks them
        await s.execute(
            text("UPDATE operations SET state = 'failed', finished_at = now() WHERE id = ANY(:i)"),
            {"i": [h.id for h in more]},
        )
        await s.commit()


async def test_loop_survives_an_error(rt: Runtime, ops: OperationsService) -> None:
    """R9: an exception inside one loop iteration is logged and the loop keeps running."""
    uid = await user_id(rt)
    q = frames(rt)
    orig = ops._send_due_frames  # noqa: SLF001
    calls = {"n": 0}

    def boom(now: float) -> Any:
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("injected")
        return orig(now)

    ops._send_due_frames = boom  # type: ignore[method-assign]  # noqa: SLF001
    try:
        errors0 = ops.stats.get("loop_errors", 0)
        h = await ops.start(user_id=uid, kind="sensors.bulk_delete", total=10)
        drain(q)
        h.progress(1)
        await asyncio.sleep(0.6)
        assert ops.stats.get("loop_errors", 0) == errors0 + 1
        assert ops._task is not None and not ops._task.done()  # noqa: SLF001
        h.progress(2)
        await asyncio.sleep(0.3)
        upd = drain(q, "operation.update")
        assert upd and upd[-1]["data"]["operation"]["progress"]["done"] == 2
        await ops.flush()
        assert (await row(rt, h.id)).progress_done == 2
        await h.finish("succeeded")
    finally:
        del ops._send_due_frames  # noqa: SLF001


async def test_purge_marks_missing_files_and_keeps_live_parts(
    rt: Runtime, ops: OperationsService
) -> None:
    """R8: a ready file missing on disk → `removed`; R7: the .part of a live export stays."""
    uid = await user_id(rt)
    ops.store.ensure()
    for p in ops.store.root.iterdir():
        p.unlink()
    async with rt.sessionmaker() as s:
        rid = (
            await s.execute(
                text(
                    "INSERT INTO operations (user_id, kind, state, finished_at, file_state, "
                    "file_name, file_expires_at) VALUES (:u, 'export.audit_csv', 'succeeded', "
                    "now(), 'ready', 'x.csv', now() + interval '1 day') RETURNING id"
                ),
                {"u": uid},
            )
        ).scalar()
        await s.execute(
            text("UPDATE operations SET file_path = id || '.csv' WHERE id = :i"), {"i": rid}
        )
        await s.commit()
    live = await ops.start(
        user_id=uid, kind="export.audit_csv", queued=True, file=FileSpec("a.csv", "text/csv", "csv")
    )
    part = ops.store.root / f"{live.id}.csv.part"
    part.write_bytes(b"in progress")
    import os as os_mod

    os_mod.utime(part, (0, 0))  # old mtime: only the live handle protects it
    out = await ops.purge()
    assert out["files_removed"] == 1
    assert (await row(rt, rid)).file_state == "removed"
    assert part.exists()
    await live.finish("cancelled")
