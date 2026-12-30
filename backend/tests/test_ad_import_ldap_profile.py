"""[1.11 stage G] LDAP connections in one list (api.md § [1.11 stage G]; design-1.11 §11): the AD
computer import picks its connection from the LDAP connection profiles (`source: ldap_profile`).
The request names only the profile; the stored password goes only to the profile's own server;
connection fields are refused; `sources.ldap_profiles` lists the connections without the bind
name or the password; the 1.10 sources keep working."""

from __future__ import annotations

from typing import Any

import httpx

from tests.conftest import requires_db
from tests.test_infra_ad_import import BASE, FLT, servers, windows_ad  # noqa: F401 - fixtures

UPN = "svc-read@example.test"


async def _ldap_profile(admin: httpx.AsyncClient, srv: Any, ca: str, pw: str) -> int:
    r = await admin.post(
        "/api/connection-profiles",
        json={"kind": "ldap", "name": "Example directory",
              "credentials": {"source": "credential", "hosts": ["localhost"],
                              "port": srv.ldaps_port, "security": "ldaps", "username": UPN,
                              "password": pw, "ca_pem": ca}},
    )  # fmt: skip
    assert r.status_code == 201, r.text
    return int(r.json()["id"])


@requires_db
async def test_ldap_profile_source(
    rt: Any,
    servers: httpx.AsyncClient,  # noqa: F811
    windows_ad: tuple[Any, str, str],  # noqa: F811
) -> None:
    admin = servers
    srv, ca, pw = windows_ad
    pid = await _ldap_profile(admin, srv, ca, pw)
    # the list: the connection without its login
    r = await admin.get("/api/discovery/ad-import/sources")
    assert r.status_code == 200, r.text
    lp = r.json()["ldap_profiles"]
    assert lp == [{"id": pid, "name": "Example directory", "source": "credential",
                   "hosts": ["localhost"], "domain": None, "security": "ldaps"}]  # fmt: skip
    assert UPN not in r.text and pw not in r.text and "password" not in r.text
    body = {"source": "ldap_profile", "credential": {"profile_id": pid}, "base_dn": BASE,
            "filter": FLT}  # fmt: skip
    r = await admin.post("/api/discovery/ad-import/preview", json=body)
    assert r.status_code == 200, r.text
    pv = r.json()
    assert pv["root_dn"] == BASE and pv["total"] == 25
    binds = [b for b in srv.binds if not b["password_empty"]]
    assert binds and binds[-1]["name"] == UPN  # the profile's login, to the profile's server
    # no connection field with this source: the password never goes to a typed server
    for k, v in (("dc_host", "evil.example"), ("password", "x"), ("tls", "ldaps"),
                 ("pinned_sha256", "a" * 64), ("ca_pem", "x"), ("port", 636)):  # fmt: skip
        n = len(srv.binds)
        r = await admin.post("/api/discovery/ad-import/preview", json={**body, k: v})
        assert r.status_code == 422, (k, r.text)
        assert r.json()["error"]["details"][0]["loc"] == ["body", k]
        assert len(srv.binds) == n
    # the credential must name an LDAP profile
    r = await admin.post("/api/discovery/ad-import/preview",
                         json={**body, "credential": {"device_id": 1}})  # fmt: skip
    assert r.status_code == 422
    w = await admin.post("/api/connection-profiles", json={"kind": "winrm", "name": "win",
                         "credentials": {"auth": "kerberos", "username": "u", "password": "p",
                                         "realm": "EXAMPLE.TEST"}})  # fmt: skip
    assert w.status_code == 201, w.text
    r = await admin.post("/api/discovery/ad-import/preview",
                         json={**body, "credential": {"profile_id": w.json()["id"]}})  # fmt: skip
    assert r.status_code == 404
    r = await admin.post("/api/discovery/ad-import/preview",
                         json={**body, "credential": {"profile_id": 999999}})  # fmt: skip
    assert r.status_code == 404
    # the OU tree and the import through the same connection; the audit names the source only
    r = await admin.post("/api/discovery/ad-import/ou-tree",
                         json={"source": "ldap_profile", "credential": {"profile_id": pid},
                               "base_dn": None})  # fmt: skip
    assert r.status_code == 200, r.text
    assert r.json()["root_dn"] == "DC=example,DC=test"
    g = (await admin.post("/api/groups", json={"name": "AD via list", "parent_id": None})).json()
    r = await admin.post("/api/discovery/ad-import", json={**body, "group_id": g["id"]})
    assert r.status_code == 201, r.text
    assert r.json()["created"] == 25
    from sqlalchemy import text

    async with rt.sessionmaker() as s:
        rows = (await s.execute(text("SELECT CAST(changes AS text) FROM audit_log "
                "WHERE action = 'infra_servers.ad_import'"))).scalars().all()  # fmt: skip
    assert len(rows) == 1 and "ldap_profile" in rows[0]
    assert UPN not in rows[0] and pw not in rows[0]


@requires_db
async def test_ldap_profile_wrong_password_is_a_bind_error(
    rt: Any,
    servers: httpx.AsyncClient,  # noqa: F811
    windows_ad: tuple[Any, str, str],  # noqa: F811
) -> None:
    admin = servers
    srv, ca, _pw = windows_ad
    pid = await _ldap_profile(admin, srv, ca, "not-the-password")
    r = await admin.post("/api/discovery/ad-import/preview",
                         json={"source": "ldap_profile", "credential": {"profile_id": pid},
                               "base_dn": BASE, "filter": FLT})  # fmt: skip
    assert r.status_code == 502, r.text
    d = r.json()["error"]["details"][0]
    assert d["step"] == "bind"
    assert "not-the-password" not in r.text
