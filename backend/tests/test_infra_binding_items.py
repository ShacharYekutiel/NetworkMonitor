"""[infra-S3] S3-12 list items of a binding (IT.8.5a) and companion bindings: PATCH with added /
removed items (a removed item with sensors needs `removed_items`: keep detaches, pause pauses,
delete deletes; added items get their sensors; the audit lists the item ids), the setting
`infra_param_list_max_items` (422 with `cap` and `setting`), companions in the dry run (one full
preview each, nothing stored) and on apply (one transaction, all or nothing, one audit row each),
and the items' notes in `BindingPreview.warnings`."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from tests.conftest import make_device, requires_db

pytestmark = requires_db


def _log(i: str, log: str) -> dict[str, Any]:
    return {"id": i, "log": log, "sources": [], "event_ids": [], "types": ["error"]}


@pytest.fixture
async def servers(rt: Any, admin: httpx.AsyncClient) -> AsyncIterator[httpx.AsyncClient]:
    await admin.put("/api/settings", json={"feature_audit_enabled": True})
    rt.features.values["infra_servers"] = True
    try:
        yield admin
    finally:
        rt.features.values.pop("infra_servers", None)


async def _q(rt: Any, sql: str, **p: Any) -> list[Any]:
    async with rt.sessionmaker() as s:
        return list((await s.execute(text(sql), p)).all())


async def _item_sensors(rt: Any, bid: int) -> dict[str, Any]:
    rows = await _q(
        rt,
        "SELECT id, enabled, status, config FROM sensors WHERE config->>'binding_id' = :b "
        "AND config ? 'item'",
        b=str(bid),
    )
    return {r.config["item"]["id"]: r for r in rows}


async def test_patch_items_removed_items_and_audit(rt: Any, servers: httpx.AsyncClient) -> None:
    admin = servers
    d = await make_device(admin, name="app1", host="192.0.2.60", infra_kind="server")
    logs = [_log("application", "Application"), _log("system", "System"), _log("setup", "Setup")]
    r = await admin.post(f"/api/devices/{d['id']}/bindings",
                         json={"template_id": "windows_app_generic",
                               "params": {"event_logs": logs}})  # fmt: skip
    assert r.status_code == 201, r.text
    bid = r.json()["id"]
    before = await _item_sensors(rt, bid)
    assert set(before) == {"application", "system", "setup"}
    url = f"/api/bindings/{bid}"
    # removing items with sensors needs the choice
    r = await admin.patch(url, json={"params": {"event_logs": logs[:1]}})
    assert r.status_code == 422 and r.json()["error"]["details"][0]["loc"] == [
        "body", "removed_items"]  # fmt: skip
    # pause one, keep one (detached), then delete one; add one
    r = await admin.patch(url, json={"params": {"event_logs": [logs[0], logs[2]]},
                                     "removed_items": "pause"})  # fmt: skip
    assert r.status_code == 200, r.text
    s = (await _item_sensors(rt, bid))["system"]
    assert s.enabled is False and s.status == "paused"
    r = await admin.patch(url, json={"params": {"event_logs": [logs[0]]},
                                     "removed_items": "keep"})  # fmt: skip
    assert r.status_code == 200, r.text
    kept = (await _q(rt, "SELECT config FROM sensors WHERE id = :i", i=before["setup"].id))[0]
    assert kept.config["binding_id"] is None and kept.config["detached_snapshot"] is not None
    r = await admin.patch(url, json={"params": {"event_logs": [_log("dns", "DNS Server")]},
                                     "removed_items": "delete"})  # fmt: skip
    assert r.status_code == 200, r.text
    now = await _item_sensors(rt, bid)
    # application deleted, dns added; the paused `system` sensor stays (paused, history kept)
    assert set(now) == {"dns", "system"} and now["system"].enabled is False
    assert not await _q(rt, "SELECT 1 FROM sensors WHERE id = :i", i=before["application"].id)
    rows = await _q(rt, "SELECT changes FROM audit_log WHERE action = 'binding.update' "
                        "ORDER BY id")  # fmt: skip
    last = rows[-1].changes if isinstance(rows[-1].changes, dict) else json.loads(rows[-1].changes)
    assert last["items_added"] == [None, {"event_logs": ["dns"]}]
    assert last["items_removed"][1]["event_logs"] == ["application"]
    assert last["removed_items"] == [None, "delete"]


async def test_list_cap_setting(rt: Any, servers: httpx.AsyncClient) -> None:
    admin = servers
    d = await make_device(admin, name="app2", host="192.0.2.61", infra_kind="server")
    r = await admin.put("/api/settings", json={"infra_param_list_max_items": 2})
    assert r.status_code == 200, r.text
    assert (await admin.get("/api/settings")).json()["infra_param_list_max_items"] == 2
    logs = [_log(f"l{i}", f"Log{i}") for i in range(3)]
    r = await admin.post(f"/api/devices/{d['id']}/bindings",
                         json={"template_id": "windows_app_generic",
                               "params": {"event_logs": logs}, "dry_run": True})  # fmt: skip
    assert r.status_code == 422, r.text
    det = r.json()["error"]["details"][0]
    assert det["loc"] == ["body", "params", "event_logs"]
    assert (det["cap"], det["setting"]) == (2, "infra_param_list_max_items")


async def test_companions_dry_run_and_apply(rt: Any, servers: httpx.AsyncClient) -> None:
    admin = servers
    d = await make_device(admin, name="app3", host="192.0.2.62", infra_kind="server")
    url = f"/api/devices/{d['id']}/bindings"
    paths = {"paths": [{"id": "health", "path": "/health", "scheme": "http"}]}
    body = {"template_id": "windows_app_generic",
            "companions": [{"template_id": "http_paths", "params": paths}]}  # fmt: skip
    r = await admin.post(url, json={**body, "dry_run": True})
    assert r.status_code == 200, r.text
    pv = r.json()
    assert [c["template_id"] for c in pv["companions"]] == ["http_paths"]
    assert any("not encrypted" in w or "health" in w for w in pv["companions"][0]["warnings"])
    assert not await _q(rt, "SELECT 1 FROM template_bindings")
    # a companion's error: 422 at its index, nothing created (dry run and apply)
    bad = {
        **body,
        "companions": [{"template_id": "http_paths", "params": {"paths": [{"id": "x"}]}}],
    }
    for dry in (True, False):
        r = await admin.post(url, json={**bad, "dry_run": dry})
        assert r.status_code == 422, r.text
        assert r.json()["error"]["details"][0]["loc"][:3] == ["body", "companions", 0]
    assert not await _q(rt, "SELECT 1 FROM template_bindings")
    r = await admin.post(url, json=body)
    assert r.status_code == 201, r.text
    got = await _q(rt, "SELECT template_id FROM template_bindings ORDER BY id")
    assert [g.template_id for g in got] == ["windows_app_generic", "http_paths"]
    n = await _q(rt, "SELECT count(*) AS n FROM audit_log WHERE action = 'binding.create'")
    assert n[0].n == 2
    # every preview carries `companions` ([] without)
    d2 = await make_device(admin, name="app4", host="192.0.2.63", infra_kind="server")
    r = await admin.post(f"/api/devices/{d2['id']}/bindings",
                         json={"template_id": "windows_server", "dry_run": True})  # fmt: skip
    assert r.json()["companions"] == []
