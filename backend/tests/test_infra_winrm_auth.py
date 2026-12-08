"""[infra-S3] S3-02 WinRM authentication (architecture § IT.8.3 / IT.8.12; plan row S3-02) against
the WS-Man simulator (tests/sim/winrm) and the KDC sim (tests/sim/kdc; skipped without krb5kdc):

- Basic over HTTPS; client certificate over HTTPS; HTTP + Basic / certificate refused;
- NTLM refused while `infra_ntlm_allowed` is OFF (nothing sent), works ON, over HTTPS and over
  HTTP with MS-WSMV encryption, and works with `gssapi` and `krb5` both hidden;
- Kerberos with a password and with a keytab (HTTPS and encrypted HTTP); the keytab file exists
  only while the ticket is obtained; an unknown SPN → `spn_unknown`, a wrong password →
  `auth_failed`, and no NTLM attempt follows (sim log); an IP host → `ip_address_kerberos`;
- the scheme choice (Negotiate when offered, else Kerberos), the framing and its length check,
  a plain reply to an encrypted request → error; Kerberos error codes → IT.8.7 reasons;
- `gssapi` hidden → `auth` / `not_installed` with the stated text, `capabilities` false."""

# ruff: noqa: E501  (tables read best one case per line)
from __future__ import annotations

import json
import os
import struct
import subprocess
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
import pytest

from netmon.infra.collector.interface import CollectFailure, DeviceRef, ExecCtx
from netmon.infra.winrm import auth, gss, kerberos, session, wql, wsman

L = wsman.Limits(timeout_s=20)
OS_WQL = wql.select("Win32_OperatingSystem", ["Caption", "Version"])
OPEN = auth.Policy(https_only=False, ntlm_allowed=True)
BACKEND = Path(__file__).resolve().parents[1]


def _read(path: str) -> str:
    return Path(path).read_text(encoding="ascii")


def _port(url: str) -> int:
    return int(urlsplit(url).port or 0)


def _tls(sim: Any) -> dict[str, Any]:
    return {"port": _port(sim.https_url), "ca_pem": sim.ca_pem}


async def _query(
    secret: dict[str, Any], policy: auth.Policy, host: str = "127.0.0.1"
) -> list[dict[str, Any]]:
    s = session.WinrmSession(policy)
    await s.open(DeviceRef(1, "srv", host), secret)
    try:
        client = await s.ensure(ExecCtx())
        rows, _t = await client.enumerate("root/cimv2", OS_WQL, L)
        return rows
    finally:
        await s.close()


def _auth_entries(sim: Any) -> list[dict[str, Any]]:
    return [e for e in sim.log() if e.get("listener") in ("https", "http")]


# ------------------------------------------------------------------ Basic, certificate
async def test_basic_over_https(winrm_sim: Any) -> None:
    rows = await _query(
        {
            "auth": "basic",
            "username": winrm_sim.username(),
            "password": winrm_sim.password,
            **_tls(winrm_sim),
        },
        auth.Policy(),
    )
    assert rows and str(rows[0]["Version"]).startswith("10.0.")
    assert {e["auth"] for e in _auth_entries(winrm_sim) if e.get("op") == "enumerate"} == {"basic"}


async def test_client_certificate_over_https(winrm_sim: Any) -> None:
    cert, key = winrm_sim.client_cert()
    cert_pem, key_pem = _read(cert), _read(key)
    secret = {
        "auth": "certificate",
        "client_cert_pem": cert_pem,
        "client_key_pem": key_pem,
        **_tls(winrm_sim),
    }
    rows = await _query(secret, auth.Policy())
    assert rows
    assert {e["auth"] for e in _auth_entries(winrm_sim) if e.get("op") == "enumerate"} == {
        "certificate"
    }


async def test_wrong_basic_password_is_an_auth_failure(winrm_sim: Any) -> None:
    with pytest.raises(wsman.WsmanError) as e:
        await _query(
            {
                "auth": "basic",
                "username": winrm_sim.username(),
                "password": "wrong-" + "x" * 8,
                **_tls(winrm_sim),
            },
            auth.Policy(),
        )
    assert e.value.status == "auth_failed"


# ------------------------------------------------------------------ NTLM
async def test_ntlm_off_sends_nothing_on_works(winrm_sim: Any) -> None:
    winrm_sim.clear_log()
    secret = {
        "auth": "ntlm",
        "username": winrm_sim.username(),
        "password": winrm_sim.password,
        **_tls(winrm_sim),
    }
    s = session.WinrmSession(auth.Policy())
    with pytest.raises(CollectFailure) as e:
        await s.open(DeviceRef(1, "srv", "127.0.0.1"), secret)
    assert e.value.error_class == "protocol" and "infra_ntlm_allowed" in str(e.value)
    assert winrm_sim.log() == []
    # through a query: the installation's setting comes with ExecCtx
    s = session.WinrmSession()
    with pytest.raises(CollectFailure):
        await s.open(DeviceRef(1, "srv", "127.0.0.1"), secret)
    rows = await _query(secret, OPEN)
    assert rows
    entries = [e for e in _auth_entries(winrm_sim) if e.get("op") == "enumerate"]
    assert (
        entries
        and {e["auth"] for e in entries} == {"ntlm"}
        and not any(e["encrypted"] for e in entries)
    )


async def test_ntlm_over_http_is_encrypted(winrm_sim: Any) -> None:
    winrm_sim.clear_log()
    secret = {"auth": "ntlm", "username": winrm_sim.username(), "password": winrm_sim.password, "transport": "http",
              "port": _port(winrm_sim.http_url)}  # fmt: skip
    rows = await _query(secret, OPEN)
    assert rows and str(rows[0]["Version"]).startswith("10.0.")
    entries = [e for e in winrm_sim.log() if e.get("op") == "enumerate"]
    assert entries and all(e["listener"] == "http" and e["encrypted"] for e in entries)


HIDDEN_NTLM = r"""
import asyncio, json, sys
sys.modules["gssapi"] = None
sys.modules["krb5"] = None
from netmon.util import egress
egress.override_loopback(True)
from netmon.infra.collector.interface import DeviceRef, ExecCtx
from netmon.infra.winrm import auth, gss, session, wql, wsman
cfg = json.loads(sys.stdin.readline())
async def main():
    s = session.WinrmSession(auth.Policy(https_only=False, ntlm_allowed=True))
    await s.open(DeviceRef(1, "srv", "127.0.0.1"), cfg)
    c = await s.ensure(ExecCtx())
    rows, _ = await c.enumerate("root/cimv2", wql.select("Win32_OperatingSystem", ["Version"]), wsman.Limits(timeout_s=20))
    await s.close()
    return rows
rows = asyncio.run(main())
print(json.dumps({"rows": len(rows), "gss": gss.available(), "loaded": sorted(m for m in ("gssapi", "krb5") if sys.modules.get(m))}))
"""


def test_ntlm_works_with_gssapi_and_krb5_hidden(winrm_sim: Any) -> None:
    cfg = {"auth": "ntlm", "username": winrm_sim.username(), "password": winrm_sim.password, "transport": "http",
           "port": _port(winrm_sim.http_url)}  # fmt: skip
    r = subprocess.run(
        [sys.executable, "-c", HIDDEN_NTLM],
        input=json.dumps(cfg) + "\n",
        capture_output=True,
        text=True,
        cwd=BACKEND,
    )
    assert r.returncode == 0, r.stderr[-2000:]
    out = json.loads(r.stdout.strip().splitlines()[-1])
    assert out == {"rows": 1, "gss": [False, "gssapi_missing"], "loaded": []}


# ------------------------------------------------------------------ Kerberos (KDC sim)
@pytest.fixture
def kdc_env(winrm_kdc: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:
    monkeypatch.setenv("KRB5_CONFIG", str(winrm_kdc.krb5_conf))
    monkeypatch.setenv("NETMON_DATA_DIR", str(tmp_path / "data"))
    return winrm_kdc


@pytest.fixture
def kerberos_sim(winrm_sim_factory: Any, kdc_env: Any) -> Any:
    return winrm_sim_factory(kdc=kdc_env.dir)


def _krb(kdc: Any, sim: Any, transport: str = "https", **kw: Any) -> dict[str, Any]:
    base = {
        "auth": "kerberos",
        "username": kdc.user,
        "realm": "EXAMPLE.TEST",
        "spn_host": "winrm.example.test",
    }
    if transport == "http":
        base.update(transport="http", port=_port(sim.http_url))
    else:
        base.update(_tls(sim))
    return {**base, **kw}


@pytest.mark.parametrize("transport", ["https", "http"])
async def test_kerberos_with_password(kerberos_sim: Any, kdc_env: Any, transport: str) -> None:
    kerberos_sim.clear_log()
    rows = await _query(_krb(kdc_env, kerberos_sim, transport, password=kdc_env.password), OPEN)
    assert rows
    entries = [e for e in kerberos_sim.log() if e.get("op") == "enumerate"]
    assert entries and {e["auth"] for e in entries} == {"kerberos"}
    assert all(e["encrypted"] == (transport == "http") for e in entries)


async def test_kerberos_with_keytab_leaves_no_file(
    kerberos_sim: Any, kdc_env: Any, tmp_path: Path
) -> None:
    import base64

    kt = base64.b64encode(kdc_env.client_keytab.read_bytes()).decode()
    run = tmp_path / "data" / "run"
    seen: list[list[str]] = []
    real = kerberos.materialised_keytab

    def spy(data: bytes, ident: str, directory: Path | None = None) -> Any:
        cm = real(data, ident, directory)

        class Spy:
            def __enter__(self) -> Path:
                p = cm.__enter__()
                seen.append(sorted(f.name for f in run.iterdir()))
                assert oct(p.stat().st_mode & 0o777) == "0o600"
                return p

            def __exit__(self, *a: Any) -> Any:
                return cm.__exit__(*a)

        return Spy()

    kerberos.materialised_keytab = spy  # type: ignore[assignment]
    try:
        rows = await _query(_krb(kdc_env, kerberos_sim, "http", keytab=kt), OPEN)
    finally:
        kerberos.materialised_keytab = real  # type: ignore[assignment]
    assert rows
    assert seen and all(n.startswith("winrm-") and n.endswith(".keytab") for n in seen[0])
    assert [f for f in run.iterdir() if f.suffix == ".keytab"] == []


@pytest.mark.parametrize(
    ("override", "reason", "status"),
    [
        ({"spn_host": "nosuch.example.test"}, "spn_unknown", "error"),
        ({"password": "wrong-password-xyz"}, "auth_failed", "auth_failed"),
    ],
)
async def test_kerberos_failures_give_reasons_and_never_ntlm(kerberos_sim: Any, kdc_env: Any, override: dict[str, Any],
                                                            reason: str, status: str) -> None:  # fmt: skip
    kerberos_sim.clear_log()
    secret = {**_krb(kdc_env, kerberos_sim, password=kdc_env.password), **override}
    with pytest.raises(wsman.WsmanError) as e:
        await _query(secret, OPEN)
    assert (e.value.reason, e.value.status) == (reason, status), e.value.message
    assert not any(e.get("auth") == "ntlm" for e in kerberos_sim.log())
    assert "wrong-password-xyz" not in e.value.message


async def test_kerberos_ip_host_needs_a_name(winrm_sim: Any) -> None:
    s = session.WinrmSession(OPEN)
    with pytest.raises(CollectFailure) as e:
        await s.open(
            DeviceRef(1, "srv", "127.0.0.1"), {"auth": "kerberos", "username": "u", "password": "p"}
        )
    assert "Kerberos needs the server's DNS name" in str(e.value)
    with pytest.raises(auth.AuthRefused) as e2:
        auth.plan({"auth": "kerberos", "username": "u", "password": "p"}, "10.0.0.5", OPEN)
    assert e2.value.reason == "ip_address_kerberos"


# ------------------------------------------------------------------ scheme, framing (pure)
class EchoCtx:
    """A context whose wrap reverses the bytes (a stand-in cipher)."""

    complete = True

    def wrap_winrm(self, data: bytes) -> tuple[bytes, bytes]:
        return b"HDR", data[::-1]

    def unwrap_winrm(self, header: bytes, data: bytes) -> bytes:
        assert header == b"HDR"
        return data[::-1]

    def reset(self) -> None:
        pass


def test_framing_round_trip_and_length_check() -> None:
    c = auth.ConnAuth(EchoCtx())
    body = auth.encrypt_body(c, b"<s:Envelope/>")
    assert body.startswith(
        b"--Encrypted Boundary\r\n\tContent-Type: application/HTTP-SPNEGO-session-encrypted\r\n"
    )
    assert b"Length=13\r\n" in body and body.endswith(b"--Encrypted Boundary--\r\n")
    assert auth.decrypt_body(c, body) == b"<s:Envelope/>"
    # the stated length is checked: shorter → refused; padding beyond it is cut
    with pytest.raises(auth.FramingError, match="shorter than its stated length 20"):
        auth.decrypt_body(c, body.replace(b"Length=13", b"Length=20"))
    assert auth.decrypt_body(c, body.replace(b"Length=13", b"Length=12")) == b"<s:Envelope/"
    # encrypted bytes that contain the boundary text do not cut the payload
    tricky = b"x--Encrypted Boundary\r\ny"
    assert auth.decrypt_body(c, auth.encrypt_body(c, tricky)) == tricky
    for bad in (b"plain", body.replace(b"application/octet-stream", b"text/plain"), body[:-25]):
        with pytest.raises(auth.FramingError):
            auth.decrypt_body(c, bad)
    head = body.index(b"application/octet-stream\r\n") + len(b"application/octet-stream\r\n")
    broken = body[:head] + struct.pack("<I", 10_000) + body[head + 4 :]
    with pytest.raises(auth.FramingError, match="header length"):
        auth.decrypt_body(c, broken)


async def test_plain_reply_to_an_encrypted_request_is_an_error() -> None:
    class Done(EchoCtx):
        async def step(self, _t: Any) -> bytes:
            return b""

    conn = auth.ConnAuth(EchoCtx())
    plain = b'<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope"><s:Body/></s:Envelope>'
    http = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _r: httpx.Response(
                200, content=plain, headers={"content-type": "application/soap+xml"}
            )
        )
    )
    c = wsman.WsmanClient(http, "http://srv:5985/wsman", None, conn=conn, encrypt=True)
    with pytest.raises(wsman.WsmanError, match="answered an encrypted request in plain text"):
        await c.identify(L)


@pytest.mark.parametrize(
    ("mechanism", "offer", "scheme", "changed"),
    [
        ("kerberos", ["Negotiate", "Kerberos", 'Basic realm="WSMAN"'], "Negotiate", False),
        ("kerberos", ["Kerberos"], "Kerberos", True),
        ("ntlm", ["Kerberos"], "Negotiate", False),  # never moved to another mechanism
        ("kerberos", ["Negotiate abcd"], "Negotiate", False),
    ],
)
def test_scheme_choice(mechanism: str, offer: list[str], scheme: str, changed: bool) -> None:
    c = auth.ConnAuth(EchoCtx(), mechanism=mechanism)
    assert c.choose_scheme(offer) is changed
    assert c.scheme == scheme


@pytest.mark.parametrize(
    ("code", "reason"),
    [
        (kerberos.KRB5KRB_AP_ERR_SKEW, "clock_skew"),
        (kerberos.KRB5KRB_AP_ERR_SKEW + 2**32, "clock_skew"),  # as an unsigned minor code
        (kerberos.KRB5KDC_ERR_S_PRINCIPAL_UNKNOWN, "spn_unknown"),
        (kerberos.KRB5KDC_ERR_PREAUTH_FAILED, "auth_failed"),
        (kerberos.KRB5_KDC_UNREACH, "kdc_unreachable"),
        (kerberos.KRB5_REALM_UNKNOWN, "realm_unknown"),
        (None, "auth_failed"),
    ],
)
def test_kerberos_reasons(code: int | None, reason: str) -> None:
    class E:
        min_code = code

    assert kerberos.error_of(gss._code(E()), "x", "srv.example.test").reason == reason
    assert kerberos.error_of(None, "Clock skew too great", "").reason == "clock_skew"


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        (
            "Minor (100005): Server HTTP/nosuch.example.test@EXAMPLE.TEST not found in Kerberos database",
            "spn_unknown",
        ),
        (
            "Minor (100005): Client nobody@EXAMPLE.TEST not found in Kerberos database",
            "auth_failed",
        ),
        ("Minor (100006): Decrypt integrity check failed", "auth_failed"),
        ("Clock skew too great", "clock_skew"),
        ("Cannot contact any KDC for realm 'EXAMPLE.TEST'", "kdc_unreachable"),
        ('Cannot find KDC for realm "NOPE.TEST"', "realm_unknown"),
        ("something else", "auth_failed"),
    ],
)
def test_kerberos_reasons_from_spnego_texts(text: str, reason: str) -> None:
    err = kerberos.error_of(100005, text, "nosuch.example.test")
    assert err.reason == reason
    if reason == "spn_unknown":
        # [infra-S6] the principal krb5 asked for, as MIT's text names it (realm included)
        assert err.message.startswith(
            "the KDC does not know the service principal HTTP/nosuch.example.test@EXAMPLE.TEST. "
        )


@pytest.mark.parametrize(
    ("user", "realm", "sso", "want"),
    [
        ("svc-read@example.test", None, None, "svc-read@EXAMPLE.TEST"),
        ("CORP\\svc-read", "corp.example", None, "svc-read@CORP.EXAMPLE"),
        ("svc-read", None, "SSO.EXAMPLE", "svc-read@SSO.EXAMPLE"),
        ("svc-read", None, None, "svc-read"),
    ],
)
def test_principal(user: str, realm: str | None, sso: str | None, want: str) -> None:
    assert kerberos.principal(user, realm, sso) == want


# ------------------------------------------------------------------ gssapi missing
HIDDEN_GSS = r"""
import json, sys
sys.modules["gssapi"] = None
from netmon.infra.winrm import auth, gss
try:
    auth.plan({"auth": "kerberos", "username": "u", "password": "p"}, "srv.example.test", auth.Policy())
    out = None
except auth.AuthRefused as exc:
    out = [exc.step, exc.error_class, exc.reason, exc.message]
print(json.dumps({"refused": out, "available": gss.available()}))
"""


def test_gssapi_missing_is_not_installed() -> None:
    r = subprocess.run(
        [sys.executable, "-c", HIDDEN_GSS], capture_output=True, text=True, cwd=BACKEND
    )
    assert r.returncode == 0, r.stderr[-2000:]
    out = json.loads(r.stdout.strip().splitlines()[-1])
    assert out["available"] == [False, "gssapi_missing"]
    assert out["refused"] == [
        "auth",
        "not_installed",
        "kerberos_not_installed",
        auth.NOT_INSTALLED_TEXT,
    ]


def test_capability_with_gssapi() -> None:
    assert gss.available() == (True, None)
    assert os.environ.get("KRB5_TRACE") is None


# ------------------------------------------------------------------ [infra-S5] service hooks
@pytest.mark.parametrize(
    ("kw", "want"),
    [
        ({}, ("HTTP@srv.example.test", "hostbased_service")),  # WinRM: unchanged
        (  # [infra-owner §8] with its realm: that Kerberos principal name
            {"spn": "MSSQLSvc/sql1.example.test:1433@EXAMPLE.TEST"},
            ("MSSQLSvc/sql1.example.test:1433@EXAMPLE.TEST", "kerberos_principal"),
        ),
        (  # [infra-owner §8] without a realm: host-based (a realm-less principal name needed
            # default_realm, which the product's krb5.conf does not have)
            {"spn": "MSSQLSvc/sql1.example.test:1433"},
            ("MSSQLSvc@sql1.example.test:1433", "hostbased_service"),
        ),
    ],
)
def test_gss_target_name(
    monkeypatch: pytest.MonkeyPatch, kw: dict[str, Any], want: tuple[str, str]
) -> None:
    """[infra-S5] `GssKerberos(spn=…)` targets that Kerberos principal (SQL Server's
    `MSSQLSvc/<host>:<port>`); without it the WinRM `HTTP@<host>` hostbased name as before."""
    import gssapi
    import gssapi.raw as raw

    seen: dict[str, Any] = {}

    class Ctx:
        def __init__(self, *, name: Any, **_kw: Any) -> None:
            seen["name"] = name

    monkeypatch.setattr(gssapi, "SecurityContext", Ctx)
    monkeypatch.setattr(raw, "set_neg_mechs", lambda *_a: None, raising=False)
    g = gss.GssKerberos("svc-read@EXAMPLE.TEST", "srv.example.test", password="x", **kw)
    mech, _ = g._mechs()
    g._context(object(), mech)
    name = seen["name"]
    nt = {
        str(gssapi.NameType.hostbased_service): "hostbased_service",
        str(gssapi.NameType.kerberos_principal): "kerberos_principal",
    }
    assert (str(name), nt[str(name.name_type)]) == want


@pytest.mark.parametrize("which", ["ntlm", "sspi"])
def test_spnego_service(monkeypatch: pytest.MonkeyPatch, which: str) -> None:
    """[infra-S5] `ntlm.ntlm` / `ntlm.sspi` pass `service` through; default HTTP (WinRM)."""
    import spnego

    from netmon.infra.winrm import ntlm

    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(spnego, "client", lambda *a, **k: calls.append(k) or object())
    make = ntlm.ntlm if which == "ntlm" else ntlm.sspi
    args = ("u", "p", "srv.example.test") if which == "ntlm" else ("srv.example.test", "u", "p")
    make(*args)._factory()
    make(*args, service="MSSQLSvc")._factory()
    assert [c["service"] for c in calls] == ["HTTP", "MSSQLSvc"]
    assert all(c["hostname"] == "srv.example.test" for c in calls)
