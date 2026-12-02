"""[teams-T] T-B2: the Teams API (api.md § [teams-T]) row by row, permissions, feature OFF,
`team_directory_managed`, delete with / without dashboards, audit, `config.changed` `team`."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

import asyncpg
import httpx
import pytest

from netmon.runtime import Runtime
from tests.conftest import _plain, requires_db

pytestmark = requires_db


async def _sql(rt: Runtime, sql: str, *args: Any) -> Any:
    conn = await asyncpg.connect(_plain(rt.settings.database_url))
    try:
        return await conn.fetch(sql, *args)
    finally:
        await conn.close()


async def _toggle(admin: httpx.AsyncClient, on: bool, name: str = "user_teams") -> None:
    r = await admin.put("/api/settings", json={f"feature_{name}_enabled": on})
    assert r.status_code == 200, r.text


@pytest.fixture
async def on(rt: Runtime, admin: httpx.AsyncClient) -> AsyncIterator[httpx.AsyncClient]:
    await _sql(rt, "DELETE FROM teams")
    await _toggle(admin, True)
    await _toggle(admin, True, "audit")
    yield admin


async def _user(app: Any, admin: httpx.AsyncClient, name: str, role: str = "viewer") -> int:
    r = await admin.post(
        "/api/users", json={"username": name, "password": "pw-" + name + "-secret", "role": role}
    )
    assert r.status_code == 201, r.text
    return int(r.json()["id"])


async def _login(app: Any, name: str) -> httpx.AsyncClient:
    c = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver")
    r = await c.post("/api/auth/login", json={"username": name, "password": f"pw-{name}-secret"})
    assert r.status_code == 200, r.text
    return c


async def _create(admin: httpx.AsyncClient, **kw: Any) -> dict[str, Any]:
    body = {"name": "Server team", "source": "local", **kw}
    r = await admin.post("/api/teams", json=body)
    assert r.status_code == 201, r.text
    return r.json()


async def _audit(rt: Runtime, action: str) -> list[Any]:
    return await _sql(rt, "SELECT * FROM audit_log WHERE action = $1 ORDER BY id", action)


# ------------------------------------------------------------------ feature OFF
async def test_off_everything_409_and_mine_empty(rt: Runtime, admin: httpx.AsyncClient) -> None:
    for method, path, body in (
        ("GET", "/api/teams", None),
        ("POST", "/api/teams", {"name": "x", "source": "local"}),
        ("GET", "/api/teams/1", None),
        ("PATCH", "/api/teams/1", {"name": "y"}),
        ("DELETE", "/api/teams/1", None),
        ("GET", "/api/teams/1/members", None),
        ("PUT", "/api/teams/1/members", {"user_ids": []}),
    ):
        r = await admin.request(method, path, json=body)
        assert r.status_code == 409, (method, path, r.text)
        assert r.json()["error"]["details"] == [{"feature": "user_teams"}]
    # stored memberships stay, but /mine is empty while OFF
    uid = int((await admin.get("/api/auth/me")).json()["user"]["id"])
    tid = (await _sql(rt, "INSERT INTO teams (name, source) VALUES ('T', 'local') RETURNING id"))[
        0
    ][0]
    await _sql(rt, "INSERT INTO team_members VALUES ($1, $2, 'manual')", tid, uid)
    r = await admin.get("/api/teams/mine")
    assert r.status_code == 200 and r.json() == {"items": []}
    await _sql(rt, "DELETE FROM teams")


async def test_legacy_teams_key_does_not_turn_it_on(rt: Runtime, admin: httpx.AsyncClient) -> None:
    await _sql(
        rt,
        "INSERT INTO settings (key, value) VALUES ('feature_teams_enabled', 'true'::jsonb) "
        "ON CONFLICT (key) DO UPDATE SET value = 'true'::jsonb",
    )
    try:
        await rt.features.load()
        assert not rt.features.enabled("user_teams")
        assert (await admin.get("/api/teams")).status_code == 409
        pub = (await admin.get("/api/settings/public")).json()["features"]
        assert pub["user_teams"] is False and "teams" not in pub
    finally:
        await _sql(rt, "DELETE FROM settings WHERE key = 'feature_teams_enabled'")


# ------------------------------------------------------------------ CRUD
async def test_create_get_list(rt: Runtime, app: Any, on: httpx.AsyncClient) -> None:
    admin = on
    t = await _create(admin, description="Servers")
    assert t == {
        "id": t["id"],
        "name": "Server team",
        "description": "Servers",
        "source": "local",
        "directory_ref": None,
        "directory_sid": None,
        "directory_missing": False,
        "last_directory_check_at": None,
        "member_count": 0,
        "dashboard_count": 0,
        "created_at": t["created_at"],
        "updated_at": t["updated_at"],
    }
    ldap = await _create(
        admin, name="  ldap ops ", source="ldap", directory_ref="CN=Ops,OU=G,DC=example,DC=net"
    )
    assert ldap["name"] == "ldap ops" and ldap["directory_ref"].startswith("CN=Ops")
    oidc = await _create(admin, name="Apps", source="oidc", directory_ref="app-role")
    assert (await admin.get(f"/api/teams/{t['id']}")).json() == t
    items = (await admin.get("/api/teams")).json()["items"]
    assert [i["name"] for i in items] == ["Apps", "ldap ops", "Server team"]  # lower(name)
    assert [i["name"] for i in (await admin.get("/api/teams?q=OP")).json()["items"]] == ["ldap ops"]
    assert [i["id"] for i in (await admin.get("/api/teams?source=oidc")).json()["items"]] == [
        oidc["id"]
    ]
    assert (await admin.get("/api/teams?q=%25")).json()["items"] == []  # % is literal
    assert (await admin.get("/api/teams?source=nis")).status_code == 422
    assert (await admin.get("/api/teams/999999")).status_code == 404
    rows = await _audit(rt, "team.create")
    assert len(rows) == 3 and rows[0]["entity_type"] == "team"


@pytest.mark.parametrize(
    ("body", "loc"),
    [
        ({"name": "x", "source": "local", "directory_ref": "CN=x"}, "directory_ref"),
        ({"name": "x", "source": "ldap"}, "directory_ref"),
        ({"name": "x", "source": "ldap", "directory_ref": "  "}, "directory_ref"),
        ({"name": "x", "source": "oidc", "directory_ref": None}, "directory_ref"),
        ({"name": "x", "source": "ldap", "directory_ref": "C" * 1025}, "directory_ref"),
        ({"name": "", "source": "local"}, "name"),
        ({"name": "n" * 129, "source": "local"}, "name"),
        ({"name": "x", "source": "nis"}, "source"),
        ({"name": "x", "source": "local", "description": "d" * 1001}, "description"),
        ({"name": "x", "source": "local", "outside_visibility": "hidden"}, "outside_visibility"),
    ],
)
async def test_create_validation(on: httpx.AsyncClient, body: dict, loc: str) -> None:
    r = await on.post("/api/teams", json=body)
    assert r.status_code == 422, r.text
    assert any(loc in [str(x) for x in d.get("loc", [])] for d in r.json()["error"]["details"])


async def test_name_conflict_case_insensitive(on: httpx.AsyncClient) -> None:
    a = await _create(on, name="Ops")
    b = await _create(on, name="Other")
    for name in ("ops", " OPS "):
        r = await on.post("/api/teams", json={"name": name, "source": "local"})
        assert r.status_code == 409 and r.json()["error"]["details"] == [{"field": "name"}]
    r = await on.patch(f"/api/teams/{b['id']}", json={"name": "OPS"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "conflict"
    r = await on.patch(f"/api/teams/{a['id']}", json={"name": "OPS"})  # itself: allowed
    assert r.status_code == 200 and r.json()["name"] == "OPS"


async def test_patch(rt: Runtime, on: httpx.AsyncClient) -> None:
    t = await _create(on, source="ldap", directory_ref="CN=A,DC=x")
    await _sql(
        rt,
        "UPDATE teams SET directory_missing = true, directory_sid = 'S-1-5-21-1' WHERE id = $1",
        t["id"],
    )
    # the unchanged reference re-binds (clears directory_missing)
    r = await on.patch(f"/api/teams/{t['id']}", json={"directory_ref": "CN=A,DC=x"})
    assert r.status_code == 200 and r.json()["directory_missing"] is False
    assert r.json()["directory_sid"] == "S-1-5-21-1"
    r = await on.patch(f"/api/teams/{t['id']}", json={"directory_ref": "CN=B,DC=x"})
    assert r.json()["directory_ref"] == "CN=B,DC=x" and r.json()["directory_sid"] is None
    r = await on.patch(f"/api/teams/{t['id']}", json={"source": "ldap", "description": "d"})
    assert r.status_code == 200 and r.json()["description"] == "d"
    r = await on.patch(f"/api/teams/{t['id']}", json={"source": "local"})
    assert r.status_code == 422
    assert (
        await on.patch(f"/api/teams/{t['id']}", json={"directory_ref": None})
    ).status_code == 422
    assert (await on.patch(f"/api/teams/{t['id']}", json={"name": None})).status_code == 422
    local = await _create(on, name="L")
    r = await on.patch(f"/api/teams/{local['id']}", json={"directory_ref": "CN=x"})
    assert r.status_code == 422
    assert (await on.patch("/api/teams/999999", json={"name": "z"})).status_code == 404
    rows = await _audit(rt, "team.update")
    assert len(rows) == 3  # the re-save, the reference change, the description


# ------------------------------------------------------------------ members
async def test_members(rt: Runtime, app: Any, on: httpx.AsyncClient) -> None:
    a = await _user(app, on, "anna")
    b = await _user(app, on, "bob")
    c = await _user(app, on, "carl")
    t = await _create(on)
    r = await on.put(f"/api/teams/{t['id']}/members", json={"user_ids": [b, a]})
    assert r.status_code == 200, r.text
    items = r.json()["items"]
    assert [m["username"] for m in items] == ["anna", "bob"]
    assert items[0] == {
        "user_id": a,
        "username": "anna",
        "display_name": None,
        "source": "local",
        "is_active": True,
        "origin": "manual",
        "synced_at": None,
    }
    r = await on.put(f"/api/teams/{t['id']}/members", json={"user_ids": [a, c]})
    assert [m["user_id"] for m in r.json()["items"]] == [a, c]
    assert (await on.get(f"/api/teams/{t['id']}/members")).json()["items"] == r.json()["items"]
    add = await _audit(rt, "team.member_add")
    rem = await _audit(rt, "team.member_remove")
    assert len(add) == 2 and len(rem) == 1
    # deactivated users are kept but not counted
    await _sql(rt, "UPDATE users SET is_active = false WHERE id = $1", c)
    assert (await on.get(f"/api/teams/{t['id']}")).json()["member_count"] == 1
    m = (await on.get(f"/api/teams/{t['id']}/members")).json()["items"]
    assert [x["is_active"] for x in m] == [True, False]
    # unknown ids -> 422 with the index, nothing applied
    r = await on.put(f"/api/teams/{t['id']}/members", json={"user_ids": [a, 999999]})
    assert r.status_code == 422
    assert r.json()["error"]["details"][0]["loc"] == ["body", "user_ids", 1]
    for bad in ([True], ["1"], 5):
        r = await on.put(f"/api/teams/{t['id']}/members", json={"user_ids": bad})
        assert r.status_code == 422
    assert len((await on.get(f"/api/teams/{t['id']}/members")).json()["items"]) == 2


async def test_directory_team_members_are_managed(rt: Runtime, on: httpx.AsyncClient) -> None:
    for source, ref in (("ldap", "CN=G,DC=x"), ("oidc", "grp")):
        t = await _create(on, name=source, source=source, directory_ref=ref)
        r = await on.put(f"/api/teams/{t['id']}/members", json={"user_ids": []})
        assert r.status_code == 409 and r.json()["error"]["code"] == "team_directory_managed"


async def test_mine(rt: Runtime, app: Any, on: httpx.AsyncClient) -> None:
    a = await _user(app, on, "anna")
    t1 = await _create(on, name="zeta")
    t2 = await _create(on, name="Alpha")
    await _create(on, name="other")
    for t in (t1, t2):
        await on.put(f"/api/teams/{t['id']}/members", json={"user_ids": [a]})
    d = await _create(on, name="dir", source="ldap", directory_ref="CN=D")
    await _sql(rt, "INSERT INTO team_members VALUES ($1, $2, 'directory', now())", d["id"], a)
    viewer = await _login(app, "anna")
    try:
        r = await viewer.get("/api/teams/mine")
        assert r.status_code == 200
        assert r.json()["items"] == [
            {"id": t2["id"], "name": "Alpha"},
            {"id": d["id"], "name": "dir"},
            {"id": t1["id"], "name": "zeta"},
        ]
        assert (await on.get("/api/teams/mine")).json()["items"] == []
    finally:
        await viewer.aclose()


async def test_viewer_forbidden(app: Any, on: httpx.AsyncClient) -> None:
    await _user(app, on, "vic")
    t = await _create(on)
    v = await _login(app, "vic")
    try:
        for method, path, body in (
            ("GET", "/api/teams", None),
            ("POST", "/api/teams", {"name": "x", "source": "local"}),
            ("GET", f"/api/teams/{t['id']}", None),
            ("PATCH", f"/api/teams/{t['id']}", {"name": "y"}),
            ("DELETE", f"/api/teams/{t['id']}", None),
            ("GET", f"/api/teams/{t['id']}/members", None),
            ("PUT", f"/api/teams/{t['id']}/members", {"user_ids": []}),
        ):
            r = await v.request(method, path, json=body)
            assert r.status_code == 403, (method, path, r.text)
    finally:
        await v.aclose()


# ------------------------------------------------------------------ delete
async def _dash(rt: Runtime, team_id: int, creator: int | None, name: str = "D") -> int:
    rows = await _sql(
        rt,
        "INSERT INTO dashboards (name, team_id, definition, created_by, team_can_edit) "
        "VALUES ($1, $2, '{}'::jsonb, $3, true) RETURNING id",
        name,
        team_id,
        creator,
    )
    return int(rows[0][0])


async def test_delete_without_dashboards(rt: Runtime, on: httpx.AsyncClient) -> None:
    t = await _create(on)
    q: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    rt.hub.listeners.append(q)
    try:
        r = await on.delete(f"/api/teams/{t['id']}")
        assert r.status_code == 204
    finally:
        rt.hub.listeners.remove(q)
    assert (await on.get(f"/api/teams/{t['id']}")).status_code == 404
    msgs = [q.get_nowait() for _ in range(q.qsize())]
    team_msgs = [m for m in msgs if m["type"] == "config.changed"]
    assert team_msgs[-1]["data"] == {"entity": "team", "id": t["id"], "action": "deleted"}
    assert team_msgs[-1]["admin_only"] is True
    assert len(await _audit(rt, "team.delete")) == 1
    assert (await on.delete(f"/api/teams/{t['id']}")).status_code == 404


async def test_delete_with_dashboards(rt: Runtime, app: Any, on: httpx.AsyncClient) -> None:
    admin_id = int((await on.get("/api/auth/me")).json()["user"]["id"])
    a = await _user(app, on, "anna")
    gone = await _user(app, on, "gone")
    t = await _create(on)
    d1 = await _dash(rt, t["id"], a, "by anna")
    d2 = await _dash(rt, t["id"], gone, "by gone")
    d3 = await _dash(rt, t["id"], None, "no creator")
    await _sql(rt, "UPDATE users SET is_active = false WHERE id = $1", gone)
    assert (await on.get(f"/api/teams/{t['id']}")).json()["dashboard_count"] == 3
    r = await on.delete(f"/api/teams/{t['id']}")
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "team_has_dashboards"
    assert r.json()["error"]["details"] == [{"count": 3}]
    assert (await on.delete(f"/api/teams/{t['id']}?dashboards=keep")).status_code == 422
    r = await on.delete(f"/api/teams/{t['id']}?dashboards=personal")
    assert r.status_code == 204
    rows = await _sql(
        rt, "SELECT id, owner_user_id, team_id, team_can_edit FROM dashboards ORDER BY id"
    )
    owners = {r["id"]: r["owner_user_id"] for r in rows if r["id"] in (d1, d2, d3)}
    assert owners == {d1: a, d2: admin_id, d3: admin_id}
    assert all(r["team_id"] is None and r["team_can_edit"] is False for r in rows)
    assert len(await _audit(rt, "dashboard.transfer")) == 3
    # delete choice
    t2 = await _create(on, name="T2")
    d4 = await _dash(rt, t2["id"], a)
    r = await on.delete(f"/api/teams/{t2['id']}?dashboards=delete")
    assert r.status_code == 204
    assert await _sql(rt, "SELECT id FROM dashboards WHERE id = $1", d4) == []
    assert len(await _audit(rt, "dashboard.delete")) == 1


async def test_settings_key(admin: httpx.AsyncClient) -> None:
    s = (await admin.get("/api/settings")).json()
    assert s["teams_ldap_max_groups_per_login"] == 50
    assert s["feature_user_teams_enabled"] is False
    for good in (1, 1000):
        r = await admin.put("/api/settings", json={"teams_ldap_max_groups_per_login": good})
        assert r.status_code == 200 and r.json()["teams_ldap_max_groups_per_login"] == good
    for bad in (0, 1001, True):
        r = await admin.put("/api/settings", json={"teams_ldap_max_groups_per_login": bad})
        assert r.status_code == 422
    await _toggle(admin, True)
    assert (await admin.get("/api/settings/public")).json()["features"]["user_teams"] is True
    await _toggle(admin, False)
