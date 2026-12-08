"""[infra-owner §8] SQL Server (and WinRM) Kerberos diagnosability: a GSS failure is no longer
collapsed to "Kerberos authentication failed". MIT's own major / minor text is kept, sanitised
(no password, no ticket bytes; principal names and realms kept), in the connection test's step
detail, the 502's `kerberos` (api.md `KerberosFailure`) and the log; the common causes are
classified with their own en / he text (`kerberos.CAUSE_TEXTS`, `message_l10n`). The failing
step's `ms` is measured (it was always 0). The SPN carries the realm (`auth.spn_name`).

Fake gssapi exceptions carry the major / minor codes, as python-gssapi's `GSSError` does."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from typing import Any

import pytest

from netmon.infra.sql import auth, conntest
from netmon.infra.sql import session as S
from netmon.infra.sql.client import SqlError
from netmon.infra.winrm import auth as wauth
from netmon.infra.winrm import conntest as wconntest
from netmon.infra.winrm import gss, kerberos, ntlm, wsman

gssapi_exceptions = pytest.importorskip("gssapi.exceptions")

HEBREW = re.compile(r"[֐-׿]")
PW = "Sql-krb-diag-pw-for-tests-only"  # test credential, never a real one
TICKET = "YIIFxQYJKoZIhvcSAQICAQBuggW0MIIFsKADAgEFoQMCAQ6iBwMFACAAAACjggSIYYIEhDCCBICgAwIBBaEM"
MAJOR = 851968  # GSS_S_FAILURE
UNSPEC = "Major (851968): Unspecified GSS failure.  Minor code may provide more information"


class FakeGssError(gssapi_exceptions.GSSError):  # type: ignore[misc]
    """A GSSError with fixed codes and MIT's text (no gss_display_status call)."""

    def __init__(self, maj: int, minor: int, text: str) -> None:
        Exception.__init__(self, text)
        self.maj_code, self.min_code, self._text = maj, minor, text

    def __str__(self) -> str:
        return f"{UNSPEC}, Minor ({self.min_code}): {self._text}"


def _u32(code: int) -> int:
    return code + 2**32 if code < 0 else code


SPN = "MSSQLSvc/sql22-spsen1.mnidom.net:1433@MNIDOM.NET"
# (minor code, MIT text, cause, SQL reason): mech-local minors (SPNEGO) decided by the text
CASES = [
    (_u32(kerberos.KRB5_KDC_UNREACH), "Cannot contact any KDC for realm 'MNIDOM.NET'",
     "kdc_unreachable", "kdc_unreachable"),
    (100001, "Cannot find KDC for realm \"MNIDOM.NET\"", "realm_unknown", "realm_unknown"),
    (100002, "Client 'user@MNIDOM.NET' not found in Kerberos database", "client_unknown",
     "login_failed"),
    (100003, "Preauthentication failed", "preauth_failed", "login_failed"),
    (100004, f"Server {SPN} not found in Kerberos database", "spn_unknown", "spn_unknown"),
    (_u32(kerberos.KRB5KRB_AP_ERR_SKEW), "Clock skew too great", "clock_skew", "clock_skew"),
    (100006, "KDC has no support for encryption type", "etype_unsupported", "login_failed"),
    (100005, "Configuration file does not specify default realm", "realm_mapping",
     "realm_unknown"),
    (100007, "Something nobody classified", "unclassified", "login_failed"),
]  # fmt: skip


def _gss_ctx(exc: Exception) -> gss.GssKerberos:
    g = gss.GssKerberos("user@MNIDOM.NET", "sql22-spsen1.mnidom.net", password=PW, spn=SPN)

    def first() -> bytes:
        raise exc

    g._first_token = first  # type: ignore[method-assign]  # noqa: SLF001
    return g


@pytest.mark.parametrize(("minor", "text", "cause", "reason"), CASES)
def test_gss_failure_is_classified_and_kept(minor: int, text: str, cause: str, reason: str) -> None:
    # the password and ticket-like bytes in MIT's text are cut
    exc = FakeGssError(MAJOR, minor, f"{text} [{PW}] {TICKET}")
    a = auth.TdsAuth(_gss_ctx(exc), "kerberos", mutual=True)
    with pytest.raises(SqlError) as e:
        a.create_packet()
    err = e.value
    assert (err.step, err.reason) == ("login", reason)
    krb = err.kerberos
    assert krb is not None and krb["cause"] == cause
    gss_t = str(krb["gss"])
    assert "851968" in gss_t and str(minor) in gss_t and text in gss_t
    l10n = krb["message_l10n"]
    assert set(l10n) == {"en", "he"} and l10n["en"] and HEBREW.search(l10n["he"])
    blob = json.dumps({"m": err.message, "k": krb}, ensure_ascii=False)
    assert PW not in blob and TICKET not in blob
    # the collection's text keeps MIT's text too
    assert text in S.error_text(err)


def test_spn_unknown_names_the_principal_in_both_languages() -> None:
    exc = FakeGssError(MAJOR, 100004, f"Server {SPN} not found in Kerberos database")
    with pytest.raises(SqlError) as e:
        auth.TdsAuth(_gss_ctx(exc), "kerberos", mutual=True).create_packet()
    l10n = e.value.kerberos["message_l10n"]  # type: ignore[index]
    assert SPN in l10n["en"] and SPN in l10n["he"] and "MSSQLSvc/<fqdn>" in l10n["en"]


def test_every_cause_has_en_and_he() -> None:
    for cause, t in kerberos.CAUSE_TEXTS.items():
        assert t["en"] and HEBREW.search(t["he"]), cause
    for cause, (reason, msg) in kerberos.CAUSES.items():
        assert cause in kerberos.CAUSE_TEXTS and msg in kerberos.HE, cause
        assert reason in conntest.REASONS or reason == "auth_failed", cause


def test_gss_text_sanitiser() -> None:
    t = kerberos.gss_text(f"a\x00b\n\n c  {PW} {TICKET} user@MNIDOM.NET", (PW,))
    assert t == "a b c *** ? user@MNIDOM.NET"
    assert kerberos.gss_text("", ()) is None
    assert len(kerberos.gss_text("x" * 50 + " " + "y " * 400) or "") == kerberos.GSS_MAX
    # a DNS label (≤ 63 characters) is not cut as ticket bytes
    label = "a" * 63
    assert label in (kerberos.gss_text(f"Server MSSQLSvc/{label}.example:1433") or "")


def test_sspi_and_library_errors_keep_their_text() -> None:
    """A pyspnego / SSPI error (not a GSSError): its own text, sanitised, and classified as
    MIT's text where it matches; NTLM keeps it in the message only (no Kerberos field)."""

    class Ctx:
        complete = False

        def __init__(self, exc: Exception) -> None:
            self.exc = exc

        def step(self, _t: Any) -> bytes:
            raise self.exc

        def secrets(self) -> tuple[str, ...]:
            return (PW,)

    with pytest.raises(SqlError) as e:
        auth.TdsAuth(Ctx(RuntimeError(f"Clock skew too great {PW}")), "kerberos",
                     mutual=False).create_packet()  # fmt: skip
    assert e.value.reason == "clock_skew" and e.value.kerberos["cause"] == "clock_skew"  # type: ignore[index]
    assert PW not in json.dumps(e.value.kerberos)
    with pytest.raises(SqlError) as e2:
        auth.TdsAuth(Ctx(RuntimeError(f"odd {PW}")), "kerberos", mutual=False).create_packet()
    k2 = e2.value.kerberos
    assert e2.value.reason == "login_failed" and k2 is not None
    assert k2["cause"] == "unclassified" and "RuntimeError: odd ***" == k2["gss"]
    with pytest.raises(SqlError) as e3:
        auth.TdsAuth(Ctx(RuntimeError(f"bad {PW}")), "ntlm", mutual=False).create_packet()
    assert e3.value.kerberos is None and "RuntimeError: bad ***" in e3.value.message


def test_spn_name_carries_the_realm() -> None:
    assert auth.spn_name("sql22-spsen1.mnidom.net", 1433, "user@MNIDOM.NET") == SPN
    assert (
        auth.spn_name("mnidom.net", 1433, "u@MNIDOM.NET") == "MSSQLSvc/mnidom.net:1433@MNIDOM.NET"
    )
    # another DNS domain, or no client realm: host-based (krb5's [domain_realm] / referrals)
    assert (
        auth.spn_name("sql1.other.example", 1433, "u@MNIDOM.NET")
        == "MSSQLSvc/sql1.other.example:1433"
    )
    assert auth.spn_name("xmnidom.net", 1433, "u@MNIDOM.NET") == "MSSQLSvc/xmnidom.net:1433"
    assert auth.spn_name("sql1.mnidom.net", 1500, "u") == "MSSQLSvc/sql1.mnidom.net:1500"


def test_plugin_uses_the_realm_qualified_spn(monkeypatch: pytest.MonkeyPatch) -> None:
    """The owner's profile: user@MNIDOM.NET, the AG node by its FQDN, port 1433."""
    monkeypatch.setattr(ntlm, "sspi_available", lambda: False)
    monkeypatch.setattr(gss, "available", lambda: (True, None))
    seen: dict[str, Any] = {}

    class Fake:
        def __init__(self, principal: str, spn_host: str, **kw: Any) -> None:
            seen.update(principal=principal, **kw)

    monkeypatch.setattr(gss, "GssKerberos", Fake)
    secret = {"auth": "kerberos", "username": "user@MNIDOM.NET", "password": PW}
    auth.plugin("sql22-spsen1.mnidom.net", secret, port=1433)
    assert (seen["principal"], seen["spn"]) == ("user@MNIDOM.NET", SPN)


# ---------------------------------------------------------------- the connection tests
async def test_sql_conntest_step_detail_ms_l10n_and_log(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(conntest.client, "load", lambda: None)
    monkeypatch.setattr(conntest, "check_policy", lambda _p: None)
    monkeypatch.setattr(S, "login_params", lambda *a, **k: None)

    async def resolve(host: str, s: Any, limits: Any) -> S.Target:
        return S.Target(host, 1433, None, ["192.0.2.10"])

    exc = FakeGssError(MAJOR, 100005, "Configuration file does not specify default realm")

    async def open_conn(host: str, s: Any, limits: Any, target: Any = None) -> Any:
        await asyncio.sleep(0.03)  # the login's time
        with pytest.raises(SqlError) as e:
            auth.TdsAuth(_gss_ctx(exc), "kerberos", mutual=True).create_packet()
        raise e.value

    monkeypatch.setattr(S, "resolve_target", resolve)
    monkeypatch.setattr(S, "open_connection", open_conn)
    secret = {"auth": "kerberos", "username": "user@MNIDOM.NET", "password": PW}
    with caplog.at_level(logging.WARNING, logger="netmon.infra.sql"):
        t0 = time.monotonic()
        ok, body = await conntest.run("sql22-spsen1.mnidom.net", secret, S.SqlLimits())
        assert time.monotonic() - t0 >= 0.03
    assert ok is False and (body["step"], body["reason"]) == ("login", "realm_unknown")
    login = next(x for x in body["steps"] if x["step"] == "login")
    assert "does not specify default realm" in login["detail"] and "100005" in login["detail"]
    assert login["ms"] >= 25  # measured, no longer a fixed 0
    assert body["kerberos"]["cause"] == "realm_mapping"
    assert body["message_l10n"] == body["kerberos"]["message_l10n"]
    assert HEBREW.search(body["message_l10n"]["he"])
    logged = "\n".join(r.getMessage() for r in caplog.records)
    assert "failed at login" in logged and "realm_mapping" in logged
    assert "does not specify default realm" in logged
    assert PW not in logged and PW not in json.dumps(body)


async def test_winrm_conntest_keeps_the_gss_text(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """WinRM: the same `kerberos` field, step detail and log line (error_of was collapsing
    an unclassified failure to the generic text there too)."""
    from netmon.infra.winrm import session as wsession

    monkeypatch.setattr(wauth, "plan", lambda *a, **k: None)

    async def getaddrinfo(*_a: Any, **_k: Any) -> list[Any]:
        return [(0, 0, 0, "", ("192.0.2.20", 5986))]

    class W:
        def close(self) -> None: ...

    async def open_checked(host: str, port: int) -> tuple[None, W]:
        return None, W()

    async def peer(host: str, port: int) -> bytes:
        return b"cert"

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(wconntest, "open_checked_connection", open_checked)
    monkeypatch.setattr(wconntest, "_peer_certificate", peer)
    kerr = kerberos.error_of(
        None, f"{UNSPEC}, Minor (100009): Something odd [{PW}]", "srv.mnidom.net", secrets=(PW,)
    )

    class Client:
        async def identify(self, _limits: Any) -> dict[str, Any]:
            raise wsman.WsmanError(
                "auth_failed", kerr.message, reason=kerr.reason, message_he=kerr.message_he,
                kerberos=kerr.details(),
            )  # fmt: skip

    async def sopen(self: Any, device: Any, secret: Any) -> None:
        self.client = Client()

    async def sclose(self: Any) -> None: ...

    monkeypatch.setattr(wsession.WinrmSession, "open", sopen)
    monkeypatch.setattr(wsession.WinrmSession, "close", sclose)
    secret = {"auth": "kerberos", "username": "user@MNIDOM.NET", "password": PW}
    with caplog.at_level(logging.WARNING, logger="netmon.infra.winrm"):
        ok, body = await wconntest.run("srv.mnidom.net", secret, wauth.Policy())
    assert ok is False and (body["step"], body["reason"]) == ("auth", "auth_failed")
    step = next(x for x in body["steps"] if x["step"] == "auth")
    assert "Something odd [***]" in step["detail"] and "100009" in step["detail"]
    assert body["kerberos"]["cause"] == "unclassified"
    assert body["message_l10n"] == kerberos.CAUSE_TEXTS["unclassified"]
    logged = "\n".join(r.getMessage() for r in caplog.records)
    assert "failed at auth" in logged and "Something odd" in logged and PW not in logged
    assert PW not in json.dumps(body)


async def test_winrm_connauth_library_errors() -> None:
    """WinRM's `ConnAuth`: a pyspnego / SSPI error keeps its text (password cut); Kerberos
    through SSPI is classified as MIT's text; NTLM keeps it in the message (no GSS field)."""

    class Ctx:
        complete = False

        def __init__(self, exc: Exception) -> None:
            self.exc = exc

        def step(self, _t: Any) -> bytes:
            raise self.exc

        def secrets(self) -> tuple[str, ...]:
            return (PW,)

    with pytest.raises(kerberos.KerberosError) as e:
        await wauth.ConnAuth(Ctx(RuntimeError(f"Clock skew too great {PW}"))).step(None)
    assert (e.value.reason, e.value.cause) == ("clock_skew", "clock_skew")
    assert e.value.gss == "RuntimeError: Clock skew too great ***"
    with pytest.raises(kerberos.KerberosError) as e2:
        await wauth.ConnAuth(Ctx(RuntimeError(f"odd {PW}")), mechanism="ntlm").step(None)
    assert e2.value.details() is None and "RuntimeError: odd ***" in e2.value.message
