"""[infra-S2] S2-05 credential kind `storage_api` (data-model § Credential kind `storage_api`):
registered like `vsphere` (profiles, node rows, sealing for the owner, write-only password, rekey),
`auth` only `basic`, TLS rules (`verify_tls: false` only with a pin), port default / range, the
account's username not in audit values, the resolver's session secret; the stored data of the
three node-table kinds told apart."""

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

PW = "ontap-pw-for-tests-only"  # test credential, never a real one
USER = "monitor-ro-for-tests"
PIN = "cd" * 32


def _in(**kw: Any) -> cr.StorageApiIn:
    return cr.StorageApiIn.model_validate(kw)


def _loc(exc: ApiError) -> list[Any]:
    return list(exc.details[0]["loc"])


# ---------------------------------------------------------------- pure
def test_prepare_rules() -> None:
    loc = ("body", "credentials")
    out = cr.prepare(_in(username=USER, password=PW), None, loc)
    assert out == {
        "auth": "basic",
        "username": USER,
        "password": PW,
        "port": 443,
        "verify_tls": True,
        "ca_pem": None,
        "pinned_sha256": None,
    }
    with pytest.raises(ApiError) as e:
        cr.prepare(_in(username=USER, verify_tls=False), None, loc)
    assert _loc(e.value) == [*loc, "verify_tls"]
    pinned = cr.prepare(
        _in(username=USER, verify_tls=False, pinned_sha256=":".join(["CD"] * 32)), None, loc
    )
    assert pinned["pinned_sha256"] == PIN and pinned["verify_tls"] is False
    assert cr.prepare(_in(username=USER, pinned_sha256=PIN), None, loc)["verify_tls"] is True
    with pytest.raises(ApiError) as e:
        cr.prepare(_in(username=USER, ca_pem="not a cert"), None, loc)
    assert _loc(e.value) == [*loc, "ca_pem"]
    for bad in ({}, {"username": ""}):
        with pytest.raises(ApiError) as e:
            cr.prepare(_in(**bad), None, loc)
        assert _loc(e.value) == [*loc, "username"]
    kept = cr.prepare(_in(port=8443), out, loc)
    assert kept["password"] == PW and kept["port"] == 8443 and kept["username"] == USER
    assert cr.prepare(_in(password=None), out, loc)["password"] == PW
    assert cr.prepare(_in(password=""), out, loc)["password"] is None


def test_input_model_strict() -> None:
    from pydantic import ValidationError

    for bad in (
        {"auth": "bearer"},  # `basic` only in S2
        {"auth": "none"},
        {"port": 0},
        {"port": 65536},
        {"port": "443"},
        {"verify_tls": "false"},
        {"username": "u" * 257},
        {"token": "x"},
    ):
        with pytest.raises(ValidationError):
            _in(**{"username": USER, **bad})
    assert _in(username=USER, auth="basic").auth == "basic"


def test_kinds_told_apart_and_secret_shape() -> None:
    storage = cr.prepare(_in(username=USER, password=PW, port=8443), None, ("b",))
    vsphere = cr.prepare(cr.VsphereIn(username=USER, password=PW), None, ("b",))
    http = cr.prepare(cr.HttpApiIn(auth="basic", username=USER, password=PW), None, ("b",))
    assert cr.is_storage_data(storage) and not cr.is_vsphere_data(storage)
    assert cr.is_vsphere_data(vsphere) and not cr.is_storage_data(vsphere)
    assert not cr.is_vsphere_data(http) and not cr.is_storage_data(http)
    assert cr.storage_session_secret(storage) == {
        "auth": "basic",
        "username": USER,
        "password": PW,
        "port": 8443,
        "verify_tls": True,
        "ca_pem": None,
        "pinned_sha256": None,
    }
    assert cr.SOURCE_KIND["storage_api"] == "storage_api"


# ---------------------------------------------------------------- API
@pytest.fixture
async def infra(rt: Any, admin: httpx.AsyncClient) -> AsyncIterator[httpx.AsyncClient]:
    await admin.put("/api/settings", json={"feature_audit_enabled": True})
    rt.features.values["infra_storage"] = True
    try:
        yield admin
    finally:
        rt.features.values.pop("infra_storage", None)


def _no_secret(obj: Any) -> None:
    text_ = json.dumps(obj)
    assert PW not in text_, text_


@requires_db
async def test_profile_sealed_write_only_and_username_not_audited(
    rt: Any, infra: httpx.AsyncClient
) -> None:
    body = {
        "kind": "storage_api",
        "name": "ONTAP read-only",
        "credentials": {"username": USER, "password": PW},
    }
    r = await infra.post("/api/connection-profiles", json=body)
    assert r.status_code == 201, r.text
    p = r.json()
    _no_secret(p)
    assert p["kind"] == "storage_api"
    assert p["credentials"] == {
        "auth": "basic",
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
    assert "password" not in data and data["password_enc"]
    plain, bad = secretbox.open_with(
        rt.secret_key, data, cr.STORAGE_API_FIELDS, cr.profile_owner(p["id"])
    )
    assert not bad and plain["password"] == PW
    r = await infra.patch(
        f"/api/connection-profiles/{p['id']}", json={"credentials": {"auth": "bearer"}}
    )
    assert r.status_code == 422
    r = await infra.patch(
        f"/api/connection-profiles/{p['id']}", json={"credentials": {"verify_tls": False}}
    )
    assert r.status_code == 422
    assert r.json()["error"]["details"][0]["loc"] == ["body", "credentials", "verify_tls"]
    r = await infra.patch(
        f"/api/connection-profiles/{p['id']}",
        json={"credentials": {"verify_tls": False, "pinned_sha256": PIN, "port": 8443}},
    )
    assert r.status_code == 200, r.text
    c = r.json()["credentials"]
    assert (c["pinned_sha256"], c["port"], c["password_set"]) == (PIN, 8443, True)
    rows = (await infra.get("/api/audit", params={"entity_type": "connection_profile"})).json()
    _no_secret(rows)
    assert USER not in json.dumps(rows) and "ONTAP read-only" in json.dumps(rows)


@requires_db
async def test_node_credentials_resolver_and_rekey(rt: Any, infra: httpx.AsyncClient) -> None:
    from netmon.models import Device
    from netmon.services import rekey

    gid = await default_group_id(infra)
    d = await make_device(infra, name="nas1")
    url_g = f"/api/groups/{gid}/node-credentials"
    kinds = [i["kind"] for i in (await infra.get(url_g)).json()["items"]]
    assert "storage_api" in kinds
    r = await infra.put(f"{url_g}/storage_api", json={"credentials": {"password": PW}})
    assert r.status_code == 422  # no username
    r = await infra.put(
        f"{url_g}/storage_api",
        json={"credentials": {"username": USER, "password": PW, "verify_tls": False}},
    )
    assert r.status_code == 422  # verify off without a pin
    r = await infra.put(
        f"{url_g}/storage_api", json={"credentials": {"username": USER, "password": PW}}
    )
    assert r.status_code == 200, r.text
    _no_secret(r.json())
    async with rt.sessionmaker() as s:
        res = await cr.resolve_device(s, await s.get(Device, d["id"]), "storage_api")
        assert res.handle is not None and res.handle.kind == "storage_api"
        secret = await cr.open_handle(s, res.handle)
    assert secret is not None and secret["password"] == PW and secret["auth"] == "basic"
    audit_rows = (await infra.get("/api/audit", params={"entity_type": "group"})).json()
    _no_secret(audit_rows)
    assert USER not in json.dumps(audit_rows)
    new_key = secrets.token_urlsafe(48)
    async with rt.engine.connect() as conn:
        n = await conn.run_sync(lambda c: rekey.rekey_all(c, rt.secret_key, new_key))
        assert n >= 1
        node = (
            await conn.execute(
                text("SELECT id, data FROM node_credentials WHERE kind = 'storage_api'")
            )
        ).one()
        await conn.rollback()
    plain, bad = secretbox.open_with(
        new_key, node.data, cr.STORAGE_API_FIELDS, cr.node_owner(node.id)
    )
    assert not bad and plain["password"] == PW


@requires_db
async def test_each_kind_gated_on_its_own_area(rt: Any, admin: httpx.AsyncClient) -> None:
    """Lead ruling (QA S2-05 defect): a node-table kind is written only while its own area is
    ON — profiles (create, edit, test) and node credentials (put, copy) alike; an existing
    profile stays readable and deletable while its area is OFF; F0's `http_api` on any area."""
    creds = {"username": USER, "password": PW}
    gid = await default_group_id(admin)
    d = await make_device(admin, name="gate-dev")
    rt.features.values["infra_storage"] = True
    try:
        sp = (
            await admin.post(
                "/api/connection-profiles",
                json={"kind": "storage_api", "name": "ST", "credentials": creds},
            )
        ).json()
    finally:
        rt.features.values.pop("infra_storage", None)
    for area, kind, other in (
        ("infra_virtualization", "storage_api", "infra_storage"),
        ("infra_storage", "vsphere", "infra_virtualization"),
    ):
        rt.features.values[area] = True
        try:
            for method, url, body in (
                ("PUT", f"/api/devices/{d['id']}/node-credentials/{kind}", {"credentials": creds}),
                ("PUT", f"/api/groups/{gid}/node-credentials/{kind}", {"credentials": creds}),
                (
                    "POST",
                    f"/api/devices/{d['id']}/node-credentials/{kind}/copy-from-profile",
                    {"profile_id": sp["id"]},
                ),
                ("POST", "/api/connection-profiles", {"kind": kind, "name": "X",
                                                      "credentials": creds}),
                ("POST", "/api/connection-profiles/test", {"kind": kind, "host": "192.0.2.9",
                                                           "credentials": creds}),
            ):  # fmt: skip
                r = await admin.request(method, url, json=body)
                assert r.status_code == 409, (area, method, url, r.status_code, r.text)
                assert r.json()["error"]["details"] == [{"feature": other}], r.text
            # http_api: any infra area
            r = await admin.put(
                f"/api/devices/{d['id']}/node-credentials/http_api",
                json={"credentials": {"auth": "none"}},
            )
            assert r.status_code == 200, r.text
        finally:
            rt.features.values.pop(area, None)
    # the storage profile while infra_storage is OFF (another area ON): no edit, but readable
    # and deletable
    rt.features.values["infra_virtualization"] = True
    try:
        r = await admin.patch(f"/api/connection-profiles/{sp['id']}", json={"name": "ST2"})
        assert r.status_code == 409 and r.json()["error"]["details"] == [
            {"feature": "infra_storage"}
        ]
        assert (await admin.get(f"/api/connection-profiles/{sp['id']}")).status_code == 200
        listed = (await admin.get("/api/connection-profiles")).json()["items"]
        assert sp["id"] in [p["id"] for p in listed]
        assert (await admin.delete(f"/api/connection-profiles/{sp['id']}")).status_code == 204
    finally:
        rt.features.values.pop("infra_virtualization", None)
