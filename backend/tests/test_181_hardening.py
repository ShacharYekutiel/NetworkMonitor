"""[1.8.1] Security hardening items 3-7 and 9 (API level)."""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

import asyncpg
import httpx
import pytest

from netmon.services.auth import LoginLimiter, LoginThrottled
from netmon.util.urlredact import redact_text, redact_url
from tests.conftest import ADMIN, _plain, make_device, make_sensor, requires_db

LOGIN = {"username": ADMIN["username"], "password": ADMIN["password"]}


def _anon(app: Any) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver")


async def _feature(admin: httpx.AsyncClient, **kw: bool) -> None:
    r = await admin.put("/api/settings", json={f"feature_{k}_enabled": v for k, v in kw.items()})
    assert r.status_code == 200, r.text


# ================================================================ item 3: profile tests
async def _profile(admin: httpx.AsyncClient, kind: str, creds: dict[str, Any]) -> dict:
    r = await admin.post(
        "/api/connection-profiles", json={"kind": kind, "name": f"p-{kind}", "credentials": creds}
    )
    assert r.status_code == 201, r.text
    return r.json()


@requires_db
@pytest.mark.parametrize(
    ("kind", "creds", "secret"),
    [
        ("snmp", {"version": "v2c", "community": "s3cret-comm", "timeout_s": 1}, "community"),
        ("ssh", {"username": "u", "password": "s3cret-pw", "port": 1}, "password"),
    ],
)
async def test_stored_profile_secret_only_to_a_device_that_uses_it(
    admin: httpx.AsyncClient,
    kind: str,
    creds: dict[str, Any],
    secret: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Before 1.8.1 a test against any typed host sent the stored secret there."""
    from netmon.api import conn_profiles as api

    sent: list[str] = []

    async def fake_run(rt, session, ctx, kind_, stored, pid, name, body, entity_id=None):  # type: ignore[no-untyped-def]
        sent.append(body.host or f"device:{body.device_id}")
        return {"ok": True}

    monkeypatch.setattr(api, "_run_test", fake_run)
    p = await _profile(admin, kind, creds)
    url = f"/api/connection-profiles/{p['id']}/test"
    # a typed host with the stored secret: refused before anything is sent
    r = await admin.post(url, json={"host": "198.51.100.7"})
    assert r.status_code == 422, r.text
    err = r.json()["error"]
    assert err["code"] == "secret_required"
    assert err["details"] == [
        {"loc": ["body", "credentials", secret], "msg": "required for this target"}
    ]
    # a device that does not use the profile: refused too
    d = await make_device(admin, name="other", host="198.51.100.8")
    r = await admin.post(url, json={"device_id": d["id"]})
    assert r.status_code == 422 and r.json()["error"]["code"] == "secret_required"
    assert sent == []
    # the secret entered again: allowed against the typed host
    r = await admin.post(url, json={"host": "198.51.100.7", "credentials": {secret: "typed"}})
    assert r.status_code == 200, r.text
    # the device uses the profile through its group: allowed with the stored secret
    g = (await admin.get(f"/api/devices/{d['id']}")).json()["group_id"]
    r = await admin.patch(f"/api/groups/{g}", json={f"{kind}_profile_id": p["id"]})
    assert r.status_code == 200, r.text
    r = await admin.post(url, json={"device_id": d["id"]})
    assert r.status_code == 200, r.text
    assert sent == ["198.51.100.7", f"device:{d['id']}"]


@requires_db
@pytest.mark.parametrize(
    ("kind", "creds", "manual", "secret"),
    [
        (
            "snmp",
            {"version": "v2c", "community": "stored-comm", "timeout_s": 1},
            {"version": "v2c", "community": "own-comm"},
            "community",
        ),
        (
            "ssh",
            {"username": "u", "password": "stored-pw", "port": 1},
            {"username": "own", "password": "own-pw"},
            "password",
        ),
    ],
)
async def test_stored_secret_follows_the_devices_effective_profile(
    admin: httpx.AsyncClient,
    kind: str,
    creds: dict[str, Any],
    manual: dict[str, Any],
    secret: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """[1.8.1 fix] A reference higher in the chain is not enough: the device qualifies only
    when its effective credentials resolve to the profile (the owner's repro: a device with
    its own manual credentials under a group assigned the profile got the stored secret)."""
    from netmon.api import conn_profiles as api

    sent: list[int] = []

    async def fake_run(rt, session, ctx, kind_, stored, pid, name, body, entity_id=None):  # type: ignore[no-untyped-def]
        sent.append(body.device_id)
        return {"ok": True}

    monkeypatch.setattr(api, "_run_test", fake_run)
    p = await _profile(admin, kind, creds)
    r = await admin.post(
        "/api/connection-profiles",
        json={"kind": kind, "name": f"other-{kind}", "credentials": creds},
    )
    assert r.status_code == 201, r.text
    other = r.json()
    url = f"/api/connection-profiles/{p['id']}/test"
    top = await admin.post("/api/groups", json={"name": "Top"})
    assert top.status_code == 201, top.text
    top_id = top.json()["id"]
    r = await admin.patch(f"/api/groups/{top_id}", json={f"{kind}_profile_id": p["id"]})
    assert r.status_code == 200, r.text
    sub = await admin.post("/api/groups", json={"name": "Sub", "parent_id": top_id})
    assert sub.status_code == 201, sub.text
    sub_id = sub.json()["id"]

    async def refused(device_id: int) -> None:
        r = await admin.post(url, json={"device_id": device_id})
        assert r.status_code == 422, r.text
        assert r.json()["error"]["code"] == "secret_required"
        assert r.json()["error"]["details"][0]["loc"] == ["body", "credentials", secret]

    async def allowed(device_id: int) -> None:
        r = await admin.post(url, json={"device_id": device_id})
        assert r.status_code == 200, r.text

    # inheriting through the group (two levels): uses the profile
    inh = await make_device(admin, name="inherits", host="198.51.100.20", group_id=sub_id)
    await allowed(inh["id"])
    # own manual credentials take precedence over the group's profile
    man = await make_device(
        admin,
        name="manual",
        host="198.51.100.21",
        group_id=top_id,
        **{f"{kind}_credentials": manual},
    )
    await refused(man["id"])
    # own different profile under the group with this profile
    own = await make_device(admin, name="own", host="198.51.100.22", group_id=top_id)
    r = await admin.patch(f"/api/devices/{own['id']}", json={f"{kind}_profile_id": other["id"]})
    assert r.status_code == 200, r.text
    await refused(own["id"])
    # directly assigned (the device's group has no profile): uses it
    direct = await make_device(admin, name="direct", host="198.51.100.23")
    r = await admin.patch(f"/api/devices/{direct['id']}", json={f"{kind}_profile_id": p["id"]})
    assert r.status_code == 200, r.text
    await allowed(direct["id"])
    # a lower group with manual credentials hides the higher group's profile
    r = await admin.patch(f"/api/groups/{sub_id}", json={f"{kind}_credentials": manual})
    assert r.status_code == 200, r.text
    await refused(inh["id"])
    # ... and a lower group with another profile too
    r = await admin.patch(f"/api/groups/{sub_id}", json={f"{kind}_profile_id": other["id"]})
    assert r.status_code == 200, r.text
    await refused(inh["id"])
    assert sent == [inh["id"], direct["id"]]


@requires_db
async def test_snmp_v3_secret_rule_follows_the_version(
    admin: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from netmon.api import conn_profiles as api

    async def fake_run(*a: Any, **k: Any) -> dict:
        return {"ok": True}

    monkeypatch.setattr(api, "_run_test", fake_run)
    p = await _profile(
        admin,
        "snmp",
        {
            "version": "v3",
            "v3_username": "u",
            "v3_security_level": "authPriv",
            "v3_auth_protocol": "SHA",
            "v3_auth_key": "authkey123",
            "v3_priv_protocol": "AES128",
            "v3_priv_key": "privkey123",
        },
    )
    url = f"/api/connection-profiles/{p['id']}/test"
    r = await admin.post(url, json={"host": "198.51.100.9", "credentials": {"v3_auth_key": "x"}})
    assert r.status_code == 422
    assert [d["loc"][-1] for d in r.json()["error"]["details"]] == ["v3_priv_key"]
    r = await admin.post(
        url,
        json={
            "host": "198.51.100.9",
            "credentials": {"v3_auth_key": "a" * 8, "v3_priv_key": "b" * 8},
        },
    )
    assert r.status_code == 200, r.text


@requires_db
async def test_ldap_test_with_other_servers_needs_the_password(
    rt: Any, admin: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[Any] = []

    async def fake_test(cfg: Any) -> dict:
        calls.append(list(cfg.servers))
        return {"ok": True}

    monkeypatch.setattr(admin._transport.app.state.directory, "test_connection", fake_test)  # type: ignore[attr-defined]  # noqa: SLF001
    r = await admin.put(
        "/api/settings",
        json={
            "ldap": {
                "servers": ["dc1.example.test"],
                "domain": "example.test",
                "bind_dn": "CN=svc,DC=example,DC=test",
                "bind_password": "bind-s3cret",
            }
        },
    )
    assert r.status_code == 200, r.text
    assert (await admin.post("/api/ldap/test", json={})).status_code == 200
    r = await admin.post("/api/ldap/test", json={"ldap": {"servers": ["evil.example.net"]}})
    assert r.status_code == 422 and r.json()["error"]["code"] == "secret_required"
    r = await admin.post(
        "/api/ldap/test", json={"ldap": {"servers": ["evil.example.net"], "bind_password": "x"}}
    )
    assert r.status_code == 200
    r = await admin.post("/api/ldap/test", json={"ldap": {"tls_verify": False}})
    assert r.status_code == 422
    assert calls == [["dc1.example.test"], ["evil.example.net"]]


# ================================================================ item 4: API tokens
async def _token(c: httpx.AsyncClient, name: str = "t") -> str:
    r = await c.post("/api/tokens", json={"name": name, "role": "admin"})
    assert r.status_code == 201, r.text
    return str(r.json()["token"])


async def _token_works(app: Any, token: str) -> bool:
    async with _anon(app) as c:
        r = await c.get("/api/devices", headers={"Authorization": f"Bearer {token}"})
        return r.status_code == 200


@requires_db
async def test_password_change_revokes_api_tokens(
    rt: Any, app: Any, admin: httpx.AsyncClient
) -> None:
    await _feature(admin, audit=True)
    tok = await _token(admin)
    assert await _token_works(app, tok)
    r = await admin.post(
        "/api/auth/change-password",
        json={"current_password": ADMIN["password"], "new_password": "N3w-password-1"},
    )
    assert r.status_code == 204
    assert not await _token_works(app, tok)
    items = (await admin.get("/api/tokens")).json()["items"]
    assert items[0]["state"] == "revoked"
    audit = (await admin.get("/api/audit", params={"action": "api_token.revoke"})).json()
    assert audit["items"][0]["changes"]["reason"] == [None, "password_change"]
    # keep them: revoke_api_tokens false
    tok2 = await _token(admin, "t2")
    r = await admin.post(
        "/api/auth/change-password",
        json={
            "current_password": "N3w-password-1",
            "new_password": "N3w-password-2",
            "revoke_api_tokens": False,
        },
    )
    assert r.status_code == 204
    assert await _token_works(app, tok2)


@requires_db
async def test_logout_everywhere_revokes_api_tokens(app: Any, admin: httpx.AsyncClient) -> None:
    tok = await _token(admin)
    r = await admin.post("/api/auth/logout", json={"everywhere": True, "revoke_api_tokens": False})
    assert r.status_code == 204
    assert await _token_works(app, tok)
    assert (await admin.post("/api/auth/login", json=LOGIN)).status_code == 200
    assert (await admin.post("/api/auth/logout", json={"everywhere": True})).status_code == 204
    assert not await _token_works(app, tok)
    # a plain logout (this browser only) keeps the tokens
    assert (await admin.post("/api/auth/login", json=LOGIN)).status_code == 200
    tok3 = await _token(admin, "t3")
    assert (await admin.post("/api/auth/logout")).status_code == 204
    assert await _token_works(app, tok3)


@requires_db
async def test_admin_password_reset_revokes_the_users_tokens(
    app: Any, admin: httpx.AsyncClient
) -> None:
    r = await admin.post(
        "/api/users", json={"username": "operator", "password": "op-password-1", "role": "admin"}
    )
    assert r.status_code == 201, r.text
    uid = r.json()["id"]
    async with _anon(app) as op:
        await op.post("/api/auth/login", json={"username": "operator", "password": "op-password-1"})
        tok = await _token(op)
    assert await _token_works(app, tok)
    r = await admin.patch(f"/api/users/{uid}", json={"password": "op-password-2"})
    assert r.status_code == 200
    assert not await _token_works(app, tok)


# ================================================================ item 5: unknown sources
@requires_db
async def test_new_installation_drops_unknown_sources(admin: httpx.AsyncClient) -> None:
    s = (await admin.get("/api/settings")).json()
    assert s["ingest_unknown_sources"] == "drop"
    r = await admin.put("/api/settings", json={"ingest_unknown_sources": "store"})
    assert r.status_code == 200 and r.json()["ingest_unknown_sources"] == "store"


# ================================================================ item 6: HTTP sensor URL
def test_redact_url() -> None:
    assert redact_url("https://user:pw@h.example/x?a=1") == "https://***@h.example/x?a=1"
    assert (
        redact_url("http://{host}:8080/s?token=abc&page=2")
        == "http://{host}:8080/s?token=***&page=2"
    )
    long = "A1b2C3d4E5f6G7h8I9"
    assert redact_url(f"https://h/x?v={long}") == "https://h/x?v=***"
    assert redact_url("https://h/x#access_token=zz&s=1") == "https://h/x#access_token=***&s=1"
    assert redact_url("https://h/path/only") == "https://h/path/only"
    assert (
        redact_text("GET https://u:p@h/x?api_key=1 failed")
        == "GET https://***@h/x?api_key=*** failed"
    )


@requires_db
async def test_http_sensor_url_secrets_hidden_from_viewers(
    admin: httpx.AsyncClient, viewer: httpx.AsyncClient
) -> None:
    d = await make_device(admin, name="web", host="10.0.0.80")
    url = "https://monitor:pa55word@10.0.0.80/health?api_key=k3y-value&lang=en"
    s = await make_sensor(admin, d["id"], "http", {"url": url}, interval_s=3600)
    assert (await admin.get(f"/api/sensors/{s['id']}")).json()["config"]["url"] == url
    for path in (f"/api/sensors/{s['id']}", "/api/sensors"):
        body = (await viewer.get(path)).text
        assert "pa55word" not in body and "k3y-value" not in body, path
    got = (await viewer.get(f"/api/sensors/{s['id']}")).json()["config"]["url"]
    assert got == "https://***@10.0.0.80/health?api_key=***&lang=en"
    for path in (f"/api/devices/{d['id']}/dashboard", "/api/dashboard"):
        r = await viewer.get(path)
        if r.status_code == 200:
            assert "pa55word" not in r.text and "k3y-value" not in r.text, path


async def test_http_check_message_hides_url_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    from netmon.poller.checks import http as http_check
    from tests.test_checks import ctx

    async def boom(c: Any) -> Any:
        from netmon.poller.types import CheckResult

        return CheckResult(False, "Connection failed: https://u:topsecret@h/x?token=abc")

    monkeypatch.setattr(http_check, "_run", boom)
    res = await http_check.run(ctx("http", {"url": "https://u:topsecret@h/x"}))
    assert "topsecret" not in res.message and "token=***" in res.message


# ================================================================ item 7: login throttling
async def test_user_slowdown_is_a_delay_never_a_lockout() -> None:
    lim = LoginLimiter(user_after=lambda: 3)
    lim.USER_BASE_DELAY_S = 0.05
    lim.USER_MAX_DELAY_S = 0.2
    for i in range(3):
        lim.fail(f"10.0.0.{i}", "Victim")  # three different addresses
    assert lim.user_delay("victim") == pytest.approx(0.05)
    # an unknown name behaves exactly the same
    for i in range(3):
        lim.fail(f"10.0.1.{i}", "nobody-here")
    assert lim.user_delay("nobody-here") == lim.user_delay("victim")
    t0 = time.monotonic()
    async with lim.user_slot("VICTIM"):
        pass
    assert time.monotonic() - t0 >= 0.04
    # attempts are answered one at a time
    order: list[int] = []

    async def attempt(n: int) -> None:
        async with lim.user_slot("victim"):
            order.append(n)
            await asyncio.sleep(0)

    await asyncio.gather(*(attempt(n) for n in range(3)))
    assert sorted(order) == [0, 1, 2]
    # a success clears the name (never locked out)
    lim.reset("10.0.0.9", "victim")
    assert lim.user_delay("victim") == 0
    # too many waiting: 429 at once instead of an unbounded queue
    for i in range(3):
        lim.fail(f"10.0.2.{i}", "busy")
    lim._user_waiting["busy"] = lim.USER_MAX_WAITING  # noqa: SLF001
    with pytest.raises(LoginThrottled):
        async with lim.user_slot("busy"):
            pass
    # 0 = off
    off = LoginLimiter(user_after=lambda: 0)
    for i in range(10):
        off.fail(f"10.0.3.{i}", "x")
    assert off.user_delay("x") == 0


@requires_db
async def test_login_slowdown_setting_and_responses(
    rt: Any, app: Any, admin: httpx.AsyncClient
) -> None:
    s = (await admin.get("/api/settings")).json()
    assert s["login_user_slowdown_after"] == 5
    r = await admin.put("/api/settings", json={"login_user_slowdown_after": 2})
    assert r.status_code == 200 and rt.security.login_user_slowdown_after == 2
    lim = app.state.login_limiter
    lim.USER_BASE_DELAY_S = 0.01
    try:
        async with _anon(app) as c:
            answers = []
            for name in ("admin", "no-such-user"):
                for _ in range(3):
                    r = await c.post("/api/auth/login", json={"username": name, "password": "bad"})
                    answers.append((r.status_code, r.json()["error"]["code"]))
            assert set(answers) == {(401, "invalid_credentials")}
            assert lim.user_delay("admin") == lim.user_delay("no-such-user") > 0
            # the right password still signs in (after the delay)
            r = await c.post("/api/auth/login", json=LOGIN)
            assert r.status_code == 200
            assert lim.user_delay("admin") == 0
    finally:
        lim.USER_BASE_DELAY_S = LoginLimiter.USER_BASE_DELAY_S
    assert (
        await admin.put("/api/settings", json={"login_user_slowdown_after": -1})
    ).status_code == 422


# ================================================================ item 9: plaintext / setup
@requires_db
async def test_no_plaintext_copy_of_encrypted_secrets(rt: Any, admin: httpx.AsyncClient) -> None:
    """Before 1.8.1 the SNMP community, the SMTP password and the channel secrets were also
    stored in clear next to their encrypted copy."""
    d = await make_device(
        admin, name="snmp", host="10.0.0.9", snmp_credentials={"community": "Plain-C0mm"}
    )
    r = await admin.put(
        "/api/settings", json={"smtp": {"host": "10.0.0.25", "password": "Plain-Sm7p"}}
    )
    assert r.status_code == 200
    r = await admin.post(
        "/api/notification-channels",
        json={
            "name": "hook",
            "type": "webhook",
            "config": {"url": "http://10.0.0.5/h?token=Plain-T0k", "headers": {"X-Key": "Plain-H"}},
        },
    )
    assert r.status_code == 201, r.text
    conn = await asyncpg.connect(_plain(rt.settings.database_url))
    try:
        dump = json.dumps(
            [
                await conn.fetchval(
                    "SELECT snmp_credentials::text FROM devices WHERE id=$1", d["id"]
                ),
                await conn.fetchval("SELECT value::text FROM settings WHERE key='smtp'"),
                await conn.fetchval("SELECT config::text FROM notification_channels"),
            ]
        )
    finally:
        await conn.close()
    for plain in ("Plain-C0mm", "Plain-Sm7p", "Plain-T0k", "Plain-H"):
        assert plain not in dump, plain
    # and they still work (read back decrypted where the API shows them)
    got = (await admin.get(f"/api/devices/{d['id']}")).json()
    assert got["snmp_credentials"]["community_set"] is True


@requires_db
async def test_webhook_secret_parts_are_write_only(admin: httpx.AsyncClient) -> None:
    r = await admin.post(
        "/api/notification-channels",
        json={
            "name": "hook",
            "type": "webhook",
            "config": {
                "url": "https://hooks.example.net/services/T0/B0/S3cretPath",
                "headers": {"Authorization": "Bearer S3cretHdr"},
            },
        },
    )
    assert r.status_code == 201, r.text
    ch = r.json()
    assert "S3cret" not in json.dumps(ch)
    assert ch["config"]["url"] is None and ch["config"]["url_set"] is True
    assert ch["config"]["url_host"] == "hooks.example.net"
    assert ch["config"]["headers"] == {"Authorization": None} and ch["config"]["headers_set"]
    listed = (await admin.get("/api/notification-channels")).text
    assert "S3cret" not in listed
    # PATCH without url / with a null header value keeps the stored values
    r = await admin.patch(
        f"/api/notification-channels/{ch['id']}",
        json={"config": {"headers": {"Authorization": None, "X-New": "v"}, "timeout_s": 5}},
    )
    assert r.status_code == 200, r.text
    assert r.json()["config"]["headers"] == {"Authorization": None, "X-New": None}
    from netmon.models import NotificationChannel
    from netmon.services import secretbox

    rt = admin._transport.app.state.rt  # type: ignore[attr-defined]  # noqa: SLF001
    async with rt.sessionmaker() as s:
        row = await s.get(NotificationChannel, ch["id"])
        plain = secretbox.open_channel(row.type, row.id, row.config)
    assert plain["url"].endswith("/S3cretPath")
    assert plain["headers"] == {"Authorization": "Bearer S3cretHdr", "X-New": "v"}
    # a new header without a value is an error; an empty url is an error
    r = await admin.patch(
        f"/api/notification-channels/{ch['id']}", json={"config": {"headers": {"Y": None}}}
    )
    assert r.status_code == 422
    r = await admin.post(
        "/api/notification-channels", json={"name": "x", "type": "webhook", "config": {}}
    )
    assert r.status_code == 422


@requires_db
async def test_setup_token(rt: Any, app: Any, client: httpx.AsyncClient) -> None:
    """Pre-setup takeover: without the one-time token nobody can claim the installation."""
    from netmon.services import setup_token

    rt.settings.netmon_setup_token_required = True
    rt.setup_token = None
    try:
        st = (await client.get("/api/setup/status")).json()
        assert st == {"setup_required": True, "setup_token_required": True}
        token = setup_token.current(rt, announce=True)
        assert token and setup_token.token_path(rt).read_text().strip() == token
        r = await client.post("/api/setup", json=ADMIN)
        assert r.status_code == 403 and r.json()["error"]["code"] == "setup_token_invalid"
        r = await client.post("/api/setup", json={**ADMIN, "setup_token": "wrong"})
        assert r.status_code == 403
        assert (await client.get("/api/setup/status")).json()["setup_required"] is True
        r = await client.post("/api/setup", json={**ADMIN, "setup_token": token})
        assert r.status_code == 201, r.text
        assert not setup_token.token_path(rt).exists() and rt.setup_token is None
        st = (await client.get("/api/setup/status")).json()
        assert st == {"setup_required": False, "setup_token_required": False}
    finally:
        rt.settings.netmon_setup_token_required = False
        setup_token.finished(rt)


@requires_db
async def test_setup_token_preset_and_off(rt: Any, client: httpx.AsyncClient) -> None:
    from netmon.services import setup_token

    rt.settings.netmon_setup_token_required = True
    rt.settings.netmon_setup_token = "known-by-the-installer"
    try:
        assert setup_token.current(rt) == "known-by-the-installer"
        assert not setup_token.token_path(rt).exists()  # a preset token is never written
        r = await client.post("/api/setup", json={**ADMIN, "setup_token": "known-by-the-installer"})
        assert r.status_code == 201, r.text
    finally:
        rt.settings.netmon_setup_token_required = False
        rt.settings.netmon_setup_token = None
        setup_token.finished(rt)


def test_setup_token_wrong_tries_are_throttled() -> None:
    from netmon.api.auth import SETUP_THROTTLE_NAME

    lim = LoginLimiter()
    for _ in range(10):
        lim.fail("10.9.9.9", SETUP_THROTTLE_NAME)
    assert lim.blocked("10.9.9.9", SETUP_THROTTLE_NAME)
