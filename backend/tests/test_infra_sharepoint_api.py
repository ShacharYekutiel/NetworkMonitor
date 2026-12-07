"""[infra-S7] S7-08 `/api/infra/sharepoint/...` and `binding_list` values (api.md § [infra-S7]).

- The area gate: every route `409 feature_disabled` while `infra_applications` is OFF.
- `SharePointFarm`: members (role, version, removed mark, collection), lowest build → SE, the
  build month and the 12-month note, mixed builds, notices, web applications (sensor status and
  channels, members failing from `web_app_servers`), SQL instances (missing marked), content
  databases (RE2 pattern, sizes against the settings), problems, the member cap of the last
  pass; list paging with a cursor; `404`, `422 not_sharepoint_binding`.
- Members: preview from stored rows + `add_by_name`, confirm (audit counts), remove (the
  relation only, audit, notices leave), `422 unknown_server`, `404` for a non-member.
- `binding_list`: at bind and params change, an id of another template or of no binding →
  `422` at `["body","params",key,i]` with the same text.
- `infra_sharepoint_member_auto` defaults OFF (owner item 35): a new server is offered."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.infra.sharepoint import card
from tests.conftest import make_device, requires_db
from tests.test_infra_sharepoint_farm import (
    F1,
    SE_NEW,
    SE_OLD,
    _binding,
    _bound_farm,
    _collect,
    _farm_state,
    _row,
    _server,
)


@pytest.fixture
async def apps(rt: Any, admin: httpx.AsyncClient) -> Any:
    await admin.put("/api/settings", json={"feature_audit_enabled": True})
    rt.features.values["infra_applications"] = True
    try:
        yield admin
    finally:
        rt.features.values.pop("infra_applications", None)


async def _x(rt: Any, sql: str, **p: Any) -> list[Any]:
    async with rt.sessionmaker() as s:
        res = await s.execute(text(sql), p)
        rows = list(res.all()) if res.returns_rows else []
        await s.commit()
    return rows


async def _sensor(rt: Any, device_id: int, bid: int, sid: str, status: str,
                  vals: dict[str, float]) -> None:  # fmt: skip
    from netmon.models import Sensor
    from netmon.models.inventory import SensorChannel

    async with rt.sessionmaker() as s:
        sen = Sensor(device_id=device_id, name=sid, type="app_probe", status=status,
                     config={"binding_id": bid, "sensor": sid})  # fmt: skip
        s.add(sen)
        await s.flush()
        for k, v in vals.items():
            s.add(SensorChannel(sensor_id=sen.id, key=k, unit="", last_value=v))
        await s.commit()


def test_pools_not_running_is_the_server_rollup_rule() -> None:
    """DEFECT_POOLS_NOT_RUNNING (QA i39): the card counted an attribute the `app_pools` set does
    not store (`state`) and ignored `infra_sharepoint_app_pools_ignore` → always 0. It now
    evaluates the members' own `app_pools_not_running` rollup channel (state != 3, the ignore
    list, case-insensitive) over the stored rows. The QA case: QA-Retired-Pool state 4 on 01,
    SP-intranet state 6 on 02, SharePoint Web Services Root ignored → 2."""
    from types import SimpleNamespace

    def row(label: str, state: Any) -> Any:
        return SimpleNamespace(set_key="app_pools", label=label,
                               attributes={"CurrentApplicationPoolState": state})  # fmt: skip

    rows = [
        row("SharePoint - 80", 3), row("QA-Retired-Pool", 4),  # QA-SPSE-01
        row("SharePoint - 80", 3), row("SP-intranet", 6),  # QA-SPSE-02
        row("SharePoint Web Services Root", 5), row("SecurityTokenServiceApplicationPool", 3),
    ]  # fmt: skip
    rule = card.pools_channel()
    assert rule is not None and rule["compute"]["op"] == "count_where"
    ignore = {"infra_sharepoint_app_pools_ignore": ["sharepoint web services root"]}
    p = card.problems_out([], [], rows, set(), (), 60, rule, ignore)
    assert p["app_pools_not_running"] == 2
    assert card.pools_not_running(rows, rule, {"infra_sharepoint_app_pools_ignore": []}) == 3
    assert card.pools_not_running(rows, None, ignore) == 0  # template not installed


def _cert(sid: str, status: str, **vals: float) -> Any:
    from types import SimpleNamespace

    return SimpleNamespace(binding_id=1, sensor=sid, status=status, vals=vals)


def test_certs_expiring_is_days_left_against_the_setting() -> None:
    """DEFECT_S7_CERTS_EXPIRING (pure `problems_out`): `certs_expiring` is the stored
    `days_left` within `infra_sharepoint_cert_warning_days` (and not past), not the sensor
    status; a certificate red only for its name (364 days left) is not expiring but is in
    `certs_invalid` (wrong name, untrusted chain, expired), so it is never dropped."""
    sensors = [
        _cert("cert__portal", "down", days_left=364, name_ok=0, chain_ok=1),
        _cert("cert__my", "warning", days_left=20, name_ok=1, chain_ok=1),
    ]
    p = card.problems_out([], [], [], set(), sensors, 60)
    assert (p["certs_expiring"], p["certs_invalid"]) == (1, 1)
    more = [
        *sensors,
        _cert("cert__legacy", "down", days_left=300, name_ok=1, chain_ok=0),  # untrusted
        _cert("cert__old", "down", days_left=-3, name_ok=1, chain_ok=1),  # expired: invalid
        _cert("cert__edge", "warning", days_left=60, name_ok=1, chain_ok=1),  # = the setting
        _cert("cert__far", "up", days_left=61, name_ok=1, chain_ok=1),
        _cert("cert__both", "down", days_left=5, name_ok=0, chain_ok=1),  # both counters
        _cert("cert__unread", "unknown"),  # no stored value: neither
        _cert("web_app__my", "down", days_left=1),  # not a certificate sensor
    ]
    p = card.problems_out([], [], [], set(), more, 60)
    assert (p["certs_expiring"], p["certs_invalid"]) == (3, 4)  # my, edge, both / portal,
    # legacy, old, both
    assert card.problems_out([], [], [], set(), more, 365)["certs_expiring"] == 6


async def _set(rt: Any, bid: int, device_id: int, key: str, rows: list[tuple[str, dict]]) -> None:
    async with rt.sessionmaker() as s:
        sid = (
            await s.execute(
                text(
                    "INSERT INTO infra_instance_sets (binding_id, device_id, set_key, "
                    "max_instances, missing_policy) VALUES (:b, :d, :k, 500, 'warning') "
                    "ON CONFLICT DO NOTHING RETURNING id"
                ),
                {"b": bid, "d": device_id, "k": key},
            )
        ).scalar_one()
        for label, attrs in rows:
            await s.execute(
                text(
                    "INSERT INTO infra_instances (set_id, key, label, attributes, first_seen, "
                    "last_seen) VALUES (:s, :k, :k, CAST(:a AS jsonb), now(), now())"
                ),
                {"s": sid, "k": label, "a": json.dumps(attrs)},
            )
        await s.commit()


async def _member(rt: Any, sid: int, farm: int, bid: int) -> None:
    sql = (
        "INSERT INTO infra_relations (from_device_id, kind, to_device_id, source, binding_id) "
        "VALUES (:s, 'member_of', :o, 'winrm', :b)"
    )
    await _x(rt, sql, s=sid, o=farm, b=bid)


# ---------------------------------------------------------------- gate
@requires_db
async def test_gate(rt: Any, admin: httpx.AsyncClient) -> None:
    for method, path in (("GET", "/api/infra/sharepoint"), ("GET", "/api/infra/sharepoint/1"),
                         ("GET", "/api/infra/sharepoint/1/members/preview"),
                         ("POST", "/api/infra/sharepoint/1/members"),
                         ("DELETE", "/api/infra/sharepoint/1/members/2")):  # fmt: skip
        r = await admin.request(method, path, json={} if method == "POST" else None)
        assert r.status_code == 409, (path, r.text)
        assert r.json()["error"]["details"] == [{"feature": "infra_applications"}]


# ---------------------------------------------------------------- the card
@requires_db
async def test_farm_card(rt: Any, apps: httpx.AsyncClient, viewer: httpx.AsyncClient) -> None:
    farm, bid = await _bound_farm(rt, apps, "c1", F1)
    a = await _server(rt, apps, "sp-c1a", F1, version=SE_NEW)
    b = await _server(rt, apps, "sp-c1b", F1, version=SE_OLD)
    await _x(rt, "UPDATE infra_instances SET attributes = attributes || "
                 "'{\"build_month\": \"2025-05\"}' WHERE label = :v AND set_id IN (SELECT id "
                 "FROM infra_instance_sets WHERE device_id = :d)", v=SE_OLD, d=b["id"])  # fmt: skip
    for m in (a, b):
        await _member(rt, m["id"], farm["id"], bid)
    await _x(rt, "UPDATE infra_sharepoint_farms SET member_notices = CAST(:n AS jsonb) "
                 "WHERE binding_id = :b", b=bid, n=json.dumps([
                     {"server": "sp-c1b", "device_id": b["id"], "change": "removed",
                      "at": "2026-12-04T10:00:00Z"}]))  # fmt: skip
    # members' own sets: one stopped auto-start service, one pool down
    await _set(rt, a["binding"], a["id"], "services", [
        ("SPTimerV4", {"State": "Stopped", "StartMode": "Auto"}),
        ("W3SVC", {"State": "Running", "StartMode": "Auto"}),
        ("Disabled1", {"State": "Stopped", "StartMode": "Disabled"})])  # fmt: skip
    # the set's own attribute (template); SharePoint Web Services Root is ignored (item 36)
    await _set(rt, a["binding"], a["id"], "app_pools", [
        ("SharePoint - 80", {"CurrentApplicationPoolState": 3}),
        ("Broken", {"CurrentApplicationPoolState": 1}),
        ("SharePoint Web Services Root", {"CurrentApplicationPoolState": 6})])  # fmt: skip
    # the farm's web applications
    params = {"web_apps": [{"id": "intranet", "host": "intranet.corp.example", "path": "/"},
                           {"id": "hr", "host": "hr.corp.example", "path": "/sites/hr"}],
              "sql_instances": [], "content_db_pattern": "(?i)content"}  # fmt: skip
    sql = await make_device(apps, name="sql-c1", host="sql-c1.corp.example")
    sql_bid = await _binding(rt, sql["id"], "mssql_instance")
    params["sql_instances"] = [sql_bid, 999_999]
    await _x(rt, "UPDATE template_bindings SET params = CAST(:p AS jsonb) WHERE id = :b",
             p=json.dumps(params), b=bid)  # fmt: skip
    await _set(rt, sql_bid, sql["id"], "databases", [
        ("WSS_Content", {"size_mb": 300 * 1024}), ("WSS_Content_HR", {"size_mb": 1024}),
        ("SharePoint_Config", {"size_mb": 900 * 1024})])  # fmt: skip
    await _sensor(rt, farm["id"], bid, "web_app__intranet", "up",
                  {"alive": 1, "ms": 120, "health_score": 2, "tls_ok": 1})  # fmt: skip
    await _sensor(rt, farm["id"], bid, "web_app__hr", "down", {"alive": 0, "tls_ok": 0})
    await _sensor(rt, farm["id"], bid, "cert__intranet", "warning", {"days_left": 20})
    await _set(rt, bid, farm["id"], "web_app_servers", [
        ("intranet/sp-c1a", {"item": "intranet", "member": "sp-c1a", "alive": 1}),
        ("intranet/sp-c1b", {"item": "intranet", "member": "sp-c1b", "alive": 0}),
        ("hr/sp-c1b", {"item": "hr", "member": "sp-c1b", "alive": 0})])  # fmt: skip
    await _x(rt, "INSERT INTO infra_collection_state (device_id, source, state) VALUES "
                 "(:d, 'http', 'ok'), (:m, 'winrm', 'ok')", d=farm["id"], m=a["id"])  # fmt: skip
    r = await viewer.get(f"/api/infra/sharepoint/{bid}")
    assert r.status_code == 200, r.text  # viewers read the card
    r = await apps.get(f"/api/infra/sharepoint/{bid}")
    assert r.status_code == 200, r.text
    f = r.json()
    assert f["farm_id"] == F1 and f["device_name"] == "farm-c1"
    assert f["version"]["build"] == SE_OLD and f["version"]["product"] == "se"
    assert f["build_released"] == "2025-05" and f["build_older_than_12_months"] is True
    assert f["mixed_builds"] is True
    mem = {m["name"]: m for m in f["members"]}
    assert mem["sp-c1a"]["removed"] is False and mem["sp-c1b"]["removed"] is True
    assert mem["sp-c1a"]["server_role"] == "WebFrontEnd" and mem["sp-c1b"]["version"] == SE_OLD
    assert mem["sp-c1a"]["collection"]["state"] == "ok" and mem["sp-c1b"]["collection"] is None
    wa = {w["id"]: w for w in f["web_apps"]}
    assert wa["intranet"] == {"id": "intranet", "host": "intranet.corp.example", "path": "/",
                              "status": "up", "ms": 120.0, "health_score": 2.0,
                              "sp_version": None, "tls_ok": True,
                              "members_failing": ["sp-c1b"], "cert_days_left": 20}  # fmt: skip
    assert wa["hr"]["status"] == "down" and wa["hr"]["tls_ok"] is False
    assert f["sql_instances"] == [
        {"binding_id": sql_bid, "label": "sql-c1", "missing": False},
        {"binding_id": 999_999, "label": None, "missing": True},
    ]
    largest = {"name": "WSS_Content", "size_mb": 300 * 1024}
    assert f["content_dbs"] == {
        "count": 2,
        "hidden": 0,
        "over_warning": 1,
        "over_down": 0,
        "largest": largest,
    }
    assert f["problems"] == {"services_stopped": 1, "app_pools_not_running": 1,
                             "web_apps_down": 1, "member_checks_failing": 2,
                             "certs_expiring": 1, "certs_invalid": 0}  # fmt: skip
    assert f["member_checks_capped"] is None
    assert f["stale"] is False and f["collection"]["state"] == "ok"
    assert len(f["member_notices"]) == 1
    # the content-db red (0 = none, else above it)
    r = await apps.put("/api/settings", json={"infra_sharepoint_content_db_down_gb": 250})
    assert r.status_code == 200, r.text
    try:
        f2 = (await apps.get(f"/api/infra/sharepoint/{bid}")).json()
        assert f2["content_dbs"]["over_down"] == 1
    finally:
        await apps.put("/api/settings", json={"infra_sharepoint_content_db_down_gb": 0})
    # a reader that sees only the farm's group: the SQL device's databases are hidden (counted,
    # never named), and so are the members outside that group
    grp = (await apps.post("/api/groups", json={"name": "sql-hidden-c1"})).json()
    await _x(rt, "UPDATE devices SET group_id = :g WHERE id = ANY(:d)", g=grp["id"],
             d=[sql["id"], b["id"]])  # fmt: skip
    fg = (await _x(rt, "SELECT group_id FROM devices WHERE id = :d", d=farm["id"]))[0][0]
    async with rt.sessionmaker() as s:
        got = await card.one(s, rt, bid, groups=frozenset({int(fg)}))
    assert got["content_dbs"]["count"] == 0 and got["content_dbs"]["hidden"] == 2
    assert got["content_dbs"]["largest"] is None
    assert [m["name"] for m in got["members"]] == ["sp-c1a"]
    assert got["web_apps"][0]["members_failing"] == []  # sp-c1b is not visible
    assert "sp-c1b" not in json.dumps(got["web_apps"])
    # list, cursor, errors
    farm2, _bid2 = await _bound_farm(rt, apps, "c2", None)
    page = (await apps.get("/api/infra/sharepoint", params={"limit": 1, "q": "farm-c"})).json()
    assert [i["device_name"] for i in page["items"]] == ["farm-c1"] and page["next_cursor"]
    page2 = (await apps.get("/api/infra/sharepoint", params={
        "limit": 1, "q": "farm-c", "cursor": page["next_cursor"]})).json()  # fmt: skip
    assert [i["device_name"] for i in page2["items"]] == ["farm-c2"]
    assert page2["items"][0]["farm_id"] is None and page2["items"][0]["members"] == []
    assert (await apps.get("/api/infra/sharepoint/999999")).status_code == 404
    r = await apps.get(f"/api/infra/sharepoint/{sql_bid}")
    assert r.status_code == 422 and r.json()["error"]["code"] == "not_sharepoint_binding"
    assert farm2["id"] != farm["id"]


@requires_db
async def test_member_cap_on_the_card(rt: Any, apps: httpx.AsyncClient) -> None:
    from types import SimpleNamespace

    from netmon.infra.sharepoint import checks

    _farm, bid = await _bound_farm(rt, apps, "cap1", F1)
    coll = SimpleNamespace()
    keys = [(bid, "web_app_members__a"), (bid, "web_app_members__b")]
    checks.note_caps(coll, keys, {1: [keys[0]], 2: [keys[0]]}, {keys[0]: 1, keys[1]: 3})
    old = getattr(rt, "infra_collector", None)
    rt.infra_collector = coll
    try:
        f = (await apps.get(f"/api/infra/sharepoint/{bid}")).json()
    finally:
        rt.infra_collector = old
    assert f["member_checks_capped"] == {"checked": 2, "skipped": 4}
    checks.note_caps(coll, keys, {1: keys}, {})
    assert coll.member_caps[bid] is None


# ---------------------------------------------------------------- members
@requires_db
async def test_members_endpoints(
    rt: Any, apps: httpx.AsyncClient, viewer: httpx.AsyncClient
) -> None:
    farm, bid = await _bound_farm(rt, apps, "e1", F1)
    a = await _server(rt, apps, "sp-e1a", F1)
    url = f"/api/infra/sharepoint/{bid}/members"
    r = await apps.get(f"{url}/preview", params={"add_by_name": ["new-e1.corp.example"]})
    assert r.status_code == 200, r.text
    assert [(i["name"], i["action"], i["source"]) for i in r.json()["items"]] == [
        ("sp-e1a", "link", "farm_id"), ("new-e1.corp.example", "skip", "by_name")]  # fmt: skip
    # the typed name matches no device → `skip` by default; `create` is chosen explicitly below
    assert (await viewer.get(f"{url}/preview")).status_code in (403, 409)
    r = await apps.post(url, json={"items": [{"server": "new-e1.corp.example",
                                              "action": "create"}]})  # fmt: skip
    assert r.status_code == 422 and r.json()["error"]["code"] == "unknown_server"
    r = await apps.post(url, json={"items": [{"server": "sp-e1a", "action": "link"},
                                             {"server": "new-e1.corp.example", "action": "create"}],
                                   "add_by_name": ["new-e1.corp.example"]})  # fmt: skip
    assert r.status_code == 200, r.text
    assert r.json() == {"linked": 1, "created": 1, "bound": 0, "skipped": 0}
    f = (await apps.get(f"/api/infra/sharepoint/{bid}")).json()
    assert {m["name"] for m in f["members"]} == {"sp-e1a", "new-e1.corp.example"}
    # remove: the relation only
    r = await apps.delete(f"{url}/{a['id']}")
    assert r.status_code == 204
    assert (await apps.delete(f"{url}/{a['id']}")).status_code == 404
    assert (await _x(rt, "SELECT count(*) FROM devices WHERE id = :d", d=a["id"]))[0][0] == 1
    f = (await apps.get(f"/api/infra/sharepoint/{bid}")).json()
    assert {m["name"] for m in f["members"]} == {"new-e1.corp.example"}
    rows = (await apps.get("/api/audit", params={"page_size": 50})).json()["items"]
    acts = {i["action"]: i for i in rows}
    assert {"infra_sharepoint.members", "infra_sharepoint.member_remove"} <= set(acts)
    assert acts["infra_sharepoint.members"]["changes"]["created"] == [None, 1]
    assert farm["id"]


@requires_db
async def test_member_auto_defaults_off(rt: Any, apps: httpx.AsyncClient) -> None:
    """Owner item 35: OFF by default — a new server of the farm is offered, never linked."""
    from netmon.services import settings as settings_svc

    assert settings_svc.SP_FLAGS["infra_sharepoint_member_auto"] is False
    assert (await apps.get("/api/settings")).json()["infra_sharepoint_member_auto"] is False
    farm, bid = await _bound_farm(rt, apps, "d1", F1)
    srv = await _server(rt, apps, "sp-d1", F1)
    await _collect(rt, srv, _row(F1))
    evs, notes, _r = await _farm_state(rt, farm["id"], bid)
    assert [n["change"] for n in notes] == ["new"] and "New SharePoint server" in evs[0]
    rel = await _x(rt, "SELECT count(*) FROM infra_relations WHERE from_device_id = :d",
                   d=srv["id"])  # fmt: skip
    assert rel[0][0] == 0


# ---------------------------------------------------------------- binding_list
@requires_db
async def test_binding_list_values(rt: Any, apps: httpx.AsyncClient) -> None:
    from netmon.api.errors import ApiError
    from netmon.infra.bindings import params as bparams

    sql = await make_device(apps, name="sql-b1", host="sql-b1.corp.example")
    good = await _binding(rt, sql["id"], "mssql_instance")
    other = await _binding(rt, sql["id"], "windows_server")
    tpl = {"params": [{"key": "sql_instances", "type": "binding_list",
                       "template": "mssql_instance", "max_items": 16}]}  # fmt: skip
    async with rt.sessionmaker() as s:
        await bparams.check(s, tpl, {"sql_instances": [good]})
        await bparams.check(s, tpl, {"sql_instances": []})
        texts = []
        for bad in ([good, other], [999_999], [good, True]):
            with pytest.raises(ApiError) as e:
                await bparams.check(s, tpl, {"sql_instances": bad})
            d = e.value.details[0]
            assert d["loc"][:3] == ["body", "params", "sql_instances"]
            texts.append(d["msg"])
        assert texts[0] == f"binding {other} is not a mssql_instance binding"
        assert texts[1] == "binding 999999 is not a mssql_instance binding"
        # not visible to the caller: the same answer, never a hint that it exists
        with pytest.raises(ApiError) as e:
            await bparams.check(s, tpl, {"sql_instances": [good]}, groups=frozenset({-1}))
        assert e.value.details[0]["msg"] == f"binding {good} is not a mssql_instance binding"
    assert SE_NEW
