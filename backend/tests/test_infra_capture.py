# ruff: noqa: E501  (table-like fixtures read best one case per line)
"""[infra-S2] S2-Q4 — `netmon infra-capture`: sanitised capture of a binding's REST answers as
ONTAP-mock fixtures (netmon/infra/harness/capture.py).

Done criteria of the plan: a capture of the mock round-trips through the mock unchanged except
the placeholders; no original name / address / serial / password string in the output
(asserted); a binding whose feature is OFF is refused.

[infra-S3] S3-Q4 — the same for `winrm` bindings: WS-Man answers → WS-Man simulator fixtures
(tests/sim/winrm/server.py --capture). Pure: the WQL reading, the fixture builder (WHERE values,
merging, registry), the sanitiser (computer / domain / account names, SIDs, GUIDs, addresses,
MACs, serials, labels, mount paths; event messages and registry strings redacted unless
--keep-free-text). Against the simulator: every query of windows_server and windows_app_generic
captured, no original identifying value or password in the file, served by the simulator and
captured again → the same file and the same query results; the request log holds only the
read-only operations. The database path (`capture_binding` on a winrm binding) waits for the
`winrm` credential kind (S3-06).
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from netmon.infra.harness import capture as cap
from tests.conftest import requires_db
from tests.conftest_ontap import ONTAP_DIR, OntapMock
from tests.conftest_winrm import WINRM_DIR, WinrmSim

FIX = ONTAP_DIR / "fixtures" / "9.12.1"


def _fixture(name: str) -> Any:
    return json.loads((FIX / name).read_text(encoding="utf-8"))


# ------------------------------------------------------------------ sanitising (pure)
SAMPLE: dict[str, Any] = {
    "/api/cluster": {
        "name": "acme-prod-cl1",
        "uuid": "3f1c2a7e-1111-4a2b-9c3d-0123456789ab",
        "contact": "storage-team@acme.example",
        "location": "Building 7, rack 12",
        "management_interfaces": [{"name": "cluster_mgmt", "ip": {"address": "10.20.30.40"}}],
        "version": {"full": "NetApp Release 9.12.1P3: Mon Jan 01 00:00:00 UTC 2024"},
    },
    "/api/storage/volumes": {
        "records": [
            {
                "uuid": "aaaaaaaa-0000-4000-8000-000000000001",
                "name": "payroll_db",
                "svm": {"name": "svm_finance", "uuid": "bbbbbbbb-0000-4000-8000-000000000002"},
                "state": "online",
                "space": {"size": 1000, "used": 400},
                "aggregates": [{"name": "aggr_ssd_01"}],
                "nas": {"path": "/payroll_db"},
            }
        ]
    },
    "/api/storage/luns": {
        "records": [
            {
                "uuid": "cccccccc-0000-4000-8000-000000000003",
                "name": "/vol/payroll_db/lun0",
                "svm": {"name": "svm_finance"},
                "serial_number": "wDDz9]Q3abcd",
                "location": {"volume": {"name": "payroll_db"}},
            }
        ]
    },
    "/api/network/ethernet/ports": {
        "records": [
            {
                "uuid": "dddddddd-0000-4000-8000-000000000004",
                "name": "e0a",
                "mac_address": "00:a0:98:12:34:56",
                "node": {"name": "acme-prod-cl1-01"},
            }
        ]
    },  # fmt: skip
    "/api/snapmirror/relationships": {
        "records": [
            {
                "uuid": "eeeeeeee-0000-4000-8000-000000000005",
                "source": {"path": "svm_finance:payroll_db", "svm": {"name": "svm_finance"}},
                "destination": {"path": "svm_dr:payroll_db_dst", "svm": {"name": "svm_dr"}},
                "lag_time": "PT1H",
            }
        ]
    },
    "/api/support/ems/events": {
        "records": [
            {
                "index": 7,
                "node": {"name": "acme-prod-cl1-01"},
                "message": {"name": "wafl.vol.full", "severity": "error"},
                "log_message": "Volume payroll_db@vserver:svm_finance is full; LIF at 10.20.30.41 "
                "and fe80::1ff:fe23:4567:890a; contact admin@acme.example; SMB server "
                "FILESRV07 (filesrv07.corp.acme-intra.example) is not responding",
            }
        ]
    },
}


def test_sanitize_replaces_names_addresses_serials_uuids_everywhere() -> None:
    clean, s = cap.sanitize(SAMPLE)
    text = json.dumps(clean)
    for original in (
        "acme",
        "FILESRV07",
        "filesrv07",
        "corp.",
        "payroll_db",
        "svm_finance",
        "svm_dr",
        "aggr_ssd_01",
        "10.20.30.40",
        "10.20.30.41",
        "fe80::1ff:fe23:4567:890a",
        "00:a0:98:12:34:56",
        "wDDz9]Q3abcd",
        "Building 7",
        "3f1c2a7e-1111-4a2b-9c3d-0123456789ab",
    ):
        assert original not in text, original
    assert all(o not in text for o in s.originals())
    vol = clean["/api/storage/volumes"]["records"][0]
    # stable: one original → one placeholder, inside paths and messages too
    assert (
        vol["name"] == "vol-1" and vol["svm"]["name"] == "svm-1" and vol["nas"]["path"] == "/vol-1"
    )
    sm = clean["/api/snapmirror/relationships"]["records"][0]
    assert sm["source"]["path"] == "svm-1:vol-1"
    assert sm["destination"]["path"].startswith(s.names["svm_dr"] + ":")
    lun = clean["/api/storage/luns"]["records"][0]
    assert lun["serial_number"] == "SERIAL-0001" and lun["location"]["volume"]["name"] == "vol-1"
    # free text is safe by default: only its length class is left
    ems = clean["/api/support/ems/events"]["records"][0]["log_message"]
    assert ems == "[text: 128+ chars]", ems
    assert clean["/api/cluster"]["contact"] == "[text: 1-31 chars]"
    assert clean["/api/cluster"]["location"] == "[text: 1-31 chars]"
    assert clean["/api/cluster"]["management_interfaces"][0]["ip"]["address"].startswith("192.0.2.")
    # what is not identifying stays as it is
    assert vol["state"] == "online" and vol["space"] == {"size": 1000, "used": 400}
    assert clean["/api/network/ethernet/ports"]["records"][0]["name"] == "e0a"
    assert clean["/api/support/ems/events"]["records"][0]["message"]["name"] == "wafl.vol.full"
    assert clean["/api/cluster"]["version"] == SAMPLE["/api/cluster"]["version"]
    assert (
        clean["/api/storage/volumes"]["records"][0]["uuid"]
        == "00000000-0000-4000-8000-000000000002"
    )
    # idempotent on its own output (the mock round trip relies on it)
    again, _ = cap.sanitize(clean)
    assert again == clean


def test_keep_free_text_opt_in_still_masks_names_hosts_and_addresses() -> None:
    clean, _ = cap.sanitize(SAMPLE, keep_text=True)
    ems = clean["/api/support/ems/events"]["records"][0]["log_message"]
    assert "vol-1@vserver:svm-1" in ems and "user@example.invalid" in ems and "2001:db8::" in ems
    # an FQDN inside a log message → a host placeholder
    assert "filesrv07.corp.acme-intra.example" not in ems and "(host-1.example.invalid)" in ems
    assert "10.20.30.41" not in ems and "acme" not in ems
    # a bare host name the capture knows nothing about stays in kept text: hence the opt-in only,
    # with a warning (the default above drops it)
    assert "FILESRV07" in ems
    assert "Building 7" in clean["/api/cluster"]["location"]
    doc = cap.document(
        SAMPLE, [], release="9.12.1", template={"id": "t"}, today="d", keep_text=True
    )
    assert doc["free_text"] == "kept" and "FREE TEXT KEPT" in doc["_comment"]
    assert cap.document(SAMPLE, [], release=None, template={}, today="d")["free_text"] == "redacted"


def test_fqdn_and_host_keys_anywhere() -> None:
    eps = {
        "/api/name-services/dns": {
            "records": [
                {"uuid": "11111111-0000-4000-8000-000000000009", "domains": ["corp.acme.example"],
                 "servers": ["10.1.1.1", "ns1.acme.example"]},
            ]
        },
        "/api/cluster": {"name": "cl1x", "uuid": "22222222-0000-4000-8000-00000000000a",
                         "ntp_server": "time.acme.example", "path": "/mnt/acme.example.net/x"},
    }  # fmt: skip
    clean, _ = cap.sanitize(eps)
    text = json.dumps(clean)
    assert "acme" not in text and "10.1.1.1" not in text
    rec = clean["/api/name-services/dns"]["records"][0]
    assert rec["domains"] == ["host-1.example.invalid"]
    assert rec["servers"][0].startswith("192.0.2.") and rec["servers"][1].endswith(
        ".example.invalid"
    )
    assert clean["/api/cluster"]["path"].startswith("/mnt/host-")


def test_refusal_rules() -> None:
    snap = {"template": {"id": "netapp_ontap", "requires": {"feature": "infra_storage"}}}
    snap["queries"] = [{"id": "about", "kind": "rest_get"}]
    assert cap.refusal(snap, {"infra_storage": False}) == "the feature infra_storage is turned off"
    assert cap.refusal(snap, {"infra_storage": True}) is None
    snap2 = {"template": {"id": "x", "requires": {"feature": "infra_storage"}}}
    snap2["queries"] = [{"id": "q", "variants": [{"kind": "http_get"}]}]
    assert "no rest_get or winrm query" in str(cap.refusal(snap2, {"infra_storage": True}))
    # [infra-S3] S3-Q4: a winrm binding is capturable, under its own feature
    snap3 = {"template": {"id": "windows_server", "requires": {"feature": "infra_servers"}}}
    snap3["queries"] = [{"id": "os", "variants": [{"kind": "wmi_class"}]}]
    assert cap.refusal(snap3, {"infra_servers": False}) == "the feature infra_servers is turned off"
    assert cap.refusal(snap3, {"infra_servers": True}) is None
    assert cap.source_of(snap3) == "winrm" and cap.source_of(snap) == "rest"
    assert "declares no feature" in str(cap.refusal({"template": {"id": "y"}}, {}))


def test_cli_registers_infra_capture(capsys: pytest.CaptureFixture[str]) -> None:
    from netmon import cli

    with pytest.raises(SystemExit) as e:
        cli.main(["infra-capture", "--help"])
    assert e.value.code == 0
    out = capsys.readouterr().out
    assert "--binding" in out and "--out" in out


# ------------------------------------------------------------------ against the mock
NODE = ["name", "uuid"]
QUERIES: list[tuple[str, str, list[str], bool, dict[str, Any]]] = [
    ("about", "/api/cluster", ["name", "uuid", "version.full"], False, {}),
    (
        "nodes",
        "/api/cluster/nodes",
        [*NODE, "state", "serial_number", "ha.partners.name"],
        True,
        {},
    ),
    (
        "takeover_check",
        "/api/cluster/nodes",
        [*NODE, "ha.takeover.state"],  # the 9.12.1 variant (9.12.1P5 refuses takeover_check)
        True,
        {},
    ),
    (
        "volumes",
        "/api/storage/volumes",
        [*NODE, "svm.name", "state", "space.size", "space.used"],
        True,
        {},
    ),
    ("luns", "/api/storage/luns", [*NODE, "svm.name", "serial_number", "status.mapped"], True, {}),
    ("lifs", "/api/network/ip/interfaces", [*NODE, "svm.name", "state", "ip.address"], True, {}),
    (
        "snapmirror",
        "/api/snapmirror/relationships",
        ["uuid", "source.path", "destination.path", "lag_time"],
        True,
        {"list_destinations_only": True},
    ),
    (
        "ems",
        "/api/support/ems/events",
        ["index", "time", "node.name", "message.severity", "log_message"],
        True,
        {"message.severity": ["emergency", "alert", "error"]},
    ),
]


def _resolved() -> list[Any]:
    from netmon.infra.collector.interface import ResolvedQuery

    out = []
    for qid, path, select, paged, query in QUERIES:
        fields: dict[str, Any] = {
            "path": path,
            "select": select,
            "rows": "/records" if paged else None,
            "extract": [{"field": "name", "json_pointer": "/name"}],
            "login": "basic",
            "query": query,
        }
        if paged:
            fields["paging"] = {
                "style": "next_link",
                "link": "/_links/next/href",
                "page_size_param": "max_records",
            }
            fields["server_timeout_param"] = "return_timeout"
        out.append(
            ResolvedQuery(binding_id=1, query_id=qid, kind="rest_get", fields=fields, timeout_s=30)
        )
    return out


async def _capture(m: OntapMock) -> dict[str, Any]:
    from netmon.infra import kinds
    from netmon.infra.bindings import preview as pv
    from netmon.infra.collector.interface import CredentialHandle, DeviceRef, ExecCtx

    if kinds.get("rest_get") is None:
        pytest.skip("kind rest_get (S2-01) is not in this build")
    secret = {"auth": "basic", "username": m.username(), "password": m.password, "port": m.port,
              "verify_tls": True, "ca_pem": m.ca_pem}  # fmt: skip

    async def open_credential(_: Any) -> dict[str, Any]:
        return secret

    runner = cap.recording_runner(pv.Runner)(
        DeviceRef(id=1, name="qa-cluster", host=m.host, infra_kind="service"),
        ExecCtx(),
        credentials={"storage_api": CredentialHandle("storage_api", "node:1")},
        open_credential=open_credential,
    )
    results = await cap.run_queries(_resolved(), runner)
    assert [r["status"] for r in results] == ["ok"] * len(QUERIES), results
    endpoints = cap.endpoints_of(runner.recorder.pages)
    tpl = {"id": "netapp_ontap", "version": 1}
    return cap.document(endpoints, results, release=m.release, template=tpl, today="2026-12-03")


def _originals() -> list[str]:
    """Identifying values of the fixtures the capture read (names, UUIDs, addresses, serials)."""
    out = [
        "qa-cluster-01",
        "svm1",
        "svm_dr",
        "vol_svm1_001",
        "svm2_data1",
        "QA0000000001",
        "QAlun0000001",
    ]
    out += ["198.51.100.11", "203.0.113.31", _fixture("cluster.json")["uuid"]]
    out += [v["uuid"] for v in _fixture("storage_volumes.json")["records"][:5]]
    return out


async def test_capture_of_the_mock_is_sanitised_and_round_trips(
    ontap_mock_factory: Callable[..., OntapMock], tmp_path: Path
) -> None:
    m1 = ontap_mock_factory()
    doc = await _capture(m1)
    text = json.dumps(doc)
    for o in _originals():
        assert o not in text, o
    assert m1.password not in text and m1.username() not in text
    assert (
        f"{m1.host}:{m1.port}" not in text
        and "Authorization" not in text
        and "max_records" not in text
    )
    assert doc["_comment"].startswith(
        "NetworkMonitor infra-capture of a netapp_ontap binding, release 9.12.1"
    )
    assert doc["format"] == cap.FORMAT and doc["captured_at"] == "2026-12-03"
    eps = doc["endpoints"]
    # unchanged except the placeholders: counts and the non-identifying values
    fx = _fixture("storage_volumes.json")["records"]
    vols = eps["/api/storage/volumes"]["records"]
    assert len(vols) == len(fx) == 40
    assert sorted((v["state"], v["space"]["size"], v["space"]["used"]) for v in vols) == sorted(
        (v["state"], v["space"]["size"], v["space"]["used"]) for v in fx
    )
    # the two node queries are merged into one record per node
    nodes = eps["/api/cluster/nodes"]["records"]
    assert len(nodes) == 2 and all("takeover" in n["ha"] and "serial_number" in n for n in nodes)
    assert {n["serial_number"] for n in nodes} == {"SERIAL-0001", "SERIAL-0002"}
    assert len(eps["/api/support/ems/events"]["records"]) == 9

    # served by the mock, captured again: the same file
    f = tmp_path / "capture.json"
    f.write_text(json.dumps(doc), encoding="utf-8")
    m2 = ontap_mock_factory(capture=f)
    doc2 = await _capture(m2)
    assert doc2["endpoints"] == doc["endpoints"]
    assert doc2["queries"] == doc["queries"]


# ------------------------------------------------------------------ the database path
@requires_db
async def test_capture_binding_refuses_unknown_binding(rt: Any) -> None:
    with pytest.raises(cap.CaptureError, match="binding 987654 not found"):
        await cap.capture_binding(rt.sessionmaker, 987654)


# ------------------------------------------------------------------ [infra-S3] S3-Q4 WinRM (pure)
def test_parse_wql_of_the_product_builder() -> None:
    from netmon.infra.winrm import wql

    text = wql.select("Win32_NTLogEvent", ["RecordNumber", "Message"], [
        {"property": "Logfile", "op": "eq", "value": 'Sys "AND" x'},
        {"property": "EventType", "op": "in", "value": [1, 2]},
        {"property": "RecordNumber", "op": "gt", "value": 7},
        {"property": "SourceName", "op": "prefix", "value": "a_b"},
        {"property": "DriveType", "op": "eq", "value": None},
        {"property": "NetEnabled", "op": "eq", "value": True},
    ])  # fmt: skip
    cls, props, fixed, named = cap.parse_wql(text)  # type: ignore[misc]
    assert cls == "Win32_NTLogEvent" and props == ["RecordNumber", "Message"]
    assert fixed == {
        "Logfile": 'Sys "AND" x',
        "EventType": 1,
        "DriveType": None,
        "NetEnabled": True,
    }
    assert named == [
        "Logfile",
        "EventType",
        "RecordNumber",
        "SourceName",
        "DriveType",
        "NetEnabled",
    ]
    assert cap.parse_wql("DELETE FROM x") is None


def _call(query: str, rows: list[dict[str, Any]], **kw: Any) -> cap.WsmanCall:
    return cap.WsmanCall("enumerate", "root/cimv2", query=query, rows=rows, **kw)


def test_fixtures_merge_rows_fix_where_values_and_build_the_registry() -> None:
    calls = [
        _call('SELECT Name, State FROM Win32_Service WHERE StartMode = "Auto"',
              [{"Name": "a", "State": "Running"}]),
        _call("SELECT Name, ProcessId FROM Win32_Service", [{"Name": "a", "ProcessId": 4}, {"Name": "b", "ProcessId": 0}]),
        _call('SELECT RecordNumber FROM Win32_NTLogEvent WHERE Logfile = "System" AND RecordNumber > 3',
              [{"RecordNumber": 5}]),
        _call('SELECT RecordNumber, Message FROM Win32_NTLogEvent WHERE Logfile = "System"',
              [{"RecordNumber": 5, "Message": "m"}]),
        _call("SELECT Name, DelayedAutoStart FROM Win32_Service", [], error="error", wmi_code=0x80041017),
        _call("SELECT Name FROM Win32_Missing", [], error="not_present"),
        cap.WsmanCall("invoke", "root/default", cls="StdRegProv", method="EnumKey",
                      args={"hDefKey": str(cap.HKLM), "sSubKeyName": "SOFTWARE\\K"},
                      out={"sNames": ["RebootPending"], "ReturnValue": "0"}),
        cap.WsmanCall("invoke", "root/default", cls="StdRegProv", method="GetMultiStringValue",
                      args={"hDefKey": str(cap.HKLM), "sSubKeyName": "SYSTEM\\S", "sValueName": "P"},
                      out={"sValue": "\\??\\C:\\x", "ReturnValue": "0"}),
        cap.WsmanCall("invoke", "root/default", cls="StdRegProv", method="GetDWORDValue",
                      args={"hDefKey": str(cap.HKLM), "sSubKeyName": "SOFTWARE\\Gone", "sValueName": "x"},
                      out={"ReturnValue": "2"}),
    ]  # fmt: skip
    classes, reg = cap.winrm_fixtures(calls)
    svc = classes["root/cimv2"]["Win32_Service"]
    assert svc["properties"] == [
        "Name",
        "State",
        "StartMode",
        "ProcessId",
    ]  # never DelayedAutoStart
    assert svc["instances"] == [
        {"StartMode": "Auto", "Name": "a", "State": "Running", "ProcessId": 4},
        {"Name": "b", "ProcessId": 0},
    ]
    assert classes["root/cimv2"]["Win32_NTLogEvent"]["instances"] == [
        {"Logfile": "System", "RecordNumber": 5, "Message": "m"}
    ]
    assert "Win32_Missing" not in classes["root/cimv2"]
    assert reg == {
        "SOFTWARE\\K": {"subkeys": ["RebootPending"], "values": {}},
        "SYSTEM\\S": {"subkeys": [], "values": {"P": {"type": "multi_string", "value": ["\\??\\C:\\x"]}}},
    }  # fmt: skip


WIN_SAMPLE: dict[str, Any] = {
    "root/cimv2": {
        "Win32_OperatingSystem": {"properties": [], "instances": [
            {"CSName": "FIN-SQL-07", "Caption": "Microsoft Windows Server 2022 Standard", "Version": "10.0.20348",
             "ProductType": 3, "LastBootUpTime": "2026-11-28T04:45:00Z", "Organization": "Acme Finance Ltd"}]},
        "Win32_Group": {"properties": [], "instances": [
            {"Caption": "FIN-SQL-07\\Administrators", "Domain": "FIN-SQL-07", "Name": "Administrators",
             "SID": "S-1-5-32-544"},
            {"Caption": "ACMECORP\\SQL Admins", "Domain": "ACMECORP", "Name": "SQL Admins",
             "SID": "S-1-5-21-1111111111-2222222222-3333333333-1105"}]},
        "Win32_GroupUser": {"properties": [], "instances": [
            {"GroupComponent": '\\\\FIN-SQL-07\\root\\cimv2:Win32_Group.Domain="FIN-SQL-07",Name="Administrators"',
             "PartComponent": '\\\\FIN-SQL-07\\root\\cimv2:Win32_UserAccount.Domain="ACMECORP",Name="jdoe.admin"'}]},
        "Win32_Service": {"properties": [], "instances": [
            {"Name": "MSSQL$PAYROLL", "DisplayName": "SQL Server (PAYROLL)", "StartName": "ACMECORP\\svc-sql",
             "State": "Running", "Description": "Provides storage for payroll of Acme"},
            {"Name": "W32Time", "DisplayName": "Windows Time", "StartName": "LocalSystem", "State": "Running"}]},
        "Win32_Volume": {"properties": [], "instances": [
            {"DeviceID": "\\\\?\\Volume{1b2c3d4e-0000-4000-8000-00000000abcd}\\", "Name": "E:\\Mount\\PayrollLogs\\",
             "Label": "Payroll-Logs", "SerialNumber": 123456789},
            {"DeviceID": "\\\\?\\Volume{9f9f9f9f-0000-4000-8000-00000000abcd}\\", "Name": "C:\\", "Label": "System",
             "SerialNumber": "A1B2C3"}]},
        "Win32_NetworkAdapter": {"properties": [], "instances": [
            {"Name": "Intel(R) Ethernet X710", "NetConnectionID": "Payroll-VLAN", "MACAddress": "3C:FD:FE:12:34:56"},
            {"Name": "Intel(R) Ethernet X710 #2", "NetConnectionID": "Ethernet 2", "MACAddress": "3C:FD:FE:12:34:57"}]},
        "Win32_NTLogEvent": {"properties": [], "instances": [
            {"Logfile": "System", "RecordNumber": 9, "ComputerName": "fin-sql-07.corp.acme.example",
             "User": "ACMECORP\\jdoe.admin", "SourceName": "Service Control Manager", "EventCode": 7031,
             "Message": "The SQL service of FIN-SQL-07 (10.20.30.40) stopped; logon jdoe.admin@acme.example",
             "InsertionStrings": ["FIN-SQL-07", "10.20.30.40"]}]},
    }
}  # fmt: skip
WIN_REG = {
    "SYSTEM\\CurrentControlSet\\Control\\Session Manager": {"subkeys": [], "values": {
        "PendingFileRenameOperations": {"type": "multi_string", "value": ["\\??\\C:\\Users\\jdoe.admin\\a.dll", ""]}}},
    "SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Component Based Servicing": {
        "subkeys": ["RebootPending", "Packages"], "values": {}},
}  # fmt: skip
WIN_ORIGINALS = ["FIN-SQL-07", "fin-sql-07", "ACMECORP", "jdoe.admin", "svc-sql", "1111111111", "corp.acme",
                 "1b2c3d4e-0000", "9f9f9f9f-0000", "10.20.30.40", "3C:FD:FE", "3c:fd:fe", "Payroll-Logs",
                 "PayrollLogs", "Payroll-VLAN", "123456789", "A1B2C3", "Acme"]  # fmt: skip


def test_winrm_sanitiser_masks_identities_and_redacts_free_text() -> None:
    clean, reg, s = cap.sanitize_winrm(WIN_SAMPLE, WIN_REG)
    text = json.dumps([clean, reg])
    for o in WIN_ORIGINALS:
        assert o not in text, o
    c = clean["root/cimv2"]
    os_ = c["Win32_OperatingSystem"]["instances"][0]
    assert os_["CSName"] == "HOST-1" and os_["Caption"] == "Microsoft Windows Server 2022 Standard"
    assert os_["Version"] == "10.0.20348" and os_["LastBootUpTime"] == "2026-11-28T04:45:00Z"
    assert os_["Organization"].startswith("[text: ")  # not a known-safe property: free text
    g = c["Win32_Group"]["instances"]
    assert (g[0]["Caption"], g[0]["Domain"], g[0]["SID"]) == (
        "HOST-1\\Administrators",
        "HOST-1",
        "S-1-5-32-544",
    )
    assert (
        g[1]["Domain"].startswith("DOMAIN-") and g[1]["Caption"] == f"{g[1]['Domain']}\\SQL Admins"
    )
    assert g[1]["SID"] == "S-1-5-21-0-0-1-1105"  # domain part masked, RID kept
    gu = c["Win32_GroupUser"]["instances"][0]
    assert (
        gu["GroupComponent"]
        == '\\\\HOST-1\\root\\cimv2:Win32_Group.Domain="HOST-1",Name="Administrators"'
    )
    assert 'Name="user-' in gu["PartComponent"]
    sv = c["Win32_Service"]["instances"]
    assert sv[0]["StartName"].startswith("DOMAIN-") and "\\user-" in sv[0]["StartName"]
    assert sv[0]["Description"].startswith("[text: ") and sv[1]["StartName"] == "LocalSystem"
    assert sv[0]["Name"] == "MSSQL$PAYROLL"  # software / instance names are kept (documented)
    vol = c["Win32_Volume"]["instances"]
    assert vol[0]["Name"] == "E:\\mount-1\\" and vol[1]["Name"] == "C:\\"
    assert vol[0]["Label"].startswith("label-") and vol[0]["DeviceID"].startswith(
        "\\\\?\\Volume{00000000-0000-4000-8000-"
    )
    assert vol[0]["SerialNumber"] == 123456789 or vol[0]["SerialNumber"].startswith("SERIAL-")
    assert vol[1]["SerialNumber"].startswith("SERIAL-")
    nic = c["Win32_NetworkAdapter"]["instances"]
    assert (
        nic[0]["NetConnectionID"].startswith("nic-") and nic[1]["NetConnectionID"] == "Ethernet 2"
    )
    assert nic[0]["MACAddress"].startswith("02:00:00:00:")
    ev = c["Win32_NTLogEvent"]["instances"][0]
    assert ev["Message"].startswith("[text: ") and all(
        x.startswith("[text: ") for x in ev["InsertionStrings"]
    )
    assert ev["ComputerName"].endswith(".example.invalid") and ev["User"].startswith("DOMAIN-")
    assert ev["SourceName"] == "Service Control Manager" and ev["EventCode"] == 7031
    k = "SYSTEM\\CurrentControlSet\\Control\\Session Manager"
    assert reg[k]["values"]["PendingFileRenameOperations"]["value"][0].startswith("[text: ")
    assert (
        reg[k]["values"]["PendingFileRenameOperations"]["value"][1] == ""
    )  # emptiness kept (pending = non-empty)
    assert (
        reg["SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Component Based Servicing"]["subkeys"][0]
        == "RebootPending"
    )
    # stable: the same input → the same placeholders; a sanitised capture sanitised again is unchanged
    assert cap.sanitize_winrm(WIN_SAMPLE, WIN_REG)[:2] == (clean, reg)
    assert cap.sanitize_winrm(clean, reg)[:2] == (clean, reg)
    assert set(WIN_ORIGINALS[:3]) <= {o.upper() for o in s.originals()} | set(s.originals())


def test_winrm_keep_free_text_still_masks_names_sids_and_addresses() -> None:
    clean, reg, _ = cap.sanitize_winrm(WIN_SAMPLE, WIN_REG, keep_text=True)
    ev = clean["root/cimv2"]["Win32_NTLogEvent"]["instances"][0]
    assert ev["Message"].startswith("The SQL service of HOST-1 (192.0.2.")
    assert "user@example.invalid" in ev["Message"]  # the e-mail rule
    assert "jdoe" not in ev["Message"] and "acme" not in ev["Message"]
    assert ev["InsertionStrings"][0] == "HOST-1"
    text = json.dumps([clean, reg])
    for o in ("FIN-SQL-07", "ACMECORP", "jdoe.admin", "10.20.30.40", "1111111111"):
        assert o not in text, o
    assert "Provides storage for payroll" in text  # free text kept on request


# ------------------------------------------------------------------ [infra-S3] S3-Q4 against the simulator
def _win_queries() -> list[tuple[str, Any]]:
    """Every query of both Windows templates, resolved with default params (as a binding would)."""
    from netmon.infra.collector.interface import ResolvedQuery
    from netmon.templates import schema2
    from tests.test_infra_windows_templates import _defaults, _tpl

    out = []
    for tid in ("windows_server", "windows_app_generic"):
        t = _tpl(tid)
        params = _defaults(t)
        if tid == "windows_app_generic":
            params.update(services=["W32Time"], processes=["lsass.exe"])
        from netmon.infra.bindings import resolve  # [infra-S3] S3-11: for_each copies per item

        for q in resolve.expand(t, params)[0]:
            var = q["variants"][0] if q.get("variants") else q
            fields = schema2.substitute_refs(var["fields"], params)
            out.append(
                (tid, ResolvedQuery(1, f"{tid}.{q['id']}", var["kind"], fields, timeout_s=30))
            )
    return out


def _add_events(sim: WinrmSim) -> None:
    """Two event-log records inside the look-back (the fixture's are older)."""
    sim.eventlog_add(
        "System",
        {
            "type": 1,
            "code": 7031,
            "source": "Service Control Manager",
            "message": f"The service on {sim.info['server_name']} stopped (QA-WIN-01)",
        },
    )
    sim.eventlog_add("Application", {"type": 1, "code": 1000, "source": "Application Error",
                                     "message": "Faulting application qa-app.exe"})  # fmt: skip


async def _win_capture(
    sim: WinrmSim, keep_text: bool = False, add_events: bool = True
) -> tuple[dict[str, Any], dict[str, Any]]:
    """(capture document, {query id: (status, rows)}) of one collection of every query, then a
    second collection (what the product reads from this server). `add_events`: `_add_events`
    first (not for a served capture, which already holds them)."""
    from urllib.parse import urlsplit

    from netmon.infra import kinds
    from netmon.infra.collector.interface import DeviceRef, ExecCtx
    from netmon.infra.winrm.session import WinrmSession

    if add_events:
        _add_events(sim)
    s = WinrmSession()
    secret = {"auth": "basic", "username": sim.username(), "password": sim.password,
              "port": urlsplit(sim.https_url).port, "ca_pem": sim.ca_pem}  # fmt: skip
    await s.open(DeviceRef(1, "srv", sim.host), secret)
    qs = [q for _t, q in _win_queries()]
    try:
        doc = await cap.capture_winrm(s, qs, ExecCtx(), template={"id": "windows_server", "version": 1},
                                      today="2026-12-04", keep_text=keep_text, hosts=["srv", sim.host],
                                      accounts=[sim.username()])  # fmt: skip
        results = {}
        for q in qs:
            res = await kinds.get(q.kind).execute(s, q, ExecCtx())  # type: ignore[union-attr]
            results[q.query_id] = (res.status, res.rows)
    finally:
        await s.close()
    return doc, results


def _fixture_originals(version: str) -> list[str]:
    """The identifying values of the simulator's fixture: computer, domain, accounts, GUIDs, SIDs, MACs."""
    sys_path = str(WINRM_DIR)
    import sys

    sys.path.insert(0, sys_path)
    try:
        from profiles import COMPUTER, DOMAIN, PROFILES  # tests/sim/winrm/profiles.py
    finally:
        sys.path.remove(sys_path)
    classes = json.loads((WINRM_DIR / "fixtures" / version / "classes.json").read_text())[
        "root/cimv2"
    ]
    out = [COMPUTER, DOMAIN, *PROFILES.values()]
    out += [v["DeviceID"].split("{")[1].rstrip("}\\") for v in classes["Win32_Volume"]["instances"]]
    out += [
        n["MACAddress"] for n in classes["Win32_NetworkAdapter"]["instances"] if n.get("MACAddress")
    ]
    out += [e["Message"] for e in classes["Win32_NTLogEvent"]["instances"] if e.get("Message")]
    return out


def _mask(v: Any) -> Any:
    """Row values with identity placeholders / redactions normalised (to compare two captures)."""
    return json.loads(re.sub(r"\[text: [^\]]+\]", "[text]", json.dumps(v)))


async def test_winrm_capture_of_the_simulator_is_sanitised_and_round_trips(
    winrm_sim_factory: Callable[..., WinrmSim], tmp_path: Path
) -> None:
    sim1 = winrm_sim_factory(version="2022")
    doc, res1 = await _win_capture(sim1)
    assert all(q["status"] == "ok" for q in doc["queries"]), doc["queries"]
    text = json.dumps(doc)
    for o in _fixture_originals("2022"):
        assert o not in text, o
    assert sim1.password not in text and sim1.host not in text and "Authorization" not in text
    assert str(urlsplit_port(sim1.https_url)) not in json.dumps(doc["classes"])
    assert (
        doc["source"] == "winrm" and doc["format"] == cap.FORMAT and doc["free_text"] == "redacted"
    )
    assert doc["about"] == {
        "Caption": "Microsoft Windows Server 2022 Standard",
        "Version": "10.0.20348",
        "ProductType": 3,
    }  # fmt: skip  (WMI answers are text)
    assert doc["_comment"].startswith(
        "NetworkMonitor infra-capture of a windows_server binding (WinRM)"
    )
    c = doc["classes"]["root/cimv2"]
    assert {"Win32_OperatingSystem", "Win32_Volume", "Win32_Service", "Win32_NTLogEvent",
            "Win32_PerfFormattedData_PerfOS_Processor", "Win32_Process"} <= set(c)  # fmt: skip
    assert all(
        e["Message"].startswith("[text: ")
        for e in c["Win32_NTLogEvent"]["instances"]
        if e.get("Message")
    )
    assert "CommandLine" not in c["Win32_Process"]["properties"]  # never asked, never captured
    assert doc["registry"]  # the pending-reboot reads
    log = sim1.log()
    assert {e.get("op") for e in log} <= {"enumerate", "pull", "release", "invoke"}, {
        e.get("op") for e in log
    }
    assert {e["wmi_method"] for e in log if e.get("op") == "invoke"} <= {
        "EnumKey",
        "GetMultiStringValue",
    }

    # served by the simulator, collected and captured again: the same results, the same file
    f = tmp_path / "capture.json"
    f.write_text(json.dumps(doc), encoding="utf-8")
    sim2 = winrm_sim_factory(capture=f)
    assert sim2.info["about"] == doc["about"]
    doc2, res2 = await _win_capture(sim2, add_events=False)
    assert doc2["queries"] == doc["queries"]
    assert doc2["classes"] == doc["classes"] and doc2["registry"] == doc["registry"]
    assert set(res2) == set(res1)
    for qid, (status, rows) in res1.items():
        assert res2[qid][0] == status, qid
        assert len(res2[qid][1]) == len(rows), qid
        if not qid.split(".")[1].startswith("eventlog") and "event" not in qid:
            # numbers and enumerations are unchanged by the capture
            assert _numbers(res2[qid][1]) == _numbers(rows), qid
    assert {e.get("op") for e in sim2.log()} <= {"enumerate", "pull", "release", "invoke"}


def _numbers(rows: list[dict[str, Any]]) -> list[str]:
    return sorted(
        json.dumps({k: v for k, v in r.items() if not isinstance(v, str)}, sort_keys=True)
        for r in rows
    )


def urlsplit_port(url: str) -> int | None:
    from urllib.parse import urlsplit

    return urlsplit(url).port


async def test_winrm_capture_keeps_free_text_on_request_and_refuses_the_2012r2_property(
    winrm_sim_factory: Callable[..., WinrmSim], tmp_path: Path
) -> None:
    sim = winrm_sim_factory(version="2012r2")
    doc, res = await _win_capture(sim, keep_text=True)
    assert doc["free_text"] == "kept" and "FREE TEXT KEPT" in doc["_comment"]
    ev = [
        e for e in doc["classes"]["root/cimv2"]["Win32_NTLogEvent"]["instances"] if e.get("Message")
    ]
    assert ev and not any(e["Message"].startswith("[text: ") for e in ev)
    text = json.dumps(doc)
    assert "QA-WIN-01" not in text and sim.password not in text and sim.username() not in text
    # kept free text: the computer name (read by the tool) masked, file names left as they are
    msgs = " ".join(e["Message"] for e in ev)
    assert "The service on" in msgs and re.search(r"\(HOST-\d\)", msgs) and "qa-app.exe" in msgs
    # 2012 R2 has no DelayedAutoStart: the capture does not invent it, so its replay refuses it too
    assert "DelayedAutoStart" not in doc["classes"]["root/cimv2"]["Win32_Service"]["properties"]
    f = tmp_path / "c.json"
    f.write_text(json.dumps(doc), encoding="utf-8")
    _doc2, res2 = await _win_capture(winrm_sim_factory(capture=f), add_events=False)
    svc = [k for k in res if k.endswith(".services")]
    assert svc and all(res2[k][0] == "ok" for k in svc)


def test_cli_help_names_winrm_and_the_free_text_switch(capsys: pytest.CaptureFixture[str]) -> None:
    from netmon import cli

    with pytest.raises(SystemExit):
        cli.main(["infra-capture", "--help"])
    out = " ".join(capsys.readouterr().out.split())
    assert "tests/sim/winrm/server.py --capture" in out and "--keep-free-text" in out


@requires_db
async def test_capture_binding_of_a_winrm_binding(rt: Any, admin: Any, winrm_sim: WinrmSim) -> None:
    """The database path (`netmon infra-capture --binding`): a windows_server binding on the
    simulator with its winrm credential → the capture document (the device's name / host and the
    credential's user name masked, no password); [1.11 stage D] infra_servers is retired: a
    stored OFF no longer refuses it."""
    from netmon.services import conn_profiles
    from tests.test_infra_windows_e2e import basic_cred, bind, server_device

    if "winrm" not in getattr(conn_profiles, "NODE_KINDS", ()):
        pytest.skip("pending S3-06: credential kind winrm (NODE_KINDS) not in this build")
    r = await admin.put("/api/settings", json={"feature_infra_servers_enabled": True})
    assert r.status_code == 200, r.text
    rt.features.values["infra_servers"] = True
    try:
        _add_events(winrm_sim)
        dev = await server_device(admin, winrm_sim, "qa-capture-srv", basic_cred(winrm_sim))
        b = await bind(admin, dev)
        doc = await cap.capture_binding(rt.sessionmaker, int(b["id"]), today="2026-12-04")
        assert doc["source"] == "winrm" and doc["template"]["id"] == "windows_server"
        assert all(q["status"] == "ok" for q in doc["queries"]), doc["queries"]
        text = json.dumps(doc)
        for o in (
            winrm_sim.password,
            winrm_sim.username(),
            "qa-capture-srv",
            "QA-WIN-01",
            "EXAMPLE",
        ):
            assert o not in text, o
        assert "Win32_OperatingSystem" in doc["classes"]["root/cimv2"]
        r = await admin.put("/api/settings", json={"feature_infra_servers_enabled": False})
        assert r.status_code == 200, r.text
        # [1.11 stage D] infra_servers is a retired toggle: always available, the capture runs
        again = await cap.capture_binding(rt.sessionmaker, int(b["id"]), today="2026-12-04")
        assert again["source"] == "winrm"
    finally:
        await admin.put("/api/settings", json={"feature_infra_servers_enabled": False})
        rt.features.values.pop("infra_servers", None)


# ------------------------------------------------------------------ [infra-S4] S4-Q4 failover clusters
CLUSTER_TPL = (
    Path(__file__).resolve().parents[1]
    / "netmon/templates/library/microsoft/windows_failover_cluster.yaml"
)


def _cluster_queries(os_version: str = "10.0.20348") -> tuple[list[Any], set[str]]:
    """Every query of windows_failover_cluster with the variant the product picks for the OS
    version, and the `each_node` ids."""
    import yaml

    from netmon.infra.bindings import version as bv
    from netmon.infra.collector.interface import ResolvedQuery

    doc = yaml.safe_load(CLUSTER_TPL.read_text(encoding="utf-8"))
    ver = tuple(int(x) for x in os_version.split("."))
    out, each = [], set()
    for q in doc["queries"]:
        v = q["variants"][bv.choose_variant(q["variants"], ver, None, "supported")]
        fields = {k: x for k, x in v.items() if k not in ("when", "verified", "kind")}
        out.append(ResolvedQuery(1, q["id"], v["kind"], fields, timeout_s=30))
        if q.get("each_node"):
            each.add(q["id"])
    return out, each


async def _cluster_capture(
    cl: Any, profile: str = "cluster_read", keep_text: bool = False, os_version: str = "10.0.20348"
) -> tuple[dict[str, Any], dict[str, Any]]:
    """(capture document, {query id: (status, rows)} read on the first node) through every node of
    the simulator, in node order (as `capture_binding` does for a cluster binding)."""
    from netmon.infra import kinds
    from netmon.infra.collector.interface import DeviceRef, ExecCtx
    from netmon.infra.winrm.session import WinrmSession

    qs, each = _cluster_queries(os_version)
    sessions = []
    try:
        for n in cl.nodes:
            s = WinrmSession()
            await s.open(
                DeviceRef(1, n.name, n.host),
                {
                    "auth": "basic",
                    "username": cl.username(profile),
                    "password": cl.password,
                    "port": cl.https_port,
                    "ca_pem": cl.ca_pem,
                },
            )
            sessions.append((n.name, s))
        hosts = [cl.name, cl.address, *(n.name for n in cl.nodes), *(n.host for n in cl.nodes)]
        doc = await cap.capture_cluster(sessions, qs, each, ExecCtx(), template={"id": "windows_failover_cluster", "version": 1},
                                        today="2026-12-04", keep_text=keep_text, hosts=hosts, accounts=[cl.username(profile)])  # fmt: skip
        results = {}
        first = next(s for name, s in sessions if not cl.state()["nodes"].get(name, {}).get("down"))
        for q in qs:
            res = await kinds.get(q.kind).execute(first, q, ExecCtx())  # type: ignore[union-attr]
            results[q.query_id] = (res.status, res.rows)
    finally:
        for _n, s in sessions:
            await s.close()
    return doc, results


def _cluster_originals(cl: Any) -> list[str]:
    st = cl.state()
    c = st["classes"]
    out = [
        cl.name,
        "example.test",
        "EXAMPLE",
        "qa-fsw",
        "qa-witness",
        "1111111111",
        cl.password,
        cl.address,
    ]
    out += [n.name for n in cl.nodes] + [n.host for n in cl.nodes]
    out += [cl.username(p) for p in ("cluster_read", "cluster_full", "nonadmin")]  # account names
    out += [
        r["Name"] for r in c["MSCluster_ResourceGroup"]["instances"] if r["Name"].startswith("QA-")
    ]
    out += [r["Name"] for r in c["MSCluster_Resource"]["instances"] if "QA-" in r["Name"]]
    out += [r["VolumeLabel"] for r in c["MSCluster_DiskPartition"]["instances"]]
    out += [r["VolumeGuid"] for r in c["MSCluster_DiskPartition"]["instances"]]
    return out


def _cluster_add_events(cl: Any) -> None:
    """FailoverClustering records inside the look-back (the fixture's are older), naming nodes and roles."""
    cl.scenario(
        "add_event",
        node="QA-CL-N2",
        etype=1,
        code=1069,
        message="Cluster resource 'QA-SQL01 SQL Server' in clustered role 'QA-SQL01' failed on QA-CL-N2.",
    )
    cl.scenario(
        "add_event",
        node="QA-CL-N3",
        etype=2,
        code=1126,
        message="Cluster network interface 'QA-CL-N3 - Ethernet 2' is unreachable.",
    )


async def test_cluster_capture_through_the_nodes_is_sanitised_consistently_and_round_trips(
    winrm_cluster_sim_factory: Callable[..., Any], tmp_path: Path
) -> None:
    cl1 = winrm_cluster_sim_factory(n=3)
    # synthetic: MSCluster_Cluster open to the read-only account (the real class is denied to it,
    # owner finding 1), so the capture of that class and its descriptor is exercised
    cl1.scenario("set_class_access", cls="MSCluster_Cluster", readable_by="all")
    _cluster_add_events(cl1)
    cl1.failover("QA-FS01", to="QA-CL-N3")
    doc, res1 = await _cluster_capture(cl1)
    text = json.dumps(doc)
    for o in _cluster_originals(cl1):
        assert o not in text, o
    assert (
        doc["format"] == cap.FORMAT
        and doc["source"] == cap.CLUSTER_SOURCE
        and doc["free_text"] == "redacted"
    )
    assert doc["_comment"].startswith(
        "NetworkMonitor infra-capture of a windows_failover_cluster binding (WinRM, failover cluster, 3 node(s))"
    )
    nodes = doc["nodes"]
    assert [n["role"] for n in nodes] == ["collection", "member", "member"] and doc["skipped"] == {}
    names = [n["name"] for n in nodes]
    assert all(re.fullmatch(r"HOST-\d+", n) for n in names) and len(set(names)) == 3
    _qs, each = _cluster_queries()
    assert {q["id"] for q in nodes[0]["queries"]} == {q.query_id for q in _qs}
    for n in nodes:
        assert all(q["status"] == "ok" for q in n["queries"]), n["queries"]
        if n["role"] == "member":
            assert {q["id"] for q in n["queries"]} == each
            assert (
                "root/MSCluster" not in n["classes"]
            )  # only the collection node reads the cluster
    # the same placeholder for a node everywhere: MSCluster_Node, owners, interfaces, each node's own log
    ms = nodes[0]["classes"]["root/MSCluster"]
    assert sorted(r["Name"] for r in ms["MSCluster_Node"]["instances"]) == sorted(names)
    assert {r["OwnerNode"] for r in ms["MSCluster_ResourceGroup"]["instances"]} <= set(names)
    assert {r["Node"] for r in ms["MSCluster_NetworkInterface"]["instances"]} == set(names)
    assert all(
        r["Name"].split(" - ")[0] in names for r in ms["MSCluster_NetworkInterface"]["instances"]
    )
    for n in nodes:
        ev = n["classes"]["root/cimv2"].get("Win32_NTLogEvent", {}).get("instances", [])
        assert {e.get("ComputerName") for e in ev} <= {None, n["name"]}
        assert all(e["Message"].startswith("[text: ") for e in ev)
    roles = {r["Name"]: r for r in ms["MSCluster_ResourceGroup"]["instances"]}
    assert {"Cluster Group", "Available Storage"} <= set(roles)  # built-in names kept
    assert sum(1 for r in roles if re.fullmatch(r"role-\d+", r)) == 3
    res = ms["MSCluster_Resource"]["instances"]
    assert {r["OwnerGroup"] for r in res} <= set(roles) and {
        "File Share Witness",
        "Cluster Disk 1",
    } <= {r["Name"] for r in res}
    # QuorumPath is no longer read (the template asks Name, Fqdn, QuorumType, level)
    assert "QuorumPath" not in ms["MSCluster_Cluster"]["properties"]
    assert ms["MSCluster_Cluster"]["instances"][0]["Fqdn"].endswith(".example.invalid")
    # the security descriptor: which property and its ACEs (IT.9.9-4); the bytes dropped
    sd = doc["security_descriptor"]
    assert (
        sd["property"] == "Security_Descriptor"
        and sd["readable"] is True
        and sd["bytes"] == "dropped"
    )
    assert {a["mask"] for a in sd["aces"]} == {"0x00000001", "0x00000003"}
    assert {"S-1-5-32-544", "S-1-5-18"} <= {a["sid"] for a in sd["aces"]}
    assert all(
        re.fullmatch(r"S-1-5-(?:32-544|18|80-[\d-]+|21-0-0-\d+-\d+)", a["sid"]) for a in sd["aces"]
    )
    assert ms["MSCluster_Cluster"]["instances"][0]["Security_Descriptor"] is None
    assert "Security_Descriptor" in ms["MSCluster_Cluster"]["properties"]
    # read-only operations only, and never the cluster's own address
    for n in cl1.nodes:
        assert {e.get("op") for e in n.log()} <= {"enumerate", "pull", "release"}, n.name
    assert cl1.violations() == []

    # served by the multi-node simulator, captured again: the same file, the same results
    f = tmp_path / "cluster-capture.json"
    f.write_text(json.dumps(doc), encoding="utf-8")
    cl2 = winrm_cluster_sim_factory(capture=f)
    assert [n.name for n in cl2.nodes] == names and cl2.name == ms["MSCluster_Cluster"][
        "instances"
    ][0]["Name"]
    doc2, res2 = await _cluster_capture(cl2)
    assert [n["classes"] for n in doc2["nodes"]] == [n["classes"] for n in nodes]
    assert [n["queries"] for n in doc2["nodes"]] == [n["queries"] for n in nodes]
    assert doc2["security_descriptor"] == sd
    for qid, (status, rows) in res1.items():
        assert res2[qid][0] == status, qid
        assert len(res2[qid][1]) == len(rows), qid
        if qid not in ("cluster_events",):
            assert _numbers(res2[qid][1]) == _numbers(rows), qid
    # the served model still takes scripted changes (a failover of a captured role)
    role = next(r for r in roles if r.startswith("role-"))
    other = next(n for n in names if n != roles[role]["OwnerNode"])
    assert cl2.failover(role, to=other)["to"] == other
    assert cl2.violations() == []


async def test_cluster_capture_passes_over_a_down_node_and_keeps_the_2012r2_property_name(
    winrm_cluster_sim_factory: Callable[..., Any],
) -> None:
    cl = winrm_cluster_sim_factory(n=3, version="2012r2")
    # synthetic: MSCluster_Cluster open to the read-only account (the real class is denied to it,
    # owner finding 1), so the capture of that class and its descriptor is exercised
    cl.scenario("set_class_access", cls="MSCluster_Cluster", readable_by="all")
    cl.node_down("QA-CL-N1")
    doc, _res = await _cluster_capture(cl, os_version="6.3.9600")
    assert [n["role"] for n in doc["nodes"]] == ["collection", "member"]
    assert list(doc["skipped"].values()) == ["the node did not answer"]
    (down,) = doc["skipped"]
    assert re.fullmatch(r"HOST-\d+", down) and down not in [n["name"] for n in doc["nodes"]]
    assert doc["security_descriptor"]["property"] == "SecurityDescriptor"
    coll = doc["nodes"][0]
    asked = next(q for q in _cluster_queries("6.3.9600")[0] if q.query_id == "cluster").fields[
        "properties"
    ]
    # synthetic 2012 R2 has no ClusterFunctionalLevel: an error only while the variant asks for it
    want = "error" if "ClusterFunctionalLevel" in asked else "ok"
    assert {q["id"]: q["status"] for q in coll["queries"]}["cluster"] == want
    assert cl.violations() == []


async def test_cluster_capture_of_an_unreadable_descriptor(
    winrm_cluster_sim_factory: Callable[..., Any], tmp_path: Path
) -> None:
    cl = winrm_cluster_sim_factory(n=2)
    # synthetic: MSCluster_Cluster open to the read-only account (the real class is denied to it,
    # owner finding 1), so the capture of that class and its descriptor is exercised
    cl.scenario("set_class_access", cls="MSCluster_Cluster", readable_by="all")
    cl.scenario("set_sd", readable_by="full")
    doc, _ = await _cluster_capture(cl)
    sd = doc["security_descriptor"]
    assert sd["readable"] is False and sd["status"] == "denied" and sd["aces"] == []
    f = tmp_path / "c.json"
    f.write_text(json.dumps(doc), encoding="utf-8")
    cl2 = winrm_cluster_sim_factory(capture=f)
    doc2, _ = await _cluster_capture(cl2, profile="cluster_full")  # nobody may read it there
    assert doc2["security_descriptor"]["readable"] is False


def test_cluster_sanitiser_pure() -> None:
    s = cap.ClusterSanitizer()
    ms = {"MSCluster_Cluster": {"properties": ["Name", "Fqdn", "QuorumPath", "Security_Descriptor"], "instances": [
              {"Name": "PRODCL", "Fqdn": "prodcl.corp.example", "QuorumPath": "\\\\fsw01\\witness$", "Security_Descriptor": ["1", "0", "4"]}]},
          "MSCluster_ResourceGroup": {"properties": ["Name", "OwnerNode"], "instances": [
              {"Name": "Cluster Group", "OwnerNode": "SRV-A"}, {"Name": "PAYROLL-SQL", "OwnerNode": "SRV-B"}]},
          "MSCluster_Resource": {"properties": ["Name", "OwnerGroup", "OwnerNode"], "instances": [
              {"Name": "SQL Server (PAYROLL)", "OwnerGroup": "PAYROLL-SQL", "OwnerNode": "SRV-B"},
              {"Name": "Cluster IP Address", "OwnerGroup": "Cluster Group", "OwnerNode": "SRV-A"}]},
          "MSCluster_Network": {"properties": ["Name"], "instances": [{"Name": "Prod LAN"}, {"Name": "Cluster Network 2"}]},
          "MSCluster_NetworkInterface": {"properties": ["Name", "Node", "Network", "Adapter"], "instances": [
              {"Name": "SRV-A - Team-Prod", "Node": "SRV-A", "Network": "Prod LAN", "Adapter": "Team-Prod"}]},
          "MSCluster_DiskPartition": {"properties": ["Path", "VolumeLabel"], "instances": [
              {"Path": "C:\\ClusterStorage\\PayrollData", "VolumeLabel": "PAYROLL"}, {"Path": "C:\\ClusterStorage\\Volume1", "VolumeLabel": "CSV1"}]}}  # fmt: skip
    s.collect_cluster(ms)
    s.collect({"root/MSCluster": ms})
    out = json.dumps(s.apply({"root/MSCluster": ms}))
    for o in (
        "PRODCL",
        "prodcl",
        "corp.example",
        "fsw01",
        "witness$",
        "PAYROLL",
        "SRV-A",
        "SRV-B",
        "Prod LAN",
        "Team-Prod",
    ):
        assert o not in out, o
    for kept in (
        "Cluster Group",
        "Cluster IP Address",
        "Cluster Network 2",
        "C:\\\\ClusterStorage\\\\Volume1",
    ):
        assert kept in out, kept
    got = s.apply({"root/MSCluster": ms})["root/MSCluster"]
    assert got["MSCluster_Cluster"]["instances"][0]["Security_Descriptor"] is None
    sql = got["MSCluster_Resource"]["instances"][0]
    assert re.fullmatch(r"resource-\d+", sql["Name"]) and re.fullmatch(
        r"role-\d+", sql["OwnerGroup"]
    )
    assert got["MSCluster_ResourceGroup"]["instances"][1]["Name"] == sql["OwnerGroup"]
    i = got["MSCluster_NetworkInterface"]["instances"][0]
    assert i["Name"] == f"{i['Node']} - {i['Adapter']}" and re.fullmatch(r"nic-\d+", i["Adapter"])
    assert re.fullmatch(r"network-\d+", i["Network"])
    assert re.fullmatch(
        r"C:\\ClusterStorage\\mount-\d+", got["MSCluster_DiskPartition"]["instances"][0]["Path"]
    )


@requires_db
async def test_capture_binding_of_a_cluster_binding_goes_through_the_nodes(
    rt: Any, admin: Any, winrm_cluster_sim: Any
) -> None:
    """The database path on a windows_failover_cluster binding: every member node's own
    credential, never the cluster device (the simulator's violation listener sits on its host); a
    node whose collection is blocked is skipped (runtime rule 3)."""
    from sqlalchemy import text

    from tests.conftest import make_device

    cl = winrm_cluster_sim
    r = await admin.put("/api/settings", json={"feature_infra_servers_enabled": True})
    assert r.status_code == 200, r.text
    rt.features.values["infra_servers"] = True
    try:
        cred = {"auth": "basic", "username": cl.username(), "password": cl.password, "port": cl.https_port,
                "verify_tls": True, "ca_pem": cl.ca_pem}  # fmt: skip
        ids = []
        for n in cl.nodes:
            d = await make_device(admin, name=n.name, host=n.host, infra_kind="server")
            r = await admin.put(
                f"/api/devices/{d['id']}/node-credentials/winrm", json={"credentials": cred}
            )
            assert r.status_code == 200, r.text
            ids.append(int(d["id"]))
        clu = await make_device(admin, name=cl.name, host=cl.address, infra_kind="service")
        r = await admin.post(
            f"/api/devices/{clu['id']}/bindings",
            json={"template_id": "windows_failover_cluster", "cluster": {"seed_device_id": ids[0]}},
        )
        assert r.status_code == 201, r.text
        bid = int(r.json()["id"])
        async with rt.sessionmaker() as s:
            for nid in ids[1:]:
                await s.execute(text("INSERT INTO infra_relations (from_device_id, kind, to_device_id, source, binding_id) VALUES (:n, 'member_of', :c, 'winrm', :b) ON CONFLICT DO NOTHING"), {"n": nid, "c": clu["id"], "b": bid})  # fmt: skip
            await s.commit()
        cl.clear_violations()
        for n in cl.nodes:
            n.clear_log()
        _cluster_add_events(cl)
        doc = await cap.capture_binding(rt.sessionmaker, bid, today="2026-12-04")
        assert (
            doc["source"] == cap.CLUSTER_SOURCE
            and doc["template"]["id"] == "windows_failover_cluster"
        )
        assert [n["role"] for n in doc["nodes"]] == ["collection", "member", "member"], doc[
            "skipped"
        ]
        # MSCluster_Cluster is denied to the read-only account (owner finding 1): only `cluster`
        bad = {
            (n["role"], q["id"], q["status"])
            for n in doc["nodes"]
            for q in n["queries"]
            if q["status"] != "ok"
        }
        assert bad == {("collection", "cluster", "denied")}, doc["nodes"]
        text_ = json.dumps(doc)
        for o in _cluster_originals(cl):
            assert o not in text_, o
        assert cl.violations() == [] and all(n.log() for n in cl.nodes)
        # a node blocked by its privilege state never serves: skipped, named by placeholder
        async with rt.sessionmaker() as s:
            await s.execute(text("INSERT INTO infra_collection_state (device_id, source, state, error) VALUES (:d, 'winrm', 'blocked', 'blocked: the account has excess rights') ON CONFLICT (device_id, source) DO UPDATE SET state = 'blocked', error = EXCLUDED.error"), {"d": ids[0]})  # fmt: skip
            await s.commit()
        doc = await cap.capture_binding(rt.sessionmaker, bid, today="2026-12-04")
        assert [n["role"] for n in doc["nodes"]] == ["collection", "member"]
        assert list(doc["skipped"].values()) == ["blocked: the account has excess rights"]
        assert cl.violations() == []
    finally:
        await admin.put("/api/settings", json={"feature_infra_servers_enabled": False})
        rt.features.values.pop("infra_servers", None)


# ------------------------------------------------------------------ [infra-S7] S7-Q5 SharePoint
# `sharepoint_server` (winrm) against the WS-Man sim's SharePoint overlay and `sharepoint_farm`
# (http) against the HTTP mock: no original server / farm / web-application name, GUID or
# address in the file, only allow-listed headers, the `dsn` never read; served again (the WS-Man
# sim `--capture`, the HTTP mock `--sites`) and captured again → the same file.
SP_ALLOWED_HEADERS = {"Server", "Content-Type", "MicrosoftSharePointTeamServices",
                      "SPRequestDuration", "SPIisLatency", "X-SharePointHealthScore"}  # fmt: skip
SP_NEVER = ("QA-LEAK-MARKER", "Set-Cookie", "SPSessionQA", "WWW-Authenticate", "Negotiate",
            "Location", "Authenticate.aspx", "SPRequestGuid", "request-id", "X-MS-InvokeApp",
            "Retry-After", "Authorization", "dsn", "Data Source", "Initial Catalog",
            "SharePoint_Config", "QA-SQLSP-01", "QA SharePoint Test CA")  # fmt: skip


def _sp_model() -> Any:
    from tests.conftest_sharepoint import sharepoint_farm_model

    return sharepoint_farm_model()


def _sp_originals(farm: Any) -> list[str]:
    """The identifying values of a synthetic farm: names, DNS names, GUID, web applications (host,
    id, first label, keyword), the domain and the farm account (≥ 3 characters, as the sanitiser
    replaces names)."""
    out = [farm.name, farm.farm_id, *(farm.lb and [farm.lb] or []), "example.test", "EXAMPLE",
           "qa-sp-farm"]  # fmt: skip
    for s in farm.servers:
        out += [s.name, s.fqdn, s.name.lower()]
    for w in farm.web_apps:
        out += [w.host, *(x for x in (w.id, w.host.split(".")[0]) if len(x) >= 3)]
        out += [w.keyword] if w.keyword else []
    return out


def _sp_server_queries(build: str) -> list[Any]:
    """Every `sharepoint_server` query with the variant the product picks for `build`."""
    from datetime import date

    from netmon.infra.bindings import resolve
    from netmon.infra.bindings import version as ver
    from netmon.infra.collector.interface import ResolvedQuery
    from netmon.templates import schema2
    from tests.test_infra_sharepoint_templates import _tpl

    t = _tpl("sharepoint_server")
    v = schema2.parse_version(build)
    st = ver.version_status(t, v, date(2026, 12, 4), t["support_phases"])
    out = []
    for q in t["queries"]:
        idx = ver.choose_variant(q["variants"], v, {}, st) if q.get("variants") else None
        eff = resolve.effective(q, idx)
        assert eff is not None, q["id"]
        out.append(ResolvedQuery(1, q["id"], eff["kind"], dict(eff["fields"]), timeout_s=30))
    return out


async def _sp_server_capture(
    sim: WinrmSim, name: str, build: str
) -> tuple[dict[str, Any], dict[str, Any]]:
    """(capture document, {query id: (status, rows)}) of one pass of every query."""
    from urllib.parse import urlsplit

    from netmon.infra import kinds
    from netmon.infra.collector.interface import DeviceRef, ExecCtx
    from netmon.infra.winrm.session import WinrmSession

    s = WinrmSession()
    secret = {"auth": "basic", "username": sim.username(), "password": sim.password,
              "port": urlsplit(sim.https_url).port, "ca_pem": sim.ca_pem}  # fmt: skip
    await s.open(DeviceRef(1, name, sim.host), secret)
    qs = _sp_server_queries(build)
    try:
        doc = await cap.capture_winrm(s, qs, ExecCtx(), template={"id": "sharepoint_server", "version": 1},
                                      today="2026-12-04", hosts=[name, sim.host],
                                      accounts=[sim.username()])  # fmt: skip
        results = {}
        for q in qs:
            res = await kinds.get(q.kind).execute(s, q, ExecCtx())  # type: ignore[union-attr]
            results[q.query_id] = (res.status, res.rows)
    finally:
        await s.close()
    return doc, results


async def test_sharepoint_server_capture_is_sanitised_and_round_trips(
    winrm_sim_factory: Callable[..., WinrmSim], tmp_path: Path
) -> None:
    F = _sp_model()  # noqa: N806
    srv = F.server("QA-SPSE-02")
    farm = F.farm_of(srv)
    info = F.VERSIONS[farm.version]
    sim1 = winrm_sim_factory(version=info["os_fixture"], sharepoint=srv.name)
    doc, res1 = await _sp_server_capture(sim1, srv.fqdn, info["build"])
    assert all(q["status"] == "ok" for q in doc["queries"]), doc["queries"]
    text = json.dumps(doc)
    for o in _sp_originals(farm):
        assert o not in text, o
    assert sim1.password not in text and sim1.host not in text and sim1.username() not in text
    for n in SP_NEVER:
        assert n not in text, n
    # the dsn was never asked for, so it cannot be in the file (NL-3)
    reads = sim1.registry_reads()
    assert reads and all((v or "").lower() != "dsn" for _k, v in reads) and sim1.violations() == []
    reg = doc["registry"]
    cfg = reg[F.CONFIGDB_KEY]["values"]
    assert set(cfg) == {"Id"} and cfg["Id"]["value"] == "00000000-0000-4000-8000-000000000001"
    assert reg[F.SP_KEY]["values"]["Version"]["value"] == info["build"]
    assert reg[F.WSS_KEY]["values"]["ServerRole"]["value"] == srv.role
    # the web applications: the same placeholder in IIS site and pool names
    c = doc["classes"]["root/cimv2"]
    sites = {i["Name"] for i in c["Win32_PerfFormattedData_W3SVC_WebService"]["instances"]}
    assert {"_Total", "SharePoint Web Services", "Default Web Site"} <= sites
    apps = sorted(x for x in sites if x.startswith("SharePoint - webapp-"))
    assert len(apps) == len(farm.web_apps), sites
    assert all(re.fullmatch(r"SharePoint - webapp-\d\.example\.invalid(443|80)", x) for x in apps)
    pools = {i["Name"] for k, v in c.items() if "APPPOOLWAS" in k for i in v["instances"]}
    assert {"SP-webapp-1", "SP-my", "SharePoint Web Services Root"} <= pools, pools

    # served by the WS-Man sim, read and captured again: the same file, the same results
    f = tmp_path / "sp-server.json"
    f.write_text(json.dumps(doc), encoding="utf-8")
    sim2 = winrm_sim_factory(capture=f)
    doc2, res2 = await _sp_server_capture(sim2, "HOST-1", info["build"])
    assert doc2["queries"] == doc["queries"]
    assert doc2["classes"] == doc["classes"] and doc2["registry"] == doc["registry"]
    setup1, setup2 = res1["sp_setup"][1][0], res2["sp_setup"][1][0]
    assert setup1["farm_id"] == farm.farm_id
    assert setup2 == {**setup1, "farm_id": "00000000-0000-4000-8000-000000000001"}
    for qid, (status, rows) in res1.items():
        assert res2[qid][0] == status, qid
        if qid != "sp_events":
            assert _numbers(res2[qid][1]) == _numbers(rows), qid


def _sp_items(farm: Any, mock: Any) -> list[dict[str, Any]]:
    return [{"id": w.id, "host": w.host, "scheme": w.scheme, "keyword": w.keyword or "",
             "port": mock.port if w.scheme == "https" else mock.http_port,
             "cert": w.scheme == "https"} for w in farm.web_apps]  # fmt: skip


async def _sp_farm_capture(
    mock: Any, items: list[dict[str, Any]], farm_name: str, members: list[str], farm_id: str
) -> dict[str, Any]:
    """The farm binding's queries resolved from `items` and captured: the farm session at the
    load balancer with the mock's CA (trust only), each member's at its address (none)."""
    from netmon.infra.bindings import resolve
    from netmon.infra.collector.interface import DeviceRef, ExecCtx, ResolvedQuery
    from netmon.infra.kinds import http_get
    from tests.test_infra_sharepoint_templates import _tpl

    t = _tpl("sharepoint_farm")
    snap = resolve.resolve(t, resolve.validate_params(t, {"web_apps": items}))
    qs = [
        ResolvedQuery(9, q["id"], q["kind"], dict(q["fields"]), timeout_s=20)
        for q in snap["queries"]
    ]
    each = {q["id"] for q in snap["queries"] if q.get("each_member")}
    sessions = []
    farm = http_get.HttpSession()
    await farm.open(DeviceRef(1, farm_name, mock.address("lb")), {"ca_pem": mock.ca_pem})
    sessions.append(farm)
    mem = []
    for i, m in enumerate(members):
        s = http_get.HttpSession()
        await s.open(DeviceRef(10 + i, m, mock.address(m)), None)
        sessions.append(s)
        mem.append((m, s))
    try:
        return await cap.capture_sharepoint_farm(
            farm, mem, qs, each, ExecCtx(), template={"id": "sharepoint_farm", "version": 1},
            today="2026-12-04", farm=(farm_name, mock.address("lb")),
            member_hosts={m: mock.address(m) for m in members}, farm_id=farm_id,
        )  # fmt: skip
    finally:
        for s in sessions:
            await s.close()


def _sp_comparable(doc: dict[str, Any]) -> dict[str, Any]:
    """The parts two captures of the same farm share (not the dates of a per-run test PKI)."""
    reqs = []
    for r in doc["requests"]:
        r = dict(r)
        if r["cert"]:
            r["cert"] = {k: v for k, v in r["cert"].items() if k not in ("not_after", "days_left")}
        reqs.append(r)
    return {"queries": doc["queries"], "params": doc["params"], "farms": doc["farms"],
            "farm": doc["farm"], "requests": reqs}  # fmt: skip


@pytest.fixture
def sp_trust(monkeypatch: pytest.MonkeyPatch) -> Callable[[Any], None]:
    """The site trusts the mock's CA (NETMON_EXTRA_CA_FILE): the member checks carry no
    credential, so their trust is the installation's, as at a customer's."""
    from netmon import tlsutil

    def trust(mock: Any) -> None:
        monkeypatch.setenv(tlsutil.EXTRA_CA_ENV, mock.ca_file)
        tlsutil.client_ssl_context.cache_clear()
        tlsutil.trust_bundle_pem.cache_clear()

    yield trust
    monkeypatch.delenv(tlsutil.EXTRA_CA_ENV, raising=False)
    tlsutil.client_ssl_context.cache_clear()
    tlsutil.trust_bundle_pem.cache_clear()


async def test_sharepoint_farm_capture_is_sanitised_and_round_trips(
    sharepoint_http_factory: Callable[..., Any], sp_trust: Callable[[Any], None], tmp_path: Path
) -> None:
    F = _sp_model()  # noqa: N806
    farm = F.farm("QA-SPFARM-SE")
    m1 = sharepoint_http_factory()
    sp_trust(m1)
    names = [s.name for s in farm.servers]
    doc = await _sp_farm_capture(m1, _sp_items(farm, m1), farm.name, names, farm.farm_id)
    assert doc["source"] == cap.SP_HTTP_SOURCE and doc["format"] == cap.FORMAT
    assert all(q["status"] == "ok" for q in doc["queries"]), doc["queries"]
    text = json.dumps(doc)
    for o in _sp_originals(farm):
        assert o not in text, o
    for n in SP_NEVER:
        assert n not in text, n
    for addr in (
        m1.address("lb"),
        *(m1.address(n) for n in names),
        str(m1.port),
        str(m1.http_port),
    ):
        assert addr not in text, addr
    assert doc["farm"] == {"name": "farm-1", "farm_id": "00000000-0000-4000-8000-000000000001",
                           "members": ["HOST-1", "HOST-2", "HOST-3"]}  # fmt: skip
    # one request per query and target: the farm address, then each member
    n_apps = len(farm.web_apps)
    https = sum(1 for w in farm.web_apps if w.scheme == "https")
    assert len(doc["requests"]) == n_apps + n_apps * len(names) + https
    for r in doc["requests"]:
        assert set(r["headers"]) <= SP_ALLOWED_HEADERS, r["headers"]
        assert r["vhost"] and re.fullmatch(r"webapp-\d\.example\.invalid", r["vhost"])
        assert r["via"] in ("farm", "HOST-1", "HOST-2", "HOST-3")
    by_id = {w.id: i + 1 for i, w in enumerate(farm.web_apps)}
    sites = doc["farms"][cap.SP_FARM_NAME]
    assert sites["farm_id"] == doc["farm"]["farm_id"] and set(sites["servers"]) == {
        "HOST-1",
        "HOST-2",
        "HOST-3",
    }
    for w in farm.web_apps:
        v = sites["vhosts"][f"webapp-{by_id[w.id]}.example.invalid"]
        assert v["id"] == f"webapp_{by_id[w.id]}" and v["scheme"] == w.scheme
        assert v["cert"] == w.cert, (w.id, v)
        if w.cert in (None, "valid", "expiring"):  # an answer (a name / chain failure sends no GET)
            assert v["status"] == w.status, (w.id, v)
            assert (v["keyword"] is not None) == bool(w.keyword)
            per = {F.server(k).name: a for k, a in w.per_server.items()}
            assert v["per_server"] == {f"HOST-{names.index(k) + 1}": {"status": a.status, "health": a.health,
                                       "duration_ms": a.duration_ms} for k, a in per.items()}  # fmt: skip
    # the TLS fields: the wrong-name and self-signed certificates are reported, never relaxed
    farm_get = {
        r["query"]: r for r in doc["requests"] if r["via"] == "farm" and r["kind"] == "http_get"
    }
    assert farm_get[f"web_app__webapp_{by_id['portal']}"]["row"] == {
        "alive": 0, "status_code": None, "tls_ok": 0, "tls_error": "name", "keyword": None}  # fmt: skip
    assert farm_get[f"web_app__webapp_{by_id['legacy']}"]["row"]["tls_error"] == "chain"
    certs = {r["query"]: r["cert"] for r in doc["requests"] if r["kind"] == "probe"}
    c = certs[f"web_app_cert__webapp_{by_id['portal']}"]
    assert (
        c["name_ok"] == 0
        and c["subject_cn"] == "name-1.example.invalid"
        and c["issuer_cn"] == "issuer-1"
    )
    assert re.fullmatch(r"0{40}[0-9a-f]{24}", c["sha256"])
    # NL-1 / NL-4 at the mock: GETs only, never a credential, no violation
    reqs = m1.requests()
    assert (
        reqs
        and {e["method"] for e in reqs} == {"GET"}
        and not any(e["authorization"] for e in reqs)
    )
    assert m1.violations() == []

    # served by the HTTP mock (the file is its sites file) and captured again: the same file
    f = tmp_path / "sp-farm.json"
    f.write_text(json.dumps(doc), encoding="utf-8")
    m2 = sharepoint_http_factory(farm=cap.SP_FARM_NAME, sites=f)
    sp_trust(m2)
    items2 = [{**w, "port": m2.port if w["scheme"] == "https" else m2.http_port}
              for w in doc["params"]["web_apps"]]  # fmt: skip
    doc2 = await _sp_farm_capture(m2, items2, "farm-1", ["HOST-1", "HOST-2", "HOST-3"],
                                  doc["farm"]["farm_id"])  # fmt: skip
    assert _sp_comparable(doc2) == _sp_comparable(doc)
    assert m2.violations() == []


@requires_db
async def test_capture_binding_of_sharepoint_bindings(rt: Any, admin: Any) -> None:
    """The database path: a `sharepoint_farm` binding is a `sharepoint_http` capture (refused
    while infra_applications is OFF), and the refusal names the farm template."""
    from tests.test_infra_sharepoint_farm import _binding

    snap = {"template": {"id": "sharepoint_farm", "version": 1,
                         "requires": {"source": "http", "feature": "infra_applications"}},
            "queries": [{"id": "web_app__a", "kind": "http_get", "fields": {}}]}  # fmt: skip
    assert cap.source_of(snap) == cap.SP_HTTP_SOURCE
    assert cap.refusal(snap, {"infra_applications": True}) is None
    assert cap.refusal(snap, {}) == "the feature infra_applications is turned off"
    plain = {"template": {**snap["template"], "id": "x"}, "queries": snap["queries"]}
    assert "is not a sharepoint_farm" in str(cap.refusal(plain, {"infra_applications": True}))
    from tests.conftest import make_device

    d = await make_device(admin, name="farm-cap", host="127.0.0.1")
    bid = await _binding(rt, d["id"], "sharepoint_farm")
    with pytest.raises(cap.CaptureError, match="declares no feature"):
        await cap.capture_binding(rt.sessionmaker, bid)
