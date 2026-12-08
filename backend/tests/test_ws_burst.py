"""Finding (infra load harness Run 2, docs/dev/infra-load-results.md): a burst of
status-changing `sensor.update` frames broadcast in one event-loop tick closes every WebSocket.

This test PINS TODAY'S BEHAVIOUR of the shared hub (`netmon/realtime/hub.py`, network-line
code): each socket has a queue of `QUEUE_MAX_FRAMES` frames (`_Client.queue`, a constant, not
a setting; 1 000 up to 1.8.0, 10 000 since 1.8.1) and the hub closes a socket with code 1008
("Dropping slow WebSocket client") on the first frame that does not fit. A frame broadcast
synchronously cannot be drained in between, so one frame over the bound in one tick drops every
socket — filtered ones too, because status changes pass
every filter (dash-D1). Producers that broadcast many status changes in one tick exist on the
network line too (the dependency cascade in `services/dependencies.py` broadcasts every
converted child sensor in one loop after its commit), so this is not infra-only. When the
proposed change (coalescing + a resync frame instead of closing) is decided, this test flips.

[1.8.1 merge] The bound is read from the hub (`QUEUE_MAX_FRAMES`), never copied: this file pinned
1 000, and 1.8.1 raised the hub's bound to 10 000 (tests/test_ws_queue_bound.py), so a burst of
1 001 frames fit and no socket was dropped (`hub.count` 3 / 1 instead of 0), in every run.
"""

from __future__ import annotations

import asyncio
from typing import Any

from netmon.realtime.hub import QUEUE_MAX_FRAMES, Hub

QUEUE = QUEUE_MAX_FRAMES  # _Client.queue maxsize


class FakeWs:
    def __init__(self, delay: float = 0.0) -> None:
        self.sent = 0
        self.closed: int | None = None
        self.delay = delay

    async def send_text(self, msg: str) -> None:
        if self.delay:
            await asyncio.sleep(self.delay)
        self.sent += 1

    async def close(self, code: int = 1000) -> None:
        self.closed = code


def _frame(i: int) -> dict[str, Any]:
    return {"id": i, "device_id": i, "status": "down", "status_changed": True, "channels": []}


async def _sockets(hub: Hub, m: int, delay: float = 0.0) -> list[tuple[FakeWs, Any]]:
    out = []
    for i in range(m):
        ws = FakeWs(delay)
        c = hub.register(ws)  # type: ignore[arg-type]
        if i == 0:  # a filtered dashboard socket (20 sensors), as the harness uses
            c.apply_subscription(
                "subscribe", ["filtered", "sensors:" + ",".join(map(str, range(20)))], 5000
            )
        out.append((ws, c))
    await asyncio.sleep(0)
    return out


async def _close_all(hub: Hub, socks: list[tuple[FakeWs, Any]]) -> None:
    for _, c in socks:
        await hub.unregister(c)


async def test_one_tick_burst_above_the_queue_drops_every_socket() -> None:
    hub = Hub()
    socks = await _sockets(hub, 3)
    for i in range(QUEUE + 1):  # one tick: nothing can be sent in between
        hub.broadcast("sensor.update", _frame(i))
    await asyncio.sleep(0.05)
    assert hub.count == 0  # every socket dropped, the filtered one too
    assert all(ws.closed == 1008 for ws, _ in socks)
    await _close_all(hub, socks)


async def test_one_tick_burst_that_fits_keeps_the_sockets() -> None:
    hub = Hub()
    socks = await _sockets(hub, 3)
    for i in range(QUEUE):
        hub.broadcast("sensor.update", _frame(i))
    await asyncio.sleep(0.05)
    assert hub.count == 3 and all(ws.closed is None for ws, _ in socks)
    assert all(ws.sent == QUEUE for ws, _ in socks)
    await _close_all(hub, socks)


async def test_the_same_frames_spread_over_ticks_are_delivered() -> None:
    """5 000 status changes produced as the poller does (one per check task, the loop runs in
    between) reach a fast client: the limit bites only on synchronous bursts or slow clients."""
    hub = Hub()
    socks = await _sockets(hub, 3)
    for i in range(5 * QUEUE):
        hub.broadcast("sensor.update", _frame(i))
        if i % 100 == 99:
            await asyncio.sleep(0)
    await asyncio.sleep(0.05)
    assert hub.count == 3 and all(ws.sent == 5 * QUEUE for ws, _ in socks)
    await _close_all(hub, socks)


async def test_a_slow_client_is_dropped_by_a_sustained_rate() -> None:
    """A client slower than the frame rate is dropped once QUEUE frames are waiting, even when
    the producer yields between frames (the policy is per socket, whatever the cause)."""
    hub = Hub()
    socks = await _sockets(hub, 1, delay=0.01)  # ~100 frames / s
    for i in range(2 * QUEUE):
        hub.broadcast("sensor.update", _frame(i))
        await asyncio.sleep(0)
    await asyncio.sleep(0.05)
    assert hub.count == 0 and socks[0][0].closed == 1008
    await _close_all(hub, socks)
