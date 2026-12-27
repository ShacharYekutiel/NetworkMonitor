"""[infra-S3] S3-01 the WS-Man client (architecture § IT.8.2): builders (golden XML per operation,
escaping of every value, the catalog gate on Invoke, no action URI outside the five read-only
operations), the reply parser (DOCTYPE / ENTITY refused, recorded WinRM answers), the fault
mapping, Enumerate → Pull → Release with the element / row / size limits, and the session (TLS
pin checked before any byte, egress guard, redirects off, auth / transport rules).

Until the WS-Man simulator exists (S3-Q0), the replies are recorded SOAP strings below (shapes
of Windows Server 2019 / 2022 WinRM 3.0 answers, synthetic values)."""

# ruff: noqa: E501  (tables and recorded envelopes read best one case per line)
from __future__ import annotations

import ast
import re
import sys
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from netmon.infra.collector.interface import CollectFailure, DeviceRef, ExecCtx
from netmon.infra.kinds import tlspin
from netmon.infra.winrm import auth as auth_mod
from netmon.infra.winrm import catalog, session, wql, wsman

ROOT = Path(__file__).resolve().parents[2]
WINRM = Path(__file__).resolve().parents[1] / "netmon" / "infra" / "winrm"
MID = "11111111-2222-3333-4444-555555555555"
TO = "https://srv01.example.test:5986/wsman"
L = wsman.Limits(max_envelope_bytes=512000, max_elements=100, timeout_s=20)

NS = (
    'xmlns:s="http://www.w3.org/2003/05/soap-envelope" '
    'xmlns:a="http://schemas.xmlsoap.org/ws/2004/08/addressing" '
    'xmlns:w="http://schemas.dmtf.org/wbem/wsman/1/wsman.xsd" '
    'xmlns:n="http://schemas.xmlsoap.org/ws/2004/09/enumeration" '
    'xmlns:p="http://schemas.microsoft.com/wbem/wsman/1/wsman.xsd"'
)


def _header(ruri: str, action: str) -> str:
    return (
        "<s:Header>"
        f"<a:To>{TO}</a:To>"
        f'<w:ResourceURI s:mustUnderstand="true">{ruri}</w:ResourceURI>'
        '<a:ReplyTo><a:Address s:mustUnderstand="true">'
        "http://schemas.xmlsoap.org/ws/2004/08/addressing/role/anonymous</a:Address></a:ReplyTo>"
        f'<a:Action s:mustUnderstand="true">{action}</a:Action>'
        '<w:MaxEnvelopeSize s:mustUnderstand="true">512000</w:MaxEnvelopeSize>'
        f"<a:MessageID>uuid:{MID}</a:MessageID>"
        '<w:Locale xml:lang="en-US" s:mustUnderstand="false"/>'
        '<p:DataLocale xml:lang="en-US" s:mustUnderstand="false"/>'
        "<w:OperationTimeout>PT20.000S</w:OperationTimeout>"
        "</s:Header>"
    )


CIMV2 = "http://schemas.microsoft.com/wbem/wsman/1/wmi/root/cimv2/*"
ENUM = "http://schemas.xmlsoap.org/ws/2004/09/enumeration/"


# ------------------------------------------------------------------ builders: golden XML
def test_golden_identify() -> None:
    env = wsman.build_identify()
    assert (env.op, env.action) == ("identify", None)
    assert env.xml == (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" '
        'xmlns:wsmid="http://schemas.dmtf.org/wbem/wsman/identity/1/wsmanidentity.xsd">'
        "<s:Header/><s:Body><wsmid:Identify/></s:Body></s:Envelope>"
    )


def test_golden_enumerate() -> None:
    q = wql.select(
        "Win32_Service", ["Name", "State"], [{"property": "StartMode", "op": "eq", "value": "Auto"}]
    )
    env = wsman.build_enumerate(TO, "root/cimv2", q, L, MID)
    assert env.op == "enumerate" and env.action == ENUM + "Enumerate"
    assert env.xml == (
        f'<?xml version="1.0" encoding="utf-8"?><s:Envelope {NS}>'
        + _header(CIMV2, ENUM + "Enumerate")
        + "<s:Body><n:Enumerate><w:OptimizeEnumeration/><w:MaxElements>100</w:MaxElements>"
        '<w:Filter Dialect="http://schemas.microsoft.com/wbem/wsman/1/WQL">'
        "SELECT Name, State FROM Win32_Service WHERE StartMode = &quot;Auto&quot;"
        "</w:Filter></n:Enumerate></s:Body></s:Envelope>"
    )  # fmt: skip


def test_golden_pull_and_release() -> None:
    env = wsman.build_pull(TO, "root/cimv2", "uuid:CTX-1", L, MID)
    assert env.op == "pull" and env.action == ENUM + "Pull"
    assert env.xml == (
        f'<?xml version="1.0" encoding="utf-8"?><s:Envelope {NS}>'
        + _header(CIMV2, ENUM + "Pull")
        + "<s:Body><n:Pull><n:EnumerationContext>uuid:CTX-1</n:EnumerationContext>"
        "<n:MaxElements>100</n:MaxElements></n:Pull></s:Body></s:Envelope>"
    )
    env = wsman.build_release(TO, "root/cimv2", "uuid:CTX-1", L, MID)
    assert env.op == "release" and env.action == ENUM + "Release"
    assert env.xml == (
        f'<?xml version="1.0" encoding="utf-8"?><s:Envelope {NS}>'
        + _header(CIMV2, ENUM + "Release")
        + "<s:Body><n:Release><n:EnumerationContext>uuid:CTX-1</n:EnumerationContext>"
        "</n:Release></s:Body></s:Envelope>"
    )


def test_golden_invoke() -> None:
    ruri = "http://schemas.microsoft.com/wbem/wsman/1/wmi/root/default/StdRegProv"
    args = {
        "hDefKey": catalog.HKLM,
        "sSubKeyName": r"SOFTWARE\Microsoft\Updates",
        "sValueName": "X",
    }
    env = wsman.build_invoke(TO, "root/default", "StdRegProv", "GetDWORDValue", args, L, MID)
    assert env.op == "invoke" and env.action == ruri + "/GetDWORDValue"
    assert env.xml == (
        f'<?xml version="1.0" encoding="utf-8"?><s:Envelope {NS}>'
        + _header(ruri, ruri + "/GetDWORDValue")
        + f'<s:Body><m:GetDWORDValue_INPUT xmlns:m="{ruri}">'
        "<m:hDefKey>2147483650</m:hDefKey><m:sSubKeyName>SOFTWARE\\Microsoft\\Updates</m:sSubKeyName>"
        "<m:sValueName>X</m:sValueName></m:GetDWORDValue_INPUT></s:Body></s:Envelope>"
    )  # fmt: skip


def test_every_envelope_is_well_formed_and_message_ids_differ() -> None:
    a = wsman.build_pull(TO, "root/cimv2", "c", L)
    b = wsman.build_pull(TO, "root/cimv2", "c", L)
    assert a.xml != b.xml  # a fresh MessageID each time
    for env in (wsman.build_identify(), a, wsman.build_release(TO, "root/cimv2", "c", L)):
        ET.fromstring(env.xml.split("?>", 1)[1])


# ------------------------------------------------------------------ escaping
@pytest.mark.parametrize(
    "value",
    ['a"b', "a'b", "a<b>c", "a&b", "]]>", "x\ty\nz", "שלום", "C:\\Windows\\system32"],
)
def test_every_value_is_escaped(value: str) -> None:
    env = wsman.build_pull(TO, "root/cimv2", value, L, MID)
    root = ET.fromstring(env.xml.split("?>", 1)[1])
    ctx = root.find(f".//{{{wsman.NS_ENUM}}}EnumerationContext")
    assert ctx is not None and ctx.text == value
    q = wql.select(
        "Win32_Service",
        ["Name"],
        [{"property": "Name", "op": "eq", "value": value.replace("\t", " ").replace("\n", " ")}],
    )
    env = wsman.build_enumerate(TO, "root/cimv2", q, L, MID)
    f = ET.fromstring(env.xml.split("?>", 1)[1]).find(f".//{{{wsman.NS_WSMAN}}}Filter")
    assert f is not None and f.text == q  # fmt: skip


@pytest.mark.parametrize("bad", ["a\x00b", "a\x07b", "a\ufffeb", "a\x1bb"])
def test_characters_xml_cannot_carry_are_refused(bad: str) -> None:
    with pytest.raises(wsman.WsmanError, match="character XML cannot carry"):
        wsman.build_pull(TO, "root/cimv2", bad, L)


@pytest.mark.parametrize(
    ("namespace", "cls"),
    [("root/cimv2/*", None), ("ROOT/cimv2", None), ("root/../x", None), ("root/cimv2", "Win32_Service/*"),
     ("root/cimv2", "x y"), ("root/cimv2", "1abc"), ("root/cimv2\"", None)],
)  # fmt: skip
def test_resource_uri_from_identifiers_only(namespace: str, cls: str | None) -> None:
    with pytest.raises(wql.WqlError):
        wsman.resource_uri(namespace, cls)


# ------------------------------------------------------------------ read-only by construction
FORBIDDEN_URI_PARTS = (
    "ws/2004/09/transfer",
    "ws/2004/08/eventing",
    "wsman/1/windows/shell",
    "/Create",
    "/Put",
    "/Delete",
    "/Subscribe",
    "/Command",
    "/Signal",
    "/Send",
    "/Receive",
    "/Enumerate/Shell",
)


@pytest.mark.parametrize("path", sorted(WINRM.glob("*.py")), ids=lambda p: p.name)
def test_no_write_or_command_action_uri_in_the_client(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    for part in FORBIDDEN_URI_PARTS:
        assert part not in text, (path.name, part)
    assert not re.search(r"shell", text, re.IGNORECASE), path.name


def test_the_builders_are_the_five_operations() -> None:
    tree = ast.parse((WINRM / "wsman.py").read_text(encoding="utf-8"))
    builders = sorted(
        n.name for n in tree.body if isinstance(n, ast.FunctionDef) and n.name.startswith("build_")
    )
    assert builders == [
        "build_enumerate", "build_identify", "build_invoke", "build_pull", "build_release",
    ]  # fmt: skip
    assert wsman.OPERATIONS == ("identify", "enumerate", "pull", "release", "invoke")
    actions = {wsman.ACTION_ENUMERATE, wsman.ACTION_PULL, wsman.ACTION_RELEASE}
    assert actions == {ENUM + "Enumerate", ENUM + "Pull", ENUM + "Release"}


@pytest.mark.parametrize(
    ("namespace", "cls", "method", "args", "msg"),
    [
        ("root/cimv2", "Win32_Process", "Create", {"CommandLine": "calc"}, "not in the read-only catalog"),
        ("root/cimv2", "Win32_Service", "StopService", {}, "not in the read-only catalog"),
        ("root/default", "StdRegProv", "SetDWORDValue",
         {"hDefKey": catalog.HKLM, "sSubKeyName": "x", "sValueName": "y", "uValue": 1}, "not in the read-only catalog"),
        ("root/default", "StdRegProv", "DeleteKey", {"hDefKey": catalog.HKLM, "sSubKeyName": "x"}, "not in the read-only catalog"),
        ("root/cimv2", "StdRegProv", "EnumKey", {"hDefKey": catalog.HKLM, "sSubKeyName": "x"}, "not in the read-only catalog"),
        ("root/default", "StdRegProv", "EnumKey", {"hDefKey": catalog.HKLM}, "takes exactly"),
        ("root/default", "StdRegProv", "EnumKey",
         {"hDefKey": catalog.HKLM, "sSubKeyName": "x", "sValueName": "y"}, "takes exactly"),
        ("root/default", "StdRegProv", "EnumKey", {"hDefKey": "2147483650", "sSubKeyName": "x"}, "must be int"),
        ("root/default", "StdRegProv", "CheckAccess",
         {"hDefKey": catalog.HKLM, "sSubKeyName": "x", "uRequired": True}, "must be int"),
    ],
)  # fmt: skip
def test_invoke_only_of_catalogued_methods(
    namespace: str, cls: str, method: str, args: dict[str, Any], msg: str
) -> None:
    with pytest.raises(catalog.NotCatalogued, match=msg):
        wsman.build_invoke(TO, namespace, cls, method, args, L)


def test_catalog_holds_only_reads() -> None:
    names = {m.name for m in catalog.METHODS.values()}
    assert names == {
        "EnumKey",
        "GetDWORDValue",
        "GetStringValue",
        "GetMultiStringValue",
        "CheckAccess",
    }
    assert {(m.namespace, m.cls) for m in catalog.METHODS.values()} == {("root/default", "StdRegProv")}  # fmt: skip


# ------------------------------------------------------------------ WQL
@pytest.mark.parametrize(
    ("t", "want"),
    [
        ({"property": "Name", "op": "eq", "value": 'a"b'}, 'Name = "a\\"b"'),
        ({"property": "Name", "op": "eq", "value": "a\\b"}, 'Name = "a\\\\b"'),
        ({"property": "Name", "op": "ne", "value": "x"}, 'Name <> "x"'),
        ({"property": "Size", "op": "gt", "value": 10}, "Size > 10"),
        ({"property": "Size", "op": "le", "value": 1.5}, "Size <= 1.5"),
        ({"property": "Started", "op": "eq", "value": True}, "Started = TRUE"),
        ({"property": "Path", "op": "eq", "value": None}, "Path IS NULL"),
        ({"property": "Path", "op": "ne", "value": None}, "Path IS NOT NULL"),
        ({"property": "Name", "op": "prefix", "value": "a%b_c[d"}, 'Name LIKE "a[%]b[_]c[[]d%"'),
        ({"property": "Name", "op": "prefix", "value": 'q"\\'}, 'Name LIKE "q\\"\\\\%"'),
        ({"property": "EventCode", "op": "in", "value": [41, 6008]}, "(EventCode = 41 OR EventCode = 6008)"),
        ({"property": "Name", "op": "in", "value": ["a", 'b" OR 1=1']}, '(Name = "a" OR Name = "b\\" OR 1=1")'),
    ],
)  # fmt: skip
def test_wql_terms(t: dict[str, Any], want: str) -> None:
    assert wql.term(t) == want


@pytest.mark.parametrize(
    ("t", "msg"),
    [
        ({"property": "Name FROM x", "op": "eq", "value": 1}, "invalid property"),
        ({"property": "Name", "op": "like", "value": "x"}, "invalid op"),
        ({"property": "Name", "op": "eq", "value": "a\nb"}, "control characters"),
        ({"property": "Name", "op": "eq", "value": float("nan")}, "finite"),
        ({"property": "Name", "op": "eq", "value": [1]}, "must be a string, number or boolean"),
        ({"property": "Name", "op": "lt", "value": None}, "needs a value"),
        ({"property": "Name", "op": "prefix", "value": 3}, "prefix needs a string"),
        ({"property": "Name", "op": "in", "value": []}, "list of 1-50"),
        ({"property": "Name", "op": "in", "value": list(range(51))}, "list of 1-50"),
        ({"property": "Name", "op": "eq", "value": "x" * 1025}, "limited to 1024"),
    ],
)
def test_wql_refusals(t: dict[str, Any], msg: str) -> None:
    with pytest.raises(wql.WqlError, match=msg):
        wql.term(t)


def test_wql_select() -> None:
    assert wql.select("Win32_LogicalDisk", ["DeviceID", "Size"]) == (
        "SELECT DeviceID, Size FROM Win32_LogicalDisk"
    )
    terms = [
        {"property": "DriveType", "op": "eq", "value": 3},
        {"property": "Size", "op": "gt", "value": 0},
    ]
    assert wql.select("Win32_LogicalDisk", ["DeviceID"], terms) == (
        "SELECT DeviceID FROM Win32_LogicalDisk WHERE DriveType = 3 AND Size > 0"
    )  # fmt: skip
    for cls, props, msg in (
        ("Win32_X;", ["A"], "invalid class"),
        ("Win32_X", [], "1-32"),
        ("Win32_X", ["*"], "invalid property"),
    ):
        with pytest.raises(wql.WqlError, match=re.escape(msg)):
            wql.select(cls, props)
    with pytest.raises(wql.WqlError, match="at most 8"):
        wql.select("Win32_X", ["A"], [{"property": "A", "op": "eq", "value": 1}] * 9)


# ------------------------------------------------------------------ recorded replies
def _reply(body: str, extra_ns: str = "") -> bytes:
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        f'<s:Envelope xml:lang="en-US" {NS} xmlns:x="http://www.w3.org/2001/XMLSchema-instance" '
        f'xmlns:b="http://schemas.dmtf.org/wbem/wsman/1/cimbinding.xsd"{extra_ns}>'
        "<s:Header><a:Action>"
        "http://schemas.xmlsoap.org/ws/2004/09/enumeration/EnumerateResponse</a:Action>"
        "<a:MessageID>uuid:AAAAAAAA-0000-0000-0000-000000000001</a:MessageID>"
        f"<a:RelatesTo>uuid:{MID}</a:RelatesTo></s:Header>"
        f"<s:Body>{body}</s:Body></s:Envelope>"
    ).encode()


def _frag(name: str, state: str, extra: str = "") -> str:
    return f"<w:XmlFragment><Name>{name}</Name><State>{state}</State>{extra}</w:XmlFragment>"


ENUMERATE_FIRST = _reply(
    "<n:EnumerateResponse><n:EnumerationContext>uuid:CTX-1</n:EnumerationContext><w:Items>"
    + _frag("Dhcp", "Running", '<StartTime x:nil="true"/>')
    + _frag("W32Time", "Stopped", "<Since><Datetime>2026-12-01T10:00:00Z</Datetime></Since>")
    + "</w:Items></n:EnumerateResponse>"
)
PULL_LAST = _reply(
    "<n:PullResponse><w:Items>"
    + _frag("WinRM", "Running", "<Ip>10.0.0.5</Ip><Ip>fe80::1</Ip>")
    + "</w:Items><n:EndOfSequence/></n:PullResponse>"
)
IDENTIFY = (
    b'<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" '
    b'xmlns:wsmid="http://schemas.dmtf.org/wbem/wsman/identity/1/wsmanidentity.xsd">'
    b"<s:Header/><s:Body><wsmid:IdentifyResponse>"
    b"<wsmid:ProtocolVersion>http://schemas.dmtf.org/wbem/wsman/1/wsman.xsd</wsmid:ProtocolVersion>"
    b"<wsmid:ProductVendor>Microsoft Corporation</wsmid:ProductVendor>"
    b"<wsmid:ProductVersion>OS: 10.0.20348 SP: 0.0 Stack: 3.0</wsmid:ProductVersion>"
    b"</wsmid:IdentifyResponse></s:Body></s:Envelope>"
)


def test_parse_enumerate_and_pull_pages() -> None:
    p = wsman.parse_page(wsman.parse_xml(ENUMERATE_FIRST), L)
    assert p.context == "uuid:CTX-1" and p.end is False
    assert p.rows == [
        {"Name": "Dhcp", "State": "Running", "StartTime": None},
        {"Name": "W32Time", "State": "Stopped", "Since": "2026-12-01T10:00:00Z"},
    ]
    p = wsman.parse_page(wsman.parse_xml(PULL_LAST), L)
    assert p.end is True and p.context is None
    assert p.rows == [{"Name": "WinRM", "State": "Running", "Ip": ["10.0.0.5", "fe80::1"]}]


def test_parse_class_items_identify_and_invoke() -> None:
    items = (
        "<n:EnumerateResponse><n:EnumerationContext/><w:Items>"
        '<c:Win32_OperatingSystem xmlns:c="http://schemas.microsoft.com/wbem/wsman/1/wmi/root/cimv2/Win32_OperatingSystem">'
        "<c:BuildNumber>20348</c:BuildNumber><c:ProductType>3</c:ProductType></c:Win32_OperatingSystem>"
        "</w:Items><w:EndOfSequence/></n:EnumerateResponse>"
    )  # fmt: skip
    p = wsman.parse_page(wsman.parse_xml(_reply(items)), L)
    assert p.rows == [{"BuildNumber": "20348", "ProductType": "3"}] and p.end and p.context is None
    assert wsman.parse_identify(wsman.parse_xml(IDENTIFY))["ProductVersion"].startswith(
        "OS: 10.0.20348"
    )
    out = _reply(
        '<p:GetDWORDValue_OUTPUT xmlns:p="http://schemas.microsoft.com/wbem/wsman/1/wmi/root/default/StdRegProv">'
        "<p:ReturnValue>0</p:ReturnValue><p:uValue>1</p:uValue></p:GetDWORDValue_OUTPUT>"
    )  # fmt: skip
    assert wsman.parse_invoke(wsman.parse_xml(out), "GetDWORDValue") == {
        "ReturnValue": "0",
        "uValue": "1",
    }


@pytest.mark.parametrize(
    "body",
    [
        b'<?xml version="1.0"?><!DOCTYPE s [<!ENTITY x "y">]><s:Envelope/>',
        b"<!doctype html><html/>",
        b'<?xml version="1.0"?><!ENTITY % p SYSTEM "http://example.test/x">',
        b"<s:Envelope><!-- --><! DOCTYPE x></s:Envelope>",
        '<?xml version="1.0" encoding="utf-16"?><!DOCTYPE x [<!ENTITY a "b">]><x/>'.encode(
            "utf-16"
        ),
    ],
)
def test_doctype_or_entity_reply_is_refused(body: bytes) -> None:
    with pytest.raises(wsman.WsmanError, match="DOCTYPE or ENTITY") as e:
        wsman.parse_xml(body)
    assert e.value.status == "error"


def test_not_xml_and_utf16_answers() -> None:
    with pytest.raises(wsman.WsmanError, match="not well-formed"):
        wsman.parse_xml(b"<html><body>Bad gateway")
    with pytest.raises(wsman.WsmanError, match="not valid UTF-8"):
        wsman.parse_xml(b"<x>\xff\xfe\xfa</x>")
    utf16 = IDENTIFY.decode().replace(
        "<s:Envelope", '<?xml version="1.0" encoding="utf-16"?><s:Envelope', 1
    )
    root = wsman.parse_xml(utf16.encode("utf-16"))
    assert wsman.parse_identify(root)["ProductVendor"] == "Microsoft Corporation"


def test_items_above_max_elements_are_an_error() -> None:
    body = "<n:PullResponse><w:Items>" + _frag("a", "b") * 3 + "</w:Items></n:PullResponse>"
    with pytest.raises(wsman.WsmanError, match="3 items in one answer"):
        wsman.parse_page(wsman.parse_xml(_reply(body)), wsman.Limits(max_elements=2))


# ------------------------------------------------------------------ faults
def _fault(subcode: str, reason: str, detail: str = "") -> bytes:
    return _reply(
        "<s:Fault><s:Code><s:Value>s:Sender</s:Value>"
        f"<s:Subcode><s:Value>{subcode}</s:Value></s:Subcode></s:Code>"
        f'<s:Reason><s:Text xml:lang="en-US">{reason}</s:Text></s:Reason>'
        f"<s:Detail>{detail}</s:Detail></s:Fault>",
        ' xmlns:f="http://schemas.microsoft.com/wbem/wsman/1/wsmanfault"',
    )


def _wsman_fault(code: int, message: str) -> str:
    return f'<f:WSManFault Code="{code}" Machine="srv01"><f:Message>{message}</f:Message></f:WSManFault>'


FAULTS = [
    (_fault("w:AccessDenied", "Access is denied."), "auth_failed", "access denied (WS-Man)", None),
    (_fault("w:InternalError", "The WS-Management service cannot process the request.",
            _wsman_fault(2147749891, "Access denied")), "denied", wsman.DENIED_TEXT, 0x80041003),
    (_fault("w:InternalError", "The WS-Management service cannot process the request.",
            '<p:MSFT_WmiError xmlns:p="http://schemas.microsoft.com/wbem/wsman/1/wmi/root/cimv2/MSFT_WmiError">'
            "<p:error_Code>2147749904</p:error_Code><p:Message>Invalid class </p:Message></p:MSFT_WmiError>"),
     "not_present", "Invalid class", 0x80041010),
    (_fault("w:InvalidResourceURI", "The namespace is invalid.", _wsman_fault(0x8004100E, "Invalid namespace")),
     "not_present", "Invalid namespace", 0x8004100E),
    (_fault("w:EncodingLimit", "The response that the WS-Management service computed exceeds the maximum envelope size."),
     "error", wsman.ENCODING_LIMIT_TEXT, None),
    (_fault("w:TimedOut", "The WS-Management service cannot complete the operation within the time specified."),
     "timeout", "the server did not answer within the operation timeout", None),
    (_fault("w:QuotaLimit", "The quota\n\tlimit was\r\n   reached."), "error", "The quota limit was reached.", None),
]  # fmt: skip


@pytest.mark.parametrize(("body", "status", "text", "wmi"), FAULTS)
def test_fault_mapping(body: bytes, status: str, text: str, wmi: int | None) -> None:
    err = wsman.fault_of(wsman.parse_xml(body))
    assert err is not None
    assert err.status == status
    assert text in err.message, err.message
    if wmi is not None:
        assert err.wmi_code == wmi


def test_nested_provider_fault_gives_the_wmi_code() -> None:
    """WinRM nests the WMI code in a ProviderFault inside the WS-Man fault (0x80338000)."""
    inner = (
        '<f:ProviderFault provider="WMI Provider"><f:WSManFault Code="2147749911" Machine="srv01">'
        "<f:Message>WMI error 0x80041017</f:Message></f:WSManFault></f:ProviderFault>"
    )
    detail = f'<f:WSManFault Code="2150859008" Machine="srv01"><f:Message>{inner}Invalid query</f:Message></f:WSManFault>'
    err = wsman.fault_of(wsman.parse_xml(_fault("w:InternalError", "Invalid query", detail)))
    assert err is not None and err.status == "error" and err.wmi_code == 0x80041017


def test_fault_text_is_sanitised_and_capped() -> None:
    pw = "Pw-" + "x" * 12
    body = _fault("w:InternalError", f"user DOMAIN\\svc-read with {pw} " + "y" * 400)
    err = wsman.fault_of(wsman.parse_xml(body), [pw])
    assert err is not None and err.status == "error"
    assert pw not in err.message and "***" in err.message and "svc-read" in err.message
    assert len(err.message) <= wsman.FAULT_TEXT_MAX
    assert wsman.fault_of(wsman.parse_xml(PULL_LAST)) is None


# ------------------------------------------------------------------ the client over a mock transport
class Server:
    """A scripted WS-Man endpoint: answers by action, records what arrives."""

    def __init__(self, pages: list[bytes], *, status: int = 200) -> None:
        self.pages = list(pages)
        self.status = status
        self.seen: list[str] = []
        self.bodies: list[bytes] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = request.content
        self.bodies.append(body)
        m = re.search(rb"<a:Action[^>]*>([^<]+)</a:Action>", body)
        action = m.group(1).decode().rsplit("/", 1)[-1] if m else "Identify"
        self.seen.append(action)
        if action == "Release":
            return httpx.Response(200, content=_reply("<n:ReleaseResponse/>"))
        return httpx.Response(self.status, content=self.pages.pop(0) if self.pages else b"")


def _client(server: Callable[[httpx.Request], httpx.Response], **kw: Any) -> wsman.WsmanClient:
    http = httpx.AsyncClient(transport=httpx.MockTransport(server), follow_redirects=False)
    return wsman.WsmanClient(http, TO, httpx.BasicAuth("u", "pw"), **kw)


def _page(
    names: list[str], *, ctx: str | None = "uuid:CTX", end: bool = False, op: str = "Pull"
) -> bytes:
    items = "".join(_frag(n, "Running") for n in names)
    c = f"<n:EnumerationContext>{ctx}</n:EnumerationContext>" if ctx else ""
    tail = "<n:EndOfSequence/>" if end else ""
    return _reply(f"<n:{op}Response>{c}<w:Items>{items}</w:Items>{tail}</n:{op}Response>")  # fmt: skip


async def test_enumerate_pulls_to_the_end() -> None:
    srv = Server([ENUMERATE_FIRST, PULL_LAST])
    rows, truncated = await _client(srv).enumerate(
        "root/cimv2", "SELECT Name FROM Win32_Service", L
    )
    assert [r["Name"] for r in rows] == ["Dhcp", "W32Time", "WinRM"] and truncated is False
    assert srv.seen == ["Enumerate", "Pull"]
    assert b"Basic " not in srv.bodies[0]  # the credential is a header, never in the body


async def test_rows_capped_then_released() -> None:
    lim = wsman.Limits(max_elements=2, max_rows=3, timeout_s=5)
    srv = Server([_page(["a", "b"], op="Enumerate"), _page(["c", "d"]), _page(["e"], end=True)])
    client = _client(srv)
    rows, truncated = await client.enumerate("root/cimv2", "SELECT Name FROM Win32_Service", lim)
    assert [r["Name"] for r in rows] == ["a", "b", "c"] and truncated is True
    assert srv.seen == ["Enumerate", "Pull", "Release"]
    assert client.sent == ["enumerate", "pull", "release"]
    # exactly at the cap with the end reached: not truncated, nothing released
    srv = Server([_page(["a", "b"], op="Enumerate"), _page(["c"], end=True, ctx=None)])
    rows, truncated = await _client(srv).enumerate("root/cimv2", "q", lim)
    assert len(rows) == 3 and truncated is False and srv.seen == ["Enumerate", "Pull"]


async def test_an_enumeration_that_never_ends_is_released_and_fails() -> None:
    lim = wsman.Limits(max_elements=10, max_rows=10, timeout_s=5)
    srv = Server([_page([], op="Enumerate")] + [_page([]) for _ in range(5)])
    with pytest.raises(wsman.WsmanError, match="did not end"):
        await _client(srv).enumerate("root/cimv2", "q", lim)
    assert srv.seen[-1] == "Release"


@pytest.mark.parametrize(
    ("status", "body", "want_status", "want"),
    [
        (401, b"", "auth_failed", "HTTP 401"),
        (302, b"", "error", "redirects are not followed"),
        (500, FAULTS[0][0], "auth_failed", "access denied"),
        (500, FAULTS[1][0], "denied", "WMI namespace read"),
        (503, b"", "error", "HTTP 503"),
        (200, b"<!DOCTYPE x><x/>", "error", "DOCTYPE"),
    ],
)
async def test_http_answers(status: int, body: bytes, want_status: str, want: str) -> None:
    srv = Server([body], status=status)
    with pytest.raises(wsman.WsmanError) as e:
        await _client(srv).identify(L)
    assert e.value.status == want_status and want in e.value.message


async def test_non_soap_answers_are_reported_by_status() -> None:
    html = b"<!DOCTYPE HTML><html><body>Error response</body></html>"

    def server(status: int, ctype: str) -> Callable[[httpx.Request], httpx.Response]:
        return lambda _r: httpx.Response(status, content=html, headers={"content-type": ctype})

    for status, ctype, want in (
        (501, "text/html;charset=utf-8", "HTTP 501"),
        (502, "text/html", "HTTP 502"),
        (200, "text/html", "unexpected answer (text/html)"),
    ):
        with pytest.raises(wsman.WsmanError) as e:
            await _client(server(status, ctype)).identify(L)
        assert (e.value.status, e.value.message) == ("error", want)
    # an XML-typed answer is parsed, so a DOCTYPE in it is refused
    with pytest.raises(wsman.WsmanError, match="DOCTYPE"):
        await _client(server(500, "application/soap+xml;charset=UTF-8")).identify(L)


async def test_response_size_cap() -> None:
    srv = Server([ENUMERATE_FIRST])
    lim = wsman.Limits(response_max_bytes=200, timeout_s=5)
    with pytest.raises(wsman.WsmanError, match="response larger than 200 bytes"):
        await _client(srv).enumerate("root/cimv2", "q", lim)


async def test_invoke_round_trip_and_gate() -> None:
    out = _reply(
        '<p:CheckAccess_OUTPUT xmlns:p="http://schemas.microsoft.com/wbem/wsman/1/wmi/root/default/StdRegProv">'
        "<p:bGranted>false</p:bGranted><p:ReturnValue>0</p:ReturnValue></p:CheckAccess_OUTPUT>"
    )  # fmt: skip
    srv = Server([out])
    c = _client(srv)
    args = {"hDefKey": catalog.HKLM, "sSubKeyName": "SYSTEM", "uRequired": 2}
    assert await c.invoke("root/default", "StdRegProv", "CheckAccess", args, L) == {
        "bGranted": "false", "ReturnValue": "0",
    }  # fmt: skip
    assert srv.seen == ["CheckAccess"]
    with pytest.raises(catalog.NotCatalogued):
        await c.invoke("root/default", "StdRegProv", "SetStringValue", args, L)
    assert srv.seen == ["CheckAccess"]  # nothing sent for a refused method


# ------------------------------------------------------------------ session
def test_limits_from_settings() -> None:
    ctx = ExecCtx(
        response_max_bytes=1000,
        query_max_rows=50,
        winrm_max_envelope_bytes=153600,
        winrm_max_elements=7,
    )
    assert session.limits(ctx, 12.5) == wsman.Limits(153600, 7, 1000, 50, 12.5)  # fmt: skip


DEV = DeviceRef(1, "srv01", "srv01.example.test")


STRICT = auth_mod.Policy()  # the protections' defaults: HTTPS only, NTLM off
OPEN = auth_mod.Policy(https_only=False, ntlm_allowed=True)


@pytest.mark.parametrize(
    ("secret", "policy", "step", "cls", "text"),
    [
        ({}, STRICT, "auth", "no_credentials", "No WinRM credentials"),
        ({"auth": "basic"}, STRICT, "auth", "no_credentials", "No WinRM credentials"),
        ({"auth": "basic", "username": "u", "password": "p", "transport": "http"}, STRICT, "connect", "protocol",
         "WinRM over HTTP is turned off (setting infra_encrypted_transport_only)"),
        ({"auth": "basic", "username": "u", "password": "p", "transport": "http"}, OPEN, "connect", "protocol",
         "basic authentication needs HTTPS"),
        ({"auth": "certificate", "client_cert_pem": "x", "client_key_pem": "y", "transport": "http"}, OPEN, "connect",
         "protocol", "certificate authentication needs HTTPS"),
        ({"auth": "ntlm", "username": "u", "password": "p"}, STRICT, "auth", "protocol", "NTLM is turned off (setting infra_ntlm_allowed)"),
        ({"auth": "kerberos", "username": "u", "password": "p"}, STRICT, "auth", "protocol", "Kerberos needs the server's DNS name"),
        ({"auth": "service_identity"}, STRICT, "auth", "not_installed", "only on the native Windows install"),
        ({"auth": "telnet", "username": "u"}, STRICT, "auth", "error", "unknown WinRM authentication telnet"),
    ],
)  # fmt: skip
async def test_session_rules(
    secret: dict[str, Any], policy: Any, step: str, cls: str, text: str
) -> None:
    s = session.WinrmSession(policy)
    host = "192.0.2.10" if secret.get("auth") == "kerberos" else "srv01.example.test"
    with pytest.raises(CollectFailure) as e:
        await s.open(DeviceRef(1, "srv01", host), secret)
    assert (e.value.step, e.value.error_class) == (step, cls) and text in str(e.value), str(e.value)
    assert s.client is None


async def test_session_endpoint_and_transport() -> None:
    s = session.WinrmSession()
    await s.open(DEV, {"auth": "basic", "username": "u", "password": "pw-123"})
    try:
        assert s.client is not None and s.http is not None
        assert s.client.url == "https://srv01.example.test:5986/wsman"
        assert s.http.follow_redirects is False and s.http.trust_env is False
        assert s.client.secrets == ("pw-123",)
    finally:
        await s.close()
    await s.open(DeviceRef(2, "v6", "fe80::5"), {"auth": "basic", "username": "u", "port": 15986})
    try:
        assert s.client is not None and s.client.url == "https://[fe80::5]:15986/wsman"
    finally:
        await s.close()


async def test_egress_guard_blocks_before_any_byte() -> None:
    s = session.WinrmSession()
    await s.open(
        DeviceRef(3, "meta", "169.254.169.254"), {"auth": "basic", "username": "u", "password": "p"}
    )
    try:
        assert s.client is not None
        with pytest.raises(wsman.WsmanError, match="Blocked target") as e:
            await s.client.identify(L)
        assert e.value.status == "error"
    finally:
        await s.close()


# pin mismatch against a real TLS listener (the F0 appliance sim): nothing reaches its log
sys.path.insert(0, str(ROOT / "tests" / "sim" / "httpapp"))


@pytest.fixture(scope="module")
def tls_app(tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[Any, str]]:
    from harness import start_appliance

    from tests.test_infra_credentials import _cert

    c, k, _pem, fp = _cert(tmp_path_factory.mktemp("wsman-tls"))
    app = start_appliance(version="2.4.1", cert=str(c), key=str(k))
    try:
        yield app, fp
    finally:
        app.stop()


async def test_pin_mismatch_sends_nothing(tls_app: tuple[Any, str]) -> None:
    app, fp = tls_app
    app.reset()  # loopback egress is allowed for the test session (conftest)
    app.clear_log()
    wrong = "0" * 64
    s = session.WinrmSession()
    secret = {"auth": "basic", "username": "u", "password": "pw", "port": app.port,
              "verify_tls": False, "pinned_sha256": wrong}  # fmt: skip
    await s.open(DeviceRef(4, "app", "127.0.0.1"), secret)
    try:
        assert s.client is not None
        with pytest.raises(wsman.WsmanError) as e:
            await s.client.identify(L)
        assert tlspin.PIN_MISMATCH in e.value.message, e.value.message
    finally:
        await s.close()
    assert app.log() == []
    # the right pin: the POST reaches the server (the appliance serves GET only: HTTP 501)
    s = session.WinrmSession()
    await s.open(DeviceRef(4, "app", "127.0.0.1"), {**secret, "pinned_sha256": fp})
    try:
        assert s.client is not None
        with pytest.raises(wsman.WsmanError, match="HTTP 501"):
            await s.client.identify(L)
    finally:
        await s.close()


# ------------------------------------------------------------------ owner: Server 2025, a non-admin
# reading Win32_Service: Windows answers with WS-Man's own "WMI access denied" code (0x80338104 in
# MSFT_WmiError.error_Code), the sentence in Reason and again in the detail's Message
SVC_DENIED = "The WS-Management service cannot process the request. The WMI service returned an 'access denied' error. "
WIN2025_SERVICE_DENIED = _fault(
    "w:InternalError",
    SVC_DENIED,
    '<p:MSFT_WmiError xmlns:p="http://schemas.microsoft.com/wbem/wsman/1/wmi/root/cimv2/MSFT_WmiError">'
    "<p:CIMStatusCode>2</p:CIMStatusCode><p:Message>" + SVC_DENIED + "</p:Message>"
    "<p:MessageID>HRESULT 0x80338104</p:MessageID><p:error_Code>2150859012</p:error_Code>"
    "</p:MSFT_WmiError>",
)  # fmt: skip


def test_wsman_wmi_access_denied_is_denied() -> None:
    err = wsman.fault_of(wsman.parse_xml(WIN2025_SERVICE_DENIED))
    assert err is not None
    assert (err.status, err.wmi_code, err.message) == ("denied", 0x80041003, wsman.DENIED_TEXT)


def test_fault_text_said_once() -> None:
    other = _fault(
        "w:InternalError",
        "Something odd happened.",
        _wsman_fault(2150859999, "Something odd happened. "),
    )
    err = wsman.fault_of(wsman.parse_xml(other))
    assert err is not None and err.status == "error"
    assert err.message == "Something odd happened."
    assert wsman.distinct_texts(["A b.", "a  B.", "", "A b. More.", "C"]) == ["A b. More.", "C"]
    assert wsman.distinct_texts(["The request failed.", "Invalid class"]) == [
        "The request failed.",
        "Invalid class",
    ]
