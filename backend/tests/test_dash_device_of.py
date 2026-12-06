"""[infra-S3] S3-12 D1 scope `device_of` (api.md: the device of a binding variable's binding): a
template_sensor over a template bound on that device answers its sensor; a template not bound
there → `state: "unavailable"`, `reason: "not_bound"`, `reason_detail: <template id>` (no new
widget state); never data of another device."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest

from tests.conftest import make_device, requires_db

pytestmark = requires_db


@pytest.fixture
async def servers(rt: Any, admin: httpx.AsyncClient) -> AsyncIterator[httpx.AsyncClient]:
    from netmon.dashboards.data import engine

    rt.features.values["infra_servers"] = True
    rt.features.values["dashboards"] = True
    engine.cache_of(rt).clear()
    try:
        yield admin
    finally:
        rt.features.values.pop("infra_servers", None)
        rt.features.values.pop("dashboards", None)


def _definition() -> dict[str, Any]:
    ts = {"template": "windows_server", "sensor": "uptime", "channel": "uptime",
          "scope": {"device_of": "app"}}  # fmt: skip
    return {
        "schema": 1,
        "variables": [
            {
                "key": "app",
                "type": "binding",
                "label": "App",
                "filter": {"template": "windows_app_generic"},
            }
        ],  # fmt: skip
        "widgets": [
            {
                "id": "v",
                "type": "value",
                "x": 0,
                "y": 0,
                "w": 6,
                "h": 2,
                "bind": {"template_sensor": ts},
                "options": {},
            }
        ],  # fmt: skip
    }


async def _bind(admin: httpx.AsyncClient, dev: int, tid: str) -> int:
    r = await admin.post(f"/api/devices/{dev}/bindings", json={"template_id": tid})
    assert r.status_code == 201, r.text
    return int(r.json()["id"])


async def test_device_of(rt: Any, servers: httpx.AsyncClient) -> None:
    admin = servers
    d1 = await make_device(admin, name="srv-a", host="192.0.2.70", infra_kind="server")
    d2 = await make_device(admin, name="srv-b", host="192.0.2.71", infra_kind="server")
    app1 = await _bind(admin, d1["id"], "windows_app_generic")
    await _bind(admin, d1["id"], "windows_server")
    app2 = await _bind(admin, d2["id"], "windows_app_generic")  # no windows_server on d2

    async def widget(app: int) -> dict[str, Any]:
        body = {"definition": _definition(), "variables": {"app": app}}
        r = await admin.post("/api/dashboards/data-preview", json=body)
        assert r.status_code == 200, r.text
        return r.json()["widgets"]["v"]

    w = await widget(app1)
    assert w["state"] != "unavailable", w
    assert set(w["deps"]["device_ids"]) <= {d1["id"]}
    w = await widget(app2)
    assert (w["state"], w["reason"], w["reason_detail"]) == (
        "unavailable", "not_bound", "windows_server")  # fmt: skip
    assert d1["id"] not in (w.get("deps") or {}).get("device_ids", [])  # never the other device
