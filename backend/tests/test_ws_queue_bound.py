"""The default per-socket bound of the WebSocket hub after an upgrade from 1.8.1.

1.8.1 raised the fixed queue of a socket from 1 000 to 10 000 frames as a stop-gap. The outbox is
now a setting (`ws_queue_max_frames`); its default must not be lower than what 1.8.1 gave, and a
socket over the bound is told to resync instead of being closed.
"""

from __future__ import annotations

import asyncio
from typing import Any

from netmon.realtime import hub as hub_mod
from netmon.realtime.hub import Hub
from netmon.services.settings import DEFAULTS

BOUND_1_8_1 = 10_000


class FakeSocket:
    def __init__(self) -> None:
        self.sent: list[str] = []
        self.closed: int | None = None

    async def send_text(self, msg: str) -> None:
        self.sent.append(msg)

    async def close(self, code: int = 1000, reason: str | None = None) -> None:
        self.closed = code


async def _burst(frames: int) -> tuple[Hub, FakeSocket, Any]:
    hub = Hub()
    ws = FakeSocket()
    client = hub.register(ws)  # type: ignore[arg-type]
    for i in range(frames):  # one tick: nothing can drain in between
        hub.broadcast("event.created", {"id": i})
    for _ in range(50):
        await asyncio.sleep(0)
        if client.waiting == 0 or ws.closed is not None:
            break
    return hub, ws, client


async def test_default_bound_is_not_below_1_8_1() -> None:
    assert hub_mod.QUEUE_MAX_DEFAULT >= BOUND_1_8_1
    assert DEFAULTS["ws_queue_max_frames"] == hub_mod.QUEUE_MAX_DEFAULT
    assert Hub().queue_max == hub_mod.QUEUE_MAX_DEFAULT


async def test_burst_of_a_large_cascade_keeps_the_socket() -> None:
    # 2 500 dependent sensors, two frames each: closed every screen up to 1.8.0 (bound 1 000)
    hub, ws, client = await _burst(5_000)
    assert ws.closed is None
    assert hub.count == 1
    assert len(ws.sent) == 5_000
    await hub.unregister(client)


async def test_burst_at_the_bound_is_delivered_and_one_more_resyncs() -> None:
    hub, ws, client = await _burst(BOUND_1_8_1)
    assert ws.closed is None and hub.count == 1
    assert len(ws.sent) == BOUND_1_8_1 and client.resyncs == 0
    await hub.unregister(client)
    hub, ws, client = await _burst(BOUND_1_8_1 + 1)
    assert ws.closed is None and hub.count == 1  # 1.8.1 closed the socket here (1008)
    assert client.resyncs == 1
    assert any('"resync"' in m for m in ws.sent)
    await hub.unregister(client)
