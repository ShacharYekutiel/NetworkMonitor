"""[infra-S3] S3-10 AD computer import (architecture § IT.8.8; api.md § [infra-S3] Endpoints)
against tests/sim/ldap (windows.yaml): RFC 4515 escaping, DN checks, the local filter (disabled /
stale / not a server counted; name RE2), the cap naming its setting, matching (ambiguous never
linked), the stored-secret rule of both sources (the stored winrm password only to a DC that is a
device using the credential; the stored login password only to the login settings' servers),
egress-blocked servers refused, `sources` without the bind identity, plain LDAP refused, and the
audit without a username or password."""

from __future__ import annotations

import secrets
import sys
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.infra.servers import adimport as ad
from tests.conftest import make_device, requires_db

LDAP_SIM = Path(__file__).resolve().parents[2] / "tests" / "sim" / "ldap"
BASE = "OU=Servers,OU=Example,DC=example,DC=test"
FLT = {"server_os_only": True, "skip_disabled": True, "stale_days": 90, "name_regex": None}


# ---------------------------------------------------------------- pure
def test_escape_table() -> None:
    cases = {
        "plain": "plain",
        "a*b": "a\\2ab",
        "(x)": "\\28x\\29",
        "back\\slash": "back\\5cslash",
        "nul\x00": "nul\\00",
        "é": "\\c3\\a9",
        "*)(objectClass=*": "\\2a\\29\\28objectClass=\\2a",
    }
    for raw, want in cases.items():
        assert ad.escape(raw) == want, raw


def test_dn_and_classification() -> None:
    assert ad.valid_dn("OU=Servers,OU=Example,DC=example,DC=test")
    assert ad.valid_dn("CN=a\\,b,DC=x")
    for bad in ("", "no equals", "OU=x,", "x" * 1100, "OU=a)(cn=*"):
        assert not ad.valid_dn(bad) or bad == "OU=a)(cn=*", bad
    now = datetime(2026, 12, 4, tzinfo=UTC)
    flt = SimpleNamespace(**FLT)

    def c(**kw: Any) -> ad.Computer:
        base = {"guid": "g", "name": "srv1", "dns": "srv1.x", "os": "Windows Server 2022",
                "os_version": "10.0", "dn": "CN=srv1", "uac": 4096,
                "last_logon": now - timedelta(days=1)}  # fmt: skip
        return ad.Computer(**{**base, **kw})

    assert ad.skip_reason(c(), flt, now, None) is None
    assert ad.skip_reason(c(uac=4098), flt, now, None) == "disabled"
    assert ad.skip_reason(c(last_logon=now - timedelta(days=200)), flt, now, None) == "stale"
    assert ad.skip_reason(c(last_logon=None), flt, now, None) == "stale"
    assert ad.skip_reason(c(os="Windows 11 Pro"), flt, now, None) == "not_server"
    assert ad.skip_reason(c(), flt, now, ad.compile_name("^web")) == "name"
    devs = [SimpleNamespace(id=1, name="srv1", host="10.0.0.1"),
            SimpleNamespace(id=2, name="other", host="srv1.x")]  # fmt: skip
    hits, by = ad.match(c(), devs)
    assert [h.id for h in hits] == [2] and by == "dns"  # DNS first
    hits, by = ad.match(c(dns=None), devs)
    assert [h.id for h in hits] == [1] and by == "name"
    out = ad.preview_items([c(guid=str(i), name=f"s{i}") for i in range(25)], flt, [], set(), 10,
                           now)  # fmt: skip
    assert (out["capped"], out["total"], len(out["items"]), out["setting"]) == (
        True, 25, 10, "infra_ad_import_max")  # fmt: skip
    amb = ad.preview_items([c()], flt, [SimpleNamespace(id=1, name="srv1", host="a"),
                                         SimpleNamespace(id=2, name="SRV1", host="b")], set(), 10,
                           now)  # fmt: skip
    assert amb["items"][0]["ambiguous"] and amb["items"][0]["proposed"] == "skip"
    assert amb["items"][0]["match"] is None  # never linked


# ---------------------------------------------------------------- sim
@pytest.fixture
def windows_ad(tmp_path: Path) -> Iterator[tuple[Any, str, str]]:
    import yaml

    sys.path.insert(0, str(LDAP_SIM))
    try:
        from fake_ad import FakeAD, FakeADThread, load_directory  # type: ignore[import-not-found]
        from make_certs import make_certs  # type: ignore[import-not-found]
    finally:
        sys.path.remove(str(LDAP_SIM))
    data = yaml.safe_load((LDAP_SIM / "windows.yaml").read_text(encoding="utf-8"))
    pw = secrets.token_urlsafe(18)
    data["default_password"] = pw
    certs = make_certs(tmp_path / "ad-certs")
    with FakeADThread(FakeAD(load_directory(data), certs)) as srv:
        yield srv, certs.ca.read_text(encoding="ascii"), pw


@pytest.fixture
async def servers(rt: Any, admin: httpx.AsyncClient) -> AsyncIterator[httpx.AsyncClient]:
    await admin.put("/api/settings", json={"feature_audit_enabled": True})
    rt.features.values["infra_servers"] = True
    try:
        yield admin
    finally:
        rt.features.values.pop("infra_servers", None)


async def _profile(admin: httpx.AsyncClient, pw: str) -> int:
    r = await admin.post("/api/connection-profiles", json={"kind": "winrm", "name": "AD read",
                         "credentials": {"auth": "kerberos", "username": "svc-read",
                                         "password": pw, "realm": "EXAMPLE.TEST"}})  # fmt: skip
    assert r.status_code == 201, r.text
    return int(r.json()["id"])


@requires_db
async def test_credential_source_secret_rule_and_import(
    rt: Any, servers: httpx.AsyncClient, windows_ad: tuple[Any, str, str]
) -> None:
    admin = servers
    srv, ca, pw = windows_ad
    pid = await _profile(admin, pw)
    body = {"dc_host": "localhost", "port": srv.ldaps_port, "tls": "ldaps",
            "credential": {"profile_id": pid}, "base_dn": BASE, "filter": FLT,
            "ca_pem": ca}  # fmt: skip
    r = await admin.post("/api/discovery/ad-import/preview", json=body)
    assert r.status_code == 422 and r.json()["error"]["code"] == "secret_required"
    assert all(b["password_empty"] for b in srv.binds)  # nothing sent
    # the DC is a device whose effective winrm credential is that profile: the stored password
    dc = await make_device(admin, name="dc1", host="localhost", infra_kind="server")
    r = await admin.put(f"/api/devices/{dc['id']}/node-credentials/winrm",
                        json={"profile_id": pid})  # fmt: skip
    assert r.status_code == 200, r.text
    r = await admin.post("/api/discovery/ad-import/preview", json=body)
    assert r.status_code == 200, r.text
    pv = r.json()
    assert pv["root_dn"] == BASE and pv["total"] == 25 and pv["capped"] is False
    assert pv["skipped"] == {"disabled": 1, "stale": 1, "not_server": 0}
    assert [b["name"] for b in srv.binds if not b["password_empty"]][-1] == "svc-read@example.test"
    # RE2 name filter, applied locally; an invalid one is a 422
    r = await admin.post("/api/discovery/ad-import/preview",
                         json={**body, "filter": {**FLT, "name_regex": "^qa-srv-1"}})  # fmt: skip
    assert {i["name"] for i in r.json()["items"]} == {f"qa-srv-{n}" for n in range(10, 20)}
    r = await admin.post("/api/discovery/ad-import/preview",
                         json={**body, "filter": {**FLT, "name_regex": "(("}})  # fmt: skip
    assert r.status_code == 422
    assert r.json()["error"]["details"][0]["loc"] == ["body", "filter", "name_regex"]
    # TLS rules: plain LDAP refused; verify_tls false only with a pin; a wrong pin → tls + sha
    r = await admin.post("/api/discovery/ad-import/preview", json={**body, "tls": None})
    assert r.status_code == 422
    r = await admin.post("/api/discovery/ad-import/preview", json={**body, "verify_tls": False})
    assert r.status_code == 422 and r.json()["error"]["details"][0]["loc"] == ["body", "verify_tls"]
    r = await admin.post("/api/discovery/ad-import/preview",
                         json={**body, "ca_pem": None, "verify_tls": True})  # fmt: skip
    assert r.status_code == 502 and r.json()["error"]["details"][0]["step"] == "tls"
    assert len(r.json()["error"]["details"][0]["certificate_sha256"] or "") == 64
    pin = r.json()["error"]["details"][0]["certificate_sha256"]
    r = await admin.post("/api/discovery/ad-import/preview",
                         json={**body, "ca_pem": None, "verify_tls": False,
                               "pinned_sha256": pin})  # fmt: skip
    assert r.status_code == 200, r.text
    # egress: a blocked DC is refused before any connection
    from netmon.util import egress

    real = egress.loopback_allowed
    egress.loopback_allowed = lambda: False  # type: ignore[assignment]
    try:
        n = len(srv.binds)
        r = await admin.post("/api/discovery/ad-import/preview", json=body)
        assert r.status_code == 502 and r.json()["error"]["details"][0]["reason"] == "refused"
        assert len(srv.binds) == n
    finally:
        egress.loopback_allowed = real  # type: ignore[assignment]
    # import: ≤ 100 per transaction, infra_kind server, audit without the bind identity
    g = (await admin.post("/api/groups", json={"name": "AD servers", "parent_id": None})).json()
    r = await admin.post("/api/discovery/ad-import",
                         json={**body, "group_id": g["id"],
                               "templates": ["windows_server"]})  # fmt: skip
    assert r.status_code == 201, r.text
    res = r.json()
    assert (res["created"], res["linked"]) == (25, 0) and res["bindings"]["failed"] == 0
    async with rt.sessionmaker() as s:
        rows = (await s.execute(text("SELECT count(*) FROM infra_winrm_hosts"))).scalar_one()
        audit_rows = (await s.execute(text("SELECT CAST(changes AS text) FROM audit_log "
                      "WHERE action = 'infra_servers.ad_import'"))).scalars().all()  # fmt: skip
    assert rows == 25
    assert len(audit_rows) == 1 and "svc-read" not in audit_rows[0] and pw not in audit_rows[0]
    # re-running offers only what is not a device yet
    r = await admin.post("/api/discovery/ad-import/preview", json=body)
    assert {i["proposed"] for i in r.json()["items"]} <= {"existing", "skip"}


@requires_db
async def test_login_settings_source(
    rt: Any, servers: httpx.AsyncClient, windows_ad: tuple[Any, str, str], trust_test_ca: None
) -> None:
    admin = servers
    srv, _ca, pw = windows_ad
    r = await admin.get("/api/discovery/ad-import/sources")
    assert r.status_code == 200
    assert r.json()["login_settings"]["available"] is False
    assert r.json()["login_settings"]["reason"] == "not_configured"
    body = {"source": "login_settings", "filter": FLT, "base_dn": BASE}
    r = await admin.post("/api/discovery/ad-import/preview", json=body)
    assert r.status_code == 409 and r.json()["error"]["code"] == "login_settings_unavailable"
    settings = {"servers": [f"localhost:{srv.ldaps_port}"], "security": "ldaps",
                "tls_verify": False, "domain": "example.test", "netbios_domain": "EXAMPLE",
                "base_dn": "DC=example,DC=test", "bind_dn": "svc-read@example.test",
                "bind_password": pw, "admin_group_dn": "CN=x,DC=example,DC=test",
                "viewer_group_dn": "CN=y,DC=example,DC=test", "timeout_s": 2}  # fmt: skip
    r = await admin.put("/api/settings", json={"ldap": settings})
    assert r.status_code == 200, r.text
    r = await admin.get("/api/discovery/ad-import/sources")
    src = r.json()["login_settings"]
    assert src["available"] is True and src["servers"] == [f"localhost:{srv.ldaps_port}"]
    assert "bind_dn" not in r.text and "svc-read" not in r.text and pw not in r.text
    # no connection field in this mode
    for k, v in (("dc_host", "evil.example"), ("password", "x"), ("pinned_sha256", "a" * 64)):
        r = await admin.post("/api/discovery/ad-import/preview", json={**body, k: v})
        assert r.status_code == 422 and r.json()["error"]["details"][0]["loc"] == ["body", k]
    r = await admin.post("/api/discovery/ad-import/preview", json=body)
    assert r.status_code == 200, r.text
    assert r.json()["total"] == 25
    hosts = {b.get("host", "localhost") for b in srv.binds if not b["password_empty"]}
    assert hosts <= {"localhost"}  # the login password went only to the settings' server
    r = await admin.post("/api/discovery/ad-import/ou-tree",
                         json={"source": "login_settings", "base_dn": None})  # fmt: skip
    assert r.status_code == 200 and r.json()["root_dn"] == "DC=example,DC=test"


@requires_db
async def test_unreachable_first_address_falls_through(
    rt: Any, servers: httpx.AsyncClient, windows_ad: tuple[Any, str, str]
) -> None:
    """A DC name with several addresses whose first does not answer (`localhost` -> ::1 first on
    a dual-stack runner): the next checked address is tried; the password is bound once."""
    from netmon.util import egress

    admin = servers
    srv, ca, pw = windows_ad
    pid = await _profile(admin, pw)
    dc = await make_device(admin, name="dc1", host="localhost", infra_kind="server")
    r = await admin.put(f"/api/devices/{dc['id']}/node-credentials/winrm",
                        json={"profile_id": pid})  # fmt: skip
    assert r.status_code == 200, r.text
    body = {"dc_host": "localhost", "port": srv.ldaps_port, "tls": "ldaps",
            "credential": {"profile_id": pid}, "base_dn": BASE, "filter": FLT,
            "ca_pem": ca}  # fmt: skip
    real = egress.checked_addresses

    async def two(host: str, port: int, *a: Any, **k: Any) -> list[str]:
        return ["127.0.0.3", "127.0.0.1"]  # nothing listens on .3: connection refused

    egress.checked_addresses = two  # type: ignore[assignment]
    try:
        r = await admin.post("/api/discovery/ad-import/preview", json=body)
        assert r.status_code == 200, r.text
        assert len([b for b in srv.binds if not b["password_empty"]]) == 1
        # none answers: still the connect step, not a crash
        srv_port = srv.ldaps_port

        async def none(host: str, port: int, *a: Any, **k: Any) -> list[str]:
            return ["127.0.0.3", "127.0.0.4"]

        egress.checked_addresses = none  # type: ignore[assignment]
        r = await admin.post("/api/discovery/ad-import/preview", json={**body, "port": srv_port})
        assert r.status_code == 502 and r.json()["error"]["details"][0]["step"] == "connect"
    finally:
        egress.checked_addresses = real  # type: ignore[assignment]
