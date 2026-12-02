"""[dash-D1] D1-B9: the dashboards toggle and the [dash-D1] limit keys through `PUT /api/settings`,
the dashboards router in `create_app`, `features.changed` on toggling."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
import pytest

from netmon.runtime import Runtime
from netmon.services.features import FEATURES
from netmon.services.settings import DASHBOARD_LIMITS
from tests.conftest import requires_db

pytestmark = requires_db


async def test_defaults_off_and_router_wired(admin: httpx.AsyncClient) -> None:
    s = (await admin.get("/api/settings")).json()
    assert s["feature_dashboards_enabled"] is False
    for key, (default, _lo, _hi) in DASHBOARD_LIMITS.items():
        assert s[key] == default, key
    pub = (await admin.get("/api/settings/public")).json()["features"]
    assert pub["dashboards"] is False
    # the router is part of create_app: OFF -> 409 feature_disabled (not 404)
    r = await admin.get("/api/dashboards")
    assert r.status_code == 409 and r.json()["error"]["code"] == "feature_disabled"


async def test_toggle_dashboards_emits_features_changed(
    rt: Runtime, admin: httpx.AsyncClient
) -> None:
    q: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    rt.hub.listeners.append(q)
    try:
        r = await admin.put("/api/settings", json={"feature_dashboards_enabled": True})
        assert r.status_code == 200, r.text
        assert r.json()["feature_dashboards_enabled"] is True
        assert rt.features.enabled("dashboards")
        msgs = []
        while not q.empty():
            msgs.append(q.get_nowait())
        changed = [m for m in msgs if m["type"] == "features.changed"]
        assert changed and changed[-1]["data"]["features"]["dashboards"] is True
        assert (await admin.get("/api/settings/public")).json()["features"]["dashboards"] is True
        r = await admin.get("/api/dashboards")
        assert r.status_code == 200, r.text
    finally:
        rt.hub.listeners.remove(q)
        r = await admin.put("/api/settings", json={"feature_dashboards_enabled": False})
        assert r.status_code == 200
    assert not rt.features.enabled("dashboards")
    assert (await admin.get("/api/dashboards")).status_code == 409


@pytest.mark.parametrize("key", sorted(DASHBOARD_LIMITS))
async def test_limit_keys_ranges(admin: httpx.AsyncClient, key: str) -> None:
    default, lo, hi = DASHBOARD_LIMITS[key]
    for good in (lo, hi):
        r = await admin.put("/api/settings", json={key: good})
        assert r.status_code == 200, (key, good, r.text)
        assert r.json()[key] == good
        assert (await admin.get("/api/settings")).json()[key] == good
    for bad in (lo - 1, hi + 1, "x", True, 1.5):
        r = await admin.put("/api/settings", json={key: bad})
        assert r.status_code == 422, (key, bad, r.text)
    assert (await admin.get("/api/settings")).json()[key] == hi  # nothing applied
    # null / omitted keeps
    r = await admin.put("/api/settings", json={key: None})
    assert r.status_code == 200 and r.json()[key] == hi
    r = await admin.put("/api/settings", json={key: default})
    assert r.json()[key] == default


async def test_ws_limit_reaches_the_socket_reader(rt: Runtime, admin: httpx.AsyncClient) -> None:
    from netmon.api.ws import _max_ids

    assert await _max_ids(rt) == DASHBOARD_LIMITS["ws_subscription_max_ids"][0]
    r = await admin.put("/api/settings", json={"ws_subscription_max_ids": 100})
    assert r.status_code == 200
    assert await _max_ids(rt) == 100
    await admin.put("/api/settings", json={"ws_subscription_max_ids": 5000})


async def test_legacy_teams_key_is_ignored(admin: httpx.AsyncClient) -> None:
    """[teams-T] the 2b-3 Teams-channel toggle key is never the teams feature: accepted and
    ignored (not stored, not returned), whatever the registry holds."""
    r = await admin.put("/api/settings", json={"feature_teams_enabled": True})
    assert r.status_code == 200 and "feature_teams_enabled" not in r.json()
    if "user_teams" in FEATURES:
        assert r.json()["feature_user_teams_enabled"] is False


async def test_user_teams_toggle_before_t_b2_is_ignored(admin: httpx.AsyncClient) -> None:
    if "user_teams" in FEATURES:
        pytest.skip("user_teams registered: covered by tests/test_teams_api.py")
    r = await admin.put("/api/settings", json={"feature_user_teams_enabled": True})
    assert r.status_code == 200 and "feature_user_teams_enabled" not in r.json()


async def test_viewer_cannot_write(viewer: httpx.AsyncClient) -> None:
    r = await viewer.put("/api/settings", json={"feature_dashboards_enabled": True})
    assert r.status_code == 403
