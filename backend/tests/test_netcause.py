"""[1.10.0] owner item 3: the vendor-neutral connection-failure classifier (`util.netcause`).

Per OS wording (Linux glibc / asyncio, Windows WinError / WSA / SChannel / ODBC, macOS errno and
truststore), per exception type (also wrapped: `__cause__` / `__context__`), the infra
collectors' own texts, what is never a connection failure (authentication, a policy block, a pin
mismatch, an HTTP status), the AWS re-export contract, the hints' shape (no URL, path, query
string or credential in any value) and the sensor status-message suffix."""

from __future__ import annotations

import json
import socket
import ssl
from typing import Any

import httpx
import pytest

from netmon.aws import errors as awserr
from netmon.util import netcause as nc

WORDINGS: list[tuple[str, str]] = [
    # --- TLS: the certificate is not trusted
    ("[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: unable to get local issuer "
     "certificate (_ssl.c:1006)", "tls_untrusted"),
    ("[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: self-signed certificate in "
     "certificate chain (_ssl.c:1000)", "tls_untrusted"),
    ("[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: self signed certificate",
     "tls_untrusted"),
    # Windows (truststore over SChannel), ODBC / SChannel, macOS (truststore over Security)
    ("A certificate chain processed, but terminated in a root certificate which is not trusted "
     "by the trust provider", "tls_untrusted"),
    ("SSL Provider: The certificate chain was issued by an authority that is not trusted.",
     "tls_untrusted"),
    ('"vc.corp.example" certificate is not trusted', "tls_untrusted"),
    ("the certificate is not trusted (add its CA, or pin this certificate)", "tls_untrusted"),
    # --- TLS: expired / another name
    ("[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: certificate has expired "
     "(_ssl.c:1006)", "tls_expired"),
    ("[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: Hostname mismatch, certificate "
     "is not valid for 'vc.example'. (_ssl.c:1006)", "tls_name"),
    # --- TLS: other handshake failures
    ("[SSL: WRONG_VERSION_NUMBER] wrong version number (_ssl.c:1006)", "tls"),
    ("TLS handshake failed: SSLError", "tls"),
    # --- DNS
    ("[Errno -2] Name or service not known", "dns"),  # Linux glibc
    ("[Errno -3] Temporary failure in name resolution", "dns"),
    ("[Errno -5] No address associated with hostname", "dns"),
    ("[Errno 11001] getaddrinfo failed", "dns"),  # Windows
    ("[WinError 11001] No such host is known", "dns"),
    ("[Errno 8] nodename nor servname provided, or not known", "dns"),  # macOS
    ("could not resolve vc.corp.example: [Errno -2] Name or service not known", "dns"),
    ("the server name does not resolve", "dns"),  # infra SQL collector
    ("cannot resolve srv01.corp.example: gaierror", "dns"),  # infra WinRM test
    # --- refused
    ("[Errno 111] Connect call failed ('10.0.0.5', 443)", "refused"),  # Linux asyncio
    ("[Errno 111] Connection refused", "refused"),
    ("[WinError 10061] No connection could be made because the target machine actively refused "
     "it", "refused"),
    ("[Errno 61] Connection refused", "refused"),  # macOS
    ("the connection was refused", "refused"),
    # --- timeout
    ("timed out", "timeout"),
    ("[WinError 10060] A connection attempt failed because the connected party did not properly "
     "respond after a period of time", "timeout"),
    ("[Errno 110] Connection timed out", "timeout"),
    ("[Errno 60] Operation timed out", "timeout"),  # macOS
    ("No SNMP response received before timeout", "timeout"),
    ("vCenter did not answer in time", "timeout"),
    # --- proxy
    ("proxy error: 403 Forbidden", "proxy"),
    ("Tunnel connection failed: 407 Proxy Authentication Required", "proxy"),
    # --- unreachable
    ("[Errno 113] No route to host", "connect"),
    ("[Errno 101] Network is unreachable", "connect"),
    ("[WinError 10065] A socket operation was attempted to an unreachable host", "connect"),
    ("the server is not reachable", "connect"),
    ("Host unreachable", "connect"),
]  # fmt: skip


@pytest.mark.parametrize(("text", "cause"), WORDINGS)
def test_wordings(text: str, cause: str) -> None:
    assert nc.cause_of(text) == cause
    assert nc.cause_of(f"ConnectError: {text}") == cause  # with the exception name before it


@pytest.mark.parametrize(
    "text",
    [
        "",
        "HTTP 401: authentication failed",
        "vSphere authentication failed",
        "Permission denied (publickey)",
        "Unexpected status code 503",
        "Keyword not found: Welcome",
        "NXDOMAIN",  # a DNS sensor's answer, not our resolver failing
        "The SQL Server collector is not installed in this installation",
        "Blocked target: 169.254.169.254 is not allowed (loopback / link-local / cloud metadata)",
        "certificate fingerprint does not match the pinned certificate",
        "not run",
    ],
)
def test_not_a_connection_failure(text: str) -> None:
    assert nc.cause_of(text) is None
    assert nc.describe(text) is None
    assert nc.fields(text) == {"cause": None, "hints": []}


def _wrapped(inner: BaseException) -> httpx.ConnectError:
    try:
        try:
            raise inner
        except BaseException as e:
            raise httpx.ConnectError("") from e
    except httpx.ConnectError as outer:
        return outer


@pytest.mark.parametrize(
    ("exc", "cause"),
    [
        (socket.gaierror(-2, "Name or service not known"), "dns"),
        (ConnectionRefusedError(111, "Connection refused"), "refused"),
        (TimeoutError(), "timeout"),
        (httpx.ConnectTimeout(""), "timeout"),
        (httpx.ProxyError("403"), "proxy"),
        (ssl.SSLCertVerificationError(1, "x"), "tls_untrusted"),
        (ssl.SSLError(1, "[SSL: UNEXPECTED_EOF_WHILE_READING]"), "tls"),
        (OSError(113, "No route to host"), "connect"),
        (_wrapped(socket.gaierror(-2, "x")), "dns"),  # the chain is read
        (_wrapped(ConnectionRefusedError()), "refused"),
    ],
)
def test_exception_types(exc: BaseException, cause: str) -> None:
    assert nc.cause_of(None, exc) == cause


def test_verify_message_refines_the_certificate_cause() -> None:
    e = ssl.SSLCertVerificationError(1, "[SSL: CERTIFICATE_VERIFY_FAILED]")
    e.verify_message = "certificate has expired"
    assert nc.cause_of(None, e) == "tls_expired"


def test_steps_after_the_connection_are_strict() -> None:
    # a query / login step: only a cause the text names plainly
    assert nc.cause_of("lock request timeout exceeded", step="query") is None
    assert nc.cause_of("TLS failed", step="auth") is None
    assert nc.cause_of("[Errno -2] Name or service not known", step="auth") == "dns"
    # infra classes / SSH codes / one-word details when the text says nothing
    assert nc.cause_of("x", cls="timeout") == "timeout"
    assert nc.cause_of("x", cls="connect_refused") == "refused"
    assert nc.cause_of("refused") == "refused"
    assert nc.cause_of("SomeError: boom", cls="unreachable") == "connect"


def test_aws_reexport_keeps_the_aws_contract() -> None:
    assert awserr.network_cause is nc.classify
    assert awserr.scrub_urls is nc.scrub_urls
    assert awserr.NETWORK_CAUSES == nc.NETWORK_CAUSES
    for text, cause in WORDINGS:
        assert awserr.network_cause(text) in nc.NETWORK_CAUSES
        assert awserr.network_cause(text) == nc.aws_cause(cause)
    # no recognisable cause: the AWS default
    assert awserr.network_cause("ReadError: ") == "connect"
    assert awserr.network_cause("x", httpx.ReadTimeout("")) == "timeout"


def test_every_cause_has_text_and_hint() -> None:
    assert set(nc.CAUSE_TEXTS) == set(nc.CAUSES) == set(nc.CAUSE_HINTS)
    assert set(nc.CAUSE_HINTS.values()) == set(nc.HINT_TEXTS) == set(nc.HINT_CODES)
    ca = nc.HINT_TEXTS["net_tls_ca"]
    for must in ("deploy/certs", "/etc/netmon/certs", "NETMON_EXTRA_CA_FILE", "restart"):
        assert must in ca
    # vendor-neutral: no product of one vendor in a shared text
    for t in [*nc.HINT_TEXTS.values(), *nc.CAUSE_TEXTS.values()]:
        for vendor in ("AWS", "Amazon", "VMware", "vCenter", "ONTAP", "Microsoft"):
            assert vendor not in t


def test_hint_values_carry_no_url_or_credential() -> None:
    url = "https://admin:S3cr3t-Pw@vc.corp.example:8443/sdk?token=abcdefghijklmnop#frag"
    d = nc.describe("[Errno 111] Connection refused", host=url, port=8443)
    assert d is not None
    assert d["hints"] == [
        {
            "code": "net_refused",
            "text": nc.HINT_TEXTS["net_refused"],
            "values": {"host": "vc.corp.example", "port": "8443"},
        }
    ]
    raw = json.dumps(d)
    for bad in ("S3cr3t", "admin", "token", "abcdefghijklmnop", "/sdk", "frag", "https://"):
        assert bad not in raw
    assert nc.hints(None) == [] and nc.hints("nope") == []


def test_scrub_urls() -> None:
    t = "GET https://u:p@h.example/x?sig=1 and ldaps://dc1:636/dc=x failed"
    assert nc.scrub_urls(t) == "GET https://h.example and ldaps://dc1:636 failed"


@pytest.mark.parametrize(
    ("message", "exc", "out"),
    [
        ("Connection failed: [Errno -2] Name or service not known", None,
         "Connection failed: [Errno -2] Name or service not known — the name does not resolve "
         "(DNS)"),
        ("Connection failed: [SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: unable "
         "to get local issuer certificate (_ssl.c:1006)", None,
         "Connection failed: [SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: unable "
         "to get local issuer certificate (_ssl.c:1006) — the server's certificate is not "
         "trusted"),
        ("Connection to port 22 failed: No route to host", None,
         "Connection to port 22 failed: No route to host — the server could not be reached"),
        # already plain: unchanged
        ("Connection failed: [Errno 111] Connection refused", None,
         "Connection failed: [Errno 111] Connection refused"),
        ("SNMP: No SNMP response received before timeout", None,
         "SNMP: No SNMP response received before timeout"),
        # not a connection failure, or a protocol error: unchanged
        ("SNMP: noSuchName", None, "SNMP: noSuchName"),
        ("Server disconnected without sending a response.",
         httpx.RemoteProtocolError("Server disconnected without sending a response."),
         "Server disconnected without sending a response."),
    ],
)  # fmt: skip
def test_with_cause(message: str, exc: Any, out: str) -> None:
    assert nc.with_cause(message, exc) == out
    assert nc.with_cause(out, exc) == out  # idempotent
    assert nc.strip_cause(out) == message


def test_annotate_steps_first_failed_only() -> None:
    steps: list[dict[str, Any]] = [
        {"step": "resolve", "ok": True, "detail": "10.0.0.5"},
        {"step": "connect", "ok": False, "detail": "the connection timed out"},
        {"step": "tls", "ok": False, "detail": "not run"},
    ]
    first = nc.annotate_steps(steps, host="sql01", port=1433)
    assert first is steps[1] and first["cause"] == "timeout"
    assert first["hints"][0]["code"] == "net_timeout"
    assert first["hints"][0]["values"] == {"host": "sql01", "port": "1433"}
    assert "cause" not in steps[0] and "cause" not in steps[2]
    auth = [{"step": "auth", "ok": False, "detail": "HTTP 401: authentication failed"}]
    assert nc.annotate_steps(auth) is None and "cause" not in auth[0]


def test_client_texts_parity() -> None:
    """Every cause / hint code has an en and a he text in the client (`netcause.*`), and the
    client's English hint is the server's fallback text."""
    from pathlib import Path

    loc = Path(__file__).resolve().parents[2] / "frontend" / "src" / "i18n" / "locales"
    if not loc.is_dir():
        pytest.skip("frontend sources not present")
    en = json.loads((loc / "en.json").read_text(encoding="utf-8"))["netcause"]
    he = json.loads((loc / "he.json").read_text(encoding="utf-8"))["netcause"]
    assert set(en["cause"]) == set(he["cause"]) == set(nc.CAUSES)
    assert set(en["hint"]) == set(he["hint"]) == set(nc.HINT_CODES)
    for code, text in nc.HINT_TEXTS.items():
        assert en["hint"][code] == text, code
    for cause, text in nc.CAUSE_TEXTS.items():
        assert en["cause"][cause] == text[0].upper() + text[1:], cause
    assert all(any("֐" <= ch <= "׿" for ch in t) for t in he["hint"].values())


def test_connection_to_port_refused() -> None:
    assert nc.cause_of("Connection to port 22 refused") == "refused"
    assert nc.cause_of("Connection refused by 10.0.0.5:22") == "refused"
