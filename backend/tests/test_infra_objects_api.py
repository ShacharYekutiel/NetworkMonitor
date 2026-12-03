"""[infra-S1] S1-05: `GET /api/infra/objects` / `{id}` (api.md § [infra-S1] "the VM list") — every
filter (tri-state `removed`), sort and keyset paging with ties, the capped count, facets, the
host / cluster typeahead (prefix first, `limit` clamped to `infra_object_picker_max`), the
`InfraObject` shape (`tags` array, `datastores` with names, host / cluster names), feature OFF →
409, and a fixed number of statements per page at 50 and 5 000 objects."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import event, text

from netmon.runtime import Runtime
from tests.conftest import make_device, requires_db

pytestmark = requires_db

T0 = datetime(2026, 12, 3, 10, 0, tzinfo=UTC)


@pytest.fixture
async def virt(rt: Runtime, admin: httpx.AsyncClient) -> AsyncIterator[httpx.AsyncClient]:
    rt.features.values["infra_virtualization"] = True
    try:
        yield admin
    finally:
        rt.features.values.pop("infra_virtualization", None)


async def _source(rt: Runtime, admin: httpx.AsyncClient, name: str) -> dict[str, int]:
    d = await make_device(admin, name=name)
    async with rt.sessionmaker() as s:
        b = (
            await s.execute(
                text(
                    "INSERT INTO template_bindings (device_id, template_id, template_version, "
                    "template_source, resolved, resolved_digest) VALUES (:d, 'vmware_vcenter', "
                    "1, 'builtin', '{}', repeat('a', 64)) RETURNING id"
                ),
                {"d": d["id"]},
            )
        ).scalar_one()
        await s.execute(
            text("INSERT INTO infra_vsphere_sources (binding_id) VALUES (:b)"), {"b": b}
        )
        await s.execute(
            text(
                "INSERT INTO infra_collection_state (device_id, source, state) "
                "VALUES (:d, 'vsphere', 'ok')"
            ),
            {"d": d["id"]},
        )
        await s.commit()
    return {"device": d["id"], "binding": int(b)}


async def _obj(
    rt: Runtime,
    src: dict[str, int],
    ref: str,
    type_: str,
    name: str,
    attrs: dict[str, Any] | None = None,
    conditions: dict[str, Any] | None = None,
    deleted: datetime | None = None,
    device_id: int | None = None,
) -> int:
    async with rt.sessionmaker() as s:
        oid = (
            await s.execute(
                text(
                    "INSERT INTO infra_objects (binding_id, source_device_id, type, ref, name, "
                    "attributes, conditions, device_id, first_seen, last_seen, deleted_at) "
                    "VALUES (:b, :d, :t, :r, :n, CAST(:a AS jsonb), CAST(:c AS jsonb), :dev, :fs, "
                    ":fs, :del) RETURNING id"
                ),
                {
                    "b": src["binding"],
                    "d": src["device"],
                    "t": type_,
                    "r": ref,
                    "n": name,
                    "a": json.dumps(attrs or {}),
                    "c": json.dumps(conditions or {}),
                    "dev": device_id,
                    "fs": T0,
                    "del": deleted,
                },
            )
        ).scalar_one()
        await s.commit()
    return int(oid)


def _cond(state: str, detail: str) -> dict[str, Any]:
    return {"state": state, "since": T0.isoformat(), "detail": detail}


async def _lab(rt: Runtime, admin: httpx.AsyncClient) -> dict[str, Any]:
    a = await _source(rt, admin, "vc-a")
    b = await _source(rt, admin, "vc-b")
    promoted = await make_device(admin, name="app-01")
    await _obj(rt, a, "domain-c7", "cluster", "Cluster-A")
    await _obj(rt, a, "host-11", "host", "esx-a1", {"cluster_ref": "domain-c7"})
    await _obj(rt, a, "host-12", "host", "esx-a2", {"cluster_ref": "domain-c7"})
    await _obj(rt, a, "host-13", "host", "other-esx", {"cluster_ref": "domain-c7"})
    await _obj(rt, a, "datastore-1", "datastore", "ds-a-ssd")
    await _obj(rt, b, "host-21", "host", "esx-b1")
    old = T0 - timedelta(days=40)

    def vmattrs(host: str, power: str, folder: str, **kw: Any) -> dict[str, Any]:
        return {
            "power": power,
            "host_ref": host,
            "cluster_ref": "domain-c7" if host.startswith("host-1") else None,
            "folder_path": folder,
            "datastore_refs": ["datastore-1"],
            "guest_os": "Ubuntu Linux (64-bit)",
            "cpu_mhz": 100,
            "mem_mb_used": 512,
            "snapshot_count": 0,
            "snapshot_oldest": None,
            "tags": [],
            **kw,
        }

    ids = {
        "web-01": await _obj(
            rt,
            a,
            "vm-1",
            "vm",
            "web-01",
            vmattrs(
                "host-11", "on", "/Prod/Web", tags=["prod", "web"], ip="10.20.0.11", cpu_mhz=300
            ),
        ),
        "web-02": await _obj(
            rt,
            a,
            "vm-2",
            "vm",
            "Web-02",
            vmattrs("host-12", "on", "/Prod/Web", tags=["prod", "web"], cpu_mhz=300),
            {"tools_not_running": _cond("warning", "VMware Tools not running")},
        ),
        "db-01": await _obj(
            rt,
            a,
            "vm-3",
            "vm",
            "db-01",
            vmattrs(
                "host-11",
                "on",
                "/Prod/DB",
                tags=["prod", "db"],
                snapshot_count=3,
                snapshot_oldest=old.isoformat(),
            ),
            {
                "snapshot_age": _cond("warning", "40 days"),
                "guest_disk_full": _cond("down", "disk / 97 %"),
            },
        ),
        "db-02": await _obj(
            rt,
            a,
            "vm-4",
            "vm",
            "db-02",
            vmattrs("host-12", "off", "/Prod/DB", tags="prod,db"),
            {"power_off_unexpected": _cond("down", "power-off source unknown")},
        ),
        "lab-01": await _obj(
            rt,
            a,
            "vm-5",
            "vm",
            "lab-01",
            vmattrs("host-11", "suspended", "/Lab", tags=["lab"], hostname="lab01.example.test"),
        ),
        "app-01": await _obj(
            rt,
            a,
            "vm-6",
            "vm",
            "app-01",
            vmattrs("host-11", "on", "/Prod/App"),
            device_id=promoted["id"],
        ),
        "old-01": await _obj(
            rt, a, "vm-7", "vm", "old-01", vmattrs("host-11", "off", "/Prod/Web"), deleted=T0
        ),
        "b-web-01": await _obj(
            rt, b, "vm-1", "vm", "b-web-01", vmattrs("host-21", "on", "/Prod/Web", tags=["web"])
        ),
    }
    return {"a": a, "b": b, "ids": ids, "promoted": promoted["id"]}


async def _get(c: httpx.AsyncClient, **params: Any) -> dict[str, Any]:
    r = await c.get("/api/infra/objects", params=params)
    assert r.status_code == 200, r.text
    return r.json()


def _names(page: dict[str, Any]) -> list[str]:
    return [o["name"] for o in page["items"]]


async def test_feature_off_and_validation(rt: Runtime, admin: httpx.AsyncClient) -> None:
    r = await admin.get("/api/infra/objects")
    assert r.status_code == 409 and r.json()["error"]["code"] == "feature_disabled"
    assert r.json()["error"]["details"] == [{"feature": "infra_virtualization"}]
    r = await admin.get("/api/infra/objects/1")
    assert r.status_code == 409
    rt.features.values["infra_virtualization"] = True
    try:
        for params, loc in (
            ({"limit": 10}, "limit"),
            ({"limit": 501}, "limit"),
            ({"type": "folder"}, "type"),
            ({"power": "on,sleeping"}, "power"),
            ({"removed": "yes"}, "removed"),
            ({"sort": "uuid"}, "sort"),
            ({"dir": "up"}, "dir"),
            ({"status": "red"}, "status"),
            ({"condition": "nope"}, "condition"),
            ({"cursor": "!!!"}, "cursor"),
            ({"type": "host", "limit": 0}, "limit"),
        ):
            r = await admin.get("/api/infra/objects", params=params)
            assert r.status_code == 422, (params, r.text)
            assert r.json()["error"]["details"][0]["loc"] == ["query", loc], (params, r.text)
        r = await admin.get("/api/infra/objects", params={"binding_id": 999_999})
        assert r.status_code == 422 and r.json()["error"]["code"] == "not_vsphere_binding"
        r = await admin.get("/api/infra/objects/999999")
        assert r.status_code == 404
    finally:
        rt.features.values.pop("infra_virtualization", None)


async def test_source_without_inventory_is_an_empty_stale_page(
    rt: Runtime, virt: httpx.AsyncClient
) -> None:
    """QA defect: a vSphere binding before its first collection (no `infra_vsphere_sources`
    row, no objects) answers an empty, stale page — not 422 not_vsphere_binding."""
    d = await make_device(virt, name="vc-new")
    async with rt.sessionmaker() as s:
        bid = (
            await s.execute(
                text(
                    "INSERT INTO template_bindings (device_id, template_id, template_version, "
                    "template_source, resolved, resolved_digest) VALUES (:d, 'vmware_vcenter', "
                    "1, 'builtin', '{}', repeat('a', 64)) RETURNING id"
                ),
                {"d": d["id"]},
            )
        ).scalar_one()
        await s.commit()
    for params in ({"binding_id": bid}, {"source_device_id": d["id"]}):
        r = await virt.get("/api/infra/objects", params={**params, "facets": "true"})
        assert r.status_code == 200, r.text
        page = r.json()
        assert page["items"] == [] and page["total"] == 0 and page["stale"] is True, page
    r = await virt.get("/api/infra/objects", params={"type": "host", "binding_id": bid})
    assert r.status_code == 200 and r.json()["items"] == []


async def test_filters_shape_and_facets(rt: Runtime, virt: httpx.AsyncClient) -> None:
    lab = await _lab(rt, virt)
    p = await _get(virt)
    assert _names(p) == ["app-01", "b-web-01", "db-01", "db-02", "lab-01", "web-01", "Web-02"]
    assert p["total"] == 7 and p["capped"] is False and p["next_cursor"] is None
    assert p["facets"] is None and p["stale"] is False
    web01 = next(o for o in p["items"] if o["name"] == "web-01")
    assert set(web01) == {
        "id", "binding_id", "source_device_id", "source_name", "type", "ref", "name",
        "attributes", "host", "cluster", "datastores", "conditions", "status", "device",
        "first_seen", "last_seen", "deleted_at",
    }  # fmt: skip
    assert web01["source_name"] == "vc-a" and web01["type"] == "vm"
    assert web01["host"] == {"ref": "host-11", "name": "esx-a1", "device_id": None}
    assert web01["cluster"] == {"ref": "domain-c7", "name": "Cluster-A"}
    assert web01["datastores"] == [{"ref": "datastore-1", "name": "ds-a-ssd"}]
    assert web01["attributes"]["tags"] == ["prod", "web"]
    assert web01["status"] == "up" and web01["device"] is None
    db02 = next(o for o in p["items"] if o["name"] == "db-02")
    assert db02["attributes"]["tags"] == ["prod", "db"]  # an older joined value reads as an array
    db01 = next(o for o in p["items"] if o["name"] == "db-01")
    assert db01["status"] == "down" and set(db01["conditions"]) == {
        "snapshot_age",
        "guest_disk_full",
    }
    assert db01["conditions"]["guest_disk_full"]["detail_l10n"]["en"] == "disk / 97 %"
    assert 39.9 < db01["attributes"]["snapshot_oldest_age_d"] < 9999
    app = next(o for o in p["items"] if o["name"] == "app-01")
    assert app["device"] == {"id": lab["promoted"], "name": "app-01"}

    a = lab["a"]["binding"]
    cases: list[tuple[dict[str, Any], list[str]]] = [
        ({"binding_id": a}, ["app-01", "db-01", "db-02", "lab-01", "web-01", "Web-02"]),
        ({"source_device_id": lab["b"]["device"]}, ["b-web-01"]),
        ({"q": "WEB"}, ["b-web-01", "web-01", "Web-02"]),
        ({"q": "10.20.0"}, ["web-01"]),  # ip
        ({"q": "lab01.example"}, ["lab-01"]),  # hostname
        ({"q": "ubuntu", "binding_id": lab["b"]["binding"]}, ["b-web-01"]),  # guest_os
        ({"q": "%"}, []),  # LIKE metacharacters are literal
        ({"power": "off,suspended"}, ["db-02", "lab-01"]),
        ({"host": "host-12"}, ["db-02", "Web-02"]),
        (
            {"cluster": "domain-c7", "binding_id": a},
            ["app-01", "db-01", "db-02", "lab-01", "web-01", "Web-02"],
        ),
        ({"folder": "/Prod/D"}, ["db-01", "db-02"]),
        ({"tag": "db"}, ["db-01", "db-02"]),
        ({"tag": "we"}, []),  # exact tag name
        ({"condition": "any"}, ["db-01", "db-02", "Web-02"]),
        ({"condition": "snapshot_age"}, ["db-01"]),
        ({"status": "down"}, ["db-01", "db-02"]),
        ({"status": "warning"}, ["Web-02"]),
        ({"status": "up"}, ["app-01", "b-web-01", "lab-01", "web-01"]),
        ({"promoted": "true"}, ["app-01"]),
        ({"promoted": "false", "binding_id": a}, ["db-01", "db-02", "lab-01", "web-01", "Web-02"]),
        ({"removed": "only"}, ["old-01"]),
        (
            {"removed": "include", "folder": "/Prod/Web", "binding_id": a},
            ["old-01", "web-01", "Web-02"],
        ),
    ]
    for params, want in cases:
        assert _names(await _get(virt, **params)) == want, params
    removed = (await _get(virt, removed="only"))["items"][0]
    assert removed["deleted_at"] is not None
    r = await virt.get(f"/api/infra/objects/{lab['ids']['old-01']}")
    assert r.status_code == 200 and r.json()["name"] == "old-01"  # also a removed one

    f = (await _get(virt, facets="true", power="on", binding_id=a))["facets"]
    # each facet under every filter except its own
    assert f["power"] == {"on": 4, "off": 1, "suspended": 1}
    assert f["condition"] == {
        "power_off_unexpected": 0,
        "snapshot_age": 1,
        "tools_not_running": 1,
        "heartbeat_lost": 0,
        "guest_disk_full": 1,
    }
    assert f["promoted"] == 1


async def test_sort_and_keyset_paging_with_ties(rt: Runtime, virt: httpx.AsyncClient) -> None:
    lab = await _lab(rt, virt)
    for sort, direction, want in (
        ("power", "asc", ["db-02", "app-01", "b-web-01", "db-01", "web-01", "Web-02", "lab-01"]),
        ("cpu_mhz", "desc", ["web-01", "Web-02", "app-01", "b-web-01", "db-01", "db-02", "lab-01"]),
        ("status", "desc", ["db-01", "db-02", "Web-02", "app-01", "b-web-01", "lab-01", "web-01"]),
        ("host", "asc", ["app-01", "db-01", "lab-01", "web-01", "db-02", "Web-02", "b-web-01"]),
        (
            "snapshot_oldest_age_d",
            "desc",
            ["db-01", "app-01", "b-web-01", "db-02", "lab-01", "web-01", "Web-02"],
        ),
        ("ip", "asc", ["web-01", "app-01", "b-web-01", "db-01", "db-02", "lab-01", "Web-02"]),
    ):
        assert _names(await _get(virt, sort=sort, dir=direction)) == want, sort
    # 60 more VMs with the same cpu_mhz: paging over ties is stable and complete
    a = lab["a"]
    for i in range(60):
        await _obj(rt, a, f"vm-x{i}", "vm", f"tie-{i:02d}", {"power": "on", "cpu_mhz": 100})
    seen: list[str] = []
    cursor = None
    while True:
        params: dict[str, Any] = {"sort": "cpu_mhz", "dir": "desc", "limit": 25}
        if cursor:
            params["cursor"] = cursor
        page = await _get(virt, **params)
        assert page["total"] == 67
        seen += _names(page)
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert len(seen) == 67 and len(set(seen)) == 67
    assert seen[:2] == ["web-01", "Web-02"] and seen[-1] == "tie-59"  # ties: lower(name), id
    # a cursor made for another sort: the first page
    first = await _get(virt, sort="cpu_mhz", dir="desc", limit=25)
    other = await _get(virt, sort="name", limit=25, cursor=first["next_cursor"])
    assert _names(other)[0] == "app-01"


async def test_typeahead_prefix_first_and_clamped(rt: Runtime, virt: httpx.AsyncClient) -> None:
    lab = await _lab(rt, virt)
    p = await _get(virt, type="host", binding_id=lab["a"]["binding"], q="esx")
    assert _names(p) == ["esx-a1", "esx-a2", "other-esx"]  # prefix matches first
    p = await _get(virt, type="cluster", q="clu")
    assert _names(p) == ["Cluster-A"] and p["facets"] is None
    for i in range(70):
        await _obj(rt, lab["a"], f"host-p{i}", "host", f"pick-{i:02d}")
    p = await _get(virt, type="host", q="pick", limit=5000)  # clamped, not refused
    assert len(p["items"]) == 50 and p["total"] == 70
    r = await virt.put("/api/settings", json={"infra_object_picker_max": 10})
    assert r.status_code == 200, r.text
    p = await _get(virt, type="host", q="pick", limit=500)
    assert len(p["items"]) == 10


async def test_capped_total_and_stale(rt: Runtime, virt: httpx.AsyncClient) -> None:
    lab = await _lab(rt, virt)
    r = await virt.put("/api/settings", json={"infra_view_max_rows": 100})
    assert r.status_code == 200, r.text
    await _bulk(rt, lab["a"], 150)
    p = await _get(virt, limit=25)
    assert p["total"] == 100 and p["capped"] is True and len(p["items"]) == 25
    async with rt.sessionmaker() as s:
        await s.execute(
            text("UPDATE infra_collection_state SET state = 'failed' WHERE device_id = :d"),
            {"d": lab["b"]["device"]},
        )
        await s.commit()
    assert (await _get(virt, binding_id=lab["a"]["binding"]))["stale"] is False
    assert (await _get(virt))["stale"] is True


async def _bulk(rt: Runtime, src: dict[str, int], n: int) -> None:
    async with rt.sessionmaker() as s:
        await s.execute(
            text(
                "INSERT INTO infra_objects (binding_id, source_device_id, type, ref, name, "
                "attributes, first_seen, last_seen) SELECT :b, :d, 'vm', 'vm-b' || g, "
                "'bulk-' || lpad(g::text, 6, '0'), jsonb_build_object('power', 'on', 'host_ref', "
                "'host-11', 'cluster_ref', 'domain-c7', 'datastore_refs', "
                "jsonb_build_array('datastore-1'), 'cpu_mhz', g % 97, 'tags', "
                "jsonb_build_array('t' || (g % 5))), :t, :t FROM generate_series(1, :n) g"
            ),
            {"b": src["binding"], "d": src["device"], "n": n, "t": T0},
        )
        await s.commit()


async def _statements(
    rt: Runtime, virt: httpx.AsyncClient, params: dict[str, Any]
) -> tuple[int, dict[str, Any]]:
    stmts: list[str] = []
    background = ("netmon-rollup", "netmon-infra-load")

    def count(conn: Any, cursor: Any, statement: str, *a: Any) -> None:
        task = asyncio.current_task()
        if task is None or task.get_name() not in background:
            stmts.append(statement)

    eng = rt.engine.sync_engine
    event.listen(eng, "before_cursor_execute", count)
    try:
        r = await virt.get("/api/infra/objects", params=params)
    finally:
        event.remove(eng, "before_cursor_execute", count)
    assert r.status_code == 200, r.text
    return len([s for s in stmts if "infra_objects" in s or "template_bindings" in s]), r.json()


async def test_fixed_statements_at_50_and_5000(rt: Runtime, virt: httpx.AsyncClient) -> None:
    lab = await _lab(rt, virt)
    await _bulk(rt, lab["a"], 50)
    params = {"facets": "true", "sort": "cpu_mhz", "dir": "desc", "limit": 100, "tag": "t1"}
    small, page = await _statements(rt, virt, params)
    assert page["total"] == 10 and page["facets"]["power"]["on"] == 10
    async with rt.sessionmaker() as s:
        await s.execute(text("DELETE FROM infra_objects WHERE ref LIKE 'vm-b%'"))
        await s.commit()
    await _bulk(rt, lab["a"], 5000)
    big, page = await _statements(rt, virt, params)
    assert page["total"] == 1000 and len(page["items"]) == 100
    assert page["items"][0]["host"]["name"] == "esx-a1"  # names joined, not per row
    # scope, page, count, facets, names, sources — the same whatever the size (the scope
    # reads template_bindings since the QA defect fix, so it is counted here)
    assert small == big == 6, (small, big)
