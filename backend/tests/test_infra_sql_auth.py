"""[infra-S5] S5-03 authentication plugins of the TDS login (architecture § IT.10.4): the
credential's method decides (no fallback); NTLM refused while `infra_ntlm_allowed` is OFF with
nothing sent; `service_identity` only on native Windows; Kerberos SPN `MSSQLSvc/<host>:<port>`
through S3's gssapi initiator with mutual authentication (a real MIT KDC: skipped without one);
failures carry reasons, a refused account is `login_failed` (back-off), never the password.
The TDS stub's SSPI token path (S5-Q0, later) adds the end-to-end login per method."""

from __future__ import annotations

import importlib.util
import json
import os
import secrets
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from netmon.infra.collector.interface import DeviceRef, ExecCtx
from netmon.infra.sql import auth, client
from netmon.infra.sql import session as S
from netmon.infra.sql.client import SqlError
from netmon.infra.winrm import gss, kerberos, ntlm
from netmon.util import egress

REPO = Path(__file__).resolve().parents[2]
BACKEND = REPO / "backend"
KDC_SH = REPO / "tests" / "sim" / "kdc" / "setup_kdc.sh"


def _sec(method: str, **kw: Any) -> dict[str, Any]:
    return {"auth": method, "username": "svc-read", "password": "pw-ABC-123", **kw}


# ------------------------------------------------------------------ method selection
def test_sql_login_has_no_plugin() -> None:
    assert auth.plugin("sql1.example.test", _sec("sql"), port=1433) is None
    p = S.login_params("sql1.example.test", _sec("sql"), S.SqlLimits(), 1433)
    assert (p.auth, p.username, p.password) == (None, "svc-read", "pw-ABC-123")


def test_ntlm_off_refused_nothing_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    made: list[Any] = []
    monkeypatch.setattr(ntlm, "ntlm", lambda *a, **k: made.append((a, k)))
    with pytest.raises(SqlError) as e:
        auth.plugin("sql1.example.test", _sec("ntlm"), port=1433, ntlm_allowed=False)
    assert (e.value.step, e.value.reason) == ("login", "ntlm_disabled")
    assert "infra_ntlm_allowed" in e.value.message and made == []


def test_ntlm_on_uses_mssqlsvc(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    def fake(user: str, pw: str, host: str, service: str = "HTTP") -> Any:
        seen.update(user=user, host=host, service=service)
        return object()

    monkeypatch.setattr(ntlm, "ntlm", fake)
    p = auth.plugin("sql1.example.test", _sec("ntlm"), port=1433, ntlm_allowed=True)
    assert isinstance(p, auth.TdsAuth) and p.mechanism == "ntlm" and p.mutual is False
    assert seen == {"user": "svc-read", "host": "sql1.example.test", "service": "MSSQLSvc"}
    # the protection comes from the installation's settings (ExecCtx), default-deny
    assert S.SqlLimits.of(ExecCtx()).ntlm_allowed is False
    assert S.SqlLimits.of(ExecCtx(winrm_ntlm_allowed=True)).ntlm_allowed is True


async def test_ntlm_off_through_the_session_connects_nothing(tds_sim: Any) -> None:
    egress.override_loopback(True)
    try:
        s = S.SqlSession()
        await s.open(
            DeviceRef(1, "x", tds_sim.host),
            {**_sec("ntlm"), "port": tds_sim.port, "encrypt": "mandatory",
             "verify_tls": False, "pinned_sha256": tds_sim.cert_sha256},
        )  # fmt: skip
        with pytest.raises(SqlError) as e:
            await s.connect(ExecCtx())
        assert e.value.reason == "ntlm_disabled"
        assert tds_sim.entries() == []
    finally:
        egress.override_loopback(None)


def test_service_identity_only_native_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ntlm, "sspi_available", lambda: False)
    with pytest.raises(SqlError) as e:
        auth.plugin("sql1.example.test", {"auth": "service_identity"}, port=1433)
    assert e.value.reason == "not_available_here"
    seen: dict[str, Any] = {}
    monkeypatch.setattr(ntlm, "sspi_available", lambda: True)
    monkeypatch.setattr(
        ntlm, "sspi", lambda host, user=None, pw=None, service="HTTP": seen.update(
            host=host, user=user, service=service) or object()
    )  # fmt: skip
    p = auth.plugin("SQL1.example.test", {"auth": "service_identity"}, port=1500)
    assert p is not None and p.mechanism == "service_identity"
    assert seen == {"host": "sql1.example.test:1500", "user": None, "service": "MSSQLSvc"}


def test_kerberos_spn_and_refusals(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ntlm, "sspi_available", lambda: False)
    captured: dict[str, Any] = {}

    class Fake:
        def __init__(self, principal: str, spn_host: str, **kw: Any) -> None:
            captured.update(principal=principal, spn_host=spn_host, **kw)

    monkeypatch.setattr(gss, "available", lambda: (True, None))
    monkeypatch.setattr(gss, "GssKerberos", Fake)
    p = auth.plugin("sql1.example.test", _sec("kerberos", realm="example.test"), port=1433)
    assert p is not None and p.mutual is True
    # [infra-owner §8] the SPN carries the client realm (the host is in its DNS domain)
    assert captured["spn"] == "MSSQLSvc/sql1.example.test:1433@EXAMPLE.TEST"
    assert captured["principal"] == "svc-read@EXAMPLE.TEST"
    assert captured["password"] == "pw-ABC-123"
    # spn_host from the credential
    auth.plugin("10.0.0.5", _sec("kerberos", spn_host="sqlvnn.example.test"), port=1500)
    assert captured["spn"] == "MSSQLSvc/sqlvnn.example.test:1500"
    # an IP address cannot be a Kerberos SPN host
    with pytest.raises(SqlError) as e:
        auth.plugin("10.0.0.5", _sec("kerberos"), port=1433)
    assert e.value.reason == "ip_address_kerberos"
    # gssapi missing → not installed, never another method
    monkeypatch.setattr(gss, "available", lambda: (False, "gssapi_missing"))
    with pytest.raises(SqlError) as e2:
        auth.plugin("sql1.example.test", _sec("kerberos"), port=1433)
    assert e2.value.reason == "kerberos_not_installed"
    with pytest.raises(SqlError) as e3:
        auth.plugin("sql1.example.test", {"auth": "kerberos", "username": "u"}, port=1433)
    assert e3.value.reason == "no_credentials"
    with pytest.raises(SqlError):
        auth.plugin("h", {"auth": "basic"}, port=1433)


def test_tds_auth_errors_and_mutual() -> None:
    class Ctx:
        def __init__(self, exc: Exception | None = None, complete: bool = True) -> None:
            self.exc, self.complete, self.reset_called = exc, complete, False

        def step(self, _tok: Any) -> bytes:
            if self.exc:
                raise self.exc
            return b"tok"

        def reset(self) -> None:
            self.reset_called = True

    a = auth.TdsAuth(Ctx(), "kerberos", mutual=True)
    assert a.create_packet() == b"tok" and a.handle_next(b"x") == b"tok"
    a.verify()
    a.close()
    for exc, reason in (
        (kerberos.KerberosError("auth_failed", "the password or keytab was not accepted"),
         "login_failed"),
        (kerberos.KerberosError("clock_skew", "clocks differ"), "clock_skew"),
        (RuntimeError("pw-ABC-123 leaked?"), "login_failed"),
    ):  # fmt: skip
        with pytest.raises(SqlError) as e:
            auth.TdsAuth(Ctx(exc), "kerberos", mutual=True).create_packet()
        assert e.value.reason == reason and "pw-ABC-123" not in e.value.message
    with pytest.raises(SqlError) as e2:
        auth.TdsAuth(Ctx(complete=False), "kerberos", mutual=True).verify()
    assert "mutual" in e2.value.message
    auth.TdsAuth(Ctx(complete=False), "ntlm", mutual=False).verify()  # NTLM: no mutual step


def test_pytds_seam_shape() -> None:
    """Our plugin is what pytds's `AuthProtocol` asks for (the seam DevOps named)."""
    client.load()
    from pytds.tds_base import AuthProtocol

    for name in ("create_packet", "handle_next", "close"):
        assert hasattr(AuthProtocol, name) and hasattr(auth.TdsAuth, name)


# ------------------------------------------------------------------ a real KDC
HANDSHAKE = r"""
import json, sys
import gssapi
from netmon.infra.sql import auth
from netmon.infra.sql.client import SqlError
pw = sys.stdin.readline().rstrip("\n")
keytab = sys.argv[1]
out = {}
p = auth.plugin("sql1.example.test", {"auth": "kerberos", "username": "svc-read", "password": pw},
                port=1433)
token = p.create_packet()
acc = gssapi.SecurityContext(creds=gssapi.Credentials(usage="accept", store={"keytab": keytab}),
                             usage="accept")
reply = acc.step(token)
while reply is not None and not p.complete:
    nxt = p.handle_next(reply)
    if nxt is None or acc.complete:
        break
    reply = acc.step(nxt)
p.verify()
out["initiator"] = str(acc.initiator_name)
out["target"] = str(acc.target_name)
out["complete"] = p.complete
try:
    bad = auth.plugin("sql1.example.test", {"auth": "kerberos", "username": "svc-read",
                      "password": pw + "x"}, port=1433)
    bad.create_packet()
    out["bad"] = None
except SqlError as exc:
    out["bad"] = [exc.reason, pw in exc.message]
print(json.dumps(out))
"""


@pytest.fixture(scope="module")
def kdc(tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[Path, str]]:
    if (
        sys.platform == "win32"
        or importlib.util.find_spec("gssapi") is None
        or not KDC_SH.is_file()
        or not gss.password_supported()
    ):
        pytest.skip("needs Linux, python-gssapi with the password extension and tests/sim/kdc")
    d = tmp_path_factory.mktemp("kdc-sql")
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


def test_kerberos_against_the_kdc(kdc: tuple[Path, str]) -> None:
    d, pw = kdc
    env = dict(os.environ, KRB5_CONFIG=str(d / "krb5.conf"), KRB5CCNAME="MEMORY:sqltest")
    r = subprocess.run(
        [sys.executable, "-c", HANDSHAKE, str(d / "mssql.keytab")],
        input=pw + "\n", capture_output=True, text=True, env=env, cwd=BACKEND,
    )  # fmt: skip
    assert r.returncode == 0, r.stderr[-3000:]
    out = json.loads(r.stdout.strip().splitlines()[-1])
    assert out["initiator"] == "svc-read@EXAMPLE.TEST"
    assert out["target"].startswith("MSSQLSvc/sql1.example.test:1433")
    assert out["complete"] is True
    assert out["bad"] == ["login_failed", False]


# ---------------------------------------------------- [infra-owner §8] the product krb5.conf
# The owner's case: the krb5.conf netmon itself writes (`kerberos_conf.compose`, no SSO) has no
# `default_realm`. WinRM's host-based `HTTP@<host>` works with it; SQL Server's realm-less
# principal name `MSSQLSvc/<host>:<port>` failed locally ("Configuration file does not specify
# default realm") and the test showed only "Kerberos authentication failed".
PRODUCT_HANDSHAKE = r"""
import json, sys
import gssapi
from netmon.infra.sql import auth
from netmon.infra.sql.client import SqlError
pw = sys.stdin.readline().rstrip("\n")
keytab, host, user, realm = sys.argv[1:5]
out = {}
secret = {"auth": "kerberos", "username": user, "password": pw}
if realm:
    secret["realm"] = realm
try:
    p = auth.plugin(host, secret, port=1433)
    token = p.create_packet()
    acc = gssapi.SecurityContext(
        creds=gssapi.Credentials(usage="accept", store={"keytab": keytab}), usage="accept")
    reply = acc.step(token)
    if reply is not None and not p.complete:
        p.handle_next(reply)
    p.verify()
    out = {"ok": True, "initiator": str(acc.initiator_name), "target": str(acc.target_name)}
except SqlError as exc:
    out = {"ok": False, "reason": exc.reason, "message": exc.message,
           "kerberos": getattr(exc, "kerberos", None)}
print(json.dumps(out))
"""


def _product_conf(d: Path) -> Path:
    from netmon import kerberos_conf

    port = (d / "port").read_text().strip()
    comp = kerberos_conf.compose(
        None, [kerberos_conf.WinrmRealm("EXAMPLE.TEST", (f"127.0.0.1:{port}",))]
    )
    assert comp is not None and "default_realm" not in comp.text
    conf = d / "product-krb5.conf"
    conf.write_text(comp.text)
    return conf


def _product_login(d: Path, pw: str, host: str, user: str, realm: str = "") -> dict[str, Any]:
    env = dict(os.environ, KRB5_CONFIG=str(_product_conf(d)), KRB5CCNAME="MEMORY:sqlprod")
    r = subprocess.run(
        [sys.executable, "-c", PRODUCT_HANDSHAKE, str(d / "mssql.keytab"), host, user, realm],
        input=pw + "\n", capture_output=True, text=True, env=env, cwd=BACKEND,
    )  # fmt: skip
    assert r.returncode == 0, r.stderr[-3000:]
    return dict(json.loads(r.stdout.strip().splitlines()[-1]))


@pytest.mark.parametrize(
    ("user", "realm"), [("svc-read@EXAMPLE.TEST", ""), ("svc-read", "example.test")]
)
def test_kerberos_with_the_product_krb5_conf(kdc: tuple[Path, str], user: str, realm: str) -> None:
    """The owner's §8 finding: user@REALM, the product's own krb5.conf (no default_realm)."""
    d, pw = kdc
    out = _product_login(d, pw, "sql1.example.test", user, realm)
    assert out == {
        "ok": True,
        "initiator": "svc-read@EXAMPLE.TEST",
        "target": "MSSQLSvc/sql1.example.test:1433@EXAMPLE.TEST",
    }, out


def test_kerberos_failures_with_the_product_krb5_conf(kdc: tuple[Path, str]) -> None:
    """MIT's own text reaches `SqlError.kerberos` (sanitised: never the password), with the
    cause: an unknown SPN names the principal asked for; a wrong password is
    `preauth_failed` (reason `login_failed`, the back-off class)."""
    d, pw = kdc
    out = _product_login(d, pw, "nosuch.example.test", "svc-read@EXAMPLE.TEST")
    assert out["ok"] is False and out["reason"] == "spn_unknown", out
    krb = out["kerberos"]
    assert krb["cause"] == "spn_unknown"
    assert "MSSQLSvc/nosuch.example.test:1433@EXAMPLE.TEST" in krb["gss"]
    assert "not found in Kerberos database" in krb["gss"] and "Minor" in krb["gss"]
    assert "MSSQLSvc/nosuch.example.test:1433@EXAMPLE.TEST" in out["message"]
    bad = _product_login(d, pw + "x", "sql1.example.test", "svc-read@EXAMPLE.TEST")
    assert bad["ok"] is False and bad["reason"] == "login_failed", bad
    assert bad["kerberos"]["cause"] == "preauth_failed"
    assert pw not in json.dumps(bad)
