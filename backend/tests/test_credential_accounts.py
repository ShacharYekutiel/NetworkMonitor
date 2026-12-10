"""[idea-S9] Shared credential accounts: one login used by connection profiles of several
protocols (winrm, ldap, psrp, db). The password is changed once and every profile follows; each
profile keeps its own Test; profiles without an account are read exactly as before; no secret in
any response, audit row or error."""

from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.infra import accounts
from netmon.infra import credentials as cr
from netmon.infra.exchange import conntest
from tests.conftest import make_device, requires_db

PW = "shared-pw-for-tests-only"  # test credentials, never real ones
PW2 = "rotated-pw-for-tests-only"
UPN = "svc-netmon@corp.example"
URL = "/api/credential-accounts"
PROFILES = "/api/connection-profiles"

pytestmark = requires_db


@pytest.fixture
async def infra(rt: Any, admin: httpx.AsyncClient) -> AsyncIterator[httpx.AsyncClient]:
    await admin.put("/api/settings", json={"feature_audit_enabled": True})
    for f in ("infra_servers", "infra_applications", "infra_mgmt_cmdlets"):
        rt.features.values[f] = True
    try:
        yield admin
    finally:
        for f in ("infra_servers", "infra_applications", "infra_mgmt_cmdlets"):
            rt.features.values.pop(f, None)


def _no_secret(obj: Any, *also: str) -> None:
    dumped = obj if isinstance(obj, str) else json.dumps(obj)
    for s in (PW, PW2, *also):
        assert s not in dumped, s


async def _account(c: httpx.AsyncClient, name: str = "svc-netmon") -> dict[str, Any]:
    r = await c.post(URL, json={"name": name, "username": UPN, "password": PW})
    assert r.status_code == 201, r.text
    return r.json()


async def _profile(c: httpx.AsyncClient, kind: str, name: str, creds: dict[str, Any]) -> Any:
    r = await c.post(PROFILES, json={"kind": kind, "name": name, "credentials": creds})
    assert r.status_code == 201, r.text
    return r.json()


async def _login(rt: Any, kind: str, pid: int) -> dict[str, Any]:
    async with rt.sessionmaker() as s:
        h = cr.CredentialHandle(kind, f"profile:{pid}", 0)
        plain = await cr.open_handle_plain(s, h)
    assert plain is not None
    return plain


async def test_crud_write_only_and_audit(rt: Any, infra: httpx.AsyncClient) -> None:
    a = await _account(infra)
    assert (a["username"], a["password"], a["password_set"]) == (UPN, None, True)
    assert a["used_by"] == [] and a["credentials_unreadable"] is False
    _no_secret(a)
    async with rt.sessionmaker() as s:
        data = (
            await s.execute(
                text("SELECT data FROM credential_accounts WHERE id = :i"), {"i": a["id"]}
            )  # fmt: skip
        ).scalar_one()
    assert "password" not in data and data["password_enc"]
    # the AAD names the account: the sealed password does not open as another owner
    assert cr.open_data(data, accounts.owner(a["id"]))[0]["password"] == PW
    assert cr.open_data(data, accounts.owner(a["id"] + 1))[1] is True
    # name unique (case-insensitive)
    r = await infra.post(URL, json={"name": "SVC-NETMON", "username": UPN, "password": PW})
    assert r.status_code == 409
    # the password cannot be cleared; omitted keeps it
    r = await infra.patch(f"{URL}/{a['id']}", json={"password": ""})
    assert r.status_code == 422
    r = await infra.patch(f"{URL}/{a['id']}", json={"description": "AD reader"})
    assert r.status_code == 200 and r.json()["password_set"] is True
    lst = (await infra.get(URL)).json()
    assert [x["name"] for x in lst["items"]] == ["svc-netmon"]
    _no_secret(lst)
    rows = (await infra.get("/api/audit", params={"entity_type": "credential_account"})).json()
    _no_secret(rows)
    assert UPN not in json.dumps(rows)  # the username is masked as for the infra kinds
    assert {x["action"] for x in rows["items"]} >= {
        "credential_account.create",
        "credential_account.update",
    }
    r = await infra.delete(f"{URL}/{a['id']}")
    assert r.status_code == 204
    assert (await infra.get(f"{URL}/{a['id']}")).status_code == 404


async def test_one_password_change_reaches_every_profile(rt: Any, infra: httpx.AsyncClient) -> None:
    a = await _account(infra)
    w = await _profile(infra, "winrm", "win", {"account_id": a["id"], "realm": "CORP.EXAMPLE"})
    ld = await _profile(infra, "ldap", "dir", {"account_id": a["id"], "domain": "corp.example"})
    ps = await _profile(infra, "psrp", "ex", {"account_id": a["id"], "realm": "CORP.EXAMPLE"})
    db = await _profile(
        infra, "db", "sql", {"account_id": a["id"], "auth": "kerberos", "realm": "CORP.EXAMPLE"}
    )
    for p in (w, ld, ps, db):
        assert p["account_id"] == a["id"] and p["credentials"]["password_set"] is True
        assert p["credentials"]["password"] is None
        _no_secret(p)
    assert w["credentials"]["username"] == UPN
    got = (await infra.get(f"{URL}/{a['id']}")).json()["used_by"]
    assert sorted((u["kind"], u["name"]) for u in got) == [
        ("db", "sql"),
        ("ldap", "dir"),
        ("psrp", "ex"),
        ("winrm", "win"),
    ]
    for kind, p in (("winrm", w), ("ldap", ld), ("psrp", ps), ("db", db)):
        login = await _login(rt, kind, p["id"])
        assert (login["username"], login["password"]) == (UPN, PW)
    # a back-off from an earlier authentication failure, cleared by the change
    async with rt.sessionmaker() as s:
        await s.execute(
            text(
                "INSERT INTO infra_credential_backoff (credential_ref, paused_until, "
                "failed_targets, since) VALUES (:r, now() + interval '1 hour', 3, now())"
            ),
            {"r": f"profile:{w['id']}"},
        )
        await s.commit()
    # one change of the account's password
    r = await infra.patch(f"{URL}/{a['id']}", json={"password": PW2})
    assert r.status_code == 200, r.text
    _no_secret(r.json())
    for kind, p in (("winrm", w), ("ldap", ld), ("psrp", ps), ("db", db)):
        login = await _login(rt, kind, p["id"])
        assert (login["username"], login["password"]) == (UPN, PW2), kind
        # everything but the login stays the profile's own
        assert login["account_id"] == a["id"]
    assert (await _login(rt, "winrm", w["id"]))["realm"] == "CORP.EXAMPLE"
    async with rt.sessionmaker() as s:
        n = (
            await s.execute(
                text("SELECT count(*) FROM infra_credential_backoff WHERE credential_ref = :r"),
                {"r": f"profile:{w['id']}"},
            )
        ).scalar_one()
    assert n == 0
    # each profile has its own audit row; no secret, no username
    rows = (await infra.get("/api/audit", params={"entity_type": "connection_profile"})).json()
    updates = [x for x in rows["items"] if x["action"] == "connection_profile.update"]
    assert {x["entity_id"] for x in updates} >= {w["id"], ld["id"], ps["id"], db["id"]}
    _no_secret(rows)
    assert UPN not in json.dumps(rows)
    # the same password again: nothing rewritten, no new audit row
    before = len(updates)
    r = await infra.patch(f"{URL}/{a['id']}", json={"password": PW2})
    rows = (await infra.get("/api/audit", params={"entity_type": "connection_profile"})).json()
    assert len([x for x in rows["items"] if x["action"] == "connection_profile.update"]) == before


async def test_refusals(rt: Any, infra: httpx.AsyncClient) -> None:
    a = await _account(infra)
    loc = ["body", "credentials", "account_id"]
    for kind, creds in (
        ("winrm", {"account_id": a["id"], "username": "other@corp.example"}),  # typed login
        ("winrm", {"account_id": a["id"], "password": "x"}),
        ("winrm", {"account_id": a["id"] + 99}),  # no such account
        ("winrm", {"account_id": "1"}),
        (
            "winrm",
            {
                "account_id": a["id"],
                "auth": "certificate",
                "client_cert_pem": "C",
                "client_key_pem": "K",
            },
        ),  # not a password login  # fmt: skip
        ("ldap", {"account_id": a["id"], "source": "login_settings"}),
        ("http_api", {"account_id": a["id"], "auth": "basic"}),  # not an account kind
    ):
        r = await infra.post(PROFILES, json={"kind": kind, "name": "x", "credentials": creds})
        assert r.status_code == 422, (creds, r.text)
        assert r.json()["error"]["details"][0]["loc"] == loc, (creds, r.text)
        _no_secret(r.text)
    rt.features.values["infra_storage"] = True
    try:  # SNMP is not a node-table kind either
        r = await infra.post(PROFILES, json={"kind": "snmp", "name": "s",
                                             "credentials": {"account_id": a["id"]}})  # fmt: skip
        assert r.status_code == 422 and r.json()["error"]["details"][0]["loc"] == loc
    finally:
        rt.features.values.pop("infra_storage", None)


async def test_detach_keeps_the_login_and_delete_in_use(rt: Any, infra: httpx.AsyncClient) -> None:
    a = await _account(infra)
    w = await _profile(infra, "winrm", "win", {"account_id": a["id"]})
    r = await infra.delete(f"{URL}/{a['id']}")
    assert r.status_code == 409 and r.json()["error"]["code"] == "account_in_use"
    assert r.json()["error"]["details"] == [{"id": w["id"], "kind": "winrm", "name": "win"}]
    # an edit of something else keeps the account
    r = await infra.patch(f"{PROFILES}/{w['id']}", json={"credentials": {"transport": "http"}})
    assert r.status_code == 200 and r.json()["account_id"] == a["id"], r.text
    # detach: the profile keeps its last login as its own
    r = await infra.patch(f"{PROFILES}/{w['id']}", json={"credentials": {"account_id": None}})
    assert r.status_code == 200, r.text
    assert "account_id" not in r.json()
    login = await _login(rt, "winrm", w["id"])
    assert (login["username"], login["password"]) == (UPN, PW) and "account_id" not in login
    # no longer follows the account
    await infra.patch(f"{URL}/{a['id']}", json={"password": PW2})
    assert (await _login(rt, "winrm", w["id"]))["password"] == PW
    assert (await infra.delete(f"{URL}/{a['id']}")).status_code == 204


async def test_profiles_without_account_unchanged(rt: Any, infra: httpx.AsyncClient) -> None:
    p = await _profile(infra, "winrm", "own", {"username": UPN, "password": PW})
    assert "account_id" not in p
    got = (await infra.get(f"{PROFILES}/{p['id']}")).json()
    assert "account_id" not in got
    async with rt.sessionmaker() as s:
        data = (
            await s.execute(
                text("SELECT data FROM connection_profiles WHERE id = :i"), {"i": p["id"]}
            )  # fmt: skip
        ).scalar_one()
    assert "account_id" not in data
    a = await _account(infra)
    assert (await infra.get(f"{URL}/{a['id']}")).json()["used_by"] == []


async def test_writes_need_an_infra_area(rt: Any, admin: httpx.AsyncClient) -> None:
    r = await admin.post(URL, json={"name": "a", "username": UPN, "password": PW})
    assert r.status_code == 409 and r.json()["error"]["code"] == "feature_disabled"
    assert (await admin.get(URL)).status_code == 200


async def test_viewer_refused(viewer: httpx.AsyncClient) -> None:
    assert (await viewer.get(URL)).status_code == 403


async def test_each_protocol_tested_separately(
    rt: Any, infra: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[dict[str, Any]] = []

    async def ldap_test(secret: Any, timeout_s: float = 20.0) -> dict[str, Any]:
        calls.append(dict(secret))
        return {"ok": True, "kind": "ldap", "server": "dc", "ms": 1, "steps": [], "org": None,
                "certificate_sha256": None, "address_tried": 1}  # fmt: skip

    monkeypatch.setattr(conntest, "ldap_test", ldap_test)
    a = await _account(infra)
    ld = await _profile(infra, "ldap", "dir", {"account_id": a["id"], "domain": "corp.example"})
    org = await make_device(infra, name="org-acct")
    r = await infra.put(f"/api/devices/{org['id']}/node-credentials/ldap",
                        json={"profile_id": ld["id"]})  # fmt: skip
    assert r.status_code == 200, r.text
    await infra.patch(f"{URL}/{a['id']}", json={"password": PW2})
    r = await infra.post(f"{PROFILES}/{ld['id']}/test", json={"device_id": org["id"]})
    assert r.status_code == 200, r.text
    _no_secret(r.text)
    assert calls and calls[-1]["password"] == PW2 and calls[-1]["username"] == UPN
    # an unsaved WinRM profile naming the account: its login is used (Kerberos to an IP
    # address is refused before any network step; without the account it would be a 422)
    body = {"kind": "winrm", "host": "192.0.2.1", "credentials": {"account_id": a["id"]}}
    r = await infra.post(f"{PROFILES}/test", json=body)
    assert r.status_code == 502 and r.json()["error"]["details"][0]["reason"] == (
        "ip_address_kerberos"
    ), r.text
    _no_secret(r.text)


async def test_rekey_covers_accounts(rt: Any, infra: httpx.AsyncClient) -> None:
    import secrets

    from netmon.services import rekey, secretbox

    a = await _account(infra)
    w = await _profile(infra, "winrm", "win", {"account_id": a["id"]})
    new_key = secrets.token_urlsafe(48)
    async with rt.engine.connect() as conn:
        await conn.run_sync(lambda c: rekey.rekey_all(c, rt.secret_key, new_key))
        acc = (
            await conn.execute(
                text("SELECT data FROM credential_accounts WHERE id = :i"), {"i": a["id"]}
            )  # fmt: skip
        ).scalar_one()
        prof = (
            await conn.execute(
                text("SELECT data FROM connection_profiles WHERE id = :i"), {"i": w["id"]}
            )  # fmt: skip
        ).scalar_one()
        await conn.rollback()
    plain, bad = secretbox.open_with(new_key, acc, ("password",), accounts.owner(a["id"]))
    assert not bad and plain["password"] == PW
    plain, bad = secretbox.open_with(new_key, prof, cr.WINRM_FIELDS, cr.profile_owner(w["id"]))
    assert not bad and plain["password"] == PW and plain["account_id"] == a["id"]


_ENC = re.compile(r'"[a-z_]+_enc"\s*:\s*"(?!\*\*\*)')


async def test_no_sealed_material_in_audit_or_responses(rt: Any, infra: httpx.AsyncClient) -> None:
    """Coordinator checks: (a) the audit rows of an account change and of the profiles it refreshes
    carry ids / names and masked values only, never a sealed blob; (b) the account and profile
    answers never carry the sealed copy (`password: null`, `password_set` only)."""
    a = await _account(infra)
    w = await _profile(infra, "winrm", "win", {"account_id": a["id"]})
    await infra.patch(f"{URL}/{a['id']}", json={"password": PW2, "username": "other@corp.example"})
    sealed = []
    async with rt.sessionmaker() as s:
        for table, i in (("credential_accounts", a["id"]), ("connection_profiles", w["id"])):
            data = (
                await s.execute(text(f"SELECT data FROM {table} WHERE id = :i"), {"i": i})  # noqa: S608
            ).scalar_one()
            sealed += [v for k, v in data.items() if k.endswith("_enc")]
    assert sealed  # the ciphertexts exist in the database ...
    for kind in ("credential_account", "connection_profile"):
        rows = (await infra.get("/api/audit", params={"entity_type": kind})).json()
        blob = json.dumps(rows)
        for c in sealed:  # ... and never in an audit row
            assert c not in blob
        assert not _ENC.search(blob), blob[:400]  # every *_enc value is "***"
        _no_secret(blob, "other@corp.example")
        for item in rows["items"]:
            assert item["entity_id"] in (a["id"], w["id"])
    answers = [
        (await infra.get(URL)).json(),
        (await infra.get(f"{URL}/{a['id']}")).json(),
        (await infra.get(f"{PROFILES}/{w['id']}")).json(),
        (await infra.get(PROFILES, params={"kind": "winrm"})).json(),
    ]
    for ans in answers:
        blob = json.dumps(ans)
        assert "_enc" not in blob and "sealed" not in blob
        for c in sealed:
            assert c not in blob
        _no_secret(blob)
    acc = answers[1]
    assert acc["password"] is None and acc["password_set"] is True
    prof = answers[2]["credentials"]
    assert prof["password"] is None and prof["password_set"] is True


async def test_infra_off_like_other_infra_routes(rt: Any, admin: httpx.AsyncClient) -> None:
    """With every infra area OFF and no account: writes answer exactly as the infra credential
    kinds do (409 feature_disabled naming the areas); reading lists nothing."""
    r = await admin.post(URL, json={"name": "a", "username": UPN, "password": PW})
    other = await admin.post(
        PROFILES, json={"kind": "http_api", "name": "h", "credentials": {"auth": "none"}}
    )
    assert r.status_code == other.status_code == 409
    assert r.json()["error"]["code"] == other.json()["error"]["code"] == "feature_disabled"
    assert r.json()["error"]["details"] == other.json()["error"]["details"]
    assert (await admin.get(URL)).json() == {"items": [], "total": 0}
