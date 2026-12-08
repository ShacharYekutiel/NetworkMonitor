"""[dash-D1] D1-B7: dashboard export / import with the mapping preview and digest (api.md §
[dash-D1] Import / export): round trip on the same install maps every ref; ambiguous /
unresolved refs; the user's mapping; `import_digest_mismatch`; invalid files; the export
carries no ids, values or user names (asserted on the JSON)."""

from __future__ import annotations

import json
import re
from typing import Any

import httpx
import pytest

from netmon.runtime import Runtime
from tests.conftest import default_group_id, make_device, make_sensor, requires_db
from tests.test_dash_api import _create, mounted  # noqa: F401 - fixture used by `on`
from tests.test_dash_api import on as _on_fixture  # noqa: F401 - the `on` fixture
from tests.test_dash_data import W, _inventory, _set

pytestmark = requires_db


@pytest.fixture
async def on(_on_fixture: httpx.AsyncClient) -> httpx.AsyncClient:  # noqa: F811
    return _on_fixture


def _definition(inv: dict[str, Any]) -> dict[str, Any]:
    s1, s2 = inv["s"][0]["id"], inv["s"][1]["id"]
    d1 = inv["d"][0]["id"]
    return {
        "schema": 1,
        "variables": [
            {
                "key": "dev",
                "type": "device",
                "label": "Device",
                "default": d1,
                "filter": {"group_id": inv["core"]},
            }
        ],
        "widgets": [
            W("v", "value", {"sensor": {"sensor_id": s1, "channel": "latency_ms"}}, 0),
            W(
                "c",
                "chart",
                {
                    "series": [
                        {"sensor_id": s1, "channel": "latency_ms"},
                        {"sensor_id": s2, "channel": "latency_ms"},
                    ]
                },
                2,
            ),
            W(
                "g",
                "status_grid",
                {"selector": {"of": "devices", "scope": {"group_id": inv["core"]}}},
                4,
            ),
            W("l", "status_list", {"selector": {"of": "sensors", "scope": {"var": "dev"}}}, 6),
            W(
                "b",
                "builtin",
                {"builtin": {"block": "problems", "scope": {"group_id": inv["core"]}}},
                8,
            ),
            W("t", "text", None, 10, markdown="secret-free text"),
        ],
    }


async def _import(c: httpx.AsyncClient, file: Any, **body: Any) -> httpx.Response:
    return await c.post(
        "/api/dashboards/import", json={"file_name": "x.json", "file": file, **body}
    )


async def test_export_round_trip(rt: Runtime, app: Any, on: httpx.AsyncClient) -> None:
    admin = on
    inv = await _inventory(admin, rt)
    d = await _create(admin, "Core view", definition=_definition(inv))
    r = await admin.get(f"/api/dashboards/{d['id']}/export")
    assert r.status_code == 200, r.text
    assert r.headers["content-disposition"] == (
        'attachment; filename="netmon-dashboard-core-view.json"'
    )
    exp = r.json()
    assert exp["netmon_dashboard"] == 1 and exp["name"] == "Core view"
    assert set(exp) == {
        "netmon_dashboard",
        "exported_at",
        "product_version",
        "name",
        "definition",
        "refs",
    }
    # no ids anywhere in the definition: every id is a ref; refs are natural references
    defn = exp["definition"]
    assert defn["widgets"][0]["bind"]["sensor"]["sensor_id"] == {"ref": "r3"}
    var = defn["variables"][0]
    assert set(var["default"]) == {"ref"} and set(var["filter"]["group_id"]) == {"ref"}
    assert exp["refs"]["r3"] == {
        "kind": "sensor",
        "device": {"name": "sw-1", "host": "127.0.0.1"},
        "sensor": {"name": "Ping 1", "type": "ping"},
    }
    kinds = sorted(r["kind"] for r in exp["refs"].values())
    assert kinds == ["device", "group", "sensor", "sensor"]  # deduplicated
    group = next(r for r in exp["refs"].values() if r["kind"] == "group")
    assert group["path"][-1] == "Core" and len(group["path"]) == 2
    text = json.dumps(exp)
    for wid in ("v", "c", "g", "l", "b"):  # no integer id survives in bindings
        w = next(x for x in defn["widgets"] if x["id"] == wid)
        assert not _ints_in(w["bind"]), wid
    assert "admin" not in text and "12.5" not in text  # no user names, no values
    # preview on the same install: every ref matched
    r = await _import(admin, exp)
    assert r.status_code == 200, r.text
    prev = r.json()
    assert prev["name"] == "Core view" and prev["widget_count"] == 6
    assert re.fullmatch(r"[0-9a-f]{64}", prev["digest"]) and prev["warnings"] == []
    assert {x["status"] for x in prev["refs"]} == {"matched"}
    by_ref = {x["ref"]: x for x in prev["refs"]}
    assert by_ref["r3"]["match"] == {"id": inv["s"][0]["id"], "label": "sw-1 / Ping 1"}
    assert by_ref["r3"]["candidates"] == []
    # apply: the same definition as the original
    r = await _import(admin, exp, dry_run=False, digest=prev["digest"], name="Imported")
    assert r.status_code == 201, r.text
    new = r.json()
    assert new["name"] == "Imported" and new["owner"]["kind"] == "personal"
    assert new["source"]["kind"] == "import" and new["source"]["file_name"] == "x.json"
    assert new["definition"] == d["definition"]
    # the Overview exports (blocks only, no refs)
    items = (await admin.get("/api/dashboards")).json()["items"]
    ov = next(i for i in items if i["owner"]["kind"] == "builtin")
    exp_ov = (await admin.get(f"/api/dashboards/{ov['id']}/export")).json()
    assert exp_ov["refs"] == {} and len(exp_ov["definition"]["widgets"]) == 11


def _ints_in(obj: Any) -> list[int]:
    if isinstance(obj, bool):
        return []
    if isinstance(obj, int):
        return [obj] if obj else []
    if isinstance(obj, dict):
        return [i for v in obj.values() for i in _ints_in(v)]
    if isinstance(obj, list):
        return [i for v in obj for i in _ints_in(v)]
    return []


async def test_ambiguous_unresolved_and_mapping(
    rt: Runtime, app: Any, on: httpx.AsyncClient
) -> None:
    admin = on
    inv = await _inventory(admin, rt)
    file = {
        "netmon_dashboard": 1,
        "exported_at": "2026-01-01T00:00:00Z",
        "product_version": "1.8.0",
        "name": "Elsewhere",
        "definition": {
            "schema": 1,
            "widgets": [
                W("a", "value", {"sensor": {"sensor_id": {"ref": "r1"}}}, 0),
                W(
                    "b",
                    "status_grid",
                    {"selector": {"of": "devices", "scope": {"device_id": {"ref": "r2"}}}},
                    2,
                ),
                W(
                    "c",
                    "status_grid",
                    {"selector": {"of": "devices", "scope": {"group_id": {"ref": "r3"}}}},
                    4,
                ),
                W(
                    "d",
                    "status_grid",
                    {"selector": {"of": "devices", "scope": {"device_id": {"ref": "r4"}}}},
                    6,
                ),
            ],
        },
        "refs": {
            "r1": {
                "kind": "sensor",
                "device": {"name": "SW-1", "host": "10.9.9.9"},  # host differs: by name
                "sensor": {"name": "ping 1", "type": "ping"},
            },
            "r2": {"kind": "device", "name": "twin", "host": None},
            "r3": {"kind": "group", "path": ["Nowhere"]},
            "r4": {"kind": "device", "name": "other", "host": "127.0.0.3"},  # by host: edge
        },
    }
    gid = inv["root"]
    t1 = await make_device(admin, name="twin", host="192.0.2.1", group_id=gid)
    t2 = await make_device(admin, name="Twin", host="192.0.2.2", group_id=gid)
    prev = (await _import(admin, file)).json()
    st = {x["ref"]: x for x in prev["refs"]}
    assert st["r1"]["status"] == "matched" and st["r1"]["match"]["id"] == inv["s"][0]["id"]
    assert st["r2"]["status"] == "ambiguous" and st["r2"]["match"] is None
    assert [c["id"] for c in st["r2"]["candidates"]] == [t1["id"], t2["id"]]
    assert st["r3"]["status"] == "unresolved" and st["r3"]["candidates"] == []
    assert st["r4"]["match"]["id"] == inv["d"][2]["id"]
    # mapping: pick a candidate, leave r4 unresolved; r1 uses the proposal
    r = await _import(
        admin,
        file,
        dry_run=False,
        digest=prev["digest"],
        mapping={"r2": t2["id"], "r4": None},
    )
    assert r.status_code == 201, r.text
    ws = {w["id"]: w["bind"] for w in r.json()["definition"]["widgets"]}
    assert ws["a"]["sensor"]["sensor_id"] == inv["s"][0]["id"]
    assert ws["b"]["selector"]["scope"] == {"device_id": t2["id"]}
    assert ws["c"]["selector"]["scope"] == {"group_id": 0}  # unresolved -> 0 -> not_found
    assert ws["d"]["selector"]["scope"] == {"device_id": 0}
    data = (await admin.post(f"/api/dashboards/{r.json()['id']}/data", json={})).json()
    assert data["widgets"]["c"]["state"] == "not_found"
    # a mapping to a missing object / an unknown ref -> 422
    for mapping in ({"r2": 999999}, {"r9": 1}, {"r1": 999998}):
        r = await _import(admin, file, dry_run=False, digest=prev["digest"], mapping=mapping)
        assert r.status_code == 422, mapping
    # the file changed since the preview -> 409
    file["name"] = "Changed"
    r = await _import(admin, file, dry_run=False, digest=prev["digest"])
    assert r.status_code == 409 and r.json()["error"]["code"] == "import_digest_mismatch"
    r = await _import(admin, file, dry_run=False)
    assert r.status_code == 409


async def test_invalid_files(rt: Runtime, app: Any, on: httpx.AsyncClient) -> None:
    admin = on
    ok = {
        "netmon_dashboard": 1,
        "name": "X",
        "definition": {"schema": 1},
        "refs": {},
    }
    assert (await _import(admin, ok)).status_code == 200
    cases = [
        ([1, 2], ["body", "file"]),
        ({"name": "x"}, ["body", "file"]),
        ({**ok, "netmon_dashboard": 2}, ["body", "file", "netmon_dashboard"]),
        ({**ok, "name": ""}, ["body", "file", "name"]),
        ({**ok, "refs": {"r1": {"kind": "device", "name": "a"}}}, ["body", "file", "refs", "r1"]),
        ({**ok, "refs": {"x": {"kind": "group", "path": ["a"]}}}, ["body", "file", "refs", "x"]),
        (
            {**ok, "definition": {"schema": 1, "widgets": [W("a", "nope", None, 0)]}},
            ["body", "file", "definition", "widgets", 0, "type"],
        ),
    ]
    for file, loc in cases:
        r = await _import(admin, file)
        assert r.status_code == 422, file
        err = r.json()["error"]
        assert err["code"] == "import_invalid", file
        assert err["details"][0]["loc"] == loc, (file, err)
    # unsupported version message
    r = await _import(admin, {**ok, "netmon_dashboard": 7})
    assert "unsupported file version" in r.json()["error"]["message"]
    # size: at most 2 x dashboards_definition_max_bytes
    await _set(rt, "dashboards_definition_max_bytes", 16384)
    big = {
        **ok,
        "definition": {"schema": 1, "widgets": [W("t", "text", None, 0, markdown="x" * 4000)]},
    }
    big["padding"] = "y" * 33000
    r = await _import(admin, big)
    assert r.status_code == 422 and r.json()["error"]["code"] == "import_invalid"


async def test_export_of_deleted_target_and_visibility(
    rt: Runtime, app: Any, on: httpx.AsyncClient, viewer: httpx.AsyncClient
) -> None:
    admin = on
    dev = await make_device(admin, name="gone")
    s = await make_sensor(admin, dev["id"], "ping", name="P")
    d = await _create(
        admin,
        "Gone",
        definition={
            "schema": 1,
            "widgets": [W("v", "value", {"sensor": {"sensor_id": s["id"]}}, 0)],
        },
    )
    await admin.delete(f"/api/devices/{dev['id']}")
    exp = (await admin.get(f"/api/dashboards/{d['id']}/export")).json()
    assert exp["definition"]["widgets"][0]["bind"]["sensor"]["sensor_id"] == 0
    assert exp["refs"] == {}
    # another user's personal dashboard: 404
    assert (await viewer.get(f"/api/dashboards/{d['id']}/export")).status_code == 404


# ---------------------------------------------------------------- [infra-F0] IT-X13 bindings
XFER_TEMPLATE = """
schema: 2
id: {tid}
version: 1
name: {{en: "{name}", he: "{name} he"}}
priority: 0
match: []
requires: {{source: synthetic, feature: infra_servers}}
params:
  - {{key: inst, type: string, default: "", label: {{en: Instance}}}}
instance_param: inst
queries:
  - {{id: rows, kind: synthetic, interval_s: 60, rows: 2, fields: 4}}
sensors:
  - id: health
    name: {{en: Health}}
    query: rows
    channels: [{{key: v, from: f1}}]
instance_sets:
  - id: items
    name: {{en: Items}}
    query: rows
    key: key
    label: label
    attributes: [f1]
    max: 10
    missing_policy: alert
views:
  - id: items
    title: {{en: Items}}
    set: items
    columns: [{{field: label, title: {{en: Item}}}}]
"""


@pytest.fixture
def xfer_templates(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    from netmon.templates import registry

    monkeypatch.setenv("NETMON_LOAD_HARNESS", "1")
    for tid, name in (("qa_xfer", "Transfer"), ("qa_other", "Other")):
        (tmp_path / f"{tid}.yaml").write_text(XFER_TEMPLATE.format(tid=tid, name=name))
    before = registry.current()
    registry.install(registry.build(registry.BUILTIN_DIR, tmp_path))
    assert {"qa_xfer", "qa_other"} <= set(registry.current().service_by_id)
    try:
        yield
    finally:
        registry.install(before)


async def _binding(
    rt: Runtime, admin: httpx.AsyncClient, device_id: int, tid: str = "qa_xfer", inst: str = ""
) -> int:
    rt.features.values["infra_servers"] = True
    r = await admin.post(
        f"/api/devices/{device_id}/bindings", json={"template_id": tid, "params": {"inst": inst}}
    )
    assert r.status_code == 201, r.text
    return int(r.json()["id"])


def _view_w(wid: str, y: int, scope: Any, template: str = "qa_xfer") -> dict[str, Any]:
    return W(wid, "table", {"view": {"template": template, "view": "items", "scope": scope}}, y)


def _ts_w(wid: str, y: int, scope: Any) -> dict[str, Any]:
    bind = {"template_sensor": {"template": "qa_xfer", "sensor": "health", "scope": scope}}
    return W(wid, "value", bind, y)


BVAR = {"key": "b", "type": "binding", "label": "Server", "filter": {"template": "qa_xfer"}}


async def test_binding_refs_round_trip(
    rt: Runtime, app: Any, on: httpx.AsyncClient, xfer_templates: None
) -> None:
    admin = on
    try:
        dev = await make_device(admin, name="srv-a", host="10.1.1.1")
        b0 = await _binding(rt, admin, dev["id"])
        b1 = await _binding(rt, admin, dev["id"], inst="Main")
        definition = {
            "schema": 1,
            "variables": [{**BVAR, "default": b1}],
            "widgets": [
                _view_w("t", 0, {"binding_id": b0}),
                _ts_w("v", 2, {"var": "b"}),
                W("x", "text", None, 4, markdown="no infra"),
            ],
        }
        d = await _create(admin, "Infra", definition=definition)
        exp = (await admin.get(f"/api/dashboards/{d['id']}/export")).json()
        defn = exp["definition"]
        # no binding / device id in the file: refs with the natural identity
        assert set(defn["variables"][0]["default"]) == {"ref"}
        assert set(defn["widgets"][0]["bind"]["view"]["scope"]["binding_id"]) == {"ref"}
        assert not _ints_in([w["bind"] for w in defn["widgets"]])
        assert sorted(exp["refs"].values(), key=lambda r: r["instance_key"]) == [
            {
                "kind": "binding",
                "template": "qa_xfer",
                "device": {"name": "srv-a", "host": "10.1.1.1"},
                "instance_key": key,
            }
            for key in ("", "Main")
        ]
        assert not _ints_in(defn["variables"]) and not _ints_in(exp["refs"])  # no id at all
        prev = (await _import(admin, exp)).json()
        by_key = {x["wanted"]["instance_key"]: x for x in prev["refs"]}
        assert by_key[""]["status"] == "matched" and by_key["Main"]["status"] == "matched"
        assert by_key[""]["match"] == {"id": b0, "label": "srv-a / Transfer"}
        assert by_key["Main"]["match"] == {"id": b1, "label": "srv-a / Transfer (Main)"}
        assert by_key[""]["used_by"] == ["t"] and by_key["Main"]["used_by"] == ["v", "var:b"]
        assert by_key[""]["reason"] is None
        assert prev["templates"] == [
            {
                "template": "qa_xfer",
                "name": {"en": "Transfer", "he": "Transfer he"},
                "state": "available",
                "widgets": ["t", "v"],
            }
        ]
        assert prev["warnings"] == []
        r = await _import(admin, exp, dry_run=False, digest=prev["digest"])
        assert r.status_code == 201, r.text
        assert r.json()["definition"] == d["definition"]  # re-mapped to the same bindings
        # a deleted binding is exported as 0 (unresolved), as for every kind
        r = await admin.delete(f"/api/bindings/{b0}", params={"sensors": "delete"})
        assert r.status_code == 204, r.text
        exp2 = (await admin.get(f"/api/dashboards/{d['id']}/export")).json()
        assert [r["instance_key"] for r in exp2["refs"].values()] == ["Main"]
        assert exp2["definition"]["widgets"][0]["bind"]["view"]["scope"]["binding_id"] == 0
    finally:
        rt.features.values.pop("infra_servers", None)


async def test_binding_refs_unmatched_templates_and_states(
    rt: Runtime, app: Any, on: httpx.AsyncClient, xfer_templates: None
) -> None:
    from netmon.dashboards import transfer
    from netmon.dashboards.data.principal import Principal
    from netmon.services.status import load_inventory

    admin = on
    try:
        root = await default_group_id(admin)
        root_name = next(
            g["name"] for g in (await admin.get("/api/groups")).json()["items"] if g["id"] == root
        )
        srv = await make_device(admin, name="srv-a", host="10.1.1.1")
        await _binding(rt, admin, srv["id"], inst="Main")
        other_tpl = await _binding(rt, admin, srv["id"], tid="qa_other")
        tw1 = await make_device(admin, name="twin", host="192.0.2.1")
        tw2 = await make_device(admin, name="twin", host="192.0.2.2")
        tb1 = await _binding(rt, admin, tw1["id"])
        tb2 = await _binding(rt, admin, tw2["id"])
        srv_ref = {"name": "srv-a", "host": "10.1.1.1"}

        def bref(device: dict[str, Any], key: str) -> dict[str, Any]:
            return {"kind": "binding", "template": "qa_xfer", "device": device, "instance_key": key}

        file = {
            "netmon_dashboard": 1,
            "name": "Elsewhere",
            "definition": {
                "schema": 1,
                "variables": [{**BVAR, "default": {"ref": "r3"}}],
                "widgets": [
                    _view_w("w1", 0, {"binding_id": {"ref": "r1"}}),
                    _ts_w("w2", 2, {"binding_id": {"ref": "r2"}}),
                    _view_w("w3", 4, {"binding_id": {"ref": "r4"}}),
                    _view_w("w4", 6, {"group_id": {"ref": "r5"}}, template="qa_gone"),
                    _ts_w("w5", 8, {"var": "b"}),
                    W("w6", "text", None, 10, markdown="plain"),
                ],
            },
            "refs": {
                "r1": bref({"name": "nowhere", "host": None}, ""),
                "r2": bref(srv_ref, "other"),
                "r3": bref(srv_ref, "main"),  # case differs from "Main": a value, not a name
                "r4": bref({"name": "twin", "host": None}, ""),
                "r5": {"kind": "group", "path": [root_name]},
            },
        }
        r = await _import(admin, file)
        assert r.status_code == 200, r.text
        prev = r.json()
        st = {x["ref"]: x for x in prev["refs"]}
        assert (st["r1"]["status"], st["r1"]["reason"]) == ("unresolved", "no_device")
        assert (st["r2"]["status"], st["r2"]["reason"]) == ("unresolved", "not_bound")
        assert (st["r3"]["status"], st["r3"]["reason"]) == ("unresolved", "not_bound")
        assert st["r4"]["status"] == "ambiguous" and st["r4"]["reason"] is None
        assert [c["id"] for c in st["r4"]["candidates"]] == [tb1, tb2]
        assert st["r4"]["candidates"][0]["label"] == "twin / Transfer"
        assert (st["r5"]["status"], st["r5"]["reason"]) == ("matched", None)
        assert [st[k]["used_by"] for k in ("r1", "r2", "r3", "r4", "r5")] == [
            ["w1"],
            ["w2"],
            ["w5", "var:b"],
            ["w3"],
            ["w4"],
        ]
        assert prev["templates"] == [
            {"template": "qa_gone", "name": None, "state": "not_installed", "widgets": ["w4"]},
            {
                "template": "qa_xfer",
                "name": {"en": "Transfer", "he": "Transfer he"},
                "state": "available",
                "widgets": ["w1", "w2", "w3", "w5"],
            },
        ]
        assert prev["warnings"] == [
            "3 widgets use bindings that could not be matched",
            "1 widget uses templates not installed here",
        ]
        # [infra-F0] additive en / he, index by index with `warnings` (unchanged above)
        assert [w["en"] for w in prev["warnings_l10n"]] == prev["warnings"]
        assert [w["he"] for w in prev["warnings_l10n"]] == [
            "3 רכיבים משתמשים בשיוכי תבנית שלא נמצאה להם התאמה",
            "רכיב אחד משתמש בתבניות שאינן מותקנות כאן",
        ]
        # mapping: a binding of another template / a missing binding -> 422 on the ref
        for bad in (other_tpl, 999999):
            r = await _import(
                admin, file, dry_run=False, digest=prev["digest"], mapping={"r4": bad}
            )
            assert r.status_code == 422, bad
            err = r.json()["error"]
            assert err["code"] == "validation_error"
            assert err["details"][0]["loc"] == ["body", "mapping", "r4"]
        # a binding on a device the caller cannot see is not a valid target (kiosk principal)
        async with rt.sessionmaker() as session:
            inv = await load_inventory(session)
            infra = await transfer.infra_for(session, rt, "he", True)
        site = (await admin.post("/api/groups", json={"name": "Site", "parent_id": root})).json()
        kiosk = Principal.for_kiosk(screen_id=1, scope_group_id=site["id"], show_addresses=True)
        want = file["refs"]["r4"]
        assert not transfer.valid_target(inv, kiosk, "binding", tb1, want, infra)
        user = Principal("user", user_id=1, is_admin=True)
        assert transfer.valid_target(inv, user, "binding", tb1, want, infra)
        assert infra.template_name("qa_xfer") == "Transfer he"  # the caller's language
        # apply with the pick; unresolved scope -> 0, unresolved binding default -> null
        r = await _import(admin, file, dry_run=False, digest=prev["digest"], mapping={"r4": tb2})
        assert r.status_code == 201, r.text
        new = r.json()
        ws = {w["id"]: w["bind"] for w in new["definition"]["widgets"]}
        assert ws["w1"]["view"]["scope"] == {"binding_id": 0}
        assert ws["w3"]["view"]["scope"] == {"binding_id": tb2}
        assert new["definition"]["variables"][0]["default"] is None
        data = (await admin.post(f"/api/dashboards/{new['id']}/data", json={})).json()
        w = data["widgets"]
        assert w["w1"]["state"] == "not_found" and w["w2"]["state"] == "not_found"
        assert w["w4"]["state"] == "not_found"  # template not installed here
        assert (w["w5"]["state"], w["w5"]["reason"]) == ("misconfigured", "variable_unset")
        assert w["w3"]["state"] == "ok", w["w3"]

        # every infra feature OFF: still matched (the binding exists), `feature_off`, and the
        # import stores the dashboard; its widgets render unavailable / feature_off
        rt.features.values.pop("infra_servers", None)
        from netmon.dashboards.data.engine import cache_of

        cache_of(rt).clear()
        prev = (await _import(admin, file, mapping={"r4": tb1})).json()
        assert {t["template"]: t["state"] for t in prev["templates"]} == {
            "qa_gone": "not_installed",
            "qa_xfer": "feature_off",
        }
        assert {x["ref"]: x["status"] for x in prev["refs"]}["r4"] == "ambiguous"
        assert prev["warnings"] == [
            "3 widgets use bindings that could not be matched",
            "1 widget uses templates not installed here",
            "4 widgets need an infrastructure feature that is OFF",
        ]
        assert [w["en"] for w in prev["warnings_l10n"]] == prev["warnings"]
        assert prev["warnings_l10n"][2]["he"] == "4 רכיבים דורשים תכונת תשתית כבויה"
        r = await _import(admin, file, dry_run=False, digest=prev["digest"], mapping={"r4": tb1})
        assert r.status_code == 201, r.text
        data = (await admin.post(f"/api/dashboards/{r.json()['id']}/data", json={})).json()
        w3 = data["widgets"]["w3"]
        assert (w3["state"], w3["reason"]) == ("unavailable", "feature_off")
    finally:
        rt.features.values.pop("infra_servers", None)


def test_import_warnings_l10n_counts() -> None:
    """[infra-F0] `warnings_l10n`: en / he count lines aligned with `warnings`, Hebrew singular
    ("רכיב אחד …" with a singular verb), dual ("שני רכיבים …") and plural forms; none when
    nothing is wrong."""
    from netmon.dashboards import transfer

    def case(n_unmatched: int, n_missing: int, n_off: int) -> list[dict[str, str]]:
        refs = [
            {
                "wanted": {"kind": "binding"},
                "status": "unresolved",
                "used_by": [f"u{i}" for i in range(n_unmatched)] + ["var:b"],
            }
        ]
        templates = [
            {"state": "not_installed", "widgets": [f"m{i}" for i in range(n_missing)]},
            {"state": "feature_off", "widgets": [f"o{i}" for i in range(n_off)]},
            {"state": "available", "widgets": ["a1"]},
        ]
        l10n = transfer.warnings_l10n(refs, templates)
        assert [w["en"] for w in l10n] == transfer.warnings(refs, templates)
        return l10n

    assert case(0, 0, 0) == []
    assert case(1, 1, 1) == [
        {
            "en": "1 widget uses bindings that could not be matched",
            "he": "רכיב אחד משתמש בשיוכי תבנית שלא נמצאה להם התאמה",
        },
        {
            "en": "1 widget uses templates not installed here",
            "he": "רכיב אחד משתמש בתבניות שאינן מותקנות כאן",
        },
        {
            "en": "1 widget needs an infrastructure feature that is OFF",
            "he": "רכיב אחד דורש תכונת תשתית כבויה",
        },
    ]
    assert [w["he"] for w in case(2, 2, 2)] == [
        "שני רכיבים משתמשים בשיוכי תבנית שלא נמצאה להם התאמה",
        "שני רכיבים משתמשים בתבניות שאינן מותקנות כאן",
        "שני רכיבים דורשים תכונת תשתית כבויה",
    ]
    assert [w["en"] for w in case(2, 0, 11)] == [
        "2 widgets use bindings that could not be matched",
        "11 widgets need an infrastructure feature that is OFF",
    ]
    assert [w["he"] for w in case(0, 11, 0)] == ["11 רכיבים משתמשים בתבניות שאינן מותקנות כאן"]
