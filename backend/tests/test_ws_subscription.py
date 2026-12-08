"""[dash-D1] D1-B6: WebSocket subscription filter (api.md § [dash-D1] WebSocket).

Unit tests drive `Hub` / `_Client` with an in-memory socket; the last tests go through a real
uvicorn server and the `/ws` endpoint."""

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

from netmon.realtime.hub import (
    WS_SUBSCRIPTION_MAX_IDS_DEFAULT,
    Hub,
    _Client,
    parse_id_topic,
)
from tests.conftest import ADMIN, make_device, make_sensor, requires_db


class _WS:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    async def send_text(self, m: str) -> None:
        self.sent.append(json.loads(m))

    async def close(self, code: int = 1000) -> None:
        pass


async def _drain() -> None:
    for _ in range(5):
        await asyncio.sleep(0)


def _upd(id_: int, device_id: int, **kw: Any) -> dict[str, Any]:
    return {
        "id": id_,
        "device_id": device_id,
        "status": "up",
        "status_message": "",
        "last_check_at": "2026-12-02T00:00:00Z",
        "status_changed": False,
        "channels": [],
        **kw,
    }


# A representative frame of every type the product sends with `Hub.broadcast` today.
OTHER_FRAMES: list[tuple[str, dict[str, Any]]] = [
    ("event.created", {"id": 1, "sensor_id": 99, "kind": "status"}),
    ("device.status", {"id": 99, "status": "down", "status_counts": {}}),
    ("group.status", {"id": 1, "status": "down", "status_counts": {}}),
    ("config.changed", {"entity": "sensor", "id": 99, "action": "updated"}),
    ("features.changed", {"features": {}}),
    ("sensor.pending", {"id": 99}),
    ("device_incident.updated", {"id": 3}),
]


async def _setup(n: int = 1) -> tuple[Hub, list[tuple[_Client, _WS]]]:
    hub = Hub()
    out = []
    for i in range(n):
        ws = _WS()
        out.append((hub.register(ws, user_id=i + 1), ws))  # type: ignore[arg-type]
    return hub, out


async def _close(hub: Hub, clients: list[tuple[_Client, _WS]]) -> None:
    for c, _ in clients:
        await hub.unregister(c)


def _types(ws: _WS) -> list[str]:
    return [m["type"] for m in ws.sent]


# ------------------------------------------------------------------ topic parsing
@pytest.mark.parametrize(
    ("topic", "expected"),
    [
        ("sensors:1", ("sensors", {1})),
        ("devices:3,4,4", ("devices", {3, 4})),
        ("bindings:7", ("bindings", {7})),
        ("sensors:" + ",".join(str(i) for i in range(1, 1001)), ("sensors", set(range(1, 1001)))),
    ],
)
def test_parse_id_topic_valid(topic: str, expected: tuple[str, set[int]]) -> None:
    assert parse_id_topic(topic) == expected


@pytest.mark.parametrize(
    "topic",
    [
        "sensors:",
        "sensors",
        "sensors:1,",
        "sensors:,1",
        "sensors:-1",
        "sensors:1.5",
        "sensors:a",
        "sensors: 1",
        "sensor:1",
        "Sensors:1",
        "groups:1",
        "sensors:1;devices:2",
        "sensors:0x10",
        "sensors:" + "9" * 19,
        "sensors:" + ",".join(str(i) for i in range(1, 1002)),  # > 1000 ids per topic string
        7,
        None,
        ["sensors:1"],
        {"sensors": 1},
    ],
)
def test_parse_id_topic_malformed(topic: Any) -> None:
    assert parse_id_topic(topic) is None


# ------------------------------------------------------------------ backward compatibility
async def test_unfiltered_socket_receives_every_frame() -> None:
    hub, clients = await _setup()
    ((c, ws),) = clients
    try:
        hub.broadcast("sensor.update", _upd(1, 1))
        for t, d in OTHER_FRAMES:
            hub.broadcast(t, d)
        await _drain()
        assert _types(ws) == ["sensor.update"] + [t for t, _ in OTHER_FRAMES]
    finally:
        await _close(hub, clients)


async def test_ids_without_filtered_change_nothing() -> None:
    """Id topics alone (no `filtered`) do not filter: the socket still gets every frame."""
    hub, clients = await _setup()
    ((c, ws),) = clients
    try:
        reply = c.apply_subscription("subscribe", ["sensors:1", "devices:2"], 5000)
        assert reply == {
            "topics": [],
            "filtered": False,
            "sensor_ids": 1,
            "device_ids": 1,
            "binding_ids": 0,
            "overflow": False,
        }
        hub.broadcast("sensor.update", _upd(50, 60))
        await _drain()
        assert _types(ws) == ["sensor.update"]
    finally:
        await _close(hub, clients)


async def test_syslog_trap_subscribe_does_not_filter() -> None:
    hub, clients = await _setup()
    ((c, ws),) = clients
    try:
        reply = c.apply_subscription("subscribe", ["syslog", "trap", "nonsense"], 5000)
        assert reply["topics"] == ["syslog", "trap"] and reply["filtered"] is False
        # 2b-3 reply keys are unchanged; only additive keys
        assert set(reply) == {
            "topics",
            "filtered",
            "sensor_ids",
            "device_ids",
            "binding_ids",
            "overflow",
        }
        hub.broadcast("sensor.update", _upd(1, 1))
        assert hub.broadcast_topic("syslog", "syslog.batch", {"items": [], "skipped": 0}) == 1
        assert hub.broadcast_topic("trap", "trap.batch", {"items": [], "skipped": 0}) == 1
        await _drain()
        assert _types(ws) == ["sensor.update", "syslog.batch", "trap.batch"]
        reply = c.apply_subscription("unsubscribe", ["trap"], 5000)
        assert reply["topics"] == ["syslog"]
    finally:
        await _close(hub, clients)


async def test_filtered_is_not_a_broadcast_topic() -> None:
    """`filtered` is a socket mode, never a `broadcast_topic` audience."""
    hub, clients = await _setup()
    ((c, _),) = clients
    try:
        c.apply_subscription("subscribe", ["filtered"], 5000)
        assert not hub.has_subscribers("filtered")
        assert c.topics == set()
    finally:
        await _close(hub, clients)


# ------------------------------------------------------------------ the filtering rule
async def test_filtered_socket_value_frames() -> None:
    hub, clients = await _setup(2)
    (fc, fws), (uc, uws) = clients
    try:
        reply = fc.apply_subscription("subscribe", ["filtered", "sensors:10,11", "devices:5"], 5000)
        assert reply["filtered"] is True and reply["topics"] == ["filtered"]
        assert (reply["sensor_ids"], reply["device_ids"]) == (2, 1)
        frames = [
            _upd(10, 1),  # subscribed sensor
            _upd(12, 5),  # sensor of a subscribed device
            _upd(13, 6),  # neither -> dropped
            _upd(14, 6, status_changed=True),  # status change -> always
            # [IT-X5] the `acknowledged` key (on every poller frame) is no delivery signal
            _upd(15, 6, acknowledged=True),  # dropped
            _upd(16, 6, acknowledged=False),  # dropped
            _upd(17, 6, status_changed="yes"),  # not `true` -> dropped
        ]
        for d in frames:
            hub.broadcast("sensor.update", d)
        for t, d in OTHER_FRAMES:
            hub.broadcast(t, d)
        await _drain()
        got = [m["data"]["id"] for m in fws.sent if m["type"] == "sensor.update"]
        assert got == [10, 12, 14]
        # every other message type is unfiltered
        assert [m["type"] for m in fws.sent if m["type"] != "sensor.update"] == [
            t for t, _ in OTHER_FRAMES
        ]
        # the unfiltered socket next to it still receives everything
        assert len([m for m in uws.sent if m["type"] == "sensor.update"]) == len(frames)
    finally:
        await _close(hub, clients)


async def test_admin_only_still_applies_to_filtered_socket() -> None:
    hub = Hub()
    ws_admin, ws_viewer = _WS(), _WS()
    a = hub.register(ws_admin, user_id=1, is_admin=True)  # type: ignore[arg-type]
    v = hub.register(ws_viewer, user_id=2)  # type: ignore[arg-type]
    try:
        for c in (a, v):
            c.apply_subscription("subscribe", ["filtered"], 5000)
        hub.broadcast("discovery.progress", {"id": 1}, admin_only=True)
        await _drain()
        assert _types(ws_admin) == ["discovery.progress"] and _types(ws_viewer) == []
    finally:
        await hub.unregister(a)
        await hub.unregister(v)


async def test_unsubscribe_ids_and_filtered() -> None:
    hub, clients = await _setup()
    ((c, ws),) = clients
    try:
        c.apply_subscription(
            "subscribe", ["filtered", "sensors:1,2", "devices:3", "bindings:4"], 50
        )
        reply = c.apply_subscription("unsubscribe", ["sensors:2", "sensors:99"], 50)
        assert (reply["sensor_ids"], reply["filtered"]) == (1, True)
        hub.broadcast("sensor.update", _upd(2, 9))
        hub.broadcast("sensor.update", _upd(1, 9))
        await _drain()
        assert [m["data"]["id"] for m in ws.sent] == [1]
        # unsubscribing `filtered` turns filtering off and clears every id set
        reply = c.apply_subscription("unsubscribe", ["filtered"], 50)
        assert reply == {
            "topics": [],
            "filtered": False,
            "sensor_ids": 0,
            "device_ids": 0,
            "binding_ids": 0,
            "overflow": False,
        }
        hub.broadcast("sensor.update", _upd(2, 9))
        await _drain()
        assert [m["data"]["id"] for m in ws.sent] == [1, 2]
    finally:
        await _close(hub, clients)


async def test_malformed_topics_ignored() -> None:
    hub, clients = await _setup()
    ((c, _),) = clients
    try:
        reply = c.apply_subscription(
            "subscribe", ["sensors:x", "devices:", 5, None, {"a": 1}, "filtered", "sensors:3"], 50
        )
        assert reply["filtered"] is True and reply["sensor_ids"] == 1
        assert c.sensor_ids == {3} and c.device_ids == set()
        # a non-list `topics` changes nothing
        assert c.apply_subscription("subscribe", "sensors:4", 50)["sensor_ids"] == 1
        assert c.apply_subscription("subscribe", None, 50)["sensor_ids"] == 1
    finally:
        await _close(hub, clients)


# ------------------------------------------------------------------ overflow
async def test_overflow_turns_filtering_off() -> None:
    hub, clients = await _setup()
    ((c, ws),) = clients
    try:
        c.apply_subscription("subscribe", ["filtered", "sensors:1,2,3", "devices:4"], 6)
        # 4 ids held; this message brings 4 new ones (sensors 5, 6, bindings 7, 8) -> 8 > 6
        reply = c.apply_subscription("subscribe", ["sensors:3,5,6", "bindings:7,8", "syslog"], 6)
        assert reply["overflow"] is True and reply["filtered"] is False
        assert (reply["sensor_ids"], reply["device_ids"], reply["binding_ids"]) == (3, 1, 0)
        assert reply["topics"] == ["syslog"]  # the plain live view of the message still applies
        hub.broadcast("sensor.update", _upd(99, 99))
        await _drain()
        assert [m["data"]["id"] for m in ws.sent] == [99]  # fail-open: every frame again
        # the next reply reports no overflow; re-subscribing `filtered` filters again
        reply = c.apply_subscription("subscribe", ["filtered"], 6)
        assert reply["overflow"] is False and reply["filtered"] is True
    finally:
        await _close(hub, clients)


async def test_overflow_in_the_same_message_as_filtered() -> None:
    hub, clients = await _setup()
    ((c, _),) = clients
    try:
        reply = c.apply_subscription(
            "subscribe", ["filtered", "sensors:" + ",".join(str(i) for i in range(1, 101))], 99
        )
        assert reply["overflow"] is True and reply["filtered"] is False
        assert reply["sensor_ids"] == 0 and reply["topics"] == []
    finally:
        await _close(hub, clients)


async def test_limit_counts_distinct_ids_of_all_families() -> None:
    hub, clients = await _setup()
    ((c, _),) = clients
    try:
        reply = c.apply_subscription(
            "subscribe", ["filtered", "sensors:1,2", "sensors:2", "devices:1", "bindings:1"], 4
        )
        assert reply["overflow"] is False  # 2 + 1 + 1 = 4 = the limit
        # re-subscribing ids already held adds nothing and never overflows
        reply = c.apply_subscription("subscribe", ["sensors:1,2"], 4)
        assert reply["overflow"] is False and reply["filtered"] is True
        reply = c.apply_subscription("subscribe", ["devices:2"], 4)
        assert reply["overflow"] is True and reply["device_ids"] == 1
    finally:
        await _close(hub, clients)


# ------------------------------------------------------------------ infra.instances, send_to_users
async def test_infra_instances_only_to_binding_subscribers() -> None:
    hub, clients = await _setup(3)
    (a, wa), (b, wb), (_, wc) = clients
    try:
        a.apply_subscription("subscribe", ["bindings:7"], 50)  # unfiltered socket
        b.apply_subscription("subscribe", ["filtered", "bindings:7,8"], 50)
        hub.broadcast("infra.instances", {"binding_id": 7, "set_key": "s", "added": 1})
        hub.broadcast("infra.instances", {"binding_id": 8, "set_key": "s", "added": 1})
        await _drain()
        assert [m["data"]["binding_id"] for m in wa.sent] == [7]
        assert [m["data"]["binding_id"] for m in wb.sent] == [7, 8]
        assert wc.sent == []
    finally:
        await _close(hub, clients)


async def test_send_to_users() -> None:
    hub, clients = await _setup(3)
    ws_extra = _WS()
    extra = hub.register(ws_extra, user_id=2)  # type: ignore[arg-type]
    anon = hub.register(_WS(), user_id=None)  # type: ignore[arg-type]
    listener: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    hub.listeners.append(listener)
    try:
        data = {"entity": "dashboard", "id": 4, "action": "updated"}
        assert hub.send_to_users([2, 3, 42], "config.changed", data) == 3
        assert hub.send_to_users(iter([]), "config.changed", data) == 0
        await _drain()
        assert [_types(ws) for _, ws in clients] == [[], ["config.changed"], ["config.changed"]]
        assert _types(ws_extra) == ["config.changed"]
        first = listener.get_nowait()
        assert first["user_ids"] == [2, 3, 42] and first["data"] == data
    finally:
        await _close(hub, clients)
        await hub.unregister(extra)
        await hub.unregister(anon)


async def test_one_tick_burst_keeps_filtered_and_unfiltered_sockets() -> None:
    """[ws-burst] x [dash-D1] The infra finding (load harness Run 2, formerly pinned in
    test_ws_burst.py as "every socket closed with 1008"), flipped by the outbox: a one-tick burst
    of status changes above the bound closes no socket, filtered or not; each gets one `resync`
    and the latest state of every sensor it still holds."""
    hub, clients = await _setup(2)
    hub.queue_max = 1000
    (f, wf), (_, wu) = clients
    try:
        f.apply_subscription("subscribe", ["filtered", "sensors:1,2,3"], 5000)
        for i in range(hub.queue_max + 1):  # one tick: nothing can be sent in between
            hub.broadcast("sensor.update", _upd(i, i, status="down", status_changed=True))
            hub.broadcast("event.created", {"id": i, "sensor_id": i, "kind": "status"})
        for _ in range(3 * hub.queue_max):  # let both senders empty their outboxes
            if not any(c.waiting for c, _ in clients):
                break
            await asyncio.sleep(0)
        assert hub.count == 2 and not any(c.closed for c, _ in clients)
        for ws in (wf, wu):
            assert _types(ws).count("resync") >= 1
            assert len(ws.sent) <= hub.queue_max + 1  # the bound plus one resync
        # the subscription survives the overflow and the resync, with no new subscribe message:
        # the filtered socket still gets only its declared sensors (and every status change)
        assert f.filtered and f.sensor_ids == {1, 2, 3}
        assert f.subscription_state()["topics"] == ["filtered"]
        wf.sent.clear()
        wu.sent.clear()
        for sid in (2, 500):  # declared / not declared, no status change
            hub.broadcast("sensor.update", _upd(sid, sid))
        hub.broadcast("sensor.update", _upd(700, 700, status="down", status_changed=True))
        await _drain()
        assert [(m["type"], m["data"]["id"]) for m in wf.sent] == [
            ("sensor.update", 2),
            ("sensor.update", 700),  # a status change passes every filter, as before
        ]
        assert [m["data"]["id"] for m in wu.sent] == [2, 500, 700]  # unfiltered: everything
        assert "subscribed" not in _types(wf)
    finally:
        await _close(hub, clients)


# ------------------------------------------------------------------ through /ws (real server)
@pytest.fixture
async def server(app: Any, clean: None) -> AsyncIterator[int]:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    config = uvicorn.Config(
        app, host="127.0.0.1", port=port, log_level="warning", ws_ping_interval=30, lifespan="off"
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


async def _recv(ws: Any, type_: str, timeout: float = 5.0) -> dict:
    async def _loop() -> dict:
        while True:
            msg = json.loads(await ws.recv())
            if msg["type"] == type_:
                return msg

    return await asyncio.wait_for(_loop(), timeout)


@requires_db
async def test_ws_endpoint_subscription(server: int, rt: Any) -> None:
    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{server}") as c:
        r = await c.post("/api/setup", json=ADMIN)
        assert r.status_code == 201
        headers = {"Cookie": f"netmon_session={r.cookies['netmon_session']}"}
    url = f"ws://127.0.0.1:{server}/ws"
    async with websockets.connect(url, additional_headers=headers) as ws:
        await _recv(ws, "hello")
        # 2b-3 behaviour: syslog subscribe -> same reply plus additive keys
        await ws.send(json.dumps({"type": "subscribe", "topics": ["syslog", "bogus"]}))
        reply = (await _recv(ws, "subscribed"))["data"]
        assert reply["topics"] == ["syslog"] and reply["filtered"] is False
        rt.hub.broadcast("sensor.update", _upd(500, 600))
        assert (await _recv(ws, "sensor.update"))["data"]["id"] == 500
        # opt in
        await ws.send(
            json.dumps({"type": "subscribe", "topics": ["filtered", "sensors:501", "devices:7"]})
        )
        reply = (await _recv(ws, "subscribed"))["data"]
        assert reply == {
            "topics": ["filtered", "syslog"],
            "filtered": True,
            "sensor_ids": 1,
            "device_ids": 1,
            "binding_ids": 0,
            "overflow": False,
        }
        rt.hub.broadcast("sensor.update", _upd(502, 600))  # dropped
        rt.hub.broadcast("sensor.update", _upd(503, 7))  # device subscribed
        rt.hub.broadcast("sensor.update", _upd(501, 600))  # sensor subscribed
        assert (await _recv(ws, "sensor.update"))["data"]["id"] == 503
        assert (await _recv(ws, "sensor.update"))["data"]["id"] == 501
        # back to today's behaviour
        await ws.send(json.dumps({"type": "unsubscribe", "topics": ["filtered"]}))
        reply = (await _recv(ws, "subscribed"))["data"]
        assert reply["filtered"] is False and reply["sensor_ids"] == 0
        rt.hub.broadcast("sensor.update", _upd(502, 600))
        assert (await _recv(ws, "sensor.update"))["data"]["id"] == 502


@requires_db
async def test_ws_overflow_uses_the_limit(server: int, rt: Any) -> None:
    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{server}") as c:
        r = await c.post("/api/setup", json=ADMIN)
        headers = {"Cookie": f"netmon_session={r.cookies['netmon_session']}"}
    url = f"ws://127.0.0.1:{server}/ws"
    batch = WS_SUBSCRIPTION_MAX_IDS_DEFAULT // 1000  # topics of 1000 ids each fill the limit
    async with websockets.connect(url, additional_headers=headers) as ws:
        await _recv(ws, "hello")
        topics = ["filtered"] + [
            "sensors:" + ",".join(str(k * 1000 + i) for i in range(1, 1001)) for k in range(batch)
        ]
        await ws.send(json.dumps({"type": "subscribe", "topics": topics}))
        reply = (await _recv(ws, "subscribed"))["data"]
        assert reply["overflow"] is False and reply["sensor_ids"] == batch * 1000
        await ws.send(json.dumps({"type": "subscribe", "topics": ["devices:1"]}))
        reply = (await _recv(ws, "subscribed"))["data"]
        assert reply["overflow"] is True and reply["filtered"] is False
        assert reply["device_ids"] == 0
        rt.hub.broadcast("sensor.update", _upd(1, 2))
        assert (await _recv(ws, "sensor.update"))["data"]["id"] == 1


@requires_db
async def test_ws_filtered_with_real_poller_frames(server: int, rt: Any) -> None:
    """[IT-X5] QA defect i02: the poller puts `acknowledged` on every `sensor.update`, which let
    every frame through a filtered socket. Subscribe `filtered` + sensor A; sensor B's runs do
    not arrive, B's status change does, B's ack / unack arrive as `sensor.ack`; a socket that
    never subscribes receives every frame as today."""
    from datetime import UTC, datetime

    from netmon.poller.processor import persist
    from netmon.poller.types import CheckResult

    up = CheckResult(True, "", {"latency_ms": 1.0, "packet_loss_pct": 0.0})
    down = CheckResult(False, "Host unreachable")
    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{server}") as c:
        r = await c.post("/api/setup", json=ADMIN)
        assert r.status_code == 201
        c.cookies.set("netmon_session", r.cookies["netmon_session"])
        headers = {"Cookie": f"netmon_session={r.cookies['netmon_session']}"}
        dev = await make_device(c, name="ws-dev", host="127.0.0.1")
        a = await make_sensor(c, dev["id"], "ping", name="A")
        b = await make_sensor(c, dev["id"], "ping", name="B")
        url = f"ws://127.0.0.1:{server}/ws"
        async with (
            websockets.connect(url, additional_headers=headers) as fws,
            websockets.connect(url, additional_headers=headers) as uws,
        ):
            await _recv(fws, "hello")
            await _recv(uws, "hello")
            await fws.send(
                json.dumps({"type": "subscribe", "topics": ["filtered", f"sensors:{a['id']}"]})
            )
            assert (await _recv(fws, "subscribed"))["data"]["filtered"] is True

            async def run(sid: int, raw: CheckResult) -> None:
                await persist(rt, sid, raw, 1.0, datetime.now(UTC))
                await rt.drain()

            await run(b["id"], up)  # first result: unknown -> up, a status change
            await run(b["id"], up)  # same status: a value frame (acknowledged: false on it)
            await run(b["id"], down)  # status change
            await run(a["id"], up)  # the subscribed sensor
            r = await c.post(f"/api/sensors/{b['id']}/acknowledge", json={})
            assert r.status_code == 200, r.text
            await run(b["id"], down)  # value frame of an acknowledged sensor
            r = await c.delete(f"/api/sensors/{b['id']}/acknowledge")
            assert r.status_code == 200, r.text
            marker = {"id": 999_999, "device_id": 999_999, "status_changed": True}
            rt.hub.broadcast("sensor.update", marker)  # end marker

            async def collect(ws: Any) -> list[dict]:
                out = []
                while True:
                    msg = json.loads(await asyncio.wait_for(ws.recv(), 5))
                    if msg["type"] in ("sensor.update", "sensor.ack"):
                        if msg["data"]["id"] == 999_999:
                            return out
                        out.append(msg)

            got = [
                (m["type"], m["data"]["id"], m["data"].get("status")) for m in await collect(fws)
            ]
            assert got == [
                ("sensor.update", b["id"], "up"),  # status change
                ("sensor.update", b["id"], "down"),  # status change
                ("sensor.update", a["id"], "up"),  # subscribed
                ("sensor.ack", b["id"], None),  # ack
                ("sensor.ack", b["id"], None),  # unack
            ]
            every = await collect(uws)
            acks = [m for m in every if m["type"] == "sensor.ack"]
            assert [m["data"]["acknowledgement"] is None for m in acks] == [False, True]
            # a socket that never subscribed: every run's frame, as today
            updates = [
                (m["data"]["id"], m["data"]["status"])
                for m in every
                if m["type"] == "sensor.update"
            ]
            assert updates == [
                (b["id"], "up"),
                (b["id"], "up"),
                (b["id"], "down"),
                (a["id"], "up"),
                (b["id"], "down"),
            ]
            assert all("acknowledged" in m["data"] for m in every if m["type"] == "sensor.update")
