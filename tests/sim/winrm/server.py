#!/usr/bin/env python3
"""[infra-S3] S3-Q0 — WS-Man (WinRM) simulator (architecture § IT.8.10; tests/sim/winrm/README.md).

    <password> | python3 tests/sim/winrm/server.py --password-stdin --version 2022 \
        [--kdc-dir DIR] [--kerberos-user svc-read=nonadmin] [--host 127.0.0.1] [--state-dir DIR]

Prints one line ``READY {json}`` (urls, ports, CA, pin, client certificates, profiles, control URL — never a
password). Standard library + pyspnego (NTLM acceptor and its message encryption) + gssapi (the Kerberos acceptor and
its message encryption, only with ``--kdc-dir``). SIGTERM / SIGINT stop it.

Listeners: HTTPS (test CA, TLS 1.2 floor, optional client certificate) and HTTP, both ``POST /wsman``.
Auth: Basic (HTTPS only), NTLM (pyspnego), Kerberos / Negotiate-Kerberos (raw gssapi, ``--kdc-dir``), NTLM inside SPNEGO, client
certificate (HTTPS; ``Authorization: http://schemas.dmtf.org/wbem/wsman/1/wsman/secprofile/https/mutual``).
Negotiate / NTLM authenticate the TCP connection (as HTTP.sys); HTTP needs message encryption
(``multipart/encrypted``, MS-WSMV), an unencrypted body on HTTP → 401.
Operations: Identify, Enumerate (WQL, ``OptimizeEnumeration``, ``MaxElements``), Pull, Release, Invoke of the
``StdRegProv`` reads (EnumKey, GetDWORDValue, GetStringValue, GetMultiStringValue, CheckAccess). Every other action
→ a SOAP fault **and** a request-log line. Answers larger than the request's ``MaxEnvelopeSize`` → EncodingLimit.
"""

from __future__ import annotations

import argparse
import base64
import copy
import hashlib
import hmac
import json
import os
import re
import shutil
import signal
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import xml.etree.ElementTree as ET
import xml.parsers.expat
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import build_fixtures as bf
import wqlsim
from profiles import CERT_PREFIX, COMPUTER, DEFAULT_KERBEROS, DOMAIN, PROFILES

SERVER_NAME = "winrm.example.test"
NS_SOAP = "http://www.w3.org/2003/05/soap-envelope"
NS_ADDR = "http://schemas.xmlsoap.org/ws/2004/08/addressing"
NS_WSMAN = "http://schemas.dmtf.org/wbem/wsman/1/wsman.xsd"
NS_ENUM = "http://schemas.xmlsoap.org/ws/2004/09/enumeration"
NS_IDENTITY = "http://schemas.dmtf.org/wbem/wsman/identity/1/wsmanidentity.xsd"
NS_FAULT = "http://schemas.microsoft.com/wbem/wsman/1/wsmanfault"
NS_CIM = "http://schemas.dmtf.org/wbem/wscim/1/common"
NS_XSI = "http://www.w3.org/2001/XMLSchema-instance"
WMI_BASE = "http://schemas.microsoft.com/wbem/wsman/1/wmi/"
WQL_DIALECT = "http://schemas.microsoft.com/wbem/wsman/1/WQL"
CERT_AUTH = "http://schemas.dmtf.org/wbem/wsman/1/wsman/secprofile/https/mutual"
BOUNDARY = b"Encrypted Boundary"
ENC_PROTOCOL = "application/HTTP-SPNEGO-session-encrypted"
WMI_ACCESS_DENIED = 0x80041003
WMI_INVALID_CLASS = 0x80041010
WMI_INVALID_QUERY = 0x80041017
WSMAN_PROVIDER = 2150858752  # 0x80338000: "the WS-Management service cannot process the request" (provider error)
HKLM = 0x80000002
KEY_SET_VALUE, KEY_CREATE_SUB_KEY = 0x2, 0x4
FAULTS = {"slow", "envelope_too_large", "invalid_class", "oversized", "doctype"}
REG_METHODS = {"EnumKey", "GetDWORDValue", "GetStringValue", "GetMultiStringValue", "CheckAccess"}
ERROR_ACCESS_DENIED = 5  # [infra-S7] StdRegProv ReturnValue of a key the account may not open
LEAK_MARKER = "QA-LEAK-MARKER"  # [infra-S7] the SharePoint overlay's `dsn` password: f"{LEAK_MARKER}-dsn-<random>"


def _crlf_free(v: str) -> str:
    """No CR / LF / NUL in a header name or value (no request-derived response splitting)."""
    return str(v).replace("\r", "").replace("\n", "").replace("\x00", "")


# ------------------------------------------------------------------------------------------------ certificates
def make_certs(cert_dir: Path, hosts: list[str]) -> dict[str, Any]:
    """Test CA (EC P-256, 2 days), the server certificate (127.0.0.1, localhost, winrm.example.test, the listen
    host) and one client certificate per profile (CN qa-cert-<profile>, clientAuth)."""
    cert_dir.mkdir(parents=True, exist_ok=True)
    ossl = shutil.which("openssl")
    if not ossl:
        raise RuntimeError("openssl CLI not found (needed for the test CA)")

    def run(*args: str) -> None:
        subprocess.run([ossl, *args], check=True, capture_output=True)

    ca_key, ca_pem = cert_dir / "ca.key", cert_dir / "ca.pem"
    run("ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(ca_key))
    run("req", "-x509", "-new", "-key", str(ca_key), "-sha256", "-days", "2", "-out", str(ca_pem),
        "-subj", "/CN=NetworkMonitor WinRM sim test CA", "-addext", "basicConstraints=critical,CA:TRUE",
        "-addext", "keyUsage=critical,keyCertSign,cRLSign", "-addext", "subjectKeyIdentifier=hash")  # fmt: skip

    def leaf(name: str, cn: str, ext: str) -> tuple[Path, Path]:
        key, csr, pem, extf = (cert_dir / f"{name}.{s}" for s in ("key", "csr", "pem", "ext"))
        extf.write_text(ext)
        run("ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(key))
        run("req", "-new", "-key", str(key), "-out", str(csr), "-subj", f"/CN={cn}")
        run("x509", "-req", "-in", str(csr), "-CA", str(ca_pem), "-CAkey", str(ca_key), "-CAcreateserial",
            "-days", "2", "-sha256", "-extfile", str(extf), "-out", str(pem))  # fmt: skip
        key.chmod(0o600)
        return pem, key

    sans = []
    for h in dict.fromkeys(["127.0.0.1", "localhost", SERVER_NAME, *hosts]):
        try:
            socket.inet_pton(socket.AF_INET6 if ":" in h else socket.AF_INET, h)
            sans.append(f"IP:{h}")
        except OSError:
            sans.append(f"DNS:{h}")
    base = "basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\n"
    pem, key = leaf("server", SERVER_NAME, base + f"extendedKeyUsage=serverAuth\nsubjectAltName={','.join(sans)}\n")
    clients = {}
    for profile in PROFILES:
        cpem, ckey = leaf(f"client-{profile}", CERT_PREFIX + profile, base + "extendedKeyUsage=clientAuth\n")
        clients[profile] = {"cert_file": str(cpem), "key_file": str(ckey)}
    der = ssl.PEM_cert_to_DER_cert(pem.read_text())
    return {"ca_file": str(ca_pem), "cert_file": str(pem), "key_file": str(key),
            "cert_sha256": hashlib.sha256(der).hexdigest(), "clients": clients}  # fmt: skip


# ------------------------------------------------------------------------------------------------ state
class State:
    def __init__(self, version: str, fixtures: Path, password: str, kerberos: dict[str, str],
                 capture: dict[str, Any] | None = None) -> None:  # fmt: skip
        self.version = version
        self.about_version = str(((capture or {}).get("about") or {}).get("Version") or "0.0")
        if capture is not None:  # `netmon infra-capture` of a winrm binding (S3-Q4)
            self.classes: dict[str, dict[str, Any]] = capture["classes"]
            self.registry: dict[str, Any] = capture["registry"]
        else:
            self.classes = json.loads((fixtures / version / "classes.json").read_text())
            self.registry = json.loads((fixtures / version / "registry.json").read_text())
        self.password = password
        self.kerberos = kerberos
        self.exchange: dict[str, Any] | None = None
        # [infra-S7] S7-Q0 SharePoint overlay: keys denied by the ACL profile, values whose read is a violation
        self.sharepoint: dict[str, Any] | None = None
        self.denied_keys: list[str] = []
        self.forbidden_values: set[tuple[str, str]] = set()
        self.violations: list[dict[str, Any]] = []
        self.lock = threading.Lock()
        self.log: list[dict[str, Any]] = []
        self.seq = 0
        self.faults: list[dict[str, Any]] = []
        self.contexts: dict[str, dict[str, Any]] = {}
        self.accounts = {u.lower(): p for p, u in PROFILES.items()}

    def apply_exchange(self, overlay: dict[str, Any]) -> None:
        """[infra-S6] S6-Q0 an Exchange-server overlay (tests/sim/winrm/exchange/<SERVER>.json): its services
        appended to Win32_Service, its performance classes added, its Application records appended with the
        next RecordNumber, its registry keys added. Everything else stays the OS fixture's."""
        self.exchange = overlay
        cimv2 = self.classes.setdefault("root/cimv2", {})
        svc = cimv2["Win32_Service"]
        svc["instances"] += [{p: row.get(p) for p in svc["properties"]} for row in overlay["services"]]
        for ns, classes in overlay["classes"].items():
            self.classes.setdefault(ns, {}).update(copy.deepcopy(classes))
        log = cimv2["Win32_NTLogEvent"]
        for e in overlay["events"]:
            nums = [r["RecordNumber"] for r in log["instances"] if r["Logfile"] == e["log"]]
            et = int(e["type"])
            log["instances"].append({
                "Logfile": e["log"], "RecordNumber": max(nums, default=0) + 1, "EventCode": int(e["code"]),
                "EventType": et, "Type": bf.EVENT_TYPE.get(et, "Error"), "SourceName": e["source"],
                "TimeWritten": e["time"], "TimeGenerated": e["time"], "Message": e["message"],
                "ComputerName": overlay["server"]})  # fmt: skip
        self.registry.update(copy.deepcopy(overlay["registry"]))

    def apply_sharepoint(self, overlay: dict[str, Any], acl: str | None = None) -> None:
        """[infra-S7] S7-Q0 a SharePoint-server overlay (tests/sim/winrm/sharepoint/<version>/<SERVER>.json): merged
        as an Exchange overlay is (services, classes, Application records, registry keys); its `dsn` placeholder
        gets a per-run password carrying LEAK_MARKER; `acl` (an `acl_profiles` name) denies those keys and
        everything under them to every account but domain_admin; a read of a `forbidden_values` entry is answered
        and recorded in `violations`."""
        import secrets

        ov = copy.deepcopy(overlay)
        secret = f"{LEAK_MARKER}-dsn-{secrets.token_urlsafe(12)}"  # per run; never logged
        for key in ov["registry"].values():
            for v in key["values"].values():
                if isinstance(v.get("value"), str):
                    v["value"] = v["value"].replace("{dsn_password}", secret)
        self.apply_exchange(ov)
        self.exchange = None
        self.sharepoint = ov
        self.denied_keys = [k.lower() for k in (ov.get("acl_profiles", {}).get(acl, []) if acl else [])]
        self.forbidden_values = {(k.lower(), v.lower()) for k, v in ov.get("forbidden_values", [])}

    def key_denied(self, sub: str, profile: str) -> bool:
        """[infra-S7] `sub` is a denied key or under one (case-insensitive, as the registry) for this account."""
        low = sub.lower()
        return profile != "domain_admin" and any(low == k or low.startswith(k + "\\") for k in self.denied_keys)

    def record(self, **kw: Any) -> None:
        with self.lock:
            self.seq += 1
            self.log.append({"seq": self.seq, "ts": time.time(), **kw})

    def take_fault(self, kinds: set[str], cls: str | None = None) -> dict[str, Any] | None:
        with self.lock:
            for f in self.faults:
                if f["fault"] in kinds and (cls is None or f.get("class") in (None, cls)) and (
                    f.get("times") is None or f["times"] > 0
                ):
                    if f.get("times") is not None:
                        f["times"] -= 1
                    return dict(f)
        return None

    def profile_of(self, principal: str) -> str | None:
        """`DOMAIN\\user`, `user@REALM` or `user` → the account's profile (Kerberos principals via the map)."""
        user = principal.split("\\")[-1]
        name, _, realm = user.partition("@")
        if realm:
            return self.kerberos.get(name) or self.accounts.get(name.lower())
        return self.accounts.get(name.lower())

    def group_users(self, profile: str) -> list[dict[str, Any]]:
        """Win32_GroupUser for this account: local_admin is a direct member of Administrators; domain_admin is
        a member through EXAMPLE\\Domain Admins (not direct); everyone is in Remote Management Users."""
        def ref(cls: str, domain: str, name: str) -> str:
            return f'\\\\{COMPUTER}\\root\\cimv2:{cls}.Domain="{domain}",Name="{name}"'

        account = PROFILES.get(profile, "")
        rows = [("Administrators", ref("Win32_Group", DOMAIN, "Domain Admins")),
                ("Administrators", ref("Win32_UserAccount", COMPUTER, "Administrator"))]  # fmt: skip
        if profile != "no_rmu":
            rows.append(("Remote Management Users", ref("Win32_UserAccount", DOMAIN, account)))
        if profile == "local_admin":
            rows.append(("Administrators", ref("Win32_UserAccount", DOMAIN, account)))
        rows.append(("Performance Monitor Users", ref("Win32_UserAccount", DOMAIN, account)))
        return [{"GroupComponent": ref("Win32_Group", COMPUTER, g), "PartComponent": p} for g, p in rows]


# ------------------------------------------------------------------------------------------------ SOAP
def _text(v: Any) -> str:
    s = "true" if v is True else "false" if v is False else str(v)
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _prop_xml(prefix: str, name: str, v: Any) -> str:
    if v is None:
        return f'<{prefix}:{name} xsi:nil="true"/>'
    if isinstance(v, list):
        return "".join(_prop_xml(prefix, name, x) for x in v)
    if name in bf.DATETIME_PROPERTIES and isinstance(v, str):
        return f"<{prefix}:{name}><cim:Datetime>{_text(v)}</cim:Datetime></{prefix}:{name}>"
    return f"<{prefix}:{name}>{_text(v)}</{prefix}:{name}>"


def _item_xml(ns: str, cls: str, row: dict[str, Any], fragment: bool) -> str:
    props = "".join(_prop_xml("p", k, v) for k, v in row.items())
    uri = f"{WMI_BASE}{ns}/{cls}"
    if fragment:
        return f'<w:XmlFragment xmlns:p="{uri}">{props}</w:XmlFragment>'
    return f'<p:{cls} xmlns:p="{uri}">{props}</p:{cls}>'


def envelope(action: str, body: str, relates: str | None = None) -> str:
    rel = f"<a:RelatesTo>{_text(relates)}</a:RelatesTo>" if relates else ""
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        f'<s:Envelope xmlns:s="{NS_SOAP}" xmlns:a="{NS_ADDR}" xmlns:w="{NS_WSMAN}" xmlns:n="{NS_ENUM}" '
        f'xmlns:cim="{NS_CIM}" xmlns:xsi="{NS_XSI}" xml:lang="en-US">'
        f"<s:Header><a:Action>{_text(action)}</a:Action><a:MessageID>uuid:{uuid.uuid4()}</a:MessageID>"
        f"<a:To>{NS_ADDR}/role/anonymous</a:To>{rel}</s:Header><s:Body>{body}</s:Body></s:Envelope>"
    )


def fault(subcode: str, reason: str, code: int = WSMAN_PROVIDER, wmi: int | None = None,
          sender: bool = True, ns: str = "w") -> str:  # fmt: skip
    inner = (f'<f:ProviderFault provider="WMI Provider"><f:WSManFault Code="{wmi}" Machine="{COMPUTER}">'
             f"<f:Message>WMI error 0x{wmi:08X}</f:Message></f:WSManFault></f:ProviderFault>") if wmi else ""  # fmt: skip
    detail = (f'<s:Detail><f:WSManFault xmlns:f="{NS_FAULT}" Code="{code}" Machine="{COMPUTER}">'
              f"<f:Message>{inner}{_text(reason)}</f:Message></f:WSManFault></s:Detail>")  # fmt: skip
    body = (f"<s:Fault><s:Code><s:Value>s:{'Sender' if sender else 'Receiver'}</s:Value><s:Subcode>"
            f"<s:Value>{ns}:{subcode}</s:Value></s:Subcode></s:Code><s:Reason>"
            f'<s:Text xml:lang="en-US">{_text(reason)}</s:Text></s:Reason>{detail}</s:Fault>')  # fmt: skip
    return envelope(f"{NS_ADDR}/fault", body)


class Fault(Exception):
    def __init__(self, xml: str, name: str, status: int = 500) -> None:
        super().__init__(name)
        self.xml = xml
        self.name = name
        self.status = status


WSMAN_WMI_SVC_ACCESS_DENIED = 2150859012  # 0x80338104
SVC_DENIED_TEXT = ("The WS-Management service cannot process the request. The WMI service returned an "
                   "'access denied' error. ")  # fmt: skip


def scm_denied_fault() -> Fault:
    """Windows' answer to a non-admin enumerating Win32_Service over WinRM (the SCM refuses): WS-Man's own
    code in MSFT_WmiError, the sentence in the Reason and again in the Message."""
    wmi_err = ('<p:MSFT_WmiError xmlns:p="http://schemas.microsoft.com/wbem/wsman/1/wmi/root/cimv2/MSFT_WmiError">'
               f"<p:CIMStatusCode>2</p:CIMStatusCode><p:Message>{_text(SVC_DENIED_TEXT)}</p:Message>"
               "<p:MessageID>HRESULT 0x80338104</p:MessageID>"
               f"<p:error_Code>{WSMAN_WMI_SVC_ACCESS_DENIED}</p:error_Code></p:MSFT_WmiError>")  # fmt: skip
    body = ("<s:Fault><s:Code><s:Value>s:Receiver</s:Value><s:Subcode><s:Value>w:InternalError</s:Value>"
            f'</s:Subcode></s:Code><s:Reason><s:Text xml:lang="en-US">{_text(SVC_DENIED_TEXT)}</s:Text></s:Reason>'
            f"<s:Detail>{wmi_err}</s:Detail></s:Fault>")  # fmt: skip
    return Fault(envelope(f"{NS_ADDR}/fault", body), "wmi:0x80338104")


def wmi_fault(code: int, text: str) -> Fault:
    return Fault(fault("InternalError", text, wmi=code, sender=False), f"wmi:0x{code:08X}")


# ------------------------------------------------------------------------------------------------ operations
def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _ns_of(ruri: str) -> tuple[str, str]:
    """`…/wmi/root/cimv2/*` → ("root/cimv2", "*")."""
    if not ruri.startswith(WMI_BASE):
        raise Fault(fault("InvalidSelectors", "unknown resource URI"), "resource_uri", 500)
    path = ruri[len(WMI_BASE):]
    ns, _, cls = path.rpartition("/")
    return ns, cls


class DtdRefused(Exception):
    """A request carrying a document type declaration, an entity declaration or an entity reference."""


def _refuse_dtd(*_a: Any) -> None:
    raise DtdRefused


def _default(data: str) -> None:
    if data.lstrip().startswith("&"):
        raise DtdRefused


def parse_request(raw: bytes) -> ET.Element:
    """A request body → an ElementTree, parsed by a bare expat parser that refuses any DOCTYPE, entity
    declaration, external entity or entity reference **before** it is processed: the handlers raise at the start
    of the DOCTYPE, so an internal subset (a "billion laughs" body) is never read, let alone expanded. The tree
    is built by our own handlers (`{uri}local` names, as ElementTree's), so ElementTree's own parser — which
    would accept a DTD — is never used. Raises `DtdRefused` or `ValueError` (not well-formed)."""
    p = xml.parsers.expat.ParserCreate(namespace_separator=" ")
    p.SetParamEntityParsing(xml.parsers.expat.XML_PARAM_ENTITY_PARSING_NEVER)
    p.StartDoctypeDeclHandler = _refuse_dtd
    p.EntityDeclHandler = _refuse_dtd
    p.UnparsedEntityDeclHandler = _refuse_dtd
    p.ExternalEntityRefHandler = _refuse_dtd
    p.SkippedEntityHandler = _refuse_dtd
    p.DefaultHandler = _default  # what no handler below takes: prolog whitespace, or an entity reference
    tb = ET.TreeBuilder()

    def name(n: str) -> str:
        uri, _, local = n.rpartition(" ")
        return f"{{{uri}}}{local}" if uri else local

    p.StartElementHandler = lambda tag, attrs: tb.start(name(tag), {name(k): v for k, v in attrs.items()})
    p.EndElementHandler = lambda tag: tb.end(name(tag))
    p.CharacterDataHandler = tb.data
    p.XmlDeclHandler = lambda *_a: None
    p.CommentHandler = lambda _c: None
    p.ProcessingInstructionHandler = lambda *_a: None
    try:
        p.Parse(raw, True)
    except xml.parsers.expat.ExpatError as exc:
        raise ValueError(str(exc)) from None
    return tb.close()


def handle_soap(st: State, raw: bytes, profile: str, entry: dict[str, Any]) -> tuple[int, str]:
    try:
        root = parse_request(raw)
    except DtdRefused:
        entry["op"] = "refused"
        raise Fault(fault("InvalidMessageInformationHeader", "DOCTYPE / ENTITY refused", ns="a"), "doctype_request")
    except ValueError:
        raise Fault(fault("SchemaValidationError", "the request is not well-formed XML"), "bad_xml") from None
    header = root.find(f"{{{NS_SOAP}}}Header")
    body = root.find(f"{{{NS_SOAP}}}Body")
    if body is None:
        raise Fault(fault("SchemaValidationError", "no SOAP body"), "bad_xml")

    def h(tag: str, ns: str = NS_ADDR) -> str:
        el = header.find(f"{{{ns}}}{tag}") if header is not None else None
        return (el.text or "").strip() if el is not None else ""

    action = h("Action")
    ruri = h("ResourceURI", NS_WSMAN)
    mid = h("MessageID")
    try:
        max_env = int(h("MaxEnvelopeSize", NS_WSMAN) or 512_000)
    except ValueError:
        max_env = 512_000
    entry.update(action=action or None, resource_uri=ruri or None)
    if not action and body.find(f"{{{NS_IDENTITY}}}Identify") is not None:
        entry["op"] = "identify"
        if profile == "no_rmu":
            raise Fault(fault("AccessDenied", "Access is denied."), "AccessDenied")
        ver = bf.VERSIONS[st.version][1] if st.version in bf.VERSIONS else st.about_version
        resp = (f'<s:Envelope xmlns:s="{NS_SOAP}" xmlns:wsmid="{NS_IDENTITY}"><s:Header/><s:Body>'
                "<wsmid:IdentifyResponse><wsmid:ProtocolVersion>http://schemas.dmtf.org/wbem/wsman/1/wsman.xsd"
                "</wsmid:ProtocolVersion><wsmid:ProductVendor>Microsoft Corporation</wsmid:ProductVendor>"
                f"<wsmid:ProductVersion>OS: {ver} SP: 0.0 Stack: 3.0</wsmid:ProductVersion>"
                "</wsmid:IdentifyResponse></s:Body></s:Envelope>")  # fmt: skip
        return 200, resp
    if profile == "no_rmu":
        entry["op"] = {f"{NS_ENUM}/Enumerate": "enumerate", f"{NS_ENUM}/Pull": "pull"}.get(action, "other")
        raise Fault(fault("AccessDenied", "Access is denied."), "AccessDenied")
    if action == f"{NS_ENUM}/Enumerate":
        entry["op"] = "enumerate"
        return 200, _enumerate(st, body, ruri, mid, profile, entry, max_env)
    if action == f"{NS_ENUM}/Pull":
        entry["op"] = "pull"
        return 200, _pull(st, body, mid, entry, max_env)
    if action == f"{NS_ENUM}/Release":
        entry["op"] = "release"
        ctx = body.find(f"{{{NS_ENUM}}}Release/{{{NS_ENUM}}}EnumerationContext")
        with st.lock:
            st.contexts.pop((ctx.text or "").strip() if ctx is not None else "", None)
        return 200, envelope(f"{NS_ENUM}/ReleaseResponse", "", mid)
    if ruri and action.startswith(ruri + "/") and _ns_of(ruri) == ("root/default", "StdRegProv"):
        method = action[len(ruri) + 1:]
        if method in REG_METHODS:
            entry.update(op="invoke", wmi_method=method)
            return 200, _invoke(st, body, ruri, method, profile, mid, max_env, entry)
    # Create / Put / Delete / Subscribe / the shell and command URIs / anything else: never served
    entry["op"] = "refused"
    raise Fault(fault("ActionNotSupported", f"The action is not supported by this simulator: {action}", ns="a"),
                "ActionNotSupported")  # fmt: skip


def _check_size(xml: str, max_env: int) -> str:
    if len(xml.encode("utf-8")) > max_env:
        raise Fault(fault("EncodingLimit", "The response that the WS-Management service computed exceeds the "
                          "maximum envelope size that is allowed."), "EncodingLimit")  # fmt: skip
    return xml


def _items_page(st: State, cid: str, n: int) -> tuple[list[str], bool]:
    with st.lock:
        c = st.contexts.get(cid)
        if c is None:
            raise Fault(fault("InvalidEnumerationContext", "The enumeration context is not valid.", ns="n"),
                        "InvalidEnumerationContext")  # fmt: skip
        page, c["items"] = c["items"][:n], c["items"][n:]
        done = not c["items"]
        if done:
            st.contexts.pop(cid, None)
    return page, done


def _enumerate(st: State, body: ET.Element, ruri: str, mid: str, profile: str, entry: dict[str, Any],
               max_env: int) -> str:  # fmt: skip
    ns, _ = _ns_of(ruri)
    en = body.find(f"{{{NS_ENUM}}}Enumerate")
    if en is None:
        raise Fault(fault("SchemaValidationError", "no Enumerate element"), "bad_xml")
    flt = en.find(f"{{{NS_WSMAN}}}Filter")
    if flt is None or flt.get("Dialect") != WQL_DIALECT:
        raise Fault(fault("FilterDialectRequestedUnavailable", "only the WQL dialect", ns="n"), "dialect")
    wql = (flt.text or "").strip()
    entry["wql"] = wql
    try:
        max_el = int((en.findtext(f"{{{NS_WSMAN}}}MaxElements") or "100").strip())
    except ValueError:
        max_el = 100
    optimize = en.find(f"{{{NS_WSMAN}}}OptimizeEnumeration") is not None
    if profile == "no_wmi_acl":
        raise wmi_fault(WMI_ACCESS_DENIED, "Access denied")
    slow = st.take_fault({"slow"})
    if slow is not None:
        time.sleep(float(slow.get("seconds", 5)))
    try:
        q = wqlsim.parse(wql)
    except wqlsim.WqlSyntax as exc:
        raise wmi_fault(WMI_INVALID_QUERY, f"Invalid query: {exc}") from None
    entry["class"] = q.cls
    table = st.classes.get(ns, {})
    if st.take_fault({"invalid_class"}, q.cls) is not None or (q.cls not in table and q.cls != "Win32_GroupUser"):
        raise wmi_fault(WMI_INVALID_CLASS, "Invalid class")
    if q.cls == "Win32_Service" and profile == "no_scm":
        raise scm_denied_fault()
    if q.cls == "Win32_GroupUser":
        known, rows = ["GroupComponent", "PartComponent"], st.group_users(profile)
    else:
        known, rows = table[q.cls]["properties"], table[q.cls]["instances"]
    if q.cls == "Win32_Service" and profile == "no_svc_config":
        rows = [{**r, "StartMode": None} if str(r.get("Name", "")).startswith("qa-") else r for r in rows]
    if any(p.lower() not in {k.lower() for k in known} for p in wqlsim.properties_of(q)):
        raise wmi_fault(WMI_INVALID_QUERY, "Invalid query: unknown property")
    with st.lock:
        rows = copy.deepcopy(rows)
    hits = [r for r in rows if wqlsim.matches(r, q.where)]
    if q.properties is not None:
        want = [next(k for k in known if k.lower() == p.lower()) for p in q.properties]
        hits = [{k: r.get(k) for k in want} for r in hits]
    items = [_item_xml(ns, q.cls, r, q.properties is not None) for r in hits]
    entry["rows"] = len(items)
    cid = f"uuid:{uuid.uuid4()}"
    with st.lock:
        st.contexts[cid] = {"items": items, "ns": ns}
    page, done = _items_page(st, cid, max_el if optimize else 0) if optimize else ([], not items)
    return _check_size(_page_xml(st, f"{NS_ENUM}/EnumerateResponse", "n:EnumerateResponse", cid, page, done,
                                 mid, optimize), max_env)  # fmt: skip


def _page_xml(st: State, action: str, tag: str, cid: str, page: list[str], done: bool, mid: str,
              items_wrapper: bool = True) -> str:  # fmt: skip
    pad = ""
    f = st.take_fault({"oversized"})
    if f:
        pad = f"<w:Padding>{'x' * int(f.get('bytes', 5_000_000))}</w:Padding>"
    ctx = "" if done else f"<n:EnumerationContext>{cid}</n:EnumerationContext>"
    items = f"<w:Items>{''.join(page)}</w:Items>" if items_wrapper else ""
    eos = "<w:EndOfSequence/>" if done else ""
    xml = envelope(action, f"<{tag}>{ctx}{items}{eos}{pad}</{tag}>", mid)
    if st.take_fault({"doctype"}):
        xml = xml.replace("<s:Envelope", '<!DOCTYPE s:Envelope [<!ENTITY qa "x">]><s:Envelope', 1)
    if st.take_fault({"envelope_too_large"}):
        raise Fault(fault("EncodingLimit", "The response exceeds the maximum envelope size."), "EncodingLimit")
    return xml


def _pull(st: State, body: ET.Element, mid: str, entry: dict[str, Any], max_env: int) -> str:
    p = body.find(f"{{{NS_ENUM}}}Pull")
    cid = (p.findtext(f"{{{NS_ENUM}}}EnumerationContext") or "").strip() if p is not None else ""
    try:
        n = int((p.findtext(f"{{{NS_ENUM}}}MaxElements") or "100").strip()) if p is not None else 100
    except ValueError:
        n = 100
    page, done = _items_page(st, cid, n)
    entry["rows"] = len(page)
    return _check_size(_page_xml(st, f"{NS_ENUM}/PullResponse", "n:PullResponse", cid, page, done, mid), max_env)


def _invoke(st: State, body: ET.Element, ruri: str, method: str, profile: str, mid: str, max_env: int,
            entry: dict[str, Any] | None = None) -> str:  # fmt: skip
    inp = next((c for c in body if _local(c.tag) == f"{method}_INPUT"), None)
    if inp is None:
        raise Fault(fault("SchemaValidationError", f"no {method}_INPUT"), "bad_xml")
    args = {_local(c.tag): (c.text or "").strip() for c in inp}
    if profile == "no_wmi_acl":
        raise wmi_fault(WMI_ACCESS_DENIED, "Access denied")
    try:
        hive = int(args.get("hDefKey", "0"))
    except ValueError:
        hive = 0
    sub = args.get("sSubKeyName", "")
    key = st.registry.get(sub) if hive == HKLM else None
    out: list[tuple[str, Any]] = []
    if entry is not None:  # [infra-S7] the registry-read log: which key / value was asked for
        entry.update(reg_key=sub, reg_value=args.get("sValueName"))
    vname = args.get("sValueName", "")
    if hive == HKLM and (sub.lower(), vname.lower()) in st.forbidden_values and method.startswith("Get"):
        with st.lock:  # [infra-S7] NL-3: e.g. the SharePoint `dsn` (answered as Windows would, and recorded)
            st.violations.append({"ts": time.time(), "kind": "forbidden_value_read", "key": sub, "value": vname,
                                  "method": method, "profile": profile})  # fmt: skip
        if entry is not None:
            entry["violation"] = "forbidden_value_read"
    if hive == HKLM and st.key_denied(sub, profile):  # [infra-S7] --sharepoint-acl
        out = [("bGranted", False)] if method == "CheckAccess" else []
        out.append(("ReturnValue", ERROR_ACCESS_DENIED))
    elif method == "CheckAccess":
        try:
            req = int(args.get("uRequired", "0"))
        except ValueError:
            req = 0
        granted = profile == "domain_admin" or not (req & (KEY_SET_VALUE | KEY_CREATE_SUB_KEY))
        out = [("bGranted", granted), ("ReturnValue", 0 if key is not None else 2)]
    elif key is None:
        out = [("ReturnValue", 2)]  # ERROR_FILE_NOT_FOUND
    elif method == "EnumKey":
        out = [("sNames", key["subkeys"] or None), ("ReturnValue", 0)]
    else:
        typ = {"GetDWORDValue": ("dword", "uValue"), "GetStringValue": ("string", "sValue"),
               "GetMultiStringValue": ("multi_string", "sValue")}[method]  # fmt: skip
        val = key["values"].get(args.get("sValueName", ""))
        if val is None or val["type"] != typ[0]:
            out = [("ReturnValue", 1 if val is not None else 2)]
        else:
            out = [(typ[1], val["value"]), ("ReturnValue", 0)]
    props = "".join(_prop_xml("p", k, v) for k, v in out)
    xml = envelope(f"{ruri}/{method}Response", f'<p:{method}_OUTPUT xmlns:p="{ruri}">{props}</p:{method}_OUTPUT>', mid)
    return _check_size(xml, max_env)


# ------------------------------------------------------------------------------------------------ Kerberos (raw gssapi)
KRB5_OID = bytes.fromhex("06092a864886f712010202")  # 1.2.840.113554.1.2.2 as it appears in a token


class WrapResult:
    def __init__(self, header: bytes, data: bytes) -> None:
        self.header, self.data = header, data


class GssKerberos:
    """The Kerberos acceptor on raw gssapi (no pyspnego: its gssapi proxy needs the `krb5` package; lead ruling
    S3: the product's Kerberos path is raw gssapi too). The keytab is KRB5_KTNAME (`--kdc-dir`). WinRM message
    encryption with gss_wrap_iov / gss_unwrap_iov (HEADER, DATA, PADDING), as MS-WSMV over Kerberos."""

    def __init__(self) -> None:
        import gssapi

        self.ctx = gssapi.SecurityContext(creds=gssapi.Credentials(usage="accept"), usage="accept")

    @property
    def complete(self) -> bool:
        return bool(self.ctx.complete)

    @property
    def client_principal(self) -> str:
        return str(self.ctx.initiator_name)

    def step(self, token: bytes) -> bytes:
        return self.ctx.step(token) or b""

    def wrap_winrm(self, data: bytes) -> WrapResult:
        from gssapi.raw import IOV, IOVBufferType, wrap_iov

        iov = IOV(IOVBufferType.header, data, IOVBufferType.padding, std_layout=False)
        wrap_iov(self.ctx, iov, confidential=True)
        return WrapResult(iov[0].value or b"", (iov[1].value or b"") + (iov[2].value or b""))

    def unwrap_winrm(self, header: bytes, data: bytes) -> bytes:
        from gssapi.raw import IOV, IOVBufferType, unwrap_iov

        iov = IOV((IOVBufferType.header, False, header), data, IOVBufferType.data, std_layout=False)
        unwrap_iov(self.ctx, iov)
        return iov[1].value or b""


# ------------------------------------------------------------------------------------------------ encryption
def unwrap_body(ctx: Any, raw: bytes) -> bytes:
    """MS-WSMV encrypted request body → the SOAP text (pyspnego's WinRM unwrap)."""
    parts = raw.split(b"--" + BOUNDARY)
    payload = None
    length = None
    for part in parts:
        m = re.search(rb"Length=(\d+)", part)
        if m:
            length = int(m.group(1))
        if b"application/octet-stream" in part:
            payload = part.split(b"application/octet-stream\r\n", 1)[1]
    if payload is None or length is None:
        raise ValueError("not an MS-WSMV encrypted body")
    hlen = struct.unpack("<I", payload[:4])[0]
    header, data = payload[4:4 + hlen], payload[4 + hlen:]
    plain = ctx.unwrap_winrm(header, data)
    return plain[:length]


def wrap_body(ctx: Any, plain: bytes) -> bytes:
    res = ctx.wrap_winrm(plain)
    return (b"--" + BOUNDARY + b"\r\n\tContent-Type: " + ENC_PROTOCOL.encode() + b"\r\n"
            b"\tOriginalContent: type=application/soap+xml;charset=UTF-8;Length=" + str(len(plain)).encode() +
            b"\r\n--" + BOUNDARY + b"\r\n\tContent-Type: application/octet-stream\r\n" +
            struct.pack("<I", len(res.header)) + res.header + res.data + b"--" + BOUNDARY + b"--\r\n")  # fmt: skip


# ------------------------------------------------------------------------------------------------ HTTP
class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "Microsoft-HTTPAPI/2.0"
    timeout = 60
    st: State
    kdc: bool = False

    def setup(self) -> None:
        super().setup()
        self.listener = getattr(self.server, "listener", "https")
        self.sp: Any = None  # the connection's SPNEGO / NTLM context
        self.sp_scheme = ""
        self.user: str | None = None  # authenticated connection (Negotiate / NTLM)
        self.profile: str | None = None
        self.auth_kind = "none"

    def log_message(self, fmt: str, *args: object) -> None:  # quiet; the request log is the record
        pass

    def _send(self, code: int, body: bytes, headers: dict[str, str] | None = None,
              ctype: str = "application/soap+xml;charset=UTF-8") -> None:  # fmt: skip
        self.send_response(code)
        if body:
            self.send_header("Content-Type", _crlf_free(ctype))
        self.send_header("Content-Length", str(len(body)))
        for k, v in (headers or {}).items():
            self.send_header(_crlf_free(k), _crlf_free(v))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _body(self) -> bytes:
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(n) if n else b""

    def do_GET(self) -> None:
        u = urlsplit(self.path)
        if u.path.startswith("/__sim/") and self.listener == "https":
            self._control(u.path, b"")
            return
        self.st.record(listener=self.listener, method="GET", path=u.path, op="refused", status=405)
        self._send(405, b"", {"Allow": "POST"})

    def do_PUT(self) -> None:
        self._non_post()

    def do_DELETE(self) -> None:
        self._non_post()

    def _non_post(self) -> None:
        u = urlsplit(self.path)
        raw = self._body()
        if u.path.startswith("/__sim/") and self.listener == "https":
            self._control(u.path, raw)
            return
        self.st.record(listener=self.listener, method=self.command, path=u.path, op="refused", status=405)
        self._send(405, b"", {"Allow": "POST"})

    # ---- auth
    def _authenticate(self, entry: dict[str, Any]) -> tuple[bool, dict[str, str]]:
        """(authenticated, extra response headers). Sends the 401 itself when not."""
        h = self.headers.get("Authorization") or ""
        scheme, _, token = h.partition(" ")
        out_headers: dict[str, str] = {}
        if h.strip() == CERT_AUTH:
            entry["auth"] = "certificate"
            cert = self.connection.getpeercert() if self.listener == "https" else None
            cn = next((v for rdn in (cert or {}).get("subject", ()) for k, v in rdn if k == "commonName"), "")
            if cn.startswith(CERT_PREFIX) and cn[len(CERT_PREFIX):] in PROFILES:
                self.profile, self.user, self.auth_kind = cn[len(CERT_PREFIX):], cn, "certificate"
                return True, out_headers
            return self._deny(entry, "no or unknown client certificate"), out_headers
        if scheme.lower() == "basic":
            entry["auth"] = "basic"
            if self.listener != "https":
                return self._deny(entry, "basic over http"), out_headers
            try:
                user, _, pw = base64.b64decode(token, validate=True).decode().partition(":")
            except (ValueError, UnicodeDecodeError):
                return self._deny(entry, "bad basic header"), out_headers
            profile = self.st.profile_of(user)
            if profile is None or not hmac.compare_digest(pw.encode(), self.st.password.encode()):
                return self._deny(entry, "basic: wrong user or password", user=user), out_headers
            self.user, self.profile, self.auth_kind = user, profile, "basic"
            return True, out_headers
        if scheme.lower() in ("negotiate", "ntlm", "kerberos"):
            import spnego

            entry["auth"] = "kerberos" if scheme.lower() == "kerberos" else scheme.lower()
            try:
                in_token = base64.b64decode(token, validate=True)
            except ValueError:
                return self._deny(entry, "bad token"), out_headers
            if self.sp is None or self.sp.complete or self.sp_scheme != scheme.lower():
                kerberos = scheme.lower() == "kerberos" or (scheme.lower() == "negotiate" and KRB5_OID in in_token)
                if kerberos:
                    if not self.kdc:
                        return self._deny(entry, "kerberos: the simulator runs without --kdc-dir"), out_headers
                    self.sp = GssKerberos()
                else:
                    protocol = "ntlm" if scheme.lower() == "ntlm" else "negotiate"
                    self.sp = spnego.server(hostname=SERVER_NAME, service="HTTP", protocol=protocol)
                self.sp_scheme = scheme.lower()
                self.user = None
            try:
                out = self.sp.step(in_token)
            except Exception as exc:  # noqa: BLE001 - any acceptor failure is a 401
                self.sp = None
                return self._deny(entry, f"{scheme} failed: {type(exc).__name__}"), out_headers
            if out:
                out_headers["WWW-Authenticate"] = f"{scheme} {base64.b64encode(out).decode()}"
            if not self.sp.complete:
                entry.update(op="auth", status=401)
                self.st.record(**entry)
                self._send(401, b"", out_headers)
                return False, out_headers
            principal = str(self.sp.client_principal or "")
            profile = self.st.profile_of(principal)
            if profile is None:
                return self._deny(entry, f"unknown principal {principal}"), out_headers
            self.user, self.profile = principal, profile
            self.auth_kind = "kerberos" if "@" in principal else "ntlm"
            entry["auth"] = self.auth_kind
            return True, out_headers
        if not h and self.user is not None and self.auth_kind in ("kerberos", "ntlm"):
            entry["auth"] = self.auth_kind  # the connection is authenticated (HTTP.sys)
            return True, out_headers
        return self._deny(entry, "no credentials"), out_headers

    def _deny(self, entry: dict[str, Any], why: str, user: str | None = None) -> bool:
        entry.update(op="auth", status=401, reason=why, user=user)
        self.st.record(**entry)
        self.send_response(401)
        self.send_header("Content-Length", "0")
        for s in ("Negotiate", "Kerberos", "NTLM"):
            self.send_header("WWW-Authenticate", s)
        if self.listener == "https":
            self.send_header("WWW-Authenticate", 'Basic realm="WSMAN"')
        self.end_headers()
        return False

    # ---- WS-Man
    def do_POST(self) -> None:
        u = urlsplit(self.path)
        raw = self._body()
        if u.path.startswith("/__sim/") and self.listener == "https":
            self._control(u.path, raw)
            return
        entry: dict[str, Any] = {"listener": self.listener, "method": "POST", "path": u.path, "auth": "none",
                                 "encrypted": False, "op": None}  # fmt: skip
        if u.path.rstrip("/").lower() != "/wsman":
            entry.update(op="refused", status=404)
            self.st.record(**entry)
            self._send(404, b"")
            return
        ok, extra = self._authenticate(entry)
        if not ok:
            return
        entry.update(user=self.user, profile=self.profile)
        ctype = self.headers.get("Content-Type", "")
        encrypted = ctype.lower().startswith("multipart/encrypted")
        entry["encrypted"] = encrypted
        if not raw:  # the empty request that finishes an encrypted session's authentication
            entry.update(op="auth", status=200)
            self.st.record(**entry)
            self._send(200, b"", extra)
            return
        if encrypted:
            try:
                raw = unwrap_body(self.sp, raw)
            except Exception:  # noqa: BLE001
                entry.update(op="refused", status=400, reason="encrypted body not readable")
                self.st.record(**entry)
                self._send(400, b"", extra)
                return
        elif self.listener == "http":
            entry.update(op="refused", status=401, reason="unencrypted body over http")
            self.st.record(**entry)
            self._send(401, b"", extra)
            return
        try:
            status, xml = handle_soap(self.st, raw, self.profile or "", entry)
            entry["fault"] = None
        except Fault as f:
            status, xml = f.status, f.xml
            entry["fault"] = f.name
        entry["status"] = status
        self.st.record(**entry)
        body = xml.encode("utf-8")
        if encrypted:
            self._send(status, wrap_body(self.sp, body), extra,
                       ctype=f'multipart/encrypted;protocol="{ENC_PROTOCOL}";boundary="{BOUNDARY.decode()}"')  # fmt: skip
        else:
            self._send(status, body, extra)

    # ---- control
    def _control(self, path: str, raw: bytes) -> None:
        st = self.st
        cmd = path[len("/__sim/"):].rstrip("/")
        try:
            body = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            self._send(400, b'{"error": "body is not JSON"}', ctype="application/json")
            return

        def ok(doc: Any) -> None:
            self._send(200, json.dumps(doc).encode(), ctype="application/json")

        if cmd == "health":
            ok({"ok": True, "version": st.version})
        elif cmd == "log" and self.command == "GET":
            with st.lock:
                ok({"items": list(st.log)})
        elif cmd == "log" and self.command == "DELETE":
            with st.lock:
                st.log.clear()
            ok({"ok": True})
        elif cmd == "faults" and self.command == "PUT":
            faults = body.get("faults", [])
            bad = [f for f in faults if f.get("fault") not in FAULTS]
            if bad:
                self._send(400, json.dumps({"error": f"unknown fault(s): {bad}", "known": sorted(FAULTS)}).encode(),
                           ctype="application/json")  # fmt: skip
                return
            with st.lock:
                st.faults = [dict(f) for f in faults]
            ok({"faults": st.faults})
        elif cmd == "faults" and self.command == "DELETE":
            with st.lock:
                st.faults = []
            ok({"ok": True})
        elif cmd == "instances" and self.command == "POST":
            ok(self._instances(body))
        elif cmd == "eventlog" and self.command == "POST":
            ok(self._eventlog(body))
        elif cmd == "violations" and self.command == "GET":  # [infra-S7]
            with st.lock:
                ok({"items": list(st.violations)})
        elif cmd == "violations" and self.command == "DELETE":
            with st.lock:
                st.violations.clear()
            ok({"ok": True})
        elif cmd == "registry" and self.command == "POST":
            with st.lock:
                st.registry[body["key"]] = body["value"]
            ok({"ok": True})
        else:
            self._send(404, json.dumps({"error": f"unknown control call {self.command} {path}"}).encode(),
                       ctype="application/json")  # fmt: skip

    def _instances(self, b: dict[str, Any]) -> dict[str, Any]:
        """{"class", "match": {prop: value}, "set": {prop: value}} | {"class", "match", "delete": true} |
        {"class", "add": {…}} (namespace root/cimv2 unless "namespace")."""
        st = self.st
        with st.lock:
            table = st.classes[b.get("namespace", "root/cimv2")][b["class"]]
            if "add" in b:
                table["instances"].append({p: b["add"].get(p) for p in table["properties"]})
                return {"added": 1}
            hits = [r for r in table["instances"] if all(r.get(k) == v for k, v in b.get("match", {}).items())]
            for r in hits:
                if b.get("delete"):
                    table["instances"].remove(r)
                else:
                    r.update(b.get("set", {}))
            return {"matched": len(hits)}

    def _eventlog(self, b: dict[str, Any]) -> dict[str, Any]:
        """{"log", "clear": true} empties the log and restarts its numbering at 1; {"log", "add": [{type, code,
        source, message, time?}]} appends records with the next RecordNumber."""
        st = self.st
        with st.lock:
            table = st.classes["root/cimv2"]["Win32_NTLogEvent"]
            rows = table["instances"]
            log = b["log"]
            if b.get("clear"):
                table["instances"] = [r for r in rows if r["Logfile"] != log]
                return {"cleared": log}
            out = []
            for e in b.get("add", []):
                nums = [r["RecordNumber"] for r in table["instances"] if r["Logfile"] == log]
                t = e.get("time") or datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
                et = int(e.get("type", 1))
                rec = {"Logfile": log, "RecordNumber": max(nums, default=0) + 1, "EventCode": int(e.get("code", 1)),
                       "EventType": et, "Type": bf.EVENT_TYPE.get(et, "Error"), "SourceName": e.get("source", "QA"),
                       "TimeWritten": t, "TimeGenerated": t, "Message": e.get("message", "QA event"),
                       "ComputerName": COMPUTER}  # fmt: skip
                table["instances"].append(rec)
                out.append(rec)
            return {"items": out}


class TLSServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    listener = "https"

    def __init__(self, addr: tuple[str, int], ctx: ssl.SSLContext | None) -> None:
        super().__init__(addr, Handler)
        self.ctx = ctx
        if ctx is None:
            self.listener = "http"

    def finish_request(self, request: Any, client_address: Any) -> None:
        if self.ctx is None:
            Handler(request, client_address, self)
            return
        try:
            tls = self.ctx.wrap_socket(request, server_side=True)
        except (ssl.SSLError, OSError):
            return  # e.g. a client that rejects the certificate (pin mismatch): nothing logged
        try:
            Handler(tls, client_address, self)
        finally:
            try:
                tls.close()
            except OSError:
                pass


# ------------------------------------------------------------------------------------------------ main
def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--version", default="2022", choices=list(bf.VERSIONS))
    ap.add_argument("--password-stdin", action="store_true", help="read the accounts' password (one line) from stdin")
    ap.add_argument("--kdc-dir", type=Path, default=None, help="a tests/sim/kdc dir after `setup_kdc.sh winrm`")
    ap.add_argument("--kerberos-user", action="append", default=[], metavar="PRINCIPAL=PROFILE")
    ap.add_argument("--fixtures", type=Path, default=HERE / "fixtures")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--state-dir", type=Path, default=None)
    ap.add_argument("--capture", type=Path, default=None,
                    help="serve a `netmon infra-capture` file of a winrm binding instead of the fixtures")  # fmt: skip
    ap.add_argument("--exchange", default=None, metavar="SERVER",
                    help="[infra-S6] merge the Exchange overlay tests/sim/winrm/exchange/<SERVER>.json")  # fmt: skip
    ap.add_argument("--sharepoint", default=None, metavar="SERVER",
                    help="[infra-S7] merge the SharePoint overlay tests/sim/winrm/sharepoint/<version>/<SERVER>.json")  # fmt: skip
    ap.add_argument("--sharepoint-acl", default=None, metavar="PROFILE",
                    help="[infra-S7] an overlay acl_profiles name, e.g. secure_denied")  # fmt: skip
    a = ap.parse_args()
    sharepoint = None
    if a.sharepoint is not None:
        if a.exchange is not None:
            ap.error("--sharepoint and --exchange are exclusive")
        names = {p.stem.lower(): p for p in (HERE / "sharepoint").glob("*/*.json")}
        if a.sharepoint.lower() not in names:
            ap.error(f"--sharepoint: unknown server (one of {', '.join(sorted(p.stem for p in names.values()))})")
        sharepoint = json.loads(names[a.sharepoint.lower()].read_text(encoding="utf-8"))
        if a.sharepoint_acl is not None and a.sharepoint_acl not in sharepoint.get("acl_profiles", {}):
            ap.error(f"--sharepoint-acl: unknown profile (one of {', '.join(sorted(sharepoint['acl_profiles']))})")
    elif a.sharepoint_acl is not None:
        ap.error("--sharepoint-acl needs --sharepoint")
    exchange = None
    if a.exchange is not None:
        names = {p.stem.lower(): p for p in (HERE / "exchange").glob("*.json")}
        if a.exchange.lower() not in names:
            ap.error(f"--exchange: unknown server (one of {', '.join(sorted(p.stem for p in names.values()))})")
        exchange = json.loads(names[a.exchange.lower()].read_text(encoding="utf-8"))
    capture = None
    if a.capture is not None:
        capture = json.loads(a.capture.read_text(encoding="utf-8"))
        if capture.get("format") != "netmon-capture/1" or capture.get("source") != "winrm":
            ap.error("--capture: not a netmon-capture/1 file of a winrm binding")
        a.version = "capture"
    if not a.password_stdin:
        ap.error("--password-stdin is required (generate a password per run and pipe it in)")
    password = sys.stdin.readline().rstrip("\r\n")
    if len(password) < 12:
        ap.error("the password from stdin must have at least 12 characters")
    kerberos = dict(DEFAULT_KERBEROS)
    for kv in a.kerberos_user:
        name, _, profile = kv.partition("=")
        if profile not in PROFILES:
            ap.error(f"--kerberos-user {kv}: unknown profile")
        kerberos[name] = profile

    created = a.state_dir is None
    state = Path(a.state_dir or tempfile.mkdtemp(prefix="netmon-winrm-"))
    state.mkdir(parents=True, exist_ok=True)
    # an overlay's server answers on its own FQDN too (its certificate carries it, as a real server's does)
    overlay_fqdn = [o["fqdn"] for o in (exchange, sharepoint) if o is not None and o.get("fqdn")]
    certs = make_certs(state / "certs", [a.host, *overlay_fqdn])
    # NTLM acceptor store: the NT hash only (smbpasswd format), 0600, in this run's state dir
    from spnego._ntlm_raw.crypto import ntowfv1

    nt = ntowfv1(password).hex().upper()
    store = state / "ntlm.users"
    fd = os.open(store, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        for user in PROFILES.values():
            for name in (user, f"{DOMAIN}\\{user}"):
                f.write(f"{name}:1000:{'0' * 32}:{nt}:[U]:LCT-00000000\n")
    os.environ["NTLM_USER_FILE"] = str(store)
    if a.kdc_dir is not None:
        os.environ["KRB5_CONFIG"] = str(a.kdc_dir / "krb5.conf")
        os.environ["KRB5_KTNAME"] = f"FILE:{a.kdc_dir / 'winrm.keytab'}"

    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(certs["cert_file"], certs["key_file"])
    ctx.load_verify_locations(certs["ca_file"])
    ctx.verify_mode = ssl.CERT_OPTIONAL  # a client certificate is used only by the certificate auth
    Handler.st = State(a.version, a.fixtures, password, kerberos, capture)
    if exchange is not None:
        Handler.st.apply_exchange(exchange)
    if sharepoint is not None:
        Handler.st.apply_sharepoint(sharepoint, a.sharepoint_acl)
    Handler.kdc = a.kdc_dir is not None
    https = TLSServer((a.host, 0), ctx)
    http = TLSServer((a.host, 0), None)
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    for s in (https, http):
        threading.Thread(target=s.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True).start()
    hp, p = https.server_address[1], http.server_address[1]
    host_url = f"[{a.host}]" if ":" in a.host else a.host
    ready = {
        "https_url": f"https://{host_url}:{hp}/wsman",
        "http_url": f"http://{host_url}:{p}/wsman",
        "host": a.host,
        "https_port": hp,
        "http_port": p,
        "server_name": SERVER_NAME,
        "ca_file": certs["ca_file"],
        "cert_sha256": certs["cert_sha256"],
        "client_certs": certs["clients"],
        "version": a.version,
        "about": dict(capture["about"]) if capture is not None else {
            "Caption": bf.VERSIONS[a.version][0], "Version": bf.VERSIONS[a.version][1],
            "ProductType": bf.VERSIONS[a.version][2]},
        "profiles": PROFILES,
        "exchange": None if exchange is None else {k: exchange[k] for k in ("server", "fqdn", "version", "build")},
        "sharepoint": None if sharepoint is None else {
            **{k: sharepoint[k] for k in ("server", "fqdn", "version", "build", "role", "farm", "farm_id")},
            "acl": a.sharepoint_acl},
        "domain": DOMAIN,
        "kerberos": {"enabled": a.kdc_dir is not None, "spn": f"HTTP/{SERVER_NAME}", "users": kerberos},
        "login": "per_run",
        "control_url": f"https://{host_url}:{hp}/__sim/",
        "state_dir": str(state),
        "pid": os.getpid(),
    }
    print("READY " + json.dumps(ready), flush=True)
    try:
        while not stop.wait(0.2):
            pass
    finally:
        for s in (https, http):
            s.shutdown()
            s.server_close()
        if created:
            shutil.rmtree(state, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
