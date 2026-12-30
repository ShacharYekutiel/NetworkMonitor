"""[1.10 M7] The inventory's read API (api.md § [4] Cloud inventory), filled by the collector
against the in-process fake AWS: resources (filters, search, deleted, paging), one resource
with its children and changes, the level-1 graph, changes (cursor), one IP and the batch lookup
the flow views use. Reads are for viewers; everything is 409 while the feature is OFF."""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.aws import transport as tp
from netmon.runtime import Runtime
from tests.cloud_fake import Fake
from tests.conftest import requires_db
from tests.p4_aws import create_ak, env_setup, start_mock

pytestmark = requires_db

ACCT = "111122223333"
REGION = "eu-west-1"


@pytest.fixture(scope="module")
def mock(tmp_path_factory: pytest.TempPathFactory) -> Any:
    m = start_mock(tmp_path_factory)
    yield m
    m.stop()


@pytest.fixture
async def filled(
    rt: Runtime,
    admin: httpx.AsyncClient,
    viewer: httpx.AsyncClient,
    mock: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> Any:
    """The fake world refreshed once (baseline), then once more after a VPC rename (one
    `updated` change)."""
    await env_setup(rt, mock, monkeypatch)
    fake = Fake(ACCT)
    tp.set_transport_factory(fake.transport)
    monkeypatch.setattr(rt.cloud, "autorun", False)
    r = await admin.put("/api/settings", json={"feature_cloud_inventory_enabled": True})
    assert r.status_code == 200, r.text
    conn = await create_ak(admin, mock)
    r = await admin.post(
        "/api/cloud/accounts",
        json={"account_id": ACCT, "name": "Prod", "connection_id": conn["id"],
              "regions": [REGION]},
    )  # fmt: skip
    acct = r.json()
    await rt.cloud.refresh_account(acct["id"])
    fake.world(REGION)["vpc"][0]["tagSet"] = [{"key": "Name", "value": "production"}]
    await rt.cloud.refresh_account(acct["id"])
    try:
        yield viewer, fake, acct
    finally:
        tp.set_transport_factory(None)
        await admin.put("/api/settings", json={"feature_cloud_inventory_enabled": False})
        async with rt.sessionmaker() as s:
            for t in ("cloud_addresses", "cloud_resources", "cloud_resource_changes"):
                await s.execute(text(f"DELETE FROM {t}"))  # noqa: S608
            await s.commit()


async def test_resources_filters_search_and_paging(filled: Any) -> None:
    c, _, _ = filled
    r = (await c.get("/api/cloud/resources")).json()
    assert r["total"] == 10 and r["page"] == 1 and len(r["items"]) == 10
    types = [i["type"] for i in r["items"]]
    assert types == sorted(types)  # ordered by type
    vpc = (await c.get("/api/cloud/resources", params={"type": "vpc"})).json()["items"]
    assert [(v["resource_id"], v["name"], v["cidrs"]) for v in vpc] == [
        ("vpc-1", "production", ["10.0.0.0/16"])
    ]
    assert vpc[0]["account_id"] == ACCT and vpc[0]["deleted_at"] is None
    # search by name, id or CIDR; LIKE wildcards are literal
    for q, ids in (("web-", {"subnet-1", "subnet-2", "i-1", "eni-1"}), ("10.0.2.", {"subnet-2"}),
                   ("igw-1", {"igw-1"}), ("%", set()), ("_", set())):  # fmt: skip
        got = (await c.get("/api/cloud/resources", params={"q": q})).json()["items"]
        assert {i["resource_id"] for i in got} == ids, q
    p2 = (await c.get("/api/cloud/resources", params={"page": 2, "page_size": 5})).json()
    assert p2["total"] == 10 and len(p2["items"]) == 5
    assert (await c.get("/api/cloud/resources", params={"type": "bogus"})).status_code == 422
    r = await c.get("/api/cloud/resources", params={"account_id": "123"})
    assert r.status_code == 422
    none = await c.get("/api/cloud/resources", params={"account_id": "999988887777"})
    assert none.json()["total"] == 0


async def test_deleted_rows_only_on_request(rt: Runtime, filled: Any) -> None:
    c, fake, acct = filled
    del fake.world(REGION)["igw"][0]
    await rt.cloud.refresh_account(acct["id"])
    await rt.cloud.refresh_account(acct["id"])
    live = (await c.get("/api/cloud/resources", params={"type": "igw"})).json()
    assert live["total"] == 0
    all_ = (
        await c.get("/api/cloud/resources", params={"type": "igw", "include_deleted": True})
    ).json()
    assert all_["total"] == 1 and all_["items"][0]["deleted_at"]


async def test_one_resource_with_children_and_changes(filled: Any) -> None:
    c, _, _ = filled
    (vpc,) = (await c.get("/api/cloud/resources", params={"type": "vpc"})).json()["items"]
    one = (await c.get(f"/api/cloud/resources/{vpc['id']}")).json()
    assert one["resource_id"] == "vpc-1" and one["flows"] is None
    assert [ch["kind"] for ch in one["changes"]] == ["updated"]
    (sub,) = (await c.get("/api/cloud/resources", params={"type": "subnet", "q": "web-a"})).json()[
        "items"
    ]
    kids = (await c.get(f"/api/cloud/resources/{sub['id']}")).json()["children"]
    assert {k["resource_id"] for k in kids} >= {"eni-1"}
    assert (await c.get("/api/cloud/resources/987654321")).status_code == 404


async def test_graph_structure_only(filled: Any) -> None:
    c, _, _ = filled
    g = (await c.get("/api/cloud/graph")).json()
    assert g["level"] == "structure" and g["stale_regions"] == []
    ids = {n["id"] for n in g["nodes"]}
    assert "vpc:vpc-1" in ids and any(n["type"] == "account" for n in g["nodes"])
    acct_node = next(n for n in g["nodes"] if n["type"] == "account")
    assert "Prod" in acct_node["label"]
    g2 = (await c.get("/api/cloud/graph", params={"vpc_id": "vpc-1", "expand": "vpc-1"})).json()
    assert len(g2["nodes"]) >= len(g["nodes"])
    for level in ("overlay", "flow_only"):
        r = await c.get("/api/cloud/graph", params={"level": level})
        assert r.status_code == 422 and r.json()["error"]["code"] == "unsupported_option"


async def test_graph_marks_stale_regions(rt: Runtime, filled: Any) -> None:
    c, fake, acct = filled
    fake.modes["DescribeVpcs"] = "denied"
    await rt.cloud.refresh_account(acct["id"])
    g = (await c.get("/api/cloud/graph")).json()
    assert g["stale_regions"] == [f"{ACCT}:{REGION}"]
    assert "vpc:vpc-1" in {n["id"] for n in g["nodes"]}  # the stored structure still drawn


async def test_changes_cursor_and_filters(rt: Runtime, filled: Any) -> None:
    c, fake, acct = filled
    for i in range(3):
        fake.world(REGION)["vpc"][0]["tagSet"] = [{"key": "Name", "value": f"p{i}"}]
        await rt.cloud.refresh_account(acct["id"])
    page1 = (await c.get("/api/cloud/changes", params={"limit": 2})).json()
    assert len(page1["items"]) == 2 and page1["next_cursor"]
    page2 = (
        await c.get("/api/cloud/changes", params={"limit": 2, "cursor": page1["next_cursor"]})
    ).json()
    assert len(page2["items"]) == 2 and page2["next_cursor"] is None
    ids = [i["id"] for i in page1["items"] + page2["items"]]
    assert ids == sorted(ids, reverse=True) and len(set(ids)) == 4
    assert page1["items"][0]["name"] == "p2" and page1["items"][0]["kind"] == "updated"
    only = (await c.get("/api/cloud/changes", params={"kind": "created"})).json()["items"]
    assert only == []
    r = await c.get("/api/cloud/changes", params={"cursor": "x1"})
    assert r.status_code == 422


async def test_ip_and_batch_lookup(filled: Any) -> None:
    c, _, _ = filled
    r = (await c.get("/api/cloud/ip/10.0.1.11")).json()
    assert r["eni_id"] == "eni-1" and r["kind"] == "secondary" and r["vpc_id"] == "vpc-1"
    assert r["subnet_id"] == "subnet-1" and r["account_id"] == ACCT and r["deleted_at"] is None
    assert (await c.get("/api/cloud/ip/10.9.9.9")).status_code == 404
    assert (await c.get("/api/cloud/ip/not-an-ip")).status_code == 422
    b = (
        await c.post(
            "/api/cloud/lookup",
            json={"ips": ["3.3.3.3", "10.9.9.9", "bad"], "ids": ["vpc-1", ACCT, "nope"]},
        )
    ).json()
    assert set(b["ips"]) == {"3.3.3.3"} and b["ips"]["3.3.3.3"]["ip_kind"] == "public"
    assert b["names"]["vpc-1"] == "production" and b["names"][ACCT] == "Prod"
    assert "nope" not in b["names"]


async def test_reads_are_409_when_off(admin: httpx.AsyncClient) -> None:
    r = await admin.put("/api/settings", json={"feature_cloud_inventory_enabled": False})
    assert r.status_code == 200
    for path in ("/api/cloud/resources", "/api/cloud/graph", "/api/cloud/changes",
                 "/api/cloud/ip/10.0.0.1"):  # fmt: skip
        assert (await admin.get(path)).status_code == 409, path
    assert (await admin.post("/api/cloud/lookup", json={})).status_code == 409
