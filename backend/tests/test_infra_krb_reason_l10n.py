"""[infra-S6] DEFECT_KRB_SPN_HE (QA i35): the PSRP test's `502 psrp_error`
`details[0].message_l10n.he` is the Kerberos reason's own Hebrew text (api.md § [infra-S6]), never
the step's Hebrew with the English detail after it, on the real path: the GSS failure becomes a
`KerberosError` in `gss.py`, a `WsmanError` in the WS-Man handshake (`wsman._step`), a `PsrpError`
(`psrp.session._psrp_error`) and the 502 (`psrp.conntest.PsrpTestError`).

- `spn_unknown` names the principal in both languages and adds the network lead's hint: the KDC
  knows a server's service principal under its FQDN only, so the device is entered by its FQDN
  (`e.g. HTTP/<fqdn>`; the UI's `krb.fqdnHint` wording);
- every Kerberos reason has its own en and he text (`kerberos.REASON_TEXTS`), used when a message
  has no Hebrew of its own (a refusal before any ticket is asked for);
- no password, keytab or ticket bytes reach a message."""

from __future__ import annotations

import asyncio
import base64
import json
import re
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.infra.psrp import conntest as pc
from netmon.infra.psrp.session import _psrp_error
from netmon.infra.winrm import auth as wauth
from netmon.infra.winrm import kerberos as k
from netmon.infra.winrm import wsman
from tests.conftest import make_device, requires_db

HEBREW = re.compile(r"[֐-׿]")
LATIN_WORD = re.compile(r"\b[a-z]{4,}\b")  # an English word (lower case) in a Hebrew text
PW = "krb-l10n-pw-for-tests-only"  # test credential, never a real one
KEYTAB = base64.b64encode(b"KEYTAB-MARKER-for-tests-only").decode()
TICKET = "TICKET-MARKER-for-tests-only"
SECRETS = (PW, KEYTAB, TICKET)
MIT = (
    "Major (851968): Unspecified GSS failure.  Minor code may provide more information, Minor "
    "(2529638919): Server HTTP/qa-exse-01@EXAMPLE.TEST not found in Kerberos database"
)
STEP_PREFIX = "שלב "  # the step fallback of psrp.conntest.hebrew ("שלב <step> נכשל: <English>")
# every reason a Kerberos initiator can give (REASONS, the fixed texts, the AuthRefused ones)
KERBEROS_REASONS = {r for r, _ in k.REASONS.values()} | {
    "ip_address_kerberos",
    "kdc_required_with_sso",
    "kerberos_not_installed",
    "password_extension_missing",
}


def _hebrew_only(he: str, *allowed: str) -> None:
    """Hebrew, and no English sentence in it (product words / the principal allowed)."""
    assert HEBREW.search(he), he
    rest = he
    for a in (*allowed, "keytab", "gssapi", "base64", "runspace", "fqdn", "http"):
        rest = re.sub(re.escape(a), "", rest, flags=re.IGNORECASE)
    assert not LATIN_WORD.search(rest), he


# ---------------------------------------------------------------- spn_unknown
def test_spn_unknown_text_names_the_principal_and_the_fqdn_hint() -> None:
    err = k.error_of(k.KRB5KDC_ERR_S_PRINCIPAL_UNKNOWN, MIT, "qa-exse-01")
    assert err.reason == "spn_unknown"
    en, he = err.l10n()["en"], err.l10n()["he"]
    assert en.startswith("the KDC does not know the service principal HTTP/qa-exse-01@EXAMPLE.TEST")
    assert "full DNS name (FQDN) only" in en
    assert "register the device by its full DNS name (FQDN), e.g. HTTP/<fqdn>" in en
    # the reason's own Hebrew: the principal, the hint, never the step text or the English
    assert "HTTP/qa-exse-01@EXAMPLE.TEST" in he and "HTTP/<fqdn>" in he
    assert "רשמו את ההתקן לפי שם ה-DNS המלא שלו (FQDN)" in he  # infra.he.json krb.fqdnHint
    assert not he.startswith(STEP_PREFIX) and "the KDC does not know" not in he
    _hebrew_only(he, "HTTP/qa-exse-01@EXAMPLE.TEST", "HTTP/<fqdn>", "KDC", "DNS", "FQDN")
    # SQL Server's principal: the hint names its service class
    sql = k.error_of(k.KRB5KDC_ERR_S_PRINCIPAL_UNKNOWN, "", "sql01", "MSSQLSvc/sql01:1433")
    assert "e.g. MSSQLSvc/<fqdn>" in sql.message and "MSSQLSvc/<fqdn>" in (sql.message_he or "")


def test_ui_hint_wording_matches() -> None:
    """The API's hint says what the UI's `krb.fqdnHint` says (en / he)."""
    from pathlib import Path

    loc = Path(__file__).resolve().parents[2] / "frontend" / "src" / "i18n" / "locales"
    if not loc.is_dir():
        pytest.skip("frontend locales not in this checkout")
    for lang, phrase in (
        ("en", "register the device by its full DNS name (FQDN)"),
        ("he", "רשמו את ההתקן לפי שם ה-DNS המלא שלו (FQDN)"),
    ):
        ui = json.loads((loc / f"infra.{lang}.json").read_text(encoding="utf-8"))["krb"]["fqdnHint"]
        assert phrase in ui, (lang, ui)
        api = k.error_of(k.KRB5KDC_ERR_S_PRINCIPAL_UNKNOWN, MIT, "qa-exse-01").l10n()[lang]
        assert phrase in api, (lang, api)
        assert phrase in k.REASON_TEXTS["spn_unknown"][lang]


# ---------------------------------------------------------------- every reason
def test_every_kerberos_reason_has_both_texts() -> None:
    assert set(k.REASON_TEXTS) >= KERBEROS_REASONS
    for reason in KERBEROS_REASONS:
        t = k.REASON_TEXTS[reason]
        assert set(t) == {"en", "he"} and t["en"] and t["he"], reason
        assert not HEBREW.search(t["en"]), reason
        assert HEBREW.search(t["he"]) and t["he"] != t["en"], reason
        assert k.reason_he(reason) == t["he"]
    assert k.reason_he("not_a_kerberos_reason") is None


@pytest.mark.parametrize("reason", sorted(KERBEROS_REASONS))
def test_psrp_502_hebrew_is_the_reasons_own(reason: str) -> None:
    """A Kerberos reason without a Hebrew message of its own (an English detail only): the 502's
    `he` is the reason's own text, never "שלב האימות נכשל: <English>"."""
    d = pc.PsrpTestError("auth", reason, "some English detail", []).detail()
    he = d["message_l10n"]["he"]
    assert not he.startswith(STEP_PREFIX) and "some English detail" not in he, he
    assert HEBREW.search(he)
    assert d["message_l10n"]["en"] == "some English detail"


@pytest.mark.parametrize("code", sorted(k.REASONS))
def test_every_reason_code_through_the_handshake(code: int) -> None:
    """The real chain: GSS → KerberosError → WsmanError (handshake) → PsrpError → 502."""
    kerr = k.error_of(code, MIT if code == k.KRB5KDC_ERR_S_PRINCIPAL_UNKNOWN else "", "qa-exse-01")
    detail = _through_wsman(kerr)
    assert detail["reason"] == kerr.reason and detail["step"] == "auth"
    assert detail["message_l10n"] == {"en": kerr.message, "he": kerr.message_he}
    assert not detail["message_l10n"]["he"].startswith(STEP_PREFIX)


def _through_wsman(kerr: k.KerberosError) -> dict[str, Any]:
    class Conn:
        async def step(self, token: bytes | None) -> bytes:
            raise kerr

    client = wsman.WsmanClient(None, "https://qa-exse-01/wsman", None, conn=Conn())  # type: ignore[arg-type]

    with pytest.raises(wsman.WsmanError) as w:
        asyncio.run(client._step(None))  # noqa: SLF001 - the handshake's own step
    assert w.value.reason == kerr.reason and w.value.message_he == kerr.message_he
    perr = _psrp_error(w.value)
    return pc.PsrpTestError(perr.step, perr.reason, perr.message, [], perr.message_he).detail()


def test_ip_address_refusal_keeps_its_hebrew() -> None:
    """`ip_address_kerberos` is refused before any ticket (`AuthRefused`): its Hebrew too."""
    secret = {"auth": "kerberos", "username": "jdoe@EXAMPLE.TEST", "password": PW}
    with pytest.raises(wauth.AuthRefused) as e:
        wauth.plan(secret, "10.0.0.5", wauth.Policy(), ident="t")
    assert e.value.reason == "ip_address_kerberos" and e.value.message_he
    perr = _psrp_error(e.value)
    d = pc.PsrpTestError(perr.step, perr.reason, perr.message, [], perr.message_he).detail()
    assert d["message_l10n"]["he"] == e.value.message_he and HEBREW.search(e.value.message_he)


# ---------------------------------------------------------------- no secrets
def test_no_secret_in_any_kerberos_message() -> None:
    hostile = f"{MIT} password={PW} keytab={KEYTAB} ticket={TICKET}"
    for code in k.REASONS:
        for t in (hostile, ""):
            err = k.error_of(code, t, "qa-exse-01")
            blob = json.dumps(err.l10n(), ensure_ascii=False)
            assert not any(s in blob for s in SECRETS), (code, blob)
    # the parser takes a principal, never free text: a secret that looks like one is not taken
    err = k.error_of(None, f"Server HTTP/x {PW} not found in Kerberos database", "srv.example")
    assert PW not in json.dumps(err.l10n()) and "HTTP/srv.example" in err.message
    for t in k.REASON_TEXTS.values():
        assert not any(s in json.dumps(t) for s in SECRETS)


# ---------------------------------------------------------------- API (the i35 repro)
@pytest.fixture
async def infra(rt: Any, admin: httpx.AsyncClient) -> AsyncIterator[httpx.AsyncClient]:
    rt.features.values["infra_applications"] = True
    rt.features.values["infra_mgmt_cmdlets"] = True
    try:
        yield admin
    finally:
        rt.features.values.pop("infra_applications", None)
        rt.features.values.pop("infra_mgmt_cmdlets", None)


@requires_db
async def test_api_psrp_short_name_spn_unknown(
    rt: Any, infra: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`POST /api/connection-profiles/test` kind `psrp`, the member entered by a short name:
    `502 psrp_error`, step `auth`, reason `spn_unknown`, `message_l10n` = the reason's own text
    in both languages (the principal and the FQDN hint), no secret in the answer."""
    from netmon.infra.probe import tcp
    from netmon.infra.psrp import client as psrp_client
    from netmon.infra.psrp import session as psession

    monkeypatch.setattr(psrp_client, "installed", lambda: True)

    async def addresses(host: str, port: int, **kw: Any) -> list[str]:
        return ["127.0.0.1"]

    monkeypatch.setattr(tcp, "addresses", addresses)
    asked: list[str] = []

    async def open_pass(self: Any, servers: list[Any]) -> None:
        # what the WS-Man handshake raises when gss.py's first token fails with MIT's text
        host = servers[0].host
        asked.append(host)
        kerr = k.error_of(
            None,
            f"Minor (2529638919): Server HTTP/{host}@EXAMPLE.TEST not found in Kerberos database",
            host,
        )
        raise wsman.WsmanError(
            "error", kerr.message, reason=kerr.reason, message_he=kerr.message_he
        )

    monkeypatch.setattr(psession.PsrpSession, "open_pass", open_pass)
    org = await make_device(infra, name="org-krb-he")
    ex = await make_device(infra, name="QA-EXSE-01", host="qa-exse-01")
    r = await infra.put(
        f"/api/devices/{org['id']}/node-credentials/psrp",
        json={"credentials": {"username": "reader@example.test", "password": PW,
                              "realm": "EXAMPLE.TEST"}},
    )  # fmt: skip
    assert r.status_code == 200, r.text
    async with rt.sessionmaker() as s:
        await s.execute(
            text(
                "INSERT INTO infra_relations (from_device_id, kind, to_device_id, source) "
                "VALUES (:s, 'member_of', :o, 'ldap')"
            ),
            {"s": ex["id"], "o": org["id"]},
        )
        await s.commit()
    r = await infra.post(
        "/api/connection-profiles/test", json={"kind": "psrp", "device_id": org["id"]}
    )
    assert r.status_code == 502, r.text
    assert asked == ["qa-exse-01"]
    assert PW not in r.text
    err = r.json()["error"]
    assert err["code"] == "psrp_error"
    d = err["details"][0]
    assert (d["step"], d["reason"]) == ("auth", "spn_unknown")
    en, he = d["message_l10n"]["en"], d["message_l10n"]["he"]
    principal = "HTTP/qa-exse-01@EXAMPLE.TEST"
    assert en.startswith(f"the KDC does not know the service principal {principal}. ")
    assert "register the device by its full DNS name (FQDN), e.g. HTTP/<fqdn>" in en
    assert principal in he and "רשמו את ההתקן לפי שם ה-DNS המלא שלו (FQDN)" in he
    assert not he.startswith(STEP_PREFIX) and "the KDC does not know" not in he
    assert he == k.HE[k.SPN_UNKNOWN].format(principal=principal, service="HTTP")
