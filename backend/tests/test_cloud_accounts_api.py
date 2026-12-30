"""[1.10 M5] AWS inventory accounts API: feature gate (401 before 409), roles, validation, the
connection's access rules, duplicates, PATCH keeping the write-only ExternalId, delete, status,
and the audit trail without the ExternalId."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from netmon.runtime import Runtime
from tests.conftest import make_device, requires_db
from tests.p4_aws import EXT_ID, create_ak, env_setup, start_mock

pytestmark = requires_db

ACCT = "111122223333"
ROLE = f"arn:aws:iam::{ACCT}:role/netmon-inventory"


@pytest.fixture(scope="module")
def mock(tmp_path_factory: pytest.TempPathFactory) -> Any:
    m = start_mock(tmp_path_factory)
    yield m
    m.stop()


async def _feature(c: httpx.AsyncClient, on: bool) -> None:
    r = await c.put(
        "/api/settings",
        json={"feature_cloud_inventory_enabled": on, "feature_audit_enabled": True},
    )
    assert r.status_code == 200, r.text


@pytest.fixture
async def on(admin: httpx.AsyncClient) -> Any:
    await _feature(admin, True)
    yield admin
    await _feature(admin, False)


def _body(**kw: Any) -> dict[str, Any]:
    return {"account_id": ACCT, "name": "Production", "regions": ["us-east-1"], **kw}


async def test_feature_off_is_409_after_auth(admin: httpx.AsyncClient, app: Any) -> None:
    await _feature(admin, False)
    r = await admin.get("/api/cloud/accounts")
    assert r.status_code == 409 and r.json()["error"]["code"] == "feature_disabled"
    r = await admin.post("/api/cloud/accounts", json=_body())
    assert r.status_code == 409
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as anon:
        assert (await anon.get("/api/cloud/accounts")).status_code == 401


async def test_crud_and_status(on: httpx.AsyncClient, viewer: httpx.AsyncClient) -> None:
    c = on
    assert (await c.get("/api/cloud/accounts")).json() == []
    r = await c.post("/api/cloud/accounts", json=_body())
    assert r.status_code == 201, r.text
    a = r.json()
    assert a["account_id"] == ACCT and a["enabled"] is True and a["all_regions"] is False
    assert a["access"] == {"mode": "direct", "role_arn": None, "external_id_set": False}

    # reads for every signed-in user; writes for admins only
    assert (await viewer.get(f"/api/cloud/accounts/{a['id']}")).status_code == 200
    assert (await viewer.post("/api/cloud/accounts", json=_body(account_id="999988887777"))
            ).status_code == 403  # fmt: skip
    assert (await viewer.delete(f"/api/cloud/accounts/{a['id']}")).status_code == 403

    r = await c.patch(f"/api/cloud/accounts/{a['id']}", json={"name": "Prod", "regions": []})
    assert r.status_code == 422  # neither a region nor all regions
    r = await c.patch(
        f"/api/cloud/accounts/{a['id']}", json={"name": "Prod", "all_regions": True, "regions": []}
    )
    assert r.status_code == 200, r.text
    assert r.json()["name"] == "Prod" and r.json()["all_regions"] is True

    s = (await viewer.get("/api/cloud/status")).json()
    assert s["counts"] == {} and [x["account_id"] for x in s["accounts"]] == [ACCT]

    assert (await c.delete(f"/api/cloud/accounts/{a['id']}")).status_code == 204
    assert (await c.get(f"/api/cloud/accounts/{a['id']}")).status_code == 404
    assert (await c.delete(f"/api/cloud/accounts/{a['id']}")).status_code == 404


@pytest.mark.parametrize(
    "body, field",
    [
        (_body(account_id="12345"), "account_id"),
        (_body(account_id="12345678901a"), "account_id"),
        (_body(name=" "), "name"),
        (_body(regions=["us-east-1", "us-east-1"]), "regions"),
        (_body(regions=["Not a region"]), "regions"),
        (_body(regions=[]), "regions"),
        (_body(device_id=987654321), "device_id"),
        (_body(connection_id=987654321), "connection_id"),
        (_body(access={"mode": "assume_role"}), "role_arn"),
        (
            _body(
                access={"mode": "assume_role", "role_arn": "arn:aws:iam::444455556666:role/other"}
            ),  # fmt: skip
            "role_arn",
        ),
        (
            _body(access={"mode": "assume_role", "role_arn": ROLE, "external_id": "x"}),
            "external_id",
        ),  # fmt: skip
    ],
)
async def test_validation(on: httpx.AsyncClient, body: dict[str, Any], field: str) -> None:
    r = await on.post("/api/cloud/accounts", json=body)
    assert r.status_code == 422, r.text
    locs = [p for d in r.json()["error"]["details"] for p in d["loc"]]
    assert field in locs, r.json()


async def test_unknown_field_and_duplicate(on: httpx.AsyncClient) -> None:
    r = await on.post("/api/cloud/accounts", json=_body(secret_access_key="x"))
    assert r.status_code == 422
    assert (await on.post("/api/cloud/accounts", json=_body())).status_code == 201
    r = await on.post("/api/cloud/accounts", json=_body(name="Again"))
    assert r.status_code == 409 and r.json()["error"]["code"] == "conflict"


async def test_device_link(on: httpx.AsyncClient) -> None:
    dev = await make_device(on, name="aws-prod")
    r = await on.post("/api/cloud/accounts", json=_body(device_id=dev["id"]))
    assert r.status_code == 201 and r.json()["device_id"] == dev["id"]
    # deleting the device leaves the account, unlinked
    assert (await on.delete(f"/api/devices/{dev['id']}")).status_code in (200, 204)
    a = (await on.get("/api/cloud/accounts")).json()[0]
    assert a["device_id"] is None


async def test_external_id_write_only(
    rt: Runtime, on: httpx.AsyncClient, mock: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    await env_setup(rt, mock, monkeypatch)
    conn = await create_ak(on, mock)
    access = {"mode": "assume_role", "role_arn": ROLE, "external_id": EXT_ID}
    r = await on.post("/api/cloud/accounts", json=_body(connection_id=conn["id"], access=access))
    assert r.status_code == 201, r.text
    a = r.json()
    assert a["access"] == {"mode": "assume_role", "role_arn": ROLE, "external_id_set": True}
    assert EXT_ID not in r.text

    # a PATCH without the ExternalId keeps it; an explicit null clears it
    r = await on.patch(
        f"/api/cloud/accounts/{a['id']}", json={"access": {"mode": "assume_role", "role_arn": ROLE}}
    )
    assert r.json()["access"]["external_id_set"] is True
    r = await on.patch(f"/api/cloud/accounts/{a['id']}", json={"name": "Renamed"})
    assert r.json()["access"]["external_id_set"] is True
    r = await on.patch(
        f"/api/cloud/accounts/{a['id']}",
        json={"access": {"mode": "assume_role", "role_arn": ROLE, "external_id": None}},
    )
    assert r.json()["access"]["external_id_set"] is False

    # a Roles Anywhere role needs a Roles Anywhere connection
    r = await on.patch(
        f"/api/cloud/accounts/{a['id']}", json={"access": {"mode": "ra_role", "role_arn": ROLE}}
    )
    assert r.status_code == 422 and "mode" in [d["loc"][-1] for d in r.json()["error"]["details"]]

    await on.delete(f"/api/cloud/accounts/{a['id']}")
    items = (await on.get("/api/audit", params={"page_size": 200})).json()["items"]
    mine = [i for i in items if str(i.get("action", "")).startswith("aws_account.")]
    assert {i["action"] for i in mine} == {
        "aws_account.create", "aws_account.update", "aws_account.delete"
    }  # fmt: skip
    assert EXT_ID not in json.dumps(mine)


async def test_connection_in_use_by_account(
    rt: Runtime, on: httpx.AsyncClient, mock: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """cloud_accounts.connection_id is ON DELETE RESTRICT: the connection lists the account and
    its delete answers 409 (not a database error); without the account it deletes."""
    await env_setup(rt, mock, monkeypatch)
    keep = await create_ak(on, mock, "Default keys")  # the default: never the one deleted
    conn = await create_ak(on, mock, "Inventory keys")
    assert keep["id"] != conn["id"]
    a = (await on.post("/api/cloud/accounts", json=_body(connection_id=conn["id"]))).json()
    got = (await on.get(f"/api/cloud/connections/{conn['id']}")).json()
    assert {"kind": "cloud_inventory", "id": a["id"], "name": "Production",
            "access_mode": "direct"} in got["used_by"]  # fmt: skip
    r = await on.delete(f"/api/cloud/connections/{conn['id']}")
    assert r.status_code == 409, r.text
    assert r.json()["error"]["details"] == [{"used_by": ["cloud_inventory"]}]
    # both rows are intact after the refused delete
    assert (await on.get(f"/api/cloud/connections/{conn['id']}")).status_code == 200
    kept = (await on.get(f"/api/cloud/accounts/{a['id']}")).json()
    assert kept["connection_id"] == conn["id"]
    assert (await on.delete(f"/api/cloud/accounts/{a['id']}")).status_code == 204
    assert (await on.delete(f"/api/cloud/connections/{conn['id']}")).status_code == 204
