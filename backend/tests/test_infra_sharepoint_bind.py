"""[infra-S7] S7-08 the `sharepoint_farm` bind through the API with the shipped templates (S7-04):
the dry run's `sharepoint` block (the seed's stored row; nothing stored; no web-application
request unless `sharepoint.probe`), the apply (the farm row, `409 sharepoint_farm_bound` for a
second binding of the same farm), `422 seed_not_sharepoint_server`, a missing seed, and the
`binding_list` param `sql_instances` checked at bind and params change."""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.infra.sharepoint import farm as spfarm
from tests import h1_cards as h1
from tests.conftest import make_device, requires_db
from tests.test_infra_sharepoint_farm import F1, SE_NEW, _binding, _server

WEB_APPS = [{"id": "intranet", "host": "intranet.corp.example"}]


@pytest.fixture
async def apps(rt: Any, admin: httpx.AsyncClient) -> Any:
    await admin.put("/api/settings", json={"feature_audit_enabled": True})
    rt.features.values["infra_applications"] = True
    try:
        yield admin
    finally:
        rt.features.values.pop("infra_applications", None)


async def _farm_device(c: httpx.AsyncClient, name: str) -> dict[str, Any]:
    d = await make_device(c, name=name, host=f"portal-{name}.corp.example")
    r = await c.patch(f"/api/devices/{d['id']}", json={"infra_kind": "service"})
    assert r.status_code == 200, r.text
    return d


def _body(seed: int | None, **kw: Any) -> dict[str, Any]:
    sp: dict[str, Any] = {"seed_device_id": seed}
    sp.update(kw.pop("sp", {}))
    return {"template_id": "sharepoint_farm", "params": {"web_apps": WEB_APPS, **kw},
            "sharepoint": sp}  # fmt: skip


async def _count(rt: Any, sql: str, **p: Any) -> int:
    async with rt.sessionmaker() as s:
        return int((await s.execute(text(sql), p)).scalar_one())


@requires_db
async def test_dry_run_and_apply(rt: Any, apps: httpx.AsyncClient) -> None:
    farm = await _farm_device(apps, "bf1")
    seed = await _server(rt, apps, "sp-bf1a", F1)
    await _server(rt, apps, "sp-bf1b", F1)
    url = f"/api/devices/{farm['id']}/bindings"
    before = await _count(rt, "SELECT count(*) FROM devices")
    r = await apps.post(url, json={**_body(seed["id"]), "dry_run": True})
    assert r.status_code == 200, r.text
    p = r.json()
    sp = p["sharepoint"]
    assert sp["farm_id"] == F1 and sp["seed"]["device_id"] == seed["id"]
    assert {s["name"] for s in sp["servers"]} == {"sp-bf1a", "sp-bf1b"}
    assert sp["version"]["build"] == SE_NEW and sp["version"]["product"] == "se"
    assert sp["version"]["version_status"] == "supported"
    # 1 farm + 2 members + 1 certificate
    assert sp["web_apps"] == [{"id": "intranet", "host": "intranet.corp.example", "checks": 4,
                               "member_checks": 2}]  # fmt: skip
    web = [q for q in p["queries"] if q["id"].startswith("web_app")]
    assert web and all(q["message"] == "not run by a dry run (ask for a probe to send it)"
                       for q in web)  # fmt: skip
    for k in ("vsphere", "storage", "winrm", "cluster", "sql", "exchange"):
        assert p[k] is None
    assert await _count(rt, "SELECT count(*) FROM devices") == before
    assert await _count(rt, "SELECT count(*) FROM infra_sharepoint_farms") == 0
    # apply: the farm row in the bind's transaction
    r = await apps.post(url, json=_body(seed["id"]))
    assert r.status_code == 201, r.text
    bid = r.json()["id"]
    async with rt.sessionmaker() as s:
        row = await spfarm.farm_row(s, bid)
    assert str(row.farm_id) == F1 and row.seed_device_id == seed["id"]
    # a second binding of the same farm (another device): 409 naming the first
    farm2 = await _farm_device(apps, "bf2")
    r = await apps.post(f"/api/devices/{farm2['id']}/bindings", json=_body(seed["id"]))
    assert r.status_code == 409 and r.json()["error"]["code"] == "sharepoint_farm_bound"
    assert r.json()["error"]["details"] == [{"device_id": farm["id"]}]
    # the card answers for it
    f = (await h1.get(rt, f"/api/infra/sharepoint/{bid}")).json()
    assert f["farm_id"] == F1 and f["members"] == []


@requires_db
async def test_seed_errors(
    rt: Any, apps: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from netmon.infra.collector.interface import QueryResult

    farm = await _farm_device(apps, "bf3")
    plain = await make_device(apps, name="plain-bf3", host="plain-bf3.corp.example")
    url = f"/api/devices/{farm['id']}/bindings"

    async def not_sp(session: Any, dev: Any) -> Any:
        return QueryResult("sp_setup", 0, "not_present", message="no 16.0 key")

    monkeypatch.setattr(spfarm, "live_setup_read", not_sp)
    for dry in (True, False):
        r = await apps.post(url, json={**_body(plain["id"]), "dry_run": dry})
        assert r.status_code == 422, r.text
        assert r.json()["error"]["code"] == "seed_not_sharepoint_server"
    r = await apps.post(url, json={**_body(None), "dry_run": True})
    assert r.status_code == 422
    assert r.json()["error"]["details"][0]["loc"] == ["body", "sharepoint", "seed_device_id"]
    r = await apps.post(url, json={**_body(plain["id"], sp={"add_by_name": ["10.0.0.1"]}),
                                   "dry_run": True})  # fmt: skip
    assert r.status_code == 422
    assert await _count(rt, "SELECT count(*) FROM template_bindings WHERE device_id = :d",
                        d=farm["id"]) == 0  # fmt: skip


@requires_db
async def test_sql_instances_binding_list(rt: Any, apps: httpx.AsyncClient) -> None:
    farm = await _farm_device(apps, "bf4")
    seed = await _server(rt, apps, "sp-bf4", None)
    sql = await make_device(apps, name="sql-bf4", host="sql-bf4.corp.example")
    good = await _binding(rt, sql["id"], "mssql_instance")
    url = f"/api/devices/{farm['id']}/bindings"
    r = await apps.post(url, json={**_body(seed["id"], sql_instances=[good, seed["binding"]]),
                                   "dry_run": True})  # fmt: skip
    assert r.status_code == 422, r.text
    d = r.json()["error"]["details"][0]
    assert d["loc"] == ["body", "params", "sql_instances", 1]
    assert d["msg"] == f"binding {seed['binding']} is not a mssql_instance binding"
    r = await apps.post(url, json=_body(seed["id"], sql_instances=[good]))
    assert r.status_code == 201, r.text
    bid = r.json()["id"]
    r = await apps.patch(f"/api/bindings/{bid}", json={"params": {"sql_instances": [999_999]}})
    assert r.status_code == 422
    assert r.json()["error"]["details"][0]["loc"] == ["body", "params", "sql_instances", 0]
    f = (await h1.get(rt, f"/api/infra/sharepoint/{bid}")).json()
    assert f["farm_id"] is None  # unreadable seed: membership by hand
    assert f["sql_instances"] == [{"binding_id": good, "label": "sql-bf4", "missing": False}]
