"""[backup-report] One report per configuration backup run (release 1.8.0): the run in the
runner, the held notifications in the engine (one message per rule and channel, through the
rules), recoveries, the per-device fallbacks, deadline, restart, the texts and migration 0027.

The SSH attempt is replaced by a fake that records the outcome exactly as the runner does
(config_backup_status + the `backup_failed` condition of the device's passive sensor)."""

from __future__ import annotations

import asyncio
import secrets
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from sqlalchemy import event

from netmon.alerts import backup_report
from netmon.clock import FakeClock
from netmon.configbackup.runner import run_deadline
from netmon.runtime import Runtime
from tests.conftest import make_device, make_sensor, requires_db
from tests.grouping_helpers import Box, channel, q, settings, tick
from tests.test_2b3_ingest import features

# ------------------------------------------------------------------ pure units


def _row(did: int, name: str, status: str = "warning", sid: int | None = None) -> Any:
    return SimpleNamespace(
        device_id=did, dname=name, sensor_id=sid or did * 10, status=status, sensor_severity=None
    )


def test_payload_and_texts() -> None:
    from datetime import UTC, datetime

    now = datetime(2026, 12, 1, 2, 50, tzinfo=UTC)
    names = {1: "SW-A1", 2: "SW-A2", 3: "SW-D1", 4: "SW-E9"}
    codes = {1: "auth_failed", 2: "auth_failed", 3: "connect_timeout", 4: "host_key_changed"}
    items = [(_row(d, n, "down" if d == 4 else "warning"), {}) for d, n in names.items()]
    p = backup_report.build_payload(
        items,
        stage="backup_run_report",
        run={"id": 9, "kind": "schedule", "attempted": 120, "ended_at": now, "device_count": 120},
        status={d: (c, f"{c}!") for d, c in codes.items()},
        rule=(3, "Backups"),
        public_base_url="https://nm.example",
        now=now,
        sev_on=False,
    )
    assert p["event"] == "config_backup.run_report" and p["count"] == 4
    assert p["message"] == "Configuration backup failed on 4 of 120 devices"
    assert (
        p["new_status"] == "down" and p["url"] == "https://nm.example/config-backups?result=failed"
    )
    assert [(r["code"], r["count"]) for r in p["reasons"]] == [
        ("auth_failed", 2),
        ("connect_timeout", 1),
        ("host_key_changed", 1),
    ]
    body = backup_report.text_body(p, "en")
    assert body.splitlines()[:4] == [
        "Configuration backup failed on 4 of 120 devices",
        "Authentication failed (2): SW-A1, SW-A2",
        "No answer from the device (1): SW-D1",
        "Host key changed (1): SW-E9",
    ]
    assert backup_report.subject(p, "en") == (
        '[NetworkMonitor] BACKUP FAILED: 4 of 120 devices (rule "Backups")'
    )
    he = backup_report.text_body(p, "he")
    assert "האימות נכשל (2)" in he
    from netmon.alerts import teams, templates

    assert templates.subject(p, "en") == backup_report.subject(p, "en")
    card = teams.build_card(p, "en")
    assert card["attachments"][0]["content"]["body"][0]["color"] == "Attention"
    # long lists: "and N more", Telegram <= 4096
    many = [(_row(i, f"switch-{i:04d}-with-a-long-name"), {}) for i in range(1, 501)]
    p2 = backup_report.build_payload(
        many,
        stage="backup_run_report",
        run={"id": 1, "kind": "manual", "attempted": 500, "ended_at": now},
        status={i: ("auth_failed", "") for i in range(1, 501)},
        rule=(1, "r"),
        public_base_url=None,
        now=now,
        sev_on=False,
    )
    assert p2["devices_truncated"] == 300 and p2["reasons"][0]["count"] == 500
    assert "and 480 more" in backup_report.text_body(p2, "en")
    for mode in ("HTML", None):
        assert len(backup_report.telegram_text(p2, "en", mode)) <= 4096
    assert len(str(teams.build_card(p2, "en")).encode()) < 40000
    rec = backup_report.build_payload(
        items[:2],
        stage="backup_run_recovery",
        run={"id": 2, "kind": "schedule"},
        status={},
        rule=(3, "Backups"),
        public_base_url=None,
        now=now,
        sev_on=False,
    )
    assert rec["message"] == "Configuration backup is OK again on 2 devices"
    assert rec["new_status"] == "up" and rec["reasons"] == []


def test_run_deadline_bounds_the_report() -> None:
    from datetime import UTC, datetime

    now = datetime(2026, 12, 1, tzinfo=UTC)
    # 100 devices staggered over 60 min, 4 at a time, 120 s timeout: the queue needs 50 min
    d = run_deadline(now, now + timedelta(minutes=60), 100, 4, 120)
    assert d == now + timedelta(minutes=60, seconds=120 + 300)
    d = run_deadline(now, now, 100, 1, 120)  # a manual run, one at a time
    assert d == now + timedelta(seconds=100 * 120 + 120 + 300)


# ------------------------------------------------------------------ engine helpers
class FakeAttempt:
    """`runner.attempt` replacement: `codes[device] = error code` fails, else succeeds;
    `hang`: devices whose attempt never ends."""

    def __init__(self, rt: Runtime) -> None:
        self.rt = rt
        self.codes: dict[int, str] = {}
        self.hang: set[int] = set()
        self.calls: list[tuple[int, str]] = []

    async def __call__(self, did: int, trigger: str) -> dict[str, Any] | None:
        r = self.rt.configbackup
        self.calls.append((did, trigger))
        if did in self.hang:
            await asyncio.Event().wait()
        code = self.codes.get(did)
        now = self.rt.clock.now()
        if code is None:
            row = await r._write_status(  # noqa: SLF001
                did, last_attempt_at=now, last_result="ok", last_error=None,
                last_message=None, last_trigger=trigger, consecutive_failures=0,
            )  # fmt: skip
            await r._clear_failed(did)  # noqa: SLF001
            return row
        row = await r._write_status(  # noqa: SLF001
            did, last_attempt_at=now, last_result="failed", last_error=code,
            last_message=f"{code} details", last_trigger=trigger, inc_failures=True,
        )  # fmt: skip
        await self.rt.event_sensors.set_condition(
            did,
            "config_backup",
            source="backup_failed",
            key="",
            status="down" if code == "host_key_changed" else "warning",
            message=f"Configuration backup failed: {code}",
        )
        return row


async def _setup(
    rt: Runtime, admin: httpx.AsyncClient, n: int, **rule_kw: Any
) -> tuple[list[int], int, int, FakeAttempt]:
    await features(admin, config_backup=True)
    await settings(admin, alert_grouping_enabled=False)
    mail, tg = await channel(admin, "mail"), await channel(admin, "tg")
    ids = [
        int((await make_device(admin, name=f"SW-{i:03d}", host=f"10.9.{i // 250}.{i % 250}"))["id"])
        for i in range(n)
    ]
    body = {
        "name": rule_kw.pop("name", "Backups"),
        "on_statuses": ["down", "warning", "up"],
        "delay_s": 0,
        "channel_ids": rule_kw.pop("channel_ids", None) or [mail, tg],
        "scope": {"mode": "selected", "sensor_types": ["config_backup"]},
        **rule_kw,
    }
    r = await admin.post("/api/alert-rules", json=body)
    assert r.status_code == 201, r.text
    fake = FakeAttempt(rt)
    rt.configbackup.attempt = fake  # type: ignore[method-assign]
    return ids, mail, tg, fake


async def _run(rt: Runtime, ids: list[int]) -> None:
    """A manual run over the devices; waits until it ended and the engine is idle."""
    r = rt.configbackup
    await r.start_manual(ids)
    for _ in range(500):
        if not r._runs and not r._running and not r._queued:  # noqa: SLF001
            break
        await asyncio.sleep(0.02)
    await rt.drain()


async def _log(rt: Runtime, **where: Any) -> list[dict[str, Any]]:
    cond = " AND ".join(f"{k} = :{k}" for k in where) or "true"
    return await q(rt, f"SELECT * FROM notification_log WHERE {cond} ORDER BY id", **where)  # noqa: S608


@pytest.fixture
async def cleanup_runner(rt: Runtime) -> Any:
    yield
    r = rt.configbackup
    if r is not None and "attempt" in r.__dict__:
        del r.attempt


pytestmark = [requires_db, pytest.mark.usefixtures("cleanup_runner")]


# ------------------------------------------------------------------ engine
async def test_defaults(rt: Runtime, admin: httpx.AsyncClient) -> None:
    s = (await admin.get("/api/settings")).json()
    assert s["config_backup_fail_threshold"] == 1 and s["config_backup_run_report"] is True
    r = await admin.put("/api/settings", json={"config_backup_run_report": False})
    assert r.status_code == 200 and r.json()["config_backup_run_report"] is False


async def test_run_one_message_per_channel_then_one_recovery(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    ids, mail, tg, fake = await _setup(rt, admin, 6)
    fake.codes = {ids[0]: "auth_failed", ids[1]: "auth_failed", ids[2]: "connect_timeout"}
    await _run(rt, ids)
    assert sorted(c for c, _ in box.items) == ["mail", "tg"]
    p = box.items[0][1]
    assert p["event"] == "config_backup.run_report" and p["stage"] == "backup_run_report"
    assert p["count"] == 3 and p["run"]["attempted"] == 6
    assert p["message"] == "Configuration backup failed on 3 of 6 devices"
    assert [(x["code"], x["count"]) for x in p["reasons"]] == [
        ("auth_failed", 2),
        ("connect_timeout", 1),
    ]
    # each sensor's alert state is as if its own message had been sent
    rows = await q(rt, "SELECT * FROM alert_state ORDER BY sensor_id")
    assert len(rows) == 3
    assert all(r["primary_sent_at"] is not None for r in rows)
    assert all(r["notified_channel_ids"] == sorted([mail, tg]) for r in rows)
    assert all(r["backup_run_id"] is None and r["hold_reason"] is None for r in rows)
    # the send log: one row per (rule, channel) and the devices folded into it
    sent = await _log(rt, outcome="sent")
    assert [(x["stage"], x["channel_name"], x["detail"]["device_count"]) for x in sent] == [
        ("backup_run_report", "mail", 3),
        ("backup_run_report", "tg", 3),
    ]
    folded = await _log(rt, reason="in_backup_run_report")
    assert len(folded) == 6 and {x["detail"]["run_id"] for x in folded} == {p["run"]["id"]}
    # nothing more is sent later
    box.clear()
    await tick(rt, clock, 3600)
    assert box.items == []
    # the next run: everything OK -> one consolidated recovery per channel
    fake.codes = {}
    await _run(rt, ids)
    assert sorted((c, x["stage"], x["count"]) for c, x in box.items) == [
        ("mail", "backup_run_recovery", 3),
        ("tg", "backup_run_recovery", 3),
    ]
    assert await q(rt, "SELECT * FROM alert_state") == []


async def test_single_failure_in_a_run_and_single_manual_are_normal_messages(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    ids, mail, tg, fake = await _setup(rt, admin, 4)
    fake.codes = {ids[1]: "connect_refused"}
    await _run(rt, ids)
    assert sorted((c, p["stage"], p["device"]["id"]) for c, p in box.items) == [
        ("mail", "problem", ids[1]),
        ("tg", "problem", ids[1]),
    ]
    box.clear()
    # a single-device manual run is not a run: sent at once
    fake.codes = {ids[2]: "auth_failed"}
    await _run(rt, [ids[2]])
    assert sorted((c, p["stage"]) for c, p in box.items) == [("mail", "problem"), ("tg", "problem")]
    assert await q(rt, "SELECT * FROM config_backup_runs WHERE device_count = 1") == []


async def test_report_off_sends_one_message_per_device(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    ids, mail, tg, fake = await _setup(rt, admin, 3)
    await settings(admin, config_backup_run_report=False)
    fake.codes = {d: "auth_failed" for d in ids}
    await _run(rt, ids)
    assert len(box.items) == 6 and {p["stage"] for _, p in box.items} == {"problem"}


async def test_rules_cover_subsets_and_specific_rule_wins(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    ids, mail, tg, fake = await _setup(rt, admin, 5, name="all", scope={"mode": "all"})
    # rule "all" (all config_backup sensors) -> mail; rule "core" (two devices) -> mail + tg
    r = await admin.get("/api/alert-rules")
    allr = r.json()["items"][0]
    await admin.patch(f"/api/alert-rules/{allr['id']}", json={"channel_ids": [mail]})
    core = await admin.post(
        "/api/alert-rules",
        json={
            "name": "core",
            "on_statuses": ["warning", "down", "up"],
            "delay_s": 0,
            "channel_ids": [mail, tg],
            "scope": {"mode": "selected", "device_ids": ids[:3]},
        },
    )
    assert core.status_code == 201, core.text
    fake.codes = {d: "auth_failed" for d in ids}
    await _run(rt, ids)
    got = sorted(
        (
            c,
            p["stage"],
            p["rule"]["name"],
            sorted(d["id"] for d in p["devices"]) if "devices" in p else [p["device"]["id"]],
        )
        for c, p in box.items
    )
    assert (
        got
        == [
            ("mail", "backup_run_report", "all", sorted(ids[3:])),  # core devices: "core" wins
            ("mail", "backup_run_report", "core", sorted(ids[:3])),
            ("tg", "backup_run_report", "core", sorted(ids[:3])),
        ]
    ), got
    dup = await _log(rt, reason="dedupe_same_channel")
    assert len(dup) == 3 and {x["rule_name"] for x in dup} == {"all"}


async def test_acknowledged_device_left_out(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    ids, mail, tg, fake = await _setup(rt, admin, 4, channel_ids=None)
    fake.codes = {d: "auth_failed" for d in ids[:3]}
    fake.hang = {ids[3]}
    r = rt.configbackup
    await r.start_manual(ids)
    for _ in range(200):
        if len(await q(rt, "SELECT 1 FROM alert_state WHERE hold_reason = 'backup_run'")) == 3:
            break
        await asyncio.sleep(0.02)
    else:
        pytest.fail("the three failures were not held for the run")
    [sid] = [
        x["id"]
        for x in await q(
            rt, "SELECT id FROM sensors WHERE device_id = :d AND type = 'config_backup'", d=ids[0]
        )
    ]
    # held: the pending notification says so
    s = (await admin.get(f"/api/sensors/{sid}")).json()
    assert s["status"] == "warning"
    assert (await admin.post(f"/api/sensors/{sid}/acknowledge", json={})).status_code == 200
    await rt.drain()
    assert box.items == []
    # the hanging device: the run ends at its deadline
    run = next(iter(r._runs.values()))  # noqa: SLF001
    await tick(rt, clock, (run.deadline - clock.now()).total_seconds() + 1)
    # The dispatcher ends the run at its deadline: it drops it from `_runs` first, then
    # closes the run row and releases the held rows (DB round trips, in its own task that
    # rt.drain() does not wait for). Wait for that committed state, not for `_runs`.
    for _ in range(500):
        ended = await q(
            rt,
            "SELECT 1 FROM config_backup_runs WHERE id = :i AND ended_at IS NOT NULL",
            i=run.id,
        )
        held = await q(
            rt,
            "SELECT 1 FROM alert_state WHERE backup_run_id = :i AND hold_reason = 'backup_run'",
            i=run.id,
        )
        if ended and not held:
            break
        await asyncio.sleep(0.02)
    else:
        pytest.fail("the run was not ended and released after its deadline")
    await rt.drain()
    for t in list(r._running.values()):  # noqa: SLF001
        t.cancel()
    assert sorted((c, p["count"]) for c, p in box.items) == [("mail", 2), ("tg", 2)]
    assert box.items[0][1]["run"]["attempted"] == 3
    assert [x["reason"] for x in await _log(rt, sensor_id=sid)] == ["acknowledged"]


async def test_restart_mid_run_one_report_no_duplicate(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    ids, mail, tg, fake = await _setup(rt, admin, 3)
    fake.codes = {d: "auth_failed" for d in ids[:2]}
    fake.hang = {ids[2]}
    r = rt.configbackup
    await r.start_manual(ids)
    for _ in range(200):
        if len(await q(rt, "SELECT 1 FROM alert_state WHERE hold_reason = 'backup_run'")) == 2:
            break
        await asyncio.sleep(0.02)
    await rt.drain()
    assert box.items == []
    # the process goes away: in-memory runs are lost; the next start ends them
    for t in list(r._running.values()):  # noqa: SLF001
        t.cancel()
    r._runs.clear()  # noqa: SLF001
    r._run_of.clear()  # noqa: SLF001
    await rt.alerts.recover_inflight()
    await r._end_stale_runs()  # noqa: SLF001
    await rt.drain()
    assert sorted((c, p["count"]) for c, p in box.items) == [("mail", 2), ("tg", 2)]
    box.clear()
    await r._end_stale_runs()  # noqa: SLF001 - again: nothing more
    await tick(rt, clock, 7200)
    assert box.items == []


async def test_100_devices_one_message_per_channel_bounded_queries(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    ids, mail, tg, fake = await _setup(rt, admin, 100)
    await admin.put("/api/settings", json={"config_backup_concurrency": 16})
    fake.codes = {d: ("auth_failed" if d % 3 else "connect_timeout") for d in ids}
    r = rt.configbackup
    await r.start_manual(ids)
    for _ in range(1500):
        if (
            len(await q(rt, "SELECT 1 FROM alert_state WHERE hold_reason = 'backup_run'")) == 100
            or not r._runs  # noqa: SLF001
        ):
            break
        await asyncio.sleep(0.02)
    stmts: list[str] = []

    def count(conn: Any, cursor: Any, statement: str, *a: Any) -> None:
        stmts.append(statement)

    eng = rt.engine.sync_engine
    event.listen(eng, "before_cursor_execute", count)
    try:
        for _ in range(1500):
            if not r._runs and not r._running and not r._queued:  # noqa: SLF001
                break
            await asyncio.sleep(0.02)
        await rt.drain()
    finally:
        event.remove(eng, "before_cursor_execute", count)
    assert sorted((c, p["count"]) for c, p in box.items) == [("mail", 100), ("tg", 100)]
    # the report pass: a bounded number of statements per row (the per-row state updates of
    # today's engine), not per channel and device message
    assert len(stmts) < 100 * 8, len(stmts)
    assert len([s for s in stmts if "INSERT INTO notification_log" in s]) <= 4


# ------------------------------------------------------------------ migration 0027
@pytest.mark.parametrize("mode", ["timescale", "fallback"])
async def test_migration_0027_up_down_up(mode: str, rt: Runtime) -> None:
    import asyncpg

    from netmon.db import timescale
    from netmon.db.engine import make_engine
    from netmon.db.migrate import run_migrations
    from tests.conftest import TEST_DATABASE_URL, _plain, db_url_for
    from tests.test_migrations import _alembic

    assert TEST_DATABASE_URL
    if mode == "timescale" and rt.settings.netmon_disable_timescale:
        pytest.skip("suite runs in forced fallback mode")
    name = f"netmon_test_br_{secrets.token_hex(3)}"
    adm = await asyncpg.connect(_plain(TEST_DATABASE_URL))
    await adm.execute(f'CREATE DATABASE "{name}"')
    url = db_url_for(name)
    engine = make_engine(url.replace("postgresql://", "postgresql+asyncpg://"))

    async def schema(conn: asyncpg.Connection) -> list[Any]:
        cols = await conn.fetch(
            "SELECT table_name, column_name, data_type FROM information_schema.columns "
            "WHERE table_schema = 'public' ORDER BY 1, 2"
        )
        cons = await conn.fetch(
            "SELECT conrelid::regclass::text AS t, conname, pg_get_constraintdef(oid) AS d "
            "FROM pg_constraint WHERE connamespace = 'public'::regnamespace ORDER BY 1, 2"
        )
        return [list(map(dict, x)) for x in (cols, cons)]

    try:
        async with engine.connect() as c:
            await c.run_sync(lambda s: _alembic(s, "upgrade", "0026"))
            await c.commit()
        enabled = await timescale.bootstrap(engine, 90, disabled=(mode == "fallback"))
        if mode == "timescale" and not enabled:
            pytest.skip("TimescaleDB not available")
        conn = await asyncpg.connect(_plain(url))
        try:
            before = await schema(conn)
        finally:
            await conn.close()
        await run_migrations(engine)
        conn = await asyncpg.connect(_plain(url))
        try:
            gid = await conn.fetchval("INSERT INTO groups (name) VALUES ('g') RETURNING id")
            did = await conn.fetchval(
                "INSERT INTO devices (group_id, name, host) VALUES ($1, 'd', 'h') RETURNING id", gid
            )
            sid = await conn.fetchval(
                "INSERT INTO sensors (device_id, name, type, config) "
                "VALUES ($1, 'cb', 'config_backup', '{}') RETURNING id",
                did,
            )
            rid = await conn.fetchval(
                "INSERT INTO alert_rules (name, on_statuses) VALUES ('r', '{warning}') RETURNING id"
            )
            run = await conn.fetchval(
                "INSERT INTO config_backup_runs (kind, started_at, deadline) "
                "VALUES ('schedule', now(), now()) RETURNING id"
            )
            await conn.execute(
                "INSERT INTO alert_state (rule_id, sensor_id, status, problem_since, due_at, "
                "hold_reason, hold_since, hold_until, backup_run_id) "
                "VALUES ($1, $2, 'warning', now(), now(), 'backup_run', now(), now(), $3)",
                rid,
                sid,
                run,
            )
        finally:
            await conn.close()
        async with engine.connect() as c:
            await c.run_sync(lambda s: _alembic(s, "downgrade", "0026"))
            await c.commit()
        conn = await asyncpg.connect(_plain(url))
        try:
            assert await schema(conn) == before
            row = await conn.fetchrow("SELECT hold_reason, due_at FROM alert_state")
            assert row["hold_reason"] is None and row["due_at"] is not None  # sent singly
        finally:
            await conn.close()
        await run_migrations(engine)
    finally:
        await engine.dispose()
        await adm.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        await adm.close()


async def test_scheduled_pass_is_a_run(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    await features(admin, config_backup=True)
    await settings(admin, alert_grouping_enabled=False, config_backup_window_min=0)
    mail = await channel(admin, "mail")
    ids = [
        int(
            (
                await make_device(
                    admin,
                    name=f"cb-{i}",
                    host=f"10.8.0.{i + 1}",
                    config_backup_driver="hpe_comware",
                    ssh_credentials={"username": "u", "password": "p"},
                )
            )["id"]
        )  # fmt: skip
        for i in range(3)
    ]
    r = await admin.post(
        "/api/alert-rules",
        json={
            "name": "Backups",
            "on_statuses": ["warning", "down", "up"],
            "delay_s": 0,
            "channel_ids": [mail],
            "scope": {"mode": "selected", "sensor_types": ["config_backup"]},
        },
    )
    assert r.status_code == 201
    fake = FakeAttempt(rt)
    fake.codes = {ids[0]: "connect_refused", ids[1]: "host_key_changed"}
    rt.configbackup.attempt = fake  # type: ignore[method-assign]
    cb = rt.configbackup
    assert await cb.schedule_pass(clock.now()) == 3
    [run] = await q(rt, "SELECT * FROM config_backup_runs")
    assert run["kind"] == "schedule" and run["device_count"] == 3
    for _ in range(500):
        if not cb._runs and not cb._running and not cb._queued:  # noqa: SLF001
            break
        await asyncio.sleep(0.02)
    await rt.drain()
    assert {t for _, t in fake.calls} == {"schedule"}
    [(c, p)] = box.items
    assert p["stage"] == "backup_run_report" and p["new_status"] == "down"
    assert p["run"]["kind"] == "schedule" and p["run"]["attempted"] == 3
    assert {x["code"] for x in p["reasons"]} == {"connect_refused", "host_key_changed"}
    [run] = await q(rt, "SELECT * FROM config_backup_runs")
    assert (run["attempted"], run["failed"]) == (3, 2) and run["ended_at"] is not None


async def test_device_incident_does_not_swallow_the_backup_failure(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    """Grouping ON: the ping sensors of core-sw group into a device incident; its backup
    failure of the same moment is only in the run report (never in the incident)."""
    from tests.grouping_helpers import DOWN, UP, feed, lab, rule

    await features(admin, config_backup=True)
    mail = await channel(admin, "mail")
    dev, pings = await lab(admin, ("Ping", "P1", "P2"))
    other = await make_device(admin, name="edge", host="10.7.0.9")
    await rule(admin, [mail], name="pings", scope={"mode": "selected", "sensor_types": ["ping"]})
    await rule(
        admin, [mail], name="backups", on_statuses=["warning", "down", "up"],
        scope={"mode": "selected", "sensor_types": ["config_backup"]},
    )  # fmt: skip
    for sid in pings.values():
        await feed(rt, clock, sid, UP)
    fake = FakeAttempt(rt)
    fake.codes = {int(dev["id"]): "auth_failed", int(other["id"]): "auth_failed"}
    rt.configbackup.attempt = fake  # type: ignore[method-assign]
    for sid in pings.values():
        await feed(rt, clock, sid, DOWN)
    await _run(rt, [int(dev["id"]), int(other["id"])])
    await tick(rt, clock, 30)
    stages = sorted(p["stage"] for _, p in box.items)
    assert stages == ["backup_run_report", "incident_problem"], stages
    inc = next(p for _, p in box.items if p["stage"] == "incident_problem")
    assert sorted(s["id"] for s in inc["incident"]["sensors"]) == sorted(pings.values())
    rep = next(p for _, p in box.items if p["stage"] == "backup_run_report")
    assert sorted(d["id"] for d in rep["devices"]) == sorted([int(dev["id"]), int(other["id"])])


async def _real_devices(admin: httpx.AsyncClient, ports: list[int]) -> list[int]:
    out = []
    for i, port in enumerate(ports):
        d = await make_device(
            admin, name=f"real-{i}", host="127.0.0.1", config_backup_driver="hpe_comware",
            ssh_credentials={"username": "u", "password": "p", "port": port},
        )  # fmt: skip
        out.append(int(d["id"]))
    return out


async def _wait_runner(rt: Runtime, timeout: float = 30.0) -> None:
    cb = rt.configbackup
    for _ in range(int(timeout / 0.05)):
        if not cb._runs and not cb._running and not cb._queued:  # noqa: SLF001
            break
        await asyncio.sleep(0.05)
    await rt.drain()


async def test_real_attempts_back_up_all_empty_body_one_report(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    """Regression (owner's test on 99f6306): the real attempt() (connection refused), grouping
    ON (defaults), "Back up all" = POST /api/config-backups/run with an empty body."""
    await features(admin, config_backup=True)
    mail = await channel(admin, "teams-ish")
    ids = await _real_devices(admin, [1, 1, 1])  # nothing listens on port 1: refused
    await rt.configbackup.sync_sensors()
    r = await admin.post(
        "/api/alert-rules",
        json={
            "name": "Backups",
            "on_statuses": ["down", "warning", "up"],
            "delay_s": 0,
            "channel_ids": [mail],
            "scope": {"mode": "selected", "sensor_types": ["config_backup"]},
        },
    )
    assert r.status_code == 201
    r = await admin.post("/api/config-backups/run", json={})
    assert r.status_code == 202 and r.json()["queued"] == 3, r.text
    await _wait_runner(rt)
    await tick(rt, clock, 60)
    log_rows = [
        (x["outcome"], x["stage"], x["reason"], x["sensor_name"], x["device_name"])
        for x in await _log(rt)
    ]
    assert len(box.items) == 1, (box.log(), log_rows)
    p = box.items[0][1]
    assert p["stage"] == "backup_run_report" and p["count"] == 3, p
    assert {x["code"] for x in p["reasons"]} == {"connect_refused"}
    assert sorted(d["id"] for d in p["devices"]) == sorted(ids)


async def test_real_attempts_threshold_toggled_second_press_one_report(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    """The owner's sequence: threshold 2, "Back up all" (no alert yet), threshold back to 1,
    "Back up all" again: the second failure of each device is announced in ONE report."""
    from tests.grouping_helpers import UP, feed

    await features(admin, config_backup=True)
    mail = await channel(admin, "teams-ish")
    ids = await _real_devices(admin, [1, 1, 1])
    for did in ids:  # real switches have more sensors: grouping is involved
        for n in ("Ping", "Port1"):
            s = await make_sensor(admin, did, "ping", name=n)
            await feed(rt, clock, int(s["id"]), UP)
    await rt.configbackup.sync_sensors()
    r = await admin.post(
        "/api/alert-rules",
        json={
            "name": "Backups",
            "on_statuses": ["down", "warning", "up"],
            "delay_s": 0,
            "channel_ids": [mail],
            "scope": {"mode": "selected", "sensor_types": ["config_backup"]},
        },
    )
    assert r.status_code == 201
    await settings(admin, config_backup_fail_threshold=2)
    assert (await admin.post("/api/config-backups/run", json={})).status_code == 202
    await _wait_runner(rt)
    await tick(rt, clock, 60)
    assert box.items == []
    await settings(admin, config_backup_fail_threshold=1)
    assert (await admin.post("/api/config-backups/run", json={})).status_code == 202
    await _wait_runner(rt)
    await tick(rt, clock, 60)
    log_rows = [(x["outcome"], x["stage"], x["reason"], x["device_name"]) for x in await _log(rt)]
    assert len(box.items) == 1, (box.log(), log_rows)
    assert box.items[0][1]["stage"] == "backup_run_report"


async def _rule_for_backups(admin: httpx.AsyncClient, chan: int) -> None:
    r = await admin.post(
        "/api/alert-rules",
        json={
            "name": "Backups",
            "on_statuses": ["down", "warning", "up"],
            "delay_s": 0,
            "channel_ids": [chan],
            "scope": {"mode": "selected", "sensor_types": ["config_backup"]},
        },
    )
    assert r.status_code == 201


async def test_real_attempts_pressed_again_while_running_one_report(
    rt: Runtime,
    admin: httpx.AsyncClient,
    clock: FakeClock,
    box: Box,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Regression of the owner's defect: "Back up all" pressed again while the first backups
    (slow real switches) are still running. run_now merges the second press into the running
    attempts (a follow-up attempt each); the run used to end after the first attempts and the
    follow-ups - the ones that reached the threshold of 2 - were sent one by one (3 messages
    "failed 2 times", each held 30 s by per-device grouping)."""
    from netmon.configbackup import runner as runner_mod

    real = runner_mod.run_session

    async def slow(*a: Any, **kw: Any) -> Any:
        await asyncio.sleep(0.4)  # a real switch takes a while to refuse / answer
        return await real(*a, **kw)

    monkeypatch.setattr(runner_mod, "run_session", slow)
    await features(admin, config_backup=True)
    await settings(admin, config_backup_fail_threshold=2)
    mail = await channel(admin, "teams-ish")
    ids = await _real_devices(admin, [1, 1, 1])
    await rt.configbackup.sync_sensors()
    await _rule_for_backups(admin, mail)
    assert (await admin.post("/api/config-backups/run", json={})).status_code == 202
    await asyncio.sleep(0.1)
    assert rt.configbackup.running_count == 3
    r = await admin.post("/api/config-backups/run", json={})  # pressed again
    assert r.status_code == 202 and r.json()["queued"] == 3
    await _wait_runner(rt)
    await tick(rt, clock, 60)
    log_rows = [(x["outcome"], x["stage"], x["reason"], x["device_name"]) for x in await _log(rt)]
    assert len(box.items) == 1, (box.log(), log_rows)
    p = box.items[0][1]
    assert p["stage"] == "backup_run_report" and p["count"] == 3
    assert sorted(d["id"] for d in p["devices"]) == sorted(ids)
    st = await q(rt, "SELECT consecutive_failures FROM config_backup_status")
    assert [x["consecutive_failures"] for x in st] == [2, 2, 2]


async def test_real_attempts_mixed_refused_and_slow_timeouts_one_report(
    rt: Runtime,
    admin: httpx.AsyncClient,
    clock: FakeClock,
    box: Box,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two devices refuse at once, two accept the TCP connection and never answer (login
    timeout): the run waits for the slow ones and sends one report with both reasons."""
    from netmon.configbackup import session as session_mod

    monkeypatch.setattr(session_mod, "LOGIN_TIMEOUT_S", 1.5)
    monkeypatch.setattr(session_mod, "CONNECT_TIMEOUT_S", 1.5)
    silent: list[asyncio.StreamWriter] = []

    async def mute(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        silent.append(writer)  # accept, never send the SSH banner

    server = await asyncio.start_server(mute, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        await features(admin, config_backup=True)
        mail = await channel(admin, "teams-ish")
        ids = await _real_devices(admin, [1, 1, port, port])
        await rt.configbackup.sync_sensors()
        await _rule_for_backups(admin, mail)
        assert (await admin.post("/api/config-backups/run", json={})).status_code == 202
        await _wait_runner(rt, 60)
        await tick(rt, clock, 60)
    finally:
        server.close()
        for w in silent:
            w.close()
    log_rows = [(x["outcome"], x["stage"], x["reason"], x["device_name"]) for x in await _log(rt)]
    assert len(box.items) == 1, (box.log(), log_rows)
    p = box.items[0][1]
    assert p["count"] == 4 and sorted(d["id"] for d in p["devices"]) == sorted(ids)
    assert {x["code"]: x["count"] for x in p["reasons"]} == {
        "connect_refused": 2,
        "connect_timeout": 2,
    }
    assert {x["stage"] for x in await _log(rt, outcome="sent")} == {"backup_run_report"}
    assert len(await _log(rt, reason="in_backup_run_report")) == 4


async def test_real_path_single_failures_then_back_up_all_one_recovery_then_one_report(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    """The owner's re-test with the real SSH path (asyncssh simulator): three single-device
    "Back up now" failures are sent one by one (not a run); repairing the port and pressing
    "Back up all" (empty body) sends ONE consolidated recovery; breaking it again and
    pressing "Back up all" once sends ONE report."""
    from tests.ssh_sim import Sim

    sim = await Sim().start()
    try:
        await features(admin, config_backup=True)
        await settings(admin, alert_grouping_enabled=False)
        mail = await channel(admin, "teams-ish")
        ids = await _real_devices(admin, [1, 1, 1])  # wrong port: refused
        await rt.configbackup.sync_sensors()
        await _rule_for_backups(admin, mail)

        async def port(p: int) -> None:
            for did in ids:
                r = await admin.patch(
                    f"/api/devices/{did}",
                    json={"ssh_credentials": {"username": "netmon", "password": "pw", "port": p}},
                )
                assert r.status_code == 200, r.text

        for did in ids:  # "Back up now" on each switch
            r = await admin.post(f"/api/devices/{did}/config/backup")
            assert r.status_code == 202, r.text
            await _wait_runner(rt)
        assert [p["stage"] for _, p in box.items] == ["problem"] * 3
        # the text is the one of the change (first failure), not of a later attempt
        assert all(
            p["message"].startswith("Configuration backup failed: connect_refused: ")
            for _, p in box.items
        ), [p["message"] for _, p in box.items]
        box.clear()
        await port(sim.port)
        assert (await admin.post("/api/config-backups/run", json={})).status_code == 202
        await _wait_runner(rt, 60)
        await tick(rt, clock, 60)
        assert [(p["stage"], p["count"]) for _, p in box.items] == [("backup_run_recovery", 3)]
        box.clear()
        await port(1)
        assert (await admin.post("/api/config-backups/run", json={})).status_code == 202
        await _wait_runner(rt, 60)
        await tick(rt, clock, 60)
        assert [(p["stage"], p["count"]) for _, p in box.items] == [("backup_run_report", 3)]
        assert {x["code"] for x in box.items[0][1]["reasons"]} == {"connect_refused"}
    finally:
        sim.stop()


async def test_threshold_and_run_report_changes_reach_the_running_runner(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    """Through the real settings API and the real attempt() (closed port), no restart:
    PUT threshold 2 -> the first failure changes nothing; PUT 1 -> the next failure changes
    the status; a fresh device changes status on its first failure; run_report off -> one
    message per device at once."""
    await features(admin, config_backup=True)
    await settings(admin, alert_grouping_enabled=False)
    mail = await channel(admin, "teams-ish")
    ids = await _real_devices(admin, [1, 1, 1, 1])
    await rt.configbackup.sync_sensors()
    await _rule_for_backups(admin, mail)

    async def sensor(did: int) -> dict[str, Any]:
        [s] = await q(
            rt,
            "SELECT status, status_message FROM sensors WHERE device_id = :d "
            "AND type = 'config_backup'",
            d=did,
        )
        return s

    async def backup_now(did: int) -> None:
        assert (await admin.post(f"/api/devices/{did}/config/backup")).status_code == 202
        await _wait_runner(rt)

    await settings(admin, config_backup_fail_threshold=2)
    assert rt.configbackup.cfg["config_backup_fail_threshold"] == 2
    await backup_now(ids[0])
    assert (await sensor(ids[0]))["status"] == "up"  # 1 failure < 2
    await settings(admin, config_backup_fail_threshold=1)
    assert rt.configbackup.cfg["config_backup_fail_threshold"] == 1
    await backup_now(ids[1])  # a fresh device: its first failure changes the status
    s = await sensor(ids[1])
    assert s["status"] == "warning"
    assert s["status_message"].startswith("Configuration backup failed: connect_refused: ")
    await backup_now(ids[0])  # its second failure, threshold now 1
    s = await sensor(ids[0])
    assert s["status"] == "warning" and "failed 2 times in a row" in s["status_message"]
    assert len(box.items) == 2
    box.clear()
    # run report off, live: "Back up all" over the two remaining devices -> one each
    await settings(admin, config_backup_run_report=False)
    assert rt.configbackup.cfg["config_backup_run_report"] is False
    assert (
        await admin.post("/api/config-backups/run", json={"device_ids": ids[2:]})
    ).status_code == 202
    await _wait_runner(rt)
    assert sorted(p["stage"] for _, p in box.items) == ["problem", "problem"]
    assert await q(rt, "SELECT id FROM config_backup_runs") == []


# ------------------------------------------------------------------ never grouped (owner)
async def test_lone_backup_failure_with_grouping_on_is_sent_at_once(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    """Grouping ON (defaults: wait, N 3, W 30 s): a config_backup failure outside a run is
    sent in the same engine pass: no grouping hold, no device incident."""
    from tests.grouping_helpers import UP, feed, lab

    await features(admin, config_backup=True)
    mail = await channel(admin, "mail")
    dev, pings = await lab(admin, ("Ping", "P1", "P2", "P3"))
    for sid in pings.values():
        await feed(rt, clock, sid, UP)
    await _rule_for_backups(admin, mail)
    fake = FakeAttempt(rt)
    fake.codes = {int(dev["id"]): "auth_failed"}
    rt.configbackup.attempt = fake  # type: ignore[method-assign]
    rt.configbackup.run_now([int(dev["id"])])  # "Back up now": not a run
    await _wait_runner(rt)
    assert [(c, p["stage"], p["device"]["id"]) for c, p in box.items] == [
        ("mail", "problem", int(dev["id"]))
    ]
    assert await _log(rt, reason="held_by_grouping") == []
    assert await q(rt, "SELECT id FROM device_incidents") == []
    [row] = await q(rt, "SELECT * FROM alert_state")
    assert row["incident_id"] is None and row["hold_reason"] is None
    # its recovery: at once as well
    box.clear()
    fake.codes = {}
    rt.configbackup.run_now([int(dev["id"])])
    await _wait_runner(rt)
    assert [p["stage"] for _, p in box.items] == ["recovery"]


@pytest.mark.parametrize("mode", ["wait", "immediate"])
async def test_device_down_backup_failure_has_its_own_path(
    mode: str, rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    """Ping + 3 other sensors fall together with the backup sensor: one grouped device
    message for the four (the backup sensor not a member, not counted), and the backup
    failure in its own message; nothing duplicated or swallowed."""
    from tests.grouping_helpers import DOWN, UP, feed, lab, members, rule

    await features(admin, config_backup=True)
    await settings(admin, alert_grouping_mode=mode)
    mail = await channel(admin, "mail")
    dev, pings = await lab(admin, ("Ping", "P1", "P2", "P3"))
    for sid in pings.values():
        await feed(rt, clock, sid, UP)
    await rule(admin, [mail], name="all", scope={"mode": "all"},
               on_statuses=["down", "warning", "up"])  # fmt: skip
    fake = FakeAttempt(rt)
    fake.codes = {int(dev["id"]): "connect_timeout"}
    rt.configbackup.attempt = fake  # type: ignore[method-assign]
    for sid in pings.values():
        await feed(rt, clock, sid, DOWN)
    rt.configbackup.run_now([int(dev["id"])])
    await _wait_runner(rt)
    await tick(rt, clock, 30)
    [inc] = await q(rt, "SELECT * FROM device_incidents")
    mem = await members(rt, int(inc["id"]))
    [cb] = await q(
        rt, "SELECT id FROM sensors WHERE device_id = :d AND type = 'config_backup'", d=dev["id"]
    )
    assert cb["id"] not in mem  # the backup sensor is no member (and not counted)
    if mode == "wait":
        assert sorted(mem) == sorted(pings.values())
    backup = [p for _, p in box.items if (p.get("sensor") or {}).get("id") == cb["id"]]
    assert [p["stage"] for p in backup] == ["problem"]
    grouped = [p for _, p in box.items if p.get("event") == "device.incident"]
    for p in grouped:
        assert cb["id"] not in [s["id"] for s in p["incident"]["sensors"]]
    others = [p for _, p in box.items if p.get("event") != "device.incident" and p not in backup]
    if mode == "wait":
        assert [p["stage"] for p in grouped] == ["incident_problem"] and others == []
    else:  # immediate: the incident's own flow; the backup sensor is never part of it
        assert all((p.get("sensor") or {}).get("id") != cb["id"] for p in others)
    assert await _log(rt, reason="held_by_grouping", sensor_id=cb["id"]) == []
