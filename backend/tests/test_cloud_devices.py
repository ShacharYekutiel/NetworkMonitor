"""[1.11 stage I] H12: the machines and gateways of the cloud inventory in the device list
(`netmon.cloud.devices`, `GET /api/cloud/devices`, approve / reject). Over the stored inventory
only: no cloud call (the repo's fake AWS is not even started here).

- the setting `cloud_inventory_devices_enabled` OFF (default): an inventory refresh adds nothing;
- an instance → a `vm`, a NAT / transit gateway → a `router`; networks, subnets, interfaces stay
  out; no sensor is ever created;
- auto-join only when an address AND the name match one device; address only → pending
  `ip_only`; name only or two candidates → pending `ambiguous`; approve joins the chosen
  candidate, reject makes a device of its own;
- a resource gone → its device paused with one event (never deleted); back → one event, still
  paused;
- 2 000 instances in one sync."""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.cloud import devices as cdev
from netmon.runtime import Runtime
from tests.conftest import make_device, requires_db

pytestmark = requires_db

ACCT = "111122223333"
REGION = "eu-west-1"


@pytest.fixture
async def on(rt: Runtime, admin: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr(rt.cloud, "autorun", False)
    r = await admin.put("/api/settings", json={"feature_cloud_inventory_enabled": True})
    assert r.status_code == 200, r.text
    try:
        yield admin
    finally:
        await admin.put(
            "/api/settings",
            json={
                "feature_cloud_inventory_enabled": False,
                cdev.SETTING: False,
                "feature_audit_enabled": False,
            },  # fmt: skip
        )
        async with rt.sessionmaker() as s:
            for t in ("cloud_devices", "cloud_resources", "cloud_accounts"):
                await s.execute(text(f"DELETE FROM {t}"))  # noqa: S608
            await s.commit()


async def _res(rt: Runtime, rows: list[tuple[str, str, str | None, dict[str, Any]]]) -> None:
    async with rt.sessionmaker() as s:
        for rtype, rid, name, data in rows:
            await s.execute(
                text(
                    "INSERT INTO cloud_resources (account_id, location, type, resource_id, name, "
                    "state, data) VALUES (:a, :g, :t, :r, :n, 'running', CAST(:d AS jsonb))"
                ),
                {"a": ACCT, "g": REGION, "t": rtype, "r": rid, "n": name, "d": json.dumps(data)},
            )
        await s.commit()


async def _rows(rt: Runtime) -> dict[str, dict[str, Any]]:
    async with rt.sessionmaker() as s:
        res = await s.execute(text("SELECT * FROM cloud_devices ORDER BY resource_id"))
        return {r["resource_id"]: dict(r) for r in res.mappings()}


async def _sensors(rt: Runtime) -> int:
    async with rt.sessionmaker() as s:
        return int((await s.execute(text("SELECT count(*) FROM sensors"))).scalar_one())


async def test_setting_off_adds_nothing(rt: Runtime, on: httpx.AsyncClient) -> None:
    await _res(rt, [("instance", "i-1", "web-1", {"private_ips": ["10.0.1.10"]})])
    s = (await on.get("/api/settings")).json()
    assert s[cdev.SETTING] is False
    await rt.cloud._devices({"account_id": ACCT})  # noqa: SLF001 - the refresh's hook
    assert await _rows(rt) == {}
    out = (await on.get("/api/cloud/devices")).json()
    assert out["enabled"] is False and out["items"] == [] and out["pending"] == 0


async def test_kinds_matching_and_decisions(rt: Runtime, on: httpx.AsyncClient) -> None:
    r = await on.put("/api/settings", json={cdev.SETTING: True, "feature_audit_enabled": True})
    assert r.status_code == 200, r.text
    both = await make_device(on, name="web-1", host="10.0.1.10")
    ip_only = await make_device(on, name="old-name", host="10.0.1.20")
    named = await make_device(on, name="db-1", host="192.0.2.50")
    sensors = await _sensors(rt)
    await _res(rt, [
        ("instance", "i-1", "web-1", {"private_ips": ["10.0.1.10"]}),
        ("instance", "i-2", "app-2", {"private_ips": ["10.0.1.20"]}),
        ("instance", "i-3", "db-1", {"private_ips": ["10.0.1.30"]}),
        ("instance", "i-4", "batch-4", {"private_ips": ["10.0.1.40", "bad"]}),
        ("nat_gateway", "nat-1", "egress",
         {"addresses": [{"private_ip": "10.0.0.5", "public_ip": "198.51.100.7"}]}),
        ("tgw", "tgw-1", "core", {}),
        ("vpc", "vpc-1", "prod", {}),
        ("subnet", "subnet-1", "a", {}),
        ("eni", "eni-1", None, {}),
    ])  # fmt: skip
    got = await cdev.sync_account(rt, "aws", ACCT)
    assert got == {"created": 3, "joined": 1, "pending": 2, "gone": 0, "back": 0}
    rows = await _rows(rt)
    assert set(rows) == {"i-1", "i-2", "i-3", "i-4", "nat-1", "tgw-1"}  # no vpc / subnet / eni
    assert rows["i-1"]["link"] == "joined" and rows["i-1"]["device_id"] == both["id"]
    assert rows["i-2"]["link"] == "pending" and rows["i-2"]["reason"] == "ip_only"
    assert rows["i-2"]["candidates"] == [ip_only["id"]]
    assert rows["i-3"]["link"] == "pending" and rows["i-3"]["reason"] == "ambiguous"
    assert rows["i-3"]["candidates"] == [named["id"]]
    assert [str(x) for x in rows["i-4"]["ips"]] == ["10.0.1.40"]
    devs = {}
    for rid in ("i-4", "nat-1", "tgw-1"):
        assert rows[rid]["link"] == "created"
        devs[rid] = (await on.get(f"/api/devices/{rows[rid]['device_id']}")).json()
    assert devs["i-4"]["host"] == "10.0.1.40" and devs["i-4"]["name"] == "batch-4"
    kinds = {}
    async with rt.sessionmaker() as s:
        for rid, d in devs.items():
            kinds[rid] = (
                await s.execute(text("SELECT kind FROM devices WHERE id = :i"), {"i": d["id"]})
            ).scalar_one()
        group = (
            await s.execute(
                text("SELECT DISTINCT g.name FROM devices d JOIN groups g ON g.id = d.group_id "
                     "WHERE d.id = ANY(:i)"),
                {"i": [d["id"] for d in devs.values()]},
            )
        ).scalars().all()  # fmt: skip
    assert kinds == {"i-4": "vm", "nat-1": "router", "tgw-1": "router"}
    assert group == [cdev.GROUP_NAME]
    assert devs["nat-1"]["host"] == "10.0.0.5" and devs["tgw-1"]["host"] == "tgw-1"
    assert await _sensors(rt) == sensors  # nothing is monitored by itself
    # the list and the decisions
    out = (await on.get("/api/cloud/devices", params={"link": "pending"})).json()
    assert out["pending"] == 2 and [i["resource_id"] for i in out["items"]] == ["i-2", "i-3"]
    assert out["items"][0]["candidates"] == [{"id": ip_only["id"], "name": "old-name"}]
    assert out["items"][0]["kind"] == "vm"
    i2, i3 = rows["i-2"]["id"], rows["i-3"]["id"]
    r = await on.post(f"/api/cloud/devices/{i2}/approve", json={"device_id": named["id"]})
    assert r.status_code == 422  # not a candidate
    r = await on.post(f"/api/cloud/devices/{i2}/approve", json={"device_id": ip_only["id"]})
    assert r.status_code == 200, r.text
    assert r.json()["link"] == "joined" and r.json()["device_id"] == ip_only["id"]
    assert r.json()["decided_by"] == "admin"
    r = await on.post(f"/api/cloud/devices/{i2}/approve", json={"device_id": ip_only["id"]})
    assert r.status_code == 409
    r = await on.post(f"/api/cloud/devices/{i3}/reject")
    assert r.status_code == 200, r.text
    assert r.json()["link"] == "created" and r.json()["device_id"] not in (named["id"], None)
    assert await _sensors(rt) == sensors
    # a second sync changes nothing
    assert await cdev.sync_account(rt, "aws", ACCT) == dict.fromkeys(
        ("created", "joined", "pending", "gone", "back"), 0
    )
    # both decisions are audited
    async with rt.sessionmaker() as s:
        audit = (
            await s.execute(text("SELECT action FROM audit_log WHERE action LIKE 'cloud_device.%' "
                                 "ORDER BY id"))
        ).scalars().all()  # fmt: skip
    assert audit == ["cloud_device.approve", "cloud_device.reject"]


async def test_gone_pauses_back_keeps_paused(rt: Runtime, on: httpx.AsyncClient) -> None:
    await on.put("/api/settings", json={cdev.SETTING: True})
    await _res(rt, [("instance", "i-9", "lone", {"private_ips": ["10.9.9.9"]})])
    await cdev.sync_account(rt, "aws", ACCT)
    did = (await _rows(rt))["i-9"]["device_id"]
    async with rt.sessionmaker() as s:
        await s.execute(text("UPDATE cloud_resources SET deleted_at = now()"))
        await s.commit()
    got = await cdev.sync_account(rt, "aws", ACCT)
    assert got["gone"] == 1
    d = (await on.get(f"/api/devices/{did}")).json()
    assert d["enabled"] is False  # paused, not deleted
    assert (await _rows(rt))["i-9"]["gone_at"] is not None
    assert (await cdev.sync_account(rt, "aws", ACCT))["gone"] == 0  # one event only
    async with rt.sessionmaker() as s:
        await s.execute(text("UPDATE cloud_resources SET deleted_at = NULL"))
        await s.commit()
    assert (await cdev.sync_account(rt, "aws", ACCT))["back"] == 1
    assert (await on.get(f"/api/devices/{did}")).json()["enabled"] is False
    async with rt.sessionmaker() as s:
        msgs = (
            await s.execute(text("SELECT message FROM events WHERE device_id = :d ORDER BY id"),
                            {"d": did})
        ).scalars().all()  # fmt: skip
    assert len(msgs) == 2 and "no longer in the inventory" in msgs[0] and "is back" in msgs[1]


async def test_two_thousand_instances(rt: Runtime, on: httpx.AsyncClient) -> None:
    await on.put("/api/settings", json={cdev.SETTING: True})
    rows = [
        ("instance", f"i-{n:05d}", f"vm-{n}", {"private_ips": [f"10.{n // 250}.{n % 250}.10"]})
        for n in range(2000)
    ]
    await _res(rt, rows)
    t0 = time.monotonic()
    got = await cdev.sync_account(rt, "aws", ACCT)
    took = time.monotonic() - t0
    assert got["created"] == 2000
    assert took < 120, took  # generous for CI; a few seconds locally
    out = (await on.get("/api/cloud/devices", params={"page_size": 50})).json()
    assert out["total"] == 2000 and len(out["items"]) == 50


async def test_off_feature_is_409(admin: httpx.AsyncClient) -> None:
    r = await admin.get("/api/cloud/devices")
    assert r.status_code == 409 and r.json()["error"]["details"] == [{"feature": "cloud_inventory"}]


def test_addresses() -> None:
    assert cdev.addresses("instance", {"private_ips": ["10.0.0.1", "10.0.0.1", "x"]}) == [
        "10.0.0.1"
    ]
    assert cdev.addresses("nat_gateway", {"addresses": [{"private_ip": "10.0.0.2"}]}) == [
        "10.0.0.2"
    ]
    assert cdev.addresses("tgw", None) == []


# ---------------------------------------------------------------- [1.11] states that count as gone
async def _set_state(rt: Runtime, rid: str, state: str) -> None:
    async with rt.sessionmaker() as s:
        await s.execute(
            text("UPDATE cloud_resources SET state = :s WHERE resource_id = :r"),
            {"s": state, "r": rid},
        )
        await s.commit()


async def _device_count(rt: Runtime) -> int:
    async with rt.sessionmaker() as s:
        return int((await s.execute(text("SELECT count(*) FROM devices"))).scalar_one())


GONE_CASES = [
    ("instance", "i-g", "running", {"private_ips": ["10.7.7.7"]}, "shutting-down"),
    ("instance", "i-g", "running", {"private_ips": ["10.7.7.7"]}, "terminated"),
    ("nat_gateway", "nat-g", "available", {"addresses": [{"private_ip": "10.7.7.7"}]}, "deleting"),
    ("nat_gateway", "nat-g", "available", {"addresses": [{"private_ip": "10.7.7.7"}]}, "deleted"),
    ("nat_gateway", "nat-g", "available", {"addresses": [{"private_ip": "10.7.7.7"}]}, "failed"),
    ("tgw", "tgw-g", "available", {}, "deleting"),
    ("tgw", "tgw-g", "available", {}, "deleted"),
    ("vpn_connection", "vpn-g", "available",
     {"tunnels": [{"outside_ip": "198.51.100.77", "status": "UP"}]}, "deleted"),
]  # fmt: skip


@pytest.mark.parametrize("rtype, rid, live, data, gone", GONE_CASES)
async def test_gone_state_creates_nothing_and_pauses_a_linked_device(
    rt: Runtime, on: httpx.AsyncClient, rtype: str, rid: str, live: str, data: dict[str, Any],
    gone: str,
) -> None:  # fmt: skip
    await on.put("/api/settings", json={cdev.SETTING: True})
    # a device that would match on address and name: a resource in a gone state joins nothing
    # (a transit gateway has no address: it would get a device of its own)
    ips = cdev.addresses(rtype, data)
    if ips:
        await make_device(on, name="gone-res", host=ips[0])
    await _res(rt, [(rtype, rid, "gone-res", data)])
    await _set_state(rt, rid, gone)
    devices = await _device_count(rt)
    got = await cdev.sync_account(rt, "aws", ACCT)
    assert got == dict.fromkeys(("created", "joined", "pending", "gone", "back"), 0)
    assert await _rows(rt) == {} and await _device_count(rt) == devices
    # live: linked; then the gone state: its device paused with one event, never deleted
    await _set_state(rt, rid, live)
    assert (await cdev.sync_account(rt, "aws", ACCT))["joined" if ips else "created"] == 1
    did = (await _rows(rt))[rid]["device_id"]
    await _set_state(rt, rid, gone)
    assert (await cdev.sync_account(rt, "aws", ACCT))["gone"] == 1
    assert (await cdev.sync_account(rt, "aws", ACCT))["gone"] == 0  # one event only
    d = (await on.get(f"/api/devices/{did}")).json()
    assert d["enabled"] is False
    assert (await _rows(rt))[rid]["gone_at"] is not None
    async with rt.sessionmaker() as s:
        msgs = (
            await s.execute(text("SELECT message FROM events WHERE device_id = :d"), {"d": did})
        ).scalars().all()  # fmt: skip
    assert len(msgs) == 1 and "no longer in the inventory" in msgs[0]


async def test_stopped_instance_keeps_its_device(rt: Runtime, on: httpx.AsyncClient) -> None:
    await on.put("/api/settings", json={cdev.SETTING: True})
    await _res(rt, [("instance", "i-s", "sleeper", {"private_ips": ["10.8.8.8"]})])
    await _set_state(rt, "i-s", "stopped")
    assert (await cdev.sync_account(rt, "aws", ACCT))["created"] == 1
    did = (await _rows(rt))["i-s"]["device_id"]
    assert (await cdev.sync_account(rt, "aws", ACCT))["gone"] == 0
    assert (await on.get(f"/api/devices/{did}")).json()["enabled"] is True
    assert (await _rows(rt))["i-s"]["gone_at"] is None


def test_gone_states_are_the_aws_api_values() -> None:
    assert cdev.GONE_STATES["aws"] == {
        "instance": {"shutting-down", "terminated"},
        "nat_gateway": {"deleting", "deleted", "failed"},
        "tgw": {"deleting", "deleted"},
        "vpn_connection": {"deleted"},
    }
    assert "stopped" not in cdev.GONE_STATES["aws"]["instance"]


# ---------------------------------------------------------------- [1.11 cloud fixes]
class _Sent:
    """The alert engine's sender: records (channel, payload)."""

    def __init__(self) -> None:
        self.items: list[tuple[str, dict[str, Any]]] = []

    async def __call__(self, channel, payload, smtp, lang):  # type: ignore[no-untyped-def]
        self.items.append((channel["name"], payload))


async def _alerting(rt: Runtime, c: httpx.AsyncClient) -> _Sent:
    sent = _Sent()
    rt.alerts.sender = sent
    r = await c.post(
        "/api/notification-channels",
        json={"name": "ops", "type": "webhook", "config": {"url": "http://ops.invalid/"}},
    )
    assert r.status_code == 201, r.text
    r = await c.post(
        "/api/alert-rules",
        json={"name": "All", "on_statuses": ["down", "up"], "delay_s": 0,
              "channel_ids": [r.json()["id"]]},
    )  # fmt: skip
    assert r.status_code == 201, r.text
    return sent


async def _state_sensor(c: httpx.AsyncClient, device_id: int, rtype: str, rid: str) -> int:
    r = await c.post(
        "/api/sensors",
        json={"device_id": device_id, "type": "cloud_resource_state", "name": f"{rid} state",
              "interval_s": 300,
              "config": {"provider": "aws", "resource_type": rtype, "account_id": ACCT,
                         "resource_id": rid}},
    )  # fmt: skip
    assert r.status_code == 201, r.text
    return int(r.json()["id"])


async def _sensor(c: httpx.AsyncClient, sid: int) -> dict[str, Any]:
    return (await c.get(f"/api/sensors/{sid}")).json()


@pytest.mark.parametrize("how", ["deleted_state", "missing"])
async def test_a_deleted_resource_raises_an_alert(
    rt: Runtime, on: httpx.AsyncClient, how: str
) -> None:
    """[1.11 cloud fixes] A: a NAT gateway is deleted (AWS still lists it as `deleted`, or it is
    gone from the inventory) → its resource-state sensor goes down at once with a clear message,
    the alert rule fires, the status counts show it, and its device stays active (a paused device
    would hide the down)."""
    await on.put("/api/settings", json={cdev.SETTING: True})
    sent = await _alerting(rt, on)
    data = {"addresses": [{"private_ip": "10.0.0.5", "public_ip": "198.51.100.7"}]}
    await _res(rt, [("nat_gateway", "nat-1", "egress", data)])
    await _set_state(rt, "nat-1", "available")
    assert (await cdev.sync_account(rt, "aws", ACCT))["created"] == 1
    did = (await _rows(rt))["nat-1"]["device_id"]
    sid = await _state_sensor(on, did, "nat_gateway", "nat-1")
    r = await on.post(f"/api/sensors/{sid}/run")
    assert r.json()["status"] == "up", r.text
    await rt.drain()
    sent.items.clear()
    before = (await on.get("/api/dashboard")).json()["sensor_counts"]["down"]
    # the deletion
    if how == "deleted_state":
        await _set_state(rt, "nat-1", "deleted")
        want = "egress (nat-1): deleted (deleted or being deleted in cloud account 111122223333)"
    else:
        async with rt.sessionmaker() as s:
            await s.execute(text("UPDATE cloud_resources SET deleted_at = now()"))
            await s.commit()
        want = "egress (nat-1) was deleted: no longer in cloud account 111122223333"
    assert (await cdev.sync_account(rt, "aws", ACCT))["gone"] == 1
    await rt.drain()
    s = await _sensor(on, sid)
    assert s["status"] == "down" and s["status_message"] == want
    downs = [p for _, p in sent.items if p.get("new_status") == "down"]
    assert len(downs) == 1 and downs[0]["sensor"]["id"] == sid and downs[0]["message"] == want
    dash = (await on.get("/api/dashboard")).json()
    assert dash["sensor_counts"]["down"] == before + 1
    d = (await on.get(f"/api/devices/{did}")).json()
    assert d["enabled"] is True  # kept active: its down stands and stays visible
    async with rt.sessionmaker() as ss:
        msgs = (
            await ss.execute(
                text("SELECT message FROM events WHERE kind = 'system' AND device_id = :d"),
                {"d": did},
            )
        ).scalars().all()  # fmt: skip
    assert msgs == [
        "Cloud nat_gateway nat-1 is no longer in the inventory (deleted or not found in the "
        "cloud account); its device stays active so that its sensors show it"
    ]
    # the event in Hebrew for the Hebrew UI: [1.11 F] its message code (netmon/cloud/texts.py)
    ev = [e for e in (await on.get("/api/events", params={"device_id": did})).json()["items"]
          if e["kind"] == "system"]  # fmt: skip
    assert ev and ev[0]["message_code"] == {
        "code": "cloud_gone_kept", "params": {"cloud_type": "nat_gateway", "id": "nat-1"},
    }  # fmt: skip
    # it comes back: the sensor recovers at once, one event
    async with rt.sessionmaker() as ss:
        await ss.execute(text("UPDATE cloud_resources SET deleted_at = NULL, state = 'available'"))
        await ss.commit()
    assert (await cdev.sync_account(rt, "aws", ACCT))["back"] == 1
    await rt.drain()
    assert (await _sensor(on, sid))["status"] == "up"


async def test_a_sensor_on_another_device_goes_down_too(rt: Runtime, on: httpx.AsyncClient) -> None:
    """The watching sensor sits on a device of its own (not the cloud device): it is checked at
    once too; the cloud device without a sensor is paused as before."""
    await on.put("/api/settings", json={cdev.SETTING: True})
    await _res(rt, [("tgw", "tgw-1", "core", {})])
    await _set_state(rt, "tgw-1", "available")
    await cdev.sync_account(rt, "aws", ACCT)
    cloud_dev = (await _rows(rt))["tgw-1"]["device_id"]
    other = await make_device(on, name="core-router", host="192.0.2.1")
    sid = await _state_sensor(on, other["id"], "tgw", "tgw-1")
    assert (await on.post(f"/api/sensors/{sid}/run")).json()["status"] == "up"
    await _set_state(rt, "tgw-1", "deleting")
    assert (await cdev.sync_account(rt, "aws", ACCT))["gone"] == 1
    await rt.drain()
    s = await _sensor(on, sid)
    assert s["status"] == "down" and "deleted or being deleted" in s["status_message"]
    assert (await on.get(f"/api/devices/{cloud_dev}")).json()["enabled"] is False
    assert (await on.get(f"/api/devices/{other['id']}")).json()["enabled"] is True


async def test_name_only_match_has_its_one_candidate(rt: Runtime, on: httpx.AsyncClient) -> None:
    """[1.11 cloud fixes] B: a name-only match waits with its one candidate (the UI says "Only
    the name matches"); two name matches have two."""
    await on.put("/api/settings", json={cdev.SETTING: True})
    one = await make_device(on, name="solo", host="192.0.2.10")
    await make_device(on, name="twin", host="192.0.2.11")
    await make_device(on, name="TWIN", host="192.0.2.12")
    await _res(rt, [
        ("instance", "i-a", "solo", {"private_ips": ["10.1.1.1"]}),
        ("instance", "i-b", "twin", {"private_ips": ["10.1.1.2"]}),
    ])  # fmt: skip
    await cdev.sync_account(rt, "aws", ACCT)
    out = {d["resource_id"]: d for d in (await on.get("/api/cloud/devices")).json()["items"]}
    assert out["i-a"]["reason"] == "ambiguous"
    assert [c["id"] for c in out["i-a"]["candidates"]] == [one["id"]]
    assert len(out["i-b"]["candidates"]) == 2


async def test_turning_the_setting_on_refreshes_now(
    rt: Runtime, on: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[1.11 cloud fixes] C: OFF → ON queues a refresh of every enabled account (the "refresh
    now" queue) and wakes the collector; ON → ON and ON → OFF queue nothing."""
    async with rt.sessionmaker() as s:
        for acct, en in (("111122223333", True), ("444455556666", False)):
            await s.execute(
                text("INSERT INTO cloud_accounts (account_id, name, regions, enabled) "
                     "VALUES (:a, :a, :r, :e)"),
                {"a": acct, "r": [REGION], "e": en},
            )  # fmt: skip
        ids = dict((await s.execute(text("SELECT account_id, id FROM cloud_accounts"))).all())
        await s.commit()

    passes: list[int] = []

    async def no_pass() -> None:  # the loop wakes but must not run the queued refresh here
        passes.append(1)

    monkeypatch.setattr(rt.cloud, "tick", no_pass)
    rt.cloud.requested.clear()
    await asyncio.sleep(0.05)  # the loop is waiting (up to TICK_S) again
    passes.clear()
    assert (await on.put("/api/settings", json={cdev.SETTING: True})).status_code == 200
    assert rt.cloud.requested == {ids["111122223333"]}
    for _ in range(100):  # woken now, not after TICK_S (30 s)
        if passes:
            break
        await asyncio.sleep(0.02)
    assert passes
    st = (await on.get("/api/cloud/status")).json()
    queued = {a["account_id"]: a["queued"] for a in st["accounts"]}
    assert queued == {"111122223333": True, "444455556666": False}
    rt.cloud.requested.clear()
    assert (await on.put("/api/settings", json={cdev.SETTING: True})).status_code == 200
    assert (await on.put("/api/settings", json={cdev.SETTING: False})).status_code == 200
    assert rt.cloud.requested == set()


async def test_device_links_on_the_device_page(rt: Runtime, on: httpx.AsyncClient) -> None:
    """[1.11 cloud fixes] D: GET /api/cloud/device-links/{id}: the linked resource (provider,
    type, id, account with its name, region, last seen, gone); empty for another device."""
    await on.put("/api/settings", json={cdev.SETTING: True})
    async with rt.sessionmaker() as s:
        await s.execute(
            text("INSERT INTO cloud_accounts (account_id, name, regions) VALUES (:a, 'Prod', :r)"),
            {"a": ACCT, "r": [REGION]},
        )
        await s.commit()
    await _res(rt, [("instance", "i-l", "linked", {"private_ips": ["10.7.7.7"]})])
    await cdev.sync_account(rt, "aws", ACCT)
    did = (await _rows(rt))["i-l"]["device_id"]
    items = (await on.get(f"/api/cloud/device-links/{did}")).json()["items"]
    assert len(items) == 1
    it = items[0]
    assert {k: it[k] for k in ("provider", "account_id", "account_name", "location", "type",
                               "resource_id", "name", "link", "gone")} == {
        "provider": "aws", "account_id": ACCT, "account_name": "Prod", "location": REGION,
        "type": "instance", "resource_id": "i-l", "name": "linked", "link": "created",
        "gone": False,
    }  # fmt: skip
    assert it["last_seen"] and it["first_seen"]
    other = await make_device(on, name="plain", host="192.0.2.99")
    assert (await on.get(f"/api/cloud/device-links/{other['id']}")).json() == {"items": []}
