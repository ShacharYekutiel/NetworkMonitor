"""[infra-S3] S3-03 the six WinRM kinds (architecture § IT.8.4; data-model § [infra-S3] Schema-2
additions): field schemas and their messages, the WQL each one sends (no free text reaches the
server), rows from recorded WinRM answers (until the S3-Q0 simulator), the WS-Man error →
status mapping, `CommandLine` refused at load and dropped at run time, the event-log cursor
(first run look-back, advance, cleared log → restart + note, more than `max_rows`), the
loader additions `event_logs:` and `supported_versions[].platform`, and the platform rule of
`version_status` (a 26100 build: ProductType 1 → best_effort, 3 → supported)."""

# ruff: noqa: E501  (tables and recorded envelopes read best one case per line)
from __future__ import annotations

import copy
import html
import re
from collections.abc import Callable
from datetime import UTC, date, datetime
from typing import Any

import httpx
import pytest

from netmon.infra import kinds
from netmon.infra.bindings import version as ver
from netmon.infra.collector.interface import ExecCtx, ResolvedQuery
from netmon.infra.kinds import (
    event_log,
    perf_counter,
    process,
    service_state,
    wmi_class,
    wmi_method_read,
)
from netmon.infra.kinds.base import KindFieldError
from netmon.infra.winrm import catalog, run, wsman
from netmon.templates import schema2
from tests.conftest import requires_db
from tests.test_infra_wsman import FAULTS, _fault, _reply, _wsman_fault

WINRM_KINDS = (
    "wmi_class",
    "perf_counter",
    "event_log",
    "wmi_method_read",
    "service_state",
    "process",
)


# ------------------------------------------------------------------ registry
def test_registry_entries() -> None:
    assert "winrm" in kinds.SOURCES
    for k in WINRM_KINDS:
        spec = kinds.get(k)
        assert spec is not None and spec.source == "winrm" and spec.safety_class == "R1", k
        assert spec.deny_checks == ("wmi_properties",)
        assert spec.describe and spec.grant_text and spec.field_info
        assert spec.is_installed()
    assert kinds.get("wmi_method_read").user_authorable == "reference_only"  # type: ignore[union-attr]
    assert {kinds.get(k).user_authorable for k in WINRM_KINDS if k != "wmi_method_read"} == {"yes"}  # type: ignore[union-attr]
    # a user file references the catalog only (the shape {ref, args})
    ref = {"ref": "registry.enum_key", "args": {"key": catalog.ALLOWED_KEYS[0]}}
    assert kinds.kind_refusal("wmi_method_read", "user", fields=ref) is None
    assert "can only be referenced by id" in str(
        kinds.kind_refusal("wmi_method_read", "user", fields={**ref, "x": 1})
    )


# ------------------------------------------------------------------ field schemas
def _v(kind: str, fields: dict[str, Any]) -> Any:
    return kinds.validate_query_fields(kind, fields, "queries[0]")


def _err(kind: str, fields: dict[str, Any]) -> tuple[str, str]:
    with pytest.raises(KindFieldError) as e:
        _v(kind, fields)
    return e.value.path, e.value.message


WMI = {"class": "Win32_Service", "properties": ["Name", "State"]}


def test_valid_fields_normalised() -> None:
    v = _v(
        "wmi_class",
        {
            **WMI,
            "where": [{"property": "StartMode", "op": "eq", "value": {"param": "mode"}}],
            "key_property": "Name",
        },
    )
    assert v.fields == {
        "namespace": "root/cimv2",
        "class": "Win32_Service",
        "properties": ["Name", "State"],
        "where": [{"property": "StartMode", "op": "eq", "value": {"param": "mode"}}],
        "key_property": "Name",
    }
    assert v.row_fields == ("Name", "State") and v.params_used == ("mode",)
    assert v.param_fields == (
        ("where[0].value", "mode", ("string", "integer", "number", "boolean", "enum")),
    )
    v = _v(
        "wmi_class",
        {**WMI, "where": [{"property": "Name", "op": "in", "value": {"param": "svcs"}}]},
    )
    assert v.param_fields == (("where[0].value", "svcs", ("string_list",)),)
    v = _v(
        "perf_counter",
        {
            "provider": "PerfOS",
            "object": "Processor",
            "counters": ["PercentProcessorTime"],
            "instances": "total",
        },
    )
    assert v.fields["instances"] == "total" and v.fields["raw"] is False
    assert v.row_fields == ("Name", "PercentProcessorTime")
    v = _v(
        "perf_counter",
        {
            "provider": "Tcpip",
            "object": "NetworkInterface",
            "counters": ["BytesTotalPersec"],
            "raw": True,
        },
    )
    assert v.row_fields == ("Name", "BytesTotalPersec", "Timestamp_PerfTime", "Frequency_PerfTime")
    v = _v("event_log", {"log": "System"})
    assert v.fields == {
        "log": "System",
        "types": ["error", "warning"],
        "event_ids": [],
        "sources": [],
        "max_rows": 200,
        "cursor": {"log": "System", "field": "record"},
    }
    assert v.row_fields == event_log.ROW_FIELDS
    v = _v(
        "event_log",
        {
            "log": "Application",
            "types": ["warning", "error", "error"],
            "event_ids": [7036, 41, 41],
            "sources": ["MSSQLSERVER"],
        },
    )
    assert v.fields["types"] == ["error", "warning"] and v.fields["event_ids"] == [41, 7036]
    v = _v(
        "wmi_method_read",
        {
            "ref": "registry.get_dword",
            "args": {"key": catalog.ALLOWED_KEYS[3], "value": "UpdateExeVolatile"},
        },
    )
    assert v.row_fields == ("present", "value")
    assert _v(
        "wmi_method_read", {"ref": "registry.enum_key", "args": {"key": catalog.ALLOWED_KEYS[0]}}
    ).row_fields == ("name",)
    assert _v("service_state", {}).fields == {"names": None, "name_regex": None}
    assert _v("service_state", {"names": ["W32Time", "W32Time"]}).fields["names"] == ["W32Time"]
    assert _v("process", {"names": ["sqlservr.exe"]}).row_fields == tuple(process.PROPERTIES)  # fmt: skip


@pytest.mark.parametrize(
    ("kind", "fields", "path", "message"),
    [
        ("wmi_class", {"properties": ["Name"]}, "queries[0]", "missing key: class"),
        (
            "wmi_class",
            {**WMI, "namespace": "root\\cimv2"},
            "queries[0].namespace",
            "invalid namespace: root\\cimv2",
        ),
        (
            "wmi_class",
            {**WMI, "namespace": "root/cimv2/../x"},
            "queries[0].namespace",
            "invalid namespace: root/cimv2/../x",
        ),
        (
            "wmi_class",
            {**WMI, "class": "Win32_Service WHERE 1=1"},
            "queries[0].class",
            "invalid class name: Win32_Service WHERE 1=1",
        ),
        (
            "wmi_class",
            {**WMI, "properties": ["Name", "CommandLine"]},
            "queries[0].properties[1]",
            "property CommandLine is on the deny-list",
        ),
        (
            "wmi_class",
            {**WMI, "properties": ["Name", "AdminPassword"]},
            "queries[0].properties[1]",
            "property AdminPassword is on the deny-list",
        ),
        (
            "wmi_class",
            {**WMI, "properties": ["*"]},
            "queries[0].properties[0]",
            "invalid property name: *",
        ),
        (
            "wmi_class",
            {**WMI, "properties": ["Name", "Name"]},
            "queries[0].properties[1]",
            "duplicate property: Name",
        ),
        (
            "wmi_class",
            {**WMI, "properties": [f"P{i}" for i in range(33)]},
            "queries[0].properties",
            "invalid value: must be a list of 1-32 property names",
        ),
        (
            "wmi_class",
            {**WMI, "where": [{"property": "CommandLine", "op": "prefix", "value": "x"}]},
            "queries[0].where[0].property",
            "property CommandLine is on the deny-list",
        ),
        (
            "wmi_class",
            {**WMI, "where": [{"property": "Name", "op": "like", "value": "x"}]},
            "queries[0].where[0].op",
            "invalid value: must be one of eq, ne, lt, gt, le, ge, prefix, in",
        ),
        (
            "wmi_class",
            {**WMI, "where": [{"property": "Name", "op": "eq", "value": "a\nb"}]},
            "queries[0].where[0].value",
            "invalid value: a WQL string may not contain control characters",
        ),
        (
            "wmi_class",
            {**WMI, "where": [{"property": "Name", "op": "in", "value": []}]},
            "queries[0].where[0].value",
            "invalid value: in needs a list of 1-50 values",
        ),
        (
            "wmi_class",
            {**WMI, "where": [{"property": "Name", "op": "eq", "value": {"param": "Bad-Key"}}]},
            "queries[0].where[0].value",
            "invalid value: invalid parameter name: Bad-Key",
        ),
        (
            "wmi_class",
            {**WMI, "where": [{"property": "Name", "op": "eq"}] * 9},
            "queries[0].where",
            "invalid value: must be a list of at most 8 terms",
        ),
        (
            "wmi_class",
            {**WMI, "key_property": "Other"},
            "queries[0].key_property",
            "invalid value: must be one of the properties",
        ),
        (
            "wmi_class",
            {**WMI, "query": "SELECT * FROM Win32_Service"},
            "queries[0]",
            "unknown key: query",
        ),
        (
            "perf_counter",
            {"provider": "PerfOS", "object": "Pro cessor", "counters": ["X"]},
            "queries[0].object",
            "invalid class name: Pro cessor",
        ),
        (
            "perf_counter",
            {"provider": "PerfOS", "object": "Processor", "counters": ["X"], "instances": 5},
            "queries[0].instances",
            "invalid value: must be all, total, an instance name or a list of them",
        ),
        (
            "perf_counter",
            {"provider": "PerfOS", "object": "Processor", "counters": ["X"], "raw": "yes"},
            "queries[0].raw",
            "invalid value: must be true or false",
        ),
        (
            "event_log",
            {"log": "Security;DROP"},
            "queries[0].log",
            "invalid event log name: Security;DROP",
        ),
        (
            "event_log",
            {"log": "System", "types": ["critical"]},
            "queries[0].types[0]",
            "invalid value: must be one of error, warning, information, audit_failure",
        ),
        (
            "event_log",
            {"log": "System", "event_ids": list(range(51))},
            "queries[0].event_ids",
            "invalid value: must be a list of 1-50 event ids",
        ),
        ("event_log", {"log": "System", "max_rows": 0}, "queries[0].max_rows", None),
        (
            "wmi_method_read",
            {"ref": "registry.check_access", "args": {"key": catalog.ALLOWED_KEYS[0]}},
            "queries[0].ref",
            "unknown wmi_method_read reference: registry.check_access",
        ),
        (
            "wmi_method_read",
            {"ref": "registry.set_dword"},
            "queries[0].ref",
            "unknown wmi_method_read reference: registry.set_dword",
        ),
        (
            "wmi_method_read",
            {"ref": "registry.enum_key", "args": {"key": "HKLM\\SAM"}},
            "queries[0].args.key",
            "invalid value: key not in the catalog: HKLM\\SAM",
        ),
        (
            "wmi_method_read",
            {"ref": "registry.enum_key", "args": {"key": catalog.ALLOWED_KEYS[0], "value": "x"}},
            "queries[0].args",
            "unknown key: value",
        ),
        (
            "wmi_method_read",
            {
                "ref": "registry.get_string",
                "args": {"key": catalog.ALLOWED_KEYS[2], "value": "Path"},
            },
            "queries[0].args.value",
            "invalid value: value not in the catalog: Path",
        ),
        (
            "service_state",
            {"names": ["a"], "name_regex": "b"},
            "queries[0]",
            "invalid value: names or name_regex, not both",
        ),
        (
            "service_state",
            {"name_regex": "(a)\\1"},
            "queries[0].name_regex",
            "invalid value: not a valid RE2 pattern",
        ),
        (
            "service_state",
            {"names": [f"s{i}" for i in range(65)]},
            "queries[0].names",
            "invalid value: names must be a list of 1-64 items",
        ),
        (
            "process",
            {"names": ["a\x00"]},
            "queries[0].names[0]",
            "invalid value: a WQL string may not contain control characters",
        ),
        ("process", {"properties": ["CommandLine"]}, "queries[0]", "unknown key: properties"),
    ],
)
def test_field_messages(kind: str, fields: dict[str, Any], path: str, message: str | None) -> None:
    p, m = _err(kind, fields)
    assert p == path, (p, m)
    if message is not None:
        assert m == message


def test_describe_and_grant() -> None:
    assert wmi_class.describe(
        _v(
            "wmi_class", {**WMI, "where": [{"property": "StartMode", "op": "eq", "value": "Auto"}]}
        ).fields
    ) == ("WMI root/cimv2 Win32_Service (Name, State; 1 condition)")
    f = _v(
        "perf_counter",
        {
            "provider": "PerfOS",
            "object": "Processor",
            "counters": ["PercentProcessorTime"],
            "instances": "total",
        },
    ).fields
    assert (
        perf_counter.describe(f)
        == "Performance counters PerfOS Processor (PercentProcessorTime; _Total)"
    )
    assert (
        event_log.describe(_v("event_log", {"log": "System"}).fields)
        == "Event log System (error, warning; since the last record)"
    )
    assert (
        service_state.describe({"names": ["a", "b"]})
        == "Windows services: 2 named services (name, state, start mode)"
    )
    assert "no command lines" in process.describe({"names": None})
    g = wmi_class.grant_text(WMI)
    assert (
        "Remote Management Users" in g["en"]
        and "root\\cimv2" in g["en"]
        and "Remote Enable" in g["en"]
    )
    assert "Remote Management Users" in g["he"]
    assert "Event Log Readers" in event_log.grant_text({"log": "System"})["en"]
    assert "Performance Monitor Users" in perf_counter.grant_text({})["en"]
    assert "root\\default" in wmi_method_read.grant_text({"args": {"key": "k"}})["en"]  # fmt: skip


# ------------------------------------------------------------------ the scripted endpoint
class Endpoint:
    """Answers by request: `handler(action, wql or method, body) -> bytes | (status, bytes)`."""

    def __init__(self, handler: Callable[[str, str, bytes], Any]) -> None:
        self.handler = handler
        self.requests: list[tuple[str, str]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = request.content
        m = re.search(rb"<a:Action[^>]*>([^<]+)</a:Action>", body)
        action = m.group(1).decode().rsplit("/", 1)[-1] if m else "Identify"
        f = re.search(rb"<w:Filter[^>]*>([^<]*)</w:Filter>", body)
        what = html.unescape(f.group(1).decode()) if f else action
        self.requests.append((action, what))
        if action == "Release":
            return httpx.Response(200, content=_reply("<n:ReleaseResponse/>"))
        out = self.handler(action, what, body)
        status, payload = out if isinstance(out, tuple) else (200, out)
        return httpx.Response(status, content=payload)


class FakeSession:
    def __init__(self, ep: Endpoint) -> None:
        http = httpx.AsyncClient(transport=httpx.MockTransport(ep))
        self.client = wsman.WsmanClient(
            http, "https://srv01.example.test:5986/wsman", None, ["s3cret-pw"]
        )
        self.auth_failed = False


def _items(*rows: dict[str, Any], end: bool = True, op: str = "Enumerate") -> bytes:
    frags = ""
    for r in rows:
        cells = ""
        for k, v in r.items():
            if v is None:
                cells += f'<{k} x:nil="true"/>'
            elif isinstance(v, list):
                cells += "".join(f"<{k}>{html.escape(str(x))}</{k}>" for x in v)
            else:
                cells += f"<{k}>{html.escape(str(v))}</{k}>"
        frags += f"<w:XmlFragment>{cells}</w:XmlFragment>"
    ctx = "" if end else "<n:EnumerationContext>uuid:C</n:EnumerationContext>"
    tail = "<w:EndOfSequence/>" if end else ""
    return _reply(f"<n:{op}Response>{ctx}<w:Items>{frags}</w:Items>{tail}</n:{op}Response>")


def _q(kind: str, fields: dict[str, Any], cursor: Any = None) -> ResolvedQuery:
    vf = _v(kind, fields)
    return ResolvedQuery(
        7,
        "q1",
        kind,
        schema2.substitute_refs(vf.fields, {"mode": "Auto", "svcs": ["a", "b"]}),
        timeout_s=20,
        cursor=cursor,
    )


CTX = ExecCtx()


async def _run(
    kind: str,
    fields: dict[str, Any],
    handler: Callable[[str, str, bytes], Any],
    *,
    cursor: Any = None,
    ctx: ExecCtx = CTX,
) -> tuple[Any, Endpoint, FakeSession]:
    ep = Endpoint(handler)
    s = FakeSession(ep)
    res = await kinds.get(kind).execute(s, _q(kind, fields, cursor), ctx)  # type: ignore[union-attr]
    return res, ep, s


# ------------------------------------------------------------------ executors
async def test_wmi_class_rows_and_wql() -> None:
    fields = {
        **WMI,
        "properties": ["Name", "State", "Started", "ProcessId", "Since", "Code"],
        "where": [
            {"property": "StartMode", "op": "eq", "value": {"param": "mode"}},
            {"property": "Name", "op": "in", "value": {"param": "svcs"}},
        ],
    }
    rows = [
        {
            "Name": "Dhcp",
            "State": "Running",
            "Started": "true",
            "ProcessId": "1234",
            "Since": None,
            "Code": "007",
        }
    ]
    res, ep, _ = await _run("wmi_class", fields, lambda *_a: _items(*rows))
    assert res.status == "ok" and res.truncated is False
    assert res.rows == [
        {
            "Name": "Dhcp",
            "State": "Running",
            "Started": True,
            "ProcessId": 1234,
            "Since": None,
            "Code": "007",
        }
    ]
    assert ep.requests == [("Enumerate", 'SELECT Name, State, Started, ProcessId, Since, Code FROM Win32_Service '
                            'WHERE StartMode = "Auto" AND (Name = "a" OR Name = "b")')]  # fmt: skip


async def test_row_values_never_reach_a_request() -> None:
    """An instance name with WQL / XML metacharacters comes back in a row; the next request
    is built from the template values only (the same WQL)."""
    evil = {"Name": 'x" OR Name LIKE "%', "State": "</w:Filter>"}
    ep = Endpoint(lambda *_a: _items(evil))
    s = FakeSession(ep)
    q = _q("wmi_class", WMI)
    for _ in range(2):
        res = await kinds.get("wmi_class").execute(s, q, CTX)  # type: ignore[union-attr]
        assert res.rows == [evil]
    assert (
        ep.requests[0] == ep.requests[1] == ("Enumerate", "SELECT Name, State FROM Win32_Service")
    )


async def test_commandline_dropped_and_path_cut_at_run_time() -> None:
    row = {
        "Name": "app.exe",
        "ProcessId": "8",
        "CommandLine": "app.exe --password=hunter2",
        "ExecutablePath": "C:\\app\\app.exe --token abc",
        "WorkingSetSize": "1048576",
    }
    res, ep, _ = await _run("process", {"names": ["app.exe"]}, lambda *_a: _items(row))
    assert res.rows == [
        {
            "Name": "app.exe",
            "ProcessId": 8,
            "ExecutablePath": "C:\\app\\app.exe",
            "WorkingSetSize": 1048576,
        }
    ]
    assert "CommandLine" not in ep.requests[0][1] and "ExecutablePath" not in ep.requests[0][1]
    assert ep.requests[0][1] == 'SELECT Name, ProcessId, WorkingSetSize, HandleCount, ThreadCount FROM Win32_Process WHERE (Name = "app.exe")'  # fmt: skip


async def test_perf_counter_classes_and_instances() -> None:
    res, ep, _ = await _run(
        "perf_counter",
        {
            "provider": "PerfOS",
            "object": "Processor",
            "counters": ["PercentProcessorTime"],
            "instances": "total",
        },
        lambda *_a: _items({"Name": "_Total", "PercentProcessorTime": "17"}),
    )
    assert res.rows == [{"Name": "_Total", "PercentProcessorTime": 17}]
    assert (
        ep.requests[0][1]
        == 'SELECT Name, PercentProcessorTime FROM Win32_PerfFormattedData_PerfOS_Processor WHERE Name = "_Total"'
    )
    _r, ep, _ = await _run(
        "perf_counter",
        {
            "provider": "Tcpip",
            "object": "NetworkInterface",
            "counters": ["BytesTotalPersec"],
            "raw": True,
            "instances": ["Intel[R] Ethernet_1"],
        },
        lambda *_a: _items(),
    )
    assert ep.requests[0][1] == (
        "SELECT Name, BytesTotalPersec, Timestamp_PerfTime, Frequency_PerfTime FROM "
        'Win32_PerfRawData_Tcpip_NetworkInterface WHERE (Name = "Intel[R] Ethernet_1")'
    )
    _r, ep, _ = await _run(
        "perf_counter",
        {"provider": "PerfOS", "object": "Memory", "counters": ["AvailableMBytes"]},
        lambda *_a: _items(),
    )
    assert ep.requests[0][1] == "SELECT Name, AvailableMBytes FROM Win32_PerfFormattedData_PerfOS_Memory"  # fmt: skip


async def test_service_state_filters_and_2012r2_fallback() -> None:
    svcs = [
        {
            "Name": n,
            "DisplayName": n.upper(),
            "State": "Running",
            "StartMode": "Auto",
            "DelayedAutoStart": "false",
            "ProcessId": "4",
        }
        for n in ("W32Time", "WinRM", "Dhcp")
    ]
    res, ep, _ = await _run("service_state", {"name_regex": "^w"}, lambda *_a: _items(*svcs))
    assert [r["Name"] for r in res.rows] == ["W32Time", "WinRM"]  # applied here, case-insensitive
    assert "WHERE" not in ep.requests[0][1]  # the pattern is never sent
    res, ep, _ = await _run("service_state", {"names": ["W32Time"]}, lambda *_a: _items(svcs[0]))
    assert ep.requests[0][1].endswith('FROM Win32_Service WHERE (Name = "W32Time")')
    assert res.rows[0]["DelayedAutoStart"] is False

    def old_server(_action: str, text: str, _body: bytes) -> Any:
        if "DelayedAutoStart" in text:
            return 500, _fault(
                "w:InternalError",
                "Invalid query",
                _wsman_fault(run.WMI_INVALID_QUERY, "Invalid query"),
            )
        return _items({k: v for k, v in svcs[0].items() if k != "DelayedAutoStart"})

    res, ep, _ = await _run("service_state", {}, old_server)
    assert res.status == "ok" and res.message == "not on this version: DelayedAutoStart"
    assert res.rows == [
        {
            "Name": "W32Time",
            "DisplayName": "W32TIME",
            "State": "Running",
            "StartMode": "Auto",
            "ProcessId": 4,
        }
    ]
    assert len(ep.requests) == 2  # fmt: skip


@pytest.mark.parametrize(("body", "status", "text", "_wmi"), FAULTS)
async def test_fault_statuses(body: bytes, status: str, text: str, _wmi: Any) -> None:
    res, _ep, s = await _run("wmi_class", WMI, lambda *_a: (500, body))
    want = {"auth_failed": "denied"}.get(status, status)
    assert res.status == want and text in (res.message or "")
    assert s.auth_failed is (status == "auth_failed")


async def test_http_401_marks_the_session_and_secrets_never_leak() -> None:
    res, _ep, s = await _run("wmi_class", WMI, lambda *_a: (401, b""))
    assert (res.status, s.auth_failed) == ("denied", True)
    body = _fault("w:InternalError", "bad login for s3cret-pw")
    res, _ep, _s = await _run("wmi_class", WMI, lambda *_a: (500, body))
    assert (
        res.status == "error"
        and "s3cret-pw" not in (res.message or "")
        and "***" in (res.message or "")
    )


async def test_session_not_open() -> None:
    q = _q("wmi_class", WMI)
    res = await kinds.get("wmi_class").execute(object(), q, CTX)  # type: ignore[union-attr]
    assert res.status == "error" and res.message == "the WinRM session is not open"


# ------------------------------------------------------------------ wmi_method_read
def _out(method: str, **values: Any) -> bytes:
    ruri = "http://schemas.microsoft.com/wbem/wsman/1/wmi/root/default/StdRegProv"
    cells = ""
    for k, v in values.items():
        vs = v if isinstance(v, list) else [v]
        cells += "".join(f"<p:{k}>{html.escape(str(x))}</p:{k}>" for x in vs)
    return _reply(f'<p:{method}_OUTPUT xmlns:p="{ruri}">{cells}</p:{method}_OUTPUT>')


@pytest.mark.parametrize(
    ("ref", "args", "answer", "status", "rows"),
    [
        ("registry.enum_key", {"key": catalog.ALLOWED_KEYS[0]}, _out("EnumKey", ReturnValue=0, sNames=["Packages", "RebootPending"]),
         "ok", [{"name": "Packages"}, {"name": "RebootPending"}]),
        ("registry.enum_key", {"key": catalog.ALLOWED_KEYS[1]}, _out("EnumKey", ReturnValue=2), "ok", []),
        ("registry.get_dword", {"key": catalog.ALLOWED_KEYS[3], "value": "UpdateExeVolatile"}, _out("GetDWORDValue", ReturnValue=0, uValue=1),
         "ok", [{"present": True, "value": 1}]),
        ("registry.get_dword", {"key": catalog.ALLOWED_KEYS[3], "value": "UpdateExeVolatile"}, _out("GetDWORDValue", ReturnValue=2),
         "ok", [{"present": False, "value": None}]),
        ("registry.get_multi_string", {"key": catalog.ALLOWED_KEYS[2], "value": "PendingFileRenameOperations"},
         _out("GetMultiStringValue", ReturnValue=0, sValue=["\\??\\C:\\a.tmp", ""]), "ok", [{"present": True, "value": "\\??\\C:\\a.tmp\n"}]),
        ("registry.get_dword", {"key": catalog.ALLOWED_KEYS[3], "value": "UpdateExeVolatile"}, _out("GetDWORDValue", ReturnValue=5), "denied", []),
        ("registry.get_string", {"key": catalog.ALLOWED_KEYS[3], "value": "UpdateExeVolatile"}, _out("GetStringValue", ReturnValue=87), "error", []),
    ],
)  # fmt: skip
async def test_wmi_method_read(
    ref: str, args: dict[str, Any], answer: bytes, status: str, rows: list[Any]
) -> None:
    res, ep, _ = await _run("wmi_method_read", {"ref": ref, "args": args}, lambda *_a: answer)
    assert res.status == status, res.message
    assert res.rows == rows
    method = catalog.REFS[ref].method
    assert ep.requests[0][0] == method
    assert ep.requests[0][1] == method  # an Invoke, no WQL


def _pr_handler(cbs: Any, wu: Any, renames: Any) -> Callable[[str, str, bytes], Any]:
    def handle(action: str, _t: str, body: bytes) -> Any:
        if action == "EnumKey":
            return cbs if b"Component Based Servicing" in body else wu
        return renames

    return handle


@pytest.mark.parametrize(
    ("cbs", "wu", "renames", "row"),
    [
        (_out("EnumKey", ReturnValue=0, sNames=["Packages", "RebootPending"]), _out("EnumKey", ReturnValue=0, sNames=["Results"]),
         _out("GetMultiStringValue", ReturnValue=2), {"component_servicing": 1, "windows_update": 0, "file_rename_operations": 0, "pending": 1}),
        (_out("EnumKey", ReturnValue=0, sNames=["Packages"]), _out("EnumKey", ReturnValue=0, sNames=["RebootRequired"]),
         _out("GetMultiStringValue", ReturnValue=0, sValue=["\\??\\C:\\x.tmp", ""]), {"component_servicing": 0, "windows_update": 1, "file_rename_operations": 1, "pending": 1}),
        (_out("EnumKey", ReturnValue=0), _out("EnumKey", ReturnValue=2),
         _out("GetMultiStringValue", ReturnValue=0, sValue=["", ""]), {"component_servicing": 0, "windows_update": 0, "file_rename_operations": 0, "pending": 0}),
    ],
)  # fmt: skip
async def test_pending_reboot_composite(
    cbs: bytes, wu: bytes, renames: bytes, row: dict[str, int]
) -> None:
    res, ep, _ = await _run(
        "wmi_method_read", {"ref": "registry.pending_reboot"}, _pr_handler(cbs, wu, renames)
    )
    assert res.status == "ok" and res.rows == [row]
    assert [a for a, _t in ep.requests] == ["EnumKey", "EnumKey", "GetMultiStringValue"]


async def test_pending_reboot_composite_denied_and_fields() -> None:
    denied = _out("EnumKey", ReturnValue=5)
    res, _ep, _ = await _run(
        "wmi_method_read", {"ref": "registry.pending_reboot"}, _pr_handler(denied, denied, denied)
    )
    assert res.status == "denied" and res.rows == []
    v = _v("wmi_method_read", {"ref": "registry.pending_reboot"})
    assert v.fields == {"ref": "registry.pending_reboot", "args": {}}
    assert v.row_fields == (
        "component_servicing",
        "windows_update",
        "file_rename_operations",
        "pending",
    )
    assert _err(
        "wmi_method_read",
        {"ref": "registry.pending_reboot", "args": {"key": catalog.ALLOWED_KEYS[0]}},
    ) == ("queries[0].args", "invalid value: registry.pending_reboot takes no args")
    assert wmi_method_read.describe(v.fields).startswith("Registry: pending-reboot signals")
    assert kinds.kind_refusal("wmi_method_read", "user", fields={"ref": "registry.pending_reboot"}) is None  # fmt: skip


# ------------------------------------------------------------------ event_log
NOW = datetime(2026, 12, 4, 10, 0, 0, tzinfo=UTC)


def _ev(rec: int, etype: int = 1, msg: str = "The service stopped.") -> dict[str, Any]:
    return {"RecordNumber": rec, "TimeWritten": "20261204095500.250000+120", "EventCode": 7036, "EventType": etype,
            "SourceName": "Service Control Manager", "Message": msg}  # fmt: skip


@pytest.fixture(autouse=True)
def _clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(event_log, "_now", lambda: NOW)


def test_cim_datetimes() -> None:
    assert event_log.cim_datetime(NOW) == "20261204100000.000000+000"
    assert event_log.iso_of_cim("20261204095500.250000+120") == "2026-12-04T07:55:00.250000Z"
    assert event_log.iso_of_cim("20261204095500.000000-060") == "2026-12-04T10:55:00Z"
    assert event_log.iso_of_cim("yesterday") is None
    # WS-Man's CIM binding: xs:dateTime
    assert event_log.iso_of_cim("2026-12-04T09:55:00.25+02:00") == "2026-12-04T07:55:00.250000Z"
    assert event_log.iso_of_cim("2026-12-04T09:55:00Z") == "2026-12-04T09:55:00Z"


async def test_event_log_first_run_reads_the_lookback() -> None:
    res, ep, _ = await _run(
        "event_log", {"log": "System"}, lambda *_a: _items(_ev(101), _ev(103, 2))
    )
    assert ep.requests == [
        (
            "Enumerate",
            "SELECT RecordNumber, TimeWritten, EventCode, EventType, SourceName, Message FROM Win32_NTLogEvent "
            'WHERE Logfile = "System" AND (EventType = 1 OR EventType = 2) AND TimeWritten >= "20261204094500.000000+000"',
        )
    ]
    assert (
        res.status == "ok"
        and res.cursor == {"log": "System", "record": 103}
        and res.message is None
    )
    assert [r["record"] for r in res.rows] == [103, 101]  # newest first
    assert res.rows[1] == {"record": 101, "time": "2026-12-04T07:55:00.250000Z", "event_id": 7036, "type": "error",
                           "source": "Service Control Manager", "message": "The service stopped.", "log": "System"}  # fmt: skip


async def test_event_log_advances_from_the_cursor() -> None:
    fields = {"log": "Application", "event_ids": [1000], "sources": ["Application Error"]}
    res, ep, _ = await _run(
        "event_log",
        fields,
        lambda *_a: _items(_ev(220, msg="x" * 3000)),
        cursor={"log": "Application", "record": 200},
    )
    assert ep.requests[0][1].endswith(
        'WHERE Logfile = "Application" AND (EventType = 1 OR EventType = 2) AND (EventCode = 1000) '
        'AND (SourceName = "Application Error") AND RecordNumber > 200'
    )
    assert (
        res.cursor == {"log": "Application", "record": 220} and len(res.rows[0]["message"]) == 1024
    )
    # a cursor of another log (the template changed `log`) is a lost cursor: look-back
    res, ep, _ = await _run(
        "event_log",
        {"log": "System"},
        lambda *_a: _items(),
        cursor={"log": "Application", "record": 200},
    )
    assert "TimeWritten >=" in ep.requests[0][1] and res.cursor is None  # fmt: skip


async def test_event_log_nothing_new_keeps_the_cursor() -> None:
    def handler(_a: str, text: str, _b: bytes) -> bytes:
        if "RecordNumber = 300" in text:
            return _items({"RecordNumber": 300})
        return _items()

    res, ep, _ = await _run(
        "event_log", {"log": "System"}, handler, cursor={"log": "System", "record": 300}
    )
    assert (
        res.status == "ok"
        and res.rows == []
        and res.cursor == {"log": "System", "record": 300}
        and res.message is None
    )
    assert len(ep.requests) == 2  # the newer read, then the cursor's own record (still there)


async def test_event_log_cleared_restarts_from_the_lookback() -> None:
    def handler(_a: str, text: str, _b: bytes) -> bytes:
        if "TimeWritten >=" in text:
            return _items(_ev(3), _ev(5))
        return _items()  # nothing above 300, and record 300 is gone

    res, ep, _ = await _run(
        "event_log", {"log": "System"}, handler, cursor={"log": "System", "record": 300}
    )
    assert [r for r, _t in ep.requests] == ["Enumerate"] * 3
    assert res.cursor == {"log": "System", "record": 5}
    assert (
        res.message
        == "the System log was cleared or wrapped since the last collection; read again from the look-back"
    )


def _pages(*pages: list[int]) -> Callable[[str, str, bytes], bytes]:
    """An Enumerate answer and Pull answers holding these record numbers, in this order."""
    answers = [
        _items(
            *[_ev(r) for r in recs], end=i == len(pages) - 1, op="Enumerate" if i == 0 else "Pull"
        )
        for i, recs in enumerate(pages)
    ]
    it = iter(answers)
    return lambda *_a: next(it)


@pytest.mark.parametrize(
    "pages",
    [
        [[50, 49], [48, 47]],  # newest first
        [[47, 48], [49, 50]],  # oldest first
        [[48, 50], [47, 49]],  # mixed
    ],
    ids=["newest_first", "oldest_first", "mixed"],
)
async def test_event_log_keeps_the_newest_whatever_the_order(pages: list[list[int]]) -> None:
    res, ep, _ = await _run(
        "event_log",
        {"log": "System", "max_rows": 3},
        _pages(*pages),
        cursor={"log": "System", "record": 10},
    )
    assert [r["record"] for r in res.rows] == [50, 49, 48] and res.truncated is False
    assert res.cursor == {"log": "System", "record": 50}
    assert res.skipped == 1
    assert (
        res.message
        == "1 older System event since the last collection skipped (max_rows 3); the newest 3 are kept"
    )
    assert [a for a, _t in ep.requests] == [
        "Enumerate",
        "Pull",
    ]  # read to the end, nothing released


async def test_event_log_wrapped_record_numbers_sort_by_time() -> None:
    old = {**_ev(4294967290), "TimeWritten": "20261204095000.000000+000"}
    new = {**_ev(3), "TimeWritten": "20261204095900.000000+000"}
    res, _ep, _ = await _run(
        "event_log", {"log": "System", "max_rows": 1}, lambda *_a: _items(new, old)
    )
    assert [r["record"] for r in res.rows] == [3] and res.skipped == 1
    assert res.cursor == {"log": "System", "record": 3}


async def test_event_log_hard_row_cap_says_at_least() -> None:
    """infra_query_max_rows reached: the rest of the answer is not read (released) and the
    count is a lower bound."""
    pages = _pages([5, 1], [4, 2], [3])
    res, ep, _ = await _run(
        "event_log", {"log": "System", "max_rows": 2}, pages, ctx=ExecCtx(query_max_rows=4)
    )
    assert [r["record"] for r in res.rows] == [5, 4] and res.skipped == 3
    assert (
        res.message
        == "at least 3 older System events since the last collection skipped (max_rows 2); the newest 2 are kept"
    )
    assert [a for a, _t in ep.requests] == ["Enumerate", "Pull", "Release"]


def test_skipped_round_trips_and_defaults() -> None:
    from netmon.infra.collector.interface import QueryResult, to_dict

    q = QueryResult("q", 1, "ok", skipped=7)
    assert QueryResult.from_dict(to_dict(q)).skipped == 7
    d = to_dict(QueryResult("q", 1, "ok"))
    d.pop("skipped")
    assert QueryResult.from_dict(d).skipped == 0


@pytest.fixture
async def storage(rt: Any, admin: httpx.AsyncClient) -> Any:
    rt.features.values["infra_storage"] = True
    try:
        yield admin
    finally:
        rt.features.values.pop("infra_storage", None)


@requires_db
async def test_skipped_events_are_counted_in_the_summary_event(
    rt: Any, storage: httpx.AsyncClient
) -> None:
    """The vendor-events writer adds the kind's skipped count to its one summary event."""
    from netmon.infra.collector import writer as fw
    from netmon.infra.collector.interface import CollectResult, QueryResult
    from tests.test_infra_vendor_events import SENSOR_DEF, _row, _setup, _vendor

    ids = await _setup(rt, storage, "win-busy")
    at = datetime.now(UTC).isoformat()
    q = QueryResult(
        "ems",
        ids["binding"],
        "ok",
        rows=[_row(i) for i in range(5)],
        cursor={"value": "c1"},
        skipped=40,
    )
    res = CollectResult("j", "storage_api", ids["device"], at, at, "ok", results=[q])
    t = fw.Target(ids["sensor"], "sensor", "ems", binding_id=ids["binding"], definition=SENSOR_DEF)
    await fw.apply_batch(rt, [fw.WriteItem(result=res, targets=[t])])
    await rt.drain()
    got = await _vendor(rt, ids["device"])
    assert len(got) == 6
    assert got[-1]["message"] == "EMS: 40 more events in this collection, not stored individually"


async def test_event_log_lookback_setting() -> None:
    _r, ep, _ = await _run(
        "event_log", {"log": "System"}, lambda *_a: _items(), ctx=ExecCtx(eventlog_lookback_s=3600)
    )
    assert ep.requests[0][1].endswith('TimeWritten >= "20261204090000.000000+000"')


# ------------------------------------------------------------------ loader additions
def _template(**over: Any) -> dict[str, Any]:
    t: dict[str, Any] = {
        "schema": 2,
        "id": "qa_windows",
        "name": "QA Windows",
        "priority": 10,
        "match": [],
        "requires": {"source": "winrm", "feature": "infra_servers"},
        "applies_to": {"infra_kind": ["server"]},
        "queries": [
            {"id": "os", "name": "OS", "kind": "wmi_class", "interval_s": 300, "class": "Win32_OperatingSystem",
             "properties": ["Caption", "Version", "ProductType"]},
            {"id": "sys", "name": "System log", "kind": "event_log", "interval_s": 300, "log": "System",
             "events": {"time": "time", "level": "type", "level_map": {"error": "critical", "warning": "warning"},
                        "name": "event_id", "text": "message", "subject": "source", "prefix": "System"}},
        ],
    }  # fmt: skip
    t.update(over)
    return t


def _load(data: dict[str, Any], source: str = "user") -> dict[str, Any]:
    from tests.schema2_cases import load

    return load(data, source)


def test_event_logs_declaration() -> None:
    t = _load(_template())
    assert "event_logs" not in t  # only when declared: digests of other templates unchanged
    q = next(x for x in t["queries"] if x["id"] == "sys")
    assert q["events"]["prefix"] == "System" and q["source"] == "winrm"
    data = _template()
    data["queries"].append(
        {"id": "dns", "name": "DNS", "kind": "event_log", "interval_s": 300, "log": "DNS Server"}
    )
    with pytest.raises(schema2.TemplateError) as e:
        _load(data)
    assert (e.value.path, e.value.message) == (
        "queries[2].log",
        "event log DNS Server is not declared in event_logs",
    )
    t = _load({**copy.deepcopy(data), "event_logs": ["DNS Server", "DNS Server"]})
    assert t["event_logs"] == ["DNS Server"]
    for bad, path, msg in (
        ("System", "event_logs", "invalid value: must be a list of 1-10 log names"),
        ([], "event_logs", "invalid value: must be a list of 1-10 log names"),
        (["a/b"], "event_logs[0]", "invalid event log name: a/b"),
        (
            [f"L{i}" for i in range(11)],
            "event_logs",
            "invalid value: must be a list of 1-10 log names",
        ),
    ):
        with pytest.raises(schema2.TemplateError) as e:
            _load({**copy.deepcopy(data), "event_logs": bad})
        assert (e.value.path, e.value.message) == (path, msg)  # fmt: skip


def _windows_versions() -> dict[str, Any]:
    return {
        "coverage_date": "2026-12-04",
        "supported_versions": [
            {"range": ">=10.0.26100,<10.0.26101", "platform": ["2", "3"],
             "phases": [{"phase": "mainstream", "ends": "2029-11-13"}, {"phase": "extended", "ends": "2034-11-14"}]},
            {"range": ">=10.0.14393,<10.0.14394", "platform": ["2", "3"],
             "phases": [{"phase": "mainstream", "ends": "2022-01-11"}, {"phase": "extended", "ends": "2027-01-12"}]},
        ],
        "best_effort_below": "10.0.14393",
        "version_probe": {"query": "os", "field": "Version", "parse": "dotted", "platform_field": "ProductType", "edition_field": "Caption"},
    }  # fmt: skip


def test_supported_versions_platform() -> None:
    t = _load(_template(**_windows_versions()))
    assert t["supported_versions"] == [">=10.0.26100,<10.0.26101", ">=10.0.14393,<10.0.14394"]
    assert [p["platform"] for p in t["support_phases"]] == [["2", "3"], ["2", "3"]]
    for bad, msg in (
        (["2"] * 9, "invalid value: must be a list of 1-8 items"),
        ([], "invalid value: must be a list of 1-8 items"),
    ):
        data = _template(**_windows_versions())
        data["supported_versions"][0]["platform"] = bad
        with pytest.raises(schema2.TemplateError) as e:
            _load(data)
        assert (e.value.path, e.value.message) == ("supported_versions[0].platform", msg)
    data = _template(**_windows_versions())
    data["supported_versions"][1] = (
        ">=10.0.14393,<10.0.14394"  # a plain range: no platform key anywhere
    )
    t = _load(data)
    assert ["platform" in p for p in t["support_phases"]] == [True]  # fmt: skip


def test_shipped_templates_carry_no_new_keys() -> None:
    from netmon.templates import registry

    for t in registry.build(registry.BUILTIN_DIR, None).service_templates:
        if t["requires"]["source"] == "winrm":
            continue  # [S3-05] the Windows templates use the new keys
        assert "event_logs" not in t, t["id"]
        assert all("platform" not in p for p in t.get("support_phases") or []), t["id"]


@pytest.mark.parametrize(
    ("build", "facts", "today", "want"),
    [
        ("10.0.26100", {"platform": "3"}, date(2026, 12, 4), "supported"),
        ("10.0.26100", {"platform": "2"}, date(2026, 12, 4), "supported"),
        ("10.0.26100", {"platform": "1"}, date(2026, 12, 4), "best_effort"),  # Windows 11 24H2
        ("10.0.26100", None, date(2026, 12, 4), "best_effort"),  # no platform fact: no match
        ("10.0.26100", {}, date(2026, 12, 4), "best_effort"),
        ("10.0.14393", {"platform": "3"}, date(2027, 1, 12), "supported"),
        (
            "10.0.14393",
            {"platform": "3"},
            date(2027, 1, 13),
            "best_effort",
        ),  # Server 2016 after 2027-01-12
        (
            "10.0.20348",
            {"platform": "3"},
            date(2026, 12, 4),
            "best_effort",
        ),  # a gap in this test's table
        ("10.0.27000", {"platform": "3"}, date(2026, 12, 4), "newer"),
        ("6.3.9600", {"platform": "3"}, date(2026, 12, 4), "best_effort"),
    ],
)
def test_version_status_reads_the_platform_fact(
    build: str, facts: Any, today: date, want: str
) -> None:
    t = _load(_template(**_windows_versions()))
    v, _text = ver.parse_detected(build, "dotted")
    assert ver.version_status(t, v, today, t["support_phases"], facts) == want
    sup = ver.support(t["support_phases"], v, today, 30, facts)
    assert (sup is not None) == (
        want == "supported" or (build == "10.0.14393" and facts and facts.get("platform") == "3")
    )


def test_callers_without_facts_keep_the_old_rule() -> None:
    t = _load(_template(**_windows_versions()))
    v, _ = ver.parse_detected("10.0.26100", "dotted")
    assert ver.version_status(t, v, date(2026, 12, 4), t["support_phases"]) == "supported"
    snap = {"template": t, "source_template": t}
    ctx = ver.SupportCtx(today=date(2026, 12, 4), notice_days=30)  # type: ignore[call-arg]
    assert ver.support_view(snap, "10.0.26100", None, ctx, {"platform": "1"})[0] == "best_effort"
    assert ver.support_view(snap, "10.0.26100", None, ctx)[0] == "supported"
