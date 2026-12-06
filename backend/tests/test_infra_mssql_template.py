"""[infra-S5] S5-05 the `mssql_instance` and `mssql_ag` templates (architecture § IT.10.8 –
IT.10.10; data-model § [infra-S5]) and the schema2 additions they need: setting-backed values
(`{setting, param}` bounds, set `max: {setting}`, `skip_when`, `status_from`; owner items 19–21
as settings) and the non-collecting marker (`collects: false`).

- every statement passes the SQL checker as sent, reads no session's SQL text, names the
  binding's instance / port;
- variants per version (log stats from 13.0.5026, the host from 14.0, no Agent on Express);
- support phases by date (a 2017 binding on 2027-10-13 is best effort);
- against the TDS stub per version (2016 / 2017 / 2019 / 2022 / 2025 and Express): every
  query `ok` or `not_present`, never a statement outside the catalog;
- the schema2 forms: loader errors, normalised shape only when used, golden digests unchanged."""

from __future__ import annotations

import copy
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from netmon.infra.bindings import resolve
from netmon.infra.bindings import version as ver
from netmon.infra.collector.interface import DeviceRef, ExecCtx, ResolvedQuery
from netmon.infra.kinds import sql_query
from netmon.infra.sql import conntest
from netmon.infra.sql import session as S
from netmon.templates import schema2
from netmon.util import egress
from tests.schema2_cases import BASE, error_of, load, mut

LIB = Path(__file__).resolve().parents[1] / "netmon" / "templates" / "library" / "microsoft"


def _template(name: str = "mssql_instance") -> dict[str, Any]:
    import yaml

    data = yaml.safe_load((LIB / f"{name}.yaml").read_text(encoding="utf-8"))
    return load(data, "shipped")


@pytest.fixture(scope="module")
def tpl() -> dict[str, Any]:
    return _template()


def _parts(t: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    out = []
    for q in t["queries"]:
        for v in q.get("variants") or [q]:
            out.append((q["id"], v))
    return out


# ------------------------------------------------------------------ statements
def test_every_statement_is_checked_and_targets_the_instance(tpl: dict[str, Any]) -> None:
    ids = [q["id"] for q in tpl["queries"]]
    assert ids == ["about", "host", "databases", "jobs", "blocking", "long_tx", "perf",
                   "services", "ag_replicas", "ag_databases", "ag_listeners"]  # fmt: skip
    for qid, part in _parts(tpl):
        f = part["fields"]
        assert part["kind"] == "sql_query" and part["source"] == "db", qid
        sql_query.check(f["statement"])  # as sent (no numeric params here)
        assert (f["instance"], f["port"]) == ({"param": "instance"}, {"param": "port"}), qid
        low = f["statement"].lower()
        for word in sql_query.SQL_TEXT_SOURCES:
            assert word not in low, (qid, word)
    about = next(p for q, p in _parts(tpl) if q == "about")
    assert about["fields"]["statement"] == conntest.ABOUT  # one text: the test and the template


def test_resolved_with_binding_params(tpl: dict[str, Any]) -> None:
    snap = resolve.resolve(tpl, resolve.validate_params(tpl, {"instance": "INST2", "port": 1501}))
    q = next(q for q in snap["queries"] if q["id"] == "about")
    assert sql_query.target_of(q["fields"]) == ("INST2", 1501)
    snap = resolve.resolve(tpl, resolve.validate_params(tpl, {}))  # the credential's target
    q = next(q for q in snap["queries"] if q["id"] == "about")
    assert sql_query.target_of(q["fields"]) == S.CREDENTIAL


@pytest.mark.parametrize(
    ("version", "platform", "want"),
    [
        ("16.0.4185.3", "3", {"databases": 0, "host": 0, "jobs": 0}),
        ("13.0.5026.0", "2", {"databases": 0, "host": None, "jobs": 0}),
        ("13.0.4001.0", "2", {"databases": 1, "host": None, "jobs": 0}),
        ("15.0.2000.5", "4", {"databases": 0, "host": 0, "jobs": None}),  # Express: no Agent
    ],
)
def test_variants(tpl: dict[str, Any], version: str, platform: str, want: dict[str, Any]) -> None:
    v = schema2.parse_version(version)
    for qid, idx in want.items():
        q = next(q for q in tpl["queries"] if q["id"] == qid)
        got = ver.choose_variant(q["variants"], v, {"platform": platform}, "supported")
        assert got == idx, (qid, version, platform, got)


@pytest.mark.parametrize(
    ("product", "today", "status"),
    [
        ("14.0.3456.2", date(2027, 10, 12), "supported"),
        ("14.0.3456.2", date(2027, 10, 13), "best_effort"),  # 2017: extended support ended
        ("13.0.6300.2", date(2026, 12, 4), "best_effort"),  # 2016: only paid ESU left
        ("16.0.4185.3", date(2026, 12, 4), "supported"),
        ("17.0.1000.7", date(2026, 12, 4), "supported"),
        ("12.0.6024.0", date(2026, 12, 4), "best_effort"),
        ("18.0.100.0", date(2026, 12, 4), "newer"),
    ],
)
def test_support_by_date(tpl: dict[str, Any], product: str, today: date, status: str) -> None:
    got = ver.version_status(tpl, schema2.parse_version(product), today, tpl["support_phases"])
    assert got == status


# ------------------------------------------------------------------ setting-backed values
def test_owner_items_as_settings(tpl: dict[str, Any]) -> None:
    sets = {s["id"]: s for s in tpl["instance_sets"]}
    db = sets["databases"]
    assert db["max"] == 500 and db["max_from"] == {"setting": "infra_sql_database_sensor_max"}
    chans = {c["key"]: c for c in db["sensor"]["channels"]}
    full = chans["full_backup_age_h"]
    assert (full["warning_max"], full["down_max"]) == (168.0, 336.0)  # the defaults
    assert full["bounds_from"] == {
        "warning_max": {"setting": "infra_sql_backup_full_warning_h",
                        "param": "backup_full_warning_h"},
        "down_max": {"setting": "infra_sql_backup_full_down_h", "param": "backup_full_down_h"},
    }  # fmt: skip
    assert chans["log_backup_age_h"]["bounds_from"]["warning_max"]["setting"] == (
        "infra_sql_backup_log_warning_h"
    )
    for k in ("full_backup_age_h", "log_backup_age_h", "never_backed_up"):
        assert chans[k]["skip_when"] == {
            "field": "name", "in_setting": "infra_sql_backup_skip_databases",
        }  # fmt: skip
    assert chans["never_backed_up"]["down_max"] == 0
    rollups = {r["id"]: r for r in tpl["rollups"]}
    jf = {c["key"]: c for c in rollups["jobs_failed"]["channels"]}
    assert jf["count"]["status_from"] == {"setting": "infra_sql_job_failed_status"}
    assert jf["critical"]["down_max"] == 0
    bo = {c["key"]: c for c in rollups["backups_overdue"]["channels"]}
    assert bo["oldest_full_h"]["bounds_from"]["down_max"]["setting"] == (
        "infra_sql_backup_full_down_h"
    )


def _sensor_with(**ch: Any) -> dict[str, Any]:
    return mut({f"sensors.0.channels.0.{k}": v for k, v in ch.items()})


@pytest.mark.parametrize(
    ("ch", "path", "message"),
    [
        ({"warning_max": {"setting": "nope"}}, "sensors[0].channels[0].warning_max.setting",
         "unknown setting: nope"),
        ({"warning_max": {"setting": "infra_sql_backup_skip_databases"}},
         "sensors[0].channels[0].warning_max.setting",
         "invalid value: setting infra_sql_backup_skip_databases is not a number setting"),
        ({"warning_max": {"setting": "infra_sql_backup_full_warning_h", "param": "inst"}},
         "sensors[0].channels[0].warning_max.param", "param inst is not a number"),
        ({"warning_max": {"setting": "infra_sql_backup_full_warning_h", "param": "zz"}},
         "sensors[0].channels[0].warning_max.param", "unknown param: zz"),
        ({"warning_max": {"setting": "infra_sql_backup_full_warning_h", "x": 1}},
         "sensors[0].channels[0].warning_max", "unknown key: x"),
        ({"skip_when": {"field": "version", "in_setting": "infra_sql_lock_timeout_ms"}},
         "sensors[0].channels[0].skip_when.in_setting",
         "invalid value: setting infra_sql_lock_timeout_ms is not a list setting"),
        ({"status_from": {"setting": "infra_sql_backup_skip_databases"}},
         "sensors[0].channels[0].status_from.setting",
         "invalid value: setting infra_sql_backup_skip_databases is not a status setting"),
    ],
)  # fmt: skip
def test_setting_forms_errors(ch: dict[str, Any], path: str, message: str) -> None:
    assert error_of(_sensor_with(**ch), "shipped") == (path, message)


def test_setting_forms_normalised_only_when_used() -> None:
    t = load(_sensor_with(warning_max={"setting": "infra_sql_backup_full_warning_h",
                                       "param": "port"}), "shipped")  # fmt: skip
    ch = t["sensors"][0]["channels"][0]
    assert ch["warning_max"] == 168.0
    assert ch["bounds_from"] == {
        "warning_max": {"setting": "infra_sql_backup_full_warning_h", "param": "port"}
    }
    plain = load(BASE, "shipped")
    for s in plain["sensors"]:
        for c in s["channels"]:
            assert not {"bounds_from", "skip_when", "status_from"} & set(c)
    for s in plain["instance_sets"]:
        assert "max_from" not in s
    assert "collects" not in plain
    m = load(mut({"instance_sets.0.max": {"setting": "infra_sql_database_sensor_max"}}), "shipped")
    assert m["instance_sets"][0]["max"] == 500
    assert m["instance_sets"][0]["max_from"] == {"setting": "infra_sql_database_sensor_max"}


# ------------------------------------------------------------------ the marker
def test_mssql_ag_marker() -> None:
    t = _template("mssql_ag")
    assert t["collects"] is False and t["queries"] == []
    assert t["sensors"] == [] and t["instance_sets"] == [] and t["views"] == []
    assert [p["key"] for p in t["params"]] == ["ag", "listener"]
    assert t["requires"] == {"source": "db", "feature": "infra_applications"}
    assert t["instance_param"] == "ag"


def test_marker_rules() -> None:
    m = copy.deepcopy(BASE)
    m.update({"collects": False, "queries": [], "sensors": [], "instance_sets": [], "rollups": [],
              "views": [], "dashboards": []})  # fmt: skip
    t = load(m, "shipped")
    assert t["collects"] is False and t["queries"] == []
    assert error_of({**m, "queries": BASE["queries"]}, "shipped") == (
        "queries",
        "a template that does not collect has no queries",
    )
    assert error_of({**m, "collects": "no"}, "shipped")[0] == "collects"
    # without `collects: false`, queries stay required (1-40)
    assert error_of({**m, "collects": True}, "shipped")[0] == "queries"


# ------------------------------------------------------------------ against the TDS stub
VERSIONS = ("2016", "2017", "2019", "2022", "2025", "express")


@pytest.mark.parametrize("version", VERSIONS)
async def test_every_query_against_the_stub(
    tpl: dict[str, Any], tds_sim_factory: Any, version: str
) -> None:
    stub = tds_sim_factory(version)
    for qid, part in _parts(tpl):
        f = part["fields"]
        cols = list(f["columns"].values())
        if qid in stub.tables and qid not in stub.statements:  # the first variant's text
            stub.add_statement(qid, f["statement"], cols)
    product = stub.info()["product_version"]
    pv = schema2.parse_version(product)
    edition = stub.tables["about"][0]["engine_edition"]
    egress.override_loopback(True)
    try:
        s = S.SqlSession()
        await s.open(
            DeviceRef(1, "sql", stub.host),
            {"auth": "sql", "username": stub.username, "password": stub.password,
             "port": stub.port, "encrypt": "mandatory", "verify_tls": False,
             "pinned_sha256": stub.cert_sha256},
        )  # fmt: skip
        snap = resolve.resolve(tpl, resolve.validate_params(tpl, {}))
        for q in snap["queries"]:
            if q.get("variants"):
                idx = ver.choose_variant(q["variants"], pv, {"platform": str(edition)}, "supported")
                if idx is None:
                    continue  # not for this version / edition: the query is not run
                part = q["variants"][idx]
            else:
                part = q
            rq = ResolvedQuery(1, q["id"], "sql_query", part["fields"])
            res = await S.run_query(s, rq, ExecCtx())
            assert res.status in ("ok", "not_present"), (version, q["id"], res.message)
    finally:
        egress.override_loopback(None)
    assert stub.violations == []
