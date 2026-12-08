"""[infra-S3] WinRM Kerberos credential isolation (network lead's condition on the krb5.conf
composer, 97c0950): the WinRM client uses its own credential cache per credential — the password
path keeps its tickets in the GSS credential's memory ccache (MIT `acquire_cred_with_password`),
the keytab path a `MEMORY:netmon-winrm-<random>` ccache in the credential store — never the
process default, and `KRB5CCNAME` is never set process-wide. Two WinRM credentials for different
principals at once (one by password, one by keytab), with the SSO acceptor running in parallel:
each context is established as its own principal, the process-default ccache (the KDC sim's
`default_ccache_name`) never receives a ticket, and `os.environ` has no `KRB5CCNAME` afterwards.

(Native Windows: the SSPI paths take explicit credentials per handle — `kerberos` — or the
service's own logon session — `service_identity`; neither has a ccache nor an environment
variable. Not testable here.)"""

from __future__ import annotations

import asyncio
import base64
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

from netmon.infra.winrm import gss, kerberos

SSO_USER, SSO_PASS = "asmith", "Kerb-pass-1"  # the KDC sim's SSO fixture user (setup_kdc.sh)
OTHER_USER, OTHER_PASS = "jdoe", "Kerb-pass-1"


@pytest.fixture
def kdc(winrm_kdc: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setenv("KRB5_CONFIG", str(winrm_kdc.krb5_conf))
    monkeypatch.delenv("KRB5CCNAME", raising=False)
    return winrm_kdc


def _default_ccache(kdc: Any) -> Path:
    return (
        kdc.dir / "ccache_default"
    )  # setup_kdc.sh: default_ccache_name = FILE:$DIR/ccache_default


def _winrm_round(g: gss.GssKerberos, acceptor_keytab: Path) -> str:
    """One full context against HTTP/winrm.example.test; the initiator name the acceptor saw."""
    import gssapi

    acc = gssapi.SecurityContext(
        creds=gssapi.Credentials(usage="accept", store={"keytab": str(acceptor_keytab)}),
        usage="accept",
    )
    tok: bytes | None = g.step(None)
    while tok:
        back = acc.step(tok)
        if g.complete and not back:
            break
        tok = g.step(back) if back else b""
    assert acc.complete and g.complete
    return str(acc.initiator_name)


def _sso_round(kdc: Any) -> str:
    """The SSO acceptor (netmon.auth.kerberos.gss_accept, http.keytab) accepting a browser-like
    initiator's token for HTTP/localhost (the initiator's tickets in its own memory creds)."""
    import gssapi
    import gssapi.raw as raw

    from netmon.auth.kerberos import gss_accept

    name = gssapi.Name(f"{SSO_USER}@EXAMPLE.TEST", gssapi.NameType.kerberos_principal)
    creds = raw.acquire_cred_with_password(name, SSO_PASS.encode(), usage="initiate").creds
    spn = gssapi.Name("HTTP@localhost", gssapi.NameType.hostbased_service)
    ctx = gssapi.SecurityContext(name=spn, creds=creds, usage="initiate")
    principal, _out = gss_accept(str(kdc.dir / "http.keytab"), ctx.step())
    return principal


async def test_two_winrm_credentials_and_sso_keep_their_own_tickets(
    kdc: Any, tmp_path: Path
) -> None:
    if not gss.password_supported():
        pytest.skip("gssapi without the password extension")
    default = _default_ccache(kdc)
    default.unlink(missing_ok=True)
    kt = kerberos.keytab_bytes(base64.b64encode(kdc.client_keytab.read_bytes()).decode())
    by_keytab = gss.GssKerberos(
        kerberos.principal(kdc.user, "EXAMPLE.TEST"),
        "winrm.example.test",
        keytab=lambda: kerberos.materialised_keytab(kt, "ccache-test", tmp_path / "run"),
    )
    by_password = gss.GssKerberos(
        kerberos.principal(OTHER_USER, "EXAMPLE.TEST"), "winrm.example.test", password=OTHER_PASS
    )
    acceptor = kdc.dir / "winrm.keytab"
    got = await asyncio.gather(
        asyncio.to_thread(_winrm_round, by_keytab, acceptor),
        asyncio.to_thread(_winrm_round, by_password, acceptor),
        asyncio.to_thread(_sso_round, kdc),
    )
    assert got == [
        f"{kdc.user}@EXAMPLE.TEST",
        f"{OTHER_USER}@EXAMPLE.TEST",
        f"{SSO_USER}@EXAMPLE.TEST",
    ]
    # a second round on each credential is still its own principal (no ticket picked up across)
    by_keytab.reset()
    by_password.reset()
    again = await asyncio.gather(
        asyncio.to_thread(_winrm_round, by_password, acceptor),
        asyncio.to_thread(_winrm_round, by_keytab, acceptor),
    )
    assert again == [f"{OTHER_USER}@EXAMPLE.TEST", f"{kdc.user}@EXAMPLE.TEST"]
    # the process default ccache never received a ticket, and nothing set KRB5CCNAME
    assert not default.exists() or default.stat().st_size == 0
    listed = await asyncio.to_thread(
        subprocess.run, ["klist"], capture_output=True, text=True, env={**os.environ}
    )
    assert kdc.user not in listed.stdout and OTHER_USER not in listed.stdout
    assert "KRB5CCNAME" not in os.environ
    assert not list((tmp_path / "run").glob("*.keytab"))  # the materialised keytab is gone


def test_no_module_sets_krb5ccname() -> None:
    """Static guard: no WinRM / SSO code writes KRB5CCNAME into the process environment."""
    root = Path(__file__).resolve().parents[1] / "netmon"
    hits = [
        str(p.relative_to(root))
        for p in root.rglob("*.py")
        if "KRB5CCNAME" in p.read_text(encoding="utf-8")
    ]
    assert hits == []
