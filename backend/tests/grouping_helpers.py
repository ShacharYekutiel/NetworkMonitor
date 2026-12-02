"""[grouping] Shared helpers of the alert grouping tests (release 1.8.0): a FakeClock driving the
real alert engine (no wall-clock sleeps), a recording sender, a lab device with N sensors."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.clock import FakeClock
from netmon.poller.processor import persist
from netmon.poller.types import CheckResult
from netmon.runtime import Runtime
from tests.conftest import make_device, make_sensor

UP = CheckResult(True, "", {"latency_ms": 1.0, "packet_loss_pct": 0.0})
DOWN = CheckResult(False, "Host unreachable")
WARN = CheckResult(True, "", {"latency_ms": 150.0, "packet_loss_pct": 0.0})


@pytest.fixture
async def clock(rt: Runtime, admin: httpx.AsyncClient) -> AsyncIterator[FakeClock]:
    """Slightly behind the wall clock (dependency checks never see "future" changes)."""
    old = rt.clock
    fake = FakeClock(datetime.now(UTC).replace(microsecond=0) - timedelta(hours=2))
    rt.clock = fake
    yield fake
    rt.clock = old


class Box:
    """Records every send as (channel name, payload); `fail`: channel names that raise."""

    def __init__(self) -> None:
        self.items: list[tuple[str, dict[str, Any]]] = []
        self.times: list[datetime] = []
        self.fail: set[str] = set()
        self.clock: FakeClock | None = None

    async def __call__(self, channel, payload, smtp, lang):  # type: ignore[no-untyped-def]
        if channel["name"] in self.fail:
            raise RuntimeError("boom")
        self.items.append((channel["name"], payload))
        if self.clock is not None:
            self.times.append(self.clock.now())

    def stages(self, channel: str | None = None) -> list[str]:
        return [p["stage"] for c, p in self.items if channel is None or c == channel]

    def log(self) -> list[tuple[str, str, Any]]:
        """(channel, stage, sensor id | sorted incident sensor ids)"""
        out = []
        for c, p in self.items:
            if p.get("event") == "device.incident":
                ids = tuple(sorted(s["id"] for s in p["incident"]["sensors"]))
                out.append((c, p["stage"], ids))
            else:
                out.append((c, p["stage"], (p.get("sensor") or {}).get("id")))
        return out

    def incident(self, stage: str | None = None) -> list[dict[str, Any]]:
        return [
            p
            for _, p in self.items
            if p.get("event") == "device.incident" and (stage is None or p["stage"] == stage)
        ]

    def clear(self) -> None:
        self.items.clear()
        self.times.clear()


@pytest.fixture
async def box(rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock) -> Box:
    b = Box()
    b.clock = clock
    rt.alerts.sender = b
    return b


async def channel(c: httpx.AsyncClient, name: str) -> int:
    r = await c.post(
        "/api/notification-channels",
        json={"name": name, "type": "webhook", "config": {"url": f"http://{name}.invalid/"}},
    )
    assert r.status_code == 201, r.text
    return int(r.json()["id"])


async def rule(c: httpx.AsyncClient, channels: list[int], **kw: Any) -> dict[str, Any]:
    body = {"name": kw.pop("name", "All"), "on_statuses": ["down", "up"], "delay_s": 0}
    body.update(kw)
    r = await c.post("/api/alert-rules", json={**body, "channel_ids": channels})
    assert r.status_code == 201, r.text
    return r.json()


async def lab(
    c: httpx.AsyncClient,
    names: tuple[str, ...] = ("Ping", "Port1", "HTTP", "Port2", "CPU"),
    **dev: Any,
) -> tuple[dict[str, Any], dict[str, int]]:
    """A device whose sensors are ping sensors in this order (the first one, lowest
    sort_order, is the reachability sensor)."""
    d = await make_device(
        c, name=dev.pop("name", "core-sw"), host=dev.pop("host", "10.0.0.2"), **dev
    )
    ids = {}
    for i, n in enumerate(names):
        s = await make_sensor(c, d["id"], "ping", name=n, sort_order=i)
        ids[n] = int(s["id"])
    return d, ids


async def feed(rt: Runtime, clock: FakeClock, sid: int, raw: CheckResult) -> None:
    await persist(rt, sid, raw, 1.0, clock.now())
    await rt.drain()


async def all_up(rt: Runtime, clock: FakeClock, ids: dict[str, int]) -> None:
    for sid in ids.values():
        await feed(rt, clock, sid, UP)


async def tick(rt: Runtime, clock: FakeClock, seconds: float) -> None:
    clock.advance(seconds)
    if rt.maintenance is not None:
        await rt.maintenance.evaluate()
    await rt.drain()


async def at(rt: Runtime, clock: FakeClock, when: datetime) -> None:
    await tick(rt, clock, (when - clock.now()).total_seconds())


async def q(rt: Runtime, sql: str, **params: Any) -> list[dict[str, Any]]:
    async with rt.sessionmaker() as session:
        return [dict(r._mapping) for r in await session.execute(text(sql), params)]  # noqa: SLF001


async def incidents(rt: Runtime) -> list[dict[str, Any]]:
    return await q(rt, "SELECT * FROM device_incidents ORDER BY id")


async def members(rt: Runtime, incident_id: int) -> dict[int, dict[str, Any]]:
    rows = await q(
        rt, "SELECT * FROM device_incident_members WHERE incident_id = :i", i=incident_id
    )
    return {int(r["sensor_id"]): r for r in rows}


async def events(rt: Runtime, kind: str) -> list[dict[str, Any]]:
    return await q(rt, "SELECT * FROM events WHERE kind = :k ORDER BY id", k=kind)


async def state(rt: Runtime, sid: int) -> list[dict[str, Any]]:
    return await q(rt, "SELECT * FROM alert_state WHERE sensor_id = :s ORDER BY rule_id", s=sid)


async def settings(c: httpx.AsyncClient, **kw: Any) -> None:
    r = await c.put("/api/settings", json=kw)
    assert r.status_code == 200, r.text
