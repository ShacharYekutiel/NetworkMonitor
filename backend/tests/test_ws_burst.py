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
    """Reproduction: 10 × 50 = 500 child sensors (1 000 frames in one tick: the most the old
    hub survived), 3 × 167 = 501 (1 002 frames: every socket was closed with 1008), 20 × 50 and
    40 × 26. Every screen stays open and ends with the true status of every child sensor
    (above the bound through the `resync` refetch)."""
    # the bound of the reproduction (the default is 10 000 since 1.8.1): the larger sizes
    # go through the `resync` refetch
    r = await admin.put("/api/settings", json={"ws_queue_max_frames": 1000})
    assert r.status_code == 200, r.text
    ping_id, child_ids = await build_core(admin, rt, devices, per_device)
    sensors = await child_sensor_ids(rt, child_ids)
    screens = [await open_screen(server, admin), await open_screen(server, viewer)]
    for s in screens:
        await s.refetch()  # what the page shows when it opens
        s.frames.clear()
        s.refetches = 0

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
        if len(sensors) * 2 > rt.hub.queue_max:
            assert s.types().count("resync") >= 1 and s.refetches >= 1
        else:
            assert "resync" not in s.types() and s.refetches == 0
            child = [f for f in s.frames if f["type"] == "sensor.update"]
            assert sorted(f["data"]["id"] for f in child if f["data"]["id"] in set(sensors)) == (
                sensors
            )
    for s in screens:
        await s.close()


async def test_settings_key(rt: Any, admin: httpx.AsyncClient) -> None:
    r = await admin.get("/api/settings")
    assert r.json()["ws_queue_max_frames"] == 10_000
    assert r.json()["ws_send_timeout_s"] == 30
    for bad in (
        {"ws_queue_max_frames": 99},
        {"ws_queue_max_frames": 100_001},
        {"ws_send_timeout_s": 4},
        {"ws_send_timeout_s": 601},
    ):
        r = await admin.put("/api/settings", json=bad)
        assert r.status_code == 422, bad
    try:
        r = await admin.put(
            "/api/settings", json={"ws_queue_max_frames": 2500, "ws_send_timeout_s": 60}
        )
        assert r.status_code == 200, r.text
        assert r.json()["ws_queue_max_frames"] == 2500
        assert rt.hub.queue_max == 2500 and rt.hub.send_timeout_s == 60
    finally:
        rt.hub.configure({})


async def test_viewer_put_settings_forbidden(viewer: httpx.AsyncClient) -> None:
    r = await viewer.put("/api/settings", json={"ws_queue_max_frames": 2000})
    assert r.status_code == 403


@pytest.mark.parametrize("n", [1000, 5000, 10_000, 10_001])
async def test_frames_in_one_tick_over_real_sockets(
    rt: Any, admin: httpx.AsyncClient, viewer: httpx.AsyncClient, server: int, n: int
) -> None:
    """`n` event frames plus state frames of `n` sensors in one tick: the sockets stay open,
    events arrive in order, and whatever is missing is covered by a `resync`."""
    screens = [await open_screen(server, admin), await open_screen(server, viewer)]
    for s in screens:
        s.frames.clear()
    for i in range(n):
        rt.hub.broadcast("event.created", {"id": i, "kind": "system", "message": str(i)})
    await settle(rt, screens, 0.3)
    for s in screens:
        assert s.code is None
        ids = [f["data"]["id"] for f in s.frames if f["type"] == "event.created"]
        assert ids == sorted(ids) and ids[-1] == n - 1
        if n <= rt.hub.queue_max:
            assert ids == list(range(n)) and "resync" not in s.types()
        else:
            assert s.types().count("resync") >= 1
        s.frames.clear()
    # state frames of a few entities never overflow, however many
    for i in range(n * 3):
        rt.hub.broadcast(
            "sensor.update",
            {"id": i % 7, "device_id": 1, "status": "up", "status_changed": False, "channels": []},
        )
    await settle(rt, screens, 0.3)
    for s in screens:
        assert s.code is None and "resync" not in s.types()
        assert s.types().count("sensor.update") <= 7 * 3
        await s.close()


async def test_admin_only_frames_never_reach_a_viewer(
    rt: Any, admin: httpx.AsyncClient, viewer: httpx.AsyncClient, server: int
) -> None:
    r = await admin.put("/api/settings", json={"ws_queue_max_frames": 1000})  # 3 000 overflow it
    assert r.status_code == 200, r.text
    a, v = await open_screen(server, admin), await open_screen(server, viewer)
    for s in (a, v):
        s.frames.clear()
    for i in range(3000):
        rt.hub.broadcast("discovery.result", {"scan_id": 1, "result": {"id": i}}, admin_only=True)
    rt.hub.broadcast("event.created", {"id": 1, "kind": "system", "message": "x"})
    await settle(rt, [a, v], 0.3)
    assert a.code is None and v.code is None
    assert "resync" in a.types()
    assert v.types() == ["event.created"]  # no admin frame, no resync caused by them
    await a.close()
    await v.close()


async def test_kiosk_socket_survives_a_burst(
    rt: Any, admin: httpx.AsyncClient, server: int, feats: Any, app: Any
) -> None:
    """Kiosk sockets (`/ws/kiosk`) are fed by the hub's listener queue, not by an outbox; a
    burst still ends in one debounced `kiosk.refresh` and the socket stays open."""
    feats(noc=True)
    if getattr(app.state, "kiosk_limiter", None) is not None:
        app.state.kiosk_limiter.clear()
    await rt.kiosk.feature_changed("noc", True)
    rt.kiosk.debounce_s = 0.1
    try:
        r = await admin.post(
            "/api/kiosk-screens",
            json={"name": "Wall", "allowed_sources": ["127.0.0.0/8"], "widgets": ["summary"]},
        )
        assert r.status_code == 201, r.text
        token = r.json()["token"]
        async with websockets.connect(f"ws://127.0.0.1:{server}/ws/kiosk") as ws:
            await ws.send(json.dumps({"type": "kiosk_auth", "token": token}))
            assert json.loads(await asyncio.wait_for(ws.recv(), 5)) == {"type": "kiosk.ready"}
            for i in range(5000):
                rt.hub.broadcast("device.status", {"id": i, "status": "down", "status_counts": {}})
            assert json.loads(await asyncio.wait_for(ws.recv(), 5)) == {"type": "kiosk.refresh"}
            await ws.ping()
    finally:
        rt.kiosk.debounce_s = 5.0
        await rt.kiosk.feature_changed("noc", False)
