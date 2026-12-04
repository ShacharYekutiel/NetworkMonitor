"""[1.8.1] Hostile input gets a clean 4xx, never a 500 or a dropped connection (security
hardening: the report of a connection reset on an SQL-injection-like request)."""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

import httpx
import pytest
from fastapi.routing import APIRoute

from tests.conftest import requires_db

pytestmark = requires_db

PAYLOADS = ("a\x00b", "' OR 1=1--", "1;DROP TABLE devices--", "%00", "9" * 30, "\u00ff\ufffd")


def _get_routes() -> list[tuple[str, list[str]]]:
    from netmon.app import ROUTERS

    out = []
    for router in ROUTERS:
        for r in router.routes:
            if isinstance(r, APIRoute) and "GET" in r.methods and r.path.startswith("/api/"):
                names = [p.alias or p.name for p in r.dependant.query_params]
                out.append((r.path, names))
    return out


@pytest.fixture
async def everything_on(rt: Any, admin: httpx.AsyncClient) -> httpx.AsyncClient:
    from netmon.services.features import FEATURES

    safe = [f for f in FEATURES if not f.startswith(("ai_", "assistant", "sso_", "ldap"))]
    await rt.features.apply(dict.fromkeys(safe, True))
    return admin


async def test_hostile_query_values_never_500(everything_on: httpx.AsyncClient) -> None:
    bad: list[str] = []
    for path, names in _get_routes():
        url = path.replace("{", "").replace("}", "")
        url = "/".join(
            "1" if seg.endswith("_id") or seg == "mac" else seg for seg in url.split("/")
        )
        for payload in PAYLOADS:
            for name in names or ["q"]:
                try:
                    r = await everything_on.get(url, params={name: payload})
                except Exception as exc:  # noqa: BLE001 - a dropped connection in a real server
                    bad.append(f"{path}?{name}={payload!r}: {type(exc).__name__} {exc}")
                    continue
                if r.status_code >= 500:
                    bad.append(f"{path}?{name}={payload!r}: {r.status_code} {r.text[:120]}")
    assert not bad, "\n".join(bad[:60])


@pytest.mark.parametrize("payload", PAYLOADS)
async def test_hostile_path_and_body_values_never_500(
    admin: httpx.AsyncClient, payload: str
) -> None:
    seg = quote(payload, safe="")
    for url in (f"/api/devices/{seg}", f"/api/groups/{seg}", f"/api/sensors/{seg}"):
        r = await admin.get(url)
        assert r.status_code < 500, (url, r.status_code, r.text)
    r = await admin.post("/api/groups", json={"name": payload})
    assert r.status_code < 500, r.text
    if "\x00" in payload:  # PostgreSQL text cannot hold NUL: a clean 400
        assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_value", r.text
    r = await admin.post("/api/auth/login", json={"username": payload, "password": payload})
    assert r.status_code < 500, r.text


async def test_nul_in_the_url_is_refused_early(admin: httpx.AsyncClient) -> None:
    r = await admin.get("/api/devices", params={"q": "a\x00b"})
    assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_value", r.text
    r = await admin.get("/api/devices?q=%FF%FE")  # not UTF-8: replaced, never a 500
    assert r.status_code == 200, r.text
