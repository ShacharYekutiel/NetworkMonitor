"""[1.10 M8, 1.11 stage I] The `cloud_resource_state` sensor (1.10 `aws_tgw_attachment`,
architecture § 15.2.7): state from the stored
inventory, no AWS call. While `cloud_inventory` is OFF the type does not exist for the API (the
sensor-type list is exactly today's, create / test answer 409) and an existing sensor reports a
clear "inventory is OFF" warning — never an error, never an AWS request."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.aws import transport as tp
from netmon.cloud import sensor as aws_sensor
from netmon.poller.types import CheckContext
from netmon.runtime import Runtime
from tests.cloud_fake import Fake
from tests.conftest import make_device, requires_db

pytestmark = requires_db

ACCT = "111122223333"
REGION = "eu-west-1"
ATT = "tgw-attach-0abc"
# GET /api/sensor-types with every feature OFF before 1.10 (16 network types), exactly
TODAY = [
    "ping", "snmp_system", "snmp_cpu", "snmp_memory", "snmp_interface", "http", "tcp_port",
    "dns", "snmp_custom", "snmp_disk", "snmp_walk_count", "trap", "syslog", "port_flap",
    "config_backup", "new_mac",
]  # fmt: skip


async def _feature(c: httpx.AsyncClient, on: bool) -> None:
    r = await c.put("/api/settings", json={"feature_cloud_inventory_enabled": on})
    assert r.status_code == 200, r.text


@pytest.fixture
async def on(rt: Runtime, admin: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr(rt.cloud, "autorun", False)
    await _feature(admin, True)
    try:
        yield admin
    finally:
        await _feature(admin, False)
        async with rt.sessionmaker() as s:
            await s.execute(text("DELETE FROM cloud_resources"))
            await s.execute(text("DELETE FROM cloud_accounts"))
            await s.commit()


async def _put_attachment(
    rt: Runtime, state: str, *, deleted: bool = False, errors: dict[str, str] | None = None
) -> None:
    async with rt.sessionmaker() as s:
        await s.execute(text("DELETE FROM cloud_resources"))
        await s.execute(text("DELETE FROM cloud_accounts"))
        await s.execute(
            text(
                "INSERT INTO cloud_resources (account_id, location, type, resource_id, name, "
                "state, "
                "deleted_at) VALUES (:a, :r, 'tgw_attachment', :i, 'to-onprem', :s, "
                + ("now()" if deleted else "NULL")
                + ")"
            ),
            {"a": ACCT, "r": REGION, "i": ATT, "s": state},
        )
        status = {"regions": {REGION: {"ok": not errors, "errors": errors or {},
                                       "truncated": []}}}  # fmt: skip
        await s.execute(
            text(
                "INSERT INTO cloud_accounts (account_id, name, regions, status) "
                "VALUES (:a, 'Prod', :regs, CAST(:st AS jsonb))"
            ),
            {"a": ACCT, "regs": [REGION], "st": json.dumps(status)},
        )
        await s.commit()


def _ctx(**cfg: Any) -> CheckContext:
    return CheckContext(
        None,
        "cloud_resource_state",
        {
            "provider": "aws",
            "resource_type": "tgw_attachment",
            "account_id": ACCT,
            "resource_id": ATT,
            **cfg,
        },
        "",
        {},
    )


# ---------------------------------------------------------------- the type while OFF
async def test_sensor_types_list_is_today_s_while_off(admin: httpx.AsyncClient) -> None:
    await _feature(admin, False)
    items = (await admin.get("/api/sensor-types")).json()["items"]
    assert [i["type"] for i in items] == TODAY


async def test_create_and_test_refused_while_off(admin: httpx.AsyncClient) -> None:
    await _feature(admin, False)
    d = await make_device(admin)
    body = {"device_id": d["id"], "type": "cloud_resource_state",
            "config": {"provider": "aws", "resource_type": "tgw_attachment", "account_id": ACCT,
           "resource_id": ATT}}  # fmt: skip
    r = await admin.post("/api/sensors", json=body)
    assert r.status_code == 409 and r.json()["error"]["code"] == "feature_disabled", r.text
    assert r.json()["error"]["details"] == [{"feature": "cloud_inventory"}]
    r = await admin.post("/api/sensors/test", json={"type": "cloud_resource_state",
                                                     "config": body["config"]})  # fmt: skip
    assert r.status_code == 409


async def test_listed_and_created_while_on(rt: Runtime, on: httpx.AsyncClient) -> None:
    items = (await on.get("/api/sensor-types")).json()["items"]
    types = [i["type"] for i in items]
    assert types == [*TODAY, "cloud_resource_state"]
    t = next(i for i in items if i["type"] == "cloud_resource_state")
    assert [f["key"] for f in t["config_fields"]] == [
        "provider", "resource_type", "account_id", "resource_id", "location"
    ]  # fmt: skip
    assert t["primary_channel"] == "available" and "binding_only" not in t
    d = await make_device(on)
    r = await on.post("/api/sensors", json={"device_id": d["id"], "type": "cloud_resource_state",
                                            "config": {"account_id": ACCT}})  # fmt: skip
    assert r.status_code == 422  # resource_id required
    await _put_attachment(rt, "available")
    cfg = {
        "provider": "aws",
        "resource_type": "tgw_attachment",
        "account_id": ACCT,
        "resource_id": ATT,
    }
    body = {"type": "cloud_resource_state", "device_id": d["id"], "config": cfg}
    r = await on.post("/api/sensors/test", json=body)
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["status"] == "up" and "to-onprem" in res["message"], res


# ---------------------------------------------------------------- the check
async def test_available_is_up(rt: Runtime, on: Any) -> None:
    await _put_attachment(rt, "available")
    r = await aws_sensor.run(_ctx())
    assert r.ok and r.values == {"available": 1.0} and r.status_override is None
    assert r.message == f"to-onprem ({ATT}): available"
    r = await aws_sensor.run(_ctx(location=REGION))
    assert r.ok
    r = await aws_sensor.run(_ctx(location="us-east-1"))  # another region: not there
    assert not r.ok and r.message == f"{ATT} was not found in cloud account {ACCT}"


@pytest.mark.parametrize("state", ["pending", "modifying", "failed", "rejected"])
async def test_any_other_state_is_down_with_the_state(rt: Runtime, on: Any, state: str) -> None:
    await _put_attachment(rt, state)
    r = await aws_sensor.run(_ctx())
    assert not r.ok and r.values == {"available": 0.0}
    assert r.message == f"to-onprem ({ATT}): {state}"


@pytest.mark.parametrize("state", ["deleting", "deleted"])
async def test_a_going_away_state_says_deleted(rt: Runtime, on: Any, state: str) -> None:
    """[1.11 cloud fixes] A: still listed while being deleted → down, and the message says so."""
    await _put_attachment(rt, state)
    r = await aws_sensor.run(_ctx())
    assert not r.ok and r.values == {"available": 0.0}
    assert r.message == (
        f"to-onprem ({ATT}): {state} (deleted or being deleted in cloud account {ACCT})"
    )


async def test_missing_or_deleted_is_down(rt: Runtime, on: Any) -> None:
    await _put_attachment(rt, "available", deleted=True)
    r = await aws_sensor.run(_ctx())
    assert not r.ok and r.values == {"available": 0.0}
    assert r.message == f"to-onprem ({ATT}) was deleted: no longer in cloud account {ACCT}"
    r = await aws_sensor.run(_ctx(resource_id="tgw-attach-nope"))
    assert not r.ok and r.message == f"tgw-attach-nope was not found in cloud account {ACCT}"


async def test_a_failed_refresh_makes_it_a_warning(rt: Runtime, on: Any) -> None:
    await _put_attachment(
        rt, "available",
        errors={"ec2:DescribeTransitGatewayAttachments": "UnauthorizedOperation"},
    )  # fmt: skip
    r = await aws_sensor.run(_ctx())
    assert r.ok and r.status_override == "warning" and "may be out of date" in r.message


async def test_existing_sensor_when_turned_off_reports_off_and_calls_nothing(
    rt: Runtime, admin: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A sensor created while ON keeps existing after the feature is turned OFF: its check says
    so as a warning (not an error) and no request reaches AWS."""
    fake = Fake(ACCT)
    tp.set_transport_factory(fake.transport)
    monkeypatch.setattr(rt.cloud, "autorun", False)
    try:
        await _feature(admin, True)
        await _put_attachment(rt, "available")
        d = await make_device(admin)
        r = await admin.post("/api/sensors", json={
            "device_id": d["id"], "type": "cloud_resource_state",
            "config": {"provider": "aws", "resource_type": "tgw_attachment", "account_id": ACCT,
           "resource_id": ATT}})  # fmt: skip
        assert r.status_code == 201, r.text
        sid = r.json()["id"]
        await _feature(admin, False)
        res = await aws_sensor.run(_ctx())
        assert res.ok and res.status_override == "warning"
        assert res.message == "The cloud inventory is OFF: no state to show"
        # the sensor itself is still there and readable
        assert (await admin.get(f"/api/sensors/{sid}")).status_code == 200
        assert fake.calls == []  # no AWS request at all
    finally:
        tp.set_transport_factory(None)
        await _feature(admin, False)
        async with rt.sessionmaker() as s:
            await s.execute(text("DELETE FROM sensors WHERE type = 'cloud_resource_state'"))
            await s.execute(text("DELETE FROM cloud_resources"))
            await s.execute(text("DELETE FROM cloud_accounts"))
            await s.commit()


async def test_existing_sensor_editable_while_off_type_never_changes(
    rt: Runtime, admin: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """While OFF an existing sensor of the type can still be renamed, switched off and deleted
    (an admin clears them before a downgrade); the type of no sensor can become it."""
    monkeypatch.setattr(rt.cloud, "autorun", False)
    try:
        await _feature(admin, True)
        d = await make_device(admin)
        cfg = {
            "provider": "aws",
            "resource_type": "tgw_attachment",
            "account_id": ACCT,
            "resource_id": ATT,
        }
        body = {"device_id": d["id"], "type": "cloud_resource_state", "config": cfg}
        r = await admin.post("/api/sensors", json=body)
        sid = r.json()["id"]
        r = await admin.post("/api/sensors", json={"device_id": d["id"], "type": "ping"})
        ping = r.json()["id"]
        await _feature(admin, False)
        r = await admin.patch(f"/api/sensors/{sid}", json={"name": "renamed", "enabled": False})
        assert r.status_code == 200, r.text
        r = await admin.patch(f"/api/sensors/{sid}", json={"config": {**cfg, "location": REGION}})
        assert r.status_code == 200, r.text
        r = await admin.patch(f"/api/sensors/{ping}", json={"type": "cloud_resource_state"})
        assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_sensor_type"
        assert (await admin.delete(f"/api/sensors/{sid}")).status_code == 204
    finally:
        await _feature(admin, False)
        async with rt.sessionmaker() as s:
            await s.execute(text("DELETE FROM sensors WHERE type = 'cloud_resource_state'"))
            await s.commit()


def test_templates_never_create_the_type() -> None:
    from netmon.templates.library import TemplateError, _sensor_entry

    with pytest.raises(TemplateError, match="unknown sensor type"):
        _sensor_entry(
            {"kind": "sensor", "type": "cloud_resource_state", "name": "x",
             "config": {"provider": "aws", "resource_type": "tgw_attachment", "account_id": ACCT,
           "resource_id": ATT}},
            "sensors[0]",
        )  # fmt: skip


async def test_other_resource_types_use_their_own_up_state(rt: Runtime, on: Any) -> None:
    """[1.11 stage I] One sensor for every resource with a state: an instance is up while
    `running`, a NAT gateway while `available`; an unknown type is down with a clear message."""
    async with rt.sessionmaker() as s:
        await s.execute(text("DELETE FROM cloud_resources"))
        for rtype, rid, state in (("instance", "i-1", "running"), ("instance", "i-2", "stopped"),
                                  ("nat_gateway", "nat-1", "available")):  # fmt: skip
            await s.execute(
                text(
                    "INSERT INTO cloud_resources (account_id, location, type, resource_id, "
                    "state) VALUES (:a, :g, :t, :r, :s)"
                ),
                {"a": ACCT, "g": REGION, "t": rtype, "r": rid, "s": state},
            )
        await s.commit()
    for rtype, rid, ok in (("instance", "i-1", True), ("instance", "i-2", False),
                           ("nat_gateway", "nat-1", True)):  # fmt: skip
        r = await aws_sensor.run(_ctx(resource_type=rtype, resource_id=rid))
        assert r.ok is ok, (rtype, rid, r.message)
    r = await aws_sensor.run(_ctx(resource_type="vpc", resource_id="vpc-1"))
    assert not r.ok and "not a resource with a known state" in r.message
