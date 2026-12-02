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
from tests.conftest import make_device, make_sensor, requires_db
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
