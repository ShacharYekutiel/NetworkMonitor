"""[1.8.1] Order of checks and information exposure (security hardening item 8).

* An unauthenticated caller gets ``401`` from every API endpoint that needs a login, whatever
  the state of the feature that guards it (``409 feature_disabled`` would tell an anonymous
  caller which features are turned on).
* The interactive API documentation and the OpenAPI description need a login.
* No ``server`` response header.
"""

from __future__ import annotations

import re
from typing import Any

import httpx
import pytest
from fastapi.routing import APIRoute

from tests.conftest import requires_db

pytestmark = requires_db

# endpoints that are public on purpose (login, first setup, health, public settings, SSO
# sign-in flows, the NOC wall-screen and its token-based endpoints)
PUBLIC = (
    re.compile(r"^/api/health"),
    re.compile(r"^/api/setup"),
    re.compile(r"^/api/settings/public$"),
    re.compile(r"^/api/auth/login$"),
    re.compile(r"^/api/auth/(sso/kerberos|oidc/start|oidc/callback)$"),
    re.compile(r"^/api/kiosk/view$"),
    re.compile(r"^/api/test/clock$"),  # test mode only (404 otherwise)
    re.compile(r"^/api/ws$"),
)


def _api_routes(app: Any) -> list[tuple[str, str]]:
    """(method, path) of every API endpoint, through the routers the app includes."""
    from netmon.app import ROUTERS

    out: list[tuple[str, str]] = []
    for router in ROUTERS:
        for r in router.routes:
            if not isinstance(r, APIRoute) or not r.path.startswith("/api/"):
                continue
            for m in sorted(r.methods - {"HEAD", "OPTIONS"}):
                out.append((m, r.path))
    return out


def _concrete(path: str) -> str:
    return re.sub(r"\{[^}]+\}", "1", path)


async def test_anonymous_gets_401_before_feature_state(app: Any, admin: httpx.AsyncClient) -> None:
    """Every feature is OFF (fresh install). Before 1.8.1 an anonymous request to a feature's
    endpoint answered 409 feature_disabled (or 404 for an unknown id) instead of 401."""
    leaks: list[str] = []
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as anon:
        for method, path in _api_routes(app):
            if any(p.search(path) for p in PUBLIC):
                continue
            url = _concrete(path)
            kw: dict[str, Any] = {}
            if method in ("POST", "PUT", "PATCH"):
                kw["json"] = {}
            r = await anon.request(method, url, **kw)
            if r.status_code != 401:
                leaks.append(f"{method} {path} -> {r.status_code} {r.text[:80]}")
    assert not leaks, "\n".join(leaks)


async def test_feature_state_is_still_reported_after_login(admin: httpx.AsyncClient) -> None:
    """A signed-in user still gets 409 feature_disabled from a feature that is OFF."""
    r = await admin.get("/api/flows/exporters")
    assert r.status_code == 409, r.text
    assert r.json()["error"]["code"] == "feature_disabled"


@pytest.mark.parametrize("path", ["/api/docs", "/api/openapi.json", "/api/redoc"])
async def test_api_docs_need_a_login(
    app: Any, admin: httpx.AsyncClient, viewer: httpx.AsyncClient, path: str
) -> None:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as anon:
        r = await anon.get(path)
        # ReDoc is not served at all: the same 404 as any unknown API path
        assert r.status_code == (404 if path == "/api/redoc" else 401), (path, r.status_code)
    r = await viewer.get(path)
    if path == "/api/redoc":
        assert r.status_code == 404  # not served
        return
    assert r.status_code == 200, r.text
    if path == "/api/openapi.json":
        assert r.json()["info"]["title"] == "NetworkMonitor"
    else:
        assert "swagger" in r.text.lower()
        assert r.headers["x-frame-options"] == "DENY"


async def test_no_server_header() -> None:
    """uvicorn sends `server: uvicorn` unless told not to: the serve command turns it off."""
    from netmon import cli

    cfg = cli.uvicorn_config_kwargs(host="127.0.0.1", port=1, log_level="info")
    assert cfg["server_header"] is False
