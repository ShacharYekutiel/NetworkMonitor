"""[teams-T] T-B3: membership refresh at sign-in (data-model § [teams-T] Membership refresh).

Pure planner / rotation / SID / OIDC claim cases; LDAP login against the fake AD
(tests/sim/ldap: Team-Storage is nested in Team-Servers) — nested member added, removed member
dropped, unresolvable DN, SID change, rotation cap, feature OFF issues no team search (the sim's
search log), a refresh error never fails the login; Kerberos lookup path; OIDC claims and
overage; the directory test endpoint and the group resolution at save."""

from __future__ import annotations

import struct
from datetime import UTC, datetime
from typing import Any

import asyncpg
import httpx
import pytest

from netmon.services import team_sync
from netmon.services.team_sync import LdapTeam, oidc_members, plan_sync, rotation, sid_to_str
from tests.conftest import _plain, requires_db
from tests.fixtures_2b3_auth import ldap_settings

BASE = "OU=Groups,DC=example,DC=net"
SERVERS = f"CN=Team-Servers,{BASE}"
STORAGE = f"CN=Team-Storage,{BASE}"


# ------------------------------------------------------------------ pure
@pytest.mark.parametrize(
    ("current", "member", "checked", "add", "remove", "keep"),
    [
        (set(), {1}, {1}, {1}, set(), set()),
        ({1}, set(), {1}, set(), {1}, set()),
        ({1}, {1}, {1}, set(), set(), {1}),
        ({1, 2}, {1}, {1}, set(), set(), {1}),  # 2 not tested: kept as it is
        ({2}, {1}, {1, 2}, {1}, {2}, set()),
        (set(), {3}, {1}, set(), set(), set()),  # member of an untested team: ignored
        (set(), set(), set(), set(), set(), set()),
    ],
)
def test_plan_sync(
    current: set[int],
    member: set[int],
    checked: set[int],
    add: set[int],
    remove: set[int],
    keep: set[int],
) -> None:
    assert plan_sync(current, member, checked) == (add, remove, keep)


def test_rotation() -> None:
    teams = [LdapTeam(i, f"CN={i}") for i in (5, 1, 3, 2, 4)]
    assert [t.id for t in rotation(teams, 7, 100, 10)] == [1, 2, 3, 4, 5]
    assert [t.id for t in rotation(teams, 0, 0, 2)] == [1, 2]
    assert [t.id for t in rotation(teams, 0, 4, 2)] == [5, 1]  # wraps
    seen: set[int] = set()
    for minute in range(5):
        seen |= {t.id for t in rotation(teams, 3, minute, 2)}
    assert seen == {1, 2, 3, 4, 5}  # every team is reached over successive sign-ins
    assert rotation([], 1, 1, 5) == []


def test_sid_to_str() -> None:
    raw = bytes([1, 5]) + (5).to_bytes(6, "big") + struct.pack("<5I", 21, 1, 2, 3, 1104)
    assert sid_to_str(raw) == "S-1-5-21-1-2-3-1104"
    assert sid_to_str(None) is None and sid_to_str(b"\x01") is None
    assert sid_to_str(bytes([1, 5]) + b"\x00" * 6) is None  # truncated


def test_oidc_members() -> None:
    teams = [(1, "Grp-A"), (2, "role.ops"), (3, "grp-b")]
    claims = {"groups": ["grp-a", "GRP-B"], "roles": ["role.ops", "Role.Ops2"]}
    assert oidc_members(teams, claims, "groups") == ({1, 3}, False)
    assert oidc_members(teams, claims, "app_roles") == ({2}, False)
    assert oidc_members(teams, {"roles": ["ROLE.OPS"]}, "app_roles") == (set(), False)  # exact
    over = {"_claim_names": {"groups": "src1"}, "groups": ["grp-a"]}
    assert oidc_members(teams, over, "groups") == (None, True)
    assert oidc_members(teams, {"groups": "x"}, "groups") == (set(), False)


# ------------------------------------------------------------------ with the database


async def _sql(rt: Any, sql: str, *args: Any) -> Any:
    conn = await asyncpg.connect(_plain(rt.settings.database_url))
    try:
        return await conn.fetch(sql, *args)
    finally:
        await conn.close()


async def _login(app: Any, username: str, password: str = "Passw0rd!") -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as c:
        return await c.post("/api/auth/login", json={"username": username, "password": password})


@pytest.fixture
async def env(rt: Any, admin: httpx.AsyncClient, fake_ad: Any, feats: Any) -> Any:
    await _sql(rt, "DELETE FROM teams")
    feats(ldap=True, audit=True, user_teams=True)
    r = await admin.put("/api/settings", json={"ldap": ldap_settings(fake_ad)})
    assert r.status_code == 200, r.text
    return fake_ad


async def _team(admin: httpx.AsyncClient, name: str, source: str, ref: str) -> dict[str, Any]:
    r = await admin.post("/api/teams", json={"name": name, "source": source, "directory_ref": ref})
    assert r.status_code == 201, r.text
    return r.json()


async def _members(rt: Any, team_id: int) -> dict[str, str]:
    rows = await _sql(
        rt,
        "SELECT u.username, m.origin FROM team_members m JOIN users u ON u.id = m.user_id "
        "WHERE m.team_id = $1",
        team_id,
    )
    return {r["username"]: r["origin"] for r in rows}


def _team_searches(ad: Any) -> list[dict]:
    teams = {SERVERS.lower(), STORAGE.lower(), f"CN=Nope,{BASE}".lower()}
    return [s for s in ad.searches if str(s["base"]).lower() in teams]


@requires_db
async def test_save_resolves_the_group(rt: Any, env: Any, admin: httpx.AsyncClient) -> None:
    t = await _team(admin, "Servers", "ldap", SERVERS)
    assert t["directory_sid"] and t["directory_sid"].startswith("S-1-5-21-")
    assert t["directory_missing"] is False and t["last_directory_check_at"]
    gone = await _team(admin, "Gone", "ldap", f"CN=Nope,{BASE}")
    assert gone["directory_missing"] is True and gone["directory_sid"] is None
    # re-save with a valid DN re-binds
    r = await admin.patch(f"/api/teams/{gone['id']}", json={"directory_ref": STORAGE})
    assert r.json()["directory_missing"] is False and r.json()["directory_sid"]


@requires_db
async def test_ldap_login_refresh(rt: Any, app: Any, env: Any, admin: httpx.AsyncClient) -> None:
    ad = env
    servers = await _team(admin, "Servers", "ldap", SERVERS)
    storage = await _team(admin, "Storage", "ldap", STORAGE)
    local = (await admin.post("/api/teams", json={"name": "L", "source": "local"})).json()
    r = await _login(app, "tstorage")
    assert r.status_code == 200, r.text
    uid = r.json()["user"]["id"]
    # nested: Team-Storage ⊂ Team-Servers
    assert await _members(rt, servers["id"]) == {"tstorage": "directory"}
    assert await _members(rt, storage["id"]) == {"tstorage": "directory"}
    assert await _members(rt, local["id"]) == {}
    sync = await _sql(rt, "SELECT * FROM audit_log WHERE action = 'team.member_sync'")
    assert len(sync) == 1 and sync[0]["entity_id"] == uid and sync[0]["actor_user_id"] == uid
    r = await _login(app, "tserver")
    assert await _members(rt, servers["id"]) == {"tstorage": "directory", "tserver": "directory"}
    assert await _members(rt, storage["id"]) == {"tstorage": "directory"}
    # unchanged login: synced_at only, no audit row
    await _login(app, "tstorage")
    assert len(await _sql(rt, "SELECT 1 FROM audit_log WHERE action = 'team.member_sync'")) == 2
    # removed in the directory -> dropped at the next sign-in
    user = ad.d.entries[_norm(ad, "CN=Team Storage,OU=Users,OU=Example,DC=example,DC=net")]
    user.set("memberOf", [g for g in user.get("memberOf") if "Team-Storage" not in g])
    group = ad.d.entries[_norm(ad, STORAGE)]
    group.set("member", [m for m in group.get("member") if "Team Storage" not in m])
    await _login(app, "tstorage")
    assert await _members(rt, storage["id"]) == {}
    assert await _members(rt, servers["id"]) == {"tserver": "directory"}
    me = (await admin.get(f"/api/teams/{servers['id']}")).json()
    assert me["last_directory_check_at"] and me["directory_missing"] is False


def _norm(ad: Any, dn: str) -> str:
    import fake_ad  # type: ignore[import-not-found]

    return fake_ad.norm_dn(dn)


@requires_db
async def test_sid_change_and_unresolvable_dn(
    rt: Any, app: Any, env: Any, admin: httpx.AsyncClient
) -> None:
    ad = env
    servers = await _team(admin, "Servers", "ldap", SERVERS)
    await _login(app, "tserver")
    assert await _members(rt, servers["id"]) == {"tserver": "directory"}
    # the group is replaced by another with the same DN: SID changes -> suspended, members kept
    import fake_ad  # type: ignore[import-not-found]

    ad.d.entries[_norm(ad, SERVERS)].set("objectSid", [fake_ad.group_sid("other", 4242)])
    await _login(app, "tserver")
    t = (await admin.get(f"/api/teams/{servers['id']}")).json()
    assert t["directory_missing"] is True
    assert await _members(rt, servers["id"]) == {"tserver": "directory"}
    # a suspended team is not tested any more
    ad.searches.clear()
    await _login(app, "tserver")
    assert _team_searches(ad) == []
    # DN that disappears
    storage = await _team(admin, "Storage", "ldap", STORAGE)
    del ad.d.entries[_norm(ad, STORAGE)]
    await _login(app, "tstorage")
    assert (await admin.get(f"/api/teams/{storage['id']}")).json()["directory_missing"] is True


@requires_db
async def test_feature_off_issues_no_team_search(
    rt: Any, app: Any, env: Any, admin: httpx.AsyncClient, feats: Any
) -> None:
    ad = env
    servers = await _team(admin, "Servers", "ldap", SERVERS)
    feats(ldap=True, audit=True, user_teams=False)
    ad.searches.clear()
    r = await _login(app, "tserver")
    assert r.status_code == 200
    assert _team_searches(ad) == []
    assert await _members(rt, servers["id"]) == {}


@requires_db
async def test_cap_rotation(rt: Any, app: Any, env: Any, admin: httpx.AsyncClient) -> None:
    ad = env
    await _team(admin, "Servers", "ldap", SERVERS)
    await _team(admin, "Storage", "ldap", STORAGE)
    r = await admin.put("/api/settings", json={"teams_ldap_max_groups_per_login": 1})
    assert r.status_code == 200
    ad.searches.clear()
    await _login(app, "tstorage")
    bases = {str(s["base"]).lower() for s in _team_searches(ad)}
    assert len(bases) == 1  # one team per sign-in


@requires_db
async def test_refresh_error_never_fails_login(
    rt: Any, app: Any, env: Any, admin: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    servers = await _team(admin, "Servers", "ldap", SERVERS)

    def boom(conn: Any, dn: str) -> Any:
        raise RuntimeError("directory exploded")

    monkeypatch.setattr(team_sync, "resolve_group", boom)
    r = await _login(app, "tserver")
    assert r.status_code == 200, r.text
    t = (await admin.get(f"/api/teams/{servers['id']}")).json()
    assert await _members(rt, servers["id"]) == {}
    assert t["last_directory_check_at"] == servers["last_directory_check_at"]  # not advanced

    async def broken(*a: Any, **k: Any) -> Any:
        raise RuntimeError("db")

    monkeypatch.setattr(team_sync, "_ldap_teams", broken)
    assert (await _login(app, "tserver")).status_code == 200


@requires_db
async def test_kerberos_lookup_path(rt: Any, app: Any, env: Any, admin: httpx.AsyncClient) -> None:
    from netmon.auth import ldap_config
    from netmon.services import settings as settings_svc

    await _team(admin, "Servers", "ldap", SERVERS)
    async with rt.sessionmaker() as s:
        cfg = ldap_config.to_config(await settings_svc.get(s, "ldap"), rt.secret_key)
        teams = await team_sync.ldap_teams_for_login(rt, s, "tstorage", datetime.now(UTC))
    assert teams and teams[0].dn == SERVERS
    out = await app.state.directory.lookup(cfg, "tstorage", teams=teams)
    assert out.ok and out.user.team_refresh.member == {teams[0].id}
    out = await app.state.directory.lookup(cfg, "tstorage")
    assert out.ok and not hasattr(out.user, "team_refresh")


@requires_db
async def test_directory_test_endpoint(rt: Any, env: Any, admin: httpx.AsyncClient) -> None:
    servers = await _team(admin, "Servers", "ldap", SERVERS)
    url = f"/api/teams/{servers['id']}/directory-test"
    r = await admin.post(url, json={"username": "tstorage"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["member"] is True and body["user_found"] and body["group_found"]
    assert set(body) == {"member", "user_found", "group_found", "detail"}
    r = await admin.post(url, json={"username": "jdoe"})
    assert r.json()["member"] is False and r.json()["user_found"] is True
    r = await admin.post(url, json={"username": "nobody"})
    assert r.json()["user_found"] is False
    assert await _sql(rt, "SELECT 1 FROM team_members") == []  # nothing stored
    oidc = await _team(admin, "Apps", "oidc", "grp")
    r = await admin.post(f"/api/teams/{oidc['id']}/directory-test", json={"username": "x"})
    assert r.status_code == 422 and r.json()["error"]["code"] == "directory_test_unsupported"
    local = (await admin.post("/api/teams", json={"name": "L", "source": "local"})).json()
    r = await admin.post(f"/api/teams/{local['id']}/directory-test", json={"username": "x"})
    assert r.status_code == 422
    gone = await _team(admin, "Gone", "ldap", f"CN=Nope,{BASE}")
    await _sql(rt, "UPDATE teams SET directory_missing = false WHERE id = $1", gone["id"])
    r = await admin.post(f"/api/teams/{gone['id']}/directory-test", json={"username": "tserver"})
    assert r.json()["group_found"] is False
    assert (await admin.get(f"/api/teams/{gone['id']}")).json()["directory_missing"] is True


@requires_db
async def test_directory_test_without_directory(
    rt: Any, admin: httpx.AsyncClient, feats: Any
) -> None:
    await _sql(rt, "DELETE FROM teams")
    feats(user_teams=True)
    t = await _team(admin, "Servers", "ldap", SERVERS)
    assert t["directory_sid"] is None and t["directory_missing"] is False  # nothing known
    r = await admin.post(f"/api/teams/{t['id']}/directory-test", json={"username": "x"})
    assert r.status_code == 503


@requires_db
async def test_oidc_write(rt: Any, admin: httpx.AsyncClient, feats: Any) -> None:
    from netmon.models.users import User
    from netmon.services import settings_p3c
    from netmon.services.audit import AuditCtx

    await _sql(rt, "DELETE FROM teams")
    feats(user_teams=True, audit=True)
    a = await _team(admin, "A", "oidc", "Grp-A")
    b = await _team(admin, "B", "oidc", "grp-b")
    uid = int((await admin.get("/api/auth/me")).json()["user"]["id"])
    now = datetime.now(UTC)

    async def run(claims: dict[str, Any]) -> None:
        async with rt.sessionmaker() as s:
            user = await s.get(User, uid)
            actor = AuditCtx(actor_type="user", actor_user_id=uid, actor_name="admin", enabled=True)
            await team_sync.write_oidc(s, rt, actor, user, claims, now)
            await s.commit()

    async with rt.sessionmaker() as s:
        cfg = await settings_p3c.get(s, "oidc")
        cfg["role_source"] = "groups"
        await settings_p3c.put(s, "oidc", cfg)
        await s.commit()
    await run({"groups": ["grp-a", "GRP-B"]})
    assert await _members(rt, a["id"]) == {"admin": "directory"}
    assert await _members(rt, b["id"]) == {"admin": "directory"}
    await run({"groups": ["grp-a"]})
    assert await _members(rt, b["id"]) == {}
    # overage: no change, one audit row
    await run({"groups": [], "_claim_names": {"groups": "src1"}})
    assert await _members(rt, a["id"]) == {"admin": "directory"}
    rows = await _sql(rt, "SELECT changes FROM audit_log WHERE action = 'team.member_sync'")
    assert any("overage" in str(r["changes"]) for r in rows)
    # feature OFF: no change
    feats(user_teams=False)
    await run({"groups": []})
    assert await _members(rt, a["id"]) == {"admin": "directory"}
