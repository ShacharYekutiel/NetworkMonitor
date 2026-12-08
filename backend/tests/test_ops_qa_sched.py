"""[ops] [ops-sched] QA (architecture § 18.12): "Also show scheduled runs I configured".

- a scheduled report run is recorded for the user who saved its schedule only when that user
  turned `operations.scheduled` ON (`origin: "schedule"`, history filter `origin=schedule`,
  frames only to that user, "Run again" starts a normal user operation);
- a scheduled profile scan goes to the user who last saved its schedule (a PATCH that sends a
  schedule field moves it; a rename does not), never to another admin with the preference ON;
- the configuring user deleted: `configured_by` becomes NULL and nothing is recorded.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import Any

import httpx
from sqlalchemy import text

from netmon.runtime import Runtime
from tests.conftest import default_group_id, requires_db
from tests.test_ops_qa_permissions import _client, _login, _user, needs, op_count, wait_done

pytestmark = requires_db

REPORT = {
    "name": "Weekly sched",
    "language": "en",
    "sections": ["availability"],
    "schedule": "weekly",
    "weekday": 1,
    "send_time": "07:47",
    "email_to": [],
}


async def scalar(rt: Runtime, sql: str, **kw: Any) -> Any:
    async with rt.sessionmaker() as s:
        return (await s.execute(text(sql), kw)).scalar()


@needs("report.run")
async def test_scheduled_report_run(rt: Runtime, admin: httpx.AsyncClient, feats: Any) -> None:
    feats(reports=True)
    rid = (await admin.post("/api/reports", json=REPORT)).json()["id"]

    async def due() -> int:
        async with rt.sessionmaker() as s:
            await s.execute(
                text("UPDATE reports SET next_run_at = :t WHERE id = :r"),
                {"t": rt.clock.now() - timedelta(minutes=1), "r": rid},
            )
            await s.commit()
        n = await rt.reports.run_due()
        await rt.reports.idle()
        return n

    # preference OFF (default): the scheduled run is not an operation
    assert await due() == 1
    assert await op_count(rt) == 0
    r = await admin.patch("/api/auth/me", json={"preferences": {"operations.scheduled": True}})
    assert r.status_code == 200
    q: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    rt.hub.listeners.append(q)
    try:
        assert await due() == 1
    finally:
        rt.hub.listeners.remove(q)
    h = (await admin.get("/api/operations/history?origin=schedule")).json()
    assert h["total"] == 1, h
    op = await wait_done(admin, h["items"][0]["id"])
    assert op["origin"] == "schedule" and op["kind"] == "report.run"
    assert op["params"]["send"] is True and op["params"]["report_name"] == "Weekly sched"
    assert op["target"] == {"type": "report", "id": rid, "name": "Weekly sched"}
    assert op["result"]["type"] == "report_run" and op["result"]["available"] is True
    assert (await admin.get("/api/operations/history?origin=user")).json()["total"] == 0
    me = await scalar(rt, "SELECT id FROM users WHERE username = 'admin'")
    frames = [m for m in list(q._queue) if m["type"].startswith("operation")]  # noqa: SLF001
    assert frames and all(m.get("user_id") == me for m in frames), frames[:3]
    # "Run again" of a scheduled run: a normal operation of the user
    r = await admin.post(f"/api/operations/{op['id']}/rerun")
    assert r.status_code == 202, r.text
    await rt.reports.idle()
    again = await wait_done(admin, r.json()["operation"]["id"])
    assert again["origin"] == "user" and again["params"] == op["params"]


@needs("discovery.scan")
async def test_scheduled_profile_goes_to_who_saved_the_schedule(
    rt: Runtime, app: Any, admin: httpx.AsyncClient
) -> None:
    from netmon.discovery.scheduler import DiscoveryScheduler

    other_id = await _user(admin, "sched2", "admin")
    gid = await default_group_id(admin)
    pid = (
        await admin.post(
            "/api/discovery/profiles",
            json={
                "name": "nightly-qa",
                "targets": ["127.0.95.1"],
                "group_id": gid,
                "options": {"ping": False, "tcp": False, "snmp_port": 1},
                "schedule_enabled": True,
                "schedule_every_hours": 24,
            },
        )
    ).json()["id"]
    me = await scalar(rt, "SELECT id FROM users WHERE username = 'admin'")
    cb = "SELECT configured_by FROM discovery_profiles WHERE id = :p"
    assert await scalar(rt, cb, p=pid) == me
    for c in (admin,):
        r = await c.patch("/api/auth/me", json={"preferences": {"operations.scheduled": True}})
        assert r.status_code == 200
    async with _client(app) as other:
        await _login(other, "sched2")
        r = await other.patch("/api/auth/me", json={"preferences": {"operations.scheduled": True}})
        assert r.status_code == 200
        # a rename does not move the schedule's owner; a schedule field does
        r = await other.patch(f"/api/discovery/profiles/{pid}", json={"name": "nightly-qa2"})
        assert r.status_code == 200, r.text
        assert await scalar(rt, cb, p=pid) == me
        r = await other.patch(f"/api/discovery/profiles/{pid}", json={"schedule_every_hours": 12})
        assert r.status_code == 200, r.text
        assert await scalar(rt, cb, p=pid) == other_id

        async def run_due() -> list[int]:
            async with rt.sessionmaker() as s:
                await s.execute(
                    text("UPDATE discovery_profiles SET next_run_at = now() - interval '1 m'")
                )
                await s.commit()
            started = await DiscoveryScheduler(rt).run_due()
            await rt.discovery.wait()
            return started

        assert len(await run_due()) == 1
        mine = (await admin.get("/api/operations/history")).json()
        theirs = (await other.get("/api/operations/history")).json()
        assert mine["total"] == 0, mine
        assert theirs["total"] == 1 and theirs["items"][0]["origin"] == "schedule"
        await wait_done(other, theirs["items"][0]["id"])
    # the configuring user deleted: configured_by NULL, nothing recorded
    r = await admin.delete(f"/api/users/{other_id}")
    assert r.status_code == 204, r.text
    assert await scalar(rt, cb, p=pid) is None
    n = await op_count(rt)
    assert len(await run_due()) == 1
    assert await op_count(rt) == n
