# ruff: noqa: E501
"""[infra-S3] S3-Q0 — the WS-Man (WinRM) simulator itself (tests/sim/winrm; architecture § IT.8.10).

Done criteria of the plan: fixture start / stop < 2 s; each auth path answers (Basic over HTTPS, NTLM, Negotiate
Kerberos against tests/sim/kdc, client certificate, HTTP message encryption); the request log is readable by tests
(and records every refused action); profiles, faults and version fixtures as documented. The product's WS-Man
client (`netmon.infra.winrm.wsman`, S3-01) is the client where it covers the path (Basic, certificate); NTLM /
Kerberos / encryption use pyspnego directly until S3-02. No database.
"""

from __future__ import annotations

import asyncio
import base64
import http.client
import ipaddress
import json
import os
import re
import ssl
import struct
import subprocess
import sys
import time
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from netmon.infra.winrm import wql, wsman
from tests.conftest_winrm import WINRM_DIR, WinrmKdc, WinrmSim

ENUM = "http://schemas.xmlsoap.org/ws/2004/09/enumeration"
SERVICES_WQL = wql.select("Win32_Service", ["Name", "State", "StartMode"])
HKLM = 0x80000002
SERVICES_KEY = r"SYSTEM\CurrentControlSet\Services"


def run(coro: Any) -> Any:
    return asyncio.run(coro)


async def _client(
    sim: WinrmSim, auth: httpx.Auth | None, cert: tuple[str, str] | None = None
) -> Any:
    ctx = sim.ssl_context()
    if cert:
        ctx.load_cert_chain(*cert)
    h = httpx.AsyncClient(verify=ctx, trust_env=False, follow_redirects=False)
    return h, wsman.WsmanClient(h, sim.https_url, auth, [sim.password])


async def basic(
    sim: WinrmSim, profile: str, fn: Callable[[Any], Any], password: str | None = None
) -> Any:
    h, c = await _client(sim, httpx.BasicAuth(sim.username(profile), password or sim.password))
    try:
        return await fn(c)
    finally:
        await h.aclose()


L = wsman.Limits(max_elements=3)


# ------------------------------------------------------------------ a raw Negotiate / NTLM client (until S3-02)
class SpnegoConn:
    """One keep-alive connection authenticated with pyspnego (connection-based auth, as HTTP.sys), optionally
    with MS-WSMV message encryption."""

    def __init__(self, sim: WinrmSim, scheme: str, ctx: Any, https: bool) -> None:
        url = sim.https_url if https else sim.http_url
        host, port = re.match(r"https?://([^:/]+):(\d+)", url).groups()  # type: ignore[union-attr]
        self.conn = (
            http.client.HTTPSConnection(host, int(port), context=sim.ssl_context(), timeout=20)
            if https
            else http.client.HTTPConnection(host, int(port), timeout=20)
        )
        self.scheme, self.ctx = scheme, ctx

    def authenticate(self) -> int:
        tok = self.ctx.step()
        while True:
            self.conn.request("POST", "/wsman", body=b"", headers={
                "Authorization": f"{self.scheme} {base64.b64encode(tok).decode()}", "Content-Length": "0"})  # fmt: skip
            r = self.conn.getresponse()
            r.read()
            hdr = r.getheader("WWW-Authenticate") or ""
            if r.status != 401 or not hdr.startswith(self.scheme + " "):
                return r.status  # done, or refused (a 401 without a token to continue)
            tok = self.ctx.step(base64.b64decode(hdr.split(" ", 1)[1]))
            if not tok:
                return r.status

    def post(self, xml: str, encrypt: bool) -> tuple[int, bytes]:
        body = xml.encode()
        headers = {"Content-Type": "application/soap+xml;charset=UTF-8"}
        if encrypt:
            w = self.ctx.wrap_winrm(body)
            body = (b"--Encrypted Boundary\r\n\tContent-Type: application/HTTP-SPNEGO-session-encrypted\r\n"
                    b"\tOriginalContent: type=application/soap+xml;charset=UTF-8;Length=" + str(len(xml.encode())).encode()
                    + b"\r\n--Encrypted Boundary\r\n\tContent-Type: application/octet-stream\r\n"
                    + struct.pack("<I", len(w.header)) + w.header + w.data + b"--Encrypted Boundary--\r\n")  # fmt: skip
            headers["Content-Type"] = (
                'multipart/encrypted;protocol="application/HTTP-SPNEGO-session-encrypted";boundary="Encrypted Boundary"'
            )
        self.conn.request("POST", "/wsman", body=body, headers=headers)
        r = self.conn.getresponse()
        data = r.read()
        if encrypt and data and r.getheader("Content-Type", "").startswith("multipart/encrypted"):
            payload = data.split(b"application/octet-stream\r\n", 1)[1].split(
                b"--Encrypted Boundary--", 1
            )[0]
            n = struct.unpack("<I", payload[:4])[0]
            length = int(re.search(rb"Length=(\d+)", data).group(1))  # type: ignore[union-attr]
            data = self.ctx.unwrap_winrm(payload[4 : 4 + n], payload[4 + n :])[:length]
        return r.status, data


def _ntlm(
    sim: WinrmSim, profile: str = "nonadmin", password: str | None = None, protocol: str = "ntlm"
) -> Any:
    """`protocol` "negotiate" (SPNEGO; NTLM inside without a Kerberos ticket) or "ntlm" (raw NTLM)."""
    import spnego

    return spnego.client(sim.username(profile, domain=True), password or sim.password,
                         hostname="winrm.example.test", service="HTTP", protocol=protocol)  # fmt: skip


def _identify_ok(status: int, data: bytes) -> bool:
    return status == 200 and b"IdentifyResponse" in data and b"Microsoft Corporation" in data


# ------------------------------------------------------------------ lifecycle
def test_starts_and_stops_fast(winrm_sim_factory: Callable[..., WinrmSim]) -> None:
    sim = winrm_sim_factory()
    assert sim.started_s < 2.0, sim.started_s
    assert sim.info["login"] == "per_run" and "password" not in json.dumps(
        sim.info
    ).lower().replace("password-stdin", "")
    t0 = time.monotonic()
    sim.stop()
    assert time.monotonic() - t0 < 2.0
    assert sim.proc.returncode == 0, sim.logs()


# ------------------------------------------------------------------ auth paths
def test_basic_over_https_with_the_product_client(winrm_sim: WinrmSim) -> None:
    sim = winrm_sim
    ident = run(basic(sim, "nonadmin", lambda c: c.identify(L)))
    assert (
        ident["ProductVendor"] == "Microsoft Corporation"
        and "10.0.20348" in ident["ProductVersion"]
    )
    rows, truncated = run(
        basic(sim, "nonadmin", lambda c: c.enumerate("root/cimv2", SERVICES_WQL, L))
    )
    assert len(rows) == 10 and not truncated
    assert {r["Name"] for r in rows} >= {"W32Time", "qa-app-svc"}
    with pytest.raises(wsman.WsmanError) as e:
        run(basic(sim, "nonadmin", lambda c: c.identify(L), password="not-the-run-password"))
    assert e.value.status == "auth_failed"
    log = sim.log()
    assert [x["op"] for x in log].count("enumerate") == 1 and [x["op"] for x in log].count(
        "pull"
    ) == 3
    assert log[-1]["status"] == 401 and log[-1]["reason"] == "basic: wrong user or password"
    blob = json.dumps(log) + sim.logs()
    assert sim.password not in blob and "Authorization" not in blob


def test_basic_over_http_is_refused(winrm_sim: WinrmSim) -> None:
    async def go() -> int:
        async with httpx.AsyncClient(trust_env=False) as h:
            r = await h.post(winrm_sim.http_url, content=wsman.build_identify().xml,
                             auth=httpx.BasicAuth(winrm_sim.username(), winrm_sim.password))  # fmt: skip
            return r.status_code

    assert run(go()) == 401
    assert winrm_sim.log()[-1]["reason"] == "basic over http"


def test_ntlm_over_https_and_over_http_with_encryption(winrm_sim: WinrmSim) -> None:
    sim = winrm_sim
    c = SpnegoConn(sim, "Negotiate", _ntlm(sim, protocol="negotiate"), https=True)
    assert c.authenticate() == 200
    assert _identify_ok(*c.post(wsman.build_identify().xml, encrypt=False))
    # HTTP: the body must be encrypted
    c = SpnegoConn(sim, "NTLM", _ntlm(sim), https=False)
    assert c.authenticate() == 200
    assert _identify_ok(*c.post(wsman.build_identify().xml, encrypt=True))
    env = wsman.build_enumerate(
        sim.http_url, "root/cimv2", SERVICES_WQL, wsman.Limits(max_elements=50)
    )
    status, data = c.post(env.xml, encrypt=True)
    assert status == 200 and data.count(b"<p:Name>") == 10
    status, _ = c.post(wsman.build_identify().xml, encrypt=False)
    assert status == 401
    log = [x for x in sim.log() if x["op"] != "auth"]
    assert [(x["listener"], x["auth"], x["encrypted"], x["status"]) for x in log] == [
        ("https", "ntlm", False, 200), ("http", "ntlm", True, 200), ("http", "ntlm", True, 200),
        ("http", "ntlm", False, 401),
    ]  # fmt: skip
    assert log[0]["user"].lower() == "example\\qa-nonadmin" and log[0]["profile"] == "nonadmin"
    # a wrong NTLM password never authenticates
    bad = SpnegoConn(sim, "NTLM", _ntlm(sim, password="not-the-run-password"), https=True)
    assert bad.authenticate() == 401


KERBEROS_CLIENT = r"""
# Kerberos on raw gssapi (lead ruling S3: no pyspnego for Kerberos), message encryption with wrap_iov
import base64, http.client, json, re, struct, sys
import gssapi
from gssapi.raw import IOV, IOVBufferType, acquire_cred_with_password, unwrap_iov, wrap_iov
mode, user, keytab, port, xml = sys.argv[1:6]
name = gssapi.Name(user, gssapi.NameType.user)
if mode == "keytab":
    creds = gssapi.Credentials(name=name, usage="initiate", store={"client_keytab": keytab, "ccache": "MEMORY:qa"})
else:
    creds = acquire_cred_with_password(name, sys.stdin.readline().rstrip("\n").encode(), usage="initiate").creds
spn = gssapi.Name("HTTP@winrm.example.test", gssapi.NameType.hostbased_service)
flags = gssapi.RequirementFlag
ctx = gssapi.SecurityContext(name=spn, creds=creds, usage="initiate",
                             flags=flags.mutual_authentication | flags.integrity | flags.confidentiality)
conn = http.client.HTTPConnection("127.0.0.1", int(port), timeout=20)
conn.request("POST", "/wsman", body=b"", headers={"Authorization": "Kerberos " + base64.b64encode(ctx.step()).decode(),
                                                  "Content-Length": "0"})
r = conn.getresponse(); r.read()
hdr = r.getheader("WWW-Authenticate") or ""
if hdr.startswith("Kerberos "):
    ctx.step(base64.b64decode(hdr.split(" ", 1)[1]))
assert ctx.complete, "kerberos context not complete"
msg = xml.encode()
iov = IOV(IOVBufferType.header, msg, IOVBufferType.padding, std_layout=False)
wrap_iov(ctx, iov, confidential=True)
header, data = iov[0].value, iov[1].value + (iov[2].value or b"")
body = (b"--Encrypted Boundary\r\n\tContent-Type: application/HTTP-SPNEGO-session-encrypted\r\n"
        b"\tOriginalContent: type=application/soap+xml;charset=UTF-8;Length=" + str(len(msg)).encode() +
        b"\r\n--Encrypted Boundary\r\n\tContent-Type: application/octet-stream\r\n" + struct.pack("<I", len(header))
        + header + data + b"--Encrypted Boundary--\r\n")
conn.request("POST", "/wsman", body=body, headers={"Content-Type":
    'multipart/encrypted;protocol="application/HTTP-SPNEGO-session-encrypted";boundary="Encrypted Boundary"'})
r = conn.getresponse(); out = r.read()
payload = out.split(b"application/octet-stream\r\n", 1)[1].split(b"--Encrypted Boundary--", 1)[0]
n = struct.unpack("<I", payload[:4])[0]
length = int(re.search(rb"Length=(\d+)", out).group(1))
iov = IOV((IOVBufferType.header, False, payload[4:4 + n]), payload[4 + n:], IOVBufferType.data, std_layout=False)
unwrap_iov(ctx, iov)
plain = iov[1].value[:length]
print(json.dumps({"status": r.status, "identify": b"IdentifyResponse" in plain}))
"""


def test_kerberos_over_http_with_encryption(
    winrm_kdc: WinrmKdc, winrm_sim_factory: Callable[..., WinrmSim]
) -> None:
    sim = winrm_sim_factory(kdc=winrm_kdc.dir)
    assert sim.info["kerberos"] == {"enabled": True, "spn": "HTTP/winrm.example.test",
                                    "users": {"svc-read": "nonadmin"}}  # fmt: skip
    env = dict(os.environ, KRB5_CONFIG=str(winrm_kdc.krb5_conf), KRB5CCNAME="MEMORY:qa")
    for mode in ("password", "keytab"):
        r = subprocess.run(
            [sys.executable, "-c", KERBEROS_CLIENT, mode, "svc-read", str(winrm_kdc.client_keytab),
             str(sim.info["http_port"]), wsman.build_identify().xml],
            input=winrm_kdc.password + "\n", capture_output=True, text=True, env=env, timeout=60,
        )  # fmt: skip
        assert r.returncode == 0, r.stderr
        out = json.loads(r.stdout.strip().splitlines()[-1])
        assert out["status"] == 200 and out["identify"] is True, (mode, out)
    log = [x for x in sim.log() if x["op"] == "identify"]
    assert [(x["auth"], x["user"], x["profile"], x["encrypted"]) for x in log] == [
        ("kerberos", "svc-read@EXAMPLE.TEST", "nonadmin", True)
    ] * 2


def test_client_certificate_over_https(winrm_sim: WinrmSim) -> None:
    sim = winrm_sim

    class CertAuth(httpx.Auth):
        def auth_flow(self, request: httpx.Request) -> Any:
            request.headers["Authorization"] = (
                "http://schemas.dmtf.org/wbem/wsman/1/wsman/secprofile/https/mutual"
            )
            yield request

    async def go(cert: tuple[str, str] | None) -> Any:
        h, c = await _client(sim, CertAuth(), cert)
        try:
            return await c.identify(L)
        finally:
            await h.aclose()

    assert run(go(sim.client_cert("nonadmin")))["ProductVendor"] == "Microsoft Corporation"
    with pytest.raises(wsman.WsmanError):
        run(go(None))
    log = sim.log()
    assert (log[0]["auth"], log[0]["user"], log[0]["profile"]) == (
        "certificate",
        "qa-cert-nonadmin",
        "nonadmin",
    )
    assert log[1]["status"] == 401


# ------------------------------------------------------------------ profiles (privilege check answers)
def _check_access(c: Any) -> Any:
    return c.invoke("root/default", "StdRegProv", "CheckAccess",
                    {"hDefKey": HKLM, "sSubKeyName": SERVICES_KEY, "uRequired": 6}, L)  # fmt: skip


def _admins(c: Any) -> Any:
    term = {"property": "GroupComponent", "op": "eq",
            "value": '\\\\QA-WIN-01\\root\\cimv2:Win32_Group.Domain="QA-WIN-01",Name="Administrators"'}  # fmt: skip
    return c.enumerate(
        "root/cimv2", wql.select("Win32_GroupUser", ["GroupComponent", "PartComponent"], [term]), L
    )


@pytest.mark.parametrize(
    ("profile", "granted", "direct_admin"),
    [("nonadmin", "false", False), ("local_admin", "false", True), ("domain_admin", "true", False)],
)
def test_profiles_check_access_and_admin_membership(
    winrm_sim: WinrmSim, profile: str, granted: str, direct_admin: bool
) -> None:
    sim = winrm_sim
    assert run(basic(sim, profile, _check_access)) == {"bGranted": granted, "ReturnValue": "0"}
    rows, _ = run(basic(sim, profile, _admins))
    me = f'Name="{sim.username(profile)}"'
    assert any(me in r["PartComponent"] for r in rows) is direct_admin
    assert any('Name="Domain Admins"' in r["PartComponent"] for r in rows)


def test_no_wmi_acl_and_no_rmu(winrm_sim: WinrmSim) -> None:
    sim = winrm_sim
    assert run(basic(sim, "no_wmi_acl", lambda c: c.identify(L)))[
        "ProductVendor"
    ]  # WinRM itself works
    for fn in (lambda c: c.enumerate("root/cimv2", SERVICES_WQL, L), _check_access):
        with pytest.raises(wsman.WsmanError) as e:
            run(basic(sim, "no_wmi_acl", fn))
        assert e.value.status == "denied" and e.value.wmi_code == 0x80041003
    with pytest.raises(wsman.WsmanError) as e:
        run(basic(sim, "no_rmu", lambda c: c.identify(L)))
    assert e.value.status == "auth_failed"


# ------------------------------------------------------------------ operations and refused actions
def test_enumerate_pull_release_and_refused_actions(winrm_sim: WinrmSim) -> None:
    sim = winrm_sim
    rows, truncated = run(basic(sim, "nonadmin", lambda c: c.enumerate(
        "root/cimv2", SERVICES_WQL, wsman.Limits(max_elements=3, max_rows=4))))  # fmt: skip
    assert len(rows) == 4 and truncated
    ops = [x["op"] for x in sim.log()]
    assert ops == ["enumerate", "pull", "release"], ops
    # actions the product never sends: each answers a fault and is logged as refused
    soap = wsman.build_enumerate(sim.https_url, "root/cimv2", SERVICES_WQL, L).xml
    refused = {
        "Create": "http://schemas.xmlsoap.org/ws/2004/09/transfer/Create",
        "Delete": "http://schemas.xmlsoap.org/ws/2004/09/transfer/Delete",
        "Put": "http://schemas.xmlsoap.org/ws/2004/09/transfer/Put",
        "Command": "http://schemas.microsoft.com/wbem/wsman/1/windows/shell/Command",
        "Invoke Create": "http://schemas.microsoft.com/wbem/wsman/1/wmi/root/cimv2/Win32_Process/Create",
    }

    async def send(action: str) -> int:
        async with httpx.AsyncClient(verify=sim.ssl_context(), trust_env=False) as h:
            r = await h.post(sim.https_url, content=soap.replace(f"{ENUM}/Enumerate", action),
                             auth=httpx.BasicAuth(sim.username(), sim.password),
                             headers={"Content-Type": "application/soap+xml;charset=UTF-8"})  # fmt: skip
            return r.status_code

    sim.clear_log()
    for action in refused.values():
        assert run(send(action)) == 500
    log = sim.log()
    assert [x["op"] for x in log] == ["refused"] * len(refused)
    assert [x["action"] for x in log] == list(refused.values())
    assert all(x["fault"] == "ActionNotSupported" for x in log)


def _billion_laughs(levels: int = 10) -> bytes:
    """The classic entity bomb: 10 ** levels copies of "lol" once expanded (here 10 GB of text)."""
    ents = ['<!ENTITY lol0 "lol">'] + [
        f'<!ENTITY lol{i} "{f"&lol{i - 1};" * 10}">' for i in range(1, levels + 1)
    ]
    return (
        f'<?xml version="1.0"?><!DOCTYPE s:Envelope [{"".join(ents)}]>'
        f'<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope"><s:Header/>'
        f"<s:Body>&lol{levels};</s:Body></s:Envelope>"
    ).encode()


def test_entity_bomb_and_entity_references_are_refused_unexpanded(winrm_sim: WinrmSim) -> None:
    """CodeQL "XML internal entity expansion": the request parser (server.parse_request, bare expat) refuses a
    DOCTYPE at its start, so a billion-laughs body is answered at once with a fault and never expanded; an entity
    declaration or reference without a DOCTYPE is refused too; plain SOAP with predefined entities still parses."""
    sys.path.insert(0, str(WINRM_DIR))
    try:
        import server as sim_server  # tests/sim/winrm/server.py
    finally:
        sys.path.remove(str(WINRM_DIR))
    t0 = time.monotonic()
    with pytest.raises(sim_server.DtdRefused):
        sim_server.parse_request(_billion_laughs())
    with pytest.raises((sim_server.DtdRefused, ValueError)):
        sim_server.parse_request(b'<s:E xmlns:s="x">&lol9;</s:E>')
    with pytest.raises((sim_server.DtdRefused, ValueError)):
        sim_server.parse_request(b'<!ENTITY lol "x"><s:E xmlns:s="x"/>')
    with pytest.raises((sim_server.DtdRefused, ValueError)):
        sim_server.parse_request(
            b'<!DOCTYPE s:E SYSTEM "file:///etc/passwd"><s:E xmlns:s="x">&x;</s:E>'
        )
    root = sim_server.parse_request(b'<?xml version="1.0" encoding="utf-8"?>\n<s:E xmlns:s="x" xmlns:a="y" a:k="1">'
                                    b"a &amp; b &lt;c&gt;</s:E>\n")  # fmt: skip
    assert (root.tag, root.attrib, root.text) == ("{x}E", {"{y}k": "1"}, "a & b <c>")
    assert time.monotonic() - t0 < 1.0

    async def post(body: bytes) -> tuple[int, str]:
        async with httpx.AsyncClient(
            verify=winrm_sim.ssl_context(), trust_env=False, timeout=10
        ) as h:
            r = await h.post(winrm_sim.https_url, content=body,
                             auth=httpx.BasicAuth(winrm_sim.username(), winrm_sim.password),
                             headers={"Content-Type": "application/soap+xml;charset=UTF-8"})  # fmt: skip
            return r.status_code, r.text

    winrm_sim.clear_log()
    t0 = time.monotonic()
    status, text = run(post(_billion_laughs()))
    assert time.monotonic() - t0 < 5.0
    assert status == 500 and "DOCTYPE / ENTITY refused" in text and "lol" not in text
    status, _text = run(
        post(b'<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope">&lol9;</s:Envelope>')
    )
    assert status == 500
    log = winrm_sim.log()
    assert [x["op"] for x in log][:1] == ["refused"] and log[0]["fault"] == "doctype_request"
    assert winrm_sim.proc.poll() is None  # still serving
    assert (
        run(basic(winrm_sim, "nonadmin", lambda c: c.identify(L)))["ProductVendor"]
        == "Microsoft Corporation"
    )


def test_wql_where_forms_of_the_product_builder(winrm_sim: WinrmSim) -> None:
    def q(where: list[dict[str, Any]]) -> Callable[[Any], Any]:
        return lambda c: c.enumerate("root/cimv2", wql.select("Win32_Service", ["Name"], where), L)

    def names(where: list[dict[str, Any]]) -> set[str]:
        return {r["Name"] for r in run(basic(winrm_sim, "nonadmin", q(where)))[0]}

    assert names([{"property": "StartMode", "op": "eq", "value": "Auto"},
                  {"property": "State", "op": "ne", "value": "Running"}]) == {
        "qa-app-svc", "qa-batch-svc", "sppsvc", "gupdate"}  # fmt: skip
    assert names([{"property": "Name", "op": "in", "value": ["W32Time", "WinRM", "nope"]}]) == {
        "W32Time",
        "WinRM",
    }
    assert names([{"property": "Name", "op": "prefix", "value": "qa-"}]) == {
        "qa-app-svc",
        "qa-batch-svc",
    }
    assert names([{"property": "DelayedAutoStart", "op": "eq", "value": True}]) == {
        "qa-batch-svc",
        "sppsvc",
    }
    assert names([{"property": "ProcessId", "op": "gt", "value": 1300}]) == {"W32Time", "Dnscache"}
    assert (
        names([{"property": "Name", "op": "prefix", "value": "q_a"}]) == set()
    )  # `_` is escaped: literal


# ------------------------------------------------------------------ faults
def test_faults(winrm_sim: WinrmSim) -> None:
    sim = winrm_sim
    for fault, status, check in (
        ("envelope_too_large", "error", lambda e: "infra_winrm_max_envelope_bytes" in str(e)),
        ("invalid_class", "not_present", lambda e: e.wmi_code == 0x80041010),
        ("doctype", "error", lambda e: "DOCTYPE" in str(e)),
    ):
        sim.set_faults({"fault": fault, "times": 1})
        with pytest.raises(wsman.WsmanError) as e:
            run(basic(sim, "nonadmin", lambda c: c.enumerate("root/cimv2", SERVICES_WQL, L)))
        assert e.value.status == status and check(e.value), (fault, e.value)
        assert (
            len(
                run(basic(sim, "nonadmin", lambda c: c.enumerate("root/cimv2", SERVICES_WQL, L)))[0]
            )
            == 10
        )
    sim.set_faults({"fault": "oversized", "bytes": 3_000_000, "times": 1})
    with pytest.raises(wsman.WsmanError) as e:
        run(basic(sim, "nonadmin", lambda c: c.enumerate(
            "root/cimv2", SERVICES_WQL, wsman.Limits(max_envelope_bytes=10_000_000, response_max_bytes=1_000_000))))  # fmt: skip
    assert "larger than" in str(e.value)
    sim.set_faults({"fault": "slow", "seconds": 1.2, "times": 1})
    t0 = time.monotonic()
    run(basic(sim, "nonadmin", lambda c: c.enumerate("root/cimv2", SERVICES_WQL, L)))
    assert time.monotonic() - t0 >= 1.2
    # the request's own MaxEnvelopeSize is honoured without a fault
    with pytest.raises(wsman.WsmanError) as e:
        run(basic(sim, "nonadmin", lambda c: c.enumerate(
            "root/cimv2", SERVICES_WQL, wsman.Limits(max_elements=50, max_envelope_bytes=1500))))  # fmt: skip
    assert "infra_winrm_max_envelope_bytes" in str(e.value)


# ------------------------------------------------------------------ versions, registry, event log
OS_WQL = wql.select(
    "Win32_OperatingSystem", ["Caption", "Version", "ProductType", "LastBootUpTime"]
)


@pytest.mark.parametrize(
    ("version", "caption", "ver", "ptype"),
    [
        ("2012r2", "Microsoft Windows Server 2012 R2 Standard", "6.3.9600", "3"),
        ("2016", "Microsoft Windows Server 2016 Standard", "10.0.14393", "3"),
        ("2019", "Microsoft Windows Server 2019 Datacenter", "10.0.17763", "3"),
        ("2022", "Microsoft Windows Server 2022 Standard", "10.0.20348", "3"),
        ("2025", "Microsoft Windows Server 2025 Datacenter", "10.0.26100", "3"),
        ("win11", "Microsoft Windows 11 Enterprise", "10.0.26100", "1"),
    ],
)
def test_version_fixtures(
    winrm_sim_factory: Callable[..., WinrmSim], version: str, caption: str, ver: str, ptype: str
) -> None:
    sim = winrm_sim_factory(version=version)
    (row,), _ = run(basic(sim, "nonadmin", lambda c: c.enumerate("root/cimv2", OS_WQL, L)))
    assert (row["Caption"], row["Version"], row["ProductType"]) == (caption, ver, ptype)
    assert re.match(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$", row["LastBootUpTime"])
    delayed = wql.select("Win32_Service", ["Name", "DelayedAutoStart"])
    if version == "2012r2":  # synthetic: no DelayedAutoStart there → an invalid query
        with pytest.raises(wsman.WsmanError) as e:
            run(basic(sim, "nonadmin", lambda c: c.enumerate("root/cimv2", delayed, L)))
        assert "0x80041017" in str(
            e.value
        )  # the outer WS-Man provider code comes first in the fault
    else:
        assert run(basic(sim, "nonadmin", lambda c: c.enumerate("root/cimv2", delayed, L)))[0]


@pytest.mark.parametrize(
    ("version", "cbs_reboot", "pending_rename", "wu_reboot"),
    [("2016", False, False, False), ("2019", True, False, False), ("2022", False, True, False),
     ("2025", False, False, True)],
)  # fmt: skip
def test_pending_reboot_registry(
    winrm_sim_factory: Callable[..., WinrmSim],
    version: str,
    cbs_reboot: bool,
    pending_rename: bool,
    wu_reboot: bool,
) -> None:
    sim = winrm_sim_factory(version=version)
    cbs = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Component Based Servicing"
    wu = r"SOFTWARE\Microsoft\Windows\CurrentVersion\WindowsUpdate\Auto Update"
    sm = r"SYSTEM\CurrentControlSet\Control\Session Manager"

    async def reads(c: Any) -> tuple[Any, Any, Any]:
        a = await c.invoke(
            "root/default", "StdRegProv", "EnumKey", {"hDefKey": HKLM, "sSubKeyName": cbs}, L
        )
        b = await c.invoke(
            "root/default", "StdRegProv", "EnumKey", {"hDefKey": HKLM, "sSubKeyName": wu}, L
        )
        m = await c.invoke("root/default", "StdRegProv", "GetMultiStringValue",
                           {"hDefKey": HKLM, "sSubKeyName": sm, "sValueName": "PendingFileRenameOperations"}, L)  # fmt: skip
        return a, b, m

    a, b, m = run(basic(sim, "nonadmin", reads))
    assert ("RebootPending" in a["sNames"]) is cbs_reboot
    assert ("RebootRequired" in b["sNames"]) is wu_reboot
    assert (m["ReturnValue"] == "0") is pending_rename


def test_event_log_records_and_clear(winrm_sim: WinrmSim) -> None:
    sim = winrm_sim
    ev = wql.select("Win32_NTLogEvent", ["Logfile", "RecordNumber", "EventType", "SourceName", "TimeWritten"],
                    [{"property": "Logfile", "op": "eq", "value": "System"},
                     {"property": "EventType", "op": "le", "value": 2}])  # fmt: skip

    def rows() -> list[dict[str, Any]]:
        return run(
            basic(
                sim,
                "nonadmin",
                lambda c: c.enumerate("root/cimv2", ev, wsman.Limits(max_elements=50)),
            )
        )[0]

    first = rows()
    assert [r["RecordNumber"] for r in first] == ["4001", "4002", "4004"]
    new = sim.eventlog_add("System", {"type": 1, "code": 7034, "source": "Service Control Manager",
                                      "message": "QA service stopped"})  # fmt: skip
    assert new[0]["RecordNumber"] == 4005
    assert [r["RecordNumber"] for r in rows()][-1] == "4005"
    sim.eventlog_clear("System")
    assert rows() == []
    assert sim.eventlog_add("System", {"type": 2})[0]["RecordNumber"] == 1  # numbering restarts


def test_event_log_look_back_compares_dmtf_literals_as_instants(winrm_sim: WinrmSim) -> None:
    """WQL datetime literals are DMTF (`yyyymmddHHMMSS.mmmmmm+UUU`) while WinRM answers ISO 8601: the simulator
    compares them as instants (as WMI does), so an event_log look-back finds the records after the bound."""
    sim = winrm_sim

    def since(dmtf: str, op: str = "ge") -> list[str]:
        q = wql.select("Win32_NTLogEvent", ["RecordNumber", "TimeWritten"], [
            {"property": "Logfile", "op": "eq", "value": "System"},
            {"property": "TimeWritten", "op": op, "value": dmtf}])  # fmt: skip
        rows, _ = run(
            basic(
                sim,
                "nonadmin",
                lambda c: c.enumerate("root/cimv2", q, wsman.Limits(max_elements=50)),
            )
        )
        return [r["RecordNumber"] for r in rows]

    # System records at 22:10, 22:40, 23:00, 23:20 (UTC)
    assert since("20261203230000.000000+000") == ["4003", "4004"]
    assert since("20261203230000.000000+000", "gt") == ["4004"]
    assert since("20261204010000.000000+120") == ["4003", "4004"]  # 01:00 at UTC+2 = 23:00 UTC
    assert since("20261203223000.000000-060") == []  # 22:30 at UTC-1 = 23:30 UTC
    # a record added now is found by a look-back of a few minutes
    from datetime import UTC, datetime, timedelta

    sim.eventlog_add("System", {"type": 1, "code": 7034, "message": "QA look-back"})
    bound = (datetime.now(UTC) - timedelta(minutes=5)).strftime("%Y%m%d%H%M%S.000000+000")
    assert since(bound) == ["4005"]


def test_instances_change_for_e2e(winrm_sim: WinrmSim) -> None:
    sim = winrm_sim
    assert sim.set_instances("Win32_Service", {"Name": "W32Time"}, State="Stopped") == 1
    rows, _ = run(basic(sim, "nonadmin", lambda c: c.enumerate("root/cimv2", wql.select(
        "Win32_Service", ["Name", "State"], [{"property": "Name", "op": "eq", "value": "W32Time"}]), L)))  # fmt: skip
    assert rows == [{"Name": "W32Time", "State": "Stopped"}]


# ------------------------------------------------------------------ fixture hygiene
DOC_NETS = [ipaddress.ip_network(n) for n in ("192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24")]


def test_fixtures_are_current_and_synthetic() -> None:
    r = subprocess.run([sys.executable, str(WINRM_DIR / "build_fixtures.py"), "--check"],
                       capture_output=True, text=True, check=False)  # fmt: skip
    assert r.returncode == 0, r.stderr
    for f in sorted((WINRM_DIR / "fixtures").rglob("*.json")):
        text = f.read_text(encoding="utf-8")
        for ip in re.findall(r"\b\d{1,3}(?:\.\d{1,3}){3}\b", text):
            try:
                addr = ipaddress.ip_address(ip)
            except ValueError:
                continue
            assert any(addr in n for n in DOC_NETS), f"{f}: {ip}"
        for mac in re.findall(r"\b(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}\b", text):
            assert mac.startswith("02:00:"), f"{f}: {mac}"
        assert not re.search(r'"password"\s*:', text, re.I), f
        assert not re.search(r"[\w.+-]+@[\w-]+\.[a-z]{2,}", text), f
    # no literal password anywhere in the simulator's sources
    for f in WINRM_DIR.glob("*.py"):
        assert not re.search(r"(?i)password\s*=\s*[\"'][^\"']", f.read_text()), f.name


def test_tls_floor_of_the_simulator(winrm_sim: WinrmSim) -> None:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.load_verify_locations(winrm_sim.ca_file)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.maximum_version = ssl.TLSVersion.TLSv1_2
    port = int(winrm_sim.info["https_port"])
    import socket

    with (
        socket.create_connection((winrm_sim.host, port), timeout=5) as raw,
        ctx.wrap_socket(raw, server_hostname="localhost") as s,
    ):
        assert s.version() == "TLSv1.2"
