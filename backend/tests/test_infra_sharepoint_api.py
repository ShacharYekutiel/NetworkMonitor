"""[infra-S7] S7-08 `/api/infra/sharepoint/{id}/members...` and `binding_list` values (api.md
§ [infra-S7]). [1.11 stage D] owner H1: the farm list / card routes and the area gate are
removed (their tests with them); the members routes, the farm's collection and its template stay.

- Pure rules of the farm data (pools not running, certificates expiring).
- Members: preview from stored rows + `add_by_name`, confirm (audit counts), remove (the
  relation only, audit), `422 unknown_server`, `404` for a non-member.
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


# ---------------------------------------------------------------- the card


# ---------------------------------------------------------------- members
async def _members(rt: Any, bid: int, farm_device_id: int) -> set[str]:
    """[1.11 stage D] the farm's members as stored (the farm card that listed them is removed)."""
    from netmon.infra.sharepoint import farm as spfarm

    async with rt.sessionmaker() as s:
        return {m.name for m in await spfarm.members(s, bid, farm_device_id)}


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
    assert await _members(rt, bid, farm["id"]) == {"sp-e1a", "new-e1.corp.example"}
    # remove: the relation only
    r = await apps.delete(f"{url}/{a['id']}")
    assert r.status_code == 204
    assert (await apps.delete(f"{url}/{a['id']}")).status_code == 404
    assert (await _x(rt, "SELECT count(*) FROM devices WHERE id = :d", d=a["id"]))[0][0] == 1
    assert await _members(rt, bid, farm["id"]) == {"new-e1.corp.example"}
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
