"""[1.11 stage I] The shared cloud layer's endpoints (api.md "[1.11 stage I] Shared cloud layer"):
one stepped Test (`POST /api/cloud/test`, `target`), one policy endpoint (`POST
/api/cloud/policy`, `for`), the removed `/api/aws/*` and per-scope search paths (no redirect,
H10), and the API-token bar on the moved paths. No AWS call is made by any request here."""

from __future__ import annotations

import httpx
import pytest

from netmon.aws import policies
from netmon.cloud import project
from tests.conftest import requires_db

pytestmark = requires_db


async def _feat(c: httpx.AsyncClient, **kw: bool) -> None:
    r = await c.put("/api/settings", json={f"feature_{k}_enabled": v for k, v in kw.items()})
    assert r.status_code == 200, r.text


async def test_test_targets_and_their_gates(admin: httpx.AsyncClient) -> None:
    await _feat(admin, cloud_inventory=False, cloud_traffic=False)
    # the default target is the account (1.10's POST /api/cloud/test body)
    r = await admin.post("/api/cloud/test", json={"account_id": 1})
    assert r.status_code == 409 and r.json()["error"]["details"] == [{"feature": "cloud_inventory"}]
    r = await admin.post("/api/cloud/test", json={"target": "traffic_source", "source_id": 1})
    assert r.status_code == 409 and r.json()["error"]["details"] == [{"feature": "cloud_traffic"}]
    # a connection is configuration: no toggle; an unknown one is 404 before any call
    r = await admin.post("/api/cloud/test", json={"target": "connection", "connection_id": 999})
    assert r.status_code == 404, r.text
    r = await admin.post("/api/cloud/test", json={"target": "nope"})
    assert r.status_code == 422 and r.json()["error"]["details"][0]["loc"] == ["body", "target"]
    r = await admin.post("/api/cloud/test", json={"target": "connection", "bogus": 1})
    assert r.status_code == 422 and r.json()["error"]["details"][0]["loc"] == ["body", "bogus"]
    r = await admin.post(
        "/api/cloud/test", content=b"{", headers={"content-type": "application/json"}
    )
    assert r.status_code == 400
    await _feat(admin, cloud_inventory=True)
    try:
        r = await admin.post("/api/cloud/test", json={"account_id": 999})
        assert r.status_code == 404, r.text
    finally:
        await _feat(admin, cloud_inventory=False)


async def test_one_policy_endpoint(admin: httpx.AsyncClient, viewer: httpx.AsyncClient) -> None:
    r = await admin.post("/api/cloud/policy", json={})
    assert r.status_code == 422 and r.json()["error"]["details"][0]["loc"] == ["body", "for"]
    r = await admin.post("/api/cloud/policy", json={"for": "inventory"})
    assert r.status_code == 409  # cloud_inventory OFF
    r = await admin.post("/api/cloud/policy", json={"for": "traffic_source", "source_id": 1})
    assert r.status_code == 409 and r.json()["error"]["details"] == [{"feature": "cloud_traffic"}]
    r = await admin.post("/api/cloud/policy", json={"for": "connection", "connection_id": 999})
    assert r.status_code == 404
    r = await admin.post("/api/cloud/policy", json={"for": "connection"})
    assert r.status_code == 422
    assert (await viewer.post("/api/cloud/policy", json={"for": "inventory"})).status_code == 403
    await _feat(admin, cloud_inventory=True)
    try:
        got = await admin.post("/api/cloud/policy", json={"for": "inventory"})
        assert got.status_code == 200, got.text
        old = (await admin.get("/api/cloud/policy")).json()  # unchanged since 1.10
        assert got.json() == old
        assert old["policy"] == policies.inventory_policy()
        assert old["policy"]["Statement"][0]["Action"] == project.required_actions()
        r = await admin.post("/api/cloud/policy", json={"for": "inventory", "x": 1})
        assert r.status_code == 422
    finally:
        await _feat(admin, cloud_inventory=False)


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/aws/connections"),
        ("POST", "/api/aws/connections/test"),
        ("POST", "/api/aws/external-id"),
        ("GET", "/api/aws/flowlogs/sources"),
        ("POST", "/api/aws/flowlogs/test"),
        ("POST", "/api/aws/flowlogs/policies"),
        ("POST", "/api/aws/connections/1/policies"),
        ("GET", "/api/flows/device/records"),
        ("GET", "/api/flows/cloud/records"),
        ("GET", "/api/flows/cloud/filter"),
        ("GET", "/api/flows/device/suggest"),
    ],
)
async def test_removed_paths_are_gone(admin: httpx.AsyncClient, method: str, path: str) -> None:
    """H10: removed, no redirect (an old client gets a clear 404 / 405, never a 3xx)."""
    r = await admin.request(method, path, json={} if method == "POST" else None)
    assert r.status_code in (404, 405, 409), (path, r.status_code, r.text)
    assert not 300 <= r.status_code < 400


async def test_search_needs_a_source(admin: httpx.AsyncClient) -> None:
    await _feat(admin, flows=True)
    try:
        r = await admin.get("/api/flows/search/records")
        assert r.status_code == 422
        assert r.json()["error"]["details"][0]["loc"] == ["query", "source"]
        r = await admin.get("/api/flows/search/records", params={"source": "cloud"})
        assert r.status_code == 409  # cloud_traffic OFF
        assert r.json()["error"]["details"] == [{"feature": "cloud_traffic"}]
        # the device source still needs the on-prem search setting (OFF by default)
        r = await admin.get("/api/flows/search/records", params={"source": "device"})
        assert r.status_code == 409, r.text
        await admin.put("/api/settings", json={"flows_device_search_enabled": True})
        r = await admin.get(
            "/api/flows/search/records", params={"source": "device", "action": "reject"}
        )
        assert r.status_code == 422
        assert r.json()["error"]["details"][0]["loc"] == ["query", "action"]
        r = await admin.get(
            "/api/flows/search/suggest", params={"source": "device", "field": "vpc"}
        )
        assert r.status_code == 422
    finally:
        await admin.put("/api/settings", json={"flows_device_search_enabled": False})
        await _feat(admin, flows=False)


async def test_api_tokens_barred_on_moved_paths(admin: httpx.AsyncClient, rt: object) -> None:
    from netmon.auth.tokens import BARRED_PREFIXES

    for p in ("/api/cloud/connections", "/api/cloud/external-id", "/api/cloud/traffic/",
              "/api/cloud/test"):  # fmt: skip
        assert any(p.startswith(b) for b in BARRED_PREFIXES), p
