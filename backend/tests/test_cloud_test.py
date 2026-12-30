"""[1.10] The AWS inventory account Test (POST /api/cloud/test) and the expected IAM policy
(GET /api/cloud/policy), against the in-process fake AWS: the chain steps, the account check,
the regions, the readable first region, refused actions as warnings (never a failure), network
causes with the connection Test's hints, last_test on a saved account, no secret anywhere."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from netmon.aws import transport as tp
from netmon.cloud import project
from netmon.runtime import Runtime
from tests.cloud_fake import SECRET_MESSAGE, Fake
from tests.conftest import requires_db
from tests.p4_aws import EXT_ID, create_ak, env_setup, start_mock

pytestmark = requires_db

ACCT = "111122223333"
REGION = "eu-west-1"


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
    monkeypatch.setattr(rt.cloud, "autorun", False)
    r = await admin.put("/api/settings", json={"feature_cloud_inventory_enabled": True})
    assert r.status_code == 200, r.text
    conn = await create_ak(admin, mock)
    r = await admin.post(
        "/api/cloud/accounts",
        json={"account_id": ACCT, "name": "Prod", "connection_id": conn["id"],
              "regions": [REGION]},
    )  # fmt: skip
    assert r.status_code == 201, r.text
    try:
        yield admin, fake, r.json(), conn
    finally:
        tp.set_transport_factory(None)
        await admin.put("/api/settings", json={"feature_cloud_inventory_enabled": False})


def _step(res: dict[str, Any], name: str) -> dict[str, Any]:
    return next(s for s in res["steps"] if s["step"] == name)


async def test_saved_account_ok_and_last_test(lab: Any) -> None:
    c, fake, acct, _ = lab
    r = await c.post("/api/cloud/test", json={"account_id": acct["id"]})
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["ok"] is True and res["error"] is None, res
    names = [s["step"] for s in res["steps"]]
    assert names[0] == "config" and "identity" in names
    assert names[-4:] == ["account", "regions", f"ec2:{REGION}", "permissions"]
    assert res["regions"] == [REGION] and res["missing"] == [] and res["warnings"] == []
    # every inventory call was probed, nothing else was sent to EC2
    sent = {a for svc, _, a in fake.calls if svc == "ec2"}
    assert sent == {t.action.split(":")[1] for t in project.TYPES} | {"DescribeRegions"}
    got = (await c.get(f"/api/cloud/accounts/{acct['id']}")).json()["last_test"]
    assert got["ok"] is True and got["account"] == ACCT and got["missing"] == []
    assert got["by"] and got["at"]


async def test_refused_action_is_a_warning_with_its_hint(lab: Any) -> None:
    c, fake, acct, _ = lab
    fake.modes["DescribeNatGateways"] = "denied"
    fake.modes["DescribeSecurityGroupRules"] = "denied"
    res = (await c.post("/api/cloud/test", json={"account_id": acct["id"]})).json()
    assert res["ok"] is True  # a missing permission never fails the Test
    assert res["missing"] == ["ec2:DescribeNatGateways", "ec2:DescribeSecurityGroupRules"]
    assert res["warnings"] == ["missing:ec2:DescribeNatGateways",
                               "missing:ec2:DescribeSecurityGroupRules"]  # fmt: skip
    perm = _step(res, "permissions")
    assert perm["ok"] is True and perm["detail"].startswith("warning: 2")
    assert {h["values"]["action"] for h in perm["hints"]} == set(res["missing"])
    assert SECRET_MESSAGE not in json.dumps(res) and "SECRETPOLICYDOC" not in json.dumps(res)


async def test_identity_in_another_account_fails_at_account(lab: Any) -> None:
    c, fake, acct, _ = lab
    fake.identity = "999999999999"
    res = (await c.post("/api/cloud/test", json={"account_id": acct["id"]})).json()
    assert res["ok"] is False and res["error"]["code"] == "account_mismatch"
    st = _step(res, "account")
    assert st["ok"] is False and st["hints"][0]["values"] == {
        "got": "999999999999", "account": ACCT
    }  # fmt: skip
    assert [a for svc, _, a in fake.calls if svc == "ec2"] == []


async def test_a_region_not_enabled_fails_at_regions(lab: Any) -> None:
    c, _, acct, _ = lab
    res = (
        await c.post("/api/cloud/test", json={"account_id": acct["id"],
                                               "account": {"regions": [REGION, "ap-east-1"]}})
    ).json()  # fmt: skip
    assert res["ok"] is False and res["error"]["code"] == "regions_not_enabled"
    assert _step(res, "regions")["hints"][0]["values"] == {"regions": "ap-east-1"}


async def test_all_regions_and_describe_vpcs_refused(lab: Any) -> None:
    c, fake, acct, _ = lab
    fake.enabled_regions = ["eu-west-1", "us-east-1"]
    fake.modes["DescribeVpcs"] = "denied"
    res = (
        await c.post("/api/cloud/test", json={"account_id": acct["id"],
                                               "account": {"all_regions": True}})
    ).json()  # fmt: skip
    assert res["regions"] == ["eu-west-1", "us-east-1"]
    assert res["ok"] is False and res["error"]["code"] == "aws_ec2_access_denied"
    st = _step(res, "ec2:eu-west-1")
    assert st["hints"][0]["values"]["action"] == "ec2:DescribeVpcs"
    # a Test with unsaved changes never touches last_test
    assert (await c.get(f"/api/cloud/accounts/{acct['id']}")).json()["last_test"] is None


async def test_network_cause_uses_the_connection_tests_hints(
    rt: Runtime, lab: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    c, fake, acct, _ = lab

    def broken(_cfg: Any = None) -> httpx.MockTransport:
        def handle(request: httpx.Request) -> httpx.Response:
            if "/ec2/" in request.headers.get("authorization", ""):
                raise httpx.ConnectError("[Errno -2] Name or service not known", request=request)
            return fake.handle(request)

        return httpx.MockTransport(handle)

    tp.set_transport_factory(broken)
    res = (await c.post("/api/cloud/test", json={"account_id": acct["id"]})).json()
    assert res["ok"] is False and res["error"]["code"] == "aws_network"
    st = _step(res, "regions")
    codes = [h["code"] for h in st["hints"]]
    assert codes[-1] == "vpc_endpoint_or_proxy" and st["hints"][-1]["values"]["service"] == "ec2"


async def test_unsaved_account_and_external_id_never_returned(lab: Any) -> None:
    c, _, _, conn = lab
    role = f"arn:aws:iam::{ACCT}:role/netmon-inventory"
    body = {"account": {"account_id": ACCT, "name": "Draft", "connection_id": conn["id"],
                        "regions": [REGION],
                        "access": {"mode": "assume_role", "role_arn": role,
                                   "external_id": EXT_ID}}}  # fmt: skip
    r = await c.post("/api/cloud/test", json=body)
    assert r.status_code == 200, r.text
    assert EXT_ID not in r.text
    res = r.json()
    assert _step(res, "config")["ok"] is True
    bad = {"account": {"account_id": "12", "name": "x", "regions": [REGION]}}
    res = (await c.post("/api/cloud/test", json=bad)).json()
    assert res["ok"] is False and res["error"]["code"] == "validation_error"
    r = await c.post("/api/cloud/test", json={})
    assert r.status_code == 422


async def test_viewer_and_off(
    lab: Any, viewer: httpx.AsyncClient, admin: httpx.AsyncClient
) -> None:
    _, _, acct, _ = lab
    assert (
        await viewer.post("/api/cloud/test", json={"account_id": acct["id"]})
    ).status_code == 403
    p = (await viewer.get("/api/cloud/policy")).json()
    assert p["actions"] == project.required_actions()
    (stmt,) = p["policy"]["Statement"]
    assert stmt["Effect"] == "Allow" and stmt["Action"] == p["actions"] and stmt["Resource"] == "*"
    assert all(a.split(":")[1].startswith(("Describe", "GetCallerIdentity")) for a in p["actions"])
    await admin.put("/api/settings", json={"feature_cloud_inventory_enabled": False})
    assert (await admin.get("/api/cloud/policy")).status_code == 409
    assert (await admin.post("/api/cloud/test", json={"account_id": 1})).status_code == 409
