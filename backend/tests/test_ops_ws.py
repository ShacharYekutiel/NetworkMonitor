"""[ops] WebSocket frames of My operations: owner-only routing, coalescing of
`operation.update` (per id) and `operations.summary` (per user) in a stalled socket's outbox,
`operation.removed` / `operations.seen` never coalesced, throttled progress frames."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from typing import Any

import pytest

from netmon.operations.service import OperationsService
from netmon.realtime.hub import COALESCE_KEYS, Hub
from netmon.runtime import Runtime
from tests.conftest import requires_db
from tests.test_ops_service import add_user, user_id
from tests.test_ws_hub_units import FakeWS, drained


def test_coalesce_keys() -> None:
    assert COALESCE_KEYS["operation.update"] == "id"
    assert COALESCE_KEYS["operations.summary"] == "user_id"
    assert "operation.removed" not in COALESCE_KEYS
    assert "operations.seen" not in COALESCE_KEYS


def _op(i: int, done: int, state: str = "running") -> dict[str, Any]:
    return {"id": i, "operation": {"id": i, "state": state, "progress": {"done": done}}}


async def test_stalled_socket_keeps_one_frame_per_operation_and_one_summary() -> None:
    hub = Hub()
    ws = FakeWS(block=True)
    client = hub.register(ws, user_id=5)
    for done in range(1000):
        for i in (1, 2, 3):
            hub.send_to_user(5, "operation.update", _op(i, done))
        hub.send_to_user(5, "operations.summary", {"user_id": 5, "summary": {"running": done}})
    hub.send_to_user(5, "operation.removed", {"ids": [9], "finished_before": None})
    hub.send_to_user(
        5, "operations.seen", {"ids": None, "finished_before": "2026-12-03T10:00:00.000Z"}
    )
    hub.send_to_user(5, "operation.update", _op(1, 5000, "succeeded"))
    # the first frame may already be in flight; at most one waiting frame per op and summary
    assert client.waiting <= 1 + 3 + 1 + 2
    ws.block = False
    ws._gate.set()  # noqa: SLF001
    await drained(hub)
    types = ws.types()
    assert types.count("operation.removed") == 1 and types.count("operations.seen") == 1
    last = {}
    for m in ws.sent:
        if m["type"] == "operation.update":
            last[m["data"]["id"]] = m["data"]["operation"]
    assert last[1]["state"] == "succeeded" and last[1]["progress"]["done"] == 5000
    assert last[2]["progress"]["done"] == 999 and last[3]["progress"]["done"] == 999
    summ = [m for m in ws.sent if m["type"] == "operations.summary"]
    assert summ[-1]["data"]["summary"]["running"] == 999
    # the finish of op 1 was sent after the removed / seen events: it stays after them
    idx_removed = types.index("operation.removed")
    idx_final = max(
        n for n, m in enumerate(ws.sent) if m["type"] == "operation.update" and m["data"]["id"] == 1
    )
    assert idx_final > idx_removed


@pytest.fixture
async def svc(rt: Runtime, admin: Any) -> AsyncIterator[OperationsService]:
    s: OperationsService = rt.operations
    saved = (s.flush_interval_s, s.frame_interval_s)
    s.flush_interval_s, s.frame_interval_s = 0.2, 0.2
    yield s
    for h in s.live_handles():
        await h.finish("failed")
    s.flush_interval_s, s.frame_interval_s = saved


@requires_db
async def test_frames_go_to_the_owner_only_and_are_throttled(
    rt: Runtime, svc: OperationsService
) -> None:
    owner = await user_id(rt)
    other = await add_user(rt, "someone")
    mine, theirs, anon = FakeWS(), FakeWS(), FakeWS()
    clients = [
        rt.hub.register(mine, user_id=owner, is_admin=True),
        rt.hub.register(theirs, user_id=other, is_admin=True),
        rt.hub.register(anon),
    ]
    try:
        h = await svc.start(user_id=owner, kind="sensors.bulk_delete", total=100)
        for i in range(100):
            h.progress(i + 1, inc={"deleted": 1})
            await asyncio.sleep(0.01)  # ~1 s of progress
        await h.finish("succeeded", counters={"deleted": 100})
        await asyncio.sleep(0.3)
        await drained(rt.hub)
        for ws in (theirs, anon):  # broadcasts (status rollups) may arrive; no operation frame
            assert not [m for m in ws.sent if m["type"].startswith("operation")]
        upd = [m for m in mine.sent if m["type"] == "operation.update"]
        # start + throttled progress (≤ 1 per 200 ms over ~1 s) + finish
        assert 2 <= len(upd) <= 2 + 8
        assert upd[-1]["data"]["operation"]["state"] == "succeeded"
        assert upd[-1]["data"]["operation"]["counters"] == {"deleted": 100}
        summ = [m for m in mine.sent if m["type"] == "operations.summary"]
        assert summ[-1]["data"]["user_id"] == owner
        assert summ[-1]["data"]["summary"]["unseen"] == 1
        assert upd[-1]["data"]["operation"]["progress"]["done"] == 100
    finally:
        for c in clients:
            await rt.hub.unregister(c)


@requires_db
async def test_frames_follow_the_owners_current_role(rt: Runtime, svc: OperationsService) -> None:
    """defects.md D3: after a demotion the live frames say `cancellable: false` and
    `result.available: false` / `forbidden` (as the REST response), without a query per frame."""
    from sqlalchemy import text

    from netmon.operations import ResultRef

    owner = await add_user(rt, "demoted")
    q: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    rt.hub.listeners.append(q)
    h = await svc.start(
        user_id=owner, kind="discovery.scan", total=100, result=ResultRef("discovery_scan", 1)
    )
    h.on_cancel(lambda: None)
    h.progress(1)
    await asyncio.sleep(0.3)
    frames = [m for m in _drain(q) if m["type"] == "operation.update"]
    assert frames[-1]["data"]["operation"]["cancellable"] is True
    async with rt.sessionmaker() as s:
        await s.execute(text("UPDATE users SET role = 'viewer' WHERE id = :u"), {"u": owner})
        await s.commit()
    reads0 = svc.stats["role_reads"]
    for i in range(30):  # ~1.5 s of progress: frames keep coming
        h.progress(i + 2)
        await asyncio.sleep(0.05)
    op = [m for m in _drain(q) if m["type"] == "operation.update"][-1]["data"]["operation"]
    assert op["cancellable"] is False
    assert op["result"]["available"] is False and op["result"]["reason"] == "forbidden"
    assert svc.stats["role_reads"] - reads0 <= 3  # one query per second, not per frame
    await h.finish("succeeded")
    fin = [m for m in _drain(q) if m["type"] == "operation.update"][-1]["data"]["operation"]
    assert fin["rerun"] is False and fin["result"]["reason"] == "forbidden"


@requires_db
async def test_final_frame_reads_the_role_when_the_cache_was_emptied(
    rt: Runtime, svc: OperationsService
) -> None:
    """Race seen in CI: the loop empties the role cache while a finish is between leaving `_live`
    and its announcement (no live operation left), inside the TTL. The final frame re-reads the
    owner's role instead of using the role the operation started with."""
    from sqlalchemy import text

    from netmon.operations import ResultRef

    owner = await add_user(rt, "demoted-at-finish")
    q: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    rt.hub.listeners.append(q)
    h = await svc.start(
        user_id=owner, kind="discovery.scan", total=10, result=ResultRef("discovery_scan", 1)
    )
    async with rt.sessionmaker() as s:
        await s.execute(text("UPDATE users SET role = 'viewer' WHERE id = :u"), {"u": owner})
        await s.commit()
    real_prepare = svc._prepare_finish

    def prepare_then_loop_clears(*a: Any, **kw: Any) -> Any:
        out = real_prepare(*a, **kw)
        svc._roles.clear()  # what `_refresh_roles` does when `_live` is empty
        svc._roles_at = time.monotonic()  # ... inside the TTL
        return out

    svc._prepare_finish = prepare_then_loop_clears  # type: ignore[method-assign]
    await h.finish("succeeded")
    fin = [m for m in _drain(q) if m["type"] == "operation.update"][-1]["data"]["operation"]
    assert fin["result"]["available"] is False and fin["result"]["reason"] == "forbidden"


def _drain(q: asyncio.Queue[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    while not q.empty():
        out.append(q.get_nowait())
    return out


@requires_db
async def test_role_patch_applies_at_the_next_frame(
    rt: Runtime, svc: OperationsService, admin: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A demotion through `PATCH /api/users/{id}` re-reads the roles at the next frame tick
    (not only after `ROLE_TTL_S`)."""
    import netmon.operations.service as svc_mod

    r = await admin.post(
        "/api/users", json={"username": "boss", "password": "boss-pass-1", "role": "admin"}
    )
    assert r.status_code == 201, r.text
    uid = r.json()["id"]
    q: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    rt.hub.listeners.append(q)
    h = await svc.start(user_id=uid, kind="discovery.scan", total=10)
    h.on_cancel(lambda: None)
    h.progress(1)
    await asyncio.sleep(0.3)
    assert [m for m in _drain(q) if m["type"] == "operation.update"][-1]["data"]["operation"][
        "cancellable"
    ]
    monkeypatch.setattr(svc_mod, "ROLE_TTL_S", 1e12)  # only the hook can refresh now (> any uptime)
    await svc._refresh_roles(0.0, force=True)  # noqa: SLF001 - a fresh cache (admin)
    svc._roles_at = asyncio.get_running_loop().time() + 10**6  # noqa: SLF001
    r = await admin.patch(f"/api/users/{uid}", json={"role": "viewer"})
    assert r.status_code == 200, r.text
    h.progress(2)
    await asyncio.sleep(0.3)
    op = [m for m in _drain(q) if m["type"] == "operation.update"][-1]["data"]["operation"]
    assert op["cancellable"] is False
    await h.finish("succeeded")
