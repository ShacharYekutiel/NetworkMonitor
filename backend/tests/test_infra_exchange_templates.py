"""[infra-S6] S6-04 the shipped Exchange templates `exchange_server`, `exchange_endpoints` (its
companion) and `exchange_org` (architecture § IT.11.8 / IT.11.11 / IT.11.14; data-model
§ [infra-S6] Sets, Settings keys):

- all three load as shipped files and through the registry; versions SE `supported`, 2019 / 2016
  `best_effort` (ended 2025-10-14), 2013 best effort; the SE / 2019 / 2016 variants chosen by build;
- owner items 24–27 are settings (`bounds_from` with the binding params, `status_from`);
- every query feeds a sensor, a set or a rollup (the collector runs nothing else);
- end to end: `exchange_server` against the WS-Man simulator's Exchange overlays per version (2016
  takes the `MSExchangeIS Store` fallback), `exchange_org`'s LDAP reads against the fake AD with
  QA's `exchange.yaml` plus the organisation join, option B's cmdlets against the PSRP stub
  (component states, certificates and `MountedOnServer` through the join), `exchange_endpoints`'
  SMTP probes against the `--no-mail` sink and its web checks against the HTTP target;
- the item 26 / 27 rollups follow their status settings (warning / down / off) with no rebind."""

# ruff: noqa: E501
from __future__ import annotations

import json
import sys
from datetime import date
from pathlib import Path
from typing import Any

import pytest
import yaml

from netmon.infra import kinds
from netmon.infra.bindings import resolve
from netmon.infra.bindings import version as ver
from netmon.infra.collector import writer
from netmon.infra.collector.interface import (
    CollectJob,
    CollectResult,
    CredentialHandle,
    DeviceRef,
    ExecCtx,
    QueryResult,
    ResolvedQuery,
)
from netmon.infra.collector.sessions import SessionPool
from netmon.infra.exchange import join
from netmon.templates import registry, schema2
from tests.schema2_cases import load

LIB = Path(__file__).resolve().parents[1] / "netmon" / "templates" / "library"
FILES = {
    "exchange_server": LIB / "microsoft" / "exchange_server.yaml",
    "exchange_endpoints": LIB / "generic" / "exchange_endpoints.yaml",
    "exchange_org": LIB / "microsoft" / "exchange_org.yaml",
}
SIM = Path(__file__).resolve().parents[2] / "tests" / "sim"


def _tpl(tid: str) -> dict[str, Any]:
    return load(yaml.safe_load(FILES[tid].read_text(encoding="utf-8")), "shipped")


def _q(t: dict[str, Any], qid: str) -> dict[str, Any]:
    return next(q for q in t["queries"] if q["id"] == qid)


def _resolved(
    t: dict[str, Any], qid: str, variant: int | None = None, **fields: Any
) -> ResolvedQuery:
    q = _q(t, qid)
    eff = resolve.effective(q, variant if q.get("variants") else None)
    assert eff is not None, qid
    return ResolvedQuery(1, qid, eff["kind"], {**eff["fields"], **fields}, timeout_s=30)


# ------------------------------------------------------------------ loading
def test_load_and_registry() -> None:
    reg = registry.build(registry.BUILTIN_DIR, None)
    assert not [e for e in reg.errors if "exchange" in str(e)], reg.errors
    for tid in FILES:
        assert tid in reg.service_by_id
    s, e, o = (_tpl(t) for t in FILES)
    assert s["requires"] == {"source": "winrm", "feature": "infra_applications"}
    assert e["requires"] == {"source": "http", "feature": "infra_applications"}
    assert o["requires"] == {"source": "ldap", "feature": "infra_applications"}
    assert s["applies_to"] == e["applies_to"] == {"infra_kind": ["server"]}
    assert o["applies_to"] == {"infra_kind": ["service"]}
    assert s["version_probe"]["query"] == "exch_setup" and s["version_probe"]["field"] == "version"
    assert [d["id"] for d in o["dashboards"]] == ["organisation"]


def test_user_files_refuse_the_cmdlets_only() -> None:
    from tests.schema2_cases import error_of

    for tid in ("exchange_server", "exchange_endpoints"):
        load(yaml.safe_load(FILES[tid].read_text(encoding="utf-8")), "user")
    data = yaml.safe_load(FILES["exchange_org"].read_text(encoding="utf-8"))
    path, message = error_of(data, "user")
    assert (
        path.endswith(".kind")
        and message == "mgmt_cmdlet queries are allowed only in shipped templates"
    )


def test_every_query_feeds_something() -> None:
    """The collector runs a query only when a sensor, a set (or a rollup through it) or a
    fact reads it (QA4's S5 finding): none here is wired to nothing."""
    for tid in FILES:
        t = _tpl(tid)
        fed = {s["query"] for s in t["sensors"]} | {s["query"] for s in t["instance_sets"]}
        fed |= {f["query"] for f in t.get("facts") or []}
        assert {q["id"] for q in t["queries"]} == fed, tid


def test_server_v2_mounted_databases_leave_out_total() -> None:
    """[infra-S6] QA6's f48078e defect (B11): with the 2016 `MSExchangeIS Store` fallback the
    counter's `_total` instance was kept as a mounted database; v2 excludes it (as copy_queues
    does for its sensors). v1 → v2 changes only that set's `exclude`."""
    from netmon.infra.sets import plan

    prev = (
        Path(__file__).resolve().parent
        / "fixtures/templates_infra/previous/exchange_server-v1.yaml"
    )
    v1 = load(yaml.safe_load(prev.read_text(encoding="utf-8")), "shipped")  # never git show
    v2 = _tpl("exchange_server")
    assert (v1["version"], v2["version"]) == (1, 2)
    s1 = next(x for x in v1["instance_sets"] if x["id"] == "mounted_databases")
    s2 = next(x for x in v2["instance_sets"] if x["id"] == "mounted_databases")
    assert {k: v for k, v in s2.items() if k != "exclude"} == {
        k: v for k, v in s1.items() if k != "exclude"
    }
    strip = {"version", "instance_sets"}
    assert {k: v for k, v in v1.items() if k not in strip} == {
        k: v for k, v in v2.items() if k not in strip
    }
    assert [x for x in v1["instance_sets"] if x["id"] != "mounted_databases"] == [
        x for x in v2["instance_sets"] if x["id"] != "mounted_databases"
    ]
    rows = [{"Name": "_total", "ActiveMailboxes": 9}, {"Name": "_Total"},
            {"Name": "DB16-01", "ActiveMailboxes": 4}]  # fmt: skip
    dropped, kept = plan.classify(s2, rows)
    assert [c.key for c in kept] == ["DB16-01"] and dropped["excluded"] == 2


def test_endpoints_v2_adds_only_the_cn_sets() -> None:
    """[infra-S6] B11: `exchange_endpoints` v2 keeps the CN of each certificate probe (owner item
    25, `ExchangeOrg.certificates_expiring[].subject_cn`) in one attributes-only set per probe;
    v1 → v2 only adds those sets (the binding upgrade only adds), nothing new is read."""
    from netmon.infra.bindings import upgrade
    from netmon.infra.sets import attrs, plan

    prev = (
        Path(__file__).resolve().parent
        / "fixtures/templates_infra/previous/exchange_endpoints-v1.yaml"
    )
    v1 = load(yaml.safe_load(prev.read_text(encoding="utf-8")), "shipped")  # never git show
    # [hotfix 1.9.1] the shipped file is v3 (service_name, test_infra_exchange_service_name.py)
    v2 = load(
        yaml.safe_load(prev.with_name("exchange_endpoints-v2.yaml").read_text(encoding="utf-8")),
        "shipped",
    )
    assert (v1["version"], v2["version"]) == (1, 2)
    assert v1["instance_sets"] == []
    assert [
        (x["id"], x["query"], x["key"], x["attributes"], x.get("sensor"))
        for x in v2["instance_sets"]
    ] == [
        ("cert_smtp_25", "smtp_25", "sha256", ["subject_cn"], None),
        ("cert_smtp_587", "smtp_587", "sha256", ["subject_cn"], None),
        ("cert_tls_443", "tls_443", "sha256", ["subject_cn"], None),
    ]
    strip = {"version", "instance_sets"}
    assert {k: v for k, v in v1.items() if k not in strip} == {
        k: v for k, v in v2.items() if k not in strip
    }
    assert upgrade.superset(v1, {**v2, "version": 1})
    # a probe row: only the CN is kept as an attribute (never the issuer, SAN or dates)
    row = {"subject_cn": "mail.example.test", "issuer_cn": "QA CA", "not_after": "2027-01-01",
           "days_left": 30, "san": "a.example.test", "sha256": "ab" * 32, "chain_ok": True, "name_ok": True}  # fmt: skip
    sd = v2["instance_sets"][2]
    _, kept = plan.classify(sd, [row])
    assert [(c.key, attrs.attributes_of(sd, c.row)) for c in kept] == [
        ("ab" * 32, {"subject_cn": "mail.example.test"})
    ]
    assert plan.classify(sd, [{"days_left": 3}])[1] == []  # no TLS ran: no fingerprint, no row


def test_option_b_queries() -> None:
    o = _tpl("exchange_org")
    b = {q["id"]: q for q in o["queries"] if q.get("requires_opt_in")}
    assert set(b) == {
        "copy_status",
        "database_status",
        "component_state",
        "cmdlet_queues",
        "certificates",
    }
    assert all(q["requires_opt_in"] == "mgmt_cmdlets" and q["source"] == "psrp" for q in b.values())
    assert {k for k, q in b.items() if q.get("for_each_member")} == {
        "copy_status", "component_state", "cmdlet_queues", "certificates",
    }  # fmt: skip
    # option A never needs the cmdlets
    a = [q for q in o["queries"] if not q.get("requires_opt_in")]
    assert {q["kind"] for q in a} == {"ldap_read"}
    # the organisation join's fields are accepted on the shipped exchange_org only
    assert "on_preferred" in _q(o, "databases")["row_fields"]
    assert schema2.derived_row_fields("exchange_org", "user") == {}
    assert schema2.derived_row_fields("exchange_server", "shipped") == {}


# ------------------------------------------------------------------ versions
@pytest.mark.parametrize(
    ("build", "today", "want"),
    [
        ("15.2.2562.17", date(2026, 12, 4), "supported"),  # SE RTM
        ("15.2.2562.40", date(2030, 1, 1), "supported"),  # SE: Modern Lifecycle, no end
        ("15.2.1748.10", date(2025, 10, 14), "supported"),  # 2019 CU15, last day
        ("15.2.1748.10", date(2026, 12, 4), "best_effort"),
        ("15.1.2507.6", date(2026, 12, 4), "best_effort"),  # 2016
        ("15.0.1497.2", date(2026, 12, 4), "best_effort"),  # 2013: below the floor
    ],
)
@pytest.mark.parametrize("tid", ["exchange_server", "exchange_org"])  # [infra-S6] org v2
def test_version_status(build: str, today: date, want: str, tid: str) -> None:
    t = _tpl(tid)
    assert ver.version_status(t, schema2.parse_version(build), today, t["support_phases"]) == want


def test_org_v2_adds_only_the_supported_versions() -> None:
    """[infra-S6] QA8 DEFECT_VERSIONS: `exchange_org` v1 had no `supported_versions`, so every
    version of the card's `versions[]` read "unknown", support null. v2 adds exchange_server's
    (SE supported; 2019 / 2016 best effort since 2025-10-14; floor 15.1) and nothing else; the
    card reads them for the servers' versions."""
    from types import SimpleNamespace

    from netmon.infra.exchange import org as xorg

    prev = (
        Path(__file__).resolve().parent / "fixtures/templates_infra/previous/exchange_org-v1.yaml"
    )
    v1 = load(yaml.safe_load(prev.read_text(encoding="utf-8")), "shipped")  # never git show
    v2 = _tpl("exchange_org")
    server = _tpl("exchange_server")
    assert (v1["version"], v2["version"]) == (1, 2)
    keys = ("supported_versions", "best_effort_below", "coverage_date", "coverage_note")
    assert all(v2[k] == server[k] for k in keys)
    assert v2["support_phases"] == server["support_phases"]
    strip = {"version", "support_phases", *keys}
    assert {k: v for k, v in v1.items() if k not in strip} == {
        k: v for k, v in v2.items() if k not in strip
    }
    snap = {"template": v2, "support_phases": v2["support_phases"]}
    seen = [{"version": "15.2.2562.17", "servers": 2}, {"version": "15.2.1748.10", "servers": 1},
            {"version": "15.1.2507.6", "servers": 1}, {"version": None, "servers": 1}]  # fmt: skip
    support = SimpleNamespace(today=date(2026, 12, 4), notice_days=90)
    out = xorg.versions_out(snap, seen, support)
    assert [(v["version"], v["version_status"]) for v in out] == [
        ("15.2.2562.17", "supported"), ("15.2.1748.10", "best_effort"),
        ("15.1.2507.6", "best_effort"), (None, "unknown"),
    ]  # fmt: skip
    assert out[0]["support"] is not None and out[1]["support"] is not None


@pytest.mark.parametrize(
    ("build", "services", "mounted"),
    [
        ("15.2.2562.17", 0, 0),
        ("15.2.1748.10", 1, 0),
        ("15.1.2507.6", 2, 1),
        ("15.0.1497.2", None, None),
    ],
    ids=["se", "2019", "2016", "2013"],
)
def test_variants(build: str, services: int | None, mounted: int | None) -> None:
    t = _tpl("exchange_server")
    v = schema2.parse_version(build)
    st = ver.version_status(t, v, date(2026, 12, 4), t["support_phases"])
    got = {
        qid: ver.choose_variant(_q(t, qid)["variants"], v, {}, st)
        for qid in ("exch_services", "mounted")
    }
    assert got == {"exch_services": services, "mounted": mounted}
    names = [set(var["fields"]["names"]) for var in _q(t, "exch_services")["variants"]]
    assert "MSExchangeUM" in names[2] and "MSExchangeUM" not in names[0] | names[1]
    assert "MSExchangeNotificationsBroker" in names[0] & names[1]


# ------------------------------------------------------------------ owner items as settings
def test_owner_items_are_settings() -> None:
    s = _tpl("exchange_server")
    q = {c["key"]: c for c in s["sensors"][1]["channels"]}
    assert s["sensors"][1]["id"] == "queues"
    for key in ("delivery", "submission", "unreachable", "retry_mailbox"):
        assert q[key]["bounds_from"] == {
            "warning_max": {"setting": "infra_exchange_queue_warning", "param": "queue_warning"},
            "down_max": {"setting": "infra_exchange_queue_down", "param": "queue_down"},
        }, key
        assert (q[key]["warning_max"], q[key]["down_max"]) == (100.0, 500.0)  # item 24 defaults
    assert q["poison"]["bounds_from"] == {
        "warning_max": {"setting": "infra_exchange_poison_warning", "param": "poison_warning"}
    }
    assert {p["key"]: p["default"] for p in s["params"]} == {
        "queue_warning": 0,
        "queue_down": 0,
        "poison_warning": 0,
    }
    e = _tpl("exchange_endpoints")
    for sensor in ("smtp_25", "smtp_587", "certificate_443"):
        ch = next(
            c
            for c in next(x for x in e["sensors"] if x["id"] == sensor)["channels"]
            if c["key"] == "days_left"
        )
        assert ch["bounds_from"] == {
            "warning_min": {
                "setting": "infra_exchange_cert_warning_days",
                "param": "cert_warning_days",
            },
            "down_min": {"setting": "infra_exchange_cert_down_days", "param": "cert_down_days"},
        }
        assert (ch["warning_min"], ch["down_min"]) == (60.0, 14.0)  # item 25 defaults
    o = _tpl("exchange_org")
    r = {x["id"]: x for x in o["rollups"]}
    assert r["databases_not_preferred"]["channels"][0]["status_from"] == {
        "setting": "infra_exchange_db_not_preferred_status"
    }
    assert r["servers_in_maintenance"]["channels"][0]["status_from"] == {
        "setting": "infra_exchange_maintenance_status"
    }


def _rollup(tid: str, rid: str, rows: list[dict[str, Any]], settings: dict[str, Any]) -> Any:
    t = _tpl(tid)
    r = next(x for x in t["rollups"] if x["id"] == rid)
    sd = next(x for x in t["instance_sets"] if x["id"] == r["set"])
    res = CollectResult("j", "ldap", 1, "2026-12-04T10:00:00Z", "2026-12-04T10:00:01Z", "ok",
                        results=[QueryResult(sd["query"], 7, "ok", rows=rows)])  # fmt: skip
    tg = writer.Target(1, "rollup", sd["query"], 7, r, sd)
    from types import SimpleNamespace

    ch = r["channels"][0]  # the bind stores the channel's plain thresholds
    row = SimpleNamespace(key=ch["key"], unit=None, **{b: ch.get(b) for b in
                          ("warning_min", "warning_max", "down_min", "down_max")})  # fmt: skip
    return writer.evaluate_target(
        tg, writer.WriteItem(res, [tg]), [row], {}, bound_values=({}, settings)
    )


@pytest.mark.parametrize(
    ("setting", "status"), [("warning", "warning"), ("down", "down"), ("off", "up")]
)
def test_status_settings_follow_without_rebind(setting: str, status: str) -> None:
    dbs = [{"name": "DB-SE-01", "on_preferred": 1}, {"name": "DB-SE-02", "on_preferred": 0}]
    ev = _rollup(
        "exchange_org",
        "databases_not_preferred",
        dbs,
        {"infra_exchange_db_not_preferred_status": setting},
    )
    assert ev.status == status and ev.channels[0].value == 1.0
    comps = [{"server": "QA-EXSE-02", "Component": "ServerWideOffline", "State": "Inactive", "state_key": "QA-EXSE-02/ServerWideOffline"},
             {"server": "QA-EXSE-01", "Component": "ServerWideOffline", "State": "Active", "state_key": "QA-EXSE-01/ServerWideOffline"}]  # fmt: skip
    ev = _rollup(
        "exchange_org",
        "servers_in_maintenance",
        comps,
        {"infra_exchange_maintenance_status": setting},
    )
    assert ev.status == status and ev.channels[0].value == 1.0


# ------------------------------------------------------------------ exchange_server × WS-Man sim
@pytest.mark.parametrize(
    ("server", "os_version", "build", "mounted_variant"),
    [("QA-EXSE-01", "2025", "15.2.2562.17", 0), ("QA-EX19-01", "2022", "15.2.1748.10", 0),
     ("QA-EX16-01", "2016", "15.1.2507.6", 1)],
)  # fmt: skip
async def test_exchange_server_against_the_simulator(
    winrm_sim_factory: Any, server: str, os_version: str, build: str, mounted_variant: int
) -> None:
    from urllib.parse import urlsplit

    from netmon.infra.winrm.session import WinrmSession

    sys.path.insert(0, str(SIM / "psrp"))
    import org as O  # type: ignore[import-not-found]  # noqa: N812

    sim = winrm_sim_factory(version=os_version, exchange=server)
    t = _tpl("exchange_server")
    s = WinrmSession()
    await s.open(DeviceRef(1, "ex", sim.host), {"auth": "basic", "username": sim.username(), "password": sim.password,
                                               "port": urlsplit(sim.https_url).port, "ca_pem": sim.ca_pem})  # fmt: skip
    out: dict[str, Any] = {}
    try:
        probe = await kinds.get("wmi_method_read").execute(s, _resolved(t, "exch_setup"), ExecCtx())  # type: ignore[union-attr]
        assert probe.status == "ok" and probe.rows[0]["version"] == build
        v = schema2.parse_version(build)
        st = ver.version_status(t, v, date(2026, 12, 4), t["support_phases"])
        for q in t["queries"]:
            idx = ver.choose_variant(q["variants"], v, {}, st) if q.get("variants") else None
            if q.get("variants"):
                assert idx is not None, q["id"]
            if q["id"] == "mounted":
                assert idx == mounted_variant
            rq = _resolved(t, q["id"], idx)
            res = await kinds.get(rq.kind).execute(s, rq, ExecCtx())  # type: ignore[union-attr]
            assert res.status == "ok", (q["id"], res.message)
            out[q["id"]] = res.rows
    finally:
        await s.close()
    services = {r["Name"]: r for r in out["exch_services"]}
    assert "MSExchangeIS" in services and all(
        n.startswith(("MSExchange", "MSCompliance", "HostController")) for n in services
    )
    stopped = [
        n for n, r in services.items() if r["StartMode"] == "Auto" and r["State"] != "Running"
    ]
    assert stopped == (["MSExchangeFastSearch"] if server == "QA-EX19-02" else [])
    assert int(out["transport_queues"][0]["PoisonQueueLength"]) == (
        2 if server == "QA-EX19-01" else 0
    )
    mine = sorted(d.name.lower() for d in O.ORGANISATION.databases if d.mounted_on == server)
    if mounted_variant == 0:
        got = sorted(r["Name"] for r in out["mounted"] if int(r["DatabaseMounted"]) == 1)
    else:  # the Information Store's instances (minus _total) are the mounted databases
        got = sorted(r["Name"] for r in out["mounted"] if r["Name"] != "_total")
    assert got == mine
    # the first read of a log looks back infra_eventlog_lookback_s only; its WQL names the
    # Exchange sources (never another application's)
    assert all(str(r["source"]).startswith("MSExchange") for r in out["exch_events"])
    wql = [
        str(e.get("wql") or "") for e in sim.log() if "Win32_NTLogEvent" in str(e.get("wql") or "")
    ]
    assert wql and all("MSExchangeTransport" in w and "Application Error" not in w for w in wql)
    assert {e["wmi_method"] for e in sim.log() if e.get("op") == "invoke"} == {"GetDWORDValue"}


# ------------------------------------------------------------------ exchange_org × LDAP sim (+ join)
LDAP_QUERIES = ("org", "servers", "dags", "databases", "db_copies")


@pytest.fixture
def exch_ad_data(tmp_path: Path) -> Any:
    sys.path.insert(0, str(SIM / "ldap"))
    import make_certs  # type: ignore[import-not-found]

    ad_certs = make_certs.make_certs(tmp_path / "certs")
    data = yaml.safe_load((SIM / "ldap" / "exchange.yaml").read_text(encoding="utf-8"))
    data["default_password"] = "QA-exch-" + tmp_path.name[-8:]
    return ad_certs, Path(ad_certs.ca).read_text(), data


@pytest.fixture
async def exch_ad(exch_ad_data: Any) -> Any:
    import fake_ad  # type: ignore[import-not-found]

    ad_certs, ca_pem, data = exch_ad_data
    server = fake_ad.FakeAD(fake_ad.load_directory(data), certs=ad_certs)
    await server.start()
    yield server, ca_pem, data["default_password"]
    await server.stop()


async def _ldap_rows(exch_ad: Any) -> dict[str, list[dict[str, Any]]]:
    server, ca_pem, pw = exch_ad
    t = _tpl("exchange_org")
    secret = {"source": "credential", "hosts": ["localhost"], "domain": None, "security": "ldaps",
              "port": server.ldaps_port, "username": "svc-exread@example.test", "password": pw,
              "verify_tls": True, "ca_pem": ca_pem, "pinned_sha256": None}  # fmt: skip
    job = CollectJob(job_id=CollectJob.new_id(), source="ldap",
                     device=DeviceRef(id=1, name="exchange-org", host="org.unreachable.invalid"),
                     binding_ids=[1], queries=[_resolved(t, q) for q in LDAP_QUERIES],
                     credential=CredentialHandle("ldap", "node:1"), deadline_s=60)  # fmt: skip
    pool = SessionPool()

    async def open_credential(_h: CredentialHandle) -> dict[str, Any]:
        return secret

    try:
        res = await pool.run_job(job, ExecCtx(), open_credential)
    finally:
        await pool.close()
    assert res.outcome == "ok", res
    assert all(r.status == "ok" for r in res.results), [
        (r.query_id, r.message) for r in res.results
    ]
    return {r.query_id: r.rows for r in res.results}


async def test_exchange_org_against_the_ldap_sim(exch_ad: Any) -> None:
    rows = await _ldap_rows(exch_ad)
    assert [r["name"] for r in rows["org"]] == ["QA-ExOrg"]
    join.derive_servers(rows["servers"])
    by = {r["name"]: r for r in rows["servers"]}
    assert (
        by["QA-EXSE-01"]["version"] == "15.2.2562.17"
        and by["QA-EX16-01"]["version"] == "15.1.2507.6"
    )
    assert by["QA-EXSE-01"]["dns_name"] == "qa-exse-01.example.test"
    assert (by["QA-EXSE-01"]["dag"], by["QA-EX16-01"]["dag"]) == ("QA-DAG-SE", None)
    assert "Mailbox" in (by["QA-EXSE-01"]["roles"] or "")
    join.derive_dags(rows["dags"], [r["dag"] for r in rows["servers"]])
    dags = {r["name"]: r for r in rows["dags"]}
    assert dags["QA-DAG-SE"]["servers"] == 2 and dags["QA-DAG-SE"]["ipv4"] == "192.0.2.50"
    assert dags["QA-DAG-19"]["ipv4"] is None
    join.derive_copies(rows["db_copies"])
    assert len({r["dn"] for r in rows["db_copies"]}) == len(rows["db_copies"])  # the copies set key
    # mounted on, from the member servers' exchange_server rows (what _mounted reads)
    mounted = {"db-se-01": "QA-EXSE-01", "db-se-02": "QA-EXSE-01", "db19-01": "QA-EX19-01",
               "db19-02": "QA-EX19-02", "db16-01": "QA-EX16-01"}  # fmt: skip
    join.derive_databases(rows["databases"], rows["db_copies"], {}, mounted)
    dbs = {r["name"]: r for r in rows["databases"]}
    assert (
        dbs["DB-SE-02"]["preferred_server"] == "QA-EXSE-02" and dbs["DB-SE-02"]["on_preferred"] == 0
    )
    assert dbs["DB-SE-01"]["on_preferred"] == 1 and dbs["DB-SE-01"]["dag"] == "QA-DAG-SE"
    assert (
        dbs["DB16-01"]["dag"],
        dbs["DB16-01"]["preferred_server"],
        dbs["DB16-01"]["copies"],
    ) == (None, "QA-EX16-01", 1)
    # the item 26 rollup over these rows
    ev = _rollup(
        "exchange_org",
        "databases_not_preferred",
        rows["databases"],
        {"infra_exchange_db_not_preferred_status": "warning"},
    )
    assert (
        ev.status == "warning" and ev.channels[0].value == 1.0 and "DB-SE-02" in (ev.message or "")
    )
    # without a mounted-on source the database is neither on nor off its preferred server
    join.derive_databases(rows["databases"], rows["db_copies"], {}, {})
    assert {r["on_preferred"] for r in rows["databases"]} == {None}


# ------------------------------------------------------------------ option B × PSRP stub (opt-in ON)
async def test_option_b_against_the_psrp_stub(org: Any, psrp_kdc: Any) -> None:  # noqa: F811
    from tests.test_infra_psrp_stub_client import _assert_clean, _job, _secret

    t = _tpl("exchange_org")
    b = [q["id"] for q in t["queries"] if q.get("requires_opt_in")]
    stub = org(version="se")
    res = await _job(_secret(psrp_kdc, stub), [_resolved(t, q) for q in b],
                     privileges={"force": True, "block": True})  # fmt: skip
    assert res.outcome == "ok", res
    by = {r.query_id: r for r in res.results}
    assert all(r.status == "ok" for r in res.results), [
        (r.query_id, r.message) for r in res.results
    ]
    _assert_clean(stub)
    # for_each_member: one pipeline per member for those refs, typed member parameter
    per = {}
    for p in stub.pipelines():
        c = p["commands"][0]
        per.setdefault(c["name"], []).append(c)
    assert len(per["Get-ServerComponentState"]) == 2 and len(per["Get-MailboxDatabase"]) == 1
    join.derive_component_state(by["component_state"].rows)
    keys = [r["state_key"] for r in by["component_state"].rows]
    assert len(keys) == len(set(keys))
    ev = _rollup(
        "exchange_org",
        "servers_in_maintenance",
        by["component_state"].rows,
        {"infra_exchange_maintenance_status": "warning"},
    )
    assert (
        ev.status == "warning"
        and ev.channels[0].value == 1.0
        and "QA-EXSE-02" in (ev.message or "")
    )
    join.derive_certificates(by["certificates"].rows)
    cert_keys = [r["cert_key"] for r in by["certificates"].rows]
    assert len(cert_keys) == len(set(cert_keys))
    names = [r["Name"] for r in by["copy_status"].rows]
    assert len(names) == len(set(names)) and all("\\" in n for n in names)
    # MountedOnServer wins over the stored mounted rows
    status = {str(r["Name"]).lower(): r for r in by["database_status"].rows}
    dbs = [
        {
            "name": "DB-SE-02",
            "msExchOwningServer": None,
            "msExchMasterServerOrAvailabilityGroup": None,
        }
    ]
    copies = [{"database": "DB-SE-02", "server": "QA-EXSE-02", "activation_preference": 1}]
    join.derive_databases(dbs, copies, status, {"db-se-02": "QA-EXSE-02"})
    assert str(dbs[0]["mounted_on"]).upper() == "QA-EXSE-01" and dbs[0]["on_preferred"] == 0
    assert dbs[0]["mounted"] == 1 and isinstance(dbs[0]["size_mb"], int)


# ------------------------------------------------------------------ exchange_endpoints × sims
async def test_endpoints_smtp_against_the_sink(certs: Any, trusted: Any) -> None:  # noqa: ARG001, F811
    from tests.test_infra_probe_kind import _run
    from tests.test_infra_probe_smtp_sink import Sink, _no_mail

    sink = Sink(certs, tls=True)
    try:
        t = _tpl("exchange_endpoints")
        res = await _run(
            _resolved(t, "smtp_25", port=sink.smtp_port),
            _resolved(t, "smtp_587", port=sink.smtp_port),
        )
        assert res.outcome == "ok", res
        for r in res.results:
            row = r.rows[0]
            assert (
                row["banner_ok"] is True
                and row["tls_ok"] is True
                and isinstance(row["days_left"], int)
            )
        _no_mail(sink)
    finally:
        sink.stop()


@pytest.fixture
def exch_http(certs: Any, monkeypatch: pytest.MonkeyPatch) -> Any:  # noqa: F811
    """QA's HTTP target in `--exchange` mode over TLS (the test CA trusted); yields its port."""
    import subprocess

    from netmon import tlsutil

    monkeypatch.setenv("NETMON_EXTRA_CA_FILE", str(certs.ca))
    tlsutil.trust_bundle_pem.cache_clear()
    tlsutil.client_ssl_context.cache_clear()  # cached per process: an earlier test may have built it
    proc = subprocess.Popen(
        [sys.executable, str(SIM / "http_target.py"), "--port", "0", "--exchange",
         "--tls-cert", str(certs.server), "--tls-key", str(certs.server_key)],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
    )  # fmt: skip
    try:
        assert proc.stdout is not None
        line = ""
        while "http_target listening" not in line:
            line = proc.stdout.readline()
            assert line, "http_target did not start"
        yield int(line.strip().rsplit(":", 1)[1])
    finally:
        proc.terminate()
        proc.wait(10)
        monkeypatch.delenv("NETMON_EXTRA_CA_FILE", raising=False)
        tlsutil.trust_bundle_pem.cache_clear()
        tlsutil.client_ssl_context.cache_clear()  # no later test keeps the test CA


def _violations(certs: Any, port: int) -> Any:  # noqa: F811
    import http.client
    import ssl

    ctx = ssl.create_default_context(cafile=str(certs.ca))
    ctx.check_hostname = False
    c = http.client.HTTPSConnection("127.0.0.1", port, context=ctx, timeout=10)
    c.request("GET", "/exchange/violations")
    return json.loads(c.getresponse().read())


async def test_endpoints_web_against_the_http_target(exch_http: int, certs: Any) -> None:  # noqa: F811
    from tests.test_infra_probe_kind import _run

    t = _tpl("exchange_endpoints")
    # [hotfix 1.9.1] v3's `vhost: {param: service_name}`: substituted with the defaults, as a
    # binding does (empty → no vhost: the requests are v2's)
    defaults = {p["key"]: p.get("default") for p in t["params"]}
    snap = {q["id"]: q for q in resolve.resolve(t, defaults)["queries"]}
    res = await _run(
        *(
            ResolvedQuery(
                1, q, snap[q]["kind"], {**snap[q]["fields"], "port": exch_http}, timeout_s=30
            )
            for q in ("owa", "ews", "autodiscover")
        ),
        host="localhost",
    )
    assert [(r.query_id, r.status) for r in res.results] == [
        ("owa", "ok"), ("ews", "ok"), ("autodiscover", "ok"),
    ], res  # fmt: skip
    assert _violations(certs, exch_http) == []  # no redirect followed, no credential sent


from tests.test_infra_probe_kind import certs, trusted  # noqa: E402, F401 - fixtures
from tests.test_infra_psrp_stub_client import org  # noqa: E402, F401 - fixture (psrpcore)
