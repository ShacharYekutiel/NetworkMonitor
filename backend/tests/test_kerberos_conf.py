"""[infra-S3] S3-07 The shared krb5.conf composer (`netmon/kerberos_conf.py`; architecture § IT.8.3
"One krb5.conf for the process"), with the network lead's conditions: `infra_servers` OFF → the
file is byte-identical to SSO's own (golden); ON → `[libdefaults]` and the SSO realms exactly as
SSO defines them, WinRM only adds realms / mappings; a WinRM realm that is an SSO realm → SSO
wins with a visible warning (log + one system event); atomic write with SSO's permissions and no
secret; an SSO Kerberos sign-in with infra ON and one WinRM realm; a WinRM ticket obtained after
a rewrite (KDC sim; skipped without it)."""

from __future__ import annotations

import importlib.util
import os
import re
import stat
import subprocess
import sys
import textwrap
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from netmon import kerberos_conf as kc
from netmon.auth import kerberos_pure as kp
from tests.conftest import requires_db

# today's SSO file (auth/kerberos.py before S3-07: `kerberos_pure.krb5_conf(realm)`), verbatim


def _names_realm(text: str, realm: str) -> bool:
    """The warning names `realm` as a whole token (not a substring of another name)."""
    return realm in re.findall(r"[A-Za-z0-9.-]+", text)


GOLDEN_SSO = (
    "[libdefaults]\n"
    "    default_realm = EXAMPLE.NET\n"
    "    dns_canonicalize_hostname = false\n"
    "    rdns = false\n"
    "    ignore_acceptor_hostname = true\n"
    "    dns_lookup_kdc = false\n"
    "    dns_lookup_realm = false\n"
)
CORP = kc.WinrmRealm("CORP.EXAMPLE", ("dc1.corp.example", "dc2.corp.example:88"))


@pytest.fixture(autouse=True)
def _fresh(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    kc.reset()
    monkeypatch.delenv("KRB5_CONFIG", raising=False)
    yield
    kc.reset()


# ---------------------------------------------------------------- pure
def test_off_is_byte_identical_to_sso() -> None:
    assert kp.krb5_conf("EXAMPLE.NET") == GOLDEN_SSO
    for realms in (["EXAMPLE.NET"], ["EXAMPLE.NET", "OTHER.NET"]):
        c = kc.compose(realms, [])
        assert c is not None and c.text == GOLDEN_SSO and c.warnings == ()
    assert kc.compose([""], []).text == kp.krb5_conf("")  # type: ignore[union-attr]
    assert kc.compose(None, []) is None  # neither side: no file at all


def test_winrm_only_adds_realms_and_mappings() -> None:
    lab = kc.WinrmRealm("LAB.TEST", ("10.0.0.5:88",))
    c = kc.compose(["EXAMPLE.NET"], [CORP, lab])
    assert c is not None and c.warnings == ()
    assert c.text.startswith(GOLDEN_SSO)  # [libdefaults] + default_realm exactly SSO's
    added = c.text[len(GOLDEN_SSO) :]
    assert "[libdefaults]" not in added and "default_realm" not in added
    assert added == textwrap.dedent(
        """
        [realms]
            CORP.EXAMPLE = {
                kdc = dc1.corp.example
                kdc = dc2.corp.example:88
            }
            LAB.TEST = {
                kdc = 10.0.0.5:88
            }

        [domain_realm]
            .corp.example = CORP.EXAMPLE
            corp.example = CORP.EXAMPLE
            .lab.test = LAB.TEST
            lab.test = LAB.TEST
        """
    )
    assert c.winrm_realms == ("CORP.EXAMPLE", "LAB.TEST")


def test_sso_wins_on_a_conflict_with_a_warning() -> None:
    same = kc.WinrmRealm("EXAMPLE.NET", ("dc9.example.net",))
    c = kc.compose(["EXAMPLE.NET", "OTHER.NET"], [same, CORP])
    assert c is not None
    assert "EXAMPLE.NET = {" not in c.text and "dc9.example.net" not in c.text
    assert ".example.net" not in c.text  # no mapping of the SSO realm's domain either
    assert c.text.startswith(GOLDEN_SSO)
    assert (
        len(c.warnings) == 1
        and _names_realm(c.warnings[0], "EXAMPLE.NET")
        and "SSO" in c.warnings[0]
    )
    # only the conflicting realm: the file stays SSO's exactly, still with the warning
    c = kc.compose(["EXAMPLE.NET"], [same])
    assert c is not None and c.text == GOLDEN_SSO and len(c.warnings) == 1


def test_no_kdc_under_sso_warns() -> None:
    c = kc.compose(["EXAMPLE.NET"], [kc.WinrmRealm("CORP.EXAMPLE")])
    assert c is not None and "CORP.EXAMPLE = {" in c.text
    assert any("no KDC" in w for w in c.warnings)


def test_winrm_only_file() -> None:
    c = kc.compose(None, [CORP])
    assert c is not None
    lines = c.text.splitlines()
    assert lines[:6] == [
        "[libdefaults]",
        "    dns_canonicalize_hostname = false",
        "    rdns = false",
        "    dns_lookup_kdc = true",
        "    dns_lookup_realm = false",
        "    udp_preference_limit = 0",
    ]
    assert "default_realm" not in c.text and "    CORP.EXAMPLE = {" in lines


def test_realms_of_stored_credentials() -> None:
    rows = [
        {"auth": "kerberos", "realm": "corp.example", "kdc": ["dc1.corp.example"]},
        {"auth": "kerberos", "username": "svc@CORP.EXAMPLE", "kdc": ["dc2.corp.example"]},
        {"auth": "kerberos", "username": "svc@lab.test"},
        {"auth": "kerberos", "username": "CORP\\svc"},  # no realm: SSO / default realm
        {"auth": "ntlm", "realm": "NTLM.ONLY", "username": "x@NTLM.ONLY"},
        {"auth": "kerberos", "realm": "EVIL\n[libdefaults]"},
        {"auth": "kerberos", "realm": "OK.TEST", "kdc": ["dc.ok.test\n    kdc = x", "dc.ok.test"]},
        "not a mapping",
    ]
    realms, warnings = kc.realms_of(rows)  # type: ignore[arg-type]
    assert realms == [
        kc.WinrmRealm("CORP.EXAMPLE", ("dc1.corp.example", "dc2.corp.example")),
        kc.WinrmRealm("LAB.TEST", ()),
        kc.WinrmRealm("OK.TEST", ("dc.ok.test",)),
    ]
    assert len(warnings) == 2
    text = kc.compose(None, realms).text  # type: ignore[union-attr]
    assert "EVIL" not in text and "kdc = x" not in text
    for bad in ("a b", "x;y", "h}", "[::1", "a\nb", "", "h:" + "9" * 6):
        assert kc.safe_kdc(bad) is None, bad
    for good in ("dc1", "dc1.corp.example:88", "10.0.0.5", "[fd00::5]:88"):
        assert kc.safe_kdc(good) == good


# ---------------------------------------------------------------- file
def _read(p: Path) -> str:
    return p.read_text(encoding="utf-8")


def _mode(p: Path) -> int:
    return stat.S_IMODE(p.stat().st_mode)


def test_write_sso_atomic_same_permissions(tmp_path: Path) -> None:
    run = tmp_path / "run"
    run.mkdir()
    ref = run / "ref.conf"
    ref.write_text(GOLDEN_SSO, encoding="utf-8")  # what SSO's write_text produced
    conf = kc.write_sso(run, ["EXAMPLE.NET"])
    assert conf == run / "krb5.conf"
    assert conf.read_bytes() == ref.read_bytes() and _mode(conf) == _mode(ref)
    assert sorted(p.name for p in run.iterdir()) == ["krb5.conf", "ref.conf"]  # no temp left
    assert "KRB5_CONFIG" not in os.environ  # SSO's call site sets it, as before


class _Rt:
    def __init__(self, data_dir: Path, servers: bool) -> None:
        self.settings = SimpleNamespace(data_dir=str(data_dir))
        self.features = SimpleNamespace(values={"infra_servers": servers})

    @asynccontextmanager
    async def sessionmaker(self) -> AsyncIterator[None]:
        yield None


@pytest.fixture
def stub(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> SimpleNamespace:
    from netmon.infra import servers
    from netmon.services import events as events_svc

    ns = SimpleNamespace(rows=[], events=[], rt=_Rt(tmp_path, True))

    async def rows(_s: Any) -> list[Any]:
        return list(ns.rows)

    async def event(_rt: Any, message: str, **_kw: Any) -> None:
        ns.events.append(message)

    monkeypatch.setattr(kc, "winrm_rows", rows)
    monkeypatch.setattr(servers, "servers_on", lambda rt: rt.features.values["infra_servers"])
    monkeypatch.setattr(events_svc, "write_system_event", event)
    return ns


async def test_refresh_follows_feature_and_sso(stub: SimpleNamespace, tmp_path: Path) -> None:
    run = tmp_path / "run"
    conf = run / "krb5.conf"
    # OFF, no SSO: nothing is written, KRB5_CONFIG untouched
    stub.rt.features.values["infra_servers"] = False
    stub.rows = [{"auth": "kerberos", "realm": "CORP.EXAMPLE", "kdc": ["dc1.corp.example"]}]
    assert await kc.refresh(stub.rt) is None and not conf.exists()
    # SSO on, servers OFF: byte-identical; a refresh does not even rewrite it
    kc.write_sso(run, ["EXAMPLE.NET"])
    before = conf.stat().st_mtime_ns
    await kc.refresh(stub.rt)
    assert conf.read_text() == GOLDEN_SSO and conf.stat().st_mtime_ns == before
    # servers ON: the realm is added after SSO's text
    stub.rt.features.values["infra_servers"] = True
    await kc.refresh(stub.rt)
    text = conf.read_text()
    assert text.startswith(GOLDEN_SSO) and "CORP.EXAMPLE = {" in text
    assert stub.events == []
    # an SSO restart keeps WinRM's realms
    kc.write_sso(run, ["EXAMPLE.NET"])
    assert conf.read_text() == text
    # OFF again: SSO's file exactly
    stub.rt.features.values["infra_servers"] = False
    await kc.refresh(stub.rt)
    assert conf.read_text() == GOLDEN_SSO
    assert "KRB5_CONFIG" not in os.environ


async def test_conflict_raises_one_event(stub: SimpleNamespace, tmp_path: Path) -> None:
    conf = tmp_path / "run" / "krb5.conf"
    kc.write_sso(tmp_path / "run", ["EXAMPLE.NET"])
    stub.rows = [{"auth": "kerberos", "username": "svc@EXAMPLE.NET", "kdc": ["dc9.example.net"]}]
    await kc.refresh(stub.rt)
    assert conf.read_text() == GOLDEN_SSO  # nothing silently overridden
    assert len(stub.events) == 1 and _names_realm(stub.events[0], "EXAMPLE.NET")
    await kc.refresh(stub.rt)  # same state: no second event
    stub.rows.append({"auth": "kerberos", "realm": "CORP.EXAMPLE", "kdc": ["dc1.corp.example"]})
    await kc.refresh(stub.rt)
    assert len(stub.events) == 1 and "CORP.EXAMPLE = {" in conf.read_text()


async def test_winrm_only_sets_and_restores_env(stub: SimpleNamespace, tmp_path: Path) -> None:
    conf = tmp_path / "run" / "krb5.conf"
    stub.rows = [{"auth": "kerberos", "realm": "CORP.EXAMPLE", "kdc": ["dc1.corp.example"]}]
    assert await kc.refresh(stub.rt) == conf
    assert os.environ["KRB5_CONFIG"] == str(conf) and "dns_lookup_kdc = true" in conf.read_text()
    assert "password" not in conf.read_text().lower()
    stub.rows = []
    assert await kc.refresh(stub.rt) is None
    assert not conf.exists() and "KRB5_CONFIG" not in os.environ
    # SSO stop with WinRM realms: the file keeps WinRM's realms only
    stub.rows = [{"auth": "kerberos", "realm": "CORP.EXAMPLE", "kdc": ["dc1.corp.example"]}]
    kc.write_sso(tmp_path / "run", ["EXAMPLE.NET"])
    await kc.refresh(stub.rt)
    kc.clear_sso()
    assert "default_realm" not in conf.read_text() and "CORP.EXAMPLE" in conf.read_text()


# ---------------------------------------------------------------- SSO sign-in, infra ON
@requires_db
@pytest.mark.parametrize(("realm", "kdc"), [("CORP.EXAMPLE", "dc1.corp.example")])
async def test_sso_sign_in_with_infra_on_and_a_winrm_realm(
    app: Any, admin: httpx.AsyncClient, rt: Any, feats: Any, fake_ad: Any, realm: str, kdc: str
) -> None:
    from netmon.auth.kerberos import KerberosManager, gss_accept
    from tests.fixtures_2b3_auth import ldap_settings
    from tests.test_3_sso import KEYTAB, _upload, fake_acceptor, neg

    if rt.kerberos is None:
        rt.kerberos = KerberosManager(rt)
    krb = rt.kerberos
    krb.acceptor = fake_acceptor
    try:
        r = await admin.put("/api/settings", json={"ldap": ldap_settings(fake_ad)})
        assert r.status_code == 200, r.text
        assert (await _upload(admin, KEYTAB)).status_code == 200
        r = await admin.put("/api/sso/kerberos", json={"realms": ["example.net"]})
        assert r.status_code == 200, r.text
        feats(ldap=True, sso_kerberos=True, infra_servers=True)
        r = await admin.post(
            "/api/connection-profiles",
            json={
                "kind": "winrm",
                "name": "corp",
                "credentials": {
                    "username": f"svc@{realm}",
                    "password": "winrm-test-only",
                    "kdc": [kdc],
                },
            },
        )
        assert r.status_code == 201, r.text
        await krb.start()
        assert krb.state == "ready"
        conf = Path(os.environ["KRB5_CONFIG"])
        await kc.refresh(rt)
        text = _read(conf)
        assert text.startswith(kp.krb5_conf("EXAMPLE.NET"))  # SSO's part untouched
        assert f"    {realm} = {{" in text and f"kdc = {kdc}" in text
        assert "winrm-test-only" not in text
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as c:
            r = await c.get("/api/auth/sso/kerberos", headers=neg("jdoe@EXAMPLE.NET"))
            assert r.status_code == 200, r.text
            assert r.json()["user"]["username"] == "jdoe"
            r = await c.get("/api/auth/sso/kerberos", headers=neg(f"jdoe@{realm}"))
            assert r.status_code == 401  # a WinRM realm is never an SSO realm
        # infra OFF: back to SSO's file exactly
        feats(infra_servers=False)
        await kc.refresh(rt)
        assert _read(conf) == kp.krb5_conf("EXAMPLE.NET")
    finally:
        await krb.stop()
        krb.acceptor = gss_accept


# ---------------------------------------------------------------- real KDC
TICKET_CLIENT = r"""
import sys, gssapi
user, realm = sys.argv[1], sys.argv[2]
pw = sys.stdin.readline().strip().encode()
def attempt():
    try:
        name = gssapi.Name(f"{user}@{realm}", gssapi.NameType.user)
        gssapi.raw.acquire_cred_with_password(name, pw, usage="initiate")
        return "ok"
    except gssapi.exceptions.GSSError as exc:
        return "fail"
print(attempt(), flush=True)
sys.stdin.readline()  # the parent rewrote krb5.conf
print(attempt(), flush=True)
"""


@pytest.mark.skipif(
    sys.platform == "win32" or importlib.util.find_spec("gssapi") is None,
    reason="needs Linux and python-gssapi",
)
def test_winrm_ticket_after_a_rewrite(winrm_kdc: Any, tmp_path: Path) -> None:
    """MIT krb5 re-reads a changed profile for new contexts (architecture: verified here): the
    realm unknown before the rewrite, a ticket after it, in the same process."""
    import gssapi.raw

    if not hasattr(gssapi.raw, "acquire_cred_with_password"):
        pytest.skip("gssapi without the password extension")
    port = (winrm_kdc.dir / "port").read_text().strip()
    run = tmp_path / "run"
    conf = kc.write_sso(run, ["EXAMPLE.NET"])  # SSO alone: EXAMPLE.TEST is unknown
    env = dict(os.environ, KRB5_CONFIG=str(conf), KRB5CCNAME="MEMORY:s307")
    env.pop("KRB5_TRACE", None)
    p = subprocess.Popen(
        [sys.executable, "-c", TICKET_CLIENT, winrm_kdc.user, "EXAMPLE.TEST"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    try:
        assert p.stdin is not None and p.stdout is not None
        p.stdin.write(winrm_kdc.password + "\n")
        p.stdin.flush()
        assert p.stdout.readline().strip() == "fail"
        with kc._state.lock:  # noqa: SLF001 - the WinRM side, as refresh() sets it
            kc._state.winrm = [kc.WinrmRealm("EXAMPLE.TEST", (f"127.0.0.1:{port}",))]  # noqa: SLF001
            kc._apply(run)  # noqa: SLF001
        assert "EXAMPLE.TEST = {" in conf.read_text()
        p.stdin.write("\n")
        p.stdin.flush()
        assert p.stdout.readline().strip() == "ok"
    finally:
        p.kill()
        p.wait(timeout=10)


# ---------------------------------------------------------------- network lead follow-ups (97c0950)
async def test_concurrent_refreshes_newer_wins(stub: SimpleNamespace, tmp_path: Path) -> None:
    """Two refreshes overlap: the older one's database read finishes last and must not
    overwrite the newer one's (generation counter)."""
    import asyncio

    calls = 0
    release = asyncio.Event()
    started = asyncio.Event()

    async def rows(_s: Any) -> list[Any]:
        nonlocal calls
        calls += 1
        if calls == 1:  # the older refresh: its read is slow
            started.set()
            await release.wait()
            return [{"auth": "kerberos", "realm": "OLD.TEST", "kdc": ["dc.old.test"]}]
        return [{"auth": "kerberos", "realm": "NEW.TEST", "kdc": ["dc.new.test"]}]

    kc.winrm_rows = rows  # type: ignore[assignment]  # (restored by the stub's monkeypatch)
    conf = tmp_path / "run" / "krb5.conf"
    older = asyncio.create_task(kc.refresh(stub.rt))
    await started.wait()
    await kc.refresh(stub.rt)  # the newer one finishes first
    release.set()
    await older
    text = _read(conf)
    assert "NEW.TEST = {" in text and "OLD.TEST" not in text
    # sequential refreshes still apply in order
    calls = 1
    await kc.refresh(stub.rt)
    assert "NEW.TEST = {" in _read(conf)
