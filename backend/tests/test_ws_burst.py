"""[ws-burst] A burst of status changes must not disconnect the open screens.

End to end over a real uvicorn server and real `/ws` sockets: a core device with dependent
devices goes down through the poller's result processor (`persist`), the dependency cascade turns
the already-failing children `unreachable` and broadcasts one `sensor.update` plus one
`event.created` per child sensor in one event-loop tick."""

from __future__ import annotations

import asyncio
import json
import socket
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
import uvicorn
import websockets
from sqlalchemy import func, select

from netmon.models import Sensor
from netmon.poller.processor import persist
from netmon.poller.types import CheckResult
from netmon.services.serialize import now_utc
from tests.conftest import make_device, make_sensor, requires_db

pytestmark = requires_db

COOKIE = "netmon_session"
DOWN = CheckResult(False, "Request timed out")


@pytest.fixture
async def server(app: Any) -> AsyncIterator[int]:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    from netmon.cli import H11_MAX_HEADER_BYTES

    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        log_level="warning",
        lifespan="off",
        http="h11",
        h11_max_incomplete_event_size=H11_MAX_HEADER_BYTES,
    )
    srv = uvicorn.Server(config)
    task = asyncio.create_task(srv.serve())
    for _ in range(100):
        if srv.started:
            break
        await asyncio.sleep(0.05)
    yield port
    srv.should_exit = True
    await task


class Screen:
    """One open browser screen: a real `/ws` socket and the client-side model of the sensor
    statuses it shows (patched by `sensor.update`, replaced by a refetch on `resync`)."""

    def __init__(self, ws: Any, http: httpx.AsyncClient) -> None:
        self.ws = ws
        self.http = http
        self.frames: list[dict[str, Any]] = []
        self.status: dict[int, str] = {}
        self.code: int | None = None
        self.refetches = 0
        self.task = asyncio.create_task(self._read())

    async def _read(self) -> None:
        try:
            async for raw in self.ws:
                msg = json.loads(raw)
                self.frames.append(msg)
                if msg["type"] == "sensor.update":
                    self.status[msg["data"]["id"]] = msg["data"]["status"]
                elif msg["type"] == "resync":
                    await self.refetch()
        except websockets.ConnectionClosed:
            pass
        self.code = self.ws.close_code

    async def refetch(self) -> None:
        self.refetches += 1
        page = 1
        while True:
            r = await self.http.get("/api/sensors", params={"page": page, "page_size": 1000})
            body = r.json()
            for s in body["items"]:
                self.status[s["id"]] = s["status"]
            if page * 1000 >= body["total"]:
                return
            page += 1

    def types(self) -> list[str]:
        return [f["type"] for f in self.frames]

    async def close(self) -> None:
        await self.ws.close()
        await asyncio.wait_for(self.task, 5)


async def open_screen(port: int, http: httpx.AsyncClient) -> Screen:
    cookie = http.cookies.get(COOKIE)
    ws = await websockets.connect(
        f"ws://127.0.0.1:{port}/ws",
        additional_headers={"Cookie": f"{COOKIE}={cookie}"},
        max_queue=None,
    )
    screen = Screen(ws, http)
    for _ in range(100):
        if screen.frames:
            break
        await asyncio.sleep(0.02)
    assert screen.types()[:1] == ["hello"]
    return screen


async def build_core(
    admin: httpx.AsyncClient, rt: Any, devices: int, per_device: int
) -> tuple[int, list[int]]:
    """A core device with a ping sensor and `devices` dependent devices with `per_device`
    sensors each, all failing (`down`) — the moment before the core's own check fails."""
    core = await make_device(admin, name="core", host="10.0.0.1")
    ping = await make_sensor(admin, core["id"], "ping", name="Ping")
    dep = {"mode": "device", "device_id": core["id"], "sensor_id": None}
    child_ids = []
    for i in range(devices):
        d = await make_device(
            admin, name=f"edge-{i:03d}", host=f"10.0.{1 + i // 250}.{1 + i % 250}", dependency=dep
        )
        child_ids.append(d["id"])
    now = now_utc()
    async with rt.sessionmaker() as session:
        for did in child_ids:
            for p in range(per_device):
                session.add(
                    Sensor(
                        device_id=did,
                        name=f"Port {p + 1}",
                        type="ping",
                        config={},
                        status="down",
                        status_message="Request timed out",
                        last_check_at=now,
                        last_status_change_at=now,
                    )
                )
        await session.commit()
    rt.cascade.invalidate()
    await rt.publish_rollup_changes()  # the rollup snapshot includes the new rows
    return int(ping["id"]), child_ids


async def child_sensor_ids(rt: Any, child_ids: list[int]) -> list[int]:
    async with rt.sessionmaker() as session:
        rows = await session.execute(select(Sensor.id).where(Sensor.device_id.in_(child_ids)))
        return sorted(rows.scalars())


async def count_status(rt: Any, child_ids: list[int], status: str) -> int:
    async with rt.sessionmaker() as session:
        return int(
            (
                await session.execute(
                    select(func.count())
                    .select_from(Sensor)
                    .where(Sensor.device_id.in_(child_ids), Sensor.status == status)
                )
            ).scalar_one()
        )


async def settle(rt: Any, screens: list[Screen], quiet_s: float = 0.6) -> None:
    """Wait until background work is done and no frame arrived for `quiet_s`."""
    await rt.drain()
    last = -1
    for _ in range(200):
        n = sum(len(s.frames) for s in screens)
        if n == last:
            return
        last = n
        await asyncio.sleep(quiet_s)
        await rt.drain()


@pytest.mark.parametrize("devices,per_device", [(10, 50), (3, 167), (20, 50), (40, 26)])
async def test_core_down_cascade_keeps_screens_open(
    rt: Any,
    admin: httpx.AsyncClient,
    viewer: httpx.AsyncClient,
    server: int,
    devices: int,
    per_device: int,
) -> None:
    """Reproduction: 10 × 50 = 500 child sensors (1 000 frames in one tick), 20 × 50 = 1 000
    and 40 × 26 = 1 040 (> 1 000 frames). Every screen stays open and ends with the true
    status of every child sensor."""
    ping_id, child_ids = await build_core(admin, rt, devices, per_device)
    sensors = await child_sensor_ids(rt, child_ids)
    screens = [await open_screen(server, admin), await open_screen(server, viewer)]
    for s in screens:
        await s.refetch()  # what the page shows when it opens
        s.frames.clear()

    await persist(rt, ping_id, DOWN, 1.0, now_utc())
    await settle(rt, screens)

    assert await count_status(rt, child_ids, "unreachable") == len(sensors)
    for s in screens:
        sent = s.types().count("sensor.update") + s.types().count("event.created")
        assert s.code is None, (
            f"socket closed with {s.code} after {len(s.frames)} frames "
            f"({sent} sensor.update/event.created) for {len(sensors)} child sensors"
        )
        assert all(s.status[i] == "unreachable" for i in sensors)
    for s in screens:
        await s.close()
