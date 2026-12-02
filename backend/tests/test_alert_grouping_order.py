"""[grouping] Send order of notifications due at the same instant (release 1.8.0).

Messages of one engine pass to the same channel go out one after the other in a defined order
(docs/data-model.md "[grouping] Send order"): the claimed rows in claim order, then the rows
released by an incident decision (incident id, then the claim order), then the incident messages
(incident id, planning order). Different channels are sent concurrently; their relative order
is not defined."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
from sqlalchemy import text

from netmon.clock import FakeClock
from netmon.runtime import Runtime
from tests.conftest import requires_db
from tests.grouping_helpers import DOWN, Box, all_up, channel, feed, lab, rule, tick

pytestmark = requires_db


async def _released_pair(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, names: tuple[str, ...]
) -> dict[str, int]:
    mail = await channel(admin, "mail")
    _, ids = await lab(admin)
    await rule(admin, [mail])
    await all_up(rt, clock, ids)
    for n in names:  # fewer than N: released individually at decide_at, same instant
        await feed(rt, clock, ids[n], DOWN)
    return ids


async def test_released_rows_in_claim_order_whatever_the_physical_row_order(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    ids = await _released_pair(rt, admin, clock, ("Ping", "Port1"))
    async with rt.sessionmaker() as session:  # a new row version: Ping now after Port1
        await session.execute(
            text("UPDATE alert_state SET updated_at = now() WHERE sensor_id = :s"),
            {"s": ids["Ping"]},
        )
        await session.commit()
    await tick(rt, clock, 30)
    assert box.log() == [("mail", "problem", ids["Ping"]), ("mail", "problem", ids["Port1"])]


async def test_one_channel_gets_a_pass_in_order_even_with_slow_sends(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    ids = await _released_pair(rt, admin, clock, ("Ping", "Port1"))
    order: list[int] = []
    calls = {"n": 0}

    async def slow_first(channel: Any, payload: Any, smtp: Any, lang: str) -> None:
        calls["n"] += 1
        for _ in range(20 if calls["n"] == 1 else 0):  # the first send takes longer
            await asyncio.sleep(0)
        order.append(payload["sensor"]["id"])

    rt.alerts.sender = slow_first
    await tick(rt, clock, 30)
    assert order == [ids["Ping"], ids["Port1"]]
