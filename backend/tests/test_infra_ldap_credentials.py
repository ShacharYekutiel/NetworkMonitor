"""[infra-S6] S6-03 credential kinds `ldap` and `psrp` (data-model § Credential kind `ldap` /
`psrp`; architecture § IT.11.4) and the S6 settings keys (§ IT.11.13): every `422` with its
`loc` (`plain_ldap_refused`, `login_settings_not_configured`, `https_required`, hosts XOR domain,
the UPN, password / keytab, KDC and DC hosts through the egress rules, the TLS rule), the
secrets write-only and sealed, the per-kind gates (`ldap`: `infra_applications`; `psrp`: both
toggles), and **NL-1**: a stored secret goes only with every value that decides where or how it
travels unchanged, to the credential's own DCs (never a typed host) and, for `psrp`, only to a
member server of the organisation — else `422 secret_required` and **no connection** (the test
runners are replaced by recorders that must stay empty)."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.api.errors import ApiError
from netmon.infra import credentials as cr
from netmon.infra.exchange import conntest
from tests.conftest import make_device, requires_db

PW = "ldap-pw-for-tests-only"  # test credential, never a real one
UPN = "reader@corp.example"
PIN = "cd" * 32
LOC = ("body", "credentials")


def _ldap(**kw: Any) -> cr.LdapIn:
    return cr.LdapIn.model_validate(kw)


def _psrp(**kw: Any) -> cr.PsrpIn:
    return cr.PsrpIn.model_validate(kw)


def _err(fn: Any) -> ApiError:
    with pytest.raises(ApiError) as e:
        fn()
    return e.value


BASE_LDAP = {"hosts": ["dc1.corp.example"], "username": UPN, "password": PW}
BASE_PSRP = {"username": UPN, "password": PW, "realm": "CORP.EXAMPLE"}


# ---------------------------------------------------------------- pure: ldap
def test_prepare_ldap() -> None:
    out = cr.prepare(_ldap(**BASE_LDAP), None, LOC)
    assert out == {
        "source": "credential", "hosts": ["dc1.corp.example"], "domain": None,
        "security": "ldaps", "port": None, "username": UPN, "password": PW,
        "verify_tls": True, "ca_pem": None, "pinned_sha256": None,
    }  # fmt: skip
    dom = cr.prepare(_ldap(domain="Corp.Example.", username=UPN, password=PW), None, LOC)
    assert dom["domain"] == "corp.example" and dom["hosts"] is None
    cases = [
        ({"username": UPN, "password": PW}, "hosts"),
        ({**BASE_LDAP, "domain": "corp.example"}, "domain"),
        ({**BASE_LDAP, "username": "reader"}, "username"),
        ({**BASE_LDAP, "username": "CORP\\reader"}, "username"),
        ({"hosts": ["dc1"], "username": UPN}, "password"),
        ({**BASE_LDAP, "domain": None, "hosts": ["bad host"]}, "hosts"),
        ({**BASE_LDAP, "verify_tls": False}, "verify_tls"),
        ({**BASE_LDAP, "pinned_sha256": "zz"}, "pinned_sha256"),
        ({"domain": "nodot", "username": UPN, "password": PW}, "domain"),
    ]
    for kw, field in cases:
        e = _err(lambda kw=kw: cr.prepare(_ldap(**kw), None, LOC))
        assert e.status == 422, kw
        assert e.details[0]["loc"][: len(LOC) + 1] == [*LOC, field], (kw, e.details)
    ok = cr.prepare(_ldap(**BASE_LDAP, verify_tls=False, pinned_sha256=PIN.upper()), None, LOC)
    assert ok["pinned_sha256"] == PIN and ok["verify_tls"] is False
    # write-only: omitted keeps, "" clears
    assert cr.prepare(_ldap(port=3269), out, LOC)["password"] == PW
    e = _err(lambda: cr.prepare(_ldap(password=""), out, LOC))
    assert e.details[0]["loc"] == [*LOC, "password"]


def test_plain_ldap_refused_by_name() -> None:
    for sec in ("none", "plain", "ldap", ""):
        e = _err(lambda s=sec: cr.prepare(_ldap(**BASE_LDAP, security=s), None, LOC))
        assert e.status == 422 and e.code == "plain_ldap_refused", sec
        assert e.details[0]["loc"] == [*LOC, "security"]
        assert set(e.details[0]["message_l10n"]) == {"en", "he"}
    st = cr.prepare(_ldap(**BASE_LDAP, security="StartTLS"), None, LOC)
    assert st["security"] == "starttls"


def test_dc_hosts_through_egress() -> None:
    for host in ("169.254.169.254", "metadata.google.internal"):
        e = _err(lambda h=host: cr.prepare(_ldap(hosts=[h], username=UPN, password=PW), None, LOC))
        assert e.details[0]["loc"] == [*LOC, "hosts", 0], (host, e.details)


def test_login_settings_takes_no_other_field() -> None:
    out = cr.prepare(_ldap(source="login_settings"), None, LOC)
    assert out["source"] == "login_settings" and out["password"] is None
    assert out["hosts"] is None and out["username"] is None
    for kw in ({"hosts": ["dc1"]}, {"username": UPN}, {"password": PW}, {"port": 636},
               {"security": "starttls"}, {"verify_tls": False}):  # fmt: skip
        e = _err(lambda kw=kw: cr.prepare(_ldap(source="login_settings", **kw), None, LOC))
        assert e.status == 422 and e.details[0]["loc"] == [*LOC, next(iter(kw))], kw


# ---------------------------------------------------------------- pure: psrp
def test_prepare_psrp() -> None:
    out = cr.prepare(_psrp(**BASE_PSRP), None, LOC)
    assert out["transport"] == "https" and out["port"] is None and out["password"] == PW
    assert out["keytab"] is None and out["kdc"] is None
    cases = [
        ({"password": PW}, "username"),
        ({"username": "DOMAIN\\x", "password": PW}, "username"),
        ({"username": UPN}, "password"),
        ({**BASE_PSRP, "verify_tls": False}, "verify_tls"),
        ({**BASE_PSRP, "keytab": "not base64!"}, "keytab"),
    ]
    for kw, field in cases:
        e = _err(lambda kw=kw: cr.prepare(_psrp(**kw), None, LOC))
        assert e.status == 422 and e.details[0]["loc"] == [*LOC, field], (kw, e.details)
    e = _err(lambda: cr.prepare(_psrp(**BASE_PSRP, kdc=["169.254.169.254"]), None, LOC))
    assert e.details[0]["loc"] == [*LOC, "kdc", 0]
    # Kerberos only: no `auth` field at all
    from pydantic import ValidationError

    for bad in ({"auth": "ntlm"}, {"transport": "ws"}, {"port": "443"}, {"verify_tls": "no"}):
        with pytest.raises(ValidationError):
            _psrp(**BASE_PSRP, **bad)


@pytest.fixture
def sealing() -> Any:
    from netmon.services import secretbox

    saved = secretbox.state()
    secretbox.configure("k" * 48, False)
    try:
        yield
    finally:
        secretbox.restore(saved)


def test_kinds_told_apart_and_session_secrets(sealing: None) -> None:
    lp = cr.prepare(_ldap(**BASE_LDAP, port=636), None, LOC)
    pp = cr.prepare(_psrp(**BASE_PSRP, port=443), None, LOC)
    w = cr.prepare(cr.WinrmIn(username="u", password=PW), None, LOC)
    v = cr.prepare(cr.VsphereIn(username="u", password=PW), None, LOC)
    s = cr.prepare(cr.StorageApiIn(username="u", password=PW), None, LOC)
    d = cr.prepare(cr.DbIn(username="u", password=PW), None, LOC)
    assert cr.is_ldap_data(lp) and cr.is_psrp_data(pp)
    for other in (w, v, s, d, pp):
        assert not cr.is_ldap_data(other)
    for other in (w, v, s, d, lp):
        assert not cr.is_psrp_data(other)
    for o, kind in ((cr.out(cr.seal(lp, "x:1"), "x:1"), "ldap"),
                    (cr.out(cr.seal(pp, "x:1"), "x:1"), "psrp")):  # fmt: skip
        assert o is not None and PW not in json.dumps(o), kind
        assert o["password"] is None and o["password_set"] is True
    assert "keytab_set" in (cr.out(cr.seal(pp, "x:1"), "x:1") or {})
    assert cr.SOURCE_KIND["ldap"] == "ldap" and cr.SOURCE_KIND["psrp"] == "psrp"
    assert cr.KIND_FEATURE == {**cr.KIND_FEATURE, "ldap": "infra_applications",
                               "psrp": "infra_mgmt_cmdlets"}  # fmt: skip
    sec = cr.ldap_session_secret(lp)
    assert set(sec) == {*cr.LDAP_PLAIN, "password"} and sec["password"] == PW
    ps = cr.psrp_session_secret(pp)
    assert ps["auth"] == "kerberos" and ps["password"] == PW and ps["transport"] == "https"
    # audit: the username is not logged in clear
    view = cr.audit_view(cr.seal(lp, "x:1"), "x:1") or {}
    assert "username" not in view and "username_enc" in view


# ---------------------------------------------------------------- pure: NL-1 merge gates
def test_ldap_gate_every_travel_change_needs_the_secret() -> None:
    eff = cr.prepare(_ldap(**BASE_LDAP), None, LOC)
    assert cr.ldap_merge_gate(eff, None) == eff  # unchanged: the stored secret may go
    assert cr.ldap_merge_gate(eff, {"hosts": [" DC1.corp.example"]})["hosts"]  # same host
    for change in (
        {"hosts": ["evil.example"]},
        {"hosts": ["dc1.corp.example", "dc2.corp.example"]},
        {"hosts": None, "domain": "corp.example"},
        {"port": 3269},
        {"security": "starttls"},
        {"verify_tls": False, "pinned_sha256": PIN},
        {"pinned_sha256": PIN},
        {"username": "other@corp.example"},
    ):
        e = _err(lambda c=change: cr.ldap_merge_gate(eff, c))
        assert e.status == 422 and e.code == "secret_required", change
        assert e.details == [{"loc": [*LOC, "password"], "msg": "required for these values"}]
    # a typed password sends nothing stored: any change is fine
    typed = cr.ldap_merge_gate(eff, {"hosts": ["dc9.corp.example"], "password": "typed"})
    assert typed["password"] == "typed" and typed["hosts"] == ["dc9.corp.example"]


def test_psrp_gate_every_travel_change_needs_the_secret() -> None:
    eff = cr.prepare(_psrp(**BASE_PSRP), None, LOC)
    assert cr.psrp_merge_gate(eff, {}) == eff
    for change in ({"realm": "OTHER.EXAMPLE"}, {"kdc": ["kdc.corp.example"]},
                   {"transport": "http"}, {"port": 8443}, {"pinned_sha256": PIN},
                   {"username": "x@corp.example"}):  # fmt: skip
        e = _err(lambda c=change: cr.psrp_merge_gate(eff, c))
        assert e.code == "secret_required", change


# ---------------------------------------------------------------- API
@pytest.fixture
async def infra(rt: Any, admin: httpx.AsyncClient) -> AsyncIterator[httpx.AsyncClient]:
    await admin.put("/api/settings", json={"feature_audit_enabled": True})
    rt.features.values["infra_applications"] = True
    rt.features.values["infra_mgmt_cmdlets"] = True
    try:
        yield admin
    finally:
        rt.features.values.pop("infra_applications", None)
        rt.features.values.pop("infra_mgmt_cmdlets", None)


@pytest.fixture
def runners(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, Any]]:
    """The test runners replaced by recorders: a refusal must leave this empty (no
    connection)."""
    calls: list[tuple[str, Any]] = []

    async def ldap_test(secret: Any, timeout_s: float = 20.0) -> dict[str, Any]:
        calls.append(("ldap", dict(secret)))
        return {"ok": True, "kind": "ldap", "server": "dc", "ms": 1, "steps": [], "org": None,
                "certificate_sha256": None, "address_tried": 1}  # fmt: skip

    async def psrp_test(rt: Any, server: Any, secret: Any, limits: Any) -> dict[str, Any]:
        calls.append(("psrp", {"server": dict(server), "secret": dict(secret)}))
        return {"ok": True, "kind": "psrp", "server": server["name"], "ms": 1, "steps": [],
                "privileges": {}, "certificate_sha256": None, "address_tried": 1}  # fmt: skip

    monkeypatch.setattr(conntest, "ldap_test", ldap_test)
    monkeypatch.setattr(conntest, "psrp_test", psrp_test)
    return calls


def _no_secret(obj: Any) -> None:
    assert PW not in json.dumps(obj)


@requires_db
async def test_profiles_write_only_sealed(rt: Any, infra: httpx.AsyncClient) -> None:
    for kind, creds in (("ldap", BASE_LDAP), ("psrp", BASE_PSRP)):
        body = {"kind": kind, "name": f"{kind} p", "credentials": creds}
        r = await infra.post("/api/connection-profiles", json=body)
        assert r.status_code == 201, r.text
        p = r.json()
        _no_secret(p)
        assert p["credentials"]["password_set"] is True and p["credentials"]["password"] is None
        async with rt.sessionmaker() as s:
            data = (
                await s.execute(
                    text("SELECT data FROM connection_profiles WHERE id = :i"), {"i": p["id"]}
                )
            ).scalar_one()
        assert "password" not in data and data["password_enc"]
    rows = (await infra.get("/api/audit", params={"entity_type": "connection_profile"})).json()
    _no_secret(rows)
    assert UPN not in json.dumps(rows)


@requires_db
async def test_save_time_refusals(infra: httpx.AsyncClient) -> None:
    d = await make_device(infra, name="org-save")
    url = f"/api/devices/{d['id']}/node-credentials"
    r = await infra.put(f"{url}/ldap", json={"credentials": {**BASE_LDAP, "security": "none"}})
    assert r.status_code == 422 and r.json()["error"]["code"] == "plain_ldap_refused", r.text
    # the AD login settings are not configured on a fresh install
    r = await infra.put(f"{url}/ldap", json={"credentials": {"source": "login_settings"}})
    assert r.status_code == 422, r.text
    assert r.json()["error"]["code"] == "login_settings_not_configured"
    # owner item 28: HTTP only while the protection is OFF
    r = await infra.put(f"{url}/psrp", json={"credentials": {**BASE_PSRP, "transport": "http"}})
    assert r.status_code == 422 and r.json()["error"]["code"] == "https_required", r.text
    assert r.json()["error"]["details"][0]["setting"] == "infra_exchange_psrp_https_only"
    await infra.put("/api/settings", json={"infra_exchange_psrp_https_only": False})
    try:
        r = await infra.put(f"{url}/psrp", json={"credentials": {**BASE_PSRP, "transport": "http"}})
        assert r.status_code == 200, r.text
        _no_secret(r.json())
    finally:
        await infra.put("/api/settings", json={"infra_exchange_psrp_https_only": True})


@requires_db
async def test_gates(rt: Any, admin: httpx.AsyncClient) -> None:
    d = await make_device(admin, name="org-gate")
    rt.features.values["infra_servers"] = True  # another area ON is not enough
    try:
        for kind, creds, feature in (
            ("ldap", BASE_LDAP, "infra_applications"),
            ("psrp", BASE_PSRP, "infra_applications"),  # both OFF: the area is named
        ):
            for method, url, body in (
                ("PUT", f"/api/devices/{d['id']}/node-credentials/{kind}", {"credentials": creds}),
                ("POST", "/api/connection-profiles", {"kind": kind, "name": "X",
                                                      "credentials": creds}),
                ("POST", "/api/connection-profiles/test", {"kind": kind, "device_id": d["id"],
                                                           "credentials": creds}),
            ):  # fmt: skip
                r = await admin.request(method, url, json=body)
                assert r.status_code == 409, (kind, url, r.text)
                assert r.json()["error"]["details"] == [{"feature": feature}]
        rt.features.values["infra_applications"] = True  # only the cmdlets toggle OFF
        r = await admin.put(
            f"/api/devices/{d['id']}/node-credentials/psrp", json={"credentials": BASE_PSRP}
        )
        assert r.status_code == 409
        assert r.json()["error"]["details"] == [{"feature": "infra_mgmt_cmdlets"}]
        r = await admin.put(
            f"/api/devices/{d['id']}/node-credentials/ldap", json={"credentials": BASE_LDAP}
        )
        assert r.status_code == 200, r.text
    finally:
        rt.features.values.pop("infra_servers", None)
        rt.features.values.pop("infra_applications", None)


async def _member(rt: Any, server_id: int, org_id: int) -> None:
    async with rt.sessionmaker() as s:
        await s.execute(
            text(
                "INSERT INTO infra_relations (from_device_id, kind, to_device_id, source) "
                "VALUES (:s, 'member_of', :o, 'ldap')"
            ),
            {"s": server_id, "o": org_id},
        )
        await s.commit()


@requires_db
async def test_nl1_ldap_connection_test(
    rt: Any, infra: httpx.AsyncClient, runners: list[tuple[str, Any]]
) -> None:
    org = await make_device(infra, name="org-nl1")
    other = await make_device(infra, name="other-nl1")
    r = await infra.put(
        f"/api/devices/{org['id']}/node-credentials/ldap", json={"credentials": BASE_LDAP}
    )
    assert r.status_code == 200, r.text
    url = "/api/connection-profiles/test"
    # a typed host never gets the stored secret (there is no typed host for ldap)
    r = await infra.post(url, json={"kind": "ldap", "host": "dc1.corp.example"})
    assert r.status_code == 422, r.text
    # every change of how the secret travels → secret_required, nothing sent
    for creds, port in (({"hosts": ["evil.example"]}, None), ({"security": "starttls"}, None),
                        ({"pinned_sha256": PIN}, None), (None, 3269),
                        ({"hosts": None, "domain": "corp.example"}, None)):  # fmt: skip
        body: dict[str, Any] = {"kind": "ldap", "device_id": org["id"]}
        if creds is not None:
            body["credentials"] = creds
        if port is not None:
            body["port"] = port
        r = await infra.post(url, json=body)
        assert r.status_code == 422 and r.json()["error"]["code"] == "secret_required", body
    # another device without its own ldap credential: no stored secret to use
    r = await infra.post(url, json={"kind": "ldap", "device_id": other["id"]})
    assert r.status_code == 422 and r.json()["error"]["code"] == "no_credentials"
    assert runners == []
    # unchanged: the stored secret goes to the credential's own DCs
    r = await infra.post(url, json={"kind": "ldap", "device_id": org["id"]})
    assert r.status_code == 200, r.text
    assert runners == [("ldap", {**cr.ldap_session_secret(cr.prepare(_ldap(**BASE_LDAP), None,
                                                                      LOC))})]  # fmt: skip
    # a saved profile: only for a device whose effective ldap credential it is
    body = {"kind": "ldap", "name": "dir", "credentials": BASE_LDAP}
    r = await infra.post("/api/connection-profiles", json=body)
    pid = r.json()["id"]
    runners.clear()
    r = await infra.post(f"/api/connection-profiles/{pid}/test", json={"device_id": other["id"]})
    assert r.status_code == 422 and r.json()["error"]["code"] == "secret_required", r.text
    r = await infra.post(f"/api/connection-profiles/{pid}/test", json={"host": "dc1"})
    assert r.status_code == 422
    assert runners == []


@requires_db
async def test_nl1_psrp_connection_test(
    rt: Any, infra: httpx.AsyncClient, runners: list[tuple[str, Any]]
) -> None:
    org = await make_device(infra, name="org-psrp")
    ex1 = await make_device(infra, name="ex1-psrp")
    stranger = await make_device(infra, name="stranger-psrp")
    r = await infra.put(
        f"/api/devices/{org['id']}/node-credentials/psrp", json={"credentials": BASE_PSRP}
    )
    assert r.status_code == 200, r.text
    url = "/api/connection-profiles/test"
    # no member yet
    r = await infra.post(url, json={"kind": "psrp", "device_id": org["id"]})
    assert r.status_code == 422, r.text
    await _member(rt, ex1["id"], org["id"])
    # a non-member server → secret_required, nothing sent
    r = await infra.post(
        url, json={"kind": "psrp", "device_id": org["id"], "server_device_id": stranger["id"]}
    )
    assert r.status_code == 422 and r.json()["error"]["code"] == "secret_required", r.text
    for creds in ({"transport": "http"}, {"realm": "OTHER.EXAMPLE"}, {"kdc": ["kdc1.corp.example"]},
                  {"pinned_sha256": PIN}):  # fmt: skip
        r = await infra.post(url, json={"kind": "psrp", "device_id": org["id"],
                                        "credentials": creds})  # fmt: skip
        assert r.status_code == 422 and r.json()["error"]["code"] == "secret_required", creds
    r = await infra.post(url, json={"kind": "psrp", "device_id": org["id"], "port": 8443})
    assert r.status_code == 422 and r.json()["error"]["code"] == "secret_required"
    r = await infra.post(url, json={"kind": "psrp", "host": "ex1.corp.example"})
    assert r.status_code == 422
    # server_device_id is psrp only
    r = await infra.post(url, json={"kind": "ldap", "device_id": org["id"],
                                    "server_device_id": ex1["id"]})  # fmt: skip
    assert r.status_code == 422
    assert runners == []
    # a member, unchanged: allowed (the first member by default)
    pick = {"kind": "psrp", "device_id": org["id"], "server_device_id": ex1["id"]}
    for body in ({"kind": "psrp", "device_id": org["id"]}, pick):
        r = await infra.post(url, json=body)
        assert r.status_code == 200, r.text
    assert [c[1]["server"]["device_id"] for c in runners] == [ex1["id"], ex1["id"]]
    assert all(c[1]["secret"]["auth"] == "kerberos" for c in runners)


@requires_db
async def test_psrp_connection_test_self_member(
    rt: Any, infra: httpx.AsyncClient, runners: list[tuple[str, Any]]
) -> None:
    """Owner finding (duplicate members): the organisation device that is one of its own servers
    (an `exchange_server` binding, in the organisation's `servers` set: `org.MEMBERS_SQL`) is a
    member for the PSRP test (NL-1) like any other; before that, `server_device_id` = the
    organisation stays refused, nothing sent."""
    org = await make_device(infra, name="org-self", host="ex1-self.corp.example")
    r = await infra.put(
        f"/api/devices/{org['id']}/node-credentials/psrp", json={"credentials": BASE_PSRP}
    )
    assert r.status_code == 200, r.text

    async def bind(tid: str) -> int:
        async with rt.sessionmaker() as s:
            bid = (
                await s.execute(
                    text(
                        "INSERT INTO template_bindings (device_id, template_id, "
                        "template_version, template_source, resolved, resolved_digest) VALUES "
                        "(:d, :t, 1, 'builtin', '{}'::jsonb, repeat('a', 64)) RETURNING id"
                    ),
                    {"d": org["id"], "t": tid},
                )
            ).scalar_one()
            await s.commit()
            return int(bid)

    bid = await bind("exchange_org")
    async with rt.sessionmaker() as s:
        sid = (
            await s.execute(
                text(
                    "INSERT INTO infra_instance_sets (binding_id, device_id, set_key, "
                    "max_instances, missing_policy) VALUES (:b, :d, 'servers', 100, 'warning') "
                    "RETURNING id"
                ),
                {"b": bid, "d": org["id"]},
            )
        ).scalar_one()
        await s.execute(
            text(
                "INSERT INTO infra_instances (set_id, key, label, attributes, first_seen, "
                "last_seen) VALUES (:s, 'g1', 'EX1-SELF', CAST(:a AS jsonb), now(), now())"
            ),
            {"s": sid, "a": json.dumps({"dns_name": "ex1-self.corp.example"})},
        )
        await s.commit()
    url = "/api/connection-profiles/test"
    pick = {"kind": "psrp", "device_id": org["id"], "server_device_id": org["id"]}
    r = await infra.post(url, json=pick)
    assert r.status_code == 422 and r.json()["error"]["code"] == "validation_error", r.text
    assert runners == []
    await bind("exchange_server")
    for body in ({"kind": "psrp", "device_id": org["id"]}, pick):
        r = await infra.post(url, json=body)
        assert r.status_code == 200, r.text
    assert [c[1]["server"]["device_id"] for c in runners] == [org["id"], org["id"]]


@requires_db
async def test_psrp_not_installed_without_the_library(
    rt: Any, infra: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without the PSRP library (psrpcore) the test answers `502 psrp_error` `not_installed`
    before anything is resolved or sent (B7's `conntest.run` checks it first)."""
    from netmon.infra.psrp import client as psrp_client

    monkeypatch.setattr(psrp_client, "installed", lambda: False)
    org = await make_device(infra, name="org-ni")
    ex = await make_device(infra, name="ex-ni")
    await infra.put(
        f"/api/devices/{org['id']}/node-credentials/psrp", json={"credentials": BASE_PSRP}
    )
    await _member(rt, ex["id"], org["id"])
    r = await infra.post("/api/connection-profiles/test",
                         json={"kind": "psrp", "device_id": org["id"]})  # fmt: skip
    assert r.status_code == 502, r.text
    err = r.json()["error"]
    assert err["code"] == "psrp_error" and err["details"][0]["reason"] == "not_installed"
    _no_secret(err)


@requires_db
async def test_login_settings_secret(rt: Any, admin: httpx.AsyncClient) -> None:
    """The `login_settings` source hands the AD login settings' own servers and bind account
    (read, never changed); not LDAPS / StartTLS → none."""
    from netmon.services import crypto
    from netmon.services import settings as settings_svc

    stored = {
        "servers": ["dc7.corp.example:3269", "dc8.corp.example"],
        "security": "ldaps",
        "tls_verify": True,
        "domain": "corp.example",
        "bind_dn": "svc@corp.example",
        "bind_password_enc": crypto.encrypt(rt.secret_key, PW, crypto.AAD_LDAP_BIND_PASSWORD),
    }
    async with rt.sessionmaker() as s:
        before = await settings_svc.get(s, "ldap")
        await settings_svc.put(s, "ldap", stored)
        await s.commit()
    try:
        async with rt.sessionmaker() as s:
            sec = await cr.login_settings_secret(s)
            assert sec is not None
            assert sec["hosts"] == ["dc7.corp.example", "dc8.corp.example"]
            assert sec["port"] == 3269 and sec["domain"] is None
            assert sec["username"] == "svc@corp.example" and sec["password"] == PW
            assert await cr.ldap_test_secret(s, {"source": "login_settings"}) == sec
            await settings_svc.put(s, "ldap", {**stored, "security": "none"})
            assert await cr.login_settings_secret(s) is None
            with pytest.raises(ApiError) as e:
                await cr.ldap_test_secret(s, {"source": "login_settings"})
            assert e.value.code == "login_settings_not_configured"
            await s.rollback()
    finally:
        async with rt.sessionmaker() as s:
            await settings_svc.put(s, "ldap", before)
            await s.commit()


# ---------------------------------------------------------------- settings (§ IT.11.13)
LIMITS_CONTRACT = {  # key: (default, minimum, maximum)
    "infra_ldap_page_size": (500, 1, 1000),
    "infra_ldap_timeout_s": (30, 1, 300),
    "infra_probe_timeout_s": (10, 1, 120),
    "infra_psrp_operation_timeout_s": (60, 5, 600),
    "infra_psrp_max_objects": (5000, 1, 100_000),
    "infra_exchange_privilege_check_interval_s": (86_400, 3600, 604_800),
    "infra_exchange_psrp_server_retry_s": (300, 60, 86_400),
    "infra_exchange_queue_warning": (100, 0, 1_000_000),
    "infra_exchange_queue_down": (500, 0, 1_000_000),
    "infra_exchange_poison_warning": (0, 0, 1_000_000),
    "infra_exchange_cert_warning_days": (60, 1, 3650),
    "infra_exchange_cert_down_days": (14, 0, 3650),
    "infra_first_run_concurrency": (4, 1, 1024),  # QA8 DEFECT_CONFIRM_BIND (B13)
    "infra_soon_queue_max": (1000, 1, 100_000),  # run_soon while the collector starts
}
FLAGS_CONTRACT = {"infra_mgmt_cmdlets_block_excess": True, "infra_exchange_psrp_https_only": True}
OTHER_CONTRACT = {
    "infra_exchange_db_not_preferred_status": "warning",
    "infra_exchange_maintenance_status": "warning",
}


def test_settings_registry_matches_the_contract() -> None:
    from netmon.services import settings as s

    assert s.EXCH_LIMITS == LIMITS_CONTRACT
    assert s.EXCH_FLAGS == FLAGS_CONTRACT
    assert s.EXCH_OTHER == OTHER_CONTRACT
    assert set(s.EXCH_REASONS) == set(LIMITS_CONTRACT) | set(FLAGS_CONTRACT) | set(OTHER_CONTRACT)
    assert all(20 < len(r) <= 160 for r in s.EXCH_REASONS.values())
    for other in (s.INFRA_LIMITS, s.VSPHERE_LIMITS, s.STORAGE_LIMITS, s.SERVERS_LIMITS,
                  s.SQL_LIMITS):  # fmt: skip
        assert not set(other) & set(LIMITS_CONTRACT)
    assert not set(s.ADAPTIVE_KEYS) & set(LIMITS_CONTRACT)
    # templates may name the owner-item settings (setting-backed bounds, status_from)
    from netmon.templates import schema2

    assert schema2.setting_kind("infra_exchange_queue_warning") == "number"
    assert schema2.setting_kind("infra_exchange_db_not_preferred_status") == "status"


@requires_db
async def test_settings_defaults_and_ranges(admin: httpx.AsyncClient) -> None:
    got = (await admin.get("/api/settings")).json()
    for key, (default, _lo, _hi) in LIMITS_CONTRACT.items():
        assert got[key] == default, key
    for key, default in {**FLAGS_CONTRACT, **OTHER_CONTRACT}.items():
        assert got[key] == default, key
    assert got["feature_infra_mgmt_cmdlets_enabled"] is False
    try:
        for key, (_d, lo, hi) in LIMITS_CONTRACT.items():
            if key in (
                "infra_exchange_queue_warning",
                "infra_exchange_queue_down",
                "infra_exchange_cert_warning_days",
                "infra_exchange_cert_down_days",
            ):
                continue  # the pairs below  # fmt: skip
            for good in (lo, hi):
                r = await admin.put("/api/settings", json={key: good})
                assert r.status_code == 200, (key, good, r.text)
            for bad in (lo - 1, hi + 1, "5", True):
                r = await admin.put("/api/settings", json={key: bad})
                assert r.status_code == 422, (key, bad)
                assert r.json()["error"]["details"][0]["loc"][:2] == ["body", key]
        for key in FLAGS_CONTRACT:
            for bad in (1, "true"):
                assert (await admin.put("/api/settings", json={key: bad})).status_code == 422
        for key in OTHER_CONTRACT:
            for good in ("down", "off", "warning"):
                r = await admin.put("/api/settings", json={key: good})
                assert r.status_code == 200 and r.json()[key] == good
            for bad in ("critical", "", 1, True):
                assert (await admin.put("/api/settings", json={key: bad})).status_code == 422
    finally:
        await admin.put("/api/settings", json={k: v[0] for k, v in LIMITS_CONTRACT.items()})
        await admin.put("/api/settings", json={**FLAGS_CONTRACT, **OTHER_CONTRACT})


@requires_db
async def test_settings_cross_key_rules(admin: httpx.AsyncClient) -> None:
    q_w, q_d = "infra_exchange_queue_warning", "infra_exchange_queue_down"
    c_w, c_d = "infra_exchange_cert_warning_days", "infra_exchange_cert_down_days"
    try:
        r = await admin.put("/api/settings", json={q_w: 50, q_d: 49})
        assert r.status_code == 422 and r.json()["error"]["details"][0]["loc"] == ["body", q_d]
        assert (await admin.put("/api/settings", json={q_w: 50, q_d: 50})).status_code == 200
        r = await admin.put("/api/settings", json={q_w: 51})  # against the stored down
        assert r.status_code == 422 and r.json()["error"]["details"][0]["loc"] == ["body", q_d]
        r = await admin.put("/api/settings", json={c_w: 30, c_d: 31})
        assert r.status_code == 422 and r.json()["error"]["details"][0]["loc"] == ["body", c_d]
        assert (await admin.put("/api/settings", json={c_w: 30, c_d: 30})).status_code == 200
        r = await admin.put("/api/settings", json={c_w: 29})
        assert r.status_code == 422 and r.json()["error"]["details"][0]["loc"] == ["body", c_d]
        got = (await admin.get("/api/settings")).json()
        assert (got[q_w], got[q_d], got[c_w], got[c_d]) == (50, 50, 30, 30)
    finally:
        await admin.put("/api/settings", json={q_w: 100, q_d: 500, c_w: 60, c_d: 14})


@requires_db
async def test_settings_reach_the_exec_ctx(rt: Any, admin: httpx.AsyncClient) -> None:
    """The LDAP / probe limits reach the collector's `ExecCtx` after a settings change (no
    restart), and the bind preview's `ExecCtx` reads them too."""
    from netmon.api import bindings as api_bindings
    from netmon.infra.collector.runtime import EXCH_CTX_KEYS, InfraCollector

    vals = {"infra_ldap_page_size": 250, "infra_ldap_timeout_s": 12, "infra_probe_timeout_s": 4,
            "infra_psrp_operation_timeout_s": 90, "infra_psrp_max_objects": 700,
            "infra_exchange_psrp_https_only": False}  # fmt: skip
    assert set(EXCH_CTX_KEYS.values()) == set(vals)
    c = InfraCollector(rt, clock=lambda: 1000.0)
    try:
        await c.load_settings()
        before = c.exec_ctx()
        assert (before.ldap_page_size, before.ldap_timeout_s, before.probe_timeout_s) == (
            500, 30, 10
        )  # fmt: skip
        r = await admin.put("/api/settings", json=vals)
        assert r.status_code == 200, r.text
        await c.load_settings()
        ctx = c.exec_ctx()
        async with rt.sessionmaker() as s:
            pctx = await api_bindings._exec_ctx(s)  # noqa: SLF001
        for field, key in EXCH_CTX_KEYS.items():
            assert getattr(ctx, field) == vals[key], field
            assert getattr(pctx, field) == vals[key], field
    finally:
        await c.end()
        back = {k: LIMITS_CONTRACT[k][0] for k in vals if k in LIMITS_CONTRACT}
        await admin.put("/api/settings", json={**back, "infra_exchange_psrp_https_only": True})


def test_mgmt_cmdlets_on_needs_both() -> None:
    from types import SimpleNamespace

    from netmon import kerberos_conf as kc

    def rt(**v: bool) -> Any:
        return SimpleNamespace(features=SimpleNamespace(enabled=lambda n: v.get(n, False)))

    assert kc.mgmt_cmdlets_on(rt(infra_applications=True, infra_mgmt_cmdlets=True))
    assert not kc.mgmt_cmdlets_on(rt(infra_mgmt_cmdlets=True))
    assert not kc.mgmt_cmdlets_on(rt(infra_applications=True))


@requires_db
async def test_mgmt_cmdlets_needs_applications(rt: Any, admin: httpx.AsyncClient) -> None:
    """Turning the cmdlets ON while the area is OFF → 422 feature_dependency (nothing applied);
    turning the area OFF while the cmdlets are ON is allowed and makes option B inactive (the
    psrp kind answers for the area; the cmdlets state reports `feature_on: false`)."""
    from netmon.infra.exchange import store as xstore

    m, a = "feature_infra_mgmt_cmdlets_enabled", "feature_infra_applications_enabled"
    try:
        r = await admin.put("/api/settings", json={m: True})
        assert r.status_code == 422 and r.json()["error"]["code"] == "feature_dependency"
        assert r.json()["error"]["details"] == [
            {"feature": "infra_mgmt_cmdlets", "requires": "infra_applications"}
        ]
        assert (await admin.get("/api/settings")).json()[m] is False
        r = await admin.put("/api/settings", json={m: True, a: False})
        assert r.status_code == 422
        r = await admin.put("/api/settings", json={m: True, a: True})
        assert r.status_code == 200, r.text
        assert xstore.toggles_on(rt)
        r = await admin.put("/api/settings", json={a: False})  # the other direction: allowed
        assert r.status_code == 200 and r.json()[m] is True, r.text
        assert not xstore.toggles_on(rt)  # inactive: no PSRP job, sensors unknown
        d = await make_device(admin, name="dep-psrp")
        r = await admin.put(
            f"/api/devices/{d['id']}/node-credentials/psrp", json={"credentials": BASE_PSRP}
        )
        assert r.status_code == 409  # every area OFF: the area list names applications
        assert {"feature": "infra_applications"} in r.json()["error"]["details"]
    finally:
        await admin.put("/api/settings", json={m: False, a: False})
