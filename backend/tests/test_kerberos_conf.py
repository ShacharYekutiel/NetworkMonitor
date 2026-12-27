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
# [infra-S6] SSO's [libdefaults] with infra realms: SSO's keys exactly, then the two lines
GOLDEN_SSO_INFRA = (
    GOLDEN_SSO
    + "    # names are used as entered; Kerberos needs the server's FQDN\n"
    + '    qualify_shortname = ""\n'
)
CORP = kc.WinrmRealm("CORP.EXAMPLE", ("dc1.corp.example", "dc2.corp.example:88"))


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
    # [infra-S6] an SSO realm without a KDC from any credential: still SSO's bytes exactly,
    # without qualify_shortname (with a KDC: test_kerberos_sso_same_realm.py)
    c = kc.compose(["EXAMPLE.NET"], [kc.WinrmRealm("EXAMPLE.NET")])
    assert c is not None and c.text == GOLDEN_SSO and "qualify_shortname" not in c.text


def test_qualify_shortname_only_with_infra_realms() -> None:
    """[infra-S6] A file with infra realms sets `qualify_shortname = ""` (with its comment) in
    its one `[libdefaults]`: merged after SSO's keys, never a second header."""
    c = kc.compose(["EXAMPLE.NET"], [CORP])
    assert c is not None
    assert c.text.count("[libdefaults]") == 1 and c.text.count("qualify_shortname") == 1
    head = c.text[: c.text.index("[realms]")]
    assert head == GOLDEN_SSO_INFRA + "\n"  # inside SSO's section, SSO's lines unchanged
    # WinRM-only file: its own [libdefaults] carries it too
    c = kc.compose(None, [CORP])
    assert c is not None and c.text.count("[libdefaults]") == 1
    head = c.text[: c.text.index("[realms]")]
    assert head.endswith(
        "    # names are used as entered; Kerberos needs the server's FQDN\n"
        '    qualify_shortname = ""\n\n'
    )
    # the merge itself: after the section's last key, before the next section; a text without
    # the section gets one first
    m = kc._merge_libdefaults(
        "[libdefaults]\n    a = 1\n\n[realms]\n    X = {\n    }\n", ["    b = 2"]
    )
    assert m == "[libdefaults]\n    a = 1\n    b = 2\n\n[realms]\n    X = {\n    }\n"
    assert (
        kc._merge_libdefaults("[realms]\n", ["    b = 2"])
        == "[libdefaults]\n    b = 2\n\n[realms]\n"
    )


@pytest.mark.parametrize(
    "header", ["[libdefaults]  # SSO's defaults", "[ libdefaults ]", "  [libdefaults] ; x"]
)
def test_merge_finds_a_spaced_or_commented_header(header: str) -> None:
    """Network lead on 7dcde50: a header with spaces or a trailing comment is still the one
    `[libdefaults]` (never a second one prepended); the end is the next real section header."""
    base = f"{header}\n    a = 1\n\n[ realms ]  # r\n    X = {{\n    }}\n"
    m = kc._merge_libdefaults(base, ["    b = 2"])
    assert m == f"{header}\n    a = 1\n    b = 2\n\n[ realms ]  # r\n    X = {{\n    }}\n"
    assert m.count("libdefaults") == 1


def test_an_admin_qualify_shortname_is_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    """Network lead on 7dcde50: SSO's [libdefaults] that already sets qualify_shortname (any
    value, any spacing) keeps its own line only: MIT takes the first value; a commented-out
    line does not count."""
    for own in ("    qualify_shortname = true", "  qualify_shortname=corp.example"):
        base = f"[libdefaults]\n    default_realm = EXAMPLE.NET\n{own}\n"
        assert kc._merge_libdefaults(base, kc.QUALIFY_SHORTNAME) == base
        monkeypatch.setattr(kp, "krb5_conf", lambda _r, b=base: b)
        c = kc.compose(["EXAMPLE.NET"], [CORP])
        assert c is not None and c.text.startswith(base + "\n[realms]")
        assert c.text.count("qualify_shortname") == 1 and "FQDN" not in c.text
    for commented in ("    # qualify_shortname = true", "    ;qualify_shortname = x"):
        base = f"[libdefaults]\n{commented}\n"
        m = kc._merge_libdefaults(base, kc.QUALIFY_SHORTNAME)
        assert m == base + "\n".join(kc.QUALIFY_SHORTNAME) + "\n"
    # a qualify_shortname of another section is not SSO's [libdefaults] one
    base = "[libdefaults]\n    a = 1\n[appdefaults]\n    qualify_shortname = x\n"
    assert kc._merge_libdefaults(base, kc.QUALIFY_SHORTNAME).count("qualify_shortname") == 2


def test_winrm_only_adds_realms_and_mappings() -> None:
    lab = kc.WinrmRealm("LAB.TEST", ("10.0.0.5:88",))
    c = kc.compose(["EXAMPLE.NET"], [CORP, lab])
    assert c is not None and c.warnings == ()
    assert c.text.startswith(GOLDEN_SSO_INFRA)  # [libdefaults] + default_realm exactly SSO's
    added = c.text[len(GOLDEN_SSO_INFRA) :]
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


def test_sso_realm_gets_the_credential_kdcs() -> None:
    """[hotfix 1.9.0.x] (was "SSO wins": the entry was dropped and the realm had no KDC at all,
    `realm_unknown`). SSO defines no [realms]: the SSO realm's entry carries the credential's
    KDCs, SSO's lines stay as they are, the default realm gets no [domain_realm] line."""
    same = kc.WinrmRealm("EXAMPLE.NET", ("dc9.example.net",))
    c = kc.compose(["EXAMPLE.NET", "OTHER.NET"], [same, CORP])
    assert c is not None and c.warnings == ()
    realms, maps = _profile(c.text)
    assert realms["EXAMPLE.NET"] == ["dc9.example.net"]
    assert set(maps.values()) == {"CORP.EXAMPLE"}  # the default realm is not mapped
    assert c.text.startswith(GOLDEN_SSO_INFRA)
    assert c.winrm_realms == ("EXAMPLE.NET", "CORP.EXAMPLE")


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
    assert text.startswith(GOLDEN_SSO_INFRA) and "CORP.EXAMPLE = {" in text
    assert stub.events == []
    # an SSO restart keeps WinRM's realms
    kc.write_sso(run, ["EXAMPLE.NET"])
    assert conf.read_text() == text
    # OFF again: SSO's file exactly
    stub.rt.features.values["infra_servers"] = False
    await kc.refresh(stub.rt)
    assert conf.read_text() == GOLDEN_SSO
    assert "KRB5_CONFIG" not in os.environ


async def test_sso_realm_credential_kdcs_written(stub: SimpleNamespace, tmp_path: Path) -> None:
    """[hotfix 1.9.0.x] (was a conflict event with the KDCs dropped): the SSO realm's KDCs from
    the credential are written after SSO's own lines; no warning event."""
    conf = tmp_path / "run" / "krb5.conf"
    kc.write_sso(tmp_path / "run", ["EXAMPLE.NET"])
    stub.rows = [{"auth": "kerberos", "username": "svc@EXAMPLE.NET", "kdc": ["dc9.example.net"]}]
    await kc.refresh(stub.rt)
    text = conf.read_text()
    assert text.startswith(GOLDEN_SSO_INFRA)
    assert _profile(text)[0]["EXAMPLE.NET"] == ["dc9.example.net"]
    assert stub.events == []
    stub.rows.append({"auth": "kerberos", "realm": "CORP.EXAMPLE", "kdc": ["dc1.corp.example"]})
    await kc.refresh(stub.rt)
    assert stub.events == [] and set(_profile(conf.read_text())[0]) == {
        "EXAMPLE.NET",
        "CORP.EXAMPLE",
    }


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
@pytest.mark.parametrize(
    ("realm", "kdc"),
    [
        ("CORP.EXAMPLE", "dc1.corp.example"),
        ("NET", "dc1.net"),  # the parent of SSO's example.net (network lead follow-up 2)
    ],
)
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
        if realm == "NET":  # SSO's own domain keeps its realm under the WinRM parent domain
            assert "    .example.net = EXAMPLE.NET\n" in text
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as c:
            r = await c.get("/api/auth/sso/kerberos", headers=neg("jdoe@EXAMPLE.NET"))
            assert r.status_code == 200, r.text
            assert r.json()["user"]["username"] == "jdoe"
            r = await c.get("/api/auth/sso/kerberos", headers=neg(f"jdoe@{realm}"))
            assert r.status_code == 401  # a WinRM realm is never an SSO realm
        # [1.11 stage D] no infra_servers toggle: the WinRM realm stays while its credential
        # exists; once the credential is gone the file is SSO's exactly
        pid = next(
            p["id"]
            for p in (await admin.get("/api/connection-profiles")).json()["items"]
            if p["name"] == "corp"
        )
        assert (await admin.delete(f"/api/connection-profiles/{pid}")).status_code == 204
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


def test_parent_domain_keeps_sso_domain_mapping() -> None:
    parent = kc.WinrmRealm("EXAMPLE.COM", ("dc1.example.com",))
    c = kc.compose(["CORP.EXAMPLE.COM"], [parent])
    assert c is not None and c.warnings == ()
    sso_part = kp.krb5_conf("CORP.EXAMPLE.COM") + "\n".join(kc.QUALIFY_SHORTNAME) + "\n"
    assert c.text.startswith(sso_part)  # SSO's part untouched (+ qualify_shortname)
    tail = c.text[len(sso_part) :]
    assert tail.endswith(
        "[domain_realm]\n"
        "    .example.com = EXAMPLE.COM\n"
        "    example.com = EXAMPLE.COM\n"
        "    # keeps corp.example.com on CORP.EXAMPLE.COM: added because WinRM realm EXAMPLE.COM"
        " is a parent domain\n"
        "    .corp.example.com = CORP.EXAMPLE.COM\n"
        "    corp.example.com = CORP.EXAMPLE.COM\n"
    )
    assert c.text.count("# keeps") == 1
    # unrelated domains add no SSO mapping nor comment (the earlier outputs are unchanged)
    c = kc.compose(["EXAMPLE.NET"], [CORP])
    assert ".example.net" not in c.text and "# keeps" not in c.text  # type: ignore[union-attr]
    # a child of the SSO domain needs none either (its own entry is the longer match)
    c = kc.compose(["EXAMPLE.COM"], [kc.WinrmRealm("CORP.EXAMPLE.COM", ("dc.corp.example.com",))])
    assert "    .example.com = EXAMPLE.COM" not in c.text  # type: ignore[union-attr]
    assert "# keeps" not in c.text  # type: ignore[union-attr]
    for sso in (["EXAMPLE.NET"], None):  # SSO alone / WinRM alone: never a `# keeps` comment
        c = kc.compose(sso, [] if sso else [CORP])
        assert c is not None and "# keeps" not in c.text
    assert "#" not in kc.compose(["EXAMPLE.NET"], []).text  # type: ignore[union-attr]


HOST_REALM = r"""
import ctypes, ctypes.util, sys
lib = ctypes.CDLL(ctypes.util.find_library("krb5") or "libkrb5.so.3")
ctx = ctypes.c_void_p()
assert lib.krb5_init_context(ctypes.byref(ctx)) == 0
out = []
for host in sys.argv[1:]:
    realms = ctypes.POINTER(ctypes.c_char_p)()
    rc = lib.krb5_get_host_realm(ctx, host.encode(), ctypes.byref(realms))
    out.append(realms[0].decode() if rc == 0 and realms and realms[0] else f"error {rc}")
    if rc == 0:
        lib.krb5_free_host_realm(ctx, realms)
print(" ".join(out))
"""


@pytest.mark.skipif(sys.platform == "win32", reason="MIT krb5 (libkrb5) on Linux")
def test_mit_maps_each_domain_to_its_realm(tmp_path: Path) -> None:
    """MIT's own host → realm lookup over the composed file: hosts of SSO's child domain keep
    SSO's realm, hosts of the WinRM parent domain (and its other children) get the WinRM one."""
    import ctypes.util

    if ctypes.util.find_library("krb5") is None:
        pytest.skip("libkrb5 not installed")
    with kc._state.lock:  # noqa: SLF001 - the WinRM side, as refresh() sets it
        kc._state.winrm = [kc.WinrmRealm("EXAMPLE.COM", ("dc1.example.com",))]  # noqa: SLF001
    conf = kc.write_sso(tmp_path / "run", ["CORP.EXAMPLE.COM"])
    env = dict(os.environ, KRB5_CONFIG=str(conf))
    env.pop("KRB5_TRACE", None)
    hosts = ["web.corp.example.com", "corp.example.com", "srv1.example.com", "db.lab.example.com"]
    r = subprocess.run(
        [sys.executable, "-c", HOST_REALM, *hosts], capture_output=True, text=True, env=env
    )
    assert r.returncode == 0, r.stderr
    assert r.stdout.split() == [
        "CORP.EXAMPLE.COM",
        "CORP.EXAMPLE.COM",
        "EXAMPLE.COM",
        "EXAMPLE.COM",
    ]


ACCEPT = r"""
import base64, sys
from netmon.auth.kerberos import gss_accept
tok = base64.b64decode(sys.stdin.readline().strip())
print(gss_accept(sys.argv[1], tok)[0])
"""


@pytest.mark.skipif(
    sys.platform == "win32" or importlib.util.find_spec("gssapi") is None,
    reason="needs Linux and python-gssapi",
)
def test_real_sso_acceptor_with_a_winrm_parent_realm(winrm_kdc: Any, tmp_path: Path) -> None:
    """The real SSO acceptor (no-name keytab credentials, ignore_acceptor_hostname) over the
    composed file with SSO's realm EXAMPLE.TEST and a WinRM realm TEST (its parent domain)."""
    port = (winrm_kdc.dir / "port").read_text().strip()
    with kc._state.lock:  # noqa: SLF001
        kc._state.winrm = [kc.WinrmRealm("TEST", (f"127.0.0.1:{port}",))]  # noqa: SLF001
    run = tmp_path / "run"
    conf = kc.write_sso(run, ["EXAMPLE.TEST"])
    text = _read(conf)
    assert "    .test = TEST" in text and "    .example.test = EXAMPLE.TEST" in text
    client = Path(__file__).resolve().parents[2] / "tests" / "sim" / "kdc" / "client_token.py"
    cenv = dict(os.environ, KRB5_CONFIG=str(winrm_kdc.krb5_conf))
    tok = subprocess.run(
        [sys.executable, str(client), "spnego", "--user", "jdoe", "--kdc-dir", str(winrm_kdc.dir)],
        capture_output=True, text=True, env=cenv,
    )  # fmt: skip
    assert tok.returncode == 0, tok.stderr
    b64 = tok.stdout.strip().split()[-1]
    aenv = dict(os.environ, KRB5_CONFIG=str(conf), KRB5RCACHEDIR=str(run))
    aenv.pop("KRB5_TRACE", None)
    r = subprocess.run(
        [sys.executable, "-c", ACCEPT, str(winrm_kdc.dir / "http.keytab")],
        input=b64 + "\n", capture_output=True, text=True, env=aenv,
        cwd=Path(__file__).resolve().parents[1],
    )  # fmt: skip
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "jdoe@EXAMPLE.TEST"


# ---------------------------------------------------------------- [infra-S5] db credentials
@pytest.fixture
def db_stub(stub: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    stub.db_rows = []
    stub.rt.features.values["infra_applications"] = False

    async def rows(_s: Any) -> list[Any]:
        return list(stub.db_rows)

    monkeypatch.setattr(kc, "db_rows", rows)
    monkeypatch.setattr(kc, "applications_on", lambda rt: rt.features.values["infra_applications"])
    return stub


async def test_db_realms_only_while_applications_on(
    db_stub: SimpleNamespace, tmp_path: Path
) -> None:
    """[infra-S5] A `db` Kerberos credential adds its realm / KDCs only while
    `infra_applications` is ON; OFF (with every infra area OFF) the SSO file stays
    byte-identical, also with a db row stored."""
    run = tmp_path / "run"
    conf = run / "krb5.conf"
    db_stub.rt.features.values["infra_servers"] = False
    db_stub.db_rows = [
        {"auth": "kerberos", "realm": "SQL.EXAMPLE", "kdc": ["dc1.sql.example"], "port": 1433},
        {"auth": "sql", "username": "sa@IGNORED.EXAMPLE"},
    ]
    # no SSO, everything OFF: no file
    assert await kc.refresh(db_stub.rt) is None and not conf.exists()
    kc.write_sso(run, ["EXAMPLE.NET"])
    before = conf.stat().st_mtime_ns
    await kc.refresh(db_stub.rt)
    assert conf.read_text() == GOLDEN_SSO and conf.stat().st_mtime_ns == before
    # applications ON: the db realm is added after SSO's text (a SQL login adds nothing)
    db_stub.rt.features.values["infra_applications"] = True
    await kc.refresh(db_stub.rt)
    text = conf.read_text()
    assert text.startswith(GOLDEN_SSO_INFRA) and "SQL.EXAMPLE = {" in text
    assert "dc1.sql.example" in text and "IGNORED" not in text
    # with WinRM's realms too: both, one entry per realm, KDC lists joined
    db_stub.rt.features.values["infra_servers"] = True
    db_stub.rows = [{"auth": "kerberos", "realm": "SQL.EXAMPLE", "kdc": ["dc2.sql.example"]}]
    await kc.refresh(db_stub.rt)
    text = conf.read_text()
    assert text.count("SQL.EXAMPLE = {") == 1
    assert "dc1.sql.example" in text and "dc2.sql.example" in text
    # applications OFF again (servers OFF): SSO's file exactly
    db_stub.rt.features.values["infra_servers"] = False
    db_stub.rt.features.values["infra_applications"] = False
    await kc.refresh(db_stub.rt)
    assert conf.read_text() == GOLDEN_SSO


async def test_db_sso_realm_kdcs_written(db_stub: SimpleNamespace, tmp_path: Path) -> None:
    """[hotfix 1.9.0.x] A db credential of the SSO realm: its KDCs are written (SSO defines
    none); an unsafe realm is still refused with a warning."""
    run = tmp_path / "run"
    kc.write_sso(run, ["EXAMPLE.NET"])
    db_stub.rt.features.values["infra_servers"] = False
    db_stub.rt.features.values["infra_applications"] = True
    db_stub.db_rows = [
        {"auth": "kerberos", "realm": "EXAMPLE.NET", "kdc": ["evil.example.net"]},
        {"auth": "kerberos", "realm": "BAD\n[libdefaults]"},
    ]
    await kc.refresh(db_stub.rt)
    text = (run / "krb5.conf").read_text()
    assert text.startswith(GOLDEN_SSO_INFRA)  # SSO's lines unchanged
    assert _profile(text)[0] == {"EXAMPLE.NET": ["evil.example.net"]}
    assert "BAD" not in text
    assert any("SQL Server Kerberos realm" in e for e in db_stub.events)


async def test_db_and_winrm_same_realm_stable(db_stub: SimpleNamespace, tmp_path: Path) -> None:
    """[infra-S5] A winrm and a db credential naming the same realm with different KDCs: one
    realm entry, the KDC list in a stable order (winrm's first); refreshes with nothing changed
    neither rewrite the file (mtime unchanged) nor raise a warning event."""
    run = tmp_path / "run"
    conf = run / "krb5.conf"
    kc.write_sso(run, ["EXAMPLE.NET"])
    db_stub.rt.features.values["infra_servers"] = True
    db_stub.rt.features.values["infra_applications"] = True
    db_stub.rows = [{"auth": "kerberos", "realm": "CORP.EXAMPLE", "kdc": ["dc1.corp.example"]}]
    db_stub.db_rows = [{"auth": "kerberos", "realm": "corp.example", "kdc": ["dc9.corp.example"]}]
    await kc.refresh(db_stub.rt)
    text = conf.read_text()
    assert text.count("CORP.EXAMPLE = {") == 1
    assert text.index("dc1.corp.example") < text.index("dc9.corp.example")
    before = conf.stat().st_mtime_ns
    for _ in range(3):
        await kc.refresh(db_stub.rt)
        assert conf.read_text() == text
    assert conf.stat().st_mtime_ns == before
    assert db_stub.events == []


# ---------------------------------------------------------------- [infra-S6] psrp credentials
async def test_psrp_realms_only_while_both_toggles_on(
    db_stub: SimpleNamespace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[infra-S6] A `psrp` credential (Kerberos only, no `auth` stored) adds its realm / KDCs
    only while `infra_applications` and `infra_mgmt_cmdlets` are both ON; otherwise the SSO
    file stays byte-identical. [hotfix 1.9.0.x] the SSO realm's KDCs are written too."""
    rows = [
        {"username": "svc@EXCH.EXAMPLE", "realm": "EXCH.EXAMPLE", "kdc": ["dc1.exch.example"],
         "transport": "https"},
        {"realm": "EXAMPLE.NET", "kdc": ["evil.example.net"]},
    ]  # fmt: skip

    async def psrp_rows(_s: Any) -> list[Any]:
        return [{**r, "auth": "kerberos"} for r in rows]

    monkeypatch.setattr(kc, "psrp_rows", psrp_rows)
    monkeypatch.setattr(
        kc,
        "mgmt_cmdlets_on",
        lambda rt: (
            bool(rt.features.values.get("infra_applications"))
            and bool(rt.features.values.get("infra_mgmt_cmdlets"))
        ),
    )
    run = tmp_path / "run"
    conf = run / "krb5.conf"
    feats = db_stub.rt.features.values
    feats["infra_servers"] = False
    kc.write_sso(run, ["EXAMPLE.NET"])
    for apps, mgmt in ((False, False), (True, False), (False, True)):
        feats["infra_applications"], feats["infra_mgmt_cmdlets"] = apps, mgmt
        await kc.refresh(db_stub.rt)
        assert conf.read_text() == GOLDEN_SSO, (apps, mgmt)
    feats["infra_applications"], feats["infra_mgmt_cmdlets"] = True, True
    await kc.refresh(db_stub.rt)
    text = conf.read_text()
    assert text.startswith(GOLDEN_SSO_INFRA) and "EXCH.EXAMPLE = {" in text
    assert _profile(text)[0] == {
        "EXCH.EXAMPLE": ["dc1.exch.example"],
        "EXAMPLE.NET": ["evil.example.net"],
    }
    feats["infra_mgmt_cmdlets"] = False
    await kc.refresh(db_stub.rt)
    assert conf.read_text() == GOLDEN_SSO
    feats.pop("infra_mgmt_cmdlets", None)


SHORT_NAME_SPN = r"""
import sys, gssapi
n = gssapi.Name("HTTP@" + sys.argv[1], gssapi.NameType.hostbased_service)
print(str(n.canonicalize(gssapi.MechType.kerberos)).split("@")[0])
"""


@pytest.mark.skipif(
    sys.platform == "win32" or importlib.util.find_spec("gssapi") is None,
    reason="needs Linux and python-gssapi",
)
def test_mit_keeps_a_short_name_as_entered(tmp_path: Path) -> None:
    """[infra-S6] MIT's own name for a short host under a DNS search domain (LOCALDOMAIN, as on a
    CI runner): the SSO-only file lets krb5 >= 1.18 append it; the file with infra realms keeps
    `HTTP/exch01` as entered."""

    def spn(conf: Path) -> str:
        env = dict(os.environ, KRB5_CONFIG=str(conf), LOCALDOMAIN="corp.test")
        env.pop("KRB5_TRACE", None)
        r = subprocess.run(
            [sys.executable, "-I", "-c", SHORT_NAME_SPN, "exch01"],
            capture_output=True, text=True, env=env,
        )  # fmt: skip
        assert r.returncode == 0, r.stderr
        return r.stdout.strip()

    sso = kc.write_sso(tmp_path / "sso", ["EXAMPLE.NET"])
    before = spn(sso)
    if before == "HTTP/exch01":
        pytest.skip("this krb5 does not qualify short names (< 1.18)")
    assert before == "HTTP/exch01.corp.test"
    kc.reset()
    with kc._state.lock:  # noqa: SLF001 - the WinRM side, as refresh() sets it
        kc._state.winrm = [CORP]  # noqa: SLF001
    assert spn(kc.write_sso(tmp_path / "infra", ["EXAMPLE.NET"])) == "HTTP/exch01"
