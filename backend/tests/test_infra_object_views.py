"""[infra-S1] S1-05: object views in the schema-2 loader (`views[].objects`,
`sensors[].availability`; architecture § IT.6.7) and the views engine's object row source
(sort, keyset paging with ties, cap, kiosk address blanking, condition / status cells)."""

from __future__ import annotations

import copy
from typing import Any

import httpx
import pytest

from netmon.infra.views import engine
from netmon.runtime import Runtime
from netmon.templates import schema2
from tests.conftest import requires_db
from tests.schema2_cases import error_of, load, mut
from tests.test_infra_objects_api import _lab, _obj  # the same inventory lab

VS: dict[str, Any] = {
    "schema": 2,
    "id": "t_vs",
    "version": 1,
    "name": {"en": "vSphere test", "he": "בדיקת vSphere"},
    "priority": 0,
    "match": [],
    "requires": {"source": "vsphere", "feature": "infra_virtualization"},
    "queries": [{"id": "about", "kind": "vsphere", "interval_s": 60, "mode": "about"}],
    "sensors": [
        {
            "id": "state",
            "name": {"en": "State", "he": "מצב"},
            "query": "about",
            "channels": [{"key": "version", "from": "version"}],
        }
    ],
    "views": [
        {
            "id": "vms",
            "title": {"en": "VMs", "he": "מכונות"},
            "objects": "vm",
            "columns": [
                {"field": "label", "title": {"en": "Name", "he": "שם"}},
                {"field": "attr.power", "title": {"en": "Power", "he": "הפעלה"}},
                {"field": "attr.ip", "title": {"en": "IP", "he": "IP"}},
                {"field": "host.name", "title": {"en": "Host", "he": "מארח"}},
                {"field": "cluster.name", "title": {"en": "Cluster", "he": "אשכול"}},
                {"field": "condition.snapshot_age", "title": {"en": "Snapshots", "he": "תמונות"}},
                {"field": "status", "title": {"en": "Status", "he": "מצב"}},
            ],
            "default_sort": [{"field": "attr.cpu_mhz", "dir": "desc"}],
        }
    ],
}


def _vs(**changes: Any) -> dict[str, Any]:
    d = copy.deepcopy(VS)
    for k, v in changes.items():
        if v is None:
            d.pop(k, None)
        else:
            d[k] = v
    return d


def _view(**kw: Any) -> dict[str, Any]:
    v = copy.deepcopy(VS["views"][0])
    for k, val in kw.items():
        if val is None:
            v.pop(k, None)
        else:
            v[k] = val
    return v


# ------------------------------------------------------------------ loader
def test_object_view_loads_and_normalises() -> None:
    t = load(_vs(), "shipped")
    v = t["views"][0]
    assert (v["set"], v["objects"], v["lookup"]) == (None, "vm", None)
    assert [c["field"] for c in v["columns"]][:3] == ["label", "attr.power", "attr.ip"]
    assert v["columns"][2]["address"] is True  # attr.ip is always an address column
    assert v["columns"][1]["address"] is False
    assert v["default_sort"] == [{"field": "attr.cpu_mhz", "dir": "desc"}]
    assert "availability" not in t["sensors"][0]  # absent unless set (F0 digests unchanged)


LOADER_ERRORS: list[tuple[str, dict[str, Any], str, str]] = [
    (
        "both",
        _vs(views=[_view(set="x")]),
        "views[0]",
        "a view needs exactly one of set / objects",
    ),
    (
        "neither",
        _vs(views=[_view(objects=None)]),
        "views[0]",
        "a view needs exactly one of set / objects",
    ),
    (
        "bad_type",
        _vs(views=[_view(objects="folder")]),
        "views[0].objects",
        "invalid value: must be one of vm, host, cluster, datastore",
    ),
    (
        "lookup",
        _vs(views=[_view(lookup={"set": "x", "key": "y", "on": "key"})]),
        "views[0].lookup",
        "lookup is not allowed on object views",
    ),
    (
        "unknown_attr",
        _vs(views=[_view(columns=[{"field": "attr.nope", "title": "x"}])]),
        "views[0].columns[0].field",
        "unknown field: attr.nope",
    ),
    (
        "attr_of_other_type",
        _vs(views=[_view(objects="datastore", default_sort=None)]),
        "views[0].columns[1].field",
        "unknown field: attr.power",
    ),
    (
        "unknown_condition",
        _vs(views=[_view(columns=[{"field": "condition.cpu", "title": "x"}])]),
        "views[0].columns[0].field",
        "unknown field: condition.cpu",
    ),
    (
        "set_column_on_object_view",
        _vs(views=[_view(columns=[{"field": "channel.v", "title": "x"}])]),
        "views[0].columns[0].field",
        "unknown field: channel.v",
    ),
    (
        "sort_field",
        _vs(views=[_view(default_sort=[{"field": "lookup.label"}])]),
        "views[0].default_sort[0].field",
        "unknown field: lookup.label",
    ),
    (
        "availability_not_bool",
        _vs(sensors=[{**VS["sensors"][0], "availability": "yes"}]),
        "sensors[0].availability",
        "invalid value: must be true or false",
    ),
]


@pytest.mark.parametrize(
    ("data", "path", "message"),
    [c[1:] for c in LOADER_ERRORS],
    ids=[c[0] for c in LOADER_ERRORS],
)
def test_loader_messages(data: dict[str, Any], path: str, message: str) -> None:
    assert error_of(data) == (path, message)


def test_object_views_need_a_vsphere_template() -> None:
    d = mut({})  # the F0 base template (source http)
    d["views"] = [_view()]
    assert error_of(d) == ("views[0].objects", "object views need a vsphere template")


def test_availability_and_digest() -> None:
    t = load(_vs(sensors=[{**VS["sensors"][0], "availability": True}]), "shipped")
    assert t["sensors"][0]["availability"] is True
    off = load(_vs(sensors=[{**VS["sensors"][0], "availability": False}]), "shipped")
    assert "availability" not in off["sensors"][0]
    assert schema2.template_digest(off) == schema2.template_digest(load(_vs(), "shipped"))


# ------------------------------------------------------------------ engine: object rows
@requires_db
async def test_engine_object_rows_paging_and_blanking(
    rt: Runtime, admin: httpx.AsyncClient
) -> None:
    rt.features.values["infra_virtualization"] = True
    try:
        lab = await _lab(rt, admin)
        for i in range(30):
            await _obj(
                rt,
                lab["a"],
                f"vm-t{i}",
                "vm",
                f"tie-{i:02d}",
                {"power": "on", "cpu_mhz": 100, "ip": f"10.9.0.{i}"},
            )
        view = load(_vs(), "shipped")["views"][0]
        bids = [lab["a"]["binding"], lab["b"]["binding"]]
        seen: list[str] = []
        cursor = None
        async with rt.sessionmaker() as s:
            while True:
                page = await engine.evaluate(
                    s,
                    view=view,
                    binding_ids=bids,
                    req=engine.PageRequest(cursor=cursor, limit=25),
                    max_rows=5000,
                )
                seen += [r["cells"]["label"] for r in page.rows]
                cursor = page.next_cursor
                if cursor is None:
                    break
            assert page.total == 37 and not page.capped and page.sort == ("attr.cpu_mhz", "desc")
            assert len(seen) == 37 and len(set(seen)) == 37  # stable over ties
            assert seen[:2] == ["web-01", "Web-02"]  # cpu 300 first
            first = await engine.evaluate(
                s, view=view, binding_ids=bids, req=engine.PageRequest(limit=100), max_rows=5000
            )
            by = {r["cells"]["label"]: r for r in first.rows}
            db01 = by["db-01"]
            assert db01["cells"]["condition.snapshot_age"] == "warning"
            assert db01["status"] == "down" and db01["cells"]["status"] == "down"
            assert (
                db01["cells"]["host.name"] == "esx-a1"
                and db01["cells"]["cluster.name"] == "Cluster-A"
            )
            assert db01["present"] is True and db01["instance_id"] == lab["ids"]["db-01"]
            assert by["web-01"]["cells"]["attr.ip"] == "10.20.0.11"
            assert by["app-01"]["device_id"] == lab["promoted"]
            # kiosk without addresses: the cell is blanked and not sortable (falls back to label)
            kiosk = await engine.evaluate(
                s,
                view=view,
                binding_ids=bids,
                req=engine.PageRequest(limit=100, sort="attr.ip"),
                max_rows=5000,
                hide_addresses=True,
            )
            assert all(r["cells"]["attr.ip"] is None for r in kiosk.rows)
            assert kiosk.sort[0] == "label"
            capped = await engine.evaluate(
                s, view=view, binding_ids=bids, req=engine.PageRequest(limit=25), max_rows=10
            )
            assert capped.total == 10 and capped.capped
            empty = await engine.evaluate(
                s, view=view, binding_ids=[], req=engine.PageRequest(limit=25), max_rows=10
            )
            assert empty.rows == [] and empty.total == 0
    finally:
        rt.features.values.pop("infra_virtualization", None)
