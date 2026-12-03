"""[ops] The existing asynchronous subsystems as operations (architecture § 18.5): the old
endpoints create one operation each (`operation_id` in their 202 body, nothing else changed),
progress / finish follow the subsystem's own row, frames go only to the owner, refusals leave
no row, "Run again" adapters start a new operation through the same path, and the [ops-sched]
scheduled runs of a profile / report whose schedule the user saved."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.operations.kinds import existing
from netmon.operations.registry import KINDS, StartContext, rerun_of
from netmon.runtime import Runtime
from tests.conftest import default_group_id, make_device, requires_db

pytestmark = requires_db


# ---------------------------------------------------------------------------- helpers
async def op_row(rt: Runtime, op_id: int) -> Any:
    async with rt.sessionmaker() as s:
        return (await s.execute(text("SELECT * FROM operations WHERE id = :i"), {"i": op_id})).one()


async def wait_done(rt: Runtime, op_id: int, timeout: float = 30.0) -> Any:
    end = asyncio.get_running_loop().time() + timeout
    while True:
        r = await op_row(rt, op_id)
        if r.finished_at is not None:
            return r
        if asyncio.get_running_loop().time() > end:
            raise AssertionError(f"operation {op_id} still {r.state}")
        await asyncio.sleep(0.05)


async def op_count(rt: Runtime) -> int:
    async with rt.sessionmaker() as s:
        return int((await s.execute(text("SELECT count(*) FROM operations"))).scalar_one())


async def uid(rt: Runtime, name: str = "admin") -> int:
    async with rt.sessionmaker() as s:
        return int(
            (
                await s.execute(text("SELECT id FROM users WHERE username = :n"), {"n": name})
            ).scalar_one()
        )


def frames(rt: Runtime) -> asyncio.Queue[dict[str, Any]]:
    q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=1_000_000)
    rt.hub.listeners.append(q)
    return q


async def ctx_for(rt: Runtime, session: Any, name: str = "admin") -> StartContext:
    from netmon.models import User
    from netmon.services.audit import AuditCtx

    user = (
        await session.execute(text("SELECT id FROM users WHERE username = :n"), {"n": name})
    ).scalar_one()
    u = await session.get(User, user)
    return StartContext(rt=rt, session=session, user=u, audit=AuditCtx.system(rt))


async def rerun(rt: Runtime, kind: str, op_id: int) -> Any:
    """Run again through the registry's adapter with the stored input."""
    r = await op_row(rt, op_id)
    fn = rerun_of(KINDS[kind])
    assert fn is not None
    async with rt.sessionmaker() as session:
        ctx = await ctx_for(rt, session)
        return await fn(ctx, r.input)


def owner_frames(q: asyncio.Queue[dict[str, Any]], op_id: int) -> list[dict[str, Any]]:
    out = []
    while not q.empty():
        f = q.get_nowait()
        if f.get("type") == "operation.update" and (f.get("data") or {}).get("id") == op_id:
            out.append(f)
    return out


# ---------------------------------------------------------------------------- topology
async def test_topology_refresh_operation(rt: Runtime, admin: httpx.AsyncClient) -> None:
    q = frames(rt)
    try:
        r = await admin.post("/api/topology/refresh")
        assert r.status_code == 202, r.text
        body = r.json()
        op_id = body["operation_id"]
        assert isinstance(op_id, int) and body["status"] == "running"
        await rt.topology.wait()
        row = await wait_done(rt, op_id)
        assert row.kind == "topology.refresh" and row.state == "succeeded"
        assert row.user_id == await uid(rt)
        assert row.result_type == "topology" and row.progress_total == 0
        assert row.counters == {"ok": 0, "failed": 0, "links": 0}
        assert row.params == {} and row.input == {}
        got = owner_frames(q, op_id)
        assert got and all(f.get("user_id") == row.user_id for f in got)
        # "Run again": a new operation through the same path
        h = await rerun(rt, "topology.refresh", op_id)
        assert h.id is not None and h.id != op_id
        await rt.topology.wait()
        assert (await wait_done(rt, h.id)).state == "succeeded"
    finally:
        rt.hub.listeners.remove(q)


async def test_topology_refresh_refused_leaves_no_row(
    rt: Runtime, admin: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def hang(stats: dict[str, int]) -> dict[str, int]:
        await asyncio.sleep(30)
        return stats

    monkeypatch.setattr(rt.topology, "refresh", hang)
    first = await admin.post("/api/topology/refresh")
    assert first.status_code == 202
    n = await op_count(rt)
    r = await admin.post("/api/topology/refresh")
    assert r.status_code == 409 and r.json()["error"]["code"] == "topology_refresh_running"
    assert await op_count(rt) == n  # discarded
    monkeypatch.setattr(rt.topology, "total_budget_s", 0.01)
    await rt.topology.shutdown()  # shutdown of the hanging refresh: "Cancelled by shutdown"
    row = await wait_done(rt, first.json()["operation_id"])
    assert row.state == "failed" and row.error_code == "subsystem"


# ---------------------------------------------------------------------------- discovery
async def test_discovery_scan_operation(rt: Runtime, admin: httpx.AsyncClient) -> None:
    gid = await default_group_id(admin)
    r = await admin.post(
        "/api/discovery/scans",
        json={
            "targets": ["127.0.9.1", "127.0.9.2"],
            "group_id": gid,
            "options": {"ping": False, "tcp": False, "snmp_port": 1},
        },
    )
    assert r.status_code == 202, r.text
    scan = r.json()
    op_id = scan["operation_id"]
    await rt.discovery.wait()
    row = await wait_done(rt, op_id)
    assert row.kind == "discovery.scan" and row.state == "succeeded"
    assert row.params == {"profile_name": None, "hosts": 2}
    assert row.progress_done == 2 and row.progress_total == 2
    assert row.result_type == "discovery_scan" and row.result_id == scan["id"]
    assert row.input is None  # an ad-hoc scan is not offered "Run again"
    with pytest.raises(Exception) as exc:
        await rerun(rt, "discovery.scan", op_id)
    assert getattr(exc.value, "code", None) == "not_rerunnable"


async def test_discovery_profile_scan_cancel_and_rerun(
    rt: Runtime, admin: httpx.AsyncClient
) -> None:
    gid = await default_group_id(admin)
    p = await admin.post(
        "/api/discovery/profiles",
        json={
            "name": "lab",
            "targets": ["127.0.10.0/24"],
            "group_id": gid,
            "options": {"ping": False, "tcp": False, "snmp_port": 1},
        },
    )
    assert p.status_code == 201, p.text
    pid = p.json()["id"]
    r = await admin.post(f"/api/discovery/profiles/{pid}/run")
    assert r.status_code == 202, r.text
    op_id = r.json()["operation_id"]
    # a second run while it runs: 409 scan_running, no operation left behind
    n = await op_count(rt)
    again = await admin.post(f"/api/discovery/profiles/{pid}/run")
    assert again.status_code == 409 and again.json()["error"]["code"] == "scan_running"
    assert await op_count(rt) == n
    h = rt.operations.get(op_id)
    assert h is not None and h.can_cancel()
    await rt.operations.request_cancel(h)
    await rt.discovery.wait()
    row = await wait_done(rt, op_id)
    assert row.state == "cancelled"
    assert row.params["profile_name"] == "lab" and row.params["hosts"] == 254
    assert row.target_type == "discovery_profile" and row.target_id == pid
    scan = (await admin.get(f"/api/discovery/scans/{row.result_id}")).json()
    assert scan["status"] == "cancelled"
    h2 = await rerun(rt, "discovery.scan", op_id)
    assert h2.id != op_id
    await rt.operations.request_cancel(h2)
    await rt.discovery.wait()
    assert (await wait_done(rt, h2.id)).state == "cancelled"


async def test_discovery_keep_scans_is_a_setting(rt: Runtime, admin: httpx.AsyncClient) -> None:
    from netmon.services import settings as settings_svc

    async with rt.sessionmaker() as s:
        for _ in range(5):
            await s.execute(
                text(
                    "INSERT INTO discovery_scans (trigger, status, targets, total_hosts, "
                    "started_at, finished_at) VALUES ('manual', 'completed', '{10.0.0.1}', 1, "
                    "now(), now())"
                )
            )
        await settings_svc.put(s, "discovery_keep_scans", 3)
        await s.commit()
    assert await rt.discovery.prune() == 2


# ---------------------------------------------------------------------------- ports
async def test_ports_refresh_operation(rt: Runtime, admin: httpx.AsyncClient) -> None:
    d = await make_device(admin, name="sw1", host="127.0.11.1")
    async with rt.sessionmaker() as s:  # inventory forced on: the run itself fails (no agent)
        await s.execute(
            text("UPDATE devices SET port_inventory = 'on', arp_collect = 'off' WHERE id = :d"),
            {"d": d["id"]},
        )
        await s.commit()
    r = await admin.post(f"/api/devices/{d['id']}/ports/refresh")
    if r.status_code == 409:  # the class detection decided otherwise: nothing to run
        assert await op_count(rt) == 0
        return
    assert r.status_code == 202, r.text
    body = r.json()
    assert set(body) == {"device_id", "queued", "operation_id"}
    row = await wait_done(rt, body["operation_id"], timeout=60)
    assert row.kind == "ports.refresh" and row.target_name == "sw1"
    assert row.result_type == "device" and row.result_key == "ports"
    assert row.state in ("succeeded", "failed")
    if row.state == "failed":
        assert row.error_code in ("subsystem", "internal")


# ---------------------------------------------------------------------------- config backup
async def test_config_backup_run_operation(
    rt: Runtime, admin: httpx.AsyncClient, feats: Any
) -> None:
    feats(config_backup=True)
    await rt.configbackup.feature_changed("config_backup", True)
    try:
        await make_device(admin, name="plain", host="127.0.12.1")  # no SSH: not eligible
        r = await admin.post("/api/config-backups/run", json={})
        assert r.status_code == 202, r.text
        body = r.json()
        assert set(body) == {"queued", "operation_id"} and body["queued"] == 0
        row = await wait_done(rt, body["operation_id"])
        assert row.kind == "config_backup.run" and row.state == "succeeded"
        assert row.counters == {"ok": 0, "failed": 0, "skipped": 1}
        assert row.result_type == "config_backups" and row.params == {"device_count": 0}
        h = await rerun(rt, "config_backup.run", body["operation_id"])
        assert (await wait_done(rt, h.id)).state == "succeeded"
    finally:
        await rt.configbackup.feature_changed("config_backup", False)


async def test_config_backup_tracker_units() -> None:
    from netmon.configbackup.runner import OpTracker

    class H:
        def __init__(self) -> None:
            self.items: list[dict[str, Any]] = []
            self.inc: dict[str, int] = {}

        def progress(self, *a: Any, inc: dict[str, int] | None = None, **k: Any) -> None:
            for key, v in (inc or {}).items():
                self.inc[key] = self.inc.get(key, 0) + v

        def fail_item(self, **kw: Any) -> None:
            self.items.append(kw)

    h = H()
    t = OpTracker(h, {1: "a", 2: "b", 3: "c"}, seq0=5)
    assert not t.attempt(1, {"last_result": "ok"}, False)
    assert not t.attempt(9, {"last_result": "ok"}, False)  # not in this operation
    assert not t.attempt(2, {"last_error": "auth_failed", "last_message": "denied"}, True)
    assert t.attempt(3, None, False)  # gone / not eligible any more: skipped
    assert t.counters() == {"ok": 1, "failed": 1, "skipped": 1}
    assert t.final_state() == "partial"
    assert h.items == [
        {"name": "b", "code": "auth_failed", "message": "denied", "item_type": "device",
         "item_id": 2}
    ]  # fmt: skip


# ---------------------------------------------------------------------------- reports
REPORT = {
    "name": "Weekly ops",
    "language": "en",
    "sections": ["availability"],
    "schedule": "weekly",
    "weekday": 1,
    "send_time": "07:47",
    "email_to": [],
}


async def test_report_run_preview_and_rerun(
    rt: Runtime, admin: httpx.AsyncClient, feats: Any
) -> None:
    feats(reports=True)
    rid = (await admin.post("/api/reports", json=REPORT)).json()["id"]
    start = datetime(2026, 11, 2, tzinfo=UTC)
    r = await admin.post(
        f"/api/reports/{rid}/run",
        json={
            "period_start": start.isoformat(),
            "period_end": (start + timedelta(days=7)).isoformat(),
            "send": False,
        },
    )
    assert r.status_code == 202, r.text
    run = r.json()
    await rt.reports.idle()
    row = await wait_done(rt, run["operation_id"])
    assert row.kind == "report.run" and row.state == "succeeded"
    assert row.result_type == "report_run" and row.result_id == run["id"]
    assert row.params == {
        "report_name": "Weekly ops",
        "send": False,
        "period_start": "2026-11-02T00:00:00Z",
        "period_end": "2026-11-09T00:00:00Z",
    }
    h = await rerun(rt, "report.run", run["operation_id"])
    await rt.reports.idle()
    again = await wait_done(rt, h.id)
    assert again.state == "succeeded" and again.params == row.params
    assert again.result_id != run["id"]
    p = await admin.post("/api/reports/preview", json={"report": {"sections": ["availability"]}})
    assert p.status_code == 202, p.text
    await rt.reports.idle()
    prow = await wait_done(rt, p.json()["operation_id"])
    assert prow.kind == "report.preview" and prow.state == "succeeded"
    assert set(prow.params) == {"period_start", "period_end"}


async def test_report_finish_mapping() -> None:
    from netmon.reports.scheduler import finish_report_op

    class H:
        def __init__(self) -> None:
            self.done: tuple[Any, ...] | None = None
            self.failed: list[str] = []

        def fail_item(self, **kw: Any) -> None:
            self.failed.append(kw["name"])

        async def finish(self, state: str, **kw: Any) -> None:
            self.done = (state, kw.get("counters"), kw.get("error_code"))

    ok = {"target": "email:a@example.net", "ok": True}
    bad = {"target": "channel:3", "ok": False, "error": "HTTP 500"}
    h = H()
    await finish_report_op(h, "partial", [ok, bad])
    assert h.done == ("partial", {"deliveries_ok": 1, "deliveries_failed": 1}, None)
    assert h.failed == ["channel:3"]
    h = H()
    await finish_report_op(h, "", [bad])  # a resend: judged by its own deliveries
    assert h.done == ("failed", {"deliveries_ok": 0, "deliveries_failed": 1}, "subsystem")


# ---------------------------------------------------------------------------- syslog cleanup
async def _seed_syslog(rt: Runtime, n: int) -> None:
    async with rt.sessionmaker() as s:
        await s.execute(
            text(
                "INSERT INTO syslog_messages (time, source_ip, transport, format, facility, "
                "severity, program, message) SELECT now() - make_interval(mins => g), "
                "CAST('10.9.9.9' AS inet), 'udp', 'rfc3164', 1, 6, 'SNMP', 'x' || g "
                "FROM generate_series(1, :n) g"
            ),
            {"n": n},
        )
        await s.commit()


async def test_syslog_cleanup_operation_and_cancel(
    rt: Runtime, admin: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from netmon.ingest import syslog_cleanup

    r = await admin.put("/api/settings", json={"feature_syslog_enabled": True})
    assert r.status_code == 200, r.text
    await _seed_syslog(rt, 500)
    rule = (
        await admin.post("/api/syslog-filters", json={"name": "SNMP", "program": "snmp"})
    ).json()
    pv = (await admin.post(f"/api/syslog-filters/{rule['id']}/cleanup-preview")).json()
    monkeypatch.setattr(syslog_cleanup, "BATCH", 50)
    monkeypatch.setattr(syslog_cleanup, "PAUSE_S", 0.05)
    r = await admin.post(
        f"/api/syslog-filters/{rule['id']}/cleanup",
        json={"until": pv["until"], "expected": pv["count"]},
    )
    assert r.status_code == 202, r.text
    job = r.json()
    op_id = job.pop("operation_id")
    assert job["state"] == "running" and "cancel" not in job
    status = (await admin.get("/api/syslog-filters/cleanup")).json()["cleanup"]
    assert "operation_id" not in status and "cancel" not in status  # the job dict is unchanged
    await asyncio.sleep(0.12)
    h = rt.operations.get(op_id)
    assert h is not None and h.can_cancel()
    await rt.operations.request_cancel(h)
    row = await wait_done(rt, op_id)
    assert row.state == "cancelled" and row.kind == "syslog.cleanup"
    status = (await admin.get("/api/syslog-filters/cleanup")).json()["cleanup"]
    assert status["state"] == "cancelled"
    assert 0 < row.counters["deleted"] == status["deleted"] < 500
    assert row.progress_total == 500
    assert set(row.params) == {"rule_name", "action", "keep_n", "until"}
    assert (row.params["rule_name"], row.params["action"]) == ("SNMP", "drop")
    # a full run
    monkeypatch.setattr(syslog_cleanup, "PAUSE_S", 0.0)
    pv = (await admin.post(f"/api/syslog-filters/{rule['id']}/cleanup-preview")).json()
    r = await admin.post(
        f"/api/syslog-filters/{rule['id']}/cleanup",
        json={"until": pv["until"], "expected": pv["count"]},
    )
    row = await wait_done(rt, r.json()["operation_id"])
    assert row.state == "succeeded" and row.counters == {"deleted": pv["count"]}


# ---------------------------------------------------------------------------- assistant
async def test_digest_mapping_and_stop_sweep(rt: Runtime, admin: httpx.AsyncClient) -> None:
    from netmon.assistant.features.digest import DigestService, finish_digest_op

    class H:
        def __init__(self) -> None:
            self.done: tuple[Any, ...] | None = None

        async def finish(self, state: str, **kw: Any) -> None:
            self.done = (state, kw.get("error_code"))

    for status, reason, want in (
        ("ok", None, ("succeeded", None)),
        ("failed", "assistant_cap_reached", ("failed", "cap_reached")),
        ("failed", "feature_off", ("failed", "subsystem")),
    ):
        h = H()
        await finish_digest_op(h, status, reason)
        assert h.done == want
    async with rt.sessionmaker() as s:
        await s.execute(
            text(
                "INSERT INTO assistant_artifacts (kind, key, status, data) "
                "VALUES ('digest', 'digest:2026-12-01', 'running', '{}')"
            )
        )
        await s.commit()
    assert await DigestService(rt).mark_interrupted() == 1
    async with rt.sessionmaker() as s:
        st = (
            await s.execute(
                text("SELECT status, skip_reason FROM assistant_artifacts WHERE kind = 'digest'")
            )
        ).one()
    assert (st.status, st.skip_reason) == ("failed", "interrupted")


async def test_incident_summary_mapping(rt: Runtime) -> None:
    from netmon.assistant.features.correlate import CorrelationService

    class H:
        def __init__(self) -> None:
            self.done: tuple[Any, ...] | None = None

        async def finish(self, state: str, **kw: Any) -> None:
            self.done = (state, kw.get("error_code"))

    svc = CorrelationService(rt)
    for status, want in (
        ("ok", ("succeeded", None)),
        ("cap", ("failed", "cap_reached")),
        ("not_found", ("failed", "target_gone")),
        ("invalid_output", ("failed", "subsystem")),
    ):

        async def fake(incident_id: int, *, force: bool = False, _s: str = status) -> str:
            return _s

        svc.summarize = fake  # type: ignore[method-assign]
        h = H()
        assert await svc._summary_op(1, True, h) == status  # noqa: SLF001
        assert h.done == want


# ---------------------------------------------------------------------------- [ops-sched]
async def test_scheduled_profile_run_for_its_owner(rt: Runtime, admin: httpx.AsyncClient) -> None:
    from netmon.discovery.scheduler import DiscoveryScheduler

    gid = await default_group_id(admin)
    body = {
        "name": "nightly",
        "targets": ["127.0.13.1"],
        "group_id": gid,
        "options": {"ping": False, "tcp": False, "snmp_port": 1},
        "schedule_enabled": True,
        "schedule_every_hours": 24,
    }
    pid = (await admin.post("/api/discovery/profiles", json=body)).json()["id"]
    me = await uid(rt)
    async with rt.sessionmaker() as s:
        assert (
            await s.execute(
                text("SELECT configured_by FROM discovery_profiles WHERE id = :p"), {"p": pid}
            )
        ).scalar_one() == me
        await s.execute(text("UPDATE discovery_profiles SET next_run_at = now() - interval '1 m'"))
        await s.commit()
    sched = DiscoveryScheduler(rt)
    # preference OFF (default): the run is recorded for nobody
    assert len(await sched.run_due()) == 1
    await rt.discovery.wait()
    assert await op_count(rt) == 0
    r = await admin.patch("/api/auth/me", json={"preferences": {"operations.scheduled": True}})
    assert r.status_code == 200, r.text
    async with rt.sessionmaker() as s:
        await s.execute(text("UPDATE discovery_profiles SET next_run_at = now() - interval '1 m'"))
        await s.commit()
    started = await sched.run_due()
    assert len(started) == 1
    await rt.discovery.wait()
    async with rt.sessionmaker() as s:
        op = (await s.execute(text("SELECT * FROM operations"))).one()
    op = await wait_done(rt, op.id)
    assert op.origin == "schedule" and op.user_id == me and op.kind == "discovery.scan"
    assert op.result_id == started[0] and op.state == "succeeded"
    assert op.input == {"profile_id": pid}


async def test_scheduled_report_configured_by(
    rt: Runtime, admin: httpx.AsyncClient, feats: Any
) -> None:
    feats(reports=True)
    rid = (await admin.post("/api/reports", json=REPORT)).json()["id"]
    me = await uid(rt)

    async def configured_by() -> Any:
        async with rt.sessionmaker() as s:
            return (
                await s.execute(text("SELECT configured_by FROM reports WHERE id = :r"), {"r": rid})
            ).scalar_one()

    assert await configured_by() == me
    async with rt.sessionmaker() as s:
        await s.execute(text("UPDATE reports SET configured_by = NULL"))
        await s.commit()
    await admin.patch(f"/api/reports/{rid}", json={"name": "renamed"})
    assert await configured_by() is None  # not a schedule change
    await admin.patch(f"/api/reports/{rid}", json={"send_time": "06:13"})
    assert await configured_by() == me
    assert await existing.schedule_owner(rt, "reports", rid) is None  # preference OFF
    await admin.patch("/api/auth/me", json={"preferences": {"operations.scheduled": True}})
    assert await existing.schedule_owner(rt, "reports", rid) == me


# ---------------------------------------------------------------------------- helpers
async def test_noop_handle_and_too_many() -> None:
    assert not existing.NOOP and existing.ensure(None) is existing.NOOP
    existing.NOOP.progress(1, 2, inc={"x": 1})
    await existing.NOOP.finish("succeeded")
    assert existing.op_id(None) is None
    exc = existing.too_many(["body", "device_ids"], 5, "tree.move")
    assert exc.status == 422 and exc.details == [  # type: ignore[attr-defined]
        {"loc": ["body", "device_ids"], "msg": "at most 5 items", "max": 5, "use_kind": "tree.move"}
    ]
    moved = existing.params_loc(
        type("E", (), {"details": [{"loc": ["body", "items", 0]}, {"loc": ["query", "x"]}]})()
    )
    assert moved.details == [{"loc": ["body", "params", "items", 0]}, {"loc": ["query", "x"]}]
