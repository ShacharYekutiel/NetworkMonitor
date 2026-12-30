"""[1.10 NET-251] Find across the system by IP finds a device monitored by NAME: its ping check
records the address it resolved the name to (the ping sensor's `state`; the check's own
resolution, no lookup of its own) and `GET /api/search/objects?q=<ip>` matches it, only while
that name is still the device's host. IP hosts, name searches and the answer's shape are as
before (no new field)."""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.models import Device, Sensor
from netmon.poller import processor
from netmon.poller.checks import ping as ping_check
from netmon.poller.types import CheckContext
from netmon.runtime import Runtime
from netmon.services.sensors import build_context
from tests.conftest import make_device, make_sensor, requires_db
from tests.test_find_objects import URL, _features


# ================================================================ pure
def test_resolved_state_only_for_a_name() -> None:
    rs = ping_check.resolved_state
    assert rs("app01.example.test", "192.0.2.7") == {
        "resolved_address": "192.0.2.7",
        "resolved_from": "app01.example.test",
    }
    assert rs("app01.example.test", "2001:DB8:0::1") == {
        "resolved_address": "2001:db8::1",  # normalized as the search parses its query
        "resolved_from": "app01.example.test",
    }
    assert rs("192.0.2.7", "192.0.2.7") is None  # an IP host: nothing to record
    assert rs("2001:db8::1", "2001:db8::1") is None
    assert rs("app01.example.test", None) is None  # unknown: the last one stays
    assert rs("app01.example.test", "app01.example.test") is None  # not an address


def test_system_ping_output_gives_the_resolved_address() -> None:
    linux = "PING app01.example.test (192.0.2.7) 56(84) bytes of data.\n64 bytes from ..."
    assert ping_check.parse_ping_address(linux) == "192.0.2.7"
    linux6 = "PING app01.example.test(2001:db8::7 (2001:db8::7)) 56 data bytes\n"
    assert ping_check.parse_ping_address(linux6) == "2001:db8::7"
    windows = "\r\nPinging app01.example.test [192.0.2.7] with 32 bytes of data:\r\n"
    assert ping_check.parse_ping_address(windows) == "192.0.2.7"
    assert ping_check.parse_ping_address("Request timed out.\n") is None


async def test_ping_check_reports_the_address_it_pinged(monkeypatch: pytest.MonkeyPatch) -> None:
    import icmplib

    asked: list[str] = []

    async def resolved(address: str, count: int = 4, **kw: Any) -> Any:
        asked.append(address)  # icmplib resolves the name itself, once per check
        return icmplib.Host("192.0.2.7", count, [1.0] * count)

    monkeypatch.setattr(icmplib, "async_ping", resolved)
    monkeypatch.setattr(ping_check, "_mode", None)
    ctx = CheckContext(1, "ping", {"count": 2, "timeout_ms": 200}, "app01.example.test", {})
    r = await ping_check.run(ctx)
    assert r.ok and asked == ["app01.example.test"]
    assert r.new_state == {"resolved_address": "192.0.2.7", "resolved_from": "app01.example.test"}
    ctx = CheckContext(1, "ping", {"count": 2, "timeout_ms": 200}, "192.0.2.8", {})
    assert (await ping_check.run(ctx)).new_state is None
    monkeypatch.setattr(ping_check, "_mode", None)


# ================================================================ the search
async def _poll(rt: Runtime, sensor_id: int) -> None:
    async with rt.sessionmaker() as s:
        sensor = await s.get(Sensor, sensor_id)
        assert sensor is not None
        device = await s.get(Device, sensor.device_id)
        assert device is not None
        ctx = await build_context(s, sensor, device)
    raw, ms, at = await processor.execute_check(ctx)
    assert raw.ok, raw.message
    await processor.persist(rt, sensor_id, raw, ms, at)


@requires_db
async def test_ip_finds_a_device_monitored_by_name(
    rt: Runtime,
    admin: httpx.AsyncClient,
    viewer: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import icmplib

    async def resolved(address: str, count: int = 4, **kw: Any) -> Any:
        ip = "192.0.2.7" if address == "app01.example.test" else address
        return icmplib.Host(ip, count, [1.0] * count)

    monkeypatch.setattr(icmplib, "async_ping", resolved)
    monkeypatch.setattr(ping_check, "_mode", None)
    named = await make_device(admin, name="app01", host="app01.example.test")
    by_ip = await make_device(admin, name="app01-ilo", host="192.0.2.7")
    other = await make_device(admin, name="db01", host="db01.example.test")
    sensor = await make_sensor(admin, named["id"], "ping", {"count": 1, "timeout_ms": 200})
    await make_sensor(admin, other["id"], "ping", {"count": 1, "timeout_ms": 200})

    async def found(q: str) -> list[dict[str, Any]]:
        r = await viewer.get(URL, params={"q": q})
        assert r.status_code == 200, r.text
        return r.json()["parts"]["devices"]["items"]

    from netmon.infra.bindings import service as svc

    try:
        # [1.11 stage D] no area toggle any more: the device part answers while infrastructure
        # is in use (or `cloud_inventory` is ON); here infrastructure is in use, AWS OFF
        _features(rt)
        monkeypatch.setattr(svc, "infra_in_use", lambda _rt: True)
        assert [d["id"] for d in await found("192.0.2.7")] == [by_ip["id"]]  # not polled yet
        await _poll(rt, sensor["id"])
        async with rt.sessionmaker() as s:
            st = (
                await s.execute(
                    text("SELECT state FROM sensors WHERE id = :i"), {"i": sensor["id"]}
                )
            ).scalar_one()
        assert st == {"resolved_address": "192.0.2.7", "resolved_from": "app01.example.test"}
        items = await found("192.0.2.7")
        assert [d["id"] for d in items] == [named["id"], by_ip["id"]]  # by name, then id
        # the answer's shape is unchanged (no match-reason field): the device as it is
        assert set(items[0]) == {"id", "name", "host", "group_name", "windows_server", "os"}
        assert items[0]["host"] == "app01.example.test"
        assert await found("192.0.2.70") == []  # exact, never a prefix
        # a name search is as before (the address is not a name)
        assert [d["id"] for d in await found("app01")] == [named["id"], by_ip["id"]]
        assert await found("192.0.2.7x") == []
        # another host: the recorded address no longer counts until the next check
        r = await admin.patch(f"/api/devices/{named['id']}", json={"host": "app02.example.test"})
        assert r.status_code == 200, r.text
        assert [d["id"] for d in await found("192.0.2.7")] == [by_ip["id"]]
    finally:
        _features(rt)
        monkeypatch.setattr(ping_check, "_mode", None)
