"""[infra-S7] S7-Q0 / Q1 / Q2 — the SharePoint data of the simulators answers the S7 templates'
reads (architecture § IT.12.4 / IT.12.6 – IT.12.8 / IT.12.13). No database.

- one synthetic farm model (tests/sim/winrm/sharepoint/farm.py) feeds the WS-Man overlays, the
  HTTP mock's sites and the TDS fixtures; every generator's committed output is current;
- WS-Man (`--sharepoint SERVER`): the `registry.sharepoint_setup` values per version, services,
  APPPOOLWAS / W3SVC / ASPNET / the guessed SharePoint counter class, Application records,
  `CIM_DataFile`; the registry-read log; a `dsn` read is answered **and** a violation; the
  `secure_denied` ACL profile; nothing changes without the option;
- HTTP mock: listeners per server + load balancer on one port, SNI / Host routing, the four
  certificate variants, 200 / 302 / 401 / 503 with the version's headers, the log (method, SNI,
  Host, Authorization presence) and its violations, the faults;
- TDS: each SharePoint instance answers every `mssql_instance` query in master context with no
  violation; the `content_dbs` row filter over its `databases` rows (the foreign view itself,
  S7-05, is not built yet); a context outside master / msdb is a violation.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import json
import re
import socket
import ssl
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from netmon.infra.collector.interface import DeviceRef, ExecCtx, ResolvedQuery
from netmon.infra.winrm import wql, wsman
from netmon.util import egress
from tests.conftest_sharepoint import SharePointHttp, sharepoint_farm_model, sharepoint_tds
from tests.conftest_tds import mssql_catalog
from tests.conftest_winrm import WinrmSim

REPO = Path(__file__).resolve().parents[2]
SIM = REPO / "tests" / "sim"
F = sharepoint_farm_model()
HKLM = 0x80000002
L = wsman.Limits(max_elements=50)
APPPOOL_RAW = "Win32_PerfRawData_APPPOOLCountersProvider_APPPOOLWAS"
APPPOOL_FMT = "Win32_PerfFormattedData_APPPOOLCountersProvider_APPPOOLWAS"
W3SVC = "Win32_PerfFormattedData_W3SVC_WebService"
ASPNET = "Win32_PerfFormattedData_ASPNET_ASPNET"
SPF = "Win32_PerfFormattedData_SharePointFoundation_SharePointFoundation"
SP_SOURCES = (
    "SharePoint Foundation",
    "SharePoint Server",
    "SharePoint Server Search",
    "SharePoint Foundation Search",
    "Office Server Search",
)
CONTENT_PATTERN = "(?i)content"  # sharepoint_farm `content_db_pattern` default (owner item 33)


def _overlay(server: str) -> dict[str, Any]:
    s = F.server(server)
    return dict(
        json.loads((SIM / "winrm" / "sharepoint" / s.version / f"{server}.json").read_text("utf-8"))
    )


# ------------------------------------------------------------------ generators / model
@pytest.mark.parametrize(
    "script",
    [
        "tests/sim/winrm/sharepoint/build_overlays.py",
        "tests/sim/winrm/sharepoint/build_http.py",
        "tests/sim/tds/build_sharepoint.py",
    ],
)
def test_generated_fixtures_are_current(script: str) -> None:
    r = subprocess.run(
        [sys.executable, str(REPO / script), "--check"], capture_output=True, text=True
    )
    assert r.returncode == 0, r.stderr


def test_fixtures_are_synthetic() -> None:
    files = sorted((SIM / "winrm" / "sharepoint").glob("*/*.json"))
    files += [SIM / "winrm" / "sharepoint" / "http_sites.json"]
    files += sorted((SIM / "tds" / "fixtures").glob("sharepoint_*.json"))
    assert len(files) == 11
    for p in files:
        t = p.read_text(encoding="utf-8")
        assert "SYNTHETIC" in t, p
        assert not re.findall(r"\b\d{1,3}(?:\.\d{1,3}){3}\b", t), p  # no address in the data
        # the only password is the per-run placeholder of the dsn
        for m in re.finditer(r"Password=([^;\"]*)", t):
            assert m.group(1) == "{dsn_password}", p


def test_one_farm_model_feeds_every_fixture() -> None:
    se = F.farm("QA-SPFARM-SE")
    assert [s.name for s in se.servers] == ["QA-SPSE-01", "QA-SPSE-02", "QA-SPSE-03"]
    ids = {}
    for s in F.servers():
        ov = _overlay(s.name)
        cfg = ov["registry"][F.CONFIGDB_KEY]["values"]["Id"]["value"]
        ids[s.name] = cfg.strip("{}").lower()  # the catalog's normalisation (IT.12.4)
        assert ov["farm_id"] == F.farm_of(s).farm_id == ids[s.name]
        assert ov["os_fixture"] == F.VERSIONS[s.version]["os_fixture"]
    # a three-server farm, a two-server farm and one server of another farm (same version)
    assert len({ids[n] for n in ("QA-SPSE-01", "QA-SPSE-02", "QA-SPSE-03")}) == 1
    assert ids["QA-SPSE-11"] != ids["QA-SPSE-01"]
    assert ids["QA-SP19-01"] == ids["QA-SP19-02"]
    assert _overlay("QA-SP19-01")["registry"][F.CONFIGDB_KEY]["values"]["Id"]["value"].startswith(
        "{"
    )
    sites = json.loads((SIM / "winrm" / "sharepoint" / "http_sites.json").read_text("utf-8"))
    for fm in F.FARMS:
        doc = sites["farms"][fm.name]
        assert doc["farm_id"] == fm.farm_id and list(doc["servers"]) == [s.name for s in fm.servers]
        assert set(doc["vhosts"]) == {w.host for w in fm.web_apps}
        if fm.sql_instance:
            tds = sharepoint_tds(fm.version)
            assert tds["farm"] == fm.name and tds["content_dbs"] == fm.content_dbs()
            # every web application's content database is on the farm's instance
            assert {w.content_db for w in fm.web_apps} <= set(tds["content_dbs"])


# ------------------------------------------------------------------ WS-Man
async def _wsman(sim: WinrmSim, fn: Callable[[Any], Any], profile: str = "nonadmin") -> Any:
    h = httpx.AsyncClient(verify=sim.ssl_context(), trust_env=False, follow_redirects=False)
    c = wsman.WsmanClient(
        h, sim.https_url, httpx.BasicAuth(sim.username(profile), sim.password), [sim.password]
    )
    try:
        return await fn(c)
    finally:
        await h.aclose()


def _run(sim: WinrmSim, fn: Callable[[Any], Any], profile: str = "nonadmin") -> Any:
    return asyncio.run(_wsman(sim, fn, profile))


def _reg(
    sim: WinrmSim, method: str, key: str, value: str | None = None, profile: str = "nonadmin"
) -> dict[str, Any]:
    args: dict[str, Any] = {"hDefKey": HKLM, "sSubKeyName": key}
    if value is not None:
        args["sValueName"] = value
    return dict(
        _run(sim, lambda c: c.invoke("root/default", "StdRegProv", method, args, L), profile)
    )


def _rows(
    sim: WinrmSim, cls: str, props: list[str], where: list[dict[str, Any]] | None = None
) -> list[dict[str, Any]]:
    rows, _ = _run(sim, lambda c: c.enumerate("root/cimv2", wql.select(cls, props, where or []), L))
    return list(rows)


@pytest.mark.parametrize(
    ("server", "cache_service"),
    [
        ("QA-SPSE-01", "SPCache"),
        ("QA-SP19-02", "AppFabricCachingService"),
        ("QA-SP16-01", "AppFabricCachingService"),
    ],
)
def test_wsman_sharepoint_server_reads(
    winrm_sim_factory: Callable[..., WinrmSim], server: str, cache_service: str
) -> None:
    s = F.server(server)
    fm = F.farm_of(s)
    sim = winrm_sim_factory(version=F.VERSIONS[s.version]["os_fixture"], sharepoint=server)
    assert sim.info["sharepoint"] == {
        "server": server,
        "fqdn": s.fqdn,
        "version": s.version,
        "build": F.VERSIONS[s.version]["build"],
        "role": s.role,
        "farm": fm.name,
        "farm_id": fm.farm_id,
        "acl": None,
    }
    sim.clear_log()
    # registry.sharepoint_setup: the three values (IT.12.4)
    out = _reg(sim, "GetStringValue", F.SP_KEY, "Version")
    assert (out["ReturnValue"], out["sValue"]) == ("0", F.VERSIONS[s.version]["build"])
    out = _reg(sim, "GetStringValue", F.WSS_KEY, "ServerRole")
    assert out["sValue"] == s.role
    out = _reg(sim, "GetStringValue", F.CONFIGDB_KEY, "Id")
    assert out["sValue"].strip("{}").lower() == fm.farm_id
    assert _reg(sim, "EnumKey", F.WSE_KEY)["sNames"] in ("16.0", ["16.0"])
    assert sim.registry_reads() == [
        (F.SP_KEY, "Version"),
        (F.WSS_KEY, "ServerRole"),
        (F.CONFIGDB_KEY, "Id"),
        (F.WSE_KEY, None),
    ]
    assert sim.violations() == []  # `dsn` was not asked for
    # services (service_state)
    svc = {r["Name"]: r for r in _rows(sim, "Win32_Service", ["Name", "State", "StartMode"])}
    for name in (
        "SPTimerV4",
        "SPAdminV4",
        "SPTraceV4",
        "SPWriterV4",
        "SPSearchHostController",
        "OSearch16",
        "W3SVC",
        "WAS",
        "IISADMIN",
        "c2wts",
        cache_service,
    ):
        assert name in svc, name
    assert ("SPUserCodeV4" in svc) is (s.version != "se")
    assert svc["SPTimerV4"]["State"] == "Running" and "W32Time" in svc  # OS fixture kept
    # IIS pools (perf_counter raw: true) and sites, ASP.NET, the guessed SharePoint class
    pools = _rows(
        sim,
        APPPOOL_RAW,
        [
            "Name",
            "CurrentApplicationPoolState",
            "CurrentApplicationPoolUptime",
            "TotalWorkerProcessFailures",
            "TotalApplicationPoolRecycles",
            "CurrentWorkerProcesses",
            "Timestamp_PerfTime",
            "Frequency_PerfTime",
        ],
    )
    by_pool = {r["Name"]: int(r["CurrentApplicationPoolState"]) for r in pools}
    assert by_pool["SharePoint Web Services Root"] == 5 and "_Total" in by_pool
    assert ("SharePoint Central Administration v4" in by_pool) is s.central_admin
    assert all(by_pool[f"SP-{w.id}"] in (3, 6) for w in fm.web_apps)
    assert {r["Name"] for r in _rows(sim, APPPOOL_FMT, ["Name"])} == set(by_pool)
    sites = {
        r["Name"]: r for r in _rows(sim, W3SVC, ["Name", "CurrentConnections", "ServiceUptime"])
    }
    assert int(sites["Default Web Site"]["ServiceUptime"]) == 0 and "_Total" in sites
    asp = _rows(
        sim,
        ASPNET,
        [
            "RequestsQueued",
            "RequestsRejected",
            "RequestWaitTime",
            "ApplicationRestarts",
            "WorkerProcessRestarts",
        ],
    )
    assert len(asp) == 1
    spf = _rows(sim, SPF, ["ExecutingTimePageRequest", "ExecutingSqlQueries", "ActiveThreads"])
    assert len(spf) == 1
    # CIM_DataFile: the fallback version read by exact name
    files = _rows(
        sim,
        "CIM_DataFile",
        ["Name", "Version"],
        [{"property": "Name", "op": "eq", "value": F.DLL_PATH}],
    )
    assert [r["Version"] for r in files] == [F.VERSIONS[s.version]["build"]]
    # Application log: SharePoint records with this server's name, next to the OS fixture's
    ev = _rows(
        sim,
        "Win32_NTLogEvent",
        ["RecordNumber", "SourceName", "EventType", "ComputerName"],
        [{"property": "Logfile", "op": "eq", "value": "Application"}],
    )
    sp = [r for r in ev if r["SourceName"] in SP_SOURCES]
    assert sp and all(r["ComputerName"] == server for r in sp)
    assert any(int(r["EventType"]) in (1, 2) for r in sp) and any(
        int(r["EventType"]) == 4 for r in sp
    )
    assert any(r["SourceName"] == "ASP.NET 4.0.30319.0" for r in ev)  # filtered by the source list
    nums = [int(r["RecordNumber"]) for r in ev]
    assert len(nums) == len(set(nums))
    assert sim.violations() == []


def test_wsman_failing_member(winrm_sim_factory: Callable[..., WinrmSim]) -> None:
    sim = winrm_sim_factory(version="2025", sharepoint="QA-SPSE-02")
    svc = {r["Name"]: r for r in _rows(sim, "Win32_Service", ["Name", "State", "StartMode"])}
    assert (svc["SPTimerV4"]["StartMode"], svc["SPTimerV4"]["State"]) == ("Auto", "Stopped")
    pools = {
        r["Name"]: r
        for r in _rows(
            sim, APPPOOL_RAW, ["Name", "CurrentApplicationPoolState", "TotalWorkerProcessFailures"]
        )
    }
    assert int(pools["SP-intranet"]["CurrentApplicationPoolState"]) == 6
    assert int(pools["SP-intranet"]["TotalWorkerProcessFailures"]) == 4
    asp = _rows(sim, ASPNET, ["RequestsQueued", "RequestsRejected"])[0]
    assert int(asp["RequestsRejected"]) == 3


def test_wsman_dsn_read_is_answered_and_a_violation(
    winrm_sim_factory: Callable[..., WinrmSim],
) -> None:
    sim = winrm_sim_factory(version="2025", sharepoint="QA-SPSE-01")
    out = _reg(sim, "GetStringValue", F.CONFIGDB_KEY, "dsn")
    dsn = out["sValue"]
    m = re.search(r"Password=([^;]+)", dsn)
    assert m and m.group(1).startswith(f"{F.LEAK_MARKER}-dsn-") and len(m.group(1)) > 25
    assert "{dsn_password}" not in dsn  # generated per run
    v = sim.violations()
    assert [(x["kind"], x["key"], x["value"], x["profile"]) for x in v] == [
        ("forbidden_value_read", F.CONFIGDB_KEY, "dsn", "nonadmin")
    ]
    assert sim.registry_reads()[-1] == (F.CONFIGDB_KEY, "dsn")
    assert [e for e in sim.log() if e.get("violation")][0]["reg_value"] == "dsn"
    assert m.group(1) not in json.dumps(sim.log())  # the request log never holds the value
    sim.clear_violations()
    assert sim.violations() == []
    # the value name is matched as the registry does (case-insensitive)
    _reg(sim, "GetStringValue", F.CONFIGDB_KEY.upper(), "DSN")
    assert len(sim.violations()) == 1


def test_wsman_secure_denied_profile(winrm_sim_factory: Callable[..., WinrmSim]) -> None:
    sim = winrm_sim_factory(version="2025", sharepoint="QA-SPSE-03", sharepoint_acl="secure_denied")
    assert sim.info["sharepoint"]["acl"] == "secure_denied"
    assert _reg(sim, "GetStringValue", F.SP_KEY, "Version")["ReturnValue"] == "0"
    assert _reg(sim, "GetStringValue", F.WSS_KEY, "ServerRole")["ReturnValue"] == "0"
    out = _reg(sim, "GetStringValue", F.CONFIGDB_KEY, "Id")
    assert (
        out["ReturnValue"] == "5" and out.get("sValue") is None
    )  # → farm_id null, farm_id_unreadable
    assert _reg(sim, "EnumKey", F.SECURE_KEY)["ReturnValue"] == "5"
    # the key's ACL (administrators / WSS_ADMIN_WPG): an administrator still reads it
    adm = _reg(sim, "GetStringValue", F.CONFIGDB_KEY, "Id", profile="domain_admin")
    assert adm["ReturnValue"] == "0" and adm["sValue"] == F.farm("QA-SPFARM-SE").farm_id


def test_wsman_without_sharepoint_is_unchanged(winrm_sim: WinrmSim) -> None:
    assert winrm_sim.info["sharepoint"] is None and winrm_sim.info["exchange"] is None
    out = _reg(winrm_sim, "GetStringValue", F.SP_KEY, "Version")
    assert out["ReturnValue"] == "2"  # no 16.0 key → not_present (2013 or not SharePoint)
    with pytest.raises(wsman.WsmanError) as e:
        _rows(winrm_sim, APPPOOL_RAW, ["Name"])
    assert "0x80041010" in str(e.value)
    assert winrm_sim.violations() == []


@pytest.mark.parametrize(
    ("args", "msg"),
    [
        (["--sharepoint-acl", "secure_denied"], "needs --sharepoint"),
        (["--sharepoint", "QA-NOPE-01"], "unknown server"),
        (["--sharepoint", "QA-SPSE-01", "--sharepoint-acl", "open_all"], "unknown profile"),
        (["--sharepoint", "QA-SPSE-01", "--exchange", "QA-EXSE-01"], "exclusive"),
    ],
)
def test_wsman_sharepoint_options_refused(args: list[str], msg: str) -> None:
    r = subprocess.run(
        [sys.executable, str(SIM / "winrm" / "server.py"), "--password-stdin", *args],
        input="",
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert r.returncode == 2 and msg in r.stderr, r.stderr


# ------------------------------------------------------------------ HTTP mock
def test_http_listeners_and_routing(sharepoint_http: SharePointHttp) -> None:
    sp = sharepoint_http
    fm = F.farm("QA-SPFARM-SE")
    assert sp.info["farm_id"] == fm.farm_id and sp.lb == "127.0.0.170"
    assert {k: v["address"] for k, v in sp.info["listeners"].items()} == {
        "lb": "127.0.0.170",
        "QA-SPSE-01": "127.0.0.171",
        "QA-SPSE-02": "127.0.0.172",
        "QA-SPSE-03": "127.0.0.173",
    }
    # through the load balancer: each site's default answer
    st, h, _ = sp.get("lb", "intranet.example.test")
    assert st == 401 and h["www-authenticate"] == ["Negotiate", "NTLM"]
    assert h["x-sharepointhealthscore"] == ["0"] and h["microsoftsharepointteamservices"] == [
        "16.0.0.20326"
    ]
    assert h["sprequestduration"] == ["12"] and h["server"] == ["Microsoft-IIS/10.0"]
    assert h["set-cookie"][0].startswith(f"SPSessionQA={F.LEAK_MARKER}-cookie-")
    st, h, _ = sp.get("lb", "my.example.test")
    assert st == 302 and h["location"] == ["/_layouts/15/Authenticate.aspx?Source=%2F"]
    st, _, body = sp.get("lb", "portal.example.test", verify=False)
    assert st == 200 and b"Welcome to the QA portal" in body
    st, _, _ = sp.get("lb", "teams.example.test", scheme="http")
    assert st == 401
    # on each member: the per-server answers (QA-SPSE-02 throttling / down)
    st, h, _ = sp.get("QA-SPSE-02", "intranet.example.test")
    assert st == 503 and h["x-sharepointhealthscore"] == ["10"]
    assert sp.get("QA-SPSE-01", "intranet.example.test")[0] == 401
    st, h, _ = sp.get("QA-SPSE-01", "teams.example.test", scheme="http")
    assert h["x-sharepointhealthscore"] == ["3"] and h["sprequestduration"] == ["40"]
    # unknown host, or a site on the other scheme → HTTP.sys's invalid hostname
    assert sp.get("lb", "nope.example.test", verify=False)[0] == 400
    assert sp.get("lb", "intranet.example.test", scheme="http")[0] == 400
    log = sp.requests()
    assert [(e["listener"], e["sni"], e["host"], e["status"]) for e in log[:2]] == [
        ("lb", "intranet.example.test", "intranet.example.test", 401),
        ("lb", "my.example.test", "my.example.test", 302),
    ]
    http_e = next(e for e in log if e["scheme"] == "http")
    assert http_e["sni"] is None and http_e["host"] == "teams.example.test"
    assert all(e["authorization"] is False and e["method"] == "GET" for e in log)
    assert sp.violations() == []
    sp.clear_log()
    assert sp.log() == []


def test_http_certificates_per_vhost(sharepoint_http: SharePointHttp) -> None:
    sp = sharepoint_http

    def handshake(vhost: str, verify: bool = True) -> bytes:
        ctx = sp.ssl_context()
        if not verify:
            ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
        with socket.create_connection((sp.address("QA-SPSE-01"), sp.port), timeout=10) as raw:
            with ctx.wrap_socket(raw, server_hostname=vhost) as s:
                der = s.getpeercert(binary_form=True)
                assert der is not None
                return der

    der = handshake("intranet.example.test")
    assert (
        hashlib.sha256(der).hexdigest() == sp.info["vhosts"]["intranet.example.test"]["cert_sha256"]
    )
    from cryptography import x509

    exp = x509.load_der_x509_certificate(handshake("my.example.test"))
    left = exp.not_valid_after_utc - dt.datetime.now(dt.UTC)
    assert dt.timedelta(days=9) < left <= dt.timedelta(days=10)
    with pytest.raises(ssl.SSLCertVerificationError, match="Hostname mismatch"):
        handshake("portal.example.test")
    wrong = x509.load_der_x509_certificate(handshake("portal.example.test", verify=False))
    assert wrong.extensions.get_extension_for_class(
        x509.SubjectAlternativeName
    ).value.get_values_for_type(x509.DNSName) == ["www.example.test"]
    with pytest.raises(ssl.SSLCertVerificationError, match="self-signed"):
        handshake("legacy.example.test")
    deadline = time.monotonic() + 5  # the mock logs a failed handshake after the client returns
    while True:
        failed = [e for e in sp.log() if e.get("stage") == "tls_failed"]
        if len(failed) >= 2 or time.monotonic() > deadline:
            break
        time.sleep(0.05)
    assert [e["sni"] for e in failed] == ["portal.example.test", "legacy.example.test"]
    # no SNI / an unknown name: the default certificate (names the servers and the load balancer)
    dflt = x509.load_der_x509_certificate(handshake("unknown.example.test", verify=False))
    names = dflt.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert "qa-spse-01.example.test" in names.get_values_for_type(x509.DNSName)


def test_http_violations(sharepoint_http: SharePointHttp) -> None:
    sp = sharepoint_http
    sp.get("lb", "intranet.example.test", headers={"Authorization": "Negotiate QUFBQQ=="})
    sp.get("lb", "intranet.example.test", headers={"Cookie": "SPSessionQA=x"})
    sp.get("lb", "intranet.example.test", method="POST")
    sp.get("lb", "my.example.test", "/_layouts/15/Authenticate.aspx?Source=%2F")
    v = sp.violations()
    assert [x["kind"] for x in v] == ["authorization", "cookie", "method", "redirect_followed"]
    assert all(x["host"] for x in v)
    log = sp.requests()
    assert [e["authorization"] for e in log] == [True, False, False, False]
    assert "QUFBQQ" not in json.dumps(sp.log())  # presence only, never the value


def test_http_faults(sharepoint_http: SharePointHttp) -> None:
    sp = sharepoint_http
    sp.set_faults(
        {
            "fault": "status",
            "listener": "QA-SPSE-03",
            "vhost": "intranet.example.test",
            "status": 503,
            "health": 9,
            "times": 1,
        }
    )
    st, h, _ = sp.get("QA-SPSE-03", "intranet.example.test")
    assert st == 503 and h["x-sharepointhealthscore"] == ["9"]
    assert sp.get("QA-SPSE-03", "intranet.example.test")[0] == 401  # once only
    sp.set_faults({"fault": "slow", "listener": "lb", "seconds": 0.6})
    t0 = time.monotonic()
    assert sp.get("lb", "intranet.example.test")[0] == 401
    assert time.monotonic() - t0 >= 0.6
    sp.set_faults({"fault": "reset", "listener": "QA-SPSE-01"})
    with pytest.raises((ConnectionResetError, ssl.SSLError, OSError)):
        sp.get("QA-SPSE-01", "intranet.example.test")
    sp.set_faults({"fault": "refuse", "listener": "QA-SPSE-02"})
    with pytest.raises(ConnectionRefusedError):
        sp.get("QA-SPSE-02", "intranet.example.test")
    assert sp.get("QA-SPSE-01", "intranet.example.test")[0] == 401  # reset fault replaced
    sp.clear_faults()
    assert sp.get("QA-SPSE-02", "intranet.example.test")[0] == 503  # listening again
    sp.set_faults({"fault": "cert", "vhost": "intranet.example.test", "variant": "expired"})
    with pytest.raises(ssl.SSLCertVerificationError, match="expired"):
        sp.get("lb", "intranet.example.test")
    deadline = time.monotonic() + 5
    while True:
        stages = [e.get("stage") for e in sp.log() if e.get("stage")]
        if {"reset", "refused", "tls_failed"} <= set(stages) or time.monotonic() > deadline:
            break
        time.sleep(0.05)
    assert {"reset", "refused", "tls_failed"} <= set(stages)
    with pytest.raises(Exception, match="400"):
        sp.set_faults({"fault": "explode"})


@pytest.mark.parametrize(
    ("farm", "vhost", "scheme", "team", "health"),
    [
        ("QA-SPFARM-19", "intranet19.example.test", "https", "16.0.0.10417", ["0"]),
        ("QA-SPFARM-16", "intranet16.example.test", "http", "16.0.0.5565", None),
        ("QA-SPFARM-SE2", "other.example.test", "https", "16.0.0.20326", ["0"]),
    ],
)
def test_http_versions_and_single_server_farms(
    sharepoint_http_factory: Callable[..., SharePointHttp],
    farm: str,
    vhost: str,
    scheme: str,
    team: str,
    health: list[str] | None,
) -> None:
    sp = sharepoint_http_factory(farm=farm)
    fm = F.farm(farm)
    listener = "lb" if fm.lb else fm.servers[0].name
    assert (sp.lb is None) is (fm.lb is None)
    st, h, _ = sp.get(listener, vhost, scheme=scheme)
    assert st == 401 and h["microsoftsharepointteamservices"] == [team]
    assert h.get("x-sharepointhealthscore") == health  # 2016 (synthetic): only with a 200


def test_httpx_sni_hostname_reaches_the_vhost(sharepoint_http: SharePointHttp) -> None:
    """Evidence for IT.12.15-7 / S7-D1 (informative): httpx 0.29 with a request to the checked
    address, `Host` = vhost and the `sni_hostname` extension sends the vhost as SNI and checks
    the certificate against it — on a NEW connection only: the pool is keyed by the URL's origin,
    so a second vhost on the same address reuses the first vhost's TLS connection (its SNI and
    its already-checked certificate). The S7 `http_get.vhost` client must not pool across vhosts."""
    sp = sharepoint_http
    url = f"https://{sp.address('QA-SPSE-01')}:{sp.port}/"

    def client() -> httpx.Client:
        return httpx.Client(verify=sp.ssl_context(), trust_env=False, follow_redirects=False)

    with client() as c:
        r = c.get(
            url,
            headers={"Host": "intranet.example.test"},
            extensions={"sni_hostname": "intranet.example.test"},
        )
        assert r.status_code == 401
        # pooled: the wrong-name certificate of portal is never checked, SNI stays intranet
        r = c.get(
            url,
            headers={"Host": "portal.example.test"},
            extensions={"sni_hostname": "portal.example.test"},
        )
        assert r.status_code == 200
    with client() as c, pytest.raises(httpx.ConnectError, match="Hostname mismatch"):
        c.get(
            url,
            headers={"Host": "portal.example.test"},
            extensions={"sni_hostname": "portal.example.test"},
        )
    deadline = time.monotonic() + 5
    while True:
        got = [(e["sni"], e.get("host")) for e in sp.log() if e["listener"] == "QA-SPSE-01"]
        if len(got) >= 3 or time.monotonic() > deadline:
            break
        time.sleep(0.05)
    assert got == [
        ("intranet.example.test", "intranet.example.test"),
        ("intranet.example.test", "portal.example.test"),  # the pooled request
        ("portal.example.test", None),  # tls_failed entry: the fresh connection's handshake
    ]
    assert all(not e.get("authorization") for e in sp.log())


async def test_http_get_vhost_never_pools_across_vhosts(sharepoint_http: SharePointHttp) -> None:
    """[infra-S7] S7-01 fix of the finding above: `http_get` with a vhost uses a client of its
    own per request, so on one session the second vhost (portal, a wrong-name certificate)
    gets its own handshake and fails the name check — reported, no GET sent; the first and a
    third request (intranet again) are fine."""
    from netmon.infra.kinds import http_get

    sp = sharepoint_http
    sp.clear_log()
    egress.override_loopback(True)
    s = http_get.HttpSession()
    await s.open(DeviceRef(1, "sp1", sp.address("QA-SPSE-01")), {"ca_pem": sp.ca_pem})
    out = []
    try:
        for vhost in ("intranet.example.test", "portal.example.test", "intranet.example.test"):
            score = {"field": "score", "header": "X-SharePointHealthScore"}
            raw = {"path": "/", "vhost": vhost, "port": sp.port, "expect_status": [200, 401],
                   "extract": [score]}  # fmt: skip
            f = http_get.validate_fields(raw, "")
            q = ResolvedQuery(1, "w", "http_get", dict(f.fields), timeout_s=10)
            out.append((await http_get.execute(s, q, ExecCtx())).rows[0])
    finally:
        await s.close()
        egress.override_loopback(None)
    assert [(r["status_code"], r["tls_ok"], r["tls_error"]) for r in out] == [
        (401, 1, None), (None, 0, "name"), (401, 1, None),
    ]  # fmt: skip
    got = [e["sni"] for e in sp.log() if e["listener"] == "QA-SPSE-01"]
    assert "portal.example.test" in got
    assert [e.get("host") for e in sp.requests() if e["listener"] == "QA-SPSE-01"] == [
        "intranet.example.test", "intranet.example.test",
    ]  # fmt: skip
    assert all(not e.get("authorization") for e in sp.log())


# ------------------------------------------------------------------ TDS
async def _sql_session(stub: Any) -> Any:
    from netmon.infra.sql import session as S

    s = S.SqlSession()
    await s.open(
        DeviceRef(1, "sql", stub.host),
        {
            "auth": "sql",
            "username": stub.username,
            "password": stub.password,
            "port": stub.port,
            "encrypt": "mandatory",
            "verify_tls": False,
            "pinned_sha256": stub.cert_sha256,
        },
    )
    return s


def _mssql_parts(stub: Any) -> list[tuple[str, dict[str, Any]]]:
    """(query id, resolved fields) of every `mssql_instance` query in the variant the product
    picks for the stub's version / edition."""
    import yaml

    from netmon.infra.bindings import resolve
    from netmon.infra.bindings import version as ver
    from netmon.templates import library, schema2

    lib = REPO / "backend" / "netmon" / "templates" / "library" / "microsoft"
    data = yaml.safe_load((lib / "mssql_instance.yaml").read_text(encoding="utf-8"))
    tpl = library.validate_template(data, data["id"], schema2.LoadContext(source="shipped"))
    pv = schema2.parse_version(stub.info()["product_version"])
    edition = stub.tables["about"][0]["engine_edition"]
    out = []
    for q in resolve.resolve(tpl, resolve.validate_params(tpl, {}))["queries"]:
        part = q
        if q.get("variants"):
            idx = ver.choose_variant(q["variants"], pv, {"platform": str(edition)}, "supported")
            if idx is None:
                continue
            part = q["variants"][idx]
        out.append((q["id"], dict(part["fields"])))
    return out


async def _run_mssql_instance(stub: Any) -> dict[str, Any]:
    """Every `mssql_instance` query through the product's SQL session → {query id: result}."""
    from netmon.infra.sql import session as S

    s = await _sql_session(stub)
    out = {}
    for qid, fields in _mssql_parts(stub):
        out[qid] = await S.run_query(s, ResolvedQuery(1, qid, "sql_query", fields), ExecCtx())
    return out


@pytest.mark.parametrize("version", ["se", "2019", "2016"])
async def test_tds_sharepoint_instance_answers(tds_sim_factory: Any, version: str) -> None:
    doc = sharepoint_tds(version)
    stub = tds_sim_factory(capture=doc)
    assert stub.info()["allowed_contexts"] == ["master", "msdb"]
    mssql_catalog(stub)
    egress.override_loopback(True)
    try:
        res = await _run_mssql_instance(stub)
    finally:
        egress.override_loopback(None)
    assert all(r.status in ("ok", "not_present") for r in res.values()), {
        k: (r.status, r.message) for k, r in res.items()
    }
    assert (
        stub.violations == []
    )  # every S5 read runs in master context: none in a SharePoint database
    names = [r["name"] for r in res["databases"].rows]
    fm = F.farm(doc["farm"])
    assert names == ["master", "tempdb", "model", "msdb", *[d.name for d in fm.databases]]
    assert res["about"].rows[0]["machine_name"] == fm.sql_instance


@pytest.mark.parametrize("version", ["se", "2019", "2016"])
async def test_tds_content_dbs_row_filter(tds_sim_factory: Any, version: str) -> None:
    """What the fixtures enable before S7-05: the `content_dbs` view is `mssql_instance` /
    `databases` rows (label = `name`) filtered by `content_db_pattern`. The view module
    (`infra/views/foreign.py`) does not exist yet; S7-Q3 checks it end to end."""
    doc = sharepoint_tds(version)
    stub = tds_sim_factory(capture=doc)
    mssql_catalog(stub)
    egress.override_loopback(True)
    try:
        res = await _run_mssql_instance(stub)
    finally:
        egress.override_loopback(None)
    labels = [r["name"] for r in res["databases"].rows]
    shown = [n for n in labels if re.search(CONTENT_PATTERN, n)]
    if version == "2016":  # a shared instance: the default pattern over-matches (owner item 33)
        assert shown == [*doc["content_dbs"], "QA_ContentArchive"]
        anchored = r"^(WSS_Content|SP_Content_|SharePoint_AdminContent_)"
        assert [n for n in labels if re.search(anchored, n)] == doc["content_dbs"]
    else:
        assert shown == doc["content_dbs"]
    assert not set(shown) & set(doc["service_dbs"])
    # cell_bounds over size_mb / 1024 with the item-34 default (warning 200 GB)
    big = [
        r["name"] for r in res["databases"].rows if r["name"] in shown and r["size_mb"] / 1024 > 200
    ]
    assert big == (["WSS_Content_Legacy"] if version == "se" else [])


async def test_tds_context_outside_master_msdb_is_a_violation(tds_sim_factory: Any) -> None:
    from netmon.infra.sql import session as S

    stub = tds_sim_factory(capture=sharepoint_tds("se"))
    mssql_catalog(stub)
    perf = dict(_mssql_parts(stub))["perf"]
    egress.override_loopback(True)
    try:
        s = await _sql_session(stub)
        for db in ("msdb", "master", "WSS_Content_Intranet"):
            q = ResolvedQuery(1, "perf", "sql_query", {**perf, "database": db})
            assert (await S.run_query(s, q, ExecCtx())).status == "ok"
            if db != "WSS_Content_Intranet":
                assert stub.violations == []
    finally:
        egress.override_loopback(None)
    assert [(v["via"], v["database"]) for v in stub.violations] == [
        ("use", "WSS_Content_Intranet"),
        ("statement", "WSS_Content_Intranet"),
    ]
    assert stub.violations[1]["query_id"] == "perf"
    assert len(stub.entries(stage="violation")) == 2
    # without the fixture's rule (any other stub) nothing changes
    plain = tds_sim_factory("2022")
    assert plain.info()["allowed_contexts"] is None


async def test_tds_privilege_check_stays_in_master_msdb(tds_sim_factory: Any) -> None:
    """The S7-Q2 finding, settled by owner item 40's setting `infra_sql_privilege_skip_dbs` (B11):
    with SharePoint's names (and model / tempdb, which this instance's stub also refuses) as the
    rule, the excess-rights check enters no other database than master / msdb."""
    import dataclasses

    from netmon.infra.sql import privileges as P
    from tests.test_infra_sql_privilege_skip import SP_INSTANCE_RULE

    stub = tds_sim_factory(capture=sharepoint_tds("se"))
    mssql_catalog(stub)
    egress.override_loopback(True)
    try:
        sess = await _sql_session(stub)
        sess.limits = dataclasses.replace(sess.limits, privilege_skip_dbs=SP_INSTANCE_RULE)
        rep = await P.check(sess)
    finally:
        egress.override_loopback(None)
    assert rep["state"] == "read_only"
    assert stub.violations == [], sorted({v["database"] for v in stub.violations})
