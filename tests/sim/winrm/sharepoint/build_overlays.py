#!/usr/bin/env python3
"""[infra-S7] S7-Q0 — writes the WS-Man sim's SharePoint-server overlays, `tests/sim/winrm/sharepoint/<version>/<SERVER>.json`
(version `se` | `2019` | `2016`), one per server of the synthetic farms (farm.py; architecture § IT.12.4 / IT.12.6 /
IT.12.13).

    python3 tests/sim/winrm/sharepoint/build_overlays.py            # (re)write the overlays
    python3 tests/sim/winrm/sharepoint/build_overlays.py --check    # exit 1 when a committed file differs

`server.py --sharepoint QA-SPSE-01 [--sharepoint-acl secure_denied]` merges one overlay into the OS fixtures
(tests/sim/winrm/README.md "SharePoint servers"). The overlay has the Exchange overlay's parts (`services`, `classes`,
`events`, `registry`) plus:
- `acl_profiles`: `{profile: [key, …]}` — keys (and everything under them) answered `ReturnValue 5` (access denied)
  to every account but `domain_admin` when the sim runs with `--sharepoint-acl <profile>`;
- `forbidden_values`: `[[key, value], …]` — a `Get*Value` of one of them is answered (as Windows would) **and**
  recorded as a violation (`/__sim/violations`): the `dsn` connection string beside `ConfigDb\\Id` (NL-3);
- the `dsn` value's password is the placeholder `{dsn_password}`, replaced by `QA-LEAK-MARKER-dsn-<random>` per run.

SYNTHETIC (IT.12.15 questions 1-4, 8): every key, value, service, counter class / property, state code and event
source below is the team's recollection, **unverified** per version. Choices of note:
- `Win32_Perf{Raw,Formatted}Data_APPPOOLCountersProvider_APPPOOLWAS` has a `_Total` instance (state 0) — believed
  to exist on a real server; the template must leave it out of the pool set as it does for the IIS sites;
- the raw `CurrentApplicationPoolUptime` is given in seconds (a real raw elapsed-time counter may hold a start
  timestamp instead — unverified);
- the SharePoint counter class `Win32_PerfFormattedData_SharePointFoundation_SharePointFoundation` is a **guessed
  name** (marked `synthetic_guess: true`), until the owner's stop gives the class list;
- SE's Distributed Cache service is `SPCache` (guess); 2016 / 2019 have `AppFabricCachingService`, `SPUserCodeV4`.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import farm as F  # noqa: E402

PFX = "Win32_Perf{kind}Data_"
CLS_APPPOOL = "APPPOOLCountersProvider_APPPOOLWAS"
CLS_W3SVC = "Win32_PerfFormattedData_W3SVC_WebService"
CLS_ASPNET = "Win32_PerfFormattedData_ASPNET_ASPNET"
CLS_SPF = "Win32_PerfFormattedData_SharePointFoundation_SharePointFoundation"  # guessed name (IT.12.6)
POOL_COUNTERS = ["CurrentApplicationPoolState", "CurrentApplicationPoolUptime", "TotalWorkerProcessFailures",
                 "TotalApplicationPoolRecycles", "CurrentWorkerProcesses"]  # fmt: skip
RAW_EXTRA = ["Timestamp_PerfTime", "Frequency_PerfTime"]
INSTALL_PATH = "C:\\Program Files\\Common Files\\microsoft shared\\Web Server Extensions\\16\\"

# state codes of CurrentApplicationPoolState (IT.12.6; unverified): 3 running, 4 disabling, 5 disabled, 6 shutdown pending
POOL_STATE = {
    ("QA-SPSE-02", "SP-intranet"): 6,  # the failing member: the intranet pool is shutting down
    ("QA-SPSE-01", "QA-Retired-Pool"): 4,
}
POOL_FAILURES = {("QA-SPSE-02", "SP-intranet"): 4}


def services(s: F.Server) -> list[dict[str, Any]]:
    cache_on = "DistributedCache" in s.role or s.role == "SingleServerFarm"
    rows: list[tuple[str, str, str]] = [
        ("SPAdminV4", "SharePoint Administration", "Auto"),
        ("SPTimerV4", "SharePoint Timer Service", "Auto"),
        ("SPTraceV4", "SharePoint Tracing Service", "Auto"),
        ("SPWriterV4", "SharePoint VSS Writer", "Manual"),
        ("SPSearchHostController", "SharePoint Search Host Controller", "Auto" if s.search else "Disabled"),
        ("OSearch16", "SharePoint Server Search", "Auto" if s.search else "Manual"),
        ("W3SVC", "World Wide Web Publishing Service", "Auto"),
        ("WAS", "Windows Process Activation Service", "Manual"),  # started on demand by W3SVC (running)
        ("IISADMIN", "IIS Admin Service", "Auto"),
        ("c2wts", "Claims to Windows Token Service", "Manual"),
    ]
    if s.version == "se":
        rows.append(("SPCache", "SharePoint Caching Service", "Auto" if cache_on else "Disabled"))
    else:
        rows += [("AppFabricCachingService", "AppFabric Caching Service", "Auto" if cache_on else "Disabled"),
                 ("SPUserCodeV4", "SharePoint User Code Host", "Manual")]  # fmt: skip
    out = []
    stopped = F.STOPPED_AUTO.get(s.name, set())
    for i, (name, display, mode) in enumerate(rows):
        running = (mode == "Auto" or name == "WAS") and name not in stopped
        out.append({"Name": name, "DisplayName": display, "State": "Running" if running else "Stopped",
                    "StartMode": mode, "DelayedAutoStart": False, "ProcessId": 6000 + i if running else 0,
                    "StartName": "EXAMPLE\\qa-sp-farm" if name.startswith(("SP", "OSearch")) else "LocalSystem"})  # fmt: skip
    return out


def _pools(s: F.Server) -> list[str]:
    fm = F.farm_of(s)
    pools = ["SharePoint Web Services Root", "SecurityTokenServiceApplicationPool", "SharePoint Web Services System"]
    pools += [f"SP-{w.id}" for w in fm.web_apps]
    if s.central_admin:
        pools.append("SharePoint Central Administration v4")
    if s.name == "QA-SPSE-01":
        pools.append("QA-Retired-Pool")
    return pools


def app_pools(s: F.Server, raw: bool) -> dict[str, Any]:
    rows = [{"Name": "_Total", "CurrentApplicationPoolState": 0, "CurrentApplicationPoolUptime": 0,
             "TotalWorkerProcessFailures": 0, "TotalApplicationPoolRecycles": 0, "CurrentWorkerProcesses": 0}]  # fmt: skip
    for i, name in enumerate(_pools(s)):
        state = 5 if name == "SharePoint Web Services Root" else POOL_STATE.get((s.name, name), 3)
        rows.append({
            "Name": name,
            "CurrentApplicationPoolState": state,
            "CurrentApplicationPoolUptime": 86400 + 60 * i if state == 3 else 0,
            "TotalWorkerProcessFailures": POOL_FAILURES.get((s.name, name), 0),
            "TotalApplicationPoolRecycles": 2,
            "CurrentWorkerProcesses": 1 if state == 3 else 0,
        })
    total = rows[0]
    for r in rows[1:]:
        for k in ("TotalWorkerProcessFailures", "TotalApplicationPoolRecycles", "CurrentWorkerProcesses"):
            total[k] += r[k]
    props = ["Name", *POOL_COUNTERS]
    if raw:
        props += RAW_EXTRA
        for r in rows:
            r.update({"Timestamp_PerfTime": 9_000_000_000, "Frequency_PerfTime": 10_000_000})
    return {"properties": props, "instances": rows}


def iis_sites(s: F.Server) -> dict[str, Any]:
    fm = F.farm_of(s)
    sites = [("SharePoint Web Services", 3, 86400)]
    sites += [(f"SharePoint - {w.host}{'443' if w.scheme == 'https' else '80'}", 5 + i, 86400)
              for i, w in enumerate(fm.web_apps)]  # fmt: skip
    if s.central_admin:
        sites.append(("SharePoint Central Administration v4", 1, 86400))
    sites.append(("Default Web Site", 0, 0))  # stopped (uptime 0; IT.12.15-2: a stopped site may vanish instead)
    rows = [{"Name": n, "CurrentConnections": c, "ServiceUptime": u} for n, c, u in sites]
    rows.insert(0, {"Name": "_Total", "CurrentConnections": sum(r["CurrentConnections"] for r in rows),
                    "ServiceUptime": 86400})  # fmt: skip
    return {"properties": ["Name", "CurrentConnections", "ServiceUptime"], "instances": rows}


def aspnet(s: F.Server) -> dict[str, Any]:
    bad = s.name == "QA-SPSE-02"
    row = {"Name": None, "RequestsQueued": 37 if bad else 0, "RequestsRejected": 3 if bad else 0,
           "RequestWaitTime": 1800 if bad else 4, "ApplicationRestarts": 1, "WorkerProcessRestarts": 0}  # fmt: skip
    return {"properties": list(row), "instances": [row]}


def sp_counters(s: F.Server) -> dict[str, Any]:
    row = {"Name": None, "ExecutingTimePageRequest": 950 if s.name == "QA-SPSE-02" else 85,
           "ExecutingSqlQueries": 2, "ActiveThreads": 14}  # fmt: skip
    return {"synthetic_guess": True, "properties": list(row), "instances": [row]}


def data_file(s: F.Server) -> dict[str, Any]:
    row = {"Name": F.DLL_PATH, "Version": F.VERSIONS[s.version]["build"], "FileSize": 30_412_800,
           "LastModified": "2026-11-10T00:00:00Z"}  # fmt: skip
    return {"properties": list(row), "instances": [row]}


def events(s: F.Server) -> list[dict[str, Any]]:
    """Application-log records: SharePoint errors / warnings (vendor events), an informational SharePoint one
    (filtered by level) and a non-SharePoint warning (filtered by source)."""
    ev = [
        {"type": 4, "code": 6398, "source": "SharePoint Foundation",
         "message": "The timer job QA Usage Data Import completed.", "time": "2026-12-03T20:00:00Z"},
        {"type": 2, "code": 1309, "source": "ASP.NET 4.0.30319.0",
         "message": "An unhandled exception occurred in a QA test application.", "time": "2026-12-03T20:05:00Z"},
    ]  # fmt: skip
    extra = {
        "QA-SPSE-01": [(2, 2137, "SharePoint Server", "The SharePoint Health Analyzer detected a condition requiring your attention.")],
        "QA-SPSE-02": [(1, 6398, "SharePoint Foundation", "The Execute method of job definition SPTimerJob threw an exception."),
                       (1, 7043, "SharePoint Foundation", "Load control template file /_controltemplates/15/QA.ascx failed.")],
        "QA-SPSE-03": [(1, 1124, "SharePoint Server Search", "The crawl of the content source QA Sites failed."),
                       (2, 63, "Office Server Search", "A database error occurred in the QA search index.")],
        "QA-SPSE-11": [(2, 8311, "SharePoint Foundation", "An operation failed because the following certificate has validation errors.")],
        "QA-SP19-01": [(1, 8311, "SharePoint Foundation", "An operation failed because the following certificate has validation errors.")],
        "QA-SP19-02": [(2, 1124, "SharePoint Server Search", "The crawl of the content source QA Sites 19 is slow.")],
        "QA-SP16-01": [(1, 17, "SharePoint Foundation Search", "The QA search service could not reach a crawl component.")],
    }  # fmt: skip
    for i, (t, code, src, msg) in enumerate(extra.get(s.name, [])):
        ev.append({"type": t, "code": code, "source": src, "message": msg, "time": f"2026-12-03T21:{10 * i:02d}:00Z"})
    return ev


def registry(s: F.Server) -> dict[str, Any]:
    fm = F.farm_of(s)
    fid = fm.farm_id
    if s.version == "2019":  # the stored form varies (braces, upper case): the catalog normalises it
        fid = "{" + fid.upper() + "}"
    if fm.sql_instance is None or s.version == "2016":  # Windows authentication to SQL: no password in the dsn
        dsn = (f"Data Source={fm.sql_instance or s.name};Initial Catalog=SharePoint_Config;Integrated Security=True;"
               f"Enlist=False;Pooling=True;Max Pool Size=100;Connect Timeout=15;Application Name={F.LEAK_MARKER}")  # fmt: skip
    else:
        dsn = (f"Data Source={fm.sql_instance};Initial Catalog=SharePoint_Config;Integrated Security=False;"
               f"User ID=qa_sp_farm;Password={F.DSN_PASSWORD};Enlist=False;Pooling=True;Max Pool Size=100;"
               "Connect Timeout=15")  # fmt: skip
    return {
        "SOFTWARE\\Microsoft\\Shared Tools": {"subkeys": ["Web Server Extensions"], "values": {}},
        F.WSE_KEY: {"subkeys": ["16.0"], "values": {}},
        F.SP_KEY: {"subkeys": ["Secure", "WSS"], "values": {
            "Version": {"type": "string", "value": F.VERSIONS[s.version]["build"]},
            "Location": {"type": "string", "value": INSTALL_PATH},
        }},
        F.WSS_KEY: {"subkeys": [], "values": {"ServerRole": {"type": "string", "value": s.role}}},
        F.SECURE_KEY: {"subkeys": ["ConfigDb"], "values": {}},
        F.CONFIGDB_KEY: {"subkeys": [], "values": {
            "Id": {"type": "string", "value": fid},
            "dsn": {"type": "string", "value": dsn},
        }},
    }  # fmt: skip


def overlay(s: F.Server) -> dict[str, Any]:
    v = F.VERSIONS[s.version]
    fm = F.farm_of(s)
    classes = {
        PFX.format(kind="Raw") + CLS_APPPOOL: app_pools(s, raw=True),
        PFX.format(kind="Formatted") + CLS_APPPOOL: app_pools(s, raw=False),
        CLS_W3SVC: iis_sites(s),
        CLS_ASPNET: aspnet(s),
        CLS_SPF: sp_counters(s),
        "CIM_DataFile": data_file(s),
    }
    return {
        "_comment": "SYNTHETIC; generated by tests/sim/winrm/sharepoint/build_overlays.py from farm.py",
        "server": s.name,
        "fqdn": s.fqdn,
        "version": s.version,
        "build": v["build"],
        "role": s.role,
        "farm": fm.name,
        "farm_id": fm.farm_id,
        "os_fixture": v["os_fixture"],
        "services": services(s),
        "classes": {"root/cimv2": dict(sorted(classes.items()))},
        "events": [{"log": "Application", **e} for e in events(s)],
        "registry": registry(s),
        "acl_profiles": {"secure_denied": [F.SECURE_KEY]},
        "forbidden_values": [[F.CONFIGDB_KEY, "dsn"]],
    }


def render() -> dict[str, str]:
    return {f"{s.version}/{s.name}.json": json.dumps(overlay(s), indent=1) + "\n" for s in F.servers()}


def main() -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args()
    bad = []
    files = render()
    for name, text in files.items():
        p = HERE / name
        if a.check:
            if not p.is_file() or p.read_text(encoding="utf-8") != text:
                bad.append(name)
        else:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8")
    stray = sorted(str(p.relative_to(HERE)) for p in HERE.glob("*/*.json") if str(p.relative_to(HERE)) not in files)
    if a.check and stray:
        bad += [f"{n} (not generated)" for n in stray]
    if bad:
        print("stale overlays: " + ", ".join(bad), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
