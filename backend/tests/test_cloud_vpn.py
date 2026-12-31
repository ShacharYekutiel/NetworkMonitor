"""[1.11] Site-to-site VPN connections in the cloud inventory (H12: "NAT / Transit Gateway / VPN =
router"; `ec2:DescribeVpnConnections`), against the repo's in-process fake AWS only.

- the projection keeps ids, type, routing options and the tunnels' outside addresses with their
  status; never the pre-shared keys or the customer gateway configuration;
- the call is not paginated by AWS: it is sent once, without MaxResults / NextToken (the fake
  refuses them, as AWS does), whatever the page size and the page cap;
- VPN present / none / the call refused alone (only that call's code, every other type read;
  the stored VPN rows unchanged); the account Test names the refused call;
- the change log: a tunnel going DOWN is an "updated" change keyed by the tunnel's address, a
  VPN gone twice is "deleted";
- cloud devices (setting ON): a VPN connection is a `router` addressed by its tunnels' outside
  addresses; auto-join only on address + name of one device, address only → pending; gone (or
  listed as `deleted`) → paused, never deleted; no sensor created;
- the cloud resource-state sensor offers `vpn_connection` (up while `available`; the tunnels
  in the message);
- the rendered inventory policy lists `ec2:DescribeVpnConnections` and stays read-only."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.aws import policies
from netmon.aws import transport as tp
from netmon.cloud import devices as cdev
from netmon.cloud import ec2api, project
from netmon.cloud import inventory as inv
from netmon.cloud import sensor as csensor
from netmon.poller.sensor_types import SENSOR_TYPES
from netmon.poller.types import CheckContext
from netmon.runtime import Runtime
from tests.cloud_fake import SECRET_MESSAGE, VPN_SECRET, Fake, vpn_item
from tests.conftest import make_device, requires_db
from tests.p4_aws import create_ak, env_setup, start_mock

ACCT = "111122223333"
REGION = "eu-west-1"
AUTH = f"AWS4-HMAC-SHA256 Credential=AK/d/{REGION}/ec2/aws4_request"
ACTION = "ec2:DescribeVpnConnections"
VPN = vpn_item("vpn-0a1", "to-office", [("198.51.100.10", "UP"), ("198.51.100.20", "DOWN")])
VPN_TGW = vpn_item("vpn-0b2", "to-dc", [("203.0.113.5", "UP")], tgw="tgw-1")


def _send(fake: Fake, sent: list[dict[str, str]] | None = None) -> Any:
    async def send(action: str, params: dict[str, str]) -> tuple[int, bytes]:
        if sent is not None:
            sent.append(dict(params))
        req = httpx.Request(
            "POST", "https://ec2.eu-west-1.amazonaws.com/",
            headers={"authorization": AUTH},
            content="&".join(f"{k}={v}" for k, v in params.items()).encode(),
        )  # fmt: skip
        r = fake.handle(req)
        return r.status_code, r.content

    return send


# ---------------------------------------------------------------- pure
def test_registry_entry_and_projection_without_secrets() -> None:
    spec = project.BY_TYPE["vpn_connection"]
    assert spec.action == ACTION and spec.paginated is False
    assert "vpn_connection" in project.RESOURCE_TYPES
    r = project.project("vpn_connection", VPN, ())
    assert (r.resource_id, r.name, r.state, r.parent_id, r.vpc_id) == (
        "vpn-0a1", "to-office", "available", "vgw-1", None,
    )  # fmt: skip
    assert r.data == {
        "vpn_type": "ipsec.1",
        "category": "VPN",
        "customer_gateway_id": "cgw-1",
        "vpn_gateway_id": "vgw-1",
        "transit_gateway_id": None,
        "static_routes_only": False,
        "outside_ip_type": "PublicIpv4",
        "tunnels": [
            {"outside_ip": "198.51.100.10", "status": "UP"},
            {"outside_ip": "198.51.100.20", "status": "DOWN"},
        ],
    }
    assert project.project("vpn_connection", VPN_TGW, ()).parent_id == "tgw-1"
    dumped = json.dumps(r.data)
    assert VPN_SECRET not in dumped and "pre_shared_key" not in dumped


def test_tunnels_from_options_when_no_telemetry() -> None:
    it = {**VPN, "vgwTelemetry": ""}
    r = project.project("vpn_connection", it, ())
    assert r.data["tunnels"] == [
        {"outside_ip": "198.51.100.10", "status": None},
        {"outside_ip": "198.51.100.20", "status": None},
    ]


def test_diff_tunnels_keyed_by_outside_address() -> None:
    old = project.project("vpn_connection", VPN, ())
    down = vpn_item("vpn-0a1", "to-office", [("198.51.100.10", "DOWN"), ("198.51.100.20", "DOWN")])
    kind, change = project.diff("vpn_connection", old, project.project("vpn_connection", down, ()))
    assert kind == "updated"
    assert change == {
        "tunnels": {
            "added": [{"outside_ip": "198.51.100.10", "status": "DOWN"}],
            "removed": [{"outside_ip": "198.51.100.10", "status": "UP"}],
        }
    }


async def test_present_is_read_in_one_call_without_pagination_parameters() -> None:
    fake = Fake(ACCT, page_size=1)  # every paginated call pages one item at a time
    w = fake.world(REGION)
    w["vpn_connection"] = [VPN, VPN_TGW]
    sent: list[dict[str, str]] = []
    res = await inv.read_region(_send(fake, sent), inv.Limits(max_pages=1))
    assert ACTION not in res.errors and "vpn_connection" not in res.truncated
    vpn_calls = [p for p in sent if p["Action"] == "DescribeVpnConnections"]
    assert vpn_calls == [{"Action": "DescribeVpnConnections", "Version": ec2api.API_VERSION}]
    got = {r.resource_id for r in res.reads["vpn_connection"].rows}
    assert got == {"vpn-0a1", "vpn-0b2"}  # both, in the one answer, despite the page cap of 1
    # the paginated calls still page (and are truncated by the cap of one page)
    assert any(p.get("MaxResults") for p in sent if p["Action"] == "DescribeSubnets")
    assert "subnet" in res.truncated


async def test_describe_all_follows_no_token_for_a_call_without_pagination() -> None:
    spec = project.BY_TYPE["vpn_connection"]
    answers = [
        (200, (b"<DescribeVpnConnectionsResponse><vpnConnectionSet><item><vpnConnectionId>"
               b"vpn-1</vpnConnectionId></item></vpnConnectionSet><nextToken>t</nextToken>"
               b"</DescribeVpnConnectionsResponse>")),
    ]  # fmt: skip
    calls: list[dict[str, str]] = []

    async def send(action: str, params: dict[str, str]) -> tuple[int, bytes]:
        calls.append(params)
        return answers[0]

    res = await ec2api.describe_all(send, spec, max_pages=0)
    assert len(calls) == 1 and res.pages == 1 and not res.truncated
    assert [i["vpnConnectionId"] for i in res.items] == ["vpn-1"]


async def test_none_is_an_empty_complete_read() -> None:
    res = await inv.read_region(_send(Fake(ACCT)), inv.Limits())
    assert not res.errors
    read = res.reads["vpn_connection"]
    assert read.usable and read.rows == ()


async def test_refused_alone_breaks_nothing_else() -> None:
    fake = Fake(ACCT, modes={"DescribeVpnConnections": "denied"})
    res = await inv.read_region(_send(fake), inv.Limits())
    assert res.errors == {ACTION: "UnauthorizedOperation"}
    assert res.reads["vpn_connection"].error == "UnauthorizedOperation"
    others = [t for t in project.RESOURCE_TYPES if t != "vpn_connection"]
    assert all(res.reads[t].usable for t in others)
    assert res.reads["vpc"].rows and res.reads["instance"].rows


def test_rendered_inventory_policy_lists_it_and_stays_read_only() -> None:
    pol = policies.inventory_policy()
    (stmt,) = pol["Statement"]
    assert stmt["Effect"] == "Allow" and stmt["Resource"] == "*"
    acts = stmt["Action"]
    assert ACTION in acts and acts == project.required_actions() == sorted(set(acts))
    for a in acts:
        svc, verb = a.split(":")
        assert svc in ("ec2", "sts") and "*" not in a, a
        assert verb.startswith(("Describe", "Get")), a  # no write action of any kind
    assert inv.INVENTORY_OPERATIONS == frozenset(acts)


def test_sensor_offers_vpn_connection() -> None:
    fields = SENSOR_TYPES["cloud_resource_state"].config_fields
    field = next(f for f in fields if f.key == "resource_type")
    assert "vpn_connection" in field.options
    assert csensor.UP_STATES["aws"]["vpn_connection"] == ("available", ACTION)
    assert cdev.MACHINES["aws"]["vpn_connection"] == "router"
    assert cdev.addresses("vpn_connection", project.project("vpn_connection", VPN, ()).data) == [
        "198.51.100.10", "198.51.100.20",
    ]  # fmt: skip


# ---------------------------------------------------------------- with the database
@pytest.fixture(scope="module")
def mock(tmp_path_factory: pytest.TempPathFactory) -> Any:
    m = start_mock(tmp_path_factory)
    yield m
    m.stop()


@pytest.fixture
async def lab(
    rt: Runtime, admin: httpx.AsyncClient, mock: Any, monkeypatch: pytest.MonkeyPatch
) -> Any:
    await env_setup(rt, mock, monkeypatch)
    fake = Fake(ACCT)
    fake.world(REGION)["vpn_connection"] = [VPN]
    tp.set_transport_factory(fake.transport)
    monkeypatch.setattr(rt.cloud, "autorun", False)
    r = await admin.put(
        "/api/settings",
        json={"feature_cloud_inventory_enabled": True, "feature_audit_enabled": True},
    )
    assert r.status_code == 200, r.text
    conn = await create_ak(admin, mock)
    r = await admin.post(
        "/api/cloud/accounts",
        json={"account_id": ACCT, "name": "Prod", "connection_id": conn["id"],
              "regions": [REGION]},
    )  # fmt: skip
    assert r.status_code == 201, r.text
    try:
        yield admin, fake, r.json()
    finally:
        tp.set_transport_factory(None)
        await admin.put(
            "/api/settings",
            json={"feature_cloud_inventory_enabled": False, cdev.SETTING: False,
                  "feature_audit_enabled": False},
        )  # fmt: skip
        async with rt.sessionmaker() as s:
            for t in ("cloud_devices", "cloud_addresses", "cloud_resources",
                      "cloud_resource_changes", "cloud_accounts"):  # fmt: skip
                await s.execute(text(f"DELETE FROM {t}"))  # noqa: S608
            await s.commit()


async def _q(rt: Runtime, sql: str, **kw: Any) -> list[dict[str, Any]]:
    async with rt.sessionmaker() as s:
        return [dict(m) for m in (await s.execute(text(sql), kw)).mappings()]


async def _vpn_rows(rt: Runtime) -> dict[str, dict[str, Any]]:
    rows = await _q(rt, "SELECT * FROM cloud_resources WHERE type = 'vpn_connection'")
    return {r["resource_id"]: r for r in rows}


@requires_db
async def test_refresh_stores_it_and_logs_changes_never_a_key(rt: Runtime, lab: Any) -> None:
    c, fake, acct = lab
    st = await rt.cloud.refresh_account(acct["id"])
    reg = st["regions"][REGION]
    assert reg["ok"] is True and reg["counts"]["vpn_connection"] == 1
    row = (await _vpn_rows(rt))["vpn-0a1"]
    assert row["provider"] == "aws" and row["location"] == REGION and row["state"] == "available"
    assert row["network"] is None and row["parent_id"] == "vgw-1"
    assert [t["outside_ip"] for t in row["data"]["tunnels"]] == ["198.51.100.10", "198.51.100.20"]
    # the read API lists it
    got = (await c.get("/api/cloud/resources", params={"type": "vpn_connection"})).json()
    assert [i["resource_id"] for i in got["items"]] == ["vpn-0a1"]
    # a tunnel goes down → one "updated" change keyed by the tunnel's address
    fake.world(REGION)["vpn_connection"] = [
        vpn_item("vpn-0a1", "to-office", [("198.51.100.10", "DOWN"), ("198.51.100.20", "DOWN")])
    ]
    await rt.cloud.refresh_account(acct["id"])
    ch = await _q(rt, "SELECT kind, change FROM cloud_resource_changes WHERE type = "
                      "'vpn_connection'")  # fmt: skip
    assert [x["kind"] for x in ch] == ["updated"]
    assert ch[0]["change"]["tunnels"]["added"] == [{"outside_ip": "198.51.100.10",
                                                    "status": "DOWN"}]  # fmt: skip
    # gone from AWS: two misses → deleted, one change
    fake.world(REGION)["vpn_connection"] = []
    await rt.cloud.refresh_account(acct["id"])
    await rt.cloud.refresh_account(acct["id"])
    assert (await _vpn_rows(rt))["vpn-0a1"]["deleted_at"] is not None
    kinds = await _q(rt, "SELECT kind FROM cloud_resource_changes WHERE type = 'vpn_connection' "
                         "ORDER BY time, kind")  # fmt: skip
    assert [k["kind"] for k in kinds] == ["updated", "deleted"]
    # the key and the gateway configuration were never stored anywhere
    async with rt.sessionmaker() as s:
        for t in ("cloud_resources", "cloud_resource_changes", "cloud_accounts", "events"):
            sql = f"SELECT coalesce(json_agg(x)::text, '') FROM {t} x"  # noqa: S608
            body = (await s.execute(text(sql))).scalar_one()
            assert VPN_SECRET not in body and "pre_shared_key" not in body, t


@requires_db
async def test_refused_call_keeps_the_vpn_rows_and_names_the_call(rt: Runtime, lab: Any) -> None:
    c, fake, acct = lab
    await rt.cloud.refresh_account(acct["id"])
    before = await _q(rt, "SELECT count(*) AS n FROM cloud_resources")
    fake.modes["DescribeVpnConnections"] = "denied"
    for _ in range(3):  # never deleted by a refused call, however many
        st = await rt.cloud.refresh_account(acct["id"])
    reg = st["regions"][REGION]
    assert reg["ok"] is False and reg["errors"] == {ACTION: "UnauthorizedOperation"}
    assert st["error"] is None  # the account refreshed: only that call is missing
    assert reg["counts"]["vpc"] == 1 and reg["counts"]["instance"] == 1
    row = (await _vpn_rows(rt))["vpn-0a1"]
    assert row["deleted_at"] is None and row["missed"] == 0
    assert await _q(rt, "SELECT count(*) AS n FROM cloud_resources") == before
    stored = await _q(rt, "SELECT status::text AS s FROM cloud_accounts WHERE id = :i",
                      i=acct["id"])  # fmt: skip
    assert SECRET_MESSAGE not in stored[0]["s"]
    # the account Test names the call as a missing permission (a warning, never a failure)
    res = (await c.post("/api/cloud/test", json={"account_id": acct["id"]})).json()
    assert res["ok"] is True and res["missing"] == [ACTION]
    assert res["warnings"] == [f"missing:{ACTION}"]


@requires_db
async def test_policy_endpoints_render_it(lab: Any) -> None:
    c, _, _ = lab
    for got in (await c.post("/api/cloud/policy", json={"for": "inventory"}),
                await c.get("/api/cloud/policy")):  # fmt: skip
        assert got.status_code == 200, got.text
        pol = got.json()["policy"]
        assert pol == policies.inventory_policy()
        assert ACTION in pol["Statement"][0]["Action"]


@requires_db
async def test_account_test_probes_it_without_max_results(rt: Runtime, lab: Any) -> None:
    c, fake, acct = lab
    res = (await c.post("/api/cloud/test", json={"account_id": acct["id"]})).json()
    # the fake answers UnknownParameter to MaxResults on this call: no warning means a bare call
    assert res["ok"] is True and res["missing"] == [] and res["warnings"] == []
    assert ("ec2", REGION, "DescribeVpnConnections") in fake.calls


@requires_db
async def test_devices_router_join_pending_and_gone(rt: Runtime, lab: Any) -> None:
    c, fake, acct = lab
    # the devices exist before the setting goes on: turning it on asks for a refresh at once
    # (1.11 cloud fixes C), and that refresh must not run the device sync before they exist
    both = await make_device(c, name="to-office", host="198.51.100.10")
    ip_only = await make_device(c, name="edge-fw", host="203.0.113.5")
    r = await c.put("/api/settings", json={cdev.SETTING: True})
    assert r.status_code == 200, r.text
    async with rt.sessionmaker() as s:
        sensors = int((await s.execute(text("SELECT count(*) FROM sensors"))).scalar_one())
    third = vpn_item("vpn-0c3", None, [("192.0.2.77", "UP")])
    fake.world(REGION)["vpn_connection"] = [VPN, VPN_TGW, third]
    await rt.cloud.refresh_account(acct["id"])  # the refresh runs the device sync
    rows = {r["resource_id"]: r for r in await _q(rt, "SELECT * FROM cloud_devices WHERE type = "
                                                      "'vpn_connection'")}  # fmt: skip
    assert rows["vpn-0a1"]["link"] == "joined" and rows["vpn-0a1"]["device_id"] == both["id"]
    assert rows["vpn-0b2"]["link"] == "pending" and rows["vpn-0b2"]["reason"] == "ip_only"
    assert rows["vpn-0b2"]["candidates"] == [ip_only["id"]]
    assert rows["vpn-0c3"]["link"] == "created"
    new_id = rows["vpn-0c3"]["device_id"]
    d = (await c.get(f"/api/devices/{new_id}")).json()
    assert d["host"] == "192.0.2.77" and d["name"] == "vpn-0c3" and d["enabled"] is True
    kind = await _q(rt, "SELECT kind FROM devices WHERE id = :i", i=new_id)
    assert kind == [{"kind": "router"}]
    out = (await c.get("/api/cloud/devices")).json()
    vpn = next(i for i in out["items"] if i["resource_id"] == "vpn-0a1")
    assert vpn["kind"] == "router" and vpn["type"] == "vpn_connection"
    assert vpn["ips"] == ["198.51.100.10", "198.51.100.20"]
    async with rt.sessionmaker() as s:
        assert int((await s.execute(text("SELECT count(*) FROM sensors"))).scalar_one()) == sensors
    # still listed by AWS as `deleted` → gone at once: its device paused, one event
    fake.world(REGION)["vpn_connection"] = [
        VPN, VPN_TGW, vpn_item("vpn-0c3", None, [("192.0.2.77", "DOWN")], state="deleted"),
    ]  # fmt: skip
    await rt.cloud.refresh_account(acct["id"])
    assert (await c.get(f"/api/devices/{new_id}")).json()["enabled"] is False
    # gone from the inventory (two misses → deleted) → the joined device paused, never deleted
    fake.world(REGION)["vpn_connection"] = [VPN_TGW]
    await rt.cloud.refresh_account(acct["id"])
    assert (await c.get(f"/api/devices/{both['id']}")).json()["enabled"] is True  # one miss
    await rt.cloud.refresh_account(acct["id"])
    assert (await c.get(f"/api/devices/{both['id']}")).json()["enabled"] is False
    gone = {r["resource_id"]: r["gone_at"] for r in await _q(rt, "SELECT * FROM cloud_devices")}
    assert gone["vpn-0a1"] is not None and gone["vpn-0c3"] is not None and gone["vpn-0b2"] is None
    msgs = await _q(rt, "SELECT message FROM events WHERE device_id = ANY(:d) ORDER BY id",
                    d=[both["id"], new_id])  # fmt: skip
    assert len(msgs) == 2 and all("no longer in the inventory" in m["message"] for m in msgs)
    assert (await c.get(f"/api/devices/{new_id}")).status_code == 200  # never deleted


@requires_db
async def test_state_sensor_on_a_vpn_connection(rt: Runtime, lab: Any) -> None:
    _, fake, acct = lab
    await rt.cloud.refresh_account(acct["id"])
    cfg = {"provider": "aws", "resource_type": "vpn_connection", "account_id": ACCT,
           "resource_id": "vpn-0a1"}  # fmt: skip
    res = await csensor.run(CheckContext(None, "cloud_resource_state", cfg, "", {}))
    assert res.ok is True and res.values == {"available": 1.0}
    assert res.message == "to-office (vpn-0a1): available (tunnels up: 1 of 2)"
    fake.world(REGION)["vpn_connection"] = [{**VPN, "state": "pending"}]
    await rt.cloud.refresh_account(acct["id"])
    res = await csensor.run(CheckContext(None, "cloud_resource_state", cfg, "", {}))
    assert res.ok is False and "pending" in res.message
    fake.modes["DescribeVpnConnections"] = "denied"
    fake.world(REGION)["vpn_connection"] = [VPN]
    await rt.cloud.refresh_account(acct["id"])
    res = await csensor.run(CheckContext(None, "cloud_resource_state", cfg, "", {}))
    assert "could not read VPN connections" in res.message
