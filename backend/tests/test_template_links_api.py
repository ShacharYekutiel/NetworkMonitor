"""[1.11 stage B] One template list by kind, one link endpoint for both schemas, the templates
tab and the unlink with a preview (api.md § [1.11 stage B]). Runs in both DB modes (the suite's
mode). Toggles OFF: only device templates are offered and schema-2 links stay hidden / refused
exactly as the 1.10 binding routes."""

from __future__ import annotations

import json
from typing import Any

import asyncpg
import httpx
import pytest

from tests import test_infra_bindings as _ib
from tests.conftest import _plain, make_device, requires_db

pytestmark = requires_db

# the schema-2 test template and its HTTP appliance (fixtures of the 1.10 binding tests)
appliance = _ib.appliance
templates = _ib.templates
infra = _ib.infra
SECRET = "tl-very-secret-community"


async def _sql(rt: Any, sql: str, *args: Any) -> list[Any]:
    conn = await asyncpg.connect(_plain(rt.settings.database_url))
    try:
        return list(await conn.fetch(sql, *args))
    finally:
        await conn.close()


async def _switch(c: httpx.AsyncClient, name: str = "sw-b") -> dict[str, Any]:
    d = await make_device(c, name=name, snmp_credentials={"version": "v2c", "community": SECRET})
    r = await c.put(f"/api/devices/{d['id']}/kind", json={"kind": "switch"})
    assert r.status_code == 200, r.text
    return d


async def _link_ping(c: httpx.AsyncClient, device_id: int) -> dict[str, Any]:
    r = await c.post(
        f"/api/devices/{device_id}/template-links", json={"template_id": "generic_ping"}
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["schema"] == 1 and isinstance(body["link_id"], int), body
    return body


async def _tab(c: httpx.AsyncClient, device_id: int) -> dict[str, Any]:
    r = await c.get(f"/api/devices/{device_id}/template-links")
    assert r.status_code == 200, r.text
    return r.json()


async def _preview(c: httpx.AsyncClient, link_id: int, choice: str) -> dict[str, Any]:
    r = await c.get(f"/api/template-links/{link_id}/unlink", params={"choice": choice})
    assert r.status_code == 200, r.text
    return r.json()


# ------------------------------------------------------------------ templates by kind
async def test_templates_by_kind_toggles_off(admin: httpx.AsyncClient) -> None:
    d = await _switch(admin)
    r = await admin.get(f"/api/devices/{d['id']}/templates")
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["kind"], body["kind_source"]) == ("switch", "manual")
    items = body["items"]
    assert items and all(i["schema"] == 1 for i in items)
    assert all(i["fits"] for i in items)
    ids = [i["id"] for i in items]
    assert "generic_ping" in ids and "printer" not in ids
    rec = [i for i in items if i["recommended"]]
    assert len(rec) == 1 and items[0] is not None and items[0]["recommended"]
    assert rec[0]["why"][0] == "best_match"
    assert set(items[0]) == {
        "id", "schema", "name", "description", "vendor", "version", "source", "fits",
        "recommended", "why", "requires", "applies_to", "links", "link", "params_required",
    }  # fmt: skip
    every = (await admin.get(f"/api/devices/{d['id']}/templates", params={"all": "true"})).json()
    all_items = every["items"]
    assert len(all_items) > len(items)
    assert all(i["schema"] == 1 for i in all_items)  # toggles OFF: no service template at all
    printer = next(i for i in all_items if i["id"] == "printer")
    assert printer["fits"] is False and printer["why"] == []
    # the order: recommended, fitting, the rest
    ranks = [0 if i["recommended"] else 1 if i["fits"] else 2 for i in all_items]
    assert ranks == sorted(ranks)
    assert SECRET not in r.text + json.dumps(every)


async def test_service_templates_follow_the_area_toggles(
    rt: Any, admin: httpx.AsyncClient, feats: Any
) -> None:
    d = await make_device(admin, name="srv-b", infra_kind="server")

    async def schema2(params: dict[str, str] | None = None) -> list[dict[str, Any]]:
        r = await admin.get(f"/api/devices/{d['id']}/templates", params=params)
        assert r.status_code == 200, r.text
        return [i for i in r.json()["items"] if i["schema"] == 2]

    assert await schema2({"all": "true"}) == []
    feats(infra_servers=True)
    items = {i["id"]: i for i in await schema2({"all": "true"})}
    listed = (await admin.get("/api/device-templates")).json()["items"]
    assert set(items) == {t["id"] for t in listed if t.get("schema") == 2}  # the same gate
    win = items["windows_server"]
    assert (win["fits"], win["recommended"], win["why"], win["link"]) == (
        True, True, ["kind"], "bind",
    )  # fmt: skip
    assert win["requires"] == {"snmp": False, "source": "winrm", "feature": "infra_servers"}
    fitting = {i["id"] for i in await schema2()}
    assert "windows_server" in fitting and "vmware_esxi_host" not in fitting
    feats(infra_servers=False)
    assert await schema2({"all": "true"}) == []


# ------------------------------------------------------------------ link, tab, overrides
async def test_link_schema1_and_tab_state(rt: Any, admin: httpx.AsyncClient) -> None:
    d = await _switch(admin)
    got = await _link_ping(admin, d["id"])
    assert got["result"]["created"], got
    tab = await _tab(admin, d["id"])
    assert tab["hidden_links"] == 0 and len(tab["items"]) == 1
    link = tab["items"][0]
    assert (link["link_id"], link["schema"], link["template_id"]) == (
        got["link_id"], 1, "generic_ping",
    )  # fmt: skip
    (s,) = link["sensors"]
    assert (s["type"], s["from_template"], s["item_key"]) == ("ping", "linked", '["ping"]')
    assert link["counts"] == {"sensors": 1, "linked": 1, "overridden": 0, "not_linked": 0}
    # the template is now listed as linked
    t = (await admin.get(f"/api/devices/{d['id']}/templates")).json()["items"]
    assert next(i for i in t if i["id"] == "generic_ping")["links"][0]["link_id"] == got["link_id"]
    # a user change makes the field an override
    r = await admin.patch(f"/api/sensors/{s['id']}", json={"name": "My ping"})
    assert r.status_code == 200, r.text
    r = await admin.patch(
        f"/api/sensors/{s['id']}", json={"channels": [{"key": "latency_ms", "warning_max": 123.0}]}
    )
    assert r.status_code == 200, r.text
    s2 = (await _tab(admin, d["id"]))["items"][0]["sensors"][0]
    assert (s2["from_template"], s2["overridden"]) == ("overridden", ["name"])
    assert "latency_ms" in s2["thresholds_overridden"]
    # linking again keeps one link
    again = await _link_ping(admin, d["id"])
    assert again["link_id"] == got["link_id"]
    # bad requests
    url = f"/api/devices/{d['id']}/template-links"
    assert (await admin.post(url, json={"template_id": "no_such"})).status_code == 422
    r = await admin.post(url, json={"template_id": "generic_ping", "bind": {}})
    assert r.status_code == 422
    r = await admin.post(url, json={"template_id": "generic_ping", "apply": {"interfaces": 3}})
    assert r.status_code == 422 and r.json()["error"]["details"][0]["loc"][:2] == ["body", "apply"]
    assert (await admin.post("/api/devices/999999/template-links", json={
        "template_id": "generic_ping"})).status_code == 404  # fmt: skip
    assert SECRET not in json.dumps(tab)


# ------------------------------------------------------------------ unlink (schema 1)
@pytest.mark.parametrize("choice", ["keep", "pause", "remove"])
async def test_unlink_schema1(rt: Any, admin: httpx.AsyncClient, choice: str) -> None:
    d = await _switch(admin)
    link_id = (await _link_ping(admin, d["id"]))["link_id"]
    sid = (await _tab(admin, d["id"]))["items"][0]["sensors"][0]["id"]
    await _sql(
        rt,
        "INSERT INTO measurements (time, sensor_id, channel, value) "
        "VALUES (now(), $1, 'latency_ms', 1)",
        sid,
    )
    await _sql(
        rt,
        "INSERT INTO device_template_sync (device_id, template_id, enabled) VALUES ($1, "
        "'generic_ping', true)",
        d["id"],
    )
    view = await _preview(admin, link_id, choice)
    want = {"keep": "standalone", "pause": "standalone_paused", "remove": "delete"}[choice]
    assert [(s["id"], s["action"]) for s in view["sensors"]] == [(sid, want)]
    assert view["keep_in_sync_turned_off"] is True
    assert view["history"] == ("kept_until_retention" if choice == "remove" else "kept")
    assert len(view["token"]) == 64
    # another choice, another token; a wrong token is refused and nothing changes
    other = "keep" if choice != "keep" else "remove"
    assert (await _preview(admin, link_id, other))["token"] != view["token"]
    url = f"/api/template-links/{link_id}/unlink"
    r = await admin.post(url, json={"choice": choice, "token": "0" * 64})
    assert r.status_code == 409 and r.json()["error"]["code"] == "preview_changed", r.text
    r = await admin.post(url, json={"choice": other, "token": view["token"]})
    assert r.status_code == 409
    assert len((await _tab(admin, d["id"]))["items"]) == 1
    r = await admin.post(url, json={"choice": choice, "token": view["token"]})
    assert r.status_code == 200, r.text
    await rt.drain()
    assert (await _tab(admin, d["id"]))["items"] == []
    rows = await _sql(
        rt, "SELECT enabled, status, link_id, item_key, origin FROM sensors WHERE id = $1", sid
    )
    hist = (await _sql(rt, "SELECT count(*) FROM measurements WHERE sensor_id = $1", sid))[0][0]
    assert hist == 1  # the history stays in every choice (the retention removes it)
    if choice == "remove":
        assert rows == []
    else:
        (row,) = rows
        assert (row["link_id"], row["item_key"], row["origin"]) == (None, None, "manual")
        assert row["enabled"] is (choice == "keep")
        if choice == "pause":
            assert row["status"] == "paused"
        follows = await _sql(rt, "SELECT follow FROM sensor_channels WHERE sensor_id = $1", sid)
        assert all(not f["follow"] for f in follows)
    sync = await _sql(rt, "SELECT enabled FROM device_template_sync WHERE device_id = $1", d["id"])
    assert [r["enabled"] for r in sync] == [False]
    ev = await _sql(
        rt, "SELECT kind, message FROM events WHERE device_id = $1 AND message LIKE "
        "'Template % unlinked from %'", d["id"],
    )  # fmt: skip
    assert len(ev) == 1 and ev[0]["kind"] == "system", ev
    assert SECRET not in ev[0]["message"]
    r = await admin.post(url, json={"choice": choice, "token": view["token"]})
    assert r.status_code == 404


async def test_unlink_token_follows_the_plan(rt: Any, admin: httpx.AsyncClient) -> None:
    d = await _switch(admin)
    link_id = (await _link_ping(admin, d["id"]))["link_id"]
    view = await _preview(admin, link_id, "pause")
    sid = view["sensors"][0]["id"]
    r = await admin.patch(f"/api/sensors/{sid}", json={"enabled": False})
    assert r.status_code == 200
    r = await admin.post(
        f"/api/template-links/{link_id}/unlink", json={"choice": "pause", "token": view["token"]}
    )
    assert r.status_code == 409, r.text
    assert len((await _tab(admin, d["id"]))["items"]) == 1


# ------------------------------------------------------------------ schema 2
async def test_schema2_link_tab_unlink_and_toggles(
    rt: Any, infra: httpx.AsyncClient, appliance: Any
) -> None:
    d = await make_device(infra, name="app-b", infra_kind="service")
    url = f"/api/devices/{d['id']}/template-links"
    body = {"template_id": _ib.TID, "bind": {"params": {"port": appliance.port}}}
    r = await infra.post(url, json={**body, "bind": {**body["bind"], "dry_run": True}})
    assert r.status_code == 200, r.text
    assert r.json()["dry_run"] is True and r.json()["link_id"] is None
    r = await infra.post(url, json={"template_id": _ib.TID, "apply": {}})
    assert r.status_code == 422
    r = await infra.post(url, json=body)
    assert r.status_code == 201, r.text
    link_id = r.json()["link_id"]
    assert r.json()["schema"] == 2 and r.json()["result"]["id"] == link_id
    tab = await _tab(infra, d["id"])
    (link,) = tab["items"]
    assert (link["schema"], link["feature"]) == (2, "infra_applications")
    ids = [s["id"] for s in link["sensors"]]
    assert ids
    t = (await infra.get(f"/api/devices/{d['id']}/templates")).json()["items"]
    qa = next(i for i in t if i["id"] == _ib.TID)
    assert qa["recommended"] is True and qa["links"][0]["link_id"] == link_id
    # area OFF: hidden from the tab, refused exactly as the 1.10 binding routes
    rt.features.values["infra_applications"] = False
    try:
        off = await _tab(infra, d["id"])
        assert (off["items"], off["hidden_links"]) == ([], 1)
        r = await infra.get(f"/api/template-links/{link_id}/unlink", params={"choice": "keep"})
        assert r.status_code == 409 and r.json()["error"]["code"] == "feature_disabled"
        r = await infra.post(
            f"/api/template-links/{link_id}/unlink", json={"choice": "keep", "token": "0" * 64}
        )
        assert r.status_code == 409 and r.json()["error"]["code"] == "feature_disabled"
        t = (await infra.get(f"/api/devices/{d['id']}/templates", params={"all": "true"})).json()
        assert all(i["schema"] == 1 for i in t["items"])
    finally:
        rt.features.values["infra_applications"] = True
    await _ib._add_history(rt, ids)
    view = await _preview(infra, link_id, "remove")
    assert {s["id"] for s in view["sensors"]} == set(ids)
    assert all(s["action"] == "delete" for s in view["sensors"])
    status_ids = [s["id"] for s in view["status_sensors"]]
    r = await infra.post(
        f"/api/template-links/{link_id}/unlink", json={"choice": "remove", "token": "f" * 64}
    )
    assert r.status_code == 409
    r = await infra.post(
        f"/api/template-links/{link_id}/unlink",
        json={"choice": "remove", "token": view["token"]},
    )
    assert r.status_code == 200, r.text
    await rt.drain()
    left = await _sql(rt, "SELECT id FROM sensors WHERE id = ANY($1)", ids + status_ids)
    assert left == []
    hist = await _sql(rt, "SELECT count(*) FROM measurements WHERE sensor_id = ANY($1)", ids)
    assert hist[0][0] == len(ids)  # kept until the history retention
    assert await _sql(rt, "SELECT id FROM template_bindings WHERE id = $1", link_id) == []
    ev = await _sql(
        rt, "SELECT kind FROM events WHERE device_id = $1 AND message LIKE 'Template % unlinked%'",
        d["id"],
    )  # fmt: skip
    assert [e["kind"] for e in ev] == ["system"]


# ------------------------------------------------------------------ auth
async def test_auth_on_every_new_endpoint(
    app: Any, admin: httpx.AsyncClient, viewer: httpx.AsyncClient
) -> None:
    d = await _switch(admin)
    link_id = (await _link_ping(admin, d["id"]))["link_id"]
    view = await _preview(admin, link_id, "keep")
    reads = [
        f"/api/devices/{d['id']}/kind",
        f"/api/devices/{d['id']}/templates",
        f"/api/devices/{d['id']}/template-links",
    ]
    admin_only = [
        ("GET", f"/api/template-links/{link_id}/unlink?choice=keep", None),
        ("POST", f"/api/template-links/{link_id}/unlink", {"choice": "keep",
                                                            "token": view["token"]}),
        ("POST", f"/api/devices/{d['id']}/template-links", {"template_id": "generic_ping"}),
        ("PUT", f"/api/devices/{d['id']}/kind", {"kind": "router"}),
        ("GET", f"/api/devices/{d['id']}/sensor-catalog", None),
        ("GET", f"/api/devices/{d['id']}/sensor-catalog/candidates?source=snmp_storage", None),
    ]  # fmt: skip
    for path in reads:
        r = await viewer.get(path)
        assert r.status_code == 200, (path, r.text)
        assert SECRET not in r.text
    for method, path, body in admin_only:
        r = await viewer.request(method, path, json=body)
        assert r.status_code == 403, (method, path, r.status_code)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as anon:
        for path in reads:
            assert (await anon.get(path)).status_code == 401, path
        for method, path, body in admin_only:
            r = await anon.request(method, path, json=body)
            assert r.status_code == 401, (method, path)
    # nothing was changed by the refused calls
    assert len((await _tab(admin, d["id"]))["items"]) == 1
    assert (await admin.get(f"/api/devices/{d['id']}/kind")).json()["kind"] == "switch"


def test_catalog_rules_pure() -> None:
    from netmon.links import catalog

    facts = catalog.device_facts("switch", {"vendor": "hp", "snmp_ok": True})
    assert facts["device_class"] == "switch"
    rule = {"device_classes": ["switch"], "enterprises": [11], "requires_snmp": True}
    assert catalog._rule_reasons(rule) == ["kind", "vendor_oid", "snmp"]
    assert catalog._rule_reasons({}) == ["generic"]
    assert catalog.schema2_fit({"applies_to": None}, "switch") == (True, False, ["any_kind"])
    assert catalog.schema2_fit({"applies_to": {"infra_kind": ["server"]}}, "vm") == (
        False, False, [],
    )  # fmt: skip
    assert catalog.schema2_fit({"applies_to": {"infra_kind": ["storage"]}}, "storage")[1]
    # a device never identified: SNMP is not ruled out
    assert catalog.device_facts("unknown", None)["snmp_ok"] is True
