#!/usr/bin/env python3
"""[infra-S3] S3-Q0 — writes the WS-Man simulator's fixtures: ``fixtures/<version>/{classes,registry}.json``.

    python3 tests/sim/winrm/build_fixtures.py            # every version, into tests/sim/winrm/fixtures/
    python3 tests/sim/winrm/build_fixtures.py --check    # exit 1 when the committed files differ

SYNTHETIC data, authored from Microsoft's WMI class documentation as the team remembers it (architecture
§ IT.8.10; every class and property is unverified per version). Deterministic: no clock, no randomness. Names are
made up (``QA-WIN-01``, ``qa-app-svc``), addresses are RFC 5737 documentation addresses, MAC addresses are locally
administered (``02:00:…``), GUIDs are uuid5 of names.

``classes.json``: ``{namespace: {class: {"properties": [...], "instances": [...]}}}`` — the property list is what
the class has on that version (a WQL naming any other property is an invalid query); a datetime property holds an
ISO 8601 string and is sent as ``<cim:Datetime>``. ``registry.json``: ``{key: {"subkeys": [...], "values":
{name: {"type": "dword" | "string" | "multi_string", "value": ...}}}}`` for ``StdRegProv`` reads.
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
FIXTURES = HERE / "fixtures"
NS = uuid.UUID("3c7a2f60-9d1e-4b5a-8e44-0a7e00000003")
COMPUTER = "QA-WIN-01"

# version id → (Caption, Version, ProductType, last boot)
VERSIONS: dict[str, tuple[str, str, int, str]] = {
    "2012r2": ("Microsoft Windows Server 2012 R2 Standard", "6.3.9600", 3, "2026-11-02T03:10:00Z"),
    "2016": ("Microsoft Windows Server 2016 Standard", "10.0.14393", 3, "2026-11-20T02:00:00Z"),
    "2019": ("Microsoft Windows Server 2019 Datacenter", "10.0.17763", 3, "2026-11-25T01:30:00Z"),
    "2022": ("Microsoft Windows Server 2022 Standard", "10.0.20348", 3, "2026-11-28T04:45:00Z"),
    "2025": ("Microsoft Windows Server 2025 Datacenter", "10.0.26100", 3, "2026-12-01T05:00:00Z"),
    "win11": ("Microsoft Windows 11 Enterprise", "10.0.26100", 1, "2026-12-02T07:15:00Z"),
}
GIB = 1024**3


def guid(*parts: str) -> str:
    return str(uuid.uuid5(NS, "/".join(parts)))


def cls(properties: list[str], instances: list[dict[str, Any]]) -> dict[str, Any]:
    return {"properties": properties, "instances": [{p: i.get(p) for p in properties} for i in instances]}


# ------------------------------------------------------------------------------------------------ classes
def operating_system(v: str) -> dict[str, Any]:
    caption, version, ptype, boot = VERSIONS[v]
    props = ["Caption", "Version", "BuildNumber", "ProductType", "LastBootUpTime", "TotalVisibleMemorySize",
             "FreePhysicalMemory", "NumberOfProcesses", "CSName", "OSArchitecture"]  # fmt: skip
    return cls(props, [{
        "Caption": caption, "Version": version, "BuildNumber": version.rsplit(".", 1)[1], "ProductType": ptype,
        "LastBootUpTime": boot, "TotalVisibleMemorySize": 33_554_432, "FreePhysicalMemory": 9_437_184,
        "NumberOfProcesses": 142, "CSName": COMPUTER, "OSArchitecture": "64-bit",
    }])  # fmt: skip


def processor(v: str) -> dict[str, Any]:
    rows = [("_Total", 37), ("0", 41), ("1", 33)]
    return cls(["Name", "PercentProcessorTime", "PercentIdleTime"],
               [{"Name": n, "PercentProcessorTime": p, "PercentIdleTime": 100 - p} for n, p in rows])  # fmt: skip


def processor_raw(v: str) -> dict[str, Any]:
    rows = [("_Total", 81_234_567_890), ("0", 40_617_283_945), ("1", 40_617_283_945)]
    props = ["Name", "PercentProcessorTime", "Timestamp_PerfTime", "Frequency_PerfTime", "Timestamp_Sys100NS"]
    return cls(props, [{"Name": n, "PercentProcessorTime": p, "Timestamp_PerfTime": 123_456_789_000,
                        "Frequency_PerfTime": 10_000_000, "Timestamp_Sys100NS": 133_456_789_000_000_000}
                       for n, p in rows])  # fmt: skip


def memory(v: str) -> dict[str, Any]:
    # every Win32_PerfFormattedData_* class has Name (null for a singleton object such as Memory)
    props = ["Name", "PagesPersec", "AvailableMBytes", "CommittedBytes", "CommitLimit"]
    return cls(props, [{"Name": None, "PagesPersec": 12, "AvailableMBytes": 9216, "CommittedBytes": 21 * GIB,
                        "CommitLimit": 40 * GIB}])  # fmt: skip


def volumes(v: str) -> dict[str, Any]:
    rows = [
        ("C:\\", "System", "NTFS", 3, 127 * GIB, 41 * GIB),
        ("D:\\", "Data", "NTFS", 3, 1024 * GIB, 51 * GIB),  # 95 % used
        ("E:\\Mount\\Logs\\", "Logs", "ReFS", 3, 256 * GIB, 180 * GIB),  # a mount point
        ("F:\\", "", "", 5, None, None),  # a CD-ROM (DriveType 5)
    ]
    props = ["DeviceID", "Name", "Label", "FileSystem", "DriveType", "Capacity", "FreeSpace"]
    return cls(props, [{"DeviceID": f"\\\\?\\Volume{{{guid('vol', v, n)}}}\\", "Name": n, "Label": lab,
                        "FileSystem": fs, "DriveType": dt, "Capacity": cap, "FreeSpace": free}
                       for n, lab, fs, dt, cap, free in rows])  # fmt: skip


SERVICES = [
    # name, display, state, start mode, delayed auto start, pid
    ("W32Time", "Windows Time", "Running", "Auto", False, 1312),
    ("WinRM", "Windows Remote Management (WS-Management)", "Running", "Auto", False, 1044),
    ("EventLog", "Windows Event Log", "Running", "Auto", False, 988),
    ("Dnscache", "DNS Client", "Running", "Auto", False, 1520),
    ("qa-app-svc", "QA Application Service", "Stopped", "Auto", False, 0),  # stopped automatic → alerts
    ("qa-batch-svc", "QA Batch Service", "Stopped", "Auto", True, 0),  # delayed start: excluded
    ("sppsvc", "Software Protection", "Stopped", "Auto", True, 0),  # a trigger-start service (design exclude)
    ("gupdate", "QA Updater", "Stopped", "Auto", False, 0),  # excluded by the design's regex
    ("Spooler", "Print Spooler", "Stopped", "Manual", False, 0),
    ("RemoteRegistry", "Remote Registry", "Stopped", "Disabled", False, 0),
]


def services(v: str) -> dict[str, Any]:
    props = ["Name", "DisplayName", "State", "StartMode", "ProcessId", "StartName"]
    if v != "2012r2":  # synthetic choice for the tests: the 2012 R2 fixture lacks DelayedAutoStart
        props.insert(4, "DelayedAutoStart")
    return cls(props, [{"Name": n, "DisplayName": d, "State": s, "StartMode": m, "DelayedAutoStart": dl,
                        "ProcessId": pid, "StartName": "LocalSystem"} for n, d, s, m, dl, pid in SERVICES])  # fmt: skip


def nic_perf(v: str) -> dict[str, Any]:
    rows = [("Intel[R] Ethernet Controller X710", 12_500_000, 10_000_000_000, 0, 0),
            ("Intel[R] Ethernet Controller X710 _2", 1_250_000, 10_000_000_000, 3, 1)]  # fmt: skip
    props = ["Name", "BytesTotalPersec", "CurrentBandwidth", "PacketsReceivedErrors", "PacketsOutboundErrors"]
    return cls(props, [dict(zip(props, r, strict=True)) for r in rows])


def nic_adapters(v: str) -> dict[str, Any]:
    rows = [("Intel(R) Ethernet Controller X710", "Ethernet", True, 10_000_000_000, "02:00:00:00:10:01"),
            ("Intel(R) Ethernet Controller X710 #2", "Ethernet 2", True, 10_000_000_000, "02:00:00:00:10:02"),
            ("WAN Miniport (IP)", None, None, None, None)]  # fmt: skip
    props = ["Name", "NetConnectionID", "NetEnabled", "Speed", "MACAddress"]
    return cls(props, [dict(zip(props, r, strict=True)) for r in rows])


EVENTS = [
    # log, type (1 error, 2 warning, 3 information), code, source, time, message
    ("System", 1, 7031, "Service Control Manager", "2026-12-03T22:10:00Z",
     "The QA Application Service service terminated unexpectedly. It has done this 1 time(s)."),
    ("System", 2, 129, "storahci", "2026-12-03T22:40:00Z", "Reset to device, \\Device\\RaidPort0, was issued."),
    ("System", 3, 7036, "Service Control Manager", "2026-12-03T23:00:00Z",
     "The Windows Time service entered the running state."),
    ("System", 1, 41, "Microsoft-Windows-Kernel-Power", "2026-12-03T23:20:00Z",
     "The system has rebooted without cleanly shutting down first."),
    ("Application", 1, 1000, "Application Error", "2026-12-03T22:30:00Z",
     "Faulting application name: qa-app.exe, version 1.2.3"),
    ("Application", 2, 1530, "User Profile Service", "2026-12-03T23:05:00Z",
     "Windows detected your registry file is still in use by other applications or services."),
    ("Application", 3, 1033, "MsiInstaller", "2026-12-03T23:10:00Z", "Windows Installer installed the product."),
]  # fmt: skip
EVENT_TYPE = {1: "Error", 2: "Warning", 3: "Information", 5: "Audit Failure"}


def event_log(v: str) -> dict[str, Any]:
    props = ["Logfile", "RecordNumber", "EventCode", "EventType", "Type", "SourceName", "TimeWritten",
             "TimeGenerated", "Message", "ComputerName"]  # fmt: skip
    rows = []
    numbers = {"System": 4000, "Application": 9000}
    for log, et, code, src, t, msg in EVENTS:
        numbers[log] += 1
        rows.append({"Logfile": log, "RecordNumber": numbers[log], "EventCode": code, "EventType": et,
                     "Type": EVENT_TYPE[et], "SourceName": src, "TimeWritten": t, "TimeGenerated": t,
                     "Message": msg, "ComputerName": COMPUTER})  # fmt: skip
    return cls(props, rows)


def processes(v: str) -> dict[str, Any]:
    rows = [("System", 4, 155_648, 4521, 210, None), ("svchost.exe", 1044, 48_234_496, 812, 21,
            "C:\\Windows\\system32\\svchost.exe -k NetworkService"),
            ("qa-app.exe", 4242, 512_000_000, 1300, 44, "C:\\qa\\qa-app.exe --qa-token=never-read-this")]  # fmt: skip
    props = ["Name", "ProcessId", "WorkingSetSize", "HandleCount", "ThreadCount", "CommandLine", "ExecutablePath"]
    return cls(props, [{"Name": n, "ProcessId": p, "WorkingSetSize": ws, "HandleCount": h, "ThreadCount": t,
                        "CommandLine": c, "ExecutablePath": None} for n, p, ws, h, t, c in rows])  # fmt: skip


GROUPS = [
    ("Administrators", "S-1-5-32-544"), ("Account Operators", "S-1-5-32-548"), ("Server Operators", "S-1-5-32-549"),
    ("Print Operators", "S-1-5-32-550"), ("Backup Operators", "S-1-5-32-551"), ("Users", "S-1-5-32-545"),
    ("Remote Management Users", "S-1-5-32-580"), ("Performance Monitor Users", "S-1-5-32-558"),
    ("Event Log Readers", "S-1-5-32-573"), ("Hyper-V Administrators", "S-1-5-32-578"),
]  # fmt: skip


def groups(v: str) -> dict[str, Any]:
    props = ["Name", "SID", "LocalAccount", "Domain", "Caption"]
    return cls(props, [{"Name": n, "SID": s, "LocalAccount": True, "Domain": COMPUTER,
                        "Caption": f"{COMPUTER}\\{n}"} for n, s in GROUPS])  # fmt: skip


BUILDERS = {
    "root/cimv2": {
        "Win32_OperatingSystem": operating_system,
        "Win32_PerfFormattedData_PerfOS_Processor": processor,
        "Win32_PerfRawData_PerfOS_Processor": processor_raw,
        "Win32_PerfFormattedData_PerfOS_Memory": memory,
        "Win32_Volume": volumes,
        "Win32_Service": services,
        "Win32_PerfFormattedData_Tcpip_NetworkInterface": nic_perf,
        "Win32_NetworkAdapter": nic_adapters,
        "Win32_NTLogEvent": event_log,
        "Win32_Process": processes,
        "Win32_Group": groups,
        # Win32_GroupUser is built per profile by the server (membership depends on the account)
    },
}
DATETIME_PROPERTIES = {"LastBootUpTime", "TimeWritten", "TimeGenerated", "InstallDate"}


# ------------------------------------------------------------------------------------------------ registry
def registry(v: str) -> dict[str, Any]:
    """StdRegProv keys; pending-reboot markers differ per version (synthetic choices for the tests):
    2019 — Component Based Servicing\\RebootPending; 2022 — PendingFileRenameOperations; 2025 — Windows Update
    RebootRequired; the others none."""
    cbs = "SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Component Based Servicing"
    wu = "SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\WindowsUpdate\\Auto Update"
    sm = "SYSTEM\\CurrentControlSet\\Control\\Session Manager"
    upd = "SOFTWARE\\Microsoft\\Updates"
    keys: dict[str, Any] = {
        cbs: {"subkeys": ["Packages", "SessionsPending"], "values": {}},
        wu: {"subkeys": ["Results"], "values": {}},
        sm: {"subkeys": ["Environment", "Memory Management"], "values": {}},
        upd: {"subkeys": [], "values": {"UpdateExeVolatile": {"type": "dword", "value": 0}}},
        "SYSTEM\\CurrentControlSet\\Services": {"subkeys": ["W32Time", "WinRM"], "values": {}},
        "SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Run": {"subkeys": [], "values": {}},
    }
    if v == "2019":
        keys[cbs]["subkeys"].append("RebootPending")
    if v == "2022":
        keys[sm]["values"]["PendingFileRenameOperations"] = {
            "type": "multi_string", "value": ["\\??\\C:\\qa\\old.dll", ""]}  # fmt: skip
    if v == "2025":
        keys[wu]["subkeys"].append("RebootRequired")
    return keys


# ------------------------------------------------------------------------------------------------ write
def build(v: str) -> dict[str, Any]:
    classes = {ns: {c: fn(v) for c, fn in table.items()} for ns, table in BUILDERS.items()}
    return {"classes.json": classes, "registry.json": registry(v)}


def dump(doc: Any) -> str:
    return json.dumps(doc, indent=1, sort_keys=True, ensure_ascii=False) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", type=Path, default=FIXTURES)
    ap.add_argument("--check", action="store_true", help="compare with the files on disk, write nothing")
    a = ap.parse_args()
    differ = []
    for v in VERSIONS:
        for name, doc in build(v).items():
            p = a.out / v / name
            text = dump(doc)
            if a.check:
                if not p.is_file() or p.read_text(encoding="utf-8") != text:
                    differ.append(str(p))
                continue
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8")
    if differ:
        print("fixtures differ from build_fixtures.py:\n  " + "\n  ".join(differ), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
