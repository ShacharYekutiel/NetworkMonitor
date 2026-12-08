"""[infra-S3] S3-05 the shipped Windows templates `windows_server` ("Windows server" dashboard)
and `windows_app_generic` ("Service on Windows"; the reduced form accepted 2026-12-04):

- both load in every file-source context and through the shipped registry; four support ranges
  with the server platforms; one `>=6.3` variant per query; every query of source winrm;
- version status by build, platform and date (Server 2016 best effort from 2027-01-13; a
  Windows 11 build 26100 with ProductType 1 best effort; 2012 R2 best effort);
- every query runs through its kind (recorded rows): the rows carry what the sets and sensors
  read; the services auto-add takes automatic, not delayed, not excluded services plus the
  critical ones; the `auto_stopped` rollup counts only those that matter; a `{param}` service /
  process selection and an `event_logs` / `counters` item (S3-11 full form) reach the WQL;
- against the WS-Man simulator (S3-Q0; skipped until its fixtures are registered): every query of
  both templates per fixture version (2012 R2, 2016, 2019, 2022, 2025, Windows 11), and the
  version status the probe row gives."""

# ruff: noqa: E501  (tables read best one case per line)
from __future__ import annotations

import copy
from datetime import date
from pathlib import Path
from typing import Any

import pytest
import yaml

from netmon.infra import kinds
from netmon.infra.bindings import version as ver
from netmon.infra.collector.interface import DeviceRef, ExecCtx, ResolvedQuery
from netmon.infra.sets import rules
from netmon.templates import registry, schema2
from tests.conftest import requires_db
from tests.schema2_cases import load
from tests.test_infra_winrm_kinds import Endpoint, FakeSession, _items

LIB = Path(__file__).resolve().parents[1] / "netmon" / "templates" / "library" / "microsoft"
IDS = ("windows_server", "windows_app_generic")


def _data(tid: str) -> dict[str, Any]:
    return yaml.safe_load((LIB / f"{tid}.yaml").read_text(encoding="utf-8"))


def _tpl(tid: str) -> dict[str, Any]:
    return load(_data(tid), "shipped")


def _defaults(t: dict[str, Any], **over: Any) -> dict[str, Any]:
    p = {x["key"]: copy.deepcopy(x.get("default")) for x in t["params"]}
    p.update(over)
    return p


def _resolved(t: dict[str, Any], params: dict[str, Any]) -> list[ResolvedQuery]:
    """[S3-11] `for_each` queries expanded per item first, as the binding snapshot does."""
    from netmon.infra.bindings import resolve

    out = []
    for q in resolve.expand(t, params)[0]:
        var = q["variants"][0] if q.get("variants") else q
        out.append(
            ResolvedQuery(
                1,
                q["id"],
                var["kind"],
                schema2.substitute_refs(var["fields"], params),
                timeout_s=30,
            )
        )
    return out


# ------------------------------------------------------------------ loading
@pytest.mark.parametrize("tid", IDS)
@pytest.mark.parametrize("source", ["shipped", "user", "community"])
def test_loads_in_every_file_source(tid: str, source: str) -> None:
    t = load(_data(tid), source)
    assert t["requires"] == {"source": "winrm", "feature": "infra_servers"}
    assert t["applies_to"] == {"infra_kind": ["server"]}
    assert len(t["support_phases"]) == 4
    assert {tuple(p["platform"]) for p in t["support_phases"]} == {("2", "3")}
    assert t["best_effort_below"] == "10.0.14393"
    for q in t["queries"]:
        assert q["source"] == "winrm", q["id"]
        assert [v["when"]["version"] for v in q["variants"]] == [">=6.3"], q["id"]
        assert all(v["verified"] is False for v in q["variants"])


def test_shipped_registry_holds_them() -> None:
    reg = registry.build(registry.BUILTIN_DIR, None)
    assert set(IDS) <= set(reg.service_by_id), reg.errors
    assert not [e for e in reg.errors if "microsoft" in str(e)]
    ws = reg.service_by_id["windows_server"]
    assert [d["id"] for d in ws["dashboards"]] == ["server"]
    assert [d["id"] for d in reg.service_by_id["windows_app_generic"]["dashboards"]] == ["app"]
    sets = {s["id"]: s for s in ws["instance_sets"]}
    assert (sets["volumes"]["key"], sets["volumes"]["label"]) == ("DeviceID", "Name")
    assert "days_to_full" in [c["key"] for c in sets["volumes"]["sensor"]["channels"]]
    assert (
        sets["services"]["key"],
        sets["services"]["max"],
        sets["services"]["missing_policy"],
    ) == ("Name", 64, "pause_after_days")
    assert {q["id"]: q["events"]["prefix"] for q in ws["queries"] if q.get("events")} == {
        "eventlog_system": "System", "eventlog_application": "Application",
    }  # fmt: skip
    # the vendor event's source is the event's SourceName (events.source, 0cb673a)
    for t in (ws, reg.service_by_id["windows_app_generic"]):
        assert all(q["events"]["source"] == "source" for q in t["queries"] if q.get("events"))


# ------------------------------------------------------------------ version status
@pytest.mark.parametrize(
    ("build", "platform", "today", "want"),
    [
        ("10.0.26100", "3", date(2026, 12, 4), "supported"),  # Server 2025
        ("10.0.26100", "1", date(2026, 12, 4), "best_effort"),  # Windows 11 24H2
        ("10.0.20348", "3", date(2026, 12, 4), "supported"),  # 2022, extended support
        ("10.0.17763", "2", date(2026, 12, 4), "supported"),  # 2019 domain controller
        ("10.0.14393", "3", date(2027, 1, 12), "supported"),
        ("10.0.14393", "3", date(2027, 1, 13), "best_effort"),  # 2016 after its extended support
        ("6.3.9600", "3", date(2026, 12, 4), "best_effort"),  # 2012 R2
        ("10.0.22631", "1", date(2026, 12, 4), "best_effort"),  # Windows 11 23H2: a gap
        ("10.0.30000", "3", date(2026, 12, 4), "newer"),
    ],
)
@pytest.mark.parametrize("tid", IDS)
def test_version_status(tid: str, build: str, platform: str, today: date, want: str) -> None:
    t = _tpl(tid)
    v, _ = ver.parse_detected(build, "dotted")
    assert ver.version_status(t, v, today, t["support_phases"], {"platform": platform}) == want


# ------------------------------------------------------------------ queries through their kinds
SERVICES = [
    {"Name": "W32Time", "DisplayName": "Windows Time", "State": "Running", "StartMode": "Auto", "DelayedAutoStart": "false", "ProcessId": "120"},
    {"Name": "Spooler", "DisplayName": "Print Spooler", "State": "Stopped", "StartMode": "Auto", "DelayedAutoStart": "false", "ProcessId": "0"},
    {"Name": "BITS", "DisplayName": "Background Intelligent Transfer", "State": "Stopped", "StartMode": "Auto", "DelayedAutoStart": "true", "ProcessId": "0"},
    {"Name": "gupdate", "DisplayName": "Google Update", "State": "Stopped", "StartMode": "Auto", "DelayedAutoStart": "false", "ProcessId": "0"},
    {"Name": "MSSQLSERVER", "DisplayName": "SQL Server", "State": "Stopped", "StartMode": "Manual", "DelayedAutoStart": "false", "ProcessId": "0"},
]  # fmt: skip
ROWS: dict[str, list[dict[str, Any]]] = {
    "Win32_OperatingSystem": [{"Caption": "Microsoft Windows Server 2022 Standard", "Version": "10.0.20348", "BuildNumber": "20348",
                               "ProductType": "3", "LastBootUpTime": "20261201080000.500000+000", "TotalVisibleMemorySize": "16777216",
                               "FreePhysicalMemory": "4194304", "NumberOfProcesses": "142"}],
    "Win32_PerfFormattedData_PerfOS_Processor": [{"Name": "_Total", "PercentProcessorTime": "12"}],
    "Win32_PerfFormattedData_PerfOS_Memory": [{"Name": None, "PagesPersec": "3", "AvailableMBytes": "4096", "CommittedBytes": "8589934592", "CommitLimit": "17179869184"}],
    "Win32_Volume": [{"DeviceID": "\\\\?\\Volume{0f1e2d3c-0000-0000-0000-000000000001}\\", "Name": "C:\\", "Label": "System", "FileSystem": "NTFS",
                      "Capacity": "107374182400", "FreeSpace": "21474836480"}],
    "Win32_Service": SERVICES,
    "Win32_PerfFormattedData_Tcpip_NetworkInterface": [{"Name": "Intel[R] Ethernet Connection", "BytesTotalPersec": "1500", "CurrentBandwidth": "1000000000",
                                                        "PacketsReceivedErrors": "0", "PacketsOutboundErrors": "0"}],
    "Win32_NetworkAdapter": [{"Name": "Intel(R) Ethernet Connection", "NetConnectionID": "Ethernet", "Speed": "1000000000", "NetEnabled": "true"}],
    "Win32_Process": [{"Name": "sqlservr.exe", "ProcessId": "2210", "WorkingSetSize": "734003200", "HandleCount": "900", "ThreadCount": "60"}],
    "Win32_NTLogEvent": [{"RecordNumber": "77", "TimeWritten": "20261204090000.000000+000", "EventCode": "7031", "EventType": "1",
                          "SourceName": "Service Control Manager", "Message": "The Print Spooler service terminated unexpectedly."}],
}  # fmt: skip
REGISTRY_ANSWER = (
    '<p:{m}_OUTPUT xmlns:p="http://schemas.microsoft.com/wbem/wsman/1/wmi/root/default/StdRegProv">'
    "<p:ReturnValue>0</p:ReturnValue>{cells}</p:{m}_OUTPUT>"
)


def _handler(seen: list[str]) -> Any:
    from tests.test_infra_wsman import _reply

    def handle(action: str, text: str, _body: bytes) -> bytes:
        seen.append(text)
        if action == "EnumKey":
            return _reply(
                REGISTRY_ANSWER.format(
                    m="EnumKey",
                    cells="<p:sNames>Packages</p:sNames><p:sNames>RebootPending</p:sNames>",
                )
            )
        if action == "GetMultiStringValue":
            return _reply(REGISTRY_ANSWER.format(m="GetMultiStringValue", cells=""))
        cls = text.split(" FROM ", 1)[1].split(" ", 1)[0]
        return _items(*ROWS[cls])

    return handle


async def _run_all(tid: str, params: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    seen: list[str] = []
    s = FakeSession(Endpoint(_handler(seen)))
    out = {}
    for rq in _resolved(_tpl(tid), params):
        out[rq.query_id] = await kinds.get(rq.kind).execute(s, rq, ExecCtx())  # type: ignore[union-attr]
    return out, seen


async def test_windows_server_queries_and_rows() -> None:
    t = _tpl("windows_server")
    res, seen = await _run_all("windows_server", _defaults(t))
    assert {k: r.status for k, r in res.items()} == dict.fromkeys(res, "ok"), {
        k: r.message for k, r in res.items()
    }
    # every set / sensor field is in its query's rows
    for s in t["instance_sets"]:
        row = res[s["query"]].rows[0]
        for f in (s["key"], s["label"], *s["attributes"]):
            assert f in row, (s["id"], f)
    assert res["os"].rows[0]["ProductType"] == 3 and res["os"].rows[0]["Version"] == "10.0.20348"
    assert res["pending_reboot"].rows == [
        {"component_servicing": 1, "windows_update": 0, "file_rename_operations": 0, "pending": 1}
    ]
    sensors = {x["id"]: x for x in t["sensors"]}
    assert [c["key"] for c in sensors["pending_reboot"]["channels"]] == [
        "pending", "component_servicing", "windows_update", "file_rename_operations",
    ]  # fmt: skip
    assert sensors["pending_reboot"]["channels"][0]["primary"] is True
    assert sensors["pending_reboot"]["channels"][0]["warning_max"] == 0
    assert "uptime" in sensors and sensors["uptime"].get("availability") is True
    assert res["eventlog_system"].cursor == {"log": "System", "record": 77}
    assert any("FROM Win32_Volume WHERE DriveType = 3" in x for x in seen)
    assert not any("CommandLine" in x or "ExecutablePath" in x for x in seen)


def test_services_auto_add_exclude_and_rollup() -> None:
    t = _tpl("windows_server")
    params = _defaults(t, critical_services=["MSSQLSERVER"])
    s = schema2.substitute_refs(
        next(x for x in t["instance_sets"] if x["id"] == "services"), params
    )
    from netmon.infra.winrm.run import value

    rows = [{k: value(v) for k, v in r.items()} for r in SERVICES]
    added = [r["Name"] for r in rows if rules.auto_add_matches(s["auto_add"], s["exclude"], r)]
    assert added == ["W32Time", "Spooler", "MSSQLSERVER"]  # BITS is delayed, gupdate excluded
    roll = schema2.substitute_refs(
        next(x for x in t["rollups"] if x["id"] == "auto_stopped"), params
    )
    where = roll["channels"][0]["compute"]["where"]
    counted = [r["Name"] for r in rows if rules.rules_match_all(where, {**r, "key": r["Name"]})]
    assert counted == ["Spooler"]


async def test_app_generic_params_reach_the_wql() -> None:
    t = _tpl("windows_app_generic")
    params = _defaults(t, services=["MSSQLSERVER", "SQLSERVERAGENT"], processes=["sqlservr.exe"],
                       event_logs=[{"id": "sql", "log": "Application", "sources": ["MSSQLSERVER"], "event_ids": ["17053", "823"],
                                    "types": ["error", "warning"]}],
                       counters=[{"id": "cpu", "label": "CPU", "provider": "PerfOS", "object": "Processor",
                                  "counter": "PercentProcessorTime", "instances": "total", "unit": "%"}])  # fmt: skip
    res, seen = await _run_all("windows_app_generic", params)
    assert {k: r.status for k, r in res.items()} == dict.fromkeys(res, "ok")
    assert set(res) == {"os", "services", "processes", "counter__cpu", "eventlog__sql"}
    assert res["counter__cpu"].rows == [{"Name": "_Total", "value": 12}]
    assert any(
        x.endswith(
            'PercentProcessorTime FROM Win32_PerfFormattedData_PerfOS_Processor WHERE Name = "_Total"'
        )
        for x in seen
    ), seen
    assert any(
        x.endswith('FROM Win32_Service WHERE (Name = "MSSQLSERVER" OR Name = "SQLSERVERAGENT")')
        for x in seen
    )
    assert any(x.endswith('FROM Win32_Process WHERE (Name = "sqlservr.exe")') for x in seen)
    ev = next(x for x in seen if "Win32_NTLogEvent" in x)
    assert '(EventCode = 823 OR EventCode = 17053) AND (SourceName = "MSSQLSERVER")' in ev
    # a pattern instead of names: never sent, filtered here
    res, seen = await _run_all("windows_app_generic", _defaults(t, service_regex="^(W32|Spool)"))
    assert [r["Name"] for r in res["services"].rows] == ["W32Time", "Spooler"]
    assert not any("W32" in x for x in seen)
    # nothing chosen: no service / process query reaches the server
    res, seen = await _run_all("windows_app_generic", _defaults(t))
    assert res["services"].rows == [] and res["processes"].rows == []
    assert not any("Win32_Service" in x or "Win32_Process" in x for x in seen)


async def test_bad_param_values_fail_the_query_not_the_binding() -> None:
    t = _tpl("windows_app_generic")
    res, _ = await _run_all(
        "windows_app_generic",
        _defaults(t, services=["a\x01b"], service_regex="(a)\\1",
                  event_logs=[{"id": "app", "log": "Application", "sources": [], "event_ids": ["70000"], "types": ["error"]}]),
    )  # fmt: skip
    assert res["services"].status == "error" and res["eventlog__app"].status == "error"
    assert res["eventlog__app"].message == "invalid event id: 70000"
    assert res["os"].status == "ok"


def test_kind_param_fields() -> None:
    v = kinds.validate_query_fields(
        "service_state", {"names": {"param": "s"}, "name_regex": {"param": "r"}}, "q"
    )
    assert v.param_fields == (("names", "s", ("string_list",)), ("name_regex", "r", ("string",)))
    v = kinds.validate_query_fields("process", {"names": {"param": "p"}}, "q")
    assert v.param_fields == (("names", "p", ("string_list",)),)
    v = kinds.validate_query_fields(
        "event_log",
        {"log": "Application", "sources": {"param": "s"}, "event_ids": {"param": "i"}},
        "q",
    )
    assert v.param_fields == (
        ("event_ids", "i", ("string_list",)),
        ("sources", "s", ("string_list",)),
    )
    assert kinds.get("service_state").describe({"names": {"param": "services"}}) == (  # type: ignore[union-attr]
        "Windows services: the services named in parameter services (name, state, start mode)"
    )
    with pytest.raises(kinds.KindFieldError, match="names or name_regex, not both"):
        kinds.validate_query_fields("service_state", {"names": ["a"], "name_regex": "b"}, "q")  # fmt: skip


# ------------------------------------------------------------------ against the simulator
SIM_VERSIONS = {
    "2012r2": "best_effort",
    "2016": "supported",
    "2019": "supported",
    "2022": "supported",
    "2025": "supported",
    "win11": "best_effort",
}


@pytest.fixture
def sim_factory(request: pytest.FixtureRequest) -> Any:
    try:
        return request.getfixturevalue("winrm_sim_factory")
    except pytest.FixtureLookupError:
        pytest.skip("the WS-Man simulator fixtures (S3-Q0) are not registered yet")


@pytest.mark.parametrize("version", list(SIM_VERSIONS))
async def test_every_query_against_the_simulator(sim_factory: Any, version: str) -> None:
    from urllib.parse import urlsplit

    from netmon.infra.winrm.session import WinrmSession

    sim = sim_factory(version=version)
    port = urlsplit(sim.https_url).port
    secret = {
        "auth": "basic",
        "username": sim.username(),
        "password": sim.password,
        "port": port,
        "ca_pem": sim.ca_pem,
    }
    s = WinrmSession()
    await s.open(DeviceRef(1, "srv", sim.host), secret)
    try:
        for tid in IDS:
            t = _tpl(tid)
            params = _defaults(t)
            if tid == "windows_app_generic":
                params.update(services=["W32Time"], processes=["lsass.exe"])
            for rq in _resolved(t, params):
                res = await kinds.get(rq.kind).execute(s, rq, ExecCtx())  # type: ignore[union-attr]
                assert res.status == "ok", (tid, rq.query_id, res.message)
                if tid == "windows_server" and rq.query_id == "os":
                    row = res.rows[0]
                    v, _ = ver.parse_detected(row["Version"], "dotted")
                    st = ver.version_status(
                        t,
                        v,
                        date(2026, 12, 4),
                        t["support_phases"],
                        {"platform": str(row["ProductType"])},
                    )
                    assert st == SIM_VERSIONS[version], (
                        version,
                        row["Version"],
                        row["ProductType"],
                    )
    finally:
        await s.close()
    log = sim.log()
    assert {e.get("op") for e in log} <= {"enumerate", "pull", "release", "invoke"}, {
        e.get("op") for e in log
    }
    assert {e["wmi_method"] for e in log if e.get("op") == "invoke"} <= {
        "EnumKey",
        "GetMultiStringValue",
    }


# ------------------------------------------------------------------ dashboards copy
@requires_db
@pytest.mark.parametrize(
    ("tid", "dash"), [("windows_server", "server"), ("windows_app_generic", "app")]
)
async def test_dashboards_copy(rt: Any, admin: Any, tid: str, dash: str) -> None:
    rt.features.values["infra_servers"] = True
    rt.features.values["dashboards"] = True
    try:
        r = await admin.get(f"/api/device-templates/{tid}/dashboards")
        assert r.status_code == 200, r.text
        assert [d["id"] for d in r.json()["items"]] == [dash]
        r = await admin.post(
            f"/api/device-templates/{tid}/dashboards/{dash}/copy",
            json={"owner": {"kind": "personal"}},
        )
        assert r.status_code == 201, r.text
        r = await admin.post(f"/api/dashboards/{r.json()['id']}/data", json={"variables": {}})
        assert r.status_code == 200, r.text
    finally:
        rt.features.values.pop("infra_servers", None)
        rt.features.values.pop("dashboards", None)


# ------------------------------------------------------------------ [infra-S4] S4-04 cluster member hint
def _ws_v1() -> dict[str, Any]:
    # windows_server v1 as shipped before S4-04 (kept as a fixture: CI clones are shallow and the
    # history is rewritten at the merge, so never `git show` an old revision in a test)
    return _ws_previous(1)


def _ws_previous(v: int) -> dict[str, Any]:
    """windows_server as shipped at version `v` (v1: before S4-04; v2: before the owner's
    Server 2025 + Exchange bind preview, [win-preview])."""
    f = (
        Path(__file__).resolve().parent
        / f"fixtures/templates_infra/previous/windows_server-v{v}.yaml"
    )
    return load(yaml.safe_load(f.read_text(encoding="utf-8")), "shipped")


def test_cluster_probe_and_fact_declaration() -> None:
    t = _tpl("windows_server")
    assert t["version"] == 3  # [win-preview] v3: the perf queries' cold-start timeout
    assert t["facts"] == [{"fact": "cluster_member", "query": "cluster_probe", "op": "rows"}]
    q = next(x for x in t["queries"] if x["id"] == "cluster_probe")
    assert (q["variants"][0]["kind"], q["variants"][0]["fields"]["names"], q["interval_s"]) == (
        "service_state",
        ["ClusSvc"],
        3600,
    )


@pytest.mark.parametrize(
    ("services", "want"), [(["ClusSvc"], True), ([], False)], ids=["node", "standalone"]
)
async def test_cluster_member_fact_on_node_and_standalone(services: list[str], want: bool) -> None:
    from netmon.infra.bindings import facts

    def handle(_action: str, text: str, _body: bytes) -> bytes:
        assert 'Name = "ClusSvc"' in text
        rows = [
            {
                "Name": n,
                "DisplayName": "Cluster Service",
                "State": "Running",
                "StartMode": "Auto",
                "DelayedAutoStart": "false",
                "ProcessId": "1400",
            }
            for n in services
        ]
        return _items(*rows)

    t = _tpl("windows_server")
    rq = next(r for r in _resolved(t, _defaults(t)) if r.query_id == "cluster_probe")
    res = await kinds.get(rq.kind).execute(FakeSession(Endpoint(handle)), rq, ExecCtx())  # type: ignore[union-attr]
    assert res.status == "ok"
    prev = {"platform": "3", "edition": "Microsoft Windows Server 2022 Standard"}
    assert facts.facts_from(t["facts"], {"cluster_probe": res}, prev) == {
        **prev,
        "cluster_member": want,
    }


def test_upgrade_preview_only_adds() -> None:
    from types import SimpleNamespace

    from netmon.infra.bindings import resolve, upgrade

    v1 = _ws_v1()
    assert v1["version"] == 1 and "facts" not in v1
    b = SimpleNamespace(
        id=1,
        resolved=resolve.resolve(v1, _defaults(v1)),
        params=_defaults(v1),
        template_version=1,
        upgrade=None,
    )
    # S4-04's own upgrade (v1 → v2, the fixture of v2): only adds
    pv, snap = upgrade.preview(b, [], _ws_previous(2))
    assert pv["only_adds"] is True, pv
    assert pv["queries_changed"] == [{"id": "cluster_probe", "change": "added"}]
    assert pv["sensors_added"] == [] and pv["sensors_unfed"] == []
    assert snap["facts"] == [{"fact": "cluster_member", "query": "cluster_probe", "op": "rows"}]
    assert "facts" not in b.resolved and "members" not in b.resolved  # v1: unchanged shape


def _binding_at(t: dict[str, Any]) -> Any:
    from types import SimpleNamespace

    from netmon.infra.bindings import resolve

    return SimpleNamespace(
        id=1,
        resolved=resolve.resolve(t, _defaults(t)),
        params=_defaults(t),
        template_version=t["version"],
        upgrade=None,
    )


def test_upgrade_v2_to_v3_perf_timeouts() -> None:
    """[win-preview] finding 1: v3 gives the perf_counter queries 60 s (the WMI performance
    provider's cold start). A changed query is not an "only adds" upgrade: an existing binding
    gets the new timeouts when its upgrade is applied (never automatically)."""
    from netmon.infra.bindings import upgrade

    v2 = _ws_previous(2)
    assert v2["version"] == 2
    old_t = {q["id"]: q["timeout_s"] for q in v2["queries"]}
    assert (old_t["cpu"], old_t["memory_perf"], old_t["nics"]) == (30, 30, 60)
    pv, snap = upgrade.preview(_binding_at(v2), [], _tpl("windows_server"))
    assert (pv["from_version"], pv["to_version"]) == (2, 3)
    assert {"id": "cpu", "change": "changed"} in pv["queries_changed"]
    assert {"id": "memory_perf", "change": "changed"} in pv["queries_changed"]
    assert pv["only_adds"] is False
    assert pv["sensors_unfed"] == [] and pv["thresholds_changed"] == []
    new_t = {q["id"]: q["timeout_s"] for q in snap["queries"]}
    assert (new_t["cpu"], new_t["memory_perf"], new_t["nics"]) == (60, 60, 60)
    # finding 4: a new boolean param (default off: no value needed) and the volumes set changed
    assert [p["key"] for p in pv["params_added"]] == ["include_volumes_without_letter"]
    added = pv["params_added"][0]
    assert (added["type"], added["default"], added["needs_value"]) == ("boolean", False, False)
    assert pv["sets_changed"] == ["volumes"] and pv["sets_added"] == []
    vol = next(s for s in snap["instance_sets"] if s["id"] == "volumes")
    # the snapshot holds plain rules: the gate is resolved (off → the rule is in, without `unless`)
    assert vol["exclude"] == [{"field": "Name", "op": "prefix", "value": "\\\\?\\Volume{"}]
    assert [a["label"]["en"] for a in vol["label_alt"]] == [
        "{Label} ({Capacity:size})",
        "without a letter ({Capacity:size})",
    ]
    assert vol["key"] == "DeviceID"  # history stays keyed by the volume GUID path
