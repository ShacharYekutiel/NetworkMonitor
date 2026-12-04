"""[infra-S3] S3-06 credential kind `winrm` (data-model § Credential kind `winrm`; architecture
§ IT.8.3): every `422` with its `loc` (required fields per auth, `basic_needs_https`, the TLS
rule, KDC hosts through the egress rules, the keytab parsed and its principals listed by name),
`service_identity` refused with `not_available_here` elsewhere than a native Windows install;
secrets (`password`, `keytab`, `client_key_pem`) write-only and sealed, rekey covers them; the
per-kind gate (`infra_servers`); the username not in audit values; the session secret."""

from __future__ import annotations

import base64
import json
import secrets
import struct
from collections.abc import AsyncIterator, Iterator
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.api.errors import ApiError
from netmon.infra import credentials as cr
from netmon.infra.servers import capabilities as caps
from netmon.services import secretbox
from tests.conftest import default_group_id, make_device, requires_db

PW = "winrm-pw-for-tests-only"  # test credential, never a real one
USER = "svc-monitor@CORP.EXAMPLE"
PIN = "ef" * 32
KEY_PEM = "-----BEGIN PRIVATE KEY-----\nTESTKEYONLY\n-----END PRIVATE KEY-----\n"


def keytab(*principals: str) -> str:
    """A minimal MIT keytab (0x0502), base64; each principal `a/b@REALM` or `a@REALM`."""

    def counted(b: bytes) -> bytes:
        return struct.pack(">H", len(b)) + b

    out = b"\x05\x02"
    for p in principals:
        name, _, realm = p.partition("@")
        comps = name.split("/")
        body = struct.pack(">H", len(comps)) + counted(realm.encode())
        body += b"".join(counted(c.encode()) for c in comps)
        body += struct.pack(">IIB", 1, 0, 3) + struct.pack(">H", 18) + counted(b"k" * 32)
        out += struct.pack(">i", len(body)) + body
    return base64.b64encode(out).decode()


def _in(**kw: Any) -> cr.WinrmIn:
    return cr.WinrmIn.model_validate(kw)


def _err(fn: Any) -> ApiError:
    with pytest.raises(ApiError) as e:
        fn()
    return e.value


LOC = ("body", "credentials")


# ---------------------------------------------------------------- pure
def test_prepare_per_auth() -> None:
    out = cr.prepare(_in(username=USER, password=PW), None, LOC)
    assert out["auth"] == "kerberos" and out["transport"] == "https" and out["password"] == PW
    assert out["port"] is None and out["kdc"] is None
    kt = keytab("svc-monitor@CORP.EXAMPLE")
    assert cr.prepare(_in(username=USER, keytab=kt), None, LOC)["keytab"] == kt
    cases = [
        ({"auth": "kerberos"}, "username"),
        ({"auth": "kerberos", "username": USER}, "password"),  # password or keytab
        ({"auth": "ntlm", "username": USER}, "password"),
        ({"auth": "basic", "password": PW}, "username"),
        ({"auth": "certificate"}, "client_cert_pem"),
        ({"auth": "certificate", "client_cert_pem": "x"}, "client_key_pem"),
    ]
    for kw, field in cases:
        e = _err(lambda kw=kw: cr.prepare(_in(**kw), None, LOC))
        assert e.status == 422 and e.details[0]["loc"] == [*LOC, field], (kw, e.details)
    # basic / certificate over HTTP
    cert = {"client_cert_pem": "x", "client_key_pem": KEY_PEM}
    for auth, extra in (("basic", {"username": USER, "password": PW}), ("certificate", cert)):
        e = _err(lambda a=auth, x=extra: cr.prepare(_in(auth=a, transport="http", **x), None, LOC))
        assert e.code == "basic_needs_https" and e.details[0]["loc"] == [*LOC, "transport"]
    # kerberos / ntlm over HTTP are fine (message encryption)
    assert cr.prepare(_in(auth="ntlm", username=USER, password=PW, transport="http"), None, LOC)
    # TLS: verify off needs a pin
    e = _err(lambda: cr.prepare(_in(username=USER, password=PW, verify_tls=False), None, LOC))
    assert e.details[0]["loc"] == [*LOC, "verify_tls"]
    ok = cr.prepare(_in(username=USER, password=PW, verify_tls=False, pinned_sha256=PIN), None, LOC)
    assert ok["pinned_sha256"] == PIN
    # secrets: omitted / null keep, "" clears
    assert cr.prepare(_in(realm="CORP.EXAMPLE"), out, LOC)["password"] == PW
    e = _err(lambda: cr.prepare(_in(password=""), out, LOC))  # kerberos without a secret
    assert e.details[0]["loc"] == [*LOC, "password"]


def test_keytab_and_kdc_rules() -> None:
    e = _err(lambda: cr.prepare(_in(username=USER, keytab="not base64!"), None, LOC))
    assert e.details[0]["loc"] == [*LOC, "keytab"]
    bad = base64.b64encode(b"\x05\x01xxxx").decode()
    e = _err(lambda: cr.prepare(_in(username=USER, keytab=bad), None, LOC))
    assert e.details[0]["loc"] == [*LOC, "keytab"] and "0x0501" in e.details[0]["msg"]
    names = cr.keytab_principals(keytab("svc@CORP.EXAMPLE", "HTTP/srv1.corp.example@CORP.EXAMPLE"))
    assert names == ["HTTP/srv1.corp.example@CORP.EXAMPLE", "svc@CORP.EXAMPLE"]
    assert cr.keytab_principals(None) == [] and cr.keytab_principals("!!") == []
    ok = cr.prepare(_in(username=USER, password=PW, kdc=["dc1.corp.example", " "]), None, LOC)
    assert ok["kdc"] == ["dc1.corp.example"]
    for host in ("169.254.169.254", "metadata.google.internal"):
        e = _err(lambda h=host: cr.prepare(_in(username=USER, password=PW, kdc=[h]), None, LOC))
        assert e.details[0]["loc"] == [*LOC, "kdc", 0], (host, e.details)


def test_input_model_strict() -> None:
    from pydantic import ValidationError

    for bad in (
        {"auth": "digest"},
        {"transport": "ftp"},
        {"port": 0},
        {"port": "5986"},
        {"kdc": ["a", "b", "c", "d", "e"]},
        {"token": "x"},
        {"verify_tls": "false"},
    ):
        with pytest.raises(ValidationError):
            _in(**{"username": USER, **bad})


@pytest.fixture
def not_windows(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    caps.reset()
    monkeypatch.setattr(caps, "is_windows", lambda: False)
    monkeypatch.setattr(caps, "in_container", lambda: True)
    yield
    caps.reset()


def test_service_identity_not_available_here(not_windows: None) -> None:
    e = _err(lambda: cr.prepare(_in(auth="service_identity"), None, LOC))
    assert e.status == 422 and e.code == "not_available_here"
    assert e.details[0]["reason"] == "container" and e.details[0]["message_l10n"]["he"]


def test_kinds_told_apart_and_secret() -> None:
    w = cr.prepare(_in(username=USER, password=PW, port=5986), None, LOC)
    s = cr.prepare(cr.StorageApiIn(username=USER, password=PW), None, LOC)
    v = cr.prepare(cr.VsphereIn(username=USER, password=PW), None, LOC)
    assert cr.is_winrm_data(w) and not cr.is_storage_data(w) and not cr.is_vsphere_data(w)
    assert cr.is_storage_data(s) and not cr.is_winrm_data(s)
    assert cr.is_vsphere_data(v) and not cr.is_winrm_data(v)
    sec = cr.winrm_session_secret(w)
    assert sec["password"] == PW and sec["auth"] == "kerberos" and sec["port"] == 5986
    assert cr.SOURCE_KIND["winrm"] == "winrm" and cr.KIND_FEATURE["winrm"] == "infra_servers"


# ---------------------------------------------------------------- API
@pytest.fixture
async def infra(rt: Any, admin: httpx.AsyncClient) -> AsyncIterator[httpx.AsyncClient]:
    await admin.put("/api/settings", json={"feature_audit_enabled": True})
    rt.features.values["infra_servers"] = True
    try:
        yield admin
    finally:
        rt.features.values.pop("infra_servers", None)


def _no_secret(obj: Any, *also: str) -> None:
    dumped = json.dumps(obj)
    for s in (PW, KEY_PEM.split("\n")[1], *also):
        assert s not in dumped, s


@requires_db
async def test_profile_write_only_sealed_and_rekey(rt: Any, infra: httpx.AsyncClient) -> None:
    from netmon.services import rekey

    kt = keytab("svc-monitor@CORP.EXAMPLE")
    body = {
        "kind": "winrm",
        "name": "Win servers",
        "credentials": {"username": USER, "password": PW, "keytab": kt, "realm": "CORP.EXAMPLE"},
    }
    r = await infra.post("/api/connection-profiles", json=body)
    assert r.status_code == 201, r.text
    p = r.json()
    _no_secret(p, kt)
    c = p["credentials"]
    assert (c["password"], c["password_set"], c["keytab"], c["keytab_set"]) == (
        None,
        True,
        None,
        True,
    )
    assert c["keytab_principals"] == ["svc-monitor@CORP.EXAMPLE"]
    assert (c["client_key_pem"], c["client_key_set"]) == (None, False)
    async with rt.sessionmaker() as s:
        data = (
            await s.execute(
                text("SELECT data FROM connection_profiles WHERE id = :i"), {"i": p["id"]}
            )
        ).scalar_one()
    assert "password" not in data and "keytab" not in data
    assert data["password_enc"] and data["keytab_enc"]
    # the winrm connection test (S3-04, B1): never the SSH test; Kerberos to an IP address is
    # refused before any network step
    r = await infra.post(
        "/api/connection-profiles/test",
        json={"kind": "winrm", "host": "192.0.2.1", "credentials": {"username": USER,
                                                                     "password": PW}},
    )  # fmt: skip
    assert r.status_code == 502 and r.json()["error"]["code"] == "winrm_error", r.text
    assert r.json()["error"]["details"][0]["reason"] == "ip_address_kerberos"
    assert PW not in r.text
    # basic over HTTP through the API
    r = await infra.patch(
        f"/api/connection-profiles/{p['id']}",
        json={"credentials": {"auth": "basic", "transport": "http"}},
    )
    assert r.status_code == 422 and r.json()["error"]["code"] == "basic_needs_https"
    # audit: no secret, no username
    rows = (await infra.get("/api/audit", params={"entity_type": "connection_profile"})).json()
    _no_secret(rows, kt)
    assert USER not in json.dumps(rows)
    # node credential + rekey re-seals every secret field
    gid = await default_group_id(infra)
    await make_device(infra, name="srv1")
    r = await infra.put(
        f"/api/groups/{gid}/node-credentials/winrm",
        json={"credentials": {"auth": "certificate", "client_cert_pem": "CERT",
                              "client_key_pem": KEY_PEM}},
    )  # fmt: skip
    assert r.status_code == 200, r.text
    _no_secret(r.json())
    new_key = secrets.token_urlsafe(48)
    async with rt.engine.connect() as conn:
        await conn.run_sync(lambda c: rekey.rekey_all(c, rt.secret_key, new_key))
        node = (
            await conn.execute(text("SELECT id, data FROM node_credentials WHERE kind = 'winrm'"))
        ).one()
        prof = (
            await conn.execute(
                text("SELECT data FROM connection_profiles WHERE id = :i"), {"i": p["id"]}
            )
        ).scalar_one()
        await conn.rollback()
    plain, bad = secretbox.open_with(new_key, node.data, cr.WINRM_FIELDS, cr.node_owner(node.id))
    assert not bad and plain["client_key_pem"] == KEY_PEM
    plain, bad = secretbox.open_with(new_key, prof, cr.WINRM_FIELDS, cr.profile_owner(p["id"]))
    assert not bad and plain["password"] == PW and plain["keytab"] == kt


@requires_db
async def test_gated_on_infra_servers(rt: Any, admin: httpx.AsyncClient) -> None:
    rt.features.values["infra_storage"] = True
    try:
        d = await make_device(admin, name="srv-gate")
        creds = {"username": USER, "password": PW}
        for method, url, body in (
            ("PUT", f"/api/devices/{d['id']}/node-credentials/winrm", {"credentials": creds}),
            ("POST", "/api/connection-profiles", {"kind": "winrm", "name": "W",
                                                  "credentials": creds}),
        ):  # fmt: skip
            r = await admin.request(method, url, json=body)
            assert r.status_code == 409, r.text
            assert r.json()["error"]["details"] == [{"feature": "infra_servers"}]
    finally:
        rt.features.values.pop("infra_storage", None)
