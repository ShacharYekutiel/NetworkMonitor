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
