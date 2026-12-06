"""[infra-S3] S3-Q0 — the KDC sim's WinRM principal set (tests/sim/kdc/setup_kdc.sh `winrm`).

Against a real MIT KDC (skipped when krb5kdc or python-gssapi are missing, as the phase-3 tests):
`HTTP/winrm.example.test` with its keytab, the user `svc-read` with a password generated per run
and piped on stdin (never on a command line, never in a file of the KDC directory), a client keytab
that keeps the password valid; a Kerberos handshake initiator (password, then keytab) → acceptor
(the service keytab) gives `svc-read@EXAMPLE.TEST`; a second run sets a new password; the phase-3
principals and keytab are untouched. No database needed."""

from __future__ import annotations

import importlib.util
import json
import os
import secrets
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
KDC_SH = REPO / "tests" / "sim" / "kdc" / "setup_kdc.sh"

pytestmark = pytest.mark.skipif(
    sys.platform == "win32" or importlib.util.find_spec("gssapi") is None or not KDC_SH.is_file(),
    reason="needs Linux, python-gssapi and tests/sim/kdc",
)

# initiator (password from stdin, or a client keytab) → acceptor (service keytab), in a fresh
# process so that KRB5_CONFIG is read for this KDC only
HANDSHAKE = r"""
import json, sys
import gssapi
from gssapi.raw import acquire_cred_with_password
mode, user, client_keytab, service_keytab = sys.argv[1:5]
name = gssapi.Name(user, gssapi.NameType.user)
if mode == "password":
    pw = sys.stdin.readline().rstrip("\n").encode()
    creds = acquire_cred_with_password(name, pw, usage="initiate").creds
else:
    creds = gssapi.Credentials(name=name, usage="initiate",
                               store={"client_keytab": client_keytab, "ccache": "MEMORY:qa"})
spn = gssapi.Name("HTTP@winrm.example.test", gssapi.NameType.hostbased_service)
ctx = gssapi.SecurityContext(name=spn, creds=creds, usage="initiate")
token = ctx.step()
acc_creds = gssapi.Credentials(usage="accept", store={"keytab": service_keytab})
acc = gssapi.SecurityContext(creds=acc_creds, usage="accept")
acc.step(token)
print(json.dumps({"initiator": str(acc.initiator_name), "complete": acc.complete}))
"""


def _run(*args: str, stdin: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.run(["bash", str(KDC_SH), *args], input=stdin, capture_output=True, text=True)


@pytest.fixture(scope="module")
def kdc(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
    d = tmp_path_factory.mktemp("kdc-winrm")
    r = _run("start", str(d))
    if r.returncode == 3:
        pytest.skip("krb5kdc / kdb5_util not installed")
    assert r.returncode == 0, r.stderr
    yield d
    _run("stop", str(d))


def handshake(kdc: Path, mode: str, password: str = "") -> dict[str, object]:
    env = dict(os.environ, KRB5_CONFIG=str(kdc / "krb5.conf"), KRB5CCNAME="MEMORY:qa")
    r = subprocess.run(
        [sys.executable, "-c", HANDSHAKE, mode, "svc-read", str(kdc / "svc-read.keytab"),
         str(kdc / "winrm.keytab")],
        input=password + "\n",
        capture_output=True,
        text=True,
        env=env,
    )  # fmt: skip
    assert r.returncode == 0, r.stderr
    return dict(json.loads(r.stdout.strip().splitlines()[-1]))


def test_winrm_principals_password_and_keytab(kdc: Path) -> None:
    http_before = (kdc / "http.keytab").read_bytes()
    pw = secrets.token_urlsafe(18)
    r = _run("winrm", str(kdc), stdin=pw + "\n")
    assert r.returncode == 0, r.stderr
    assert "export KDC_WINRM_SPN=HTTP/winrm.example.test" in r.stdout
    assert f"export KDC_WINRM_KEYTAB={kdc / 'winrm.keytab'}" in r.stdout
    assert pw not in r.stdout + r.stderr
    for k in ("winrm.keytab", "svc-read.keytab"):
        assert (kdc / k).stat().st_mode & 0o777 == 0o600, k
    # the password is nowhere in the KDC directory (only its keys, in the database)
    for f in kdc.rglob("*"):
        if f.is_file():
            assert pw.encode() not in f.read_bytes(), f.name
    want = {"initiator": "svc-read@EXAMPLE.TEST", "complete": True}
    assert handshake(kdc, "password", pw) == want
    assert handshake(kdc, "keytab") == want
    # the phase-3 service keytab is untouched
    assert (kdc / "http.keytab").read_bytes() == http_before

    # a second run: a new password; the old one no longer works, the new client keytab does
    pw2 = secrets.token_urlsafe(18)
    assert _run("winrm", str(kdc), stdin=pw2 + "\n").returncode == 0
    assert handshake(kdc, "password", pw2) == want
    assert handshake(kdc, "keytab") == want
    env = dict(os.environ, KRB5_CONFIG=str(kdc / "krb5.conf"))
    old = subprocess.run(
        ["kinit", "-c", f"FILE:{kdc}/cc_old", "svc-read"],
        input=pw + "\n",
        capture_output=True,
        text=True,
        env=env,
    )
    assert old.returncode != 0


def test_winrm_refuses_a_short_or_missing_password(kdc: Path) -> None:
    r = _run("winrm", str(kdc), stdin="short\n")
    assert r.returncode == 2 and "at least 12 characters" in r.stderr
    assert _run("winrm", str(kdc), stdin="").returncode == 2
