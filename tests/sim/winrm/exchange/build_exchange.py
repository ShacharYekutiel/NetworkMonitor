#!/usr/bin/env python3
"""[infra-S6] S6-Q0 — writes the WS-Man sim's Exchange-server overlays, `tests/sim/winrm/exchange/<SERVER>.json`,
one per server of the synthetic organisation (tests/sim/psrp/org.py; architecture § IT.11.8 / IT.11.15).

    python3 tests/sim/winrm/exchange/build_exchange.py            # (re)write the overlays
    python3 tests/sim/winrm/exchange/build_exchange.py --check    # exit 1 when a committed file differs

`server.py --exchange QA-EXSE-01` merges one overlay into the OS fixtures (tests/sim/winrm/README.md "Exchange"):
- `services`: `Win32_Service` rows (appended);
- `classes`: the Exchange performance classes (`Win32_PerfFormattedData_<provider>_<object>`, what the
  `perf_counter` kind reads);
- `events`: Application-log records (appended with the next RecordNumber);
- `registry`: the `HKLM\\SOFTWARE\\Microsoft\\ExchangeServer\\v15\\Setup` key and its parents.

SYNTHETIC: every service, counter class / property and event source below is the team's recollection,
**unverified** per version (design § 4.7.6). Synthetic per-version choices:
- 2016 has `MSExchangeUM` / `MSExchangeUMCR` and no `MSExchangeNotificationsBroker` / `MSComplianceAudit`;
- 2016 has **no** `MSExchange Active Manager` class, so the `mounted` query's fallback (`MSExchangeIS Store`
  instances) is exercised.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent / "psrp"))
import org as O  # noqa: E402

SETUP_KEY = "SOFTWARE\\Microsoft\\ExchangeServer\\v15\\Setup"
INSTALL_PATH = "C:\\Program Files\\Microsoft\\Exchange Server\\V15\\"
# the WS-Man sim OS fixture each version's servers run on (a synthetic choice within the supported pairs)
OS_FIXTURE = {"se": "2025", "2019": "2022", "2016": "2016"}
CLS_QUEUES = "Win32_PerfFormattedData_MSExchangeTransportQueues_MSExchangeTransportQueues"
CLS_REPL = "Win32_PerfFormattedData_MSExchangeReplication_MSExchangeReplication"
CLS_AM = "Win32_PerfFormattedData_MSExchangeActiveManager_MSExchangeActiveManager"
CLS_STORE = "Win32_PerfFormattedData_MSExchangeIS_MSExchangeISStore"

SERVICES_COMMON = [
    ("MSExchangeADTopology", "Microsoft Exchange Active Directory Topology", "Auto"),
    ("MSExchangeAntispamUpdate", "Microsoft Exchange Anti-spam Update", "Auto"),
    ("MSExchangeDagMgmt", "Microsoft Exchange DAG Management", "Auto"),
    ("MSExchangeDelivery", "Microsoft Exchange Mailbox Transport Delivery", "Auto"),
    ("MSExchangeDiagnostics", "Microsoft Exchange Diagnostics", "Auto"),
    ("MSExchangeEdgeSync", "Microsoft Exchange EdgeSync", "Auto"),
    ("MSExchangeFastSearch", "Microsoft Exchange Search", "Auto"),
    ("MSExchangeFrontEndTransport", "Microsoft Exchange Frontend Transport", "Auto"),
    ("MSExchangeHM", "Microsoft Exchange Health Manager", "Auto"),
    ("MSExchangeIS", "Microsoft Exchange Information Store", "Auto"),
    ("MSExchangeMailboxAssistants", "Microsoft Exchange Mailbox Assistants", "Auto"),
    ("MSExchangeMailboxReplication", "Microsoft Exchange Mailbox Replication", "Auto"),
    ("MSExchangeRepl", "Microsoft Exchange Replication", "Auto"),
    ("MSExchangeRPC", "Microsoft Exchange RPC Client Access", "Auto"),
    ("MSExchangeServiceHost", "Microsoft Exchange Service Host", "Auto"),
    ("MSExchangeSubmission", "Microsoft Exchange Mailbox Transport Submission", "Auto"),
    ("MSExchangeThrottling", "Microsoft Exchange Throttling", "Auto"),
    ("MSExchangeTransport", "Microsoft Exchange Transport", "Auto"),
    ("MSExchangeTransportLogSearch", "Microsoft Exchange Transport Log Search", "Auto"),
    ("HostControllerService", "Search Host Controller", "Auto"),
    ("MSExchangeIMAP4", "Microsoft Exchange IMAP4", "Manual"),  # stopped by design
    ("MSExchangePOP3", "Microsoft Exchange POP3", "Manual"),  # stopped by design
]
SERVICES_2019_UP = [
    ("MSExchangeNotificationsBroker", "Microsoft Exchange Notifications Broker", "Auto"),
    ("MSComplianceAudit", "Microsoft Exchange Compliance Audit", "Auto"),
    ("MSExchangeHMRecovery", "Microsoft Exchange Health Manager Recovery", "Auto"),
]
SERVICES_2016 = [
    ("MSExchangeUM", "Microsoft Exchange Unified Messaging", "Auto"),
    ("MSExchangeUMCR", "Microsoft Exchange Unified Messaging Call Router", "Auto"),
]
STOPPED_AUTO = {"QA-EX19-02": {"MSExchangeFastSearch"}}  # a failing automatic service


def services(s: O.Server) -> list[dict[str, Any]]:
    rows = []
    extra = SERVICES_2016 if s.version == "2016" else SERVICES_2019_UP
    for i, (name, display, mode) in enumerate([*SERVICES_COMMON, *extra]):
        running = mode == "Auto" and name not in STOPPED_AUTO.get(s.name, set())
        rows.append({"Name": name, "DisplayName": display, "State": "Running" if running else "Stopped",
                     "StartMode": mode, "DelayedAutoStart": False, "ProcessId": 5000 + i if running else 0,
                     "StartName": "LocalSystem"})  # fmt: skip
    return rows


def queues_perf(s: O.Server) -> dict[str, Any]:
    mine = [q for q in O.ORGANISATION.queues if q.server == s.name]
    delivery = sum(q.count for q in mine if q.delivery_type not in ("Undefined", "ShadowRedundancy"))
    row = {
        "Name": "_total",
        "AggregateDeliveryQueueLengthAllQueues": delivery,
        "SubmissionQueueLength": sum(q.count for q in mine if q.name == "Submission"),
        "UnreachableQueueLength": 0,
        "RetryMailboxDeliveryQueueLength": sum(q.count for q in mine if q.status == "Retry"),
        "PoisonQueueLength": sum(q.count for q in mine if q.name == "Poison"),
        "LargestDeliveryQueueLength": max((q.count for q in mine if q.delivery_type != "Undefined"), default=0),
    }
    return {"properties": list(row), "instances": [row]}


def replication_perf(s: O.Server) -> dict[str, Any]:
    rows = []
    for d in O.ORGANISATION.databases:
        for c in d.copies:
            if c.server == s.name and d.mounted_on != s.name:  # a passive copy on this server
                rows.append({"Name": d.name.lower(), "CopyQueueLength": c.copy_queue,
                             "ReplayQueueLength": c.replay_queue})  # fmt: skip
    return {"properties": ["Name", "CopyQueueLength", "ReplayQueueLength"], "instances": rows}


def active_manager_perf(s: O.Server) -> dict[str, Any]:
    rows = []
    for d in O.ORGANISATION.databases:
        if any(c.server == s.name for c in d.copies):
            rows.append({"Name": d.name.lower(), "DatabaseMounted": int(d.mounted_on == s.name),
                         "DatabaseCopyRoleActive": int(d.mounted_on == s.name)})  # fmt: skip
    return {"properties": ["Name", "DatabaseMounted", "DatabaseCopyRoleActive"], "instances": rows}


def store_perf(s: O.Server) -> dict[str, Any]:
    mounted = [d for d in O.ORGANISATION.databases if d.mounted_on == s.name]
    rows = [{"Name": "_total", "ActiveMailboxes": 40 * len(mounted)}]
    rows += [{"Name": d.name.lower(), "ActiveMailboxes": 40} for d in mounted]
    return {"properties": ["Name", "ActiveMailboxes"], "instances": rows}


def events(s: O.Server) -> list[dict[str, Any]]:
    """Application-log records: Exchange errors / warnings (vendor events), an informational one (filtered by
    level) and a non-Exchange error (filtered by source)."""
    ev = [
        {"type": 3, "code": 2080, "source": "MSExchange ADAccess",
         "message": f"Process MSExchangeHMHost.exe: topology discovery found the domain controllers of {O.DOMAIN}.",
         "time": "2026-12-03T20:00:00Z"},
        {"type": 1, "code": 1000, "source": "Application Error",
         "message": "Faulting application name: qa-tool.exe, version: 1.0.0.0", "time": "2026-12-03T20:05:00Z"},
    ]  # fmt: skip
    if s.name == "QA-EXSE-01":
        ev.append({"type": 2, "code": 15004, "source": "MSExchangeTransport",
                   "message": "The resource pressure increased from Normal to Medium.", "time": "2026-12-03T21:00:00Z"})  # fmt: skip
    if s.name == "QA-EXSE-02":
        ev.append({"type": 2, "code": 1003, "source": "MSExchangeHM",
                   "message": "The server is in maintenance: ServerWideOffline is Inactive.", "time": "2026-12-03T21:10:00Z"})  # fmt: skip
    if s.name == "QA-EX19-01":
        ev.append({"type": 1, "code": 4113, "source": "MSExchangeRepl",
                   "message": "Database redundancy health check failed for DB19-02.", "time": "2026-12-03T21:20:00Z"})  # fmt: skip
    if s.name == "QA-EX19-02":
        ev.append({"type": 1, "code": 7031, "source": "MSExchangeFastSearch",
                   "message": "The Microsoft Exchange Search service terminated unexpectedly.", "time": "2026-12-03T21:30:00Z"})  # fmt: skip
    if s.name == "QA-EX16-01":
        ev.append({"type": 1, "code": 12014, "source": "MSExchangeFrontEndTransport",
                   "message": "The certificate for legacy.example.test has expired.", "time": "2026-12-03T21:40:00Z"})  # fmt: skip
    return ev


def registry(s: O.Server) -> dict[str, Any]:
    v = O.VERSIONS[s.version]
    return {
        "SOFTWARE\\Microsoft\\ExchangeServer": {"subkeys": ["v15"], "values": {}},
        "SOFTWARE\\Microsoft\\ExchangeServer\\v15": {"subkeys": ["Setup", "ClientAccessRole", "MailboxRole"], "values": {}},
        SETUP_KEY: {"subkeys": [], "values": {
            "MsiProductMajor": {"type": "dword", "value": v["major"]},
            "MsiProductMinor": {"type": "dword", "value": v["minor"]},
            "MsiBuildMajor": {"type": "dword", "value": v["build"]},
            "MsiBuildMinor": {"type": "dword", "value": v["rev"]},
            "MsiInstallPath": {"type": "string", "value": INSTALL_PATH},
        }},
    }  # fmt: skip


def overlay(s: O.Server) -> dict[str, Any]:
    classes = {CLS_QUEUES: queues_perf(s), CLS_REPL: replication_perf(s), CLS_STORE: store_perf(s)}
    if s.version != "2016":
        classes[CLS_AM] = active_manager_perf(s)
    return {
        "_comment": "SYNTHETIC; generated by tests/sim/winrm/exchange/build_exchange.py from tests/sim/psrp/org.py",
        "server": s.name,
        "fqdn": s.fqdn,
        "version": s.version,
        "build": O.build_string(s.version),
        "os_fixture": OS_FIXTURE[s.version],
        "services": services(s),
        "classes": {"root/cimv2": dict(sorted(classes.items()))},
        "events": [{"log": "Application", **e} for e in events(s)],
        "registry": registry(s),
    }


def render() -> dict[str, str]:
    return {f"{s.name}.json": json.dumps(overlay(s), indent=1, sort_keys=False) + "\n" for s in O.ORGANISATION.servers}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args()
    bad = []
    for name, text in render().items():
        p = HERE / name
        if a.check:
            if not p.is_file() or p.read_text(encoding="utf-8") != text:
                bad.append(name)
        else:
            p.write_text(text, encoding="utf-8")
    if bad:
        print("stale overlays: " + ", ".join(bad), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
