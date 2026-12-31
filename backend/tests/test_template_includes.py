"""[1.11 H7] Nested templates (`include:`): the loader's refusals (cycle, duplicate item, missing
template, depth over the setting; en and he), the apply of a parent (one child link per included
template, `parent_link_id`), keep-in-sync through the tree (a child's new row; a child template
that changed), an include removed (paused and kept, never deleted; back = resumed), the unlink of
a parent with its preview (the child links go with it), the import preview's refusal, and the
schema-2 bind of a parent (child bindings). The SNMP parts run against snmpsim."""

from __future__ import annotations

import copy
import shutil
import sys
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from sqlalchemy import select, text

from netmon.models import Sensor
from netmon.services import template_sync as ts
from netmon.templates import includes, registry
from netmon.templates.library import validate_template
from tests.conftest import make_device, requires_db
from tests.test_template_sync import COL, LBL, Box

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "sim" / "httpapp"))
from harness import Appliance, start_appliance  # noqa: E402

PAR, PSU, PING = "qa_inc_parent", "qa_inc_psu", "qa_inc_ping"
MATCH = [{"requires_snmp": True, "sys_object_id_prefixes": ["1.3.6.1.4.1.99999.7"]}]


def _t(tid: str, entries: list[dict[str, Any]], include: list[str] | None = None) -> dict:
    d: dict[str, Any] = {"schema": 1, "id": tid, "name": {"en": tid, "he": f"{tid} he"},
                         "priority": 1, "match": MATCH, "entries": entries}  # fmt: skip
    if include is not None:
        d["include"] = include
    return d


SYS = {"kind": "sensor", "type": "snmp_system", "name": {"en": "System", "he": "מערכת"}}
PINGE = {"kind": "sensor", "type": "ping", "name": {"en": "Ping", "he": "פינג"}}
TCP = {"kind": "sensor", "type": "tcp_port", "name": {"en": "SSH"}, "config": {"port": 22}}
TABLE = {"kind": "snmp_table", "walk_oid": COL, "label_oid": LBL, "name": {"en": "{label}"},
         "config": {"value_type": "gauge"}, "max": 16, "confidence": "low"}  # fmt: skip


def _write(root: Path, data: dict[str, Any]) -> None:
    (root / f"{data['id']}.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")


def _build(root: Path, depth: int = includes.DEFAULT_MAX_DEPTH) -> registry.Registry:
    return registry.build(registry.BUILTIN_DIR, root, include_max_depth=depth)


def _err(reg: registry.Registry, tid: str) -> dict[str, Any]:
    got = [e for e in reg.errors if e["template_id"] == tid]
    assert got, reg.errors
    return got[0]


# ------------------------------------------------------------------ loader (pure)
def test_parent_with_two_children_loads(tmp_path: Path) -> None:
    _write(tmp_path, _t(PSU, [TABLE]))
    _write(tmp_path, _t(PING, [PINGE]))
    _write(tmp_path, _t(PAR, [SYS], [PSU, PING]))
    reg = _build(tmp_path)
    assert reg.errors == []
    assert reg.by_id[PAR]["include"] == [PSU, PING]
    assert "include" not in reg.by_id[PSU]  # a file without it: exactly as before
    assert includes.view(reg.by_id[PAR], reg.by_id) == [
        {"id": PSU, "name": {"en": PSU, "he": f"{PSU} he"}, "parent": PAR, "depth": 1,
         "schema": 1},
        {"id": PING, "name": {"en": PING, "he": f"{PING} he"}, "parent": PAR, "depth": 1,
         "schema": 1},
    ]  # fmt: skip
    # a parent may have no entries of its own
    _write(tmp_path, _t("qa_inc_only", [], [PING]))
    assert "qa_inc_only" in _build(tmp_path).by_id


def test_cycle_refused(tmp_path: Path) -> None:
    _write(tmp_path, _t("qa_inc_a", [PINGE], ["qa_inc_b"]))
    _write(tmp_path, _t("qa_inc_b", [SYS], ["qa_inc_a"]))
    _write(tmp_path, _t("qa_inc_self", [TCP], ["qa_inc_self"]))
    reg = _build(tmp_path)
    for tid in ("qa_inc_a", "qa_inc_b", "qa_inc_self"):
        assert tid not in reg.by_id
    e = _err(reg, "qa_inc_a")
    assert e["path"] == "include[0]" and e["file"] == "qa_inc_a.yaml"
    assert e["message"] == "include cycle: qa_inc_a -> qa_inc_b -> qa_inc_a"
    assert e["message_l10n"]["he"] == "הכללה מעגלית: qa_inc_a -> qa_inc_b -> qa_inc_a"
    assert _err(reg, "qa_inc_self")["message"] == "include cycle: qa_inc_self -> qa_inc_self"


def test_duplicate_refused_names_template_and_item(tmp_path: Path) -> None:
    _write(tmp_path, _t(PSU, [TABLE, PINGE]))
    _write(tmp_path, _t(PING, [PINGE]))
    _write(tmp_path, _t(PAR, [SYS], [PSU, PING]))
    reg = _build(tmp_path)
    assert PAR not in reg.by_id and PSU in reg.by_id and PING in reg.by_id
    e = _err(reg, PAR)
    assert e["path"] == "include[1]"
    assert e["message"] == f'duplicate item Ping (ping): in "{PSU}" and in "{PING}"'
    assert e["message_l10n"]["he"] == f'פריט כפול Ping (ping): ב-"{PSU}" וב-"{PING}"'
    # the parent's own item against a child's
    _write(tmp_path, _t(PAR, [PINGE], [PING]))
    assert _err(_build(tmp_path), PAR)["message"] == (
        f'duplicate item Ping (ping): in "{PAR}" and in "{PING}"'
    )
    # one template included twice in the tree (a diamond)
    _write(tmp_path, _t(PSU, [TABLE], [PING]))
    _write(tmp_path, _t(PAR, [SYS], [PSU, PING]))
    assert _err(_build(tmp_path), PAR)["message"] == (
        f'duplicate: template "{PING}" is included twice (by "{PSU}" and by "{PAR}")'
    )


def test_missing_and_other_schema_refused(tmp_path: Path) -> None:
    _write(tmp_path, _t(PAR, [SYS], ["qa_inc_nope"]))
    reg = _build(tmp_path)
    e = _err(reg, PAR)
    assert e["message"] == f'included template "qa_inc_nope" (in "{PAR}") not found or not loaded'
    assert e["message_l10n"]["he"].startswith('התבנית המוכללת "qa_inc_nope"')
    _write(tmp_path, _t(PAR, [SYS], ["windows_server"]))  # a shipped service template
    assert "not a device template" in _err(_build(tmp_path), PAR)["message"]
    # a child that does not load itself: the parent is refused, the error says why
    (tmp_path / f"{PING}.yaml").write_text("schema: 1\nid: qa_inc_ping\n", encoding="utf-8")
    _write(tmp_path, _t(PAR, [SYS], [PING]))
    assert "not found or not loaded" in _err(_build(tmp_path), PAR)["message"]


def test_depth_is_a_setting(tmp_path: Path) -> None:
    ids = [f"qa_inc_l{i}" for i in range(5)]
    for i, tid in enumerate(ids):
        nxt = [ids[i + 1]] if i + 1 < len(ids) else None
        _write(tmp_path, _t(tid, [{**TCP, "config": {"port": 1000 + i}}], nxt))
    reg = _build(tmp_path, depth=3)  # l0 -> l1 -> l2 -> l3 -> l4: depth 4
    assert ids[0] not in reg.by_id and ids[1] in reg.by_id
    e = _err(reg, ids[0])
    assert e["message"] == (
        'include depth 4 ("qa_inc_l0 -> qa_inc_l1 -> qa_inc_l2 -> qa_inc_l3 -> qa_inc_l4") is '
        "over the limit 3 (setting template_include_max_depth)"
    )
    assert "ההגדרה template_include_max_depth" in e["message_l10n"]["he"]
    assert all(t in _build(tmp_path, depth=4).by_id for t in ids)  # no fixed ceiling


def test_refused_user_override_keeps_the_builtin(tmp_path: Path) -> None:
    data = yaml.safe_load((registry.BUILTIN_DIR / "generic" / "generic_ping.yaml").read_text())
    data["include"] = ["qa_inc_nope"]
    _write(tmp_path, data)
    reg = _build(tmp_path)
    assert reg.by_id["generic_ping"]["source"] == "builtin"
    assert _err(reg, "generic_ping")["source"] == "user"


def test_schema2_param_check(tmp_path: Path) -> None:
    child = yaml.safe_load(EXTRA)
    child["params"][1]["required"] = True
    child["params"][1].pop("default", None)
    (tmp_path / "qa_extra.yaml").write_text(yaml.safe_dump(child), encoding="utf-8")
    (tmp_path / "qa_par2.yaml").write_text(PARENT2, encoding="utf-8")
    reg = _build(tmp_path)
    assert "qa_par2" not in reg.service_by_id
    assert _err(reg, "qa_par2")["message"] == (
        'included template "qa_extra" needs parameter inst, which "qa_par2" does not declare'
    )


# ------------------------------------------------------------------ apply / sync / unlink
@pytest.fixture
def tree() -> Iterator[dict[str, dict[str, Any]]]:
    reg = registry.current()
    saved = {k: reg.by_id.get(k) for k in (PAR, PSU, PING)}
    ts_ = {
        PSU: validate_template(_t(PSU, [TABLE]), PSU),
        PING: validate_template(_t(PING, [PINGE]), PING),
        PAR: validate_template(_t(PAR, [SYS], [PSU, PING]), PAR),
    }
    reg.by_id.update(ts_)
    try:
        yield ts_
    finally:
        for k, v in saved.items():
            if v is None:
                reg.by_id.pop(k, None)
            else:
                reg.by_id[k] = v


@pytest.fixture
def box() -> Iterator[Box]:
    b = Box("127.0.7.151")
    yield b
    b.stop()


async def _links(rt: Any, device_id: int) -> dict[str, Any]:
    async with rt.sessionmaker() as s:
        rows = await s.execute(
            text(
                "SELECT id, template_id, parent_link_id, state FROM template_bindings "
                "WHERE device_id = :d AND schema = 1 ORDER BY id"
            ),
            {"d": device_id},
        )
        return {r.template_id: r for r in rows}


async def _sensors(rt: Any, device_id: int) -> dict[str, Sensor]:
    async with rt.sessionmaker() as s:
        rows = (await s.execute(select(Sensor).where(Sensor.device_id == device_id))).scalars()
        return {x.name: x for x in rows}


async def _apply(admin: httpx.AsyncClient, device_id: int) -> dict[str, Any]:
    r = await admin.post(f"/api/devices/{device_id}/template-links", json={"template_id": PAR})
    assert r.status_code == 201, r.text
    return r.json()


async def _box_device(admin: httpx.AsyncClient, box: Box, name: str) -> dict[str, Any]:
    creds = {"port": box.port, "timeout_s": 1, "retries": 0}
    return await make_device(admin, name=name, host=box.ip, snmp_credentials=creds)


@requires_db
async def test_apply_parent_creates_child_links(
    rt: Any, admin: httpx.AsyncClient, tree: Any, box: Box
) -> None:
    await box.serve([1, 2])
    dev = await _box_device(admin, box, "inc-box")
    out = await _apply(admin, dev["id"])
    res = out["result"]
    links = await _links(rt, dev["id"])
    root = links[PAR]
    assert out["link_id"] == root.id and root.parent_link_id is None
    assert links[PSU].parent_link_id == root.id and links[PING].parent_link_id == root.id
    got = [(i["template_id"], i["parent_template_id"], i["linked"], i["created"])
           for i in res["includes"]]  # fmt: skip
    assert got == [(PSU, PAR, "child", 2), (PING, PAR, "child", 1)]
    assert {(c["name"], c["template_id"]) for c in res["created"]} == {
        ("System", PAR),
        ("PSU 1", PSU),
        ("PSU 2", PSU),
        ("Ping", PING),
    }
    s = await _sensors(rt, dev["id"])
    assert s["PSU 1"].link_id == links[PSU].id and s["PSU 1"].origin == f"template:{PSU}"
    assert s["Ping"].link_id == links[PING].id and s["System"].link_id == root.id
    # idempotent: a second apply creates nothing and keeps the links
    again = (await _apply(admin, dev["id"]))["result"]
    assert again["created"] == [] and await _links(rt, dev["id"]) == links
    # the template view and the templates tab
    t = (await admin.get(f"/api/device-templates/{PAR}")).json()
    assert t["include"] == [PSU, PING] and [x["id"] for x in t["includes"]] == [PSU, PING]
    assert "includes" not in (await admin.get(f"/api/device-templates/{PSU}")).json()
    tab = (await admin.get(f"/api/devices/{dev['id']}/template-links")).json()["items"]
    by = {x["template_id"]: x for x in tab}
    assert by[PSU]["parent_link_id"] == root.id and by[PSU]["included"] is True
    assert by[PAR]["included"] is None and by[PAR]["parent_link_id"] is None


@requires_db
async def test_sync_through_the_tree_and_a_child_changed(
    rt: Any, admin: httpx.AsyncClient, tree: Any, box: Box
) -> None:
    await box.serve([1, 2])
    dev = await _box_device(admin, box, "inc-sync")
    await _apply(admin, dev["id"])
    url = f"/api/devices/{dev['id']}/template-sync"
    items = {i["template_id"]: i for i in (await admin.get(url)).json()["items"]}
    assert items[PAR]["syncable"] and items[PAR]["includes"] == [PSU]
    assert items[PSU]["included_by"] == PAR and items[PSU]["included"] is True
    # a third power supply: the parent's preview shows it under its child
    await box.serve([1, 2, 3])
    pv = (await admin.post(f"{url}/{PAR}/preview")).json()
    assert [(i["template_id"], [n["name"] for n in i["new"]]) for i in pv["includes"]] == [
        (PSU, ["PSU 3"])
    ]
    assert pv["include_changes"] == {"removed": [], "back": [], "new": [], "moved": []}
    # turning the parent's sync on turns its child's on and runs both first syncs
    r = await admin.put(f"{url}/{PAR}", json={"enabled": True})
    assert r.status_code == 200, r.text
    got = r.json()["result"]
    assert [(i["template_id"], [a["name"] for a in i["added"]]) for i in got["includes"]] == [
        (PSU, ["PSU 3"])
    ]
    items = {i["template_id"]: i for i in (await admin.get(url)).json()["items"]}
    assert items[PAR]["enabled"] and items[PSU]["enabled"]
    s = await _sensors(rt, dev["id"])
    links = await _links(rt, dev["id"])
    assert s["PSU 3"].link_id == links[PSU].id and s["PSU 3"].state[ts.NEW_FLAG]
    # the row follow and gone = paused work per child exactly as for a single template
    await box.serve([1, 3])
    out = await ts.run(rt, dev["id"], PSU)
    assert [m["sensor_id"] for m in out["missing"]] == [s["PSU 2"].id]
    # the child template changed (a new sensor): the next apply of the parent adds it to the
    # child's link; the parent's own sync runs (its own row, no table of its own)
    reg = registry.current()
    reg.by_id[PING] = validate_template(_t(PING, [PINGE, TCP]), PING)
    res = (await _apply(admin, dev["id"]))["result"]
    assert [(c["name"], c["template_id"]) for c in res["created"]] == [("SSH", PING)]
    s = await _sensors(rt, dev["id"])
    assert s["SSH"].link_id == links[PING].id
    par = await ts.run(rt, dev["id"], PAR)
    assert par["include_changes"]["removed"] == [] and par["added"] == []


@requires_db
async def test_include_removed_is_paused_and_kept(
    rt: Any, admin: httpx.AsyncClient, tree: Any, box: Box
) -> None:
    await box.serve([1, 2])
    dev = await _box_device(admin, box, "inc-removed")
    await _apply(admin, dev["id"])
    url = f"/api/devices/{dev['id']}/template-sync"
    assert (await admin.put(f"{url}/{PAR}", json={"enabled": True})).status_code == 200
    before = await _sensors(rt, dev["id"])
    links = await _links(rt, dev["id"])
    # the parent no longer includes the power supplies
    reg = registry.current()
    reg.by_id[PAR] = validate_template(_t(PAR, [SYS], [PING]), PAR)
    pv = (await admin.post(f"{url}/{PAR}/preview")).json()
    assert [(x["template_id"], sorted(x["sensors"])) for x in pv["include_changes"]["removed"]] == [
        (PSU, sorted([before["PSU 1"].id, before["PSU 2"].id]))
    ]
    assert (await _links(rt, dev["id"]))[PSU].state == "active"  # the preview wrote nothing
    out = await ts.run(rt, dev["id"], PAR)
    assert [x["template_id"] for x in out["include_changes"]["removed"]] == [PSU]
    s = await _sensors(rt, dev["id"])
    for name in ("PSU 1", "PSU 2"):  # paused and kept, still in their child link
        assert s[name].enabled is False and s[name].status == "paused"
        assert s[name].link_id == links[PSU].id
    assert s["Ping"].enabled and s["System"].enabled
    now = await _links(rt, dev["id"])
    assert now[PSU].state == "paused" and now[PSU].parent_link_id == links[PAR].id
    async with rt.sessionmaker() as ss:
        ev = (
            await ss.execute(
                text("SELECT message FROM events WHERE device_id = :d AND kind = 'system'"),
                {"d": dev["id"]},
            )
        ).scalars().all()  # fmt: skip
    assert any(f"{PSU} is no longer included: 2 sensors paused and kept" in m for m in ev), ev
    # the child's own sync does nothing while it is not included (no silent start)
    await box.serve([1, 2, 3])
    got = await ts.run(rt, dev["id"], PSU)
    assert got["error"] == ts.NOT_INCLUDED and got["added"] == []
    assert "PSU 3" not in await _sensors(rt, dev["id"])
    tab = (await admin.get(f"/api/devices/{dev['id']}/template-links")).json()["items"]
    assert next(x for x in tab if x["template_id"] == PSU)["included"] is False
    # nothing claims it syncs: its rule and its sync row say paused (not included), its rule
    # is not scheduled, and run / turning it ON are refused
    rules = (await admin.get(f"/api/devices/{dev['id']}/discovery-rules")).json()["rules"]
    rule = next(r for r in rules if r["template_id"] == PSU and r["kind"] == "snmp_table")
    assert rule["link_paused"] is True and rule["paused_reason"] == "not_included"
    assert all("link_paused" not in r for r in rules if r["template_id"] != PSU)
    r = await admin.post(f"/api/discovery-rules/{rule['rule_id']}/run")
    assert r.status_code == 409 and r.json()["error"]["code"] == "link_paused", r.text
    async with rt.sessionmaker() as ss:
        due = await ts.due(ss, datetime.now(UTC) + timedelta(days=1), 60)
    assert (dev["id"], PSU) not in due and (dev["id"], PAR) in due
    items = (await admin.get(url)).json()["items"]
    row = next(x for x in items if x["template_id"] == PSU)
    assert row["paused"] is True and row["included"] is False
    assert all("paused" not in x for x in items if x["template_id"] != PSU)
    # included again: resumed (only what this pause paused)
    reg.by_id[PAR] = validate_template(_t(PAR, [SYS], [PSU, PING]), PAR)
    back = await ts.run(rt, dev["id"], PAR)
    assert [x["template_id"] for x in back["include_changes"]["back"]] == [PSU]
    s = await _sensors(rt, dev["id"])
    assert s["PSU 1"].enabled and s["PSU 2"].enabled
    assert (await _links(rt, dev["id"]))[PSU].state == "active"


@requires_db
async def test_unlink_parent_with_preview(
    rt: Any, admin: httpx.AsyncClient, tree: Any, box: Box
) -> None:
    await box.serve([1])
    dev = await _box_device(admin, box, "inc-unlink")
    out = await _apply(admin, dev["id"])
    links = await _links(rt, dev["id"])
    r = await admin.put(f"/api/devices/{dev['id']}/template-sync/{PAR}", json={"enabled": True})
    assert r.status_code == 200, r.text
    pv = (
        await admin.get(f"/api/template-links/{out['link_id']}/unlink", params={"choice": "keep"})
    ).json()
    assert [(c["template_id"], [x["name"] for x in c["sensors"]]) for c in pv["child_links"]] == [
        (PSU, ["PSU 1"]), (PING, ["Ping"])
    ]  # fmt: skip
    assert pv["counts"]["standalone"] == 3
    # a stale token (the child changed) is refused
    s = await _sensors(rt, dev["id"])
    r = await admin.patch(f"/api/sensors/{s['Ping'].id}", json={"enabled": False})
    assert r.status_code == 200, r.text
    url = f"/api/template-links/{out['link_id']}/unlink"
    r = await admin.post(url, json={"choice": "keep", "token": pv["token"]})
    assert r.status_code == 409 and r.json()["error"]["code"] == "preview_changed"
    pv = (
        await admin.get(f"/api/template-links/{out['link_id']}/unlink", params={"choice": "keep"})
    ).json()
    url = f"/api/template-links/{out['link_id']}/unlink"
    r = await admin.post(url, json={"choice": "keep", "token": pv["token"]})
    assert r.status_code == 200, r.text
    assert await _links(rt, dev["id"]) == {}
    s = await _sensors(rt, dev["id"])
    assert {n: (x.link_id, x.origin) for n, x in s.items()} == {
        "System": (None, "manual"), "PSU 1": (None, "manual"), "Ping": (None, "manual")
    }  # fmt: skip
    assert links  # (the links existed before)
    # the sync rows the unlink kept (enabled false, their ignored rows held for a new link) are
    # not listed: no link, no sensor from the template any more
    sync = (await admin.get(f"/api/devices/{dev['id']}/template-sync")).json()["items"]
    assert sync == []
    async with rt.sessionmaker() as ss:
        kept = (
            await ss.execute(
                text("SELECT template_id, enabled FROM device_template_sync WHERE device_id = :d"),
                {"d": dev["id"]},
            )
        ).all()
    assert sorted(kept) == [(PAR, False), (PSU, False)]


@requires_db
async def test_import_preview_refuses_a_cycle(rt: Any, admin: httpx.AsyncClient, tree: Any) -> None:
    body = yaml.safe_dump(_t(PSU, [TABLE], [PAR]))  # PAR includes PSU: a cycle
    r = await admin.post(
        "/api/device-templates/import",
        json={"file_name": f"{PSU}.yaml", "content": body, "dry_run": True},
    )
    assert r.status_code == 200, r.text
    got = r.json()
    assert got["ok"] is False
    assert got["errors"][0]["message"] == f"include cycle: {PSU} -> {PAR} -> {PSU}"
    assert got["errors"][0]["message_l10n"]["he"] == f"הכללה מעגלית: {PSU} -> {PAR} -> {PSU}"


@requires_db
async def test_include_depth_setting(rt: Any, admin: httpx.AsyncClient) -> None:
    r = await admin.put("/api/settings", json={"template_include_max_depth": 0})
    assert r.status_code == 422, r.text
    r = await admin.put("/api/settings", json={"template_include_max_depth": 5})
    assert r.status_code == 200, r.text
    assert await registry.include_max_depth(rt) == 5
    await admin.put("/api/settings", json={"template_include_max_depth": 3})


# ------------------------------------------------------------------ schema 2
EXTRA = """
schema: 2
id: qa_extra
version: 1
name: {en: "QA extra", he: "בדיקה נוספת"}
priority: 0
match: []
requires: {source: http, feature: infra_applications}
params:
  - {key: port, type: integer, default: 8080, label: {en: Port}}
  - {key: inst, type: string, default: "", label: {en: Instance}}
queries:
  - id: about
    kind: http_get
    interval_s: 60
    scheme: http
    port: {param: port}
    path: /api/about
    extract: [{field: version, json_pointer: /version}]
sensors:
  - id: about
    name: {en: "About"}
    query: about
    channels: [{key: version, from: version}]
"""
PARENT2 = """
schema: 2
id: qa_par2
version: 1
name: {en: "QA parent", he: "הורה QA"}
priority: 0
match: []
requires: {source: http, feature: infra_applications}
params:
  - {key: port, type: integer, default: 8080, label: {en: Port}}
include: [qa_extra]
queries:
  - id: health
    kind: http_get
    interval_s: 60
    scheme: http
    port: {param: port}
    path: /api/about
    extract: [{field: v, json_pointer: /version}]
sensors:
  - id: health
    name: {en: "Health"}
    query: health
    channels: [{key: v, from: v}]
"""


@pytest.fixture(scope="module")
def appliance() -> Iterator[Appliance]:
    app = start_appliance(version="2.4.1")
    try:
        yield app
    finally:
        app.stop()


@pytest.fixture
def services(tmp_path: Path) -> Iterator[None]:
    (tmp_path / "qa_extra.yaml").write_text(EXTRA, encoding="utf-8")
    (tmp_path / "qa_par2.yaml").write_text(PARENT2, encoding="utf-8")
    before = registry.current()
    registry.install(registry.build(registry.BUILTIN_DIR, tmp_path))
    assert "qa_par2" in registry.current().service_by_id, registry.current().errors
    try:
        yield
    finally:
        registry.install(before)


@requires_db
async def test_schema2_bind_parent_and_unlink(
    rt: Any, admin: httpx.AsyncClient, appliance: Appliance, services: None
) -> None:
    appliance.reset()
    dev = await make_device(admin, name="inc-svc", host="127.0.0.1", infra_kind="service")
    body = {"template_id": "qa_par2", "params": {"port": appliance.port}}
    r = await admin.post(f"/api/devices/{dev['id']}/bindings", json={**body, "dry_run": True})
    assert r.status_code == 200, r.text
    inc = r.json()["includes"]
    assert [(i["template_id"], i["linked"]) for i in inc] == [("qa_extra", "child")]
    assert "preview" in inc[0]
    r = await admin.post(f"/api/devices/{dev['id']}/bindings", json={**body, "dry_run": False})
    assert r.status_code == 201, r.text
    got = r.json()
    child_id = got["includes"][0]["binding_id"]
    async with rt.sessionmaker() as s:
        rows = {
            x.template_id: x
            for x in await s.execute(
                text("SELECT id, template_id, parent_link_id, params FROM template_bindings "
                     "WHERE device_id = :d"), {"d": dev["id"]})
        }  # fmt: skip
    assert rows["qa_extra"].parent_link_id == got["id"] and rows["qa_extra"].id == child_id
    assert rows["qa_extra"].params == {"port": appliance.port, "inst": ""}
    # the plain unbind of a parent is refused (no preview there); the unlink shows its child
    r = await admin.delete(f"/api/bindings/{got['id']}", params={"sensors": "keep"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "has_child_links"
    pv = (await admin.get(f"/api/template-links/{got['id']}/unlink",
                          params={"choice": "remove"})).json()  # fmt: skip
    assert [c["template_id"] for c in pv["child_links"]] == ["qa_extra"]
    assert [x["name"] for x in pv["child_links"][0]["sensors"]] == ["About"]
    r = await admin.post(f"/api/template-links/{got['id']}/unlink",
                         json={"choice": "remove", "token": pv["token"]})  # fmt: skip
    assert r.status_code == 200, r.text
    async with rt.sessionmaker() as s:
        left = (
            await s.execute(
                text("SELECT count(*) FROM template_bindings WHERE device_id = :d"),
                {"d": dev["id"]},
            )
        ).scalar()
    assert left == 0


def test_flat_view(tmp_path: Path) -> None:
    _write(tmp_path, _t(PSU, [TABLE]))
    _write(tmp_path, _t(PING, [PINGE]))
    par = _t(PAR, [SYS], [PSU, PING])
    par["replaces"] = ["snmp_cpu"]
    _write(tmp_path, par)
    reg = _build(tmp_path)
    f = includes.flat(copy.deepcopy(reg.by_id[PAR]), reg.by_id)
    assert [e["from_template"] for e in f["entries"]] == [PAR, PSU, PING]
    assert f["tree_ids"] == [PAR, PSU, PING] and f["replaces"] == ["snmp_cpu"]
    assert includes.flat(reg.by_id[PSU], reg.by_id) is reg.by_id[PSU]
    shutil.rmtree(tmp_path)


def test_operation_items_of_a_parent_apply() -> None:
    """The `template.apply` operation stores an `included` item per child link and the template
    of each created item; a plain apply's items are unchanged."""
    from netmon.operations.kinds.template_apply import add_results
    from netmon.operations.registry import KINDS

    class H:
        def __init__(self) -> None:
            self.items: list[dict[str, Any]] = []

        def add_result(self, **kw: Any) -> None:
            self.items.append(kw)

    h = H()
    add_results(h, {"created": [{"sensor_id": 1, "name": "PSU 1", "type": "snmp_custom",
                                 "template_id": PSU}],
                    "includes": [{"template_id": PSU, "parent_template_id": PAR, "link_id": 9,
                                  "linked": "child", "created": 1, "skipped": 0}]})  # fmt: skip
    assert h.items[0]["detail"] == {"type": "snmp_custom", "template_id": PSU}
    assert h.items[1] == {"outcome": "included", "name": PSU, "item_type": "template_link",
                          "item_id": 9, "detail": {"parent_template_id": PAR, "linked": "child",
                                                   "created": 1}}  # fmt: skip
    plain = H()
    add_results(plain, {"created": [{"sensor_id": 1, "name": "Ping", "type": "ping"}]})
    assert plain.items == [{"outcome": "created", "name": "Ping", "item_type": "sensor",
                            "item_id": 1, "detail": {"type": "ping"}}]  # fmt: skip
    kind = KINDS["template.apply"]
    assert "included" in kind.result_outcomes and "template_id" in kind.result_detail_keys


@requires_db
async def test_schema2_upgrade_include_changes(
    rt: Any, admin: httpx.AsyncClient, appliance: Appliance, tmp_path: Path
) -> None:
    """An upgrade that drops one include and adds another: the preview says so (never
    `only_adds`), the dropped child binding is paused and kept, the added one is bound."""
    (tmp_path / "qa_extra.yaml").write_text(EXTRA, encoding="utf-8")
    (tmp_path / "qa_extra2.yaml").write_text(
        EXTRA.replace("id: qa_extra", "id: qa_extra2")
        .replace("id: about", "id: about2")
        .replace("query: about", "query: about2"),
        encoding="utf-8",
    )
    (tmp_path / "qa_par2.yaml").write_text(PARENT2, encoding="utf-8")
    before = registry.current()
    registry.install(registry.build(registry.BUILTIN_DIR, tmp_path))
    assert "qa_extra2" in registry.current().service_by_id, registry.current().errors
    try:
        appliance.reset()
        await admin.put("/api/settings", json={"feature_audit_enabled": True})
        dev = await make_device(admin, name="inc-up", host="127.0.0.1", infra_kind="service")
        body = {"template_id": "qa_par2", "params": {"port": appliance.port}, "dry_run": False}
        r = await admin.post(f"/api/devices/{dev['id']}/bindings", json=body)
        assert r.status_code == 201, r.text
        parent = r.json()
        old_child = parent["includes"][0]["binding_id"]
        v2 = PARENT2.replace("version: 1", "version: 2").replace(
            "include: [qa_extra]", "include: [qa_extra2]"
        )
        (tmp_path / "qa_par2.yaml").write_text(v2, encoding="utf-8")
        registry.install(registry.build(registry.BUILTIN_DIR, tmp_path))
        p = (await admin.get(f"/api/bindings/{parent['id']}/upgrade")).json()
        assert p["includes_added"] == ["qa_extra2"] and p["includes_removed"] == ["qa_extra"]
        assert p["only_adds"] is False
        r = await admin.post(
            f"/api/bindings/{parent['id']}/upgrade",
            json={"to_version": 2, "digest": p["digest"], "take_new_defaults": False},
        )
        assert r.status_code == 200, r.text
        async with rt.sessionmaker() as s:
            rows = {
                x.template_id: x
                for x in await s.execute(
                    text("SELECT id, template_id, parent_link_id, state FROM template_bindings "
                         "WHERE device_id = :d"), {"d": dev["id"]})
            }  # fmt: skip
        assert rows["qa_extra"].id == old_child and rows["qa_extra"].state == "paused"
        assert rows["qa_extra"].parent_link_id == parent["id"]  # kept, never deleted
        assert rows["qa_extra2"].parent_link_id == parent["id"]
        assert rows["qa_extra2"].state != "paused"
        audit = await _audit(rt)
        assert audit["includes_added"] == [None, ["qa_extra2"]]
        assert audit["includes_paused"] == [None, ["qa_extra"]]
    finally:
        registry.install(before)


async def _audit(rt: Any) -> dict[str, Any]:
    async with rt.sessionmaker() as s:
        row = (
            await s.execute(
                text("SELECT changes FROM audit_log WHERE action = 'binding.upgrade' "
                     "ORDER BY id DESC LIMIT 1")
            )
        ).scalar_one()  # fmt: skip
    return row


def test_rule_of_a_paused_link_says_so() -> None:
    """A rule of a paused link (any origin: an include dropped, or a user pause of a schema-2
    binding) says it is paused and why; an active link's rule answer is unchanged. The scheduled
    interface rules skip paused links too."""
    from types import SimpleNamespace

    from netmon.api.discovery_rules import _paused
    from netmon.links.discovery import runner

    assert _paused(SimpleNamespace(state="active", parent_link_id=3)) == {}
    assert _paused(SimpleNamespace(state="paused", parent_link_id=3)) == {
        "link_paused": True, "paused_reason": "not_included"
    }  # fmt: skip
    assert _paused(SimpleNamespace(state="paused", parent_link_id=None)) == {
        "link_paused": True, "paused_reason": "paused"
    }  # fmt: skip
    assert "b.state <> 'paused'" in runner.DUE_SQL and "b.state <> 'paused'" in ts.DUE_SQL
