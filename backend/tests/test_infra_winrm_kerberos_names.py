"""[infra-S6] The network lead's Kerberos short-name decision, error side
(`netmon/infra/winrm/kerberos.py`, `netmon/infra/psrp/conntest.py`):

- `spn_unknown` names the principal krb5 actually asked the KDC for (MIT's "Server … not found
  in Kerberos database"), `HTTP/<host>` (or SQL Server's `MSSQLSvc/<host>:<port>`) only when the
  text does not say; a short name kept as entered in a file without `default_realm` (MIT's
  "does not specify default realm") is `spn_unknown` too, never the back-off class `auth_failed`;
- every Kerberos text has a real Hebrew text (`message_he`), and the PSRP test's 502 carries it
  (`message_l10n.he` no longer repeats the English);
- on the KDC sim with a search domain (`LOCALDOMAIN`, as QA9's CI runner): the product's file with
  infra realms asks for `HTTP/localhost` as entered; without `qualify_shortname` krb5 >= 1.18 asks
  for `HTTP/localhost.example.test`, and the error says so."""

from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from netmon.infra.winrm import kerberos as k

HEBREW = re.compile(r"[֐-׿]")
REPO = Path(__file__).resolve().parents[2]
KDC_SH = REPO / "tests" / "sim" / "kdc" / "setup_kdc.sh"
MIT = "Major (851968): Unspecified GSS failure.  Minor code may provide more information, "


def spn(principal: str) -> str:
    """The `spn_unknown` English text for `principal` (the hint names its service class)."""
    return k.SPN_UNKNOWN.format(principal=principal, service=principal.split("/", 1)[0])


# ---------------------------------------------------------------- pure
@pytest.mark.parametrize(
    ("text", "principal"),
    [
        (MIT + "Minor (2529638919): Server HTTP/exch01.corp.test@EXAMPLE.TEST not found in "
         "Kerberos database", "HTTP/exch01.corp.test@EXAMPLE.TEST"),
        (MIT + "Minor (2529638919): Server krbtgt/CORP.TEST@EXAMPLE.TEST not found in Kerberos "
         "database", "krbtgt/CORP.TEST@EXAMPLE.TEST"),
        ("Server MSSQLSvc/sql01.corp.example:1433@CORP.EXAMPLE not found in Kerberos database",
         "MSSQLSvc/sql01.corp.example:1433@CORP.EXAMPLE"),
    ],
)  # fmt: skip
def test_spn_unknown_names_the_requested_principal(text: str, principal: str) -> None:
    for code in (k.KRB5KDC_ERR_S_PRINCIPAL_UNKNOWN, None, 100005):  # by code, or by the text
        err = k.error_of(code, text, "exch01")
        assert err.reason == "spn_unknown"
        assert err.message == spn(principal)
        assert principal in (err.message_he or "") and HEBREW.search(err.message_he or "")


def test_spn_unknown_falls_back_to_the_service_name() -> None:
    err = k.error_of(k.KRB5KDC_ERR_S_PRINCIPAL_UNKNOWN, "", "exch01.corp.example")
    assert err.message == spn("HTTP/exch01.corp.example")
    err = k.error_of(k.KRB5KDC_ERR_S_PRINCIPAL_UNKNOWN, "x", "sql01", "MSSQLSvc/sql01:1433")
    assert err.message == spn("MSSQLSvc/sql01:1433") and "e.g. MSSQLSvc/<fqdn>" in err.message
    # an unparsable (or hostile) text never reaches the message
    err = k.error_of(None, "Server a b\nc not found in Kerberos database", "srv.example")
    assert err.reason == "spn_unknown" and err.message == spn("HTTP/srv.example")
    # the client is not a server
    err = k.error_of(None, "Client nobody@EXAMPLE.TEST not found in Kerberos database", "x.y")
    assert err.reason == "auth_failed" and "nobody" not in err.message


def test_no_default_realm_with_a_short_name() -> None:
    text = MIT + "Minor (100005): Configuration file does not specify default realm"
    err = k.error_of(100005, text, "exch01")
    assert (err.reason, err.message) == ("spn_unknown", spn("HTTP/exch01"))
    # an FQDN (or no host): not this case. [infra-owner §8] the realm of the server cannot be
    # determined (cause `realm_mapping`): a configuration problem, `realm_unknown` (was
    # `auth_failed`, which counted for the authentication back-off)
    for host in ("exch01.corp.example", ""):
        err = k.error_of(100005, text, host)
        assert (err.reason, err.cause) == ("realm_unknown", "realm_mapping")
        assert err.gss and "does not specify default realm" in err.gss


def test_every_kerberos_text_has_hebrew() -> None:
    for _reason, msg in k.REASONS.values():
        assert msg in k.HE and HEBREW.search(k.HE[msg]), msg
        assert set(re.findall(r"{\w+}", msg)) == set(re.findall(r"{\w+}", k.HE[msg]))
    for code in k.REASONS:
        err = k.error_of(code, "", "srv.example")
        assert err.message_he and HEBREW.search(err.message_he)
        assert err.l10n() == {"en": err.message, "he": err.message_he}
    # the fixed texts raised outside REASONS
    for msg in ("Kerberos authentication failed", "Kerberos needs the server's DNS name",
                "the stored keytab is not valid base64",
                "the stored keytab is empty or larger than 64 KiB",
                "this gssapi cannot use a password (use a keytab)"):  # fmt: skip
        e = k.KerberosError("auth_failed", msg)
        assert e.message_he and HEBREW.search(e.message_he), msg
    with pytest.raises(k.KerberosError) as ip:
        k.spn_host("10.0.0.5", None)
    assert ip.value.message_he and HEBREW.search(ip.value.message_he)
    # a text without a Hebrew one: l10n gives the reason's own Hebrew, the English only when the
    # reason is not a Kerberos one
    e = k.KerberosError("auth_failed", "kerberos failed: GSSError")
    assert e.message_he is None and e.l10n()["he"] == k.REASON_TEXTS["auth_failed"]["he"]
    e = k.KerberosError("odd_reason", "kerberos failed: GSSError")
    assert e.l10n()["he"] == "kerberos failed: GSSError"


def test_psrp_test_error_hebrew() -> None:
    from netmon.infra.psrp import conntest as pc
    from netmon.infra.psrp.session import _psrp_error

    # a Kerberos failure keeps its Hebrew through PsrpError into the 502's details[0]
    kerr = k.error_of(k.KRB5KDC_ERR_S_PRINCIPAL_UNKNOWN,
                      "Server HTTP/ex1.corp.test@EXAMPLE.TEST not found in Kerberos database",
                      "ex1")  # fmt: skip
    perr = _psrp_error(kerr)
    assert (perr.step, perr.reason, perr.message_he) == ("auth", "spn_unknown", kerr.message_he)
    d = pc.PsrpTestError(perr.step, perr.reason, perr.message, [], perr.message_he).detail()
    assert d["message_l10n"] == {"en": kerr.message, "he": kerr.message_he}
    assert "HTTP/ex1.corp.test@EXAMPLE.TEST" in d["message_l10n"]["he"]
    # every fixed PSRP text, every reason and every step: Hebrew, never the English repeated
    for msg in pc.HE:
        he = pc.PsrpTestError("connect", "x", msg, []).detail()["message_l10n"]["he"]
        assert he != msg and HEBREW.search(he)
    for reason in pc.REASON_HE:
        he = pc.PsrpTestError("connect", reason, "some server text", []).detail()
        assert HEBREW.search(he["message_l10n"]["he"])
    for step in pc.STEPS:
        he = pc.PsrpTestError(step, "odd_reason", "boom", []).detail()["message_l10n"]["he"]
        assert HEBREW.search(he) and he.endswith("boom") and pc.STEP_HE[step] in he


# ---------------------------------------------------------------- KDC sim
GSS = r"""
import json, os, sys
from netmon import kerberos_conf as kc
from netmon.infra.winrm import gss, kerberos
mode, port, conf, host = sys.argv[1:5]
text = kc.compose(None, [kc.WinrmRealm("EXAMPLE.TEST", (f"127.0.0.1:{port}",))]).text
if mode == "unqualified":  # the file as the product wrote it before [infra-S6]
    text = "".join(x for x in text.splitlines(True) if "qualify" not in x and "FQDN" not in x)
with open(conf, "w") as f:
    f.write(text)
os.environ["KRB5_CONFIG"] = conf
ctx = gss.GssKerberos("jdoe@EXAMPLE.TEST", host, password="Kerb-pass-1")
try:
    out = {"ok": bool(ctx.step(None))}
except kerberos.KerberosError as e:
    out = {"reason": e.reason, "en": e.message, "he": e.message_he}
print(json.dumps(out))
"""


@pytest.fixture(scope="module")
def kdc(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
    if sys.platform == "win32" or importlib.util.find_spec("gssapi") is None:
        pytest.skip("needs Linux and python-gssapi")
    if not KDC_SH.is_file():
        pytest.skip("tests/sim/kdc is missing")
    import gssapi.raw

    if not hasattr(gssapi.raw, "acquire_cred_with_password"):
        pytest.skip("gssapi without the password extension")
    d = tmp_path_factory.mktemp("kdc-short")
    r = subprocess.run(["bash", str(KDC_SH), "start", str(d)], capture_output=True, text=True)
    if r.returncode == 3:
        pytest.skip("krb5kdc / kdb5_util not installed")
    assert r.returncode == 0, r.stderr
    yield d
    subprocess.run(["bash", str(KDC_SH), "stop", str(d)], capture_output=True, text=True)


def _gss(kdc: Path, tmp: Path, mode: str, host: str) -> dict[str, Any]:
    env = dict(os.environ, LOCALDOMAIN="example.test")  # the search domain of QA9's CI runner
    env.pop("KRB5_TRACE", None)
    env.pop("KRB5_CONFIG", None)
    port = (kdc / "port").read_text().strip()
    r = subprocess.run(
        [sys.executable, "-c", GSS, mode, port, str(tmp / f"{mode}-{host}.conf"), host],
        capture_output=True, text=True, env=env, cwd=str(Path(__file__).resolve().parents[1]),
    )  # fmt: skip
    assert r.returncode == 0, r.stderr
    return dict(json.loads(r.stdout.strip().splitlines()[-1]))


def test_kdc_short_name_with_a_search_domain(kdc: Path, tmp_path: Path) -> None:
    before = _gss(kdc, tmp_path, "unqualified", "localhost")
    if before.get("ok"):
        pytest.skip("this krb5 does not qualify short names (< 1.18)")
    # before: krb5 asked for a name nobody entered, and the error now says which
    want = "HTTP/localhost.example.test@EXAMPLE.TEST"
    assert before["reason"] == "spn_unknown"
    assert before["en"] == spn(want)
    assert want in before["he"] and HEBREW.search(before["he"])
    # the product's file (infra realm: qualify_shortname = ""): HTTP/localhost, as entered
    assert _gss(kdc, tmp_path, "product", "localhost") == {"ok": True}
    # a short name the KDC does not know: spn_unknown (not the back-off class auth_failed)
    miss = _gss(kdc, tmp_path, "product", "exch01")
    assert miss["reason"] == "spn_unknown"
    assert miss["en"] == spn("HTTP/exch01")
    # an FQDN the KDC does not know: MIT names it, realm included
    miss = _gss(kdc, tmp_path, "product", "exch01.example.test")
    assert miss["reason"] == "spn_unknown"
    assert miss["en"] == spn("HTTP/exch01.example.test@EXAMPLE.TEST")
