"""[infra-S5] S5-Q0 — the TDS stub's SSPI path (integrated authentication) end to end.

Each login method of S5-03 (``netmon/infra/sql/auth.py``) through the real client path
(``session.open_connection``: egress-checked socket, TLS checked before LOGIN7, pytds driven by our
code) against the stub:
- **NTLM**: pyspnego's acceptor, the stub's per-run password (NT hash store only);
- **Kerberos**: a real GSSAPI accept with a keytab for ``MSSQLSvc/<name>:<port>`` from the MIT
  KDC sim (``tds_kdc``; skipped where krb5kdc is missing).
The stub logs the mechanism, the SPN the client asked for (from the ticket / the NTLM target
name) and the packet type of every continuation token (0x10 LOGIN7 or 0x11 SSPI).
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

import pytest

from netmon.infra.sql import session as S
from netmon.infra.sql.client import SqlError
from netmon.util import egress
from tests.conftest_tds import TdsKdc, TdsStub

pytest.importorskip("pytds")
pytest.importorskip("spnego")
import tds_sspi  # noqa: E402  (tests/sim/tds is on sys.path via conftest_tds)
import tds_stub  # noqa: E402

NAME = "sql.example.test"


@pytest.fixture(autouse=True)
def loopback(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    egress.override_loopback(True)  # the stub listens on loopback
    saved = S.HOOKS
    S.HOOKS = S.Hooks()
    real = egress._resolve

    async def resolve(host: str, port: int) -> list[str]:
        return ["127.0.0.1"] if host == NAME else await real(host, port)

    monkeypatch.setattr(egress, "_resolve", resolve)
    yield
    S.HOOKS = saved
    egress.override_loopback(None)


def secret(stub: TdsStub, **kw: Any) -> dict[str, Any]:
    out = {
        "auth": "ntlm",
        "username": stub.username,
        "password": stub.password,
        "realm": None,
        "spn_host": None,
        "port": stub.port,
        "instance": None,
        "use_browser": False,
        "encrypt": "mandatory",
        "verify_tls": False,
        "pinned_sha256": stub.cert_sha256,
        "ca_pem": None,
    }
    out.update(kw)
    return out


async def login(stub: TdsStub, sec: dict[str, Any], *, ntlm: bool = False) -> None:
    conn, *_ = await S.open_connection(NAME, sec, S.SqlLimits(ntlm_allowed=ntlm))
    conn.close()


def no_secret(stub: TdsStub, *secrets: str) -> None:
    text = json.dumps(stub.entries(), default=str)
    for s in (stub.password, *secrets):
        assert s not in text


# ------------------------------------------------------------------ token parsing (no server)
def test_mechanism_and_ntlm_facts_from_pyspnego_tokens() -> None:
    import spnego

    c = spnego.client("netmon-test", "x" * 16, hostname=NAME, service="MSSQLSvc", protocol="ntlm")
    first = c.step()
    assert tds_sspi.mechanism(first) == "ntlm"
    assert tds_sspi.ntlm_facts(first) == {"message_type": 1}
    assert tds_sspi.mechanism(b"\x60\x00garbage") == "unknown"
    assert tds_sspi.kerberos_spn(b"\x61\x05\x30\x03\x02\x01\x05") is None
    assert tds_sspi.kerberos_spn(b"") is None


# ------------------------------------------------------------------ NTLM
async def test_ntlm_login_through_the_session(tds_sim_factory: Any) -> None:
    stub = tds_sim_factory()
    await login(stub, secret(stub), ntlm=True)
    (l7,) = stub.wait_for("login7")
    assert l7["integrated_security"] and not l7["has_password"] and l7["user"] == ""
    assert l7["encrypted"] and l7["readonly_intent"] and l7["sspi_len"] > 0
    first, cont = stub.wait_for("sspi", 2)
    assert first["mechanism"] == "ntlm" and first["packet_type"] == tds_stub.PKT_LOGIN7
    # pytds 1.17.1 (tds_session.process_auth: w.write / flush without begin_packet) sends the
    # continuation under the last packet type it began, LOGIN7, not SSPI (0x11)
    assert cont["packet_type"] == tds_stub.PKT_LOGIN7 and cont["packet"] == "login7"
    assert cont["user"] == stub.username
    assert cont["spn"] == f"MSSQLSvc/{NAME}"  # NTLM MsvAvTargetName: no port
    (done,) = stub.wait_for("sspi_done")
    assert done["mechanism"] == "ntlm" and stub.username in done["initiator"]
    assert done["rounds"] == 2 and done["final_token"] is False
    assert stub.wait_for("login_ack")
    assert stub.login7_with_password() == 0
    no_secret(stub)


async def test_ntlm_wrong_password_is_one_refused_login(tds_sim_factory: Any) -> None:
    stub = tds_sim_factory()
    wrong = "not-the-run-" + "password-x"
    with pytest.raises(SqlError) as exc:
        await login(stub, secret(stub, password=wrong), ntlm=True)
    assert exc.value.reason == "login_failed"
    (failed,) = stub.wait_for("sspi_failed")
    assert failed["mechanism"] == "ntlm" and failed["spn"] == f"MSSQLSvc/{NAME}"
    assert len(stub.entries("login7")) == 1  # never sent twice
    assert stub.entries("login_ack") == []
    no_secret(stub, wrong)


async def test_ntlm_off_sends_nothing(tds_sim_factory: Any) -> None:
    stub = tds_sim_factory()
    with pytest.raises(SqlError) as exc:
        await login(stub, secret(stub), ntlm=False)
    assert exc.value.reason == "ntlm_disabled"
    assert stub.entries() == []


def test_ntlm_store_holds_no_password(tds_sim_factory: Any) -> None:
    stub = tds_sim_factory()
    acc = stub._acceptor("ntlm")
    store = stub.state_dir / "ntlm.users"
    assert acc is not None and store.is_file()
    assert oct(store.stat().st_mode & 0o777) == "0o600"
    assert stub.password not in store.read_text()


# ------------------------------------------------------------------ Kerberos
def kerberos_secret(stub: TdsStub, kdc: TdsKdc, **kw: Any) -> dict[str, Any]:
    return secret(
        stub, auth="kerberos", username=kdc.user, password=kdc.password, realm=kdc.realm, **kw
    )


def test_kerberos_login_plain_pytds_with_the_plugin(
    tds_sim_factory: Any, tds_kdc: TdsKdc, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The stub's Kerberos path on its own: pytds with the S5-03 plugin (no verify step)."""
    import socket

    import pytds

    from netmon.infra.sql import auth

    tds_kdc.client_env(monkeypatch)
    stub = tds_sim_factory(kdc=tds_kdc)
    plugin = auth.plugin(NAME, kerberos_secret(stub, tds_kdc), port=stub.port)
    sock = socket.create_connection((stub.host, stub.port), timeout=5)
    conn = pytds.connect(
        server=NAME,
        port=stub.port,
        sock=sock,
        auth=plugin,
        cafile=stub.ca_file,
        validate_host=False,
        disable_connect_retry=True,
        login_timeout=5,
        autocommit=True,
    )
    conn.close()
    (done,) = stub.wait_for("sspi_done")
    assert done["initiator"] == tds_kdc.principal and done["final_token"] is True
    assert done["spn"].startswith(f"MSSQLSvc/{NAME}:{stub.port}")
    assert stub.wait_for("login_ack") and stub.login7_with_password() == 0
    no_secret(stub, tds_kdc.password)


@pytest.mark.xfail(
    strict=True,
    raises=SqlError,
    reason="product defect (QA4, 2026-12-04): pytds calls authentication.close() on LOGINACK "
    "(pytds/tds_session.py:1570-1572); TdsAuth.close() resets the context (sql/auth.py), so "
    "client.py's verify() after process_login_tokens() always reports 'the server did not "
    "complete Kerberos mutual authentication'. Remove this marker with the fix.",
)
async def test_kerberos_login_through_the_session(
    tds_sim_factory: Any, tds_kdc: TdsKdc, monkeypatch: pytest.MonkeyPatch
) -> None:
    tds_kdc.client_env(monkeypatch)
    stub = tds_sim_factory(kdc=tds_kdc)
    await login(stub, kerberos_secret(stub, tds_kdc))
    (l7,) = stub.wait_for("login7")
    assert l7["integrated_security"] and not l7["has_password"] and l7["encrypted"]
    (first,) = stub.wait_for("sspi")
    assert first["mechanism"] in ("spnego-krb5", "krb5")
    assert first["spn"] == f"MSSQLSvc/{NAME}:{stub.port}@{tds_kdc.realm}"
    (done,) = stub.wait_for("sspi_done")
    assert done["initiator"] == tds_kdc.principal
    assert done["spn"].startswith(f"MSSQLSvc/{NAME}:{stub.port}")
    assert done["final_token"] is True  # the AP-REP: mutual authentication
    assert stub.wait_for("login_ack")
    no_secret(stub, tds_kdc.password)


async def test_kerberos_ticket_for_another_spn_is_refused(
    tds_sim_factory: Any, tds_kdc: TdsKdc, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The client's SPN exists in the KDC, but the server's keytab is for another one."""
    tds_kdc.client_env(monkeypatch)
    stub = tds_sim_factory()
    tds_kdc.service_keytab(stub.kerberos_spn)  # in the KDC only
    stub.set_keytab(tds_kdc.service_keytab(f"MSSQLSvc/other.example.test:{stub.port}"))
    with pytest.raises(SqlError) as exc:
        await login(stub, kerberos_secret(stub, tds_kdc))
    assert exc.value.reason == "login_failed"
    (failed,) = stub.wait_for("sspi_failed")
    assert failed["spn"] == f"MSSQLSvc/{NAME}:{stub.port}@{tds_kdc.realm}"
    assert len(stub.entries("login7")) == 1 and stub.entries("login_ack") == []


async def test_kerberos_principal_not_a_login(
    tds_sim_factory: Any, tds_kdc: TdsKdc, monkeypatch: pytest.MonkeyPatch
) -> None:
    tds_kdc.client_env(monkeypatch)
    stub = tds_sim_factory(kdc=tds_kdc, kerberos_users=["someone-else@EXAMPLE.TEST"])
    with pytest.raises(SqlError) as exc:
        await login(stub, kerberos_secret(stub, tds_kdc))
    assert exc.value.reason == "login_failed"
    assert stub.wait_for("login_failed")[0]["number"] == 18456
    assert stub.entries("sspi_done")[0]["initiator"] == tds_kdc.principal


async def test_kerberos_without_a_keytab_is_untrusted(
    tds_sim_factory: Any, tds_kdc: TdsKdc, monkeypatch: pytest.MonkeyPatch
) -> None:
    tds_kdc.client_env(monkeypatch)
    stub = tds_sim_factory()
    tds_kdc.service_keytab(stub.kerberos_spn)  # the KDC issues the ticket; the stub cannot read it
    with pytest.raises(SqlError) as exc:
        await login(stub, kerberos_secret(stub, tds_kdc))
    assert exc.value.reason == "login_failed"
    (failed,) = stub.wait_for("sspi_failed")
    assert failed["error"] == "kerberos: the stub has no keytab"
    assert failed["spn"] == f"MSSQLSvc/{NAME}:{stub.port}@{tds_kdc.realm}"
