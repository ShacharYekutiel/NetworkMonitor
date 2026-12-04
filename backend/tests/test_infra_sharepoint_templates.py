"""[infra-S7] S7-04 the shipped templates `microsoft/sharepoint_server` and
`microsoft/sharepoint_farm` (architecture § IT.12.5-IT.12.8; data-model § [infra-S7]) and
`infra/sharepoint/builds.py`.

- Static: both load as shipped (en + he everywhere) and as user files; **every query feeds a
  sensor, a set or a fact** (QA4's S5 finding: otherwise it never runs); **no `sql_query`** in
  either, and no shipped template's `sql_query` names a database other than null / master /
  msdb (NL-4); the farm's HTTP queries all carry `vhost` (never a credential) and the member
  check is `each_member`; the sets / attributes B10's farm code reads; every owner-item
  threshold is a setting (or a param / item value), never a hard-coded ceiling.
- Versions: SE supported; 2019 / 2016 best effort after 2026-07-14 (supported before); 2013
  `not_present`; the variant per version; builds.py's SE month table.
- Against the simulators: `sharepoint_server` per fixture version on the WS-Man sim (setup row
  with `build_month`, services, application pools, sites, ASP.NET, SharePoint counters,
  events; the `dsn` never read); a plain Windows server → `not_present`; the farm's
  `web_app` / `web_app_cert` copies against QA7's HTTP mock through the load balancer."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
import yaml

from netmon.infra import kinds
from netmon.infra.bindings import resolve
from netmon.infra.bindings import version as ver
from netmon.infra.collector.interface import DeviceRef, ExecCtx, ResolvedQuery
from netmon.infra.sharepoint import builds
from netmon.templates import registry, schema2
from tests.conftest_sharepoint import sharepoint_farm_model
from tests.schema2_cases import load

LIB = Path(__file__).resolve().parents[1] / "netmon" / "templates" / "library"
FILES = {
    "sharepoint_server": LIB / "microsoft" / "sharepoint_server.yaml",
    "sharepoint_farm": LIB / "microsoft" / "sharepoint_farm.yaml",
}
TODAY = date(2026, 12, 4)


def _raw(tid: str) -> dict[str, Any]:
    return yaml.safe_load(FILES[tid].read_text(encoding="utf-8"))


def _tpl(tid: str) -> dict[str, Any]:
    return load(_raw(tid), "shipped")


def _q(t: dict[str, Any], qid: str) -> dict[str, Any]:
    return next(q for q in t["queries"] if q["id"] == qid)


def _parts(q: dict[str, Any]) -> list[dict[str, Any]]:
    return q.get("variants") or [q]


# ------------------------------------------------------------------ static
def test_load_shipped_and_user() -> None:
    reg = registry.build(registry.BUILTIN_DIR, None)
    assert not [e for e in reg.errors if "sharepoint" in str(e)], reg.errors
    for tid in FILES:
        assert tid in reg.service_by_id
        load(_raw(tid), "user")  # nothing in them is shipped-only
    s, f = _tpl("sharepoint_server"), _tpl("sharepoint_farm")
    assert s["requires"] == {"source": "winrm", "feature": "infra_applications"}
    assert f["requires"] == {"source": "http", "feature": "infra_applications"}
    assert s["applies_to"] == {"infra_kind": ["server"]}
    assert f["applies_to"] == {"infra_kind": ["service"]}
    assert s["version_probe"] == {
        "query": "sp_setup",
        "field": "version",
        "parse": "dotted",
        "edition_field": "server_role",
        "platform_field": None,
    }
    assert f["version_probe"] is None  # the members' setup rows decide
    assert not s["verified"] and not f["verified"]
    assert [d["id"] for d in f["dashboards"]] == ["farm"]
    assert f["dashboards"][0]["title"]["en"] == "SharePoint farm"


def test_every_query_feeds_a_sensor_a_set_or_a_fact() -> None:
    """QA4's S5 finding: the planner runs only queries something reads."""
    for tid in FILES:
        t = _tpl(tid)
        fed = {s["query"] for s in t["sensors"]} | {s["query"] for s in t["instance_sets"]}
        fed |= {f["query"] for f in t.get("facts") or []}
        assert {q["id"] for q in t["queries"]} == fed, tid


def test_no_sql_from_s7() -> None:
    """NL-4 / IT.12 hard rule: no `sql_query` in either SharePoint template; and no shipped
    template's `sql_query` names a database other than null / master / msdb."""
    for tid in FILES:
        kinds_used = {p["kind"] for q in _tpl(tid)["queries"] for p in _parts(q)}
        assert "sql_query" not in kinds_used, tid
        assert "sql_query" not in FILES[tid].read_text(encoding="utf-8")
    reg = registry.build(registry.BUILTIN_DIR, None)
    for t in reg.service_templates:
        for q in t["queries"]:
            for p in _parts(q):
                if p["kind"] == "sql_query":
                    db = (p["fields"] or {}).get("database")
                    assert db in (None, "master", "msdb"), (t["id"], q["id"], db)


def test_farm_requests_never_carry_a_credential() -> None:
    f = _tpl("sharepoint_farm")
    for q in f["queries"]:
        for p in _parts(q):
            assert p["fields"].get("vhost") == {"item": "host"}, q["id"]
            if p["kind"] == "http_get":
                assert p["fields"]["http_auth"] is False
    assert _q(f, "web_app_members")["each_member"] is True
    assert _q(f, "web_app")["for_each_when"] == "via_farm"
    assert _q(f, "web_app_members")["for_each_when"] == "via_members"
    assert _q(f, "web_app_cert")["for_each_when"] == "cert"
    extract = {e["field"]: e for e in _q(f, "web_app")["fields"]["extract"]}
    assert extract["health_score"] == {"field": "health_score", "header": "X-SharePointHealthScore"}
    assert "Set-Cookie" not in FILES["sharepoint_farm"].read_text(encoding="utf-8")


def test_contract_names_b10_reads() -> None:
    """The names of data-model § [infra-S7] Sets (B10's farm code / the card read them)."""
    s, f = _tpl("sharepoint_server"), _tpl("sharepoint_farm")
    sets = {x["id"]: x for x in s["instance_sets"]}
    assert set(sets) == {"setup", "services", "app_pools", "iis_sites"}
    assert sets["setup"]["query"] == "sp_setup" and sets["setup"]["label"] == "version"
    # QA7: the APPPOOLWAS `_Total` instance (state 0) is no pool: out of the set, so out of the
    # app_pools_not_running rollup too (as for iis_sites)
    for sk in ("app_pools", "iis_sites"):
        assert {"field": "Name", "op": "equals", "value": "_Total"} in sets[sk]["exclude"], sk
    assert sets["setup"]["attributes"] == ["version", "server_role", "farm_id", "farm_id_note",
                                           "build_month"]  # fmt: skip
    assert {r["id"] for r in s["rollups"]} == {"services_stopped", "app_pools_not_running",
                                               "sites_stopped"}  # fmt: skip
    assert {x["id"] for x in s["sensors"]} == {"aspnet", "sharepoint_requests", "sp_events"}
    assert [v["id"] for v in s["views"]] == ["setup", "services", "app_pools", "iis_sites"]
    params = {p["key"]: p for p in f["params"]}
    assert set(params) == {"web_apps", "sql_instances", "content_db_pattern"}
    assert [x["key"] for x in params["web_apps"]["fields"]] == [
        "id", "host", "path", "scheme", "port", "expect_status", "keyword", "via_farm",
        "via_members", "cert", "warning_ms", "down_ms",
    ]  # fmt: skip
    item = {x["key"]: x for x in params["web_apps"]["fields"]}
    assert item["via_members"]["default"] is True  # owner item 31
    assert item["expect_status"]["default"] == ["200", "302", "401"]
    assert params["sql_instances"]["type"] == "binding_list"
    assert params["sql_instances"]["template"] == "mssql_instance"
    assert params["content_db_pattern"]["default"] == "(?i)content"  # owner item 33
    assert [q["id"] for q in f["queries"]] == ["web_app", "web_app_members", "web_app_cert"]
    wa = f["instance_sets"][0]
    assert wa["id"] == "web_app_servers" and wa["key"] == ["item", "member"]
    assert wa["for_each"] == "web_apps"
    assert set(wa["attributes"]) >= {"alive", "ms", "health_score", "tls_ok", "tls_error",
                                     "status_code"}  # fmt: skip
    assert [r["id"] for r in f["rollups"]] == ["web_app_server_failures"]
    views = {v["id"]: v for v in f["views"]}
    assert views["content_dbs"]["foreign"] == {
        "template": "mssql_instance",
        "set": "databases",
        "bindings": {"param": "sql_instances"},
    }
    for vid, sk in (("servers", "setup"), ("services", "services"), ("app_pools", "app_pools")):
        assert views[vid]["foreign"] == {"template": "sharepoint_server", "set": sk,
                                         "bindings": "members"}  # fmt: skip


def _settings_used(t: dict[str, Any]) -> set[str]:
    out: set[str] = set()

    def walk(o: Any) -> None:
        if isinstance(o, dict):
            for k, v in o.items():
                if k in ("setting", "in_setting") and isinstance(v, str):
                    out.add(v)
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)

    walk(t)
    return out


def test_owner_items_are_settings() -> None:
    """Every owner-item threshold / limit of IT.12.12 is a setting the templates follow."""
    used = _settings_used(_tpl("sharepoint_server")) | _settings_used(_tpl("sharepoint_farm"))
    assert used == {
        "infra_sharepoint_web_app_warning_ms", "infra_sharepoint_web_app_down_ms",  # item 30
        "infra_sharepoint_health_score_warning", "infra_sharepoint_health_score_down",
        "infra_sharepoint_cert_warning_days", "infra_sharepoint_cert_down_days",  # item 32
        "infra_sharepoint_content_db_warning_gb", "infra_sharepoint_content_db_down_gb",  # 34
        "infra_sharepoint_app_pools_ignore", "infra_sharepoint_app_pool_sensor_max",  # 36
        "infra_sharepoint_app_pool_stopped_status", "infra_each_member_requests_max",
    }  # fmt: skip
    f = _tpl("sharepoint_farm")
    ms = next(c for c in f["sensors"][0]["channels"] if c["key"] == "ms")
    assert ms["bounds_from"]["warning_max"] == {
        "setting": "infra_sharepoint_web_app_warning_ms",
        "param": None,
        "item": "warning_ms",
    }


# ------------------------------------------------------------------ versions
@pytest.mark.parametrize(
    ("build", "today", "want"),
    [
        ("16.0.14326.20450", TODAY, "supported"),  # SE RTM
        ("16.0.20326.20278", date(2030, 1, 1), "supported"),  # SE: Modern Lifecycle
        ("16.0.10417.20027", date(2026, 7, 14), "supported"),  # 2019, last day
        ("16.0.10417.20027", TODAY, "best_effort"),
        ("16.0.5565.1001", TODAY, "best_effort"),  # 2016
        ("15.0.5545.1000", TODAY, "best_effort"),  # 2013: below the floor
    ],
)
def test_version_status(build: str, today: date, want: str) -> None:
    t = _tpl("sharepoint_server")
    assert ver.version_status(t, schema2.parse_version(build), today, t["support_phases"]) == want


@pytest.mark.parametrize(
    ("build", "variant"),
    [("16.0.20326.20278", 0), ("16.0.10417.20027", 1), ("16.0.5565.1001", 2), ("15.0.1", None)],
    ids=["se", "2019", "2016", "2013"],
)
def test_variants(build: str, variant: int | None) -> None:
    t = _tpl("sharepoint_server")
    v = schema2.parse_version(build)
    st = ver.version_status(t, v, TODAY, t["support_phases"])
    for qid in ("sp_services", "sp_events"):
        assert ver.choose_variant(_q(t, qid)["variants"], v, {}, st) == variant, qid
    names = [set(p["fields"]["names"]) for p in _q(t, "sp_services")["variants"]]
    assert "AppFabricCachingService" in names[1] & names[2]
    assert "AppFabricCachingService" not in names[0] and "SPCache" in names[0]


def test_builds_month_table() -> None:
    assert builds.build_month("16.0.20326.20278") == "2026-11"  # the page's newest (verified)
    assert builds.build_month("16.0.14326.20450") == "2021-11"  # SE RTM (verified)
    assert builds.build_month("16.0.14326.20620") == "2021-12"
    assert builds.build_month("16.0.20326.20200") == "2026-10"  # between two: the lower one
    assert builds.build_month("16.0.10417.20027") is None  # 2019: no month
    assert builds.build_month("16.0.14326.1") is None and builds.build_month("x") is None
    assert len(builds.SE_BUILDS) == 62
    assert builds.older_than_12_months("2025-12", TODAY) is False
    assert builds.older_than_12_months("2025-11", TODAY) is True  # its year ended in Nov 2026
    assert builds.older_than_12_months(None, TODAY) is None


# ------------------------------------------------------------------ against the WS-Man simulator
def _resolved(t: dict[str, Any], qid: str, variant: int | None) -> ResolvedQuery:
    eff = resolve.effective(_q(t, qid), variant)
    assert eff is not None, qid
    return ResolvedQuery(1, qid, eff["kind"], dict(eff["fields"]), timeout_s=30)


@pytest.mark.parametrize("server", ["QA-SPSE-01", "QA-SP19-02", "QA-SP16-01"])
async def test_server_template_against_the_simulator(winrm_sim_factory: Any, server: str) -> None:
    from netmon.infra.winrm.session import WinrmSession

    F = sharepoint_farm_model()  # noqa: N806
    farm = next(f for f in F.FARMS if any(s.name == server for s in f.servers))
    info = F.VERSIONS[farm.version]
    sim = winrm_sim_factory(version=info["os_fixture"], sharepoint=server)
    t = _tpl("sharepoint_server")
    s = WinrmSession()
    await s.open(DeviceRef(1, "sp", sim.host), {"auth": "basic", "username": sim.username(),
                 "password": sim.password, "port": urlsplit(sim.https_url).port,
                 "ca_pem": sim.ca_pem})  # fmt: skip
    out: dict[str, Any] = {}
    try:
        for q in t["queries"]:
            v = schema2.parse_version(info["build"])
            st = ver.version_status(t, v, TODAY, t["support_phases"])
            idx = ver.choose_variant(q["variants"], v, {}, st) if q.get("variants") else None
            rq = _resolved(t, q["id"], idx)
            res = await kinds.get(rq.kind).execute(s, rq, ExecCtx())  # type: ignore[union-attr]
            assert res.status == "ok", (q["id"], res.message)
            out[q["id"]] = res.rows
    finally:
        await s.close()
    setup = out["sp_setup"][0]
    assert setup["version"] == info["build"] and setup["farm_id"] == farm.farm_id
    assert setup["build_month"] == builds.build_month(info["build"])
    assert (setup["build_month"] is None) == (farm.version != "se")
    names = {r["Name"] for r in out["sp_services"]}
    assert {"SPTimerV4", "W3SVC"} <= names
    pools = {r["Name"] for r in out["app_pools"]}
    assert "SharePoint Web Services Root" in pools and "_Total" in pools
    assert out["iis_sites"] and out["aspnet"] and out["sp_counters"]
    assert all(str(r["source"]).startswith("SharePoint") for r in out["sp_events"])
    reads = sim.registry_reads()
    assert all((val or "").lower() != "dsn" for _k, val in reads) and sim.violations() == []
    assert not [e for e in sim.log() if "Win32_Product" in str(e)]


async def test_sharepoint_2013_or_none_is_not_present(winrm_sim: Any) -> None:
    from netmon.infra.winrm.session import WinrmSession

    t = _tpl("sharepoint_server")
    s = WinrmSession()
    await s.open(
        DeviceRef(1, "w", winrm_sim.host),
        {
            "auth": "basic",
            "username": winrm_sim.username(),
            "password": winrm_sim.password,
            "port": urlsplit(winrm_sim.https_url).port,
            "ca_pem": winrm_sim.ca_pem,
        },
    )
    try:
        rq = _resolved(t, "sp_setup", None)
        res = await kinds.get(rq.kind).execute(s, rq, ExecCtx())  # type: ignore[union-attr]
    finally:
        await s.close()
    assert res.status == "not_present"


# ------------------------------------------------------------------ the farm against the HTTP mock
async def test_farm_web_apps_through_the_load_balancer(sharepoint_http: Any) -> None:
    from netmon.infra.kinds import http_get
    from netmon.util import egress

    F = sharepoint_farm_model()  # noqa: N806
    farm = next(f for f in F.FARMS if f.name == "QA-SPFARM-SE")
    t = _tpl("sharepoint_farm")
    items = [
        {"id": w.id, "host": w.host, "scheme": w.scheme,
         "port": sharepoint_http.port if w.scheme == "https" else sharepoint_http.http_port,
         "cert": w.scheme == "https"}
        for w in farm.web_apps
    ]  # fmt: skip
    params = resolve.validate_params(t, {"web_apps": items})
    snap = resolve.resolve(t, params)
    egress.override_loopback(True)
    s = http_get.HttpSession()
    await s.open(DeviceRef(1, "farm", sharepoint_http.address("lb")),
                 {"ca_pem": sharepoint_http.ca_pem})  # fmt: skip
    rows: dict[str, Any] = {}
    try:
        for q in snap["queries"]:
            if q.get("each_member"):
                continue  # B10's runtime runs these on each member (S7-06)
            rq = ResolvedQuery(1, q["id"], q["kind"], dict(q["fields"]), timeout_s=20)
            res = await kinds.get(rq.kind).execute(s, rq, ExecCtx())  # type: ignore[union-attr]
            assert res.status == "ok", (q["id"], res.message)
            rows[q["id"]] = res.rows[0]
    finally:
        await s.close()
        egress.override_loopback(None)
    for w in farm.web_apps:
        r = rows[f"web_app__{w.id}"]
        if w.scheme == "https" and w.cert not in ("valid", "expiring"):
            # reported, never relaxed (NL-V 3): no GET over an unverified connection
            want = "name" if w.cert == "wrong_name" else "chain"
            assert (r["tls_ok"], r["tls_error"], r["status_code"], r["alive"]) == (0, want, None, 0)
            continue
        assert r["status_code"] == w.status and r["alive"] == 1, (w.id, r)
        if w.scheme == "https":
            assert r["tls_ok"] == 1 and r["tls_error"] is None
            c = rows[f"web_app_cert__{w.id}"]
            assert c["subject_cn"] is not None
    reqs = sharepoint_http.requests()
    assert reqs and all(e.get("method") == "GET" for e in reqs)
    assert not any(e.get("authorization") for e in reqs)
    assert sharepoint_http.violations() == []


def test_bounds_with_the_default_settings_hit_the_owner_items() -> None:
    """Bounds are crossed by ">" / "<" (`poller.types.channel_status`), so integer scales need the
    setting one below the owner's "from" value: item 30 health score 7-10 yellow, 10 red (6 / 9);
    item 32 days left: below 60 yellow, below 14 red; item 30 ms above 2000 / 10 000."""
    from netmon.infra.collector import bounds
    from netmon.poller.types import channel_status
    from netmon.services import settings as st

    defaults = st.defaults()
    t = _tpl("sharepoint_farm")

    def status(sensor: str, key: str, value: float) -> str:
        s = next(x for x in t["sensors"] if x["id"] == sensor)
        ch = next(c for c in s["channels"] if c["key"] == key)
        lim = {b: ch.get(b) for b in bounds.BOUNDS}
        lim.update(bounds.dynamic_bounds([ch], {}, defaults).get(key, {}))
        return channel_status(value, lim)

    assert [status("web_app", "health_score", v) for v in (0, 6, 7, 9, 10)] == [
        "up", "up", "warning", "warning", "down",
    ]  # fmt: skip
    wa = next(x for x in t["instance_sets"] if x["id"] == "web_app_servers")["sensor"]
    hs = next(c for c in wa["channels"] if c["key"] == "health_score")
    lim = {**{b: hs.get(b) for b in bounds.BOUNDS},
           **bounds.dynamic_bounds([hs], {}, defaults)["health_score"]}  # fmt: skip
    assert [channel_status(v, lim) for v in (6, 7, 10)] == ["up", "warning", "down"]
    assert [status("web_app", "ms", v) for v in (2000, 2001, 10_000, 10_001)] == [
        "up", "warning", "warning", "down",
    ]  # fmt: skip
    assert [status("cert", "days_left", v) for v in (60, 59, 14, 13)] == [
        "up", "warning", "warning", "down",
    ]  # fmt: skip
    assert [status("web_app", "alive", v) for v in (1, 0)] == ["up", "down"]
