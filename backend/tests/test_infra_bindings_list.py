"""[infra-F0] IT-X20 `GET /api/bindings` — bindings by template (api.md): filters alone and
combined, `q`, `ids`, keyset paging with ties, cursors of other filters, labels in both
languages, several instances on one device, a template's feature OFF, every area OFF, errors,
a fixed number of statements per page, kiosk screens refused."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import event, text

from netmon.templates import registry
from tests.conftest import default_group_id, make_device, requires_db
from tests.test_infra_off import make_screen
from tests.test_infra_views import VIEWS_TEMPLATE

TEMPLATE = VIEWS_TEMPLATE.replace("qa_views", "qa_list").replace(
    'name: {en: "Views"}', 'name: {en: "List", he: "רשימה"}'
)
pytestmark = requires_db


@pytest.fixture
def list_template(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("NETMON_LOAD_HARNESS", "1")
    (tmp_path / "qa_list.yaml").write_text(TEMPLATE, "utf-8")
    before = registry.current()
    registry.install(registry.build(registry.BUILTIN_DIR, tmp_path))
    assert "qa_list" in registry.current().service_by_id, registry.current().errors
    try:
        yield
    finally:
        registry.install(before)


@pytest.fixture
def on(rt: Any) -> Iterator[None]:
    rt.features.values["infra_servers"] = True
    try:
        yield
    finally:
        rt.features.values.pop("infra_servers", None)
        rt.features.values.pop("infra_storage", None)


async def _x(rt: Any, sql: str, **p: Any) -> list[Any]:
    async with rt.sessionmaker() as session:
        res = await session.execute(text(sql), p)
        rows = list(res.mappings()) if res.returns_rows else []
        await session.commit()
        return rows


async def _bind(admin: httpx.AsyncClient, name: str, host: str, **kw: Any) -> dict[str, Any]:
    d = await make_device(admin, name=name, host=host, **kw)
    r = await admin.post(f"/api/devices/{d['id']}/bindings", json={"template_id": "qa_list"})
    assert r.status_code == 201, r.text
    return r.json()


async def _instances(rt: Any, binding_id: int, keys: list[str]) -> list[int]:
    """More bindings of the same template on the same device (one per instance key)."""
    cols = [
        r["column_name"]
        for r in await _x(
            rt,
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_name = 'template_bindings' AND column_name NOT IN ('id', 'instance_key')",
        )
    ]
    col_list = ", ".join(cols)
    rows = await _x(
        rt,
        f"INSERT INTO template_bindings ({col_list}, instance_key) "  # noqa: S608 - test
        f"SELECT {col_list}, k FROM template_bindings, unnest(CAST(:keys AS text[])) AS k "
        "WHERE id = :b RETURNING id",
        b=binding_id,
        keys=keys,
    )
    return [int(r["id"]) for r in rows]


async def _list(c: httpx.AsyncClient, **params: Any) -> dict[str, Any]:
    r = await c.get("/api/bindings", params=params)
    assert r.status_code == 200, r.text
    return r.json()


async def test_filters_labels_and_instances(
    rt: Any,
    admin: httpx.AsyncClient,
    viewer: httpx.AsyncClient,
    list_template: None,
    on: None,
) -> None:
    root = await default_group_id(admin)
    site = (await admin.post("/api/groups", json={"name": "Site", "parent_id": root})).json()
    sub = (await admin.post("/api/groups", json={"name": "Sub", "parent_id": site["id"]})).json()
    a = await _bind(admin, "alpha", "10.0.0.1")
    b = await _bind(admin, "Bravo", "10.0.0.2", group_id=site["id"])
    c = await _bind(admin, "charlie", "192.0.2.7", group_id=sub["id"])
    [b2] = await _instances(rt, b["id"], ["SQL_Named"])
    await _x(rt, "UPDATE template_bindings SET state = 'paused' WHERE id = :b", b=c["id"])

    body = await _list(viewer)
    assert body["total"] == 4 and body["next_cursor"] is None
    # order: device name case-insensitive, template, instance key, id
    assert [i["id"] for i in body["items"]] == [a["id"], b["id"], b2, c["id"]]
    item = body["items"][2]
    assert item == {
        "id": b2,
        "device": {"id": b["device_id"], "name": "Bravo", "host": "10.0.0.2"},
        "template_id": "qa_list",
        "template_name": {"en": "List", "he": "רשימה"},
        "template_version": 1,
        "instance_key": "SQL_Named",
        "state": "active",
        "feature_on": True,
        "version_status": item["version_status"],
        "support": None,  # [infra-S1] S1-17: no support phases in this template
        "label": "Bravo / List (SQL_Named)",
    }
    assert body["items"][1]["label"] == "Bravo / List"  # two instances: two items
    # label in the caller's language
    assert (await admin.patch("/api/auth/me", json={"language": "he"})).status_code == 200
    try:
        he = await _list(admin, ids=str(b2))
        assert he["items"][0]["label"] == "Bravo / רשימה (SQL_Named)"
    finally:
        await admin.patch("/api/auth/me", json={"language": "en"})

    async def ids(**params: Any) -> list[int]:
        return [i["id"] for i in (await _list(viewer, **params))["items"]]

    assert await ids(template="qa_list") == [a["id"], b["id"], b2, c["id"]]
    assert await ids(template="other") == []
    assert await ids(group_id=site["id"]) == [b["id"], b2, c["id"]]  # the subtree
    assert await ids(group_id=sub["id"]) == [c["id"]]
    assert await ids(device_id=b["device_id"]) == [b["id"], b2]
    assert await ids(state="paused") == [c["id"]]
    assert await ids(state="active", group_id=site["id"]) == [b["id"], b2]
    assert await ids(q="BRAV") == [b["id"], b2]  # device name, case-insensitive
    assert await ids(q="192.0.2") == [c["id"]]  # host
    assert await ids(q="sql_named") == [b2]  # instance key
    assert await ids(q="%") == []  # a wildcard is a character
    # ids: a missing id is absent (never 404)
    assert await ids(ids=f"{c['id']},999999,{a['id']}") == [a["id"], c["id"]]
    assert (await _list(viewer, ids="999999"))["total"] == 0
    # errors
    assert (await viewer.get("/api/bindings", params={"group_id": 999999})).status_code == 404
    for bad in ({"limit": 0}, {"limit": 201}, {"ids": "1,x"}, {"state": "gone"}):
        r = await viewer.get("/api/bindings", params=bad)
        assert r.status_code == 422, bad
        assert r.json()["error"]["details"][0]["loc"][:2] == ["query", next(iter(bad))]
    r = await viewer.get("/api/bindings", params={"ids": ",".join(str(i) for i in range(101))})
    assert r.status_code == 422
    # unknown query keys are ignored
    assert (await _list(viewer, nope="1"))["total"] == 4


async def test_paging_with_ties_and_foreign_cursors(
    rt: Any, admin: httpx.AsyncClient, list_template: None, on: None
) -> None:
    first = await _bind(admin, "same", "10.1.0.1")
    second = await _bind(admin, "SAME", "10.1.0.2")  # a tie in the case-insensitive name
    await _instances(rt, first["id"], ["i1", "i2", "i3"])
    await _instances(rt, second["id"], ["i1", "i2"])
    seen: list[int] = []
    cursor = None
    pages = 0
    while True:
        params: dict[str, Any] = {"limit": 3}
        if cursor:
            params["cursor"] = cursor
        body = await _list(admin, **params)
        assert body["total"] == 7
        seen += [i["id"] for i in body["items"]]
        pages += 1
        cursor = body["next_cursor"]
        if cursor is None:
            break
    assert pages == 3 and len(seen) == 7 and len(set(seen)) == 7  # nothing twice, nothing lost
    every = [i["id"] for i in (await _list(admin, limit=200))["items"]]
    assert seen == every
    # a cursor made for other filters (or garbage) -> the first page
    page1 = await _list(admin, limit=3)
    other = await _list(admin, limit=3, cursor=page1["next_cursor"], q="same")
    assert [i["id"] for i in other["items"]] == [i["id"] for i in page1["items"]]
    junk = await _list(admin, limit=3, cursor="not-a-cursor")
    assert [i["id"] for i in junk["items"]] == [i["id"] for i in page1["items"]]


async def test_feature_off_listed_and_every_area_off(
    rt: Any, admin: httpx.AsyncClient, app: Any, list_template: None, on: None
) -> None:
    b = await _bind(admin, "fx", "10.2.0.1")
    # the template's feature OFF while another area is ON: listed, feature_on false
    rt.features.values.pop("infra_servers", None)
    rt.features.values["infra_storage"] = True
    body = await _list(admin)
    assert [(i["id"], i["feature_on"]) for i in body["items"]] == [(b["id"], False)]
    # every area OFF: 409 feature_disabled
    rt.features.values.pop("infra_storage", None)
    r = await admin.get("/api/bindings")
    assert r.status_code == 409 and r.json()["error"]["code"] == "feature_disabled"
    # a kiosk screen's credential is refused as on GET /api/devices/{id}/bindings
    rt.features.values["infra_servers"] = True
    rt.features.values["noc"] = True  # kiosk screens are a NOC feature
    try:
        screen = await make_screen(admin)
    finally:
        rt.features.values.pop("noc", None)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as k:
        hdr = {"X-Netmon-Kiosk": screen["token"]}
        listed = await k.get("/api/bindings", headers=hdr)
        per_device = await k.get(f"/api/devices/{b['device_id']}/bindings", headers=hdr)
    assert listed.status_code == per_device.status_code and listed.status_code in (401, 403)


async def test_fixed_statements_per_page(
    rt: Any, admin: httpx.AsyncClient, list_template: None, on: None
) -> None:
    b = await _bind(admin, "many", "10.3.0.1")
    stmts: list[str] = []
    background = ("netmon-rollup", "netmon-infra-load")

    def count(conn: Any, cursor: Any, statement: str, *a: Any) -> None:
        task = asyncio.current_task()
        if task is None or task.get_name() not in background:
            stmts.append(statement)

    async def measured(**params: Any) -> int:
        stmts.clear()
        eng = rt.engine.sync_engine
        event.listen(eng, "before_cursor_execute", count)
        try:
            body = await _list(admin, **params)
        finally:
            event.remove(eng, "before_cursor_execute", count)
        assert body["items"]
        return len([s for s in stmts if "template_bindings" in s])

    await _instances(rt, b["id"], [f"k{i:04d}" for i in range(9)])
    small = await measured(limit=200)
    small_group = await measured(limit=200, group_id=await default_group_id(admin))
    await _instances(rt, b["id"], [f"m{i:04d}" for i in range(990)])
    big = await measured(limit=200)
    big_group = await measured(limit=200, group_id=await default_group_id(admin))
    assert small == big == 2  # the page and the count
    assert small_group == big_group == 2
    assert (await _list(admin, limit=1))["total"] == 1000
