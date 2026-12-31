"""[1.10 M6] The AWS inventory collector (netmon.cloud.inventory) against an in-process fake AWS:
baseline, changes, two misses to deleted, failed / truncated / derived calls never delete or
invent changes, the IP index, the identity check, error codes without messages, the operation
allowlist, regions removed, purge on account delete, the refresh-now / status API, OFF = idle."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.aws import transport as tp
from netmon.cloud import inventory as inv
from netmon.cloud import project
from netmon.runtime import Runtime
from tests.cloud_fake import SECRET_MESSAGE, Fake, base_world
from tests.conftest import requires_db
from tests.p4_aws import create_ak, env_setup, start_mock

ACCT = "111122223333"
REGION = "eu-west-1"
AUTH = f"AWS4-HMAC-SHA256 Credential=AK/d/{REGION}/ec2/aws4_request"


# ---------------------------------------------------------------- pure: read_region
async def _read(fake: Fake, **lim: Any) -> inv.RegionResult:
    async def send(action: str, params: dict[str, str]) -> tuple[int, bytes]:
        req = httpx.Request(
            "POST", "https://ec2.eu-west-1.amazonaws.com/",
            headers={"authorization": AUTH},
            content="&".join(f"{k}={v}" for k, v in params.items()).encode(),
        )  # fmt: skip
        r = fake.handle(req)
        return r.status_code, r.content

    return await inv.read_region(send, inv.Limits(**lim))


async def test_read_region_projects_every_type() -> None:
    res = await _read(Fake(ACCT))
    assert not res.errors and not res.truncated
    assert set(res.reads) == set(project.RESOURCE_TYPES)
    sub = {r.resource_id: r for r in res.reads["subnet"].rows}
    assert sub["subnet-1"].data["route_table_id"] == "rtb-pub"  # explicit association
    assert sub["subnet-2"].data["route_table_id"] == "rtb-main"  # the VPC's main table
    assert sub["subnet-1"].data["nacl_id"] == "acl-1"
    (sg,) = res.reads["security_group"].rows
    assert [r["rule_id"] for r in sg.data["rules"]] == ["sgr-1"]


@pytest.mark.parametrize(
    "action, mode, derived",
    [
        ("DescribeRouteTables", "denied", "subnet"),
        ("DescribeNetworkAcls", "broken", "subnet"),
        ("DescribeSecurityGroupRules", "denied", "security_group"),
    ],
)
async def test_derived_type_unchanged_when_its_source_call_fails(
    action: str, mode: str, derived: str
) -> None:
    fake = Fake(ACCT, modes={action: mode})
    res = await _read(fake)
    assert res.errors[f"ec2:{action}"] in ("UnauthorizedOperation", "invalid_response")
    assert not res.reads[derived].usable  # never a false "rules removed" / "route table gone"
    assert res.reads["vpc"].usable and res.reads["vpc"].rows


async def test_truncated_call_marks_the_type_and_its_derived_type() -> None:
    fake = Fake(ACCT, page_size=1)
    w = fake.world(REGION)
    w["sg_rule"].append({**w["sg_rule"][0], "securityGroupRuleId": "sgr-2", "fromPort": 80,
                         "toPort": 80})  # fmt: skip
    res = await _read(fake, max_pages=1)
    assert "sg_rule" in res.truncated and "subnet" in res.truncated
    assert res.reads["security_group"].truncated  # rules partly read: the group unchanged
    assert res.reads["vpc"].usable  # one VPC fits in one page
    res = await _read(fake, max_pages=0)  # 0 = no limit
    assert not res.truncated
    (sg,) = res.reads["security_group"].rows
    assert len(sg.data["rules"]) == 2


async def test_row_size_bound_is_the_setting() -> None:
    fake = Fake(ACCT)
    w = fake.world(REGION)
    w["sg_rule"] = [
        {**w["sg_rule"][0], "securityGroupRuleId": f"sgr-{i}", "fromPort": i, "toPort": i}
        for i in range(200)
    ]
    (sg,) = (await _read(fake, max_row_kb=2)).reads["security_group"].rows
    assert sg.data.get("truncated") is True and len(sg.data["rules"]) < 200
    (sg,) = (await _read(fake, max_row_kb=0)).reads["security_group"].rows
    assert "truncated" not in sg.data and len(sg.data["rules"]) == 200


def test_operation_allowlist_is_the_policy() -> None:
    assert inv.INVENTORY_OPERATIONS == frozenset(project.required_actions())
    assert all(
        a.split(":")[1].startswith(("Describe", "GetCallerIdentity"))
        for a in inv.INVENTORY_OPERATIONS
    )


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
    tp.set_transport_factory(fake.transport)
    monkeypatch.setattr(rt.cloud, "autorun", False)  # the test drives every refresh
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
        await admin.put("/api/settings", json={"feature_cloud_inventory_enabled": False})
        async with rt.sessionmaker() as s:
            for t in ("cloud_addresses", "cloud_resources", "cloud_resource_changes"):
                await s.execute(text(f"DELETE FROM {t}"))  # noqa: S608
            await s.commit()


async def _rows(rt: Runtime, sql: str, **kw: Any) -> list[dict[str, Any]]:
    async with rt.sessionmaker() as s:
        return [dict(m) for m in (await s.execute(text(sql), kw)).mappings()]


async def _live(rt: Runtime) -> dict[tuple[str, str], dict[str, Any]]:
    rows = await _rows(rt, "SELECT * FROM cloud_resources WHERE account_id = :a", a=ACCT)
    return {(r["type"], r["resource_id"]): r for r in rows}


@requires_db
async def test_baseline_then_changes_then_deleted(rt: Runtime, lab: Any) -> None:
    c, fake, acct = lab
    st = await rt.cloud.refresh_account(acct["id"])
    assert st["error"] is None, st
    reg = st["regions"][REGION]
    assert reg["ok"] and reg["changes"] == 0 and set(reg["baseline"]) == set(project.RESOURCE_TYPES)
    live = await _live(rt)
    assert live[("vpc", "vpc-1")]["name"] == "prod"
    assert live[("subnet", "subnet-2")]["data"]["route_table_id"] == "rtb-main"
    assert await _rows(rt, "SELECT count(*) AS n FROM cloud_resource_changes") == [{"n": 0}]
    ips = await _rows(
        rt,
        "SELECT host(ip) AS ip, interface_id AS eni_id, kind, subnet AS subnet_id, "
        "network AS vpc_id, name FROM cloud_addresses ORDER BY ip",
    )
    assert [(i["ip"], i["kind"]) for i in ips] == [
        ("10.0.1.10", "private"), ("10.0.1.11", "secondary"), ("3.3.3.3", "public")
    ]  # fmt: skip
    assert {(i["subnet_id"], i["vpc_id"], i["eni_id"]) for i in ips} == {
        ("subnet-1", "vpc-1", "eni-1")
    }

    # a rename and a removed subnet: updated now, missed once, deleted at the second miss
    w = fake.world(REGION)
    w["vpc"][0]["tagSet"] = [{"key": "Name", "value": "production"}]
    del w["subnet"][1]
    await rt.cloud.refresh_account(acct["id"])
    live = await _live(rt)
    assert live[("vpc", "vpc-1")]["name"] == "production"
    assert live[("subnet", "subnet-2")]["missed"] == 1
    assert live[("subnet", "subnet-2")]["deleted_at"] is None
    await rt.cloud.refresh_account(acct["id"])
    live = await _live(rt)
    assert live[("subnet", "subnet-2")]["deleted_at"] is not None
    ch = await _rows(rt, "SELECT kind, type, resource_id, change FROM cloud_resource_changes "
                         "ORDER BY id")  # fmt: skip
    assert [(x["kind"], x["type"], x["resource_id"]) for x in ch] == [
        ("updated", "vpc", "vpc-1"), ("deleted", "subnet", "subnet-2")
    ]  # fmt: skip

    # it returns: live again, recorded as created
    fake.regions[REGION]["subnet"].append(base_world()["subnet"][1])
    await rt.cloud.refresh_account(acct["id"])
    live = await _live(rt)
    assert live[("subnet", "subnet-2")]["deleted_at"] is None
    ch = await _rows(rt, "SELECT kind FROM cloud_resource_changes ORDER BY id DESC LIMIT 1")
    assert ch == [{"kind": "created"}]

    # status API
    s = (await c.get("/api/cloud/status")).json()
    a = next(x for x in s["accounts"] if x["account_id"] == ACCT)
    assert a["last_refresh"] and a["next_refresh"] and a["running"] is False
    assert s["counts"]["vpc"] == 1 and s["counts"]["subnet"] == 2


@requires_db
async def test_denied_call_keeps_its_rows_and_only_the_code(rt: Runtime, lab: Any) -> None:
    _, fake, acct = lab
    await rt.cloud.refresh_account(acct["id"])
    fake.modes["DescribeSecurityGroupRules"] = "denied"
    fake.modes["DescribeVpcs"] = "denied"
    for _ in range(3):  # never deleted by failed calls, however many
        st = await rt.cloud.refresh_account(acct["id"])
    reg = st["regions"][REGION]
    assert reg["ok"] is False
    assert reg["errors"] == {
        "ec2:DescribeSecurityGroupRules": "UnauthorizedOperation",
        "ec2:DescribeVpcs": "UnauthorizedOperation",
    }
    live = await _live(rt)
    assert live[("vpc", "vpc-1")]["deleted_at"] is None and live[("vpc", "vpc-1")]["missed"] == 0
    assert live[("security_group", "sg-1")]["data"]["rules"]  # rules kept, not "removed"
    assert await _rows(rt, "SELECT count(*) AS n FROM cloud_resource_changes") == [{"n": 0}]
    stored = await _rows(rt, "SELECT status::text AS s FROM cloud_accounts WHERE id = :i",
                         i=acct["id"])  # fmt: skip
    assert "SECRETPOLICYDOC" not in stored[0]["s"] and SECRET_MESSAGE not in stored[0]["s"]


@requires_db
async def test_identity_in_another_account_writes_nothing(rt: Runtime, lab: Any) -> None:
    _, fake, acct = lab
    fake.identity = "999999999999"
    st = await rt.cloud.refresh_account(acct["id"])
    assert st["error"] == "account_mismatch"
    assert st["identity"] == {"account": "999999999999"}
    assert await _live(rt) == {}
    assert [c for c in fake.calls if c[0] == "ec2"] == []  # no EC2 call at all


@requires_db
async def test_only_allowed_operations_are_sent(rt: Runtime, lab: Any) -> None:
    _, fake, acct = lab
    await rt.cloud.refresh_account(acct["id"])
    sent = {f"{svc}:{action}" for svc, _, action in fake.calls}
    assert sent <= inv.INVENTORY_OPERATIONS
    assert {f"ec2:{a.split(':')[1]}" for a in sent if a.startswith("ec2:")} >= {
        t.action for t in project.TYPES
    }
    # the client refuses anything else, even a read (DescribeFlowLogs is the flow-log part's)
    http = next(iter(rt.cloud.http.values()))
    with pytest.raises(tp.ReadOnlyViolation):
        await http.post(
            "https://ec2.eu-west-1.amazonaws.com/",
            content=b"Action=DescribeFlowLogs&Version=2016-11-15",
            headers={"authorization": AUTH},
        )  # fmt: skip


@requires_db
async def test_all_regions_and_a_removed_region(rt: Runtime, lab: Any) -> None:
    c, fake, acct = lab
    fake.enabled_regions = ["eu-west-1", "us-east-1"]
    east = json.loads(json.dumps(base_world()).replace("-1", "-e1").replace("10.0.", "10.9."))
    fake.regions["us-east-1"] = east
    r = await c.patch(f"/api/cloud/accounts/{acct['id']}", json={"all_regions": True})
    assert r.status_code == 200, r.text
    st = await rt.cloud.refresh_account(acct["id"])
    assert set(st["regions"]) == {"eu-west-1", "us-east-1"}
    regions = {
        x["region"]
        for x in await _rows(rt, "SELECT DISTINCT location AS region FROM cloud_resources")
    }
    assert regions == {"eu-west-1", "us-east-1"}
    fake.enabled_regions = ["eu-west-1"]  # a region disabled in AWS: its rows go
    st = await rt.cloud.refresh_account(acct["id"])
    assert set(st["regions"]) == {"eu-west-1"}
    regions = {
        x["region"]
        for x in await _rows(rt, "SELECT DISTINCT location AS region FROM cloud_resources")
    }
    assert regions == {"eu-west-1"}
    ips = await _rows(rt, "SELECT DISTINCT location AS region FROM cloud_addresses")
    assert ips == [{"region": "eu-west-1"}]


@requires_db
async def test_delete_or_another_account_id_purges_its_inventory(rt: Runtime, lab: Any) -> None:
    c, fake, acct = lab
    await rt.cloud.refresh_account(acct["id"])
    assert await _live(rt)
    r = await c.patch(f"/api/cloud/accounts/{acct['id']}", json={"account_id": "444455556666"})
    assert r.status_code == 200, r.text
    assert await _live(rt) == {}
    assert r.json()["status"] == {}  # a new baseline for the other account
    fake.account = "444455556666"
    await rt.cloud.refresh_account(acct["id"])
    assert await _rows(rt, "SELECT count(*) AS n FROM cloud_resources") != [{"n": 0}]
    assert (await c.delete(f"/api/cloud/accounts/{acct['id']}")).status_code == 204
    assert await _rows(rt, "SELECT count(*) AS n FROM cloud_resources") == [{"n": 0}]
    assert await _rows(rt, "SELECT count(*) AS n FROM cloud_addresses") == [{"n": 0}]


@requires_db
async def test_refresh_now_api_and_viewer(rt: Runtime, lab: Any, viewer: httpx.AsyncClient) -> None:
    c, _, acct = lab
    one = {"account_id": ACCT}
    assert (await viewer.post("/api/cloud/refresh", json=one)).status_code == 403
    r = await c.post("/api/cloud/refresh", json=one)
    assert r.status_code == 202 and r.json() == {"started": True}
    s = (await viewer.get("/api/cloud/status")).json()
    a = next(x for x in s["accounts"] if x["id"] == acct["id"])
    # queued, or already taken by the woken loop ([1.11 cloud fixes] C)
    assert a["queued"] or a["running"] or a["last_refresh"]
    # [1.11 cloud fixes] C: the request wakes the loop, which runs it at once (autorun off:
    # nothing else); no wait for its 30 s tick
    for _ in range(200):
        s = (await viewer.get("/api/cloud/status")).json()
        a = next(x for x in s["accounts"] if x["id"] == acct["id"])
        if not a["queued"] and not a["running"] and a["last_refresh"]:
            break
        await asyncio.sleep(0.05)
    assert a["queued"] is False and a["last_refresh"]
    r = await c.post("/api/cloud/refresh", json={"account_id": "999988887777"})
    assert r.status_code == 404
    assert (await c.post("/api/cloud/refresh", json={"account_id": "12"})).status_code == 422
    # null = every enabled account; 409 while a refresh runs
    assert (await c.post("/api/cloud/refresh", json={})).json() == {"started": True}
    rt.cloud.requested.clear()
    rt.cloud.running = acct["id"]
    try:
        r = await c.post("/api/cloud/refresh", json={})
        assert r.status_code == 409 and r.json()["error"]["code"] == "conflict"
    finally:
        rt.cloud.running = None


@requires_db
async def test_feature_off_is_idle(rt: Runtime, admin: httpx.AsyncClient) -> None:
    r = await admin.put("/api/settings", json={"feature_cloud_inventory_enabled": False})
    assert r.status_code == 200
    assert rt.cloud.on is False and rt.cloud._loop_task is None
    assert (await admin.get("/api/cloud/status")).status_code == 409


@requires_db
async def test_purge_keeps_recent_and_drops_old(rt: Runtime, lab: Any) -> None:
    _, fake, acct = lab
    await rt.cloud.refresh_account(acct["id"])
    del fake.world(REGION)["eni"][0]
    await rt.cloud.refresh_account(acct["id"])
    await rt.cloud.refresh_account(acct["id"])  # eni-1 deleted, its IPs still resolvable
    assert await _rows(rt, "SELECT count(*) AS n FROM cloud_addresses") == [{"n": 3}]
    now = rt.clock.now()
    from datetime import timedelta

    async with rt.sessionmaker() as s:
        await inv.purge(s, now + timedelta(days=29), 180, 30)
        await s.commit()
    assert await _rows(rt, "SELECT count(*) AS n FROM cloud_addresses") == [{"n": 3}]
    async with rt.sessionmaker() as s:
        await inv.purge(s, now + timedelta(days=31), 180, 30)
        await s.commit()
    assert await _rows(rt, "SELECT count(*) AS n FROM cloud_addresses") == [{"n": 0}]
    assert ("eni", "eni-1") not in await _live(rt)
    n_changes = (await _rows(rt, "SELECT count(*) AS n FROM cloud_resource_changes"))[0]["n"]
    assert n_changes >= 1
    async with rt.sessionmaker() as s:
        await inv.purge(s, now + timedelta(days=181), 180, 30)
        await s.commit()
    assert await _rows(rt, "SELECT count(*) AS n FROM cloud_resource_changes") == [{"n": 0}]


@requires_db
async def test_tag_keys_setting_stores_only_the_listed_tags(rt: Runtime, lab: Any) -> None:
    c, fake, acct = lab
    fake.world(REGION)["vpc"][0]["tagSet"] = [
        {"key": "Name", "value": "prod"},
        {"key": "env", "value": "production"},
        {"key": "owner", "value": "someone@example.com"},
    ]
    await rt.cloud.refresh_account(acct["id"])
    assert "tags" not in (await _live(rt))[("vpc", "vpc-1")]["data"]  # default: none
    r = await c.put("/api/settings", json={"cloud_inventory_tag_keys": ["env", "env"]})
    assert r.status_code == 200, r.text
    assert (await c.get("/api/settings")).json()["cloud_inventory_tag_keys"] == ["env"]
    await rt.cloud.refresh_account(acct["id"])
    assert (await _live(rt))[("vpc", "vpc-1")]["data"]["tags"] == {"env": "production"}
    r = await c.put("/api/settings", json={"cloud_inventory_tag_keys": []})
    assert r.status_code == 200, r.text


@pytest.mark.parametrize(
    "body",
    [
        {"cloud_inventory_tag_keys": ["bad\nkey"]},
        {"cloud_inventory_tag_keys": [""]},
        {"cloud_inventory_tag_keys": ["k" * 129]},
        {"cloud_inventory_tag_keys": [f"k{i}" for i in range(51)]},
        {"cloud_deleted_keep_days": 0},
        {"cloud_deleted_keep_days": True},
    ],
)
@requires_db
async def test_settings_validation(admin: httpx.AsyncClient, body: dict[str, Any]) -> None:
    r = await admin.put("/api/settings", json=body)
    assert r.status_code == 422, r.text


@requires_db
async def test_deleted_keep_days_setting(admin: httpx.AsyncClient) -> None:
    keys = ["aws:cloudformation:stack-name", "Cost Center"]
    body = {"cloud_deleted_keep_days": 1, "cloud_inventory_tag_keys": keys}
    r = await admin.put("/api/settings", json=body)
    assert r.status_code == 200, r.text
    got = (await admin.get("/api/settings")).json()
    assert got["cloud_deleted_keep_days"] == 1
    assert got["cloud_inventory_tag_keys"] == keys
    body = {"cloud_deleted_keep_days": 30, "cloud_inventory_tag_keys": []}
    r = await admin.put("/api/settings", json=body)
    assert r.status_code == 200, r.text
