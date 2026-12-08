"""[ops] Frames of one test never reach the next one.

test_ops_qa_sched::test_scheduled_report_run failed once in a targeted run, right after
test_ops_qa_scale::test_200_concurrent_operations_of_20_users: the operations loop sends the
per-user `operations.summary` frames throttled (one per `frame_interval_s` per user), and the
20 users' last summaries were still waiting when `clean` ran. `rt.drain()` does not cover
them, the TRUNCATE ... RESTART IDENTITY makes user ids start again at 1, and the loop sent
them (blocked meanwhile by the TRUNCATE, 20 queries in a row) after the next test had attached
its hub listener: `assert frames and all(m.get("user_id") == me for m in frames)` saw
`operations.summary` frames of users 2..21.

`clean` now calls `OperationsService.idle()` after `rt.drain()`: what is waiting goes out
before the reset, and `idle` waits for a loop pass that is already sending.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

import httpx
import pytest

from netmon.runtime import Runtime
from tests.conftest import requires_db, reset_between_tests
from tests.test_ops_qa_permissions import _user

pytestmark = requires_db


def foreign(q: asyncio.Queue[dict[str, Any]], uid: int) -> list[dict[str, Any]]:
    return [
        m
        for m in list(q._queue)  # noqa: SLF001
        if m["type"].startswith("operation") and m.get("user_id") == uid
    ]


async def test_a_waiting_summary_of_an_earlier_test_does_not_reach_the_next_one(
    rt: Runtime, app: Any, admin: httpx.AsyncClient
) -> None:
    ops = rt.operations
    other = await _user(admin, "late2", "admin")
    saved = ops.frame_interval_s
    # the interval is long enough for the reset below to end first: the order of the failure
    # (summary sent after the next test's listener is attached) is forced, not timed
    ops.frame_interval_s = 2.0
    q: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    try:
        # "the earlier test": its user's last finish, the summary waits for its interval
        ops._last_summary[other] = time.monotonic()  # noqa: SLF001
        ops._schedule_summary(other)  # noqa: SLF001
        due = time.monotonic() + ops.frame_interval_s
        await reset_between_tests(rt, app)  # what `clean` runs before the next test
        assert time.monotonic() < due, "the reset outlasted the interval: nothing was forced"
        # "the next test" listens to the frames
        rt.hub.listeners.append(q)
        # until past the summary's due time (or its frame arrived)
        while time.monotonic() < due + 0.5 and not foreign(q, other):  # noqa: ASYNC110
            await asyncio.sleep(0.05)
    finally:
        ops.frame_interval_s = saved
        if q in rt.hub.listeners:
            rt.hub.listeners.remove(q)
    assert foreign(q, other) == []


async def test_idle_waits_for_a_loop_pass_that_is_sending(
    rt: Runtime, admin: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    ops = rt.operations
    other = await _user(admin, "late3", "admin")
    entered, gate = asyncio.Event(), asyncio.Event()
    orig = ops.summary

    async def slow(uid: int, session: Any = None) -> dict[str, int]:
        if uid == other:  # the loop's summary query, blocked (e.g. by a TRUNCATE)
            entered.set()
            await gate.wait()
        return await orig(uid, session)

    monkeypatch.setattr(ops, "summary", slow)
    q: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    rt.hub.listeners.append(q)
    try:
        ops._last_summary.pop(other, None)  # noqa: SLF001 - due at once: the loop takes it
        ops._schedule_summary(other)  # noqa: SLF001
        await asyncio.wait_for(entered.wait(), 10)
        idle = asyncio.create_task(ops.idle())
        await asyncio.sleep(0.1)
        assert not idle.done()  # the pass is still sending
        gate.set()
        await asyncio.wait_for(idle, 10)
        # sent before idle returned, never after it
        assert [m["type"] for m in foreign(q, other)] == ["operations.summary"]
    finally:
        gate.set()
        rt.hub.listeners.remove(q)
