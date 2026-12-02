"""[infra-F0] F0-07a bindings: snapshot resolve, dry-run preview against the HTTP appliance
simulator (tests/sim/httpapp), bind, params / state, unbind with the three choices, feature
gating (api.md § [infra-F0] Endpoints, bindings rows; data-model § `template_bindings`)."""

from __future__ import annotations

import shutil
import sys
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import asyncpg
import httpx
import pytest

from netmon.infra.bindings import preview as pv
from netmon.infra.bindings import resolve, version
from netmon.poller.scheduler import UNSCHEDULED_TYPES
from netmon.poller.sensor_types import BINDING_ONLY_SOURCES
from netmon.templates import registry
from tests.conftest import _plain, make_device, make_sensor, requires_db

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "sim" / "httpapp"))
from harness import Appliance, fixture_template, start_appliance  # noqa: E402

AREAS = [
    "infra_servers",
    "infra_virtualization",
    "infra_storage",
    "infra_hardware",
    "infra_applications",
]
TID = "qa_appliance"

# a second template: one query answers 404 (not_present), no version probe, instance_param
EXTRA = """
schema: 2
id: qa_extra
version: 1
name: {en: "QA extra", he: "בדיקה נוספת"}
priority: 0
match: []
requires: {source: http, feature: infra_applications}
instance_param: inst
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
  - id: gone
    kind: http_get
    interval_s: 60
    scheme: http
    port: {param: port}
    path: "/api/v9/{param: inst}"
    extract: [{field: x, json_pointer: /x}]
sensors:
  - id: about
    name: {en: "About"}
    query: about
    channels: [{key: version, from: version}]
"""


# ---------------------------------------------------------------- pure parts
def test_version_parse_and_status() -> None:
    assert version.parse_detected("2.4.1", "dotted") == ((2, 4, 1, 0), "2.4.1")
    assert version.parse_detected("16.0.4135.4 RTM", "dotted")[0] == (16, 0, 4135, 4)
    assert version.parse_detected("1.2.3-beta+7", "semver")[0] == (1, 2, 3, 0)
    assert version.parse_detected("build 7.1", {"regex": r"build (\d+\.\d+)"})[0] == (7, 1, 0, 0)
    assert version.parse_detected("n/a", "dotted") == (None, "n/a")
    assert version.parse_detected(None, "dotted") == (None, None)
    meta = {"supported_versions": [">=2.0,<3.0"], "best_effort_below": "2.0"}
    st = version.version_status
    assert st(meta, (2, 4, 1, 0)) == "supported"
    assert st(meta, (1, 9, 2, 0)) == "best_effort"
    assert st(meta, (3, 0, 1, 0)) == "newer"
    assert st(meta, None) == "unknown"
    assert st({"supported_versions": [">=1.0,<2.0", ">=3.0,<4.0"]}, (2, 5, 0, 0)) == "best_effort"
    assert st({"supported_versions": []}, (2, 0, 0, 0)) == "unknown"


def test_variant_choice() -> None:
    vs = [{"when": {"version": ">=3.0"}}, {"when": {"version": ">=2.0,<3.0"}}]
    cv = version.choose_variant
    assert cv(vs, (3, 0, 1, 0), None, "newer") == 0
    assert cv(vs, (2, 4, 0, 0), None, "supported") == 1
    assert cv(vs, (1, 9, 0, 0), None, "best_effort") is None  # not supported on 1.9
    assert cv(vs, None, None, "unknown") == 0  # newest generation tried
    bounded = [{"when": {"version": ">=1.0,<2.0"}}, {"when": {"version": ">=2.0,<3.0"}}]
    assert cv(bounded, (4, 0, 0, 0), None, "newer") == 1  # newest lower bound that matches
    facts = [{"when": {"edition": ["Enterprise"]}}, {"when": {}}]
    assert cv(facts, (1, 0, 0, 0), {"edition": "enterprise"}, "supported") == 0
    assert cv(facts, (1, 0, 0, 0), {"edition": "Standard"}, "supported") == 1


def test_rules_and_set_plan() -> None:
    rm = pv.rule_matches
    row = {"name": "Spooler", "state": "Running", "n": "12", "on": True}
    assert rm({"field": "state", "op": "equals", "value": "running"}, row)
    assert not rm({"field": "on", "op": "equals", "value": "true"}, row)
    assert rm({"field": "on", "op": "equals", "value": True}, row)
    assert rm({"field": "missing", "op": "ne", "value": "x"}, row)
    assert rm({"field": "name", "op": "in", "value": ["spooler", "w3svc"]}, row)
    assert rm({"field": "name", "op": "not_in", "value": ["w3svc"]}, row)
    assert rm({"field": "name", "op": "prefix", "value": "SPO"}, row)
    assert rm({"field": "name", "op": "regex", "value": "^Sp.*r$"}, row)
    assert rm({"field": "n", "op": "gt", "value": 10}, row)
    assert not rm({"field": "n", "op": "lt", "value": 10}, row)
    s = {
        "id": "svc",
        "key": "name",
        "label": "name",
        "auto_add": [[{"field": "mode", "op": "equals", "value": "auto"}]],
        "exclude": [{"field": "name", "op": "prefix", "value": "test_"}],
        "sensor": {"channels": []},
    }
    rows = [
        {"name": "b", "mode": "auto"},
        {"name": "a", "mode": "auto"},
        {"name": "c", "mode": "auto"},
        {"name": "test_x", "mode": "auto"},
        {"name": "m", "mode": "manual"},
        {"name": "a", "mode": "auto"},  # repeated key counts once
        {"name": None, "mode": "auto"},  # no key: skipped
    ]
    plan = pv.set_plan(s, rows, 2)
    assert (plan.matching, plan.with_sensor, plan.capped, plan.rows_only) == (3, 2, 1, 3)
    assert [(x["key"], x["will_monitor"]) for x in plan.sample] == [
        ("a", True),
        ("b", True),
        ("c", False),
        ("m", False),
        ("test_x", False),
    ]
    only_rows = pv.set_plan({**s, "sensor": None}, rows, 10)
    assert (only_rows.with_sensor, only_rows.rows_only) == (0, 5)


def test_binding_only_types_not_scheduled() -> None:
    assert set(BINDING_ONLY_SOURCES) <= set(UNSCHEDULED_TYPES)
    assert "ping" not in UNSCHEDULED_TYPES


def test_resolve_snapshot_substitutes_params() -> None:
    tpl = _templates_registry_for_pure()[TID]
    params = resolve.validate_params(tpl, {"port": 9999})
    assert params == {"port": 9999, "service_prefix_excluded": "test_"}
    snap = resolve.resolve(tpl, params)
    about = resolve.query_of(snap, "about")
    assert about["fields"]["port"] == 9999
    health = resolve.query_of(snap, "health")
    assert all(v["fields"]["port"] == 9999 for v in health["variants"])
    svc_set = resolve.set_of(snap, "services")
    assert svc_set["exclude"][0]["value"] == "test_"
    assert snap["source_template"]["queries"][0]["fields"]["port"] == {"param": "port"}
    assert resolve.digest(tpl) == resolve.digest(snap["source_template"])
    with pytest.raises(resolve.ParamError) as e:
        resolve.validate_params(tpl, {"nope": 1})
    assert e.value.key == "nope"
    with pytest.raises(resolve.ParamError) as e:
        resolve.validate_params(tpl, {"port": "x"})
    assert e.value.key == "port" and "integer" in e.value.message
    with pytest.raises(resolve.SnapshotTooLarge):
        resolve.check_size(snap, 1000)


def _templates_registry_for_pure() -> dict[str, Any]:
    import tempfile

    with tempfile.TemporaryDirectory() as d:
        shutil.copy(fixture_template("v1/qa_appliance.yaml"), Path(d) / "qa_appliance.yaml")
        reg = registry.build(registry.BUILTIN_DIR, Path(d))
    return reg.service_by_id


# ---------------------------------------------------------------- API fixtures


@pytest.fixture(scope="module")
def appliance() -> Iterator[Appliance]:
    app = start_appliance(version="2.4.1")
    try:
        yield app
    finally:
        app.stop()


@pytest.fixture
def templates(tmp_path: Path) -> Iterator[None]:
    shutil.copy(fixture_template("v1/qa_appliance.yaml"), tmp_path / "qa_appliance.yaml")
    (tmp_path / "qa_extra.yaml").write_text(EXTRA)
    before = registry.current()
    registry.install(registry.build(registry.BUILTIN_DIR, tmp_path))
    assert TID in registry.current().service_by_id, registry.current().errors
    assert "qa_extra" in registry.current().service_by_id, registry.current().errors
    try:
        yield
    finally:
        registry.install(before)


@pytest.fixture
async def infra(
    rt: Any, admin: httpx.AsyncClient, appliance: Appliance, templates: None
) -> AsyncIterator[httpx.AsyncClient]:
    appliance.reset()
    rt.features.values["infra_applications"] = True
    try:
        yield admin
    finally:
        for f in AREAS:
            rt.features.values.pop(f, None)


async def _sql(rt: Any, sql: str, *args: Any) -> Any:
    conn = await asyncpg.connect(_plain(rt.settings.database_url))
    try:
        return await conn.fetch(sql, *args)
    finally:
        await conn.close()


def _body(app: Appliance, **kw: Any) -> dict[str, Any]:
    return {"template_id": TID, "params": {"port": app.port}, **kw}


async def _bind(c: httpx.AsyncClient, device_id: int, app: Appliance, **kw: Any) -> dict:
    r = await c.post(f"/api/devices/{device_id}/bindings", json=_body(app, dry_run=False, **kw))
    assert r.status_code == 201, r.text
    return r.json()


# ---------------------------------------------------------------- feature gating
@requires_db
async def test_feature_off_409(rt: Any, admin: httpx.AsyncClient, templates: None) -> None:
    d = await make_device(admin)
    calls = [
        ("GET", f"/api/devices/{d['id']}/bindings", None),
        ("POST", f"/api/devices/{d['id']}/bindings", {"template_id": TID, "dry_run": True}),
        ("PATCH", "/api/bindings/1", {"state": "paused"}),
        ("DELETE", "/api/bindings/1?sensors=keep", None),
    ]
    for method, url, body in calls:
        r = await admin.request(method, url, json=body)
        assert r.status_code == 409, (url, r.text)
        err = r.json()["error"]
        assert err["code"] == "feature_disabled"
        assert [x["feature"] for x in err["details"]] == AREAS
    # another area ON, the template's own feature OFF: 409 naming it
    rt.features.values["infra_servers"] = True
    try:
        r = await admin.post(
            f"/api/devices/{d['id']}/bindings", json={"template_id": TID, "dry_run": True}
        )
        assert r.status_code == 409
        assert r.json()["error"]["details"] == [{"feature": "infra_applications"}]
        assert (await admin.get(f"/api/devices/{d['id']}/bindings")).json() == {"items": []}
    finally:
        rt.features.values.pop("infra_servers", None)


# ---------------------------------------------------------------- preview
async def _count(rt: Any, table: str) -> int:
    return int((await _sql(rt, f"SELECT count(*) FROM {table}"))[0][0])


@requires_db
async def test_preview_supported_version(
    rt: Any, infra: httpx.AsyncClient, appliance: Appliance
) -> None:
    d = await make_device(infra)
    sensors_before = await _count(rt, "sensors")
    r = await infra.post(f"/api/devices/{d['id']}/bindings", json=_body(appliance, dry_run=True))
    assert r.status_code == 200, r.text
    p = r.json()
    assert set(p) == {
        "template_id",
        "template_version",
        "params",
        "detected_version",
        "version_status",
        "infra_kind_change",
        "queries",
        "sensors",
        "sets",
        "views",
        "dashboards",
        "collection_status_sensor",
        "warnings",
    }
    assert (p["template_id"], p["template_version"]) == (TID, 1)
    assert p["params"] == {"port": appliance.port, "service_prefix_excluded": "test_"}
    assert (p["detected_version"], p["version_status"]) == ("2.4.1", "supported")
    q = {x["id"]: x for x in p["queries"]}
    assert {k: v["status"] for k, v in q.items()} == dict.fromkeys(
        ["about", "health", "volumes", "services", "metrics"], "ok"
    )
    assert {k: q[k]["variant"] for k in ("health", "volumes", "services")} == {
        "health": 0,
        "volumes": 0,
        "services": 1,
    }
    assert q["about"]["variant"] is None and q["about"]["rows"] == 1
    assert q["volumes"]["rows"] == 4 and q["services"]["rows"] == 6
    assert all(x["right_to_grant"] is None for x in p["queries"])
    assert [s["key"] for s in p["sensors"]] == [
        "health",
        "uptime",
        "volumes_online",
        "stopped_services",
    ]
    assert p["sensors"][0] == {
        "key": "health",
        "name": "Appliance health",
        "channels": ["state", "cpu_pct", "mem_pct"],
    }
    sets = {s["set"]: s for s in p["sets"]}
    assert (
        sets["volumes"]["matching"],
        sets["volumes"]["with_sensor"],
        sets["volumes"]["rows_only"],
    ) == (3, 3, 1)
    assert (
        sets["services"]["matching"],
        sets["services"]["with_sensor"],
        sets["services"]["capped"],
    ) == (3, 3, 0)
    assert sum(1 for x in sets["services"]["sample"] if x["will_monitor"]) == 3
    assert p["views"] == ["volumes", "services"] and p["dashboards"] == ["overview"]
    assert p["collection_status_sensor"] is True
    assert p["infra_kind_change"] == {"from": None, "to": "service"}
    # nothing stored
    assert await _count(rt, "template_bindings") == 0
    assert await _count(rt, "sensors") == sensors_before
    assert await _count(rt, "infra_instance_sets") == 0
    # every request went to the device's own host and only read
    assert {e["method"] for e in appliance.log()} == {"GET"}


@requires_db
async def test_preview_versions(infra: httpx.AsyncClient, appliance: Appliance) -> None:
    d = await make_device(infra, infra_kind="server")
    url = f"/api/devices/{d['id']}/bindings"
    appliance.set_version("1.9.2")
    p = (await infra.post(url, json=_body(appliance, dry_run=True))).json()
    q = {x["id"]: x for x in p["queries"]}
    assert p["version_status"] == "best_effort" and p["detected_version"] == "1.9.2"
    assert (q["health"]["variant"], q["volumes"]["variant"]) == (1, 1)
    assert q["services"]["status"] == "unsupported_version"
    assert q["services"]["message"] == "not supported on 1.9.2"
    assert q["health"]["status"] == "ok" and q["volumes"]["rows"] == 4
    assert p["infra_kind_change"] is None  # "server" is in applies_to
    assert any("best effort" in w for w in p["warnings"])
    appliance.set_version("3.0.1")
    p = (await infra.post(url, json=_body(appliance, dry_run=True))).json()
    q = {x["id"]: x for x in p["queries"]}
    assert p["version_status"] == "newer"
    assert (q["health"]["variant"], q["services"]["variant"]) == (0, 0)
    assert all(x["status"] == "ok" for x in p["queries"])


@requires_db
async def test_preview_denied_and_not_present(
    infra: httpx.AsyncClient, appliance: Appliance
) -> None:
    d = await make_device(infra)
    url = f"/api/devices/{d['id']}/bindings"
    appliance.deny("/api/v2/services")
    p = (await infra.post(url, json=_body(appliance, dry_run=True))).json()
    q = {x["id"]: x for x in p["queries"]}
    assert q["services"]["status"] == "denied"
    assert "/api/v2/services" in q["services"]["right_to_grant"]
    assert q["health"]["status"] == "ok"
    appliance.deny()
    appliance.auth("basic", username="mon", password="pw")  # no credential resolves: 401
    p = (await infra.post(url, json=_body(appliance, dry_run=True))).json()
    st = {x["id"]: x["status"] for x in p["queries"]}
    assert st == {
        "about": "ok",
        "health": "denied",
        "volumes": "denied",
        "services": "denied",
        "metrics": "denied",
    }
    appliance.auth("none")
    r = await infra.post(
        url,
        json={
            "template_id": "qa_extra",
            "params": {"port": appliance.port, "inst": "x"},
            "dry_run": True,
        },
    )
    p = r.json()
    st = {x["id"]: (x["status"], x["message"]) for x in p["queries"]}
    assert st["gone"] == ("not_present", "HTTP 404") and st["about"][0] == "ok"
    assert p["version_status"] == "unknown" and p["detected_version"] is None
    assert p["infra_kind_change"] is None  # no applies_to


@requires_db
async def test_preview_and_bind_errors(infra: httpx.AsyncClient, appliance: Appliance) -> None:
    d = await make_device(infra)
    url = f"/api/devices/{d['id']}/bindings"
    r = await infra.post(url, json=_body(appliance, dry_run=True, params={"port": "x"}))
    assert r.status_code == 422
    assert r.json()["error"]["details"][0]["loc"] == ["body", "params", "port"]
    r = await infra.post(url, json=_body(appliance, dry_run=True, params={"nope": 1}))
    assert r.status_code == 422
    assert r.json()["error"]["details"][0]["loc"] == ["body", "params", "nope"]
    schema1 = registry.current().templates[0]["id"]
    r = await infra.post(url, json={"template_id": schema1, "dry_run": False})
    assert r.status_code == 422 and r.json()["error"]["code"] == "template_not_bindable"
    r = await infra.post(url, json={"template_id": "no_such", "dry_run": True})
    assert r.status_code == 422
    r = await infra.post("/api/devices/99999/bindings", json=_body(appliance, dry_run=True))
    assert r.status_code == 404


# ---------------------------------------------------------------- bind
@requires_db
async def test_bind_creates_previewed_sensors(
    rt: Any, infra: httpx.AsyncClient, appliance: Appliance
) -> None:
    await infra.put("/api/settings", json={"feature_audit_enabled": True})
    rt.features.values["infra_applications"] = True
    d = await make_device(infra)
    url = f"/api/devices/{d['id']}/bindings"
    prev = (await infra.post(url, json=_body(appliance, dry_run=True))).json()
    b = await _bind(infra, d["id"], appliance, infra_kind="service")
    assert set(b) == {
        "id",
        "device_id",
        "template_id",
        "template_name",
        "template_version",
        "template_source",
        "instance_key",
        "params",
        "state",
        "feature_on",
        "detected_version",
        "detected_facts",
        "detected_at",
        "version_status",
        "queries",
        "upgrade_available",
        "sensor_count",
        "set_count",
        "view_ids",
        "created_at",
        "updated_at",
    }
    assert (b["template_id"], b["template_version"], b["template_source"]) == (TID, 1, "user")
    assert b["template_name"] == {"en": "QA appliance", "he": "מכשיר בדיקה"}
    assert (b["state"], b["feature_on"], b["instance_key"]) == ("active", True, "")
    assert (b["detected_version"], b["version_status"]) == ("2.4.1", "supported")
    assert b["detected_facts"] and b["detected_at"]
    assert b["upgrade_available"] is None
    assert b["sensor_count"] == len(prev["sensors"]) and b["set_count"] == 2
    assert b["view_ids"] == ["volumes", "services"]
    qs = {q["id"]: q for q in b["queries"]}
    assert qs["services"] == {
        "id": "services",
        "kind": "http_get",
        "variant": 1,
        "supported": True,
        "verified": False,
        "last_status": None,
        "last_message": None,
    }
    assert qs["health"]["verified"] is True and qs["about"]["variant"] is None
    # the device's kind is the bind dialog's answer
    assert (await infra.get(f"/api/devices/{d['id']}")).json()["infra_kind"] == "service"
    # exactly the previewed sensors, plus the collection-status sensor of (device, http)
    sensors = (await infra.get("/api/sensors", params={"device_id": d["id"]})).json()["items"]
    by_key = {}
    for s in sensors:
        cfg = s["config"]
        by_key[cfg.get("sensor") or cfg.get("rollup") or cfg["query"]] = s
    assert set(by_key) == {
        "health",
        "uptime",
        "volumes_online",
        "stopped_services",
        "collector.status",
    }
    h = by_key["health"]
    assert h["type"] == "app_probe" and h["name"] == "Appliance health"
    assert h["config"] == {
        "binding_id": b["id"],
        "query": "health",
        "sensor": "health",
        "set": None,
        "instance": None,
        "rollup": None,
    }
    assert h["binding"] == {"id": b["id"], "template_id": TID, "template_name": b["template_name"]}
    assert h["primary_channel"] == "state" and h["interval_s"] == 60
    ch = {c["key"]: c for c in h["channels"]}
    assert [c["key"] for c in h["channels"]] == ["state", "cpu_pct", "mem_pct"]
    assert (ch["cpu_pct"]["unit"], ch["cpu_pct"]["warning_max"], ch["cpu_pct"]["down_max"]) == (
        "%",
        80,
        95,
    )
    roll = by_key["stopped_services"]
    assert roll["config"]["rollup"] == "stopped_services" and roll["config"]["query"] == "services"
    assert roll["channels"][0]["warning_max"] == 0 and roll["interval_s"] == 120
    st = by_key["collector.status"]
    assert st["config"] == {"binding_id": None, "query": "collector.status", "source": "http"}
    assert st["binding"] is None and [c["key"] for c in st["channels"]] == ["ok", "duration_ms"]
    rows = await _sql(rt, "SELECT origin FROM sensors WHERE device_id = $1", d["id"])
    assert sorted(r[0] for r in rows) == ["auto"] + [f"template:{TID}"] * 4
    sets = await _sql(
        rt,
        "SELECT set_key, max_instances, missing_policy, sync_interval_s FROM infra_instance_sets "
        "ORDER BY set_key",
    )
    assert [tuple(r) for r in sets] == [
        ("services", 100, "pause_after_days", 3600),
        ("volumes", 50, "alert", 600),
    ]
    snap = (
        await _sql(rt, "SELECT resolved, resolved_digest, variant_choice FROM template_bindings")
    )[0]
    assert len(snap["resolved_digest"]) == 64
    assert '"health": 0' in snap["variant_choice"] and '"services": 1' in snap["variant_choice"]
    # a second binding of the same template and instance
    r = await infra.post(url, json=_body(appliance, dry_run=False))
    assert r.status_code == 409 and r.json()["error"]["code"] == "binding_exists"
    r = await infra.post(url, json=_body(appliance, dry_run=True))
    assert r.status_code == 409
    # list
    items = (await infra.get(url)).json()["items"]
    assert [i["id"] for i in items] == [b["id"]]
    # the second template on the same (device, source) adds no second status sensor
    r = await infra.post(
        url,
        json={
            "template_id": "qa_extra",
            "params": {"port": appliance.port, "inst": "a"},
            "dry_run": True,
        },
    )
    assert r.json()["collection_status_sensor"] is False
    audit = await _sql(
        rt,
        "SELECT action, entity_type, entity_id, device_id, changes FROM audit_log "
        "WHERE action LIKE 'binding.%'",
    )
    assert [(a["action"], a["entity_type"], a["entity_id"], a["device_id"]) for a in audit] == [
        ("binding.create", "binding", b["id"], d["id"])
    ]
    assert '"infra_kind"' in audit[0]["changes"]


@requires_db
async def test_instance_param_allows_several_bindings(
    infra: httpx.AsyncClient, appliance: Appliance
) -> None:
    d = await make_device(infra)
    url = f"/api/devices/{d['id']}/bindings"
    for inst in ("a", "b"):
        r = await infra.post(
            url, json={"template_id": "qa_extra", "params": {"port": appliance.port, "inst": inst}}
        )
        assert r.status_code == 201, r.text
        assert r.json()["instance_key"] == inst and r.json()["version_status"] == "unknown"
    r = await infra.post(
        url, json={"template_id": "qa_extra", "params": {"port": appliance.port, "inst": "a"}}
    )
    assert r.status_code == 409


# ---------------------------------------------------------------- params / state
@requires_db
async def test_patch_params_and_state(
    rt: Any, infra: httpx.AsyncClient, appliance: Appliance
) -> None:
    await infra.put("/api/settings", json={"feature_audit_enabled": True})
    rt.features.values["infra_applications"] = True
    d = await make_device(infra)
    b = await _bind(infra, d["id"], appliance)
    url = f"/api/bindings/{b['id']}"
    r = await infra.patch(url, json={"state": "paused"})
    assert r.status_code == 200 and r.json()["state"] == "paused"
    r = await infra.patch(url, json={"params": {"service_prefix_excluded": "zz_"}, "dry_run": True})
    assert r.status_code == 200
    p = r.json()
    assert p["params"]["service_prefix_excluded"] == "zz_"
    assert {s["set"]: s["matching"] for s in p["sets"]}["services"] == 4  # test_probe now counts
    assert (await infra.get(f"/api/devices/{d['id']}/bindings")).json()["items"][0]["params"] == b[
        "params"
    ]
    r = await infra.patch(
        url, json={"params": {"service_prefix_excluded": "zz_"}, "state": "active"}
    )
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["params"]["service_prefix_excluded"] == "zz_" and out["state"] == "active"
    assert out["template_version"] == 1 and out["version_status"] == "supported"
    snap = (await _sql(rt, "SELECT resolved FROM template_bindings"))[0][0]
    assert '"zz_"' in snap
    r = await infra.patch(url, json={"params": {"port": 0}})
    assert r.status_code == 422 and r.json()["error"]["details"][0]["loc"] == [
        "body",
        "params",
        "port",
    ]
    assert (await infra.patch("/api/bindings/9999", json={"state": "paused"})).status_code == 404
    acts = [
        r[0]
        for r in await _sql(
            rt, "SELECT action FROM audit_log WHERE action LIKE 'binding.%' ORDER BY id"
        )
    ]
    assert acts == ["binding.create", "binding.update", "binding.update"]


# ---------------------------------------------------------------- unbind
async def _add_history(rt: Any, sensor_ids: list[int]) -> None:
    conn = await asyncpg.connect(_plain(rt.settings.database_url))
    try:
        for sid in sensor_ids:
            await conn.execute(
                "INSERT INTO measurements (time, sensor_id, channel, value) "
                "VALUES (now(), $1, 'x', 1)",
                sid,
            )
    finally:
        await conn.close()


async def _device_sensors(c: httpx.AsyncClient, device_id: int) -> list[dict]:
    return (await c.get("/api/sensors", params={"device_id": device_id})).json()["items"]


@requires_db
@pytest.mark.parametrize("choice", ["keep", "pause", "delete"])
async def test_unbind_choices(
    rt: Any, infra: httpx.AsyncClient, appliance: Appliance, choice: str
) -> None:
    await infra.put("/api/settings", json={"feature_audit_enabled": True})
    rt.features.values["infra_applications"] = True
    d = await make_device(infra)
    ping = await make_sensor(infra, d["id"], "ping")
    b = await _bind(infra, d["id"], appliance)
    before = await _device_sensors(infra, d["id"])
    ids = [s["id"] for s in before if s["id"] != ping["id"]]
    await _add_history(rt, ids)
    r = await infra.delete(f"/api/bindings/{b['id']}")
    assert r.status_code == 422  # the choice is required
    r = await infra.delete(f"/api/bindings/{b['id']}", params={"sensors": "maybe"})
    assert r.status_code == 422
    r = await infra.delete(f"/api/bindings/{b['id']}", params={"sensors": choice})
    assert r.status_code == 204, r.text
    await rt.drain()
    assert await _count(rt, "template_bindings") == 0
    assert await _count(rt, "infra_instance_sets") == 0
    after = {s["id"]: s for s in await _device_sensors(infra, d["id"])}
    assert ping["id"] in after
    history = int(
        (await _sql(rt, "SELECT count(*) FROM measurements WHERE sensor_id = ANY($1)", ids))[0][0]
    )
    if choice == "delete":
        assert set(after) == {ping["id"]}  # the status sensor went with the last binding
        assert history == 0
    else:
        assert set(after) == {ping["id"], *ids}
        assert history == len(ids)
        for s in after.values():
            if s["id"] == ping["id"] or s["config"].get("query") == "collector.status":
                continue
            assert s["config"]["binding_id"] is None
            ds = s["config"]["detached_snapshot"]
            assert ds["source"] == "http" and ds["query"]["kind"] == "http_get"
            assert ds["query"]["fields"]["port"] == appliance.port
            assert ds["params"]["port"] == appliance.port
            assert s["binding"] is None
            assert ("sensor" in ds) or ("rollup" in ds and ds["set"]["id"] == "services")
            assert s["enabled"] is (choice == "keep")
            if choice == "pause":
                assert s["status"] == "paused"
        health = next(s for s in after.values() if s["name"] == "Appliance health")
        assert health["config"]["detached_snapshot"]["query"]["variant"] == 0
        assert [c["key"] for c in health["channels"]] == ["state", "cpu_pct", "mem_pct"]
    audit = await _sql(rt, "SELECT changes FROM audit_log WHERE action = 'binding.delete'")
    assert f'"{choice}"' in audit[0][0]
