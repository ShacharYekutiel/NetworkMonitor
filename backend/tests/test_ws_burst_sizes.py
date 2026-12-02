"""[ws-burst] How many WebSocket frames realistic events put on every socket within one
event-loop tick (frames of one tick cannot drain before the tick ends). Measured through the
real API / poller / cascade / maintenance paths with a tick counter; the numbers are printed
(`pytest -s`) and pinned where they are a property of the code."""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest

from netmon.poller.processor import persist
from netmon.poller.types import CheckResult
from netmon.services.serialize import now_utc
from tests.conftest import make_device, make_sensor, requires_db
from tests.test_ws_burst import build_core

pytestmark = requires_db

UP = CheckResult(True, "", {"latency_ms": 1.0, "packet_loss_pct": 0.0})
DOWN = CheckResult(False, "Request timed out")
RESULTS: dict[str, int] = {}


class TickMeter:
    """Counts the frames each event-loop iteration hands to the hub (broadcast, per-user and
    topic sends). A callback re-armed with `call_soon` advances the tick once per iteration."""

    def __init__(self, hub: Any) -> None:
        self.hub = hub
        self.tick = 0
        self.frames: Counter[int] = Counter()
        self.types: dict[int, Counter[str]] = {}
        self._on = True
        self._orig: dict[str, Any] = {}

    def _advance(self) -> None:
        if self._on:
            self.tick += 1
            asyncio.get_running_loop().call_soon(self._advance)

    def _wrap(self, name: str) -> None:
        orig = getattr(self.hub, name)
        self._orig[name] = orig
        type_pos = 1 if name in ("send_to_user", "broadcast_topic") else 0

        def wrapper(*a: Any, **kw: Any) -> Any:
            self.frames[self.tick] += 1
            self.types.setdefault(self.tick, Counter())[a[type_pos]] += 1
            return orig(*a, **kw)

        setattr(self.hub, name, wrapper)

    def __enter__(self) -> TickMeter:
        for name in ("broadcast", "send_to_user", "broadcast_topic"):
            self._wrap(name)
        asyncio.get_running_loop().call_soon(self._advance)
        return self

    def __exit__(self, *exc: Any) -> None:
        self._on = False
        for name, orig in self._orig.items():
            setattr(self.hub, name, orig)
        # the instance attribute shadowed the method; drop it
        for name in self._orig:
            self.hub.__dict__.pop(name, None)

    def reset(self) -> None:
        self.frames.clear()
        self.types.clear()

    def peak(self) -> tuple[int, dict[str, int]]:
        if not self.frames:
            return 0, {}
        tick, n = self.frames.most_common(1)[0]
        return n, dict(self.types[tick])


@pytest.fixture
async def meter(rt: Any, admin: httpx.AsyncClient) -> AsyncIterator[TickMeter]:
    with TickMeter(rt.hub) as m:
        yield m


@pytest.fixture(scope="module", autouse=True)
def _report() -> Iterator[None]:
    yield
    if RESULTS:
        print("\n[ws-burst] peak frames in one event-loop tick:")
        for k, v in RESULTS.items():
            print(f"  {k}: {v}")


async def _settle(rt: Any) -> None:
    await rt.drain()
    await asyncio.sleep(0.5)  # rollup loop (0.2 s) and cascade debounce
    await rt.drain()


def record(name: str, meter: TickMeter) -> int:
    n, types = meter.peak()
    RESULTS[name] = n
    print(f"{name}: {n} {types}")
    return n


async def test_cascade_down_and_recovery(
    rt: Any, admin: httpx.AsyncClient, meter: TickMeter
) -> None:
    ping_id, child_ids = await build_core(admin, rt, 10, 20)  # 200 failing child sensors
    meter.reset()
    await persist(rt, ping_id, DOWN, 1.0, now_utc())
    await _settle(rt)
    # one sensor.update + one event.created per failing child sensor, in one tick
    assert record("cascade down, 10 devices x 20 failing sensors", meter) == 400
    meter.reset()
    await persist(rt, ping_id, UP, 1.0, now_utc())
    await _settle(rt)
    # recovery re-checks the children (scheduler.run_soon, jittered): no per-child burst
    assert record("cascade recovery, same", meter) <= 12


async def test_rollup_after_cascade(rt: Any, admin: httpx.AsyncClient, meter: TickMeter) -> None:
    ping_id, child_ids = await build_core(admin, rt, 30, 2)
    async with rt.sessionmaker() as session:  # children were up before the outage
        from sqlalchemy import text

        await session.execute(
            text("UPDATE sensors SET status = 'up' WHERE device_id = ANY(:d)"), {"d": child_ids}
        )
        await session.commit()
    await rt.publish_rollup_changes()
    await _settle(rt)
    async with rt.sessionmaker() as session:
        await session.execute(
            text("UPDATE sensors SET status = 'down' WHERE device_id = ANY(:d)"), {"d": child_ids}
        )
        await session.commit()
    meter.reset()
    await persist(rt, ping_id, DOWN, 1.0, now_utc())
    await _settle(rt)
    n = record("cascade down, 30 devices x 2 sensors (largest tick)", meter)
    assert n == 120
    # the rollup tick: one device.status per child device + the core + ancestor groups
    rollup = max(
        sum(c.values()) for c in meter.types.values() if "device.status" in c or "group.status" in c
    )
    RESULTS["rollup after that cascade (device.status + group.status)"] = rollup
    assert rollup >= 31


async def test_bulk_operations(rt: Any, admin: httpx.AsyncClient, meter: TickMeter) -> None:
    core = await make_device(admin, name="core", host="10.0.0.1")
    devs = [await make_device(admin, name=f"d{i}", host=f"10.0.1.{i + 1}") for i in range(200)]
    meter.reset()
    items = [
        {"device_id": d["id"], "dependency": {"mode": "device", "device_id": core["id"]}}
        for d in devs
    ]
    r = await admin.post("/api/devices/dependencies", json={"items": items})
    assert r.status_code == 200, r.text
    await _settle(rt)
    assert record("bulk dependency apply, 200 devices", meter) == 200  # config.changed each
    sensors = [await make_sensor(admin, devs[0]["id"], "ping", name=f"p{i}") for i in range(150)]
    meter.reset()
    r = await admin.post(
        "/api/sensors/bulk-delete", json={"sensor_ids": [s["id"] for s in sensors]}
    )
    assert r.status_code == 200, r.text
    await _settle(rt)
    assert record("bulk sensor delete, 150 sensors", meter) == 150


async def test_pause_resume_and_group_delete(
    rt: Any, admin: httpx.AsyncClient, meter: TickMeter
) -> None:
    r = await admin.post("/api/groups", json={"name": "site", "parent_id": None})
    assert r.status_code == 201, r.text
    gid = r.json()["id"]
    dev = await make_device(admin, name="sw48", host="10.0.2.1", group_id=gid)
    for i in range(48):
        await make_sensor(admin, dev["id"], "ping", name=f"port {i + 1}")
    meter.reset()
    r = await admin.patch(f"/api/devices/{dev['id']}", json={"enabled": False})
    assert r.status_code == 200, r.text
    await _settle(rt)
    record("pause a 48-sensor device", meter)
    meter.reset()
    r = await admin.patch(f"/api/devices/{dev['id']}", json={"enabled": True})
    await _settle(rt)
    record("resume a 48-sensor device", meter)
    for i in range(20):
        await make_device(admin, name=f"x{i}", host=f"10.0.3.{i + 1}", group_id=gid)
    meter.reset()
    r = await admin.delete(f"/api/groups/{gid}")
    assert r.status_code == 204, r.text
    await _settle(rt)
    record("delete a group with 21 devices / 48 sensors", meter)


@pytest.mark.parametrize("switches", [5])
async def test_poll_cycle_48_port_switches(
    rt: Any, admin: httpx.AsyncClient, meter: TickMeter, switches: int
) -> None:
    ids = []
    for n in range(switches):
        dev = await make_device(admin, name=f"sw{n}", host=f"10.0.4.{n + 1}")
        for i in range(48):
            ids.append((await make_sensor(admin, dev["id"], "ping", name=f"p{i}"))["id"])
    for sid in ids:  # first results: unknown -> up
        await persist(rt, sid, UP, 1.0, now_utc())
    await _settle(rt)
    meter.reset()
    sem = asyncio.Semaphore(64)  # the scheduler's bounded concurrency

    async def one(sid: int) -> None:
        async with sem:
            await persist(rt, sid, UP, 1.0, now_utc())

    await asyncio.gather(*(one(s) for s in ids))  # every port checked in the same second
    await _settle(rt)
    n = record(f"poll cycle, {switches} x 48-port switches all due at once", meter)
    assert n <= 64  # each result is its own transaction: frames spread over ticks


@pytest.fixture
async def _maint_clock(rt: Any) -> AsyncIterator[None]:
    yield
    rt.clock.set_offset(0)


async def test_maintenance_window_start(
    rt: Any, admin: httpx.AsyncClient, meter: TickMeter, _maint_clock: None
) -> None:
    devs = [await make_device(admin, name=f"m{i}", host=f"10.0.5.{i + 1}") for i in range(100)]
    for d in devs:
        s = await make_sensor(admin, d["id"], "ping", name="Ping")
        await persist(rt, s["id"], UP, 1.0, now_utc())
    await _settle(rt)
    start = datetime.now(UTC) + timedelta(minutes=10)
    r = await admin.post(
        "/api/maintenance-windows",
        json={
            "name": "night",
            "scope": "global",
            "kind": "once",
            "starts_at": start.isoformat().replace("+00:00", "Z"),
            "ends_at": (start + timedelta(hours=1)).isoformat().replace("+00:00", "Z"),
        },
    )
    assert r.status_code == 201, r.text
    await _settle(rt)
    meter.reset()
    rt.clock.set_offset(11 * 60)
    await rt.maintenance.evaluate()
    await _settle(rt)
    record("maintenance window start, 100 devices", meter)
