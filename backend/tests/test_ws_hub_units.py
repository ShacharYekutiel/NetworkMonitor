"""[ws-burst] The per-socket outbox of the WebSocket hub, without a database: coalescing, the
bound and `resync`, order, the stuck-sender close, bounded memory, routing (admin-only, per
user, topics) unchanged."""

from __future__ import annotations

import asyncio
import json
import random
from typing import Any

from netmon.realtime.hub import COALESCE_KEYS, Hub, make_message


class FakeWS:
    """A socket whose sends complete at once (`block` makes every send hang)."""

    def __init__(self, block: bool = False) -> None:
        self.sent: list[dict[str, Any]] = []
        self.closed: list[int] = []
        self.block = block
        self._gate = asyncio.Event()

    async def send_text(self, text: str) -> None:
        if self.block:
            await self._gate.wait()
        self.sent.append(json.loads(text))

    async def close(self, code: int = 1000) -> None:
        self.closed.append(code)

    def types(self) -> list[str]:
        return [m["type"] for m in self.sent]


async def drained(hub: Hub, *sockets: FakeWS) -> None:
    for _ in range(1000):
        if all(c.waiting == 0 for c in hub._clients):  # noqa: SLF001
            break
        await asyncio.sleep(0)
    for _ in range(5):
        await asyncio.sleep(0)


def ev(i: int) -> dict[str, Any]:
    return {"id": i, "kind": "status_change", "message": f"e{i}"}


def upd(i: int, status: str = "down", changed: bool = False) -> dict[str, Any]:
    return {"id": i, "device_id": 1, "status": status, "status_changed": changed, "channels": []}


async def test_one_tick_bound_fits_and_one_more_resyncs() -> None:
    hub = Hub()
    n = hub.queue_max  # the default bound
    assert n == 10_000
    ok, over = FakeWS(), FakeWS()
    hub.register(ok)
    for i in range(n):
        hub.broadcast("event.created", ev(i))
    await drained(hub)
    assert ok.types() == ["event.created"] * n
    assert [m["data"]["id"] for m in ok.sent] == list(range(n))
    assert ok.closed == []

    hub2 = Hub()
    hub2.register(over)
    for i in range(n + 1):
        hub2.broadcast("event.created", ev(i))
    await drained(hub2)
    assert over.closed == [], "the socket is not closed any more"
    assert "resync" in over.types()
    resync = next(m for m in over.sent if m["type"] == "resync")
    assert resync["data"]["reason"] == "overflow"
    # every event is either delivered or behind the resync
    after = over.types()[over.types().index("resync") :]
    assert after.count("resync") == 1
    assert over.sent[-1]["data"]["id"] == n  # the newest frame is delivered


async def test_5000_frames_in_one_tick() -> None:
    hub = Hub()
    hub.queue_max = 1000  # 10 000 slots asked of an outbox of 1 000
    ws = FakeWS()
    client = hub.register(ws)
    high = 0
    for i in range(5000):
        hub.broadcast("sensor.update", upd(i))
        hub.broadcast("event.created", ev(i))
        high = max(high, client.waiting)
    assert high <= hub.queue_max + 1
    await drained(hub)
    assert ws.closed == []
    assert ws.types().count("resync") >= 1
    # the end of the burst arrives after the resync, in order
    tail = [m for m in ws.sent[ws.types().index("resync") + 1 :]]
    ids = [m["data"]["id"] for m in tail if m["type"] == "event.created"]
    assert ids == sorted(ids) and ids[-1] == 4999
    assert client.resyncs >= 1 and client.dropped > 0


async def test_coalescing_keeps_latest_and_order() -> None:
    hub = Hub()
    ws = FakeWS()
    hub.register(ws)
    # A1 B1 E1 A2 C1 B2 E2 A3 -> E1 C1 B2 E2 A3: an event queued after a waiting state frame
    # sends the newer state of that entity to the end, so no state crosses an event
    hub.broadcast("sensor.update", upd(1, "down"))
    hub.broadcast("device.status", {"id": 9, "status": "down", "status_counts": {}})
    hub.broadcast("event.created", ev(100))
    hub.broadcast("sensor.update", upd(1, "warning"))
    hub.broadcast("sensor.update", upd(2, "up"))
    hub.broadcast("device.status", {"id": 9, "status": "up", "status_counts": {}})
    hub.broadcast("event.created", ev(101))
    hub.broadcast("sensor.update", upd(1, "up"))
    await drained(hub)
    got = [(m["type"], m["data"]["id"], m["data"].get("status")) for m in ws.sent]
    assert got == [
        ("event.created", 100, None),
        ("sensor.update", 2, "up"),
        ("device.status", 9, "up"),
        ("event.created", 101, None),
        ("sensor.update", 1, "up"),
    ]


async def test_coalescing_in_place_while_only_state_frames_follow() -> None:
    hub = Hub()
    ws = FakeWS()
    hub.register(ws)
    # A1 B1 A2 C1 B2 A3 (no event in between) -> A3 B2 C1: no frame moves, nothing overtakes
    hub.broadcast("sensor.update", upd(1, "down"))
    hub.broadcast("sensor.update", upd(2, "down"))
    hub.broadcast("sensor.update", upd(1, "warning"))
    hub.broadcast("sensor.update", upd(3, "down"))
    hub.broadcast("sensor.update", upd(2, "up"))
    hub.broadcast("sensor.update", upd(1, "up"))
    await drained(hub)
    assert [(m["data"]["id"], m["data"]["status"]) for m in ws.sent] == [
        (1, "up"),
        (2, "up"),
        (3, "down"),
    ]


async def test_newer_state_never_overtakes_an_earlier_event() -> None:
    """Review fix: an in-place coalesced frame used to jump ahead of events queued after the
    first frame of its entity. `sensor.update` (down) -> `sensor.ack` -> `sensor.update` (up, the
    status change cleared the acknowledgement) arrived as update(up) then ack: the client showed
    an up sensor as acknowledged. Same with `sensor.severity` against `event.created`, whose
    handler also writes the sensor's severity."""
    hub = Hub()
    ws = FakeWS()
    hub.register(ws)
    hub.broadcast("sensor.update", {**upd(1, "down", changed=True), "acknowledged": False})
    hub.broadcast("sensor.ack", {"id": 1, "acknowledgement": {"by": "op"}})
    hub.broadcast("sensor.update", {**upd(1, "up", changed=True), "acknowledged": False})
    hub.broadcast("sensor.severity", {"id": 1, "device_id": 1, "severity": "high"})
    hub.broadcast("event.created", {**ev(5), "sensor_id": 1, "severity": "low"})
    hub.broadcast("sensor.severity", {"id": 1, "device_id": 1, "severity": None})
    await drained(hub)
    got = [(m["type"], m["data"].get("status"), m["data"].get("severity")) for m in ws.sent]
    assert got == [
        ("sensor.ack", None, None),
        ("sensor.update", "up", None),
        ("event.created", None, "low"),
        ("sensor.severity", None, None),
    ]
    # whatever the mix: events all arrive in order, and no state frame crosses an event (a
    # state frame arrives between the same two events it was sent between)
    rnd = random.Random(11)
    hub2 = Hub()
    ws2 = FakeWS()
    hub2.register(ws2)
    sent: list[tuple[str, int, int]] = []
    for n in range(3000):
        if rnd.random() < 0.3:
            t, ident = "event.created", n
        else:
            t, ident = rnd.choice(["sensor.update", "sensor.severity"]), rnd.randint(0, 40)
        sent.append((t, ident, n))
        hub2.broadcast(t, {"id": ident, "n": n, "status": "down", "channels": []})
        if rnd.random() < 0.01:
            await drained(hub2)
    await drained(hub2)
    assert "resync" not in ws2.types()
    got_n = [m["data"]["n"] for m in ws2.sent]
    received = set(got_n)
    ev_n = [n for t, _i, n in sent if t == "event.created"]
    assert [m["data"]["n"] for m in ws2.sent if m["type"] == "event.created"] == ev_n
    import bisect

    events_before_sent = {n: bisect.bisect_left(ev_n, n) for _t, _i, n in sent}
    seen_events = 0
    for m in ws2.sent:
        if m["type"] == "event.created":
            seen_events += 1
        else:
            assert events_before_sent[m["data"]["n"]] == seen_events
    for t, ident, n in sent:
        if t == "event.created":
            assert n in received
        else:  # a state frame is left out only when a later one of the same entity arrived
            later = [x for tt, i, x in sent if tt == t and i == ident and x > n]
            assert n in received or any(x in received for x in later)


async def test_many_updates_of_few_sensors_never_resync() -> None:
    hub = Hub()
    ws = FakeWS()
    hub.register(ws)
    for i in range(20_000):
        hub.broadcast("sensor.update", upd(i % 10, "up" if (i // 10) % 2 else "down"))
    await drained(hub)
    assert "resync" not in ws.types()
    assert len(ws.sent) == 10
    assert {m["data"]["id"]: m["data"]["status"] for m in ws.sent} == dict.fromkeys(range(10), "up")


async def test_status_changed_survives_coalescing() -> None:
    hub = Hub()
    ws = FakeWS()
    hub.register(ws)
    hub.broadcast("sensor.update", upd(1, "down", changed=True))
    hub.broadcast("sensor.update", {**upd(1, "down"), "last_check_at": "later"})
    await drained(hub)
    assert len(ws.sent) == 1
    m = ws.sent[0]["data"]
    assert m["status_changed"] is True and m["last_check_at"] == "later"


async def test_status_changed_keeps_change_ts() -> None:
    from netmon.realtime.hub import Frame, _merge

    a = Frame("sensor.update", upd(1, "down", changed=True), ts="2026-01-01T00:00:00Z")
    b = Frame("sensor.update", upd(1, "down"), ts="2026-01-01T00:01:00Z")
    m = _merge(a, b)
    assert m.ts == "2026-01-01T00:00:00Z" and m.data["status_changed"] is True
    c = Frame("sensor.update", upd(1, "up", changed=True), ts="2026-01-01T00:02:00Z")
    assert _merge(m, c) is c


async def test_events_never_lost_without_resync() -> None:
    rnd = random.Random(7)
    hub = Hub()
    hub.queue_max = 100
    ws = FakeWS()
    hub.register(ws)
    sent_events: list[int] = []
    n = 0
    for _ in range(30):  # bursts of random size and mix, drained in between
        for _ in range(rnd.randint(1, 400)):
            if rnd.random() < 0.4:
                hub.broadcast("event.created", ev(n))
                sent_events.append(n)
            else:
                hub.broadcast("sensor.update", upd(rnd.randint(0, 300)))
            n += 1
        await drained(hub)
    pos = {e: i for i, e in enumerate(sent_events)}
    got = [m["data"]["id"] for m in ws.sent if m["type"] == "event.created"]
    assert got == sorted(got)  # never reordered
    missing = set(sent_events) - set(got)
    assert missing, "the random bursts overflowed at least once"
    # a missing event is always followed by a resync whose refetch happens after it was sent:
    # the first event delivered after that resync was sent later than the missing one
    covered: set[int] = set()
    for i, m in enumerate(ws.sent):
        if m["type"] != "resync":
            continue
        nxt = next(
            (pos[x["data"]["id"]] for x in ws.sent[i + 1 :] if x["type"] == "event.created"),
            len(sent_events),
        )
        covered |= {e for e in missing if pos[e] < nxt}
    assert missing <= covered


async def test_non_coalescable_types_are_queued_as_they_come() -> None:
    hub = Hub()
    ws = FakeWS()
    hub.register(ws)
    for t in ("event.created", "config.changed", "sensor.ack", "maintenance.changed"):
        for _ in range(3):
            hub.broadcast(t, {"id": 1, "entity": "sensor", "action": "updated"})
    await drained(hub)
    assert len(ws.sent) == 12
    assert "sensor.ack" not in COALESCE_KEYS and "event.created" not in COALESCE_KEYS


async def test_stuck_consumer_closed_and_memory_bounded() -> None:
    hub = Hub()
    hub.send_timeout_s = 0.2
    ws = FakeWS(block=True)
    client = hub.register(ws)
    for i in range(50_000):
        hub.broadcast("event.created", ev(i))
        hub.broadcast("sensor.update", upd(i))
        assert client.waiting <= hub.queue_max + 1
    await asyncio.sleep(0.5)
    assert ws.closed == [1008]
    assert hub.count == 0
    assert client.waiting == 0  # the waiting frames are freed at once
    hub.broadcast("event.created", ev(1))  # a closed client receives nothing
    await hub.unregister(client)


async def test_slow_consumer_is_not_closed() -> None:
    hub = Hub()
    hub.send_timeout_s = 1.0

    class Slow(FakeWS):
        async def send_text(self, text: str) -> None:
            await asyncio.sleep(0.001)
            await super().send_text(text)

    ws = Slow()
    hub.register(ws)
    for i in range(3000):
        hub.broadcast("event.created", ev(i))
    for _ in range(400):
        await asyncio.sleep(0.01)
        if ws.sent and ws.sent[-1]["data"].get("id") == 2999:
            break
    assert ws.closed == [] and hub.count == 1
    assert ws.sent[-1]["data"]["id"] == 2999


async def test_routing_unchanged_under_overflow() -> None:
    """Admin-only, per-user and topic frames reach exactly the sockets they reached before; an
    overflow on one socket neither leaks frames to nor disturbs another."""
    hub = Hub()
    hub.queue_max = 1000  # the burst below overflows an outbox of 1 000
    admin, viewer, other = FakeWS(), FakeWS(), FakeWS()
    hub.register(admin, user_id=1, is_admin=True)
    v = hub.register(viewer, user_id=2)
    hub.register(other, user_id=3)
    v.topics.add("syslog")
    for i in range(3000):
        hub.broadcast("discovery.progress", {"scan_id": i, "status": "running"}, admin_only=True)
    hub.send_to_user(2, "assistant.message", {"conversation_id": 1})
    hub.broadcast_topic("syslog", "syslog.batch", {"items": [], "skipped": 0})
    hub.broadcast("event.created", ev(1))
    await drained(hub)
    assert "resync" in admin.types()
    assert viewer.types() == ["assistant.message", "syslog.batch", "event.created"]
    assert other.types() == ["event.created"]


async def test_configure_follows_settings() -> None:
    hub = Hub()
    hub.configure({"ws_queue_max_frames": 2000, "ws_send_timeout_s": 45})
    assert hub.queue_max == 2000 and hub.send_timeout_s == 45
    ws = FakeWS()
    hub.register(ws)
    for i in range(2000):
        hub.broadcast("event.created", ev(i))
    await drained(hub)
    assert "resync" not in ws.types() and len(ws.sent) == 2000
    hub.configure({})
    assert hub.queue_max == 10_000 and hub.send_timeout_s == 30


async def test_raw_frames_and_unregister() -> None:
    hub = Hub()
    ws = FakeWS()
    c = hub.register(ws, first=make_message("hello", {"user": None}))
    c.send(make_message("pong", {}))
    await drained(hub)
    assert ws.types() == ["hello", "pong"]
    await hub.unregister(c)
    assert c.task is not None and c.task.done()
    c.send(make_message("pong", {}))  # after unregister: ignored, no error


async def test_resync_counts_every_frame_dropped_since_the_last_one() -> None:
    hub = Hub()
    hub.queue_max = 100
    ws = FakeWS()
    c = hub.register(ws)
    for i in range(1000):  # ten overflows before the sender runs
        hub.broadcast("sensor.update", upd(i))
    await drained(hub)
    resyncs = [m for m in ws.sent if m["type"] == "resync"]
    assert len(resyncs) == 1 and c.resyncs == 1
    delivered = [m for m in ws.sent if m["type"] == "sensor.update"]
    assert resyncs[0]["data"]["dropped"] == 1000 - len(delivered) == c.dropped


async def test_overflow_cost_stays_linear_on_a_stalled_socket() -> None:
    """Review fix: with almost a full outbox of events kept after an overflow, every following
    state frame overflowed again and rescanned the whole outbox (5 000 state frames to 20
    stalled sockets took 4.5 s of event loop). Overflows are now at least half an outbox apart."""
    hub = Hub()
    ws = FakeWS(block=True)
    c = hub.register(ws)
    await asyncio.sleep(0)
    calls = 0
    real = c._overflow  # noqa: SLF001

    def counting() -> None:
        nonlocal calls
        calls += 1
        real()

    c._overflow = counting  # type: ignore[method-assign]  # noqa: SLF001
    for i in range(hub.queue_max - 2):
        hub.broadcast("event.created", ev(i))
    for i in range(5000):
        hub.broadcast("sensor.update", upd(10_000 + i))
        assert c.waiting <= hub.queue_max + 1
    assert calls <= 5000 // (hub.queue_max // 2) + 2
    assert c.resyncs == 1
    await hub.unregister(c)


# [ws-burst] x [dash-D1] 1.9.0 integration (lead rule): coalescing merges STATE frames only
COALESCIBLE = {
    "sensor.update",
    "device.status",
    "group.status",
    "sensor.severity",
    "sensor.pending",
    "device_incident.updated",
    "config_backup.update",
    "discovery.progress",
    "operation.update",
    "operations.summary",
}


def test_the_coalescible_types_are_exactly_the_allow_list() -> None:
    from netmon.realtime.hub import coalescible

    assert set(COALESCE_KEYS) == COALESCIBLE  # a new entry is a contract change (api.md)
    assert not any(t.startswith("event.") for t in COALESCE_KEYS)
    never = ("event.created", "event.updated", "event.new", "sensor.ack", "incident.update")
    never += ("config.changed", "infra.instances", "infra.collection", "resync", "x.unknown")
    for t in never:
        assert not coalescible(t), t


async def test_event_frames_are_never_merged_even_with_the_same_id() -> None:
    """The infra OFF-golden mix (tests/test_infra_off.py): state frames of 40 sensors, a later state
    of the first one, status frames and an event — then the same event id twice. Every event frame
    arrives, once each, in order; only the two states of sensor 1001 become one (the latest)."""
    hub = Hub()
    plain, filtered = FakeWS(), FakeWS()
    hub.register(plain)
    f = hub.register(filtered)
    f.apply_subscription("subscribe", ["filtered", "sensors:1001"], 5000)
    for i in range(1, 41):
        hub.broadcast("sensor.update", upd(1000 + i, "up"))
    hub.broadcast("sensor.update", upd(1001, "down", changed=True))
    hub.broadcast("device.status", {"id": 1, "status": "down"})
    for t in ("event.new", "event.created", "event.created", "event.updated"):
        hub.broadcast(t, ev(77))
    await drained(hub)
    for ws in (plain, filtered):
        evs = [(m["type"], m["data"]["id"]) for m in ws.sent if m["type"].startswith("event.")]
        assert evs == [("event.new", 77), ("event.created", 77), ("event.created", 77),
                       ("event.updated", 77)]  # fmt: skip
        s1001 = [
            m["data"] for m in ws.sent if m["type"] == "sensor.update" and m["data"]["id"] == 1001
        ]
        assert len(s1001) == 1 and s1001[0]["status"] == "down" and s1001[0]["status_changed"]
    assert len([m for m in plain.sent if m["type"] == "sensor.update"]) == 40
    # the filtered socket: its one declared sensor (the status change passes anyway), every event
    assert [m["data"]["id"] for m in filtered.sent if m["type"] == "sensor.update"] == [1001]


async def test_a_filtered_socket_gets_every_event_or_a_resync_through_an_overflow() -> None:
    hub = Hub()
    hub.queue_max = 100
    ws = FakeWS()
    c = hub.register(ws)
    c.apply_subscription("subscribe", ["filtered", "sensors:1"], 5000)
    for i in range(500):  # one tick: overflows several times
        hub.broadcast("sensor.update", upd(i % 50, changed=True))
        hub.broadcast("event.new", ev(i))
    await drained(hub)
    got = [m["data"]["id"] for m in ws.sent if m["type"] == "event.new"]
    assert got == sorted(got) and len(set(got)) == len(got)  # never merged, never reordered
    # every missing event is followed (later in the stream) by a resync: its refetch covers it
    pos = {m["data"]["id"]: i for i, m in enumerate(ws.sent) if m["type"] == "event.new"}
    resyncs = [i for i, m in enumerate(ws.sent) if m["type"] == "resync"]
    for e in set(range(500)) - set(got):
        before = [pos[x] for x in got if x < e]
        after = max(before) if before else -1
        assert any(r > after for r in resyncs), e
    assert c.filtered and c.sensor_ids == {1}  # the subscription survived
