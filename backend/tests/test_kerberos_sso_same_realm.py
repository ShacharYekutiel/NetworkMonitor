"""[hotfix 1.9.0.x] Kerberos SSO and the monitored servers in the same realm (the common AD case).

Production defect: with SSO Kerberos ON, a WinRM / SQL Server credential whose realm is also the
SSO realm had its `[realms]` entry (its KDCs) dropped by `kerberos_conf.compose`, while SSO's file
defines no `[realms]` and turns DNS KDC lookup off — so the realm had no KDC at all and every
login failed `realm_unknown`. A credential without any realm (no `realm`, no `user@REALM`) had
its KDCs silently dropped as well.

Fixed: the SSO realm's `[realms]` entry is written from the infra credentials' KDCs (SSO defines
none, so nothing of SSO's is overridden); SSO's `[libdefaults]` stays byte-identical; realm-less
KDCs are bound to SSO's default realm. The KDC-backed tests run the real login against a local
MIT KDC (skipped without one) and accept with a keytab only — the SSO acceptor's way."""

from __future__ import annotations

import importlib.util
import json
import os
import secrets
import subprocess
import sys
import textwrap
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from netmon import kerberos_conf as kc
from netmon.auth import kerberos_pure as kp

REPO = Path(__file__).resolve().parents[2]
BACKEND = REPO / "backend"
KDC_SH = REPO / "tests" / "sim" / "kdc" / "setup_kdc.sh"

SSO = kp.krb5_conf("EXAMPLE.NET")  # SSO's own file, alone
QUALIFY = "\n".join(kc.QUALIFY_SHORTNAME) + "\n"


def _profile(text: str) -> tuple[dict[str, list[str]], dict[str, str]]:
    """The file's `[realms]` (realm -> KDC list) and `[domain_realm]` (domain -> realm) as data,
    so the checks compare parsed values, never substrings of host names."""
    realms: dict[str, list[str]] = {}
    maps: dict[str, str] = {}
    section, current = "", None
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith(("#", ";")):
            continue
        if line.startswith("["):
            section, current = line.strip("[] "), None
            continue
        key, _, value = (x.strip() for x in line.partition("="))
        if section == "realms":
            if value == "{":
                current = key
                realms[current] = []
            elif line == "}":
                current = None
            elif current is not None and key == "kdc":
                realms[current].append(value)
        elif section == "domain_realm":
            maps[key] = value
    return realms, maps


# ---------------------------------------------------------------- pure
def test_sso_realm_gets_the_credential_kdcs_and_sso_lines_stay_identical() -> None:
    same = kc.WinrmRealm("EXAMPLE.NET", ("dc1.example.net", "dc2.example.net:88"))
    c = kc.compose(["EXAMPLE.NET"], [same])
    assert c is not None and c.warnings == () and c.winrm_realms == ("EXAMPLE.NET",)
    # SSO's [libdefaults] lines unchanged (qualify_shortname appended inside it, as for every
    # file with infra realms), then the realm with its KDCs; no [domain_realm]: it is the
    # default realm
    assert c.text == SSO + QUALIFY + "\n" + textwrap.dedent(
        """\
        [realms]
            EXAMPLE.NET = {
                kdc = dc1.example.net
                kdc = dc2.example.net:88
            }
        """
    )
    assert "[domain_realm]" not in c.text
    # SSO alone: still byte-identical to SSO's file
    assert kc.compose(["EXAMPLE.NET"], []).text == SSO  # type: ignore[union-attr]


def test_sso_realm_without_kdc_writes_nothing_and_warns() -> None:
    c = kc.compose(["EXAMPLE.NET"], [kc.WinrmRealm("EXAMPLE.NET")])
    assert c is not None and c.text == SSO
    assert c.warnings == (
        "WinRM realm EXAMPLE.NET has no KDC listed and Kerberos SSO turns DNS KDC lookup off: "
        "enter the KDC in the WinRM credential",
    )


def test_non_default_sso_realm_gets_its_mapping() -> None:
    other = kc.WinrmRealm("OTHER.NET", ("dc.other.net",))
    c = kc.compose(["EXAMPLE.NET", "OTHER.NET"], [other])
    assert c is not None and c.warnings == ()
    realms, maps = _profile(c.text)
    assert realms == {"OTHER.NET": ["dc.other.net"]}
    assert maps == {".other.net": "OTHER.NET", "other.net": "OTHER.NET"}  # never the default


def test_sso_and_other_realms_together() -> None:
    same = kc.WinrmRealm("EXAMPLE.NET", ("dc1.example.net",))
    corp = kc.WinrmRealm("CORP.EXAMPLE", ("dc1.corp.example",))
    c = kc.compose(["EXAMPLE.NET"], [same, corp])
    assert c is not None and c.warnings == ()
    assert c.text.count("[libdefaults]") == 1 and c.text.count("qualify_shortname") == 1
    realms, maps = _profile(c.text)
    assert realms == {"EXAMPLE.NET": ["dc1.example.net"], "CORP.EXAMPLE": ["dc1.corp.example"]}
    assert maps == {".corp.example": "CORP.EXAMPLE", "corp.example": "CORP.EXAMPLE"}
    assert c.winrm_realms == ("EXAMPLE.NET", "CORP.EXAMPLE")


def test_realmless_credential_kdcs_bind_to_the_sso_default_realm() -> None:
    rows = [
        {"auth": "kerberos", "username": "CORP\\svc", "kdc": ["dc1.example.net"]},
        {"auth": "kerberos", "username": "svc2", "kdc": ["dc2.example.net"]},
        {"auth": "kerberos", "username": "svc3"},  # no KDC: nothing to add (as before)
    ]
    realms, warnings = kc.realms_of(rows)
    assert warnings == []
    assert realms == [kc.WinrmRealm(kc.DEFAULT_REALM, ("dc1.example.net", "dc2.example.net"))]
    c = kc.compose(["EXAMPLE.NET"], realms)
    assert c is not None and c.warnings == ()
    assert _profile(c.text) == ({"EXAMPLE.NET": ["dc1.example.net", "dc2.example.net"]}, {})
    # merged with the same realm named explicitly by another credential
    c = kc.compose(["EXAMPLE.NET"], [*realms, kc.WinrmRealm("EXAMPLE.NET", ("dc3.example.net",))])
    assert c is not None
    assert _profile(c.text)[0] == {
        "EXAMPLE.NET": ["dc1.example.net", "dc2.example.net", "dc3.example.net"]
    }


def test_realmless_kdcs_without_sso_or_without_default_realm() -> None:
    realmless = kc.WinrmRealm(kc.DEFAULT_REALM, ("dc1.example.net",))
    # no SSO: the process's own configuration decides, nothing written for it (as before)
    assert kc.compose(None, [realmless]) is None
    c = kc.compose(None, [realmless, kc.WinrmRealm("CORP.EXAMPLE", ("dc.corp.example",))])
    assert c is not None and c.winrm_realms == ("CORP.EXAMPLE",)
    assert _profile(c.text)[0] == {"CORP.EXAMPLE": ["dc.corp.example"]}
    # SSO without a default realm: cannot be placed, said so
    c = kc.compose([""], [realmless])
    assert c is not None and c.text == kp.krb5_conf("")  # SSO's file exactly: no realm added
    assert len(c.warnings) == 1 and "no realm" in c.warnings[0]


def test_db_credentials_get_the_same(monkeypatch: pytest.MonkeyPatch) -> None:
    """The SQL Server `db` rows go through the same realms_of / compose."""
    rows = [
        {"auth": "kerberos", "username": "svc@EXAMPLE.NET", "kdc": ["dc1.example.net"]},
        {"auth": "kerberos", "username": "svc", "kdc": ["dc2.example.net"]},
    ]
    realms, _ = kc.realms_of(rows, "SQL Server")
    c = kc.compose(["EXAMPLE.NET"], kc.merge_realms(realms))
    assert c is not None and c.warnings == ()
    assert _profile(c.text)[0] == {"EXAMPLE.NET": ["dc1.example.net", "dc2.example.net"]}


def test_kdc_required_with_sso_unchanged() -> None:
    """The credential warning still asks for a KDC when none is listed (SSO active)."""
    kc.reset()
    try:
        kc._state.sso_realms = ["EXAMPLE.NET"]
        assert kc.kdc_required_with_sso({"auth": "kerberos", "realm": "EXAMPLE.NET"})
        assert not kc.kdc_required_with_sso({"auth": "kerberos", "kdc": ["dc1.example.net"]})
    finally:
        kc.reset()


# ---------------------------------------------------------------- real MIT KDC
HANDSHAKE = r"""
import json, sys
import gssapi
from netmon.infra.sql import auth
from netmon.infra.sql.client import SqlError
pw = sys.stdin.readline().rstrip("\n")
keytab, host, user = sys.argv[1:4]
try:
    p = auth.plugin(host, {"auth": "kerberos", "username": user, "password": pw}, port=1433)
    token = p.create_packet()
    # the acceptor side with a keytab only (the SSO acceptor's way), same KRB5_CONFIG
    acc = gssapi.SecurityContext(
        creds=gssapi.Credentials(usage="accept", store={"keytab": keytab}), usage="accept")
    reply = acc.step(token)
    if reply is not None and not p.complete:
        p.handle_next(reply)
    p.verify()
    out = {"ok": True, "initiator": str(acc.initiator_name)}
except SqlError as exc:
    out = {"ok": False, "reason": exc.reason}
print(json.dumps(out))
"""


@pytest.fixture(scope="module")
def kdc(tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[Path, str]]:
    if (
        sys.platform == "win32"
        or importlib.util.find_spec("gssapi") is None
        or not KDC_SH.is_file()
    ):
        pytest.skip("needs Linux, python-gssapi and tests/sim/kdc")
    from netmon.infra.winrm import gss

    if not gss.password_supported():
        pytest.skip("gssapi without the password extension")
    d = tmp_path_factory.mktemp("kdc-sso-same")
    r = subprocess.run(["bash", str(KDC_SH), "start", str(d)], capture_output=True, text=True)
    if r.returncode == 3:
        pytest.skip("krb5kdc / kdb5_util not installed")
    assert r.returncode == 0, r.stderr
    pw = secrets.token_urlsafe(18)
    r = subprocess.run(["bash", str(KDC_SH), "winrm", str(d)], input=pw + "\n",
                       capture_output=True, text=True)  # fmt: skip
    assert r.returncode == 0, r.stderr
    env = dict(os.environ, KRB5_CONFIG=str(d / "krb5.conf"), KRB5_KDC_PROFILE=str(d / "kdc.conf"))
    spn = "MSSQLSvc/sql1.example.test:1433"
    for q in (f"addprinc -randkey {spn}",
              f"ktadd -k {d}/mssql.keytab -e aes256-cts-hmac-sha1-96:normal {spn}"):  # fmt: skip
        k = subprocess.run(["/usr/sbin/kadmin.local", "-r", "EXAMPLE.TEST", "-q", q],
                           capture_output=True, text=True, env=env)  # fmt: skip
        assert k.returncode == 0, k.stderr
    yield d, pw
    subprocess.run(["bash", str(KDC_SH), "stop", str(d)], capture_output=True)


def _login(d: Path, pw: str, conf_text: str, name: str, user: str) -> dict[str, Any]:
    conf = d / f"{name}.conf"
    conf.write_text(conf_text)
    env = dict(os.environ, KRB5_CONFIG=str(conf), KRB5CCNAME=f"MEMORY:{name}")
    env.pop("KRB5_TRACE", None)
    r = subprocess.run(
        [sys.executable, "-c", HANDSHAKE, str(d / "mssql.keytab"), "sql1.example.test", user],
        input=pw + "\n", capture_output=True, text=True, env=env, cwd=BACKEND,
    )  # fmt: skip
    assert r.returncode == 0, r.stderr[-3000:]
    return dict(json.loads(r.stdout.strip().splitlines()[-1]))


def test_same_realm_login_against_the_kdc(kdc: tuple[Path, str]) -> None:
    d, pw = kdc
    port = (d / "port").read_text().strip()
    kdcs = (f"127.0.0.1:{port}",)
    # before the fix: SSO's file only (the WinRM/db entry for the SSO realm was dropped)
    before = kc.compose(["EXAMPLE.TEST"], [])
    assert before is not None
    out = _login(d, pw, before.text, "before", "svc-read@EXAMPLE.TEST")
    assert out == {"ok": False, "reason": "realm_unknown"}, out
    # after: the SSO realm carries the credential's KDCs
    after = kc.compose(["EXAMPLE.TEST"], [kc.WinrmRealm("EXAMPLE.TEST", kdcs)])
    assert after is not None and after.warnings == ()
    assert after.text.startswith(kp.krb5_conf("EXAMPLE.TEST").rstrip("\n"))
    out = _login(d, pw, after.text, "after", "svc-read@EXAMPLE.TEST")
    assert out == {"ok": True, "initiator": "svc-read@EXAMPLE.TEST"}, out


def test_realmless_credential_login_against_the_kdc(kdc: tuple[Path, str]) -> None:
    d, pw = kdc
    port = (d / "port").read_text().strip()
    realms, _ = kc.realms_of(
        [{"auth": "kerberos", "username": "svc-read", "kdc": [f"127.0.0.1:{port}"]}], "SQL Server"
    )
    comp = kc.compose(["EXAMPLE.TEST"], realms)
    assert comp is not None and comp.warnings == ()
    out = _login(d, pw, comp.text, "realmless", "svc-read")
    assert out == {"ok": True, "initiator": "svc-read@EXAMPLE.TEST"}, out
