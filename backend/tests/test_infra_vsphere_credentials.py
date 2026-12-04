"""[infra-S1] S1-07 credential kind `vsphere` (data-model § Credential kind `vsphere`): registered
like `http_api` (profiles, node rows, sealing for the owner, write-only password, rekey), TLS
rules (`verify_tls: false` only with a pin), port default / range, the connection-test shell
(`502 vsphere_error` at `connect` until the collector's test exists), the vSphere username not
in audit values, the resolver's session secret."""

from __future__ import annotations

import json
import secrets
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.api.errors import ApiError
from netmon.infra import credentials as cr
from netmon.services import secretbox
from tests.conftest import default_group_id, make_device, requires_db

PW = "vS-pw-for-tests-only"  # test credential, never a real one
USER = "svc-readonly-for-tests"
PIN = "ab" * 32


def _in(**kw: Any) -> cr.VsphereIn:
    return cr.VsphereIn.model_validate(kw)


def _loc(exc: ApiError) -> list[Any]:
    return list(exc.details[0]["loc"])


# ---------------------------------------------------------------- pure
def test_prepare_rules() -> None:
    loc = ("body", "credentials")
    out = cr.prepare(_in(username=USER, password=PW), None, loc)
    assert out == {
        "username": USER,
        "password": PW,
        "port": 443,
        "verify_tls": True,
        "ca_pem": None,
        "pinned_sha256": None,
    }
    # verify off needs a pin; a pin is normalised; a pin with verify on is allowed
    with pytest.raises(ApiError) as e:
        cr.prepare(_in(username=USER, verify_tls=False), None, loc)
    assert _loc(e.value) == [*loc, "verify_tls"]
    pinned = cr.prepare(
        _in(username=USER, verify_tls=False, pinned_sha256=":".join(["AB"] * 32)), None, loc
    )
    assert pinned["pinned_sha256"] == PIN and pinned["verify_tls"] is False
    assert cr.prepare(_in(username=USER, pinned_sha256=PIN), None, loc)["verify_tls"] is True
    with pytest.raises(ApiError) as e:
        cr.prepare(_in(username=USER, pinned_sha256="xyz"), None, loc)
    assert _loc(e.value) == [*loc, "pinned_sha256"]
    with pytest.raises(ApiError) as e:
        cr.prepare(_in(username=USER, ca_pem="not a cert"), None, loc)
    assert _loc(e.value) == [*loc, "ca_pem"]
    # a username is required
    for bad in ({}, {"username": ""}):
        with pytest.raises(ApiError) as e:
            cr.prepare(_in(**bad), None, loc)
        assert _loc(e.value) == [*loc, "username"]
    # the password: omitted / null keep, "" clears, a string replaces
    kept = cr.prepare(_in(port=8443), out, loc)
    assert kept["password"] == PW and kept["port"] == 8443 and kept["username"] == USER
    assert cr.prepare(_in(password=None), out, loc)["password"] == PW
    assert cr.prepare(_in(password=""), out, loc)["password"] is None
    assert cr.prepare(_in(password="new"), out, loc)["password"] == "new"


def test_input_model_strict() -> None:
    from pydantic import ValidationError

    for bad in (
        {"port": 0},
        {"port": 65536},
        {"port": "443"},
        {"port": True},
        {"verify_tls": "false"},
        {"username": "u" * 257},
        {"token": "x"},  # not a field of this kind
        {"auth": "basic"},
    ):
        with pytest.raises(ValidationError):
            _in(**{"username": USER, **bad})
    assert _in(username="u" * 256, port=1).port == 1
    assert _in(username=USER, port=65535).port == 65535


def test_session_secret_and_out_shape() -> None:
    plain = cr.prepare(_in(username=USER, password=PW, port=8443), None, ("b",))
    assert cr.vsphere_session_secret(plain) == {
        "username": USER,
        "password": PW,
        "port": 8443,
        "verify_tls": True,
        "ca_pem": None,
        "pinned_sha256": None,
    }
    assert cr.SOURCE_KIND["vsphere"] == "vsphere"


# ---------------------------------------------------------------- API
@pytest.fixture
async def infra(rt: Any, admin: httpx.AsyncClient) -> AsyncIterator[httpx.AsyncClient]:
    await admin.put("/api/settings", json={"feature_audit_enabled": True})
    rt.features.values["infra_virtualization"] = True
    try:
        yield admin
    finally:
        rt.features.values.pop("infra_virtualization", None)


def _no_secret(obj: Any) -> None:
    text_ = json.dumps(obj)
    assert PW not in text_, text_


@requires_db
async def test_profile_sealed_write_only_and_username_not_audited(
    rt: Any, admin: httpx.AsyncClient, infra: httpx.AsyncClient
) -> None:
    body = {
        "kind": "vsphere",
        "name": "VC read-only",
        "credentials": {"username": USER, "password": PW},
    }
    rt.features.values.pop("infra_virtualization", None)
    r = await admin.post("/api/connection-profiles", json=body)
    assert r.status_code == 409 and r.json()["error"]["code"] == "feature_disabled"
    rt.features.values["infra_virtualization"] = True
    r = await infra.post("/api/connection-profiles", json=body)
    assert r.status_code == 201, r.text
    p = r.json()
    _no_secret(p)
    assert p["kind"] == "vsphere"
    assert p["credentials"] == {
        "username": USER,
        "password": None,
        "password_set": True,
        "port": 443,
        "verify_tls": True,
        "ca_pem": None,
        "pinned_sha256": None,
        "credentials_unreadable": False,
    }
    async with rt.sessionmaker() as s:
        data = (
            await s.execute(
                text("SELECT data FROM connection_profiles WHERE id = :i"), {"i": p["id"]}
            )
        ).scalar_one()
    assert "password" not in data and data["password_enc"]  # encrypted only
    plain, bad = secretbox.open_with(
        rt.secret_key, data, cr.VSPHERE_FIELDS, cr.profile_owner(p["id"])
    )
    assert not bad and plain["password"] == PW
    # PATCH without the password keeps it
    r = await infra.patch(
        f"/api/connection-profiles/{p['id']}", json={"credentials": {"port": 8443}}
    )
    assert r.status_code == 200, r.text
    assert r.json()["credentials"]["password_set"] is True
    assert r.json()["credentials"]["port"] == 8443
    r = await infra.patch(
        f"/api/connection-profiles/{p['id']}", json={"credentials": {"username": "other-user"}}
    )
    assert r.status_code == 200
    # TLS rule through the API
    r = await infra.patch(
        f"/api/connection-profiles/{p['id']}", json={"credentials": {"verify_tls": False}}
    )
    assert r.status_code == 422
    assert r.json()["error"]["details"][0]["loc"] == ["body", "credentials", "verify_tls"]
    r = await infra.patch(
        f"/api/connection-profiles/{p['id']}",
        json={"credentials": {"verify_tls": False, "pinned_sha256": PIN}},
    )
    assert r.status_code == 200 and r.json()["credentials"]["pinned_sha256"] == PIN
    # audit: neither the password nor the vSphere account's username
    rows = (await infra.get("/api/audit", params={"entity_type": "connection_profile"})).json()
    dumped = json.dumps(rows)
    _no_secret(rows)
    assert USER not in dumped and "other-user" not in dumped
    assert "VC read-only" in dumped  # the credential's name is


@requires_db
async def test_node_credentials_resolver_and_rekey(rt: Any, infra: httpx.AsyncClient) -> None:
    from netmon.models import Device
    from netmon.services import rekey

    gid = await default_group_id(infra)
    d = await make_device(infra, name="vc1")
    url_g = f"/api/groups/{gid}/node-credentials"
    kinds = [i["kind"] for i in (await infra.get(url_g)).json()["items"]]
    # every node-table kind ([infra-S6] + ldap, psrp)
    assert kinds == ["http_api", "vsphere", "storage_api", "winrm", "db", "ldap", "psrp"]
    r = await infra.put(f"{url_g}/vsphere", json={"credentials": {"password": PW}})
    assert r.status_code == 422  # no username
    r = await infra.put(
        f"{url_g}/vsphere", json={"credentials": {"username": USER, "password": PW, "port": 9443}}
    )
    assert r.status_code == 200, r.text
    st = r.json()
    _no_secret(st)
    assert st["mode"] == "manual" and st["credentials"]["password_set"] is True
    assert st["credentials"]["port"] == 9443
    async with rt.sessionmaker() as s:
        res = await cr.resolve_device(s, await s.get(Device, d["id"]), "vsphere")
        assert res.handle is not None and res.handle.kind == "vsphere"
        secret = await cr.open_handle(s, res.handle)
        row = (
            await s.execute(text("SELECT id, data FROM node_credentials WHERE kind = 'vsphere'"))
        ).one()
    assert secret == {
        "username": USER,
        "password": PW,
        "port": 9443,
        "verify_tls": True,
        "ca_pem": None,
        "pinned_sha256": None,
    }
    assert "password" not in row.data and row.data["password_enc"]
    audit_rows = (await infra.get("/api/audit", params={"entity_type": "group"})).json()
    _no_secret(audit_rows)
    assert USER not in json.dumps(audit_rows)
    # transform_all keeps it encrypted-only; rekey re-seals it for the new key
    async with rt.engine.begin() as conn:
        await conn.run_sync(lambda c: secretbox.transform_all(c, rt.secret_key, False))
        data = (
            await conn.execute(text("SELECT data FROM node_credentials WHERE kind = 'vsphere'"))
        ).scalar_one()
        assert "password" not in data and data["password_enc"]
        await conn.rollback()
    p = (
        await infra.post(
            "/api/connection-profiles",
            json={
                "kind": "vsphere",
                "name": "RK",
                "credentials": {"username": "u", "password": PW},
            },
        )
    ).json()
    new_key = secrets.token_urlsafe(48)
    async with rt.engine.connect() as conn:
        n = await conn.run_sync(lambda c: rekey.rekey_all(c, rt.secret_key, new_key))
        assert n >= 2
        node = (
            await conn.execute(text("SELECT id, data FROM node_credentials WHERE kind = 'vsphere'"))
        ).one()
        prof = (
            await conn.execute(
                text("SELECT data FROM connection_profiles WHERE id = :i"), {"i": p["id"]}
            )
        ).scalar_one()
        await conn.rollback()
    plain, bad = secretbox.open_with(new_key, node.data, cr.VSPHERE_FIELDS, cr.node_owner(node.id))
    assert not bad and plain["password"] == PW
    plain, bad = secretbox.open_with(new_key, prof, cr.VSPHERE_FIELDS, cr.profile_owner(p["id"]))
    assert not bad and plain["password"] == PW


@requires_db
async def test_connection_test_shell(rt: Any, infra: httpx.AsyncClient) -> None:
    body = {
        "kind": "vsphere",
        "host": "127.0.0.1",
        "port": 8989,
        "credentials": {"username": USER, "password": PW},
    }
    r = await infra.post("/api/connection-profiles/test", json=body)
    assert r.status_code in (200, 502), r.text
    if r.status_code == 502:  # until the collector's test exists (S1-09)
        err = r.json()["error"]
        assert err["code"] == "vsphere_error"
        assert err["details"][0]["step"] == "connect"
        _no_secret(err)
    r = await infra.post("/api/connection-profiles/test", json={**body, "path": "/sdk"})
    assert r.status_code == 422  # path is http_api's
    r = await infra.post("/api/connection-profiles/test", json={**body, "port": 0})
    assert r.status_code == 422
