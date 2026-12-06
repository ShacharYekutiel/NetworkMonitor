"""[1.8.1] The per-socket queue bound of the WebSocket hub: a burst within one event-loop tick."""

from __future__ import annotations

import asyncio
from typing import Any

from netmon.realtime import hub as hub_mod
from netmon.realtime.hub import Hub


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
        hub.broadcast("sensor.update", {"id": i})
    for _ in range(50):
        await asyncio.sleep(0)
        if len(ws.sent) == frames or ws.closed is not None:
            break
    return hub, ws, client


async def test_bound_is_ten_thousand() -> None:
    assert hub_mod.QUEUE_MAX_FRAMES == 10_000


async def test_burst_of_a_large_cascade_keeps_the_socket() -> None:
    # 2 500 dependent sensors, two frames each: closed every screen up to 1.8.0 (bound 1 000)
    hub, ws, client = await _burst(5_000)
    assert ws.closed is None
    assert hub.count == 1
    assert len(ws.sent) == 5_000
    await hub.unregister(client)


async def test_burst_at_the_bound_keeps_and_one_more_closes() -> None:
    hub, ws, client = await _burst(hub_mod.QUEUE_MAX_FRAMES)
    assert ws.closed is None and hub.count == 1
    await hub.unregister(client)
    hub, ws, client = await _burst(hub_mod.QUEUE_MAX_FRAMES + 1)
    assert hub.count == 0  # full queue: the socket is dropped, as before
    for _ in range(20):
        await asyncio.sleep(0)
    assert ws.closed == 1008
