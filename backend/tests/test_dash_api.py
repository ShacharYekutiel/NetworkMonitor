"""[dash-D1] D1-B3: the dashboards CRUD API (api.md § [dash-D1] Endpoints, Permissions, Errors,
Audit, WebSocket `config.changed`).

The permission table row by row (viewer, admin, team member, non-member, team_can_edit), 404 for
invisible dashboards, `If-Match` / 428 / 409 `dashboard_changed`, revisions and pruning at the
setting, limits (409 with the setting name), audit rows, `config.changed` recipients, feature
OFF -> 409 everywhere, and the SQL and Python forms of the rights compared on every combination.

Teams: until task T-B2 registers the `teams` feature, a team owner in a request answers
`409 feature_disabled` (`teams`); the team paths are tested with the feature forced ON, and team
dashboards / memberships are written with SQL (no teams API yet).
"""

from __future__ import annotations

import asyncio
import itertools
import json
from collections.abc import AsyncIterator, Iterator
from typing import Any

import asyncpg
import httpx
import pytest
from sqlalchemy import text

from netmon.api import dashboards as dash_api
from netmon.dashboards import access, builtin
from netmon.dashboards.store import sync_overview
from netmon.runtime import Runtime
from netmon.services import settings as settings_svc
from tests.conftest import _plain, requires_db

pytestmark = requires_db

EMPTY = {"schema": 1, "variables": [], "widgets": [], "mobile": {"order": None, "heights": {}}}
TEXT_W = {"id": "t1", "type": "text", "x": 0, "y": 0, "w": 6, "h": 2, "options": {"markdown": "hi"}}


# ------------------------------------------------------------------ fixtures
def _included(app: Any) -> bool:
    """The dashboards router is part of the app (FastAPI >= 0.16x nests an included router as
    one lazily expanded route whose `original_router` is the router; older ones copy routes)."""
    for r in app.router.routes:
        if getattr(r, "original_router", None) is dash_api.router:
            return True
        if getattr(r, "path", None) == "/api/dashboards":
            return True
    return False


@pytest.fixture
def mounted(app: Any) -> Iterator[None]:
    """Serve the dashboards router from the session app for one test (before the SPA catch-all)
    unless `create_app` already includes it (task D1-B9 wires it; shared file). Removed again
    afterwards, so other test files see the app as `create_app` built it."""
    if _included(app):
        yield
        return
    before = len(app.router.routes)
    app.include_router(dash_api.router)
    new = app.router.routes[before:]
    del app.router.routes[before:]
    spa = next(
        i for i, r in enumerate(app.router.routes) if getattr(r, "path", "") == "/{path:path}"
    )
    app.router.routes[spa:spa] = new
    try:
        yield
    finally:
        for r in new:
            app.router.routes.remove(r)


@pytest.fixture
async def on(
    rt: Runtime, app: Any, admin: httpx.AsyncClient, mounted: None
) -> AsyncIterator[httpx.AsyncClient]:
    async with rt.sessionmaker() as s:
        await s.execute(text("DELETE FROM teams"))
        await sync_overview(s)  # `clean` truncates users CASCADE, which empties dashboards
        await s.commit()
    await rt.features.apply({"dashboards": True})
    yield admin


async def _user(
    app: Any, admin: httpx.AsyncClient, name: str, role: str = "viewer"
) -> httpx.AsyncClient:
    r = await admin.post(
        "/api/users", json={"username": name, "password": "pw-" + name + "-secret", "role": role}
    )
    assert r.status_code == 201, r.text
    c = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver")
    r = await c.post(
        "/api/auth/login", json={"username": name, "password": "pw-" + name + "-secret"}
    )
    assert r.status_code == 200, r.text
    c.user_id = (await c.get("/api/auth/me")).json()["user"]["id"]  # type: ignore[attr-defined]
    return c


async def _uid(c: httpx.AsyncClient) -> int:
    return int((await c.get("/api/auth/me")).json()["user"]["id"])


async def _sql(rt: Runtime, sql: str, *args: Any) -> Any:
    conn = await asyncpg.connect(_plain(rt.settings.database_url))
    try:
        return await conn.fetch(sql, *args)
    finally:
        await conn.close()


async def _team(rt: Runtime, name: str, *members: int) -> int:
    rows = await _sql(
        rt, "INSERT INTO teams (name, source) VALUES ($1, 'local') RETURNING id", name
    )
    tid = rows[0]["id"]
    for uid in members:
        await _sql(
            rt,
            "INSERT INTO team_members (team_id, user_id, origin) VALUES ($1, $2, 'manual')",
            tid,
            uid,
        )
    return int(tid)


async def _team_dash(
    rt: Runtime, team_id: int, creator: int | None, *, can_edit: bool = False, shared: bool = False
) -> int:
    rows = await _sql(
        rt,
        "INSERT INTO dashboards (name, team_id, definition, created_by, team_can_edit, shared_all) "
        "VALUES ('Team board', $1, $2::jsonb, $3, $4, $5) RETURNING id",
        team_id,
        json.dumps(EMPTY),
        creator,
        can_edit,
        shared,
    )
    return int(rows[0]["id"])


async def _create(c: httpx.AsyncClient, name: str = "Core", **kw: Any) -> dict[str, Any]:
    r = await c.post("/api/dashboards", json={"name": name, **kw})
    assert r.status_code == 201, r.text
    return r.json()


async def _put(
    c: httpx.AsyncClient, d: dict[str, Any], rev: Any = None, **body: Any
) -> httpx.Response:
    payload = {"name": d["name"], "definition": d["definition"], **body}
    headers = {} if rev is False else {"If-Match": f'"{d["revision"] if rev is None else rev}"'}
    return await c.put(f"/api/dashboards/{d['id']}", json=payload, headers=headers)


def _overview_id(items: list[dict[str, Any]]) -> int:
    return next(i["id"] for i in items if i["owner"]["kind"] == "builtin")


# ------------------------------------------------------------------ feature OFF
async def test_feature_off_everywhere(
    rt: Runtime, app: Any, admin: httpx.AsyncClient, mounted: None
) -> None:
    calls = [
        ("GET", "/api/dashboards"),
        ("POST", "/api/dashboards"),
        ("GET", "/api/dashboards/1"),
        ("PUT", "/api/dashboards/1"),
        ("PATCH", "/api/dashboards/1"),
        ("DELETE", "/api/dashboards/1"),
        ("POST", "/api/dashboards/1/duplicate"),
        ("GET", "/api/dashboards/1/revisions"),
        ("GET", "/api/dashboards/1/revisions/1"),
        ("POST", "/api/dashboards/1/revisions/1/restore"),
    ]
    for method, path in calls:
        r = await admin.request(
            method, path, json={} if method in ("POST", "PUT", "PATCH") else None
        )
        assert r.status_code == 409, (method, path, r.text)
        assert r.json()["error"]["code"] == "feature_disabled"
        assert r.json()["error"]["details"] == [{"feature": "dashboards"}]
    # the toggle is part of the settings, OFF by default; the limits are listed at their defaults
    s = (await admin.get("/api/settings")).json()
    assert s["feature_dashboards_enabled"] is False
    for key, (default, _, _) in settings_svc.DASHBOARD_LIMITS.items():
        assert s[key] == default, key


# ------------------------------------------------------------------ personal dashboards
async def test_create_get_list_and_privacy(rt: Runtime, app: Any, on: httpx.AsyncClient) -> None:
    admin = on
    v = await _user(app, admin, "vera")
    try:
        d = await _create(v, "  Core  ")
        assert d["name"] == "Core" and d["revision"] == 1 and d["definition"] == EMPTY
        assert d["owner"] == {"kind": "personal", "user_id": v.user_id}  # type: ignore[attr-defined]
        assert d["rights"] == {
            "can_edit": True,
            "can_delete": True,
            "can_share": False,
            "can_set_team_edit": False,
        }
        assert d["source"] is None and d["kiosk_screens"] == []
        assert d["created_by_name"] == "vera" and d["updated_by_name"] == "vera"
        assert d["shared_all"] is False and d["team_can_edit"] is False
        r = await v.get(f"/api/dashboards/{d['id']}")
        assert r.status_code == 200 and r.headers["etag"] == '"1"'
        # a definition given at creation is normalised
        d2 = await _create(v, "alpha", definition={"schema": 1, "widgets": [TEXT_W]})
        assert d2["definition"]["widgets"][0]["title"] is None
        items = (await v.get("/api/dashboards")).json()["items"]
        assert [(i["name"], i["owner"]["kind"]) for i in items] == [
            ("Overview", "builtin"),
            ("alpha", "personal"),
            ("Core", "personal"),
        ]
        assert items[1]["widget_count"] == 1 and items[1]["on_kiosk"] is False
        assert "definition" not in items[1] and "kiosk_screens" not in items[1]
        # admins never see other users' personal dashboards: 404, absent from lists
        assert (await admin.get(f"/api/dashboards/{d['id']}")).status_code == 404
        assert [i["name"] for i in (await admin.get("/api/dashboards")).json()["items"]] == [
            "Overview"
        ]
        assert (await admin.get("/api/dashboards/999999")).status_code == 404
        # kind filter
        kinds = {
            k: [
                i["name"]
                for i in (await v.get("/api/dashboards", params={"kind": k})).json()["items"]
            ]
            for k in ("builtin", "personal", "team", "shared")
        }
        assert kinds == {
            "builtin": ["Overview"],
            "personal": ["alpha", "Core"],
            "team": [],
            "shared": [],
        }
    finally:
        await v.aclose()


async def test_shared_with_everyone(rt: Runtime, app: Any, on: httpx.AsyncClient) -> None:
    admin = on
    v = await _user(app, admin, "vera")
    w = await _user(app, admin, "walt")
    try:
        mine = await _create(admin, "Admin board")
        assert mine["rights"]["can_share"] is True
        # viewers cannot share (403), not even their own
        vd = await _create(v, "Vera board")
        r = await v.patch(f"/api/dashboards/{vd['id']}", json={"shared_all": True})
        assert r.status_code == 403
        r = await admin.patch(f"/api/dashboards/{mine['id']}", json={"shared_all": True})
        assert r.status_code == 200 and r.json()["shared_all"] is True
        assert r.json()["revision"] == 1  # flags do not change the revision
        # readable and duplicable by every user, never editable
        got = (await w.get(f"/api/dashboards/{mine['id']}")).json()
        assert got["rights"] == {
            "can_edit": False,
            "can_delete": False,
            "can_share": False,
            "can_set_team_edit": False,
        }
        assert (await _put(w, got)).status_code == 403
        assert (await w.delete(f"/api/dashboards/{mine['id']}")).status_code == 403
        assert (await w.get(f"/api/dashboards/{mine['id']}/revisions")).status_code == 403
        items = (await w.get("/api/dashboards", params={"kind": "shared"})).json()["items"]
        assert [i["name"] for i in items] == ["Admin board"]
        dup = await w.post(f"/api/dashboards/{mine['id']}/duplicate", json={})
        assert dup.status_code == 201 and dup.json()["owner"]["kind"] == "personal"
        # unsharing hides it again
        await admin.patch(f"/api/dashboards/{mine['id']}", json={"shared_all": False})
        assert (await w.get(f"/api/dashboards/{mine['id']}")).status_code == 404
    finally:
        await v.aclose()
        await w.aclose()


async def test_names_and_definitions_are_validated(
    rt: Runtime, app: Any, on: httpx.AsyncClient
) -> None:
    admin = on
    for bad in ("", "   ", "x" * 129, "a\x07b"):
        r = await admin.post("/api/dashboards", json={"name": bad})
        assert r.status_code == 422, bad
        assert r.json()["error"]["details"][0]["loc"] == ["body", "name"]
    r = await admin.post(
        "/api/dashboards",
        json={"name": "x", "definition": {"schema": 1, "widgets": [{**TEXT_W, "w": 13}]}},
    )
    assert r.status_code == 422
    err = r.json()["error"]
    assert err["code"] == "validation_error"
    assert err["details"] == [
        {
            "loc": ["body", "definition", "widgets", 0, "w"],
            "msg": "must be between 1 and 12",
            "code": "widget_out_of_grid",
        }
    ]
    # the widget limit is the setting
    async with rt.sessionmaker() as s:
        await settings_svc.put(s, "dashboards_max_widgets", 1)
        await s.commit()
    r = await admin.post(
        "/api/dashboards",
        json={
            "name": "x",
            "definition": {"schema": 1, "widgets": [TEXT_W, {**TEXT_W, "id": "t2", "x": 6}]},
        },
    )
    assert r.status_code == 422
    assert r.json()["error"]["details"][0]["code"] == "too_many_widgets"
    assert "dashboards_max_widgets" in r.json()["error"]["details"][0]["msg"]
    r = await admin.post("/api/dashboards", json={"name": "x", "team_can_edit": True})
    assert r.status_code == 422  # team_can_edit is for team dashboards
    r = await admin.post(
        "/api/dashboards", json={"name": "x", "owner": {"kind": "personal", "team_id": 3}}
    )
    assert r.status_code == 422


async def test_personal_limit(rt: Runtime, app: Any, on: httpx.AsyncClient) -> None:
    admin = on
    async with rt.sessionmaker() as s:
        await settings_svc.put(s, "dashboards_max_per_user", 2)
        await s.commit()
    a = await _create(admin, "a")
    await _create(admin, "b")
    r = await admin.post("/api/dashboards", json={"name": "c"})
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "dashboard_limit"
    assert r.json()["error"]["details"] == [{"setting": "dashboards_max_per_user", "max": 2}]
    r = await admin.post(f"/api/dashboards/{a['id']}/duplicate", json={})
    assert r.status_code == 409 and r.json()["error"]["code"] == "dashboard_limit"
    # lowering a limit never deletes anything: existing dashboards keep working and saving
    async with rt.sessionmaker() as s:
        await settings_svc.put(s, "dashboards_max_per_user", 1)
        await s.commit()
    assert (
        len((await admin.get("/api/dashboards", params={"kind": "personal"})).json()["items"]) == 2
    )
    assert (await _put(admin, a, name="a2")).status_code == 200
    # parallel creations cannot overrun the limit (per-owner lock)
    async with rt.sessionmaker() as s:
        await settings_svc.put(s, "dashboards_max_per_user", 5)
        await s.commit()
    rs = await asyncio.gather(
        *(admin.post("/api/dashboards", json={"name": f"p{i}"}) for i in range(6))
    )
    assert sorted(r.status_code for r in rs) == [201, 201, 201, 409, 409, 409]


# ------------------------------------------------------------------ save, If-Match, revisions
async def test_put_if_match_and_conflict(rt: Runtime, app: Any, on: httpx.AsyncClient) -> None:
    admin = on
    d = await _create(admin)
    r = await _put(admin, d, rev=False)
    assert r.status_code == 428 and r.json()["error"]["code"] == "precondition_required"
    r = await admin.put(
        f"/api/dashboards/{d['id']}",
        json={"name": "x", "definition": EMPTY},
        headers={"If-Match": "abc"},
    )
    assert r.status_code == 428
    r = await _put(admin, d, definition={"schema": 1, "widgets": [TEXT_W]})
    assert r.status_code == 200, r.text
    assert r.json()["revision"] == 2 and r.headers["etag"] == '"2"'
    # a second editor still on revision 1 is refused, with who / when
    r = await _put(admin, d, name="Mine")
    assert r.status_code == 409
    err = r.json()["error"]
    assert err["code"] == "dashboard_changed"
    assert err["details"][0]["current_revision"] == 2
    assert err["details"][0]["updated_by_name"] == "admin"
    assert err["details"][0]["updated_at"]
    # W/ and unquoted forms are read too
    cur = (await admin.get(f"/api/dashboards/{d['id']}")).json()
    r = await admin.put(
        f"/api/dashboards/{d['id']}",
        json={"name": "Renamed", "definition": cur["definition"]},
        headers={"If-Match": 'W/"2"'},
    )
    assert r.status_code == 200 and r.json()["revision"] == 3 and r.json()["name"] == "Renamed"
    # nothing changed -> same revision, no revision row
    cur = r.json()
    r = await _put(admin, cur)
    assert r.status_code == 200 and r.json()["revision"] == 3
    revs = (await admin.get(f"/api/dashboards/{d['id']}/revisions")).json()["items"]
    assert [x["revision"] for x in revs] == [3, 2, 1]
    assert revs[0] == {
        "revision": 3,
        "name": "Renamed",
        "saved_by_name": "admin",
        "saved_at": revs[0]["saved_at"],
        "widget_count": 1,
    }
    one = (await admin.get(f"/api/dashboards/{d['id']}/revisions/1")).json()
    assert one["definition"] == EMPTY and one["name"] == "Core"
    # the PUT body is a whole document: both keys required
    r = await admin.put(
        f"/api/dashboards/{d['id']}", json={"name": "x"}, headers={"If-Match": '"3"'}
    )
    assert r.status_code == 422
    # concurrent saves on the same revision: exactly one wins
    cur = (await admin.get(f"/api/dashboards/{d['id']}")).json()
    rs = await asyncio.gather(*(_put(admin, cur, name=f"n{i}") for i in range(4)))
    assert sorted(r.status_code for r in rs) == [200, 409, 409, 409]


async def test_revisions_pruned_and_restore(rt: Runtime, app: Any, on: httpx.AsyncClient) -> None:
    admin = on
    async with rt.sessionmaker() as s:
        await settings_svc.put(s, "dashboards_revisions_kept", 3)
        await s.commit()
    d = await _create(admin, "r1")
    for i in range(2, 7):
        r = await _put(admin, d, name=f"r{i}")
        assert r.status_code == 200
        d = r.json()
    assert d["revision"] == 6
    revs = [
        x["revision"]
        for x in (await admin.get(f"/api/dashboards/{d['id']}/revisions")).json()["items"]
    ]
    assert revs == [6, 5, 4]  # the newest row equals the dashboard
    assert (await admin.get(f"/api/dashboards/{d['id']}/revisions/2")).status_code == 404
    # restore: If-Match as PUT, a new revision with that name and definition
    r = await admin.post(f"/api/dashboards/{d['id']}/revisions/4/restore")
    assert r.status_code == 428
    r = await admin.post(
        f"/api/dashboards/{d['id']}/revisions/4/restore", headers={"If-Match": '"5"'}
    )
    assert r.status_code == 409 and r.json()["error"]["code"] == "dashboard_changed"
    r = await admin.post(
        f"/api/dashboards/{d['id']}/revisions/4/restore", headers={"If-Match": '"6"'}
    )
    assert r.status_code == 200, r.text
    assert r.json()["revision"] == 7 and r.json()["name"] == "r4"
    r = await admin.post(
        f"/api/dashboards/{d['id']}/revisions/1/restore", headers={"If-Match": '"7"'}
    )
    assert r.status_code == 404


async def test_overview_is_read_only(rt: Runtime, app: Any, on: httpx.AsyncClient) -> None:
    admin = on
    v = await _user(app, admin, "vera")
    try:
        items = (await v.get("/api/dashboards")).json()["items"]
        oid = _overview_id(items)
        ov = (await v.get(f"/api/dashboards/{oid}")).json()
        assert ov["definition"] == builtin.OVERVIEW
        assert ov["owner"] == {"kind": "builtin", "key": "overview"}
        assert ov["rights"] == {
            "can_edit": False,
            "can_delete": False,
            "can_share": False,
            "can_set_team_edit": False,
        }
        for c in (admin, v):
            assert (await _put(c, ov)).json()["error"]["code"] == "dashboard_builtin"
            r = await c.delete(f"/api/dashboards/{oid}")
            assert r.status_code == 409 and r.json()["error"]["code"] == "dashboard_builtin"
            r = await c.post(
                f"/api/dashboards/{oid}/revisions/1/restore", headers={"If-Match": '"1"'}
            )
            assert r.json()["error"]["code"] == "dashboard_builtin"
            r = await c.patch(f"/api/dashboards/{oid}", json={"shared_all": True})
            assert r.status_code == 409 and r.json()["error"]["code"] == "dashboard_builtin"
            assert (await c.get(f"/api/dashboards/{oid}/revisions")).status_code == 403
        # "Duplicate to edit"
        r = await v.post(f"/api/dashboards/{oid}/duplicate", json={"name": "My home"})
        assert r.status_code == 201
        dup = r.json()
        assert dup["definition"] == builtin.OVERVIEW and dup["revision"] == 1
        assert dup["source"] == {
            "kind": "duplicate",
            "dashboard_id": oid,
            "revision": ov["revision"],
        }
        assert dup["rights"]["can_edit"] is True
        r = await v.post(f"/api/dashboards/{oid}/duplicate")
        assert r.status_code == 201 and r.json()["name"] == "Copy of Overview"
    finally:
        await v.aclose()


# ------------------------------------------------------------------ teams
async def test_team_paths_wait_for_the_teams_feature(
    rt: Runtime, app: Any, on: httpx.AsyncClient
) -> None:
    admin = on
    tid = await _team(rt, "Ops", await _uid(admin))
    r = await admin.post(
        "/api/dashboards", json={"name": "x", "owner": {"kind": "team", "team_id": tid}}
    )
    assert r.status_code == 409
    assert r.json()["error"] == {
        "code": "feature_disabled",
        "message": "The feature user_teams is turned off",
        "details": [{"feature": "user_teams"}],
    }
    d = await _create(admin)
    r = await admin.patch(
        f"/api/dashboards/{d['id']}", json={"owner": {"kind": "team", "team_id": tid}}
    )
    assert r.status_code == 409 and r.json()["error"]["details"] == [{"feature": "user_teams"}]
    r = await admin.post(
        f"/api/dashboards/{d['id']}/duplicate", json={"owner": {"kind": "team", "team_id": tid}}
    )
    assert r.status_code == 409
    # stored team dashboards stay visible to their (frozen) members
    tdid = await _team_dash(rt, tid, await _uid(admin))
    assert (await admin.get(f"/api/dashboards/{tdid}")).status_code == 200


@pytest.fixture
def teams_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dash_api, "_teams_on", lambda rt: True)


async def test_permission_table(
    rt: Runtime, app: Any, on: httpx.AsyncClient, teams_on: None
) -> None:
    """api.md § [dash-D1] Permissions, row by row."""
    admin = on
    creator = await _user(app, admin, "carl")
    member = await _user(app, admin, "mona")
    outsider = await _user(app, admin, "otto")
    try:
        cid, mid = creator.user_id, member.user_id  # type: ignore[attr-defined]
        tid = await _team(rt, "Servers", cid, mid)
        other_tid = await _team(rt, "Network")
        # create a team dashboard: members of the team (and admins for any team)
        r = await creator.post(
            "/api/dashboards", json={"name": "Srv", "owner": {"kind": "team", "team_id": tid}}
        )
        assert r.status_code == 201, r.text
        d = r.json()
        assert d["owner"] == {"kind": "team", "team_id": tid, "team_name": "Servers"}
        r = await outsider.post(
            "/api/dashboards", json={"name": "x", "owner": {"kind": "team", "team_id": tid}}
        )
        assert r.status_code == 403
        r = await admin.post(
            "/api/dashboards", json={"name": "Net", "owner": {"kind": "team", "team_id": other_tid}}
        )
        assert r.status_code == 201
        r = await admin.post(
            "/api/dashboards", json={"name": "x", "owner": {"kind": "team", "team_id": 999999}}
        )
        assert r.status_code == 422
        r = await admin.post("/api/dashboards", json={"name": "x", "owner": {"kind": "team"}})
        assert r.status_code == 422

        async def rights(c: httpx.AsyncClient) -> Any:
            r = await c.get(f"/api/dashboards/{d['id']}")
            return r.json()["rights"] if r.status_code == 200 else r.status_code

        # view: team members, admins (every team); not outsiders (404)
        assert await rights(outsider) == 404
        assert await rights(creator) == {
            "can_edit": True,
            "can_delete": True,
            "can_share": False,
            "can_set_team_edit": True,
        }
        assert await rights(member) == {
            "can_edit": False,
            "can_delete": False,
            "can_share": False,
            "can_set_team_edit": False,
        }
        assert await rights(admin) == {
            "can_edit": True,
            "can_delete": True,
            "can_share": True,
            "can_set_team_edit": True,
        }
        listed = (await admin.get("/api/dashboards", params={"kind": "team"})).json()["items"]
        assert [i["name"] for i in listed] == ["Net", "Srv"]  # by team name
        assert [
            i["name"]
            for i in (await admin.get("/api/dashboards", params={"team_id": tid})).json()["items"]
        ] == ["Srv"]
        # edit: creator and admins; other members only with team_can_edit
        cur = (await member.get(f"/api/dashboards/{d['id']}")).json()
        assert (await _put(member, cur, name="m")).status_code == 403
        r = await member.patch(f"/api/dashboards/{d['id']}", json={"team_can_edit": True})
        assert r.status_code == 403
        r = await creator.patch(f"/api/dashboards/{d['id']}", json={"team_can_edit": True})
        assert r.status_code == 200 and r.json()["team_can_edit"] is True
        assert (await rights(member))["can_edit"] is True
        assert (await _put(member, cur, name="by member")).status_code == 200
        # delete: creator or admin, never a plain member even with team_can_edit
        assert (await member.delete(f"/api/dashboards/{d['id']}")).status_code == 403
        assert (await outsider.delete(f"/api/dashboards/{d['id']}")).status_code == 404
        # a user removed from the team loses it at once
        await _sql(rt, "DELETE FROM team_members WHERE user_id = $1", mid)
        assert await rights(member) == 404
        # team_can_edit on a personal dashboard -> 422
        mine = await _create(creator, "own")
        r = await creator.patch(f"/api/dashboards/{mine['id']}", json={"team_can_edit": True})
        assert r.status_code == 422
        assert (await creator.delete(f"/api/dashboards/{d['id']}")).status_code == 204
    finally:
        for c in (creator, member, outsider):
            await c.aclose()


async def test_owner_moves_and_team_limit(
    rt: Runtime, app: Any, on: httpx.AsyncClient, teams_on: None
) -> None:
    admin = on
    v = await _user(app, admin, "vera")
    try:
        vid = v.user_id  # type: ignore[attr-defined]
        tid = await _team(rt, "Ops", vid)
        other = await _team(rt, "Other")
        d = await _create(v, "Mine")
        r = await v.patch(
            f"/api/dashboards/{d['id']}", json={"owner": {"kind": "team", "team_id": other}}
        )
        assert r.status_code == 403  # not a member of the target team
        r = await v.patch(
            f"/api/dashboards/{d['id']}", json={"owner": {"kind": "team", "team_id": tid}}
        )
        assert r.status_code == 200
        assert r.json()["owner"] == {"kind": "team", "team_id": tid, "team_name": "Ops"}
        r = await v.patch(f"/api/dashboards/{d['id']}", json={"team_can_edit": True})
        assert r.json()["team_can_edit"] is True
        # back to personal: the creator only; team_can_edit is cleared
        r = await admin.patch(f"/api/dashboards/{d['id']}", json={"owner": {"kind": "personal"}})
        assert r.status_code == 403
        r = await v.patch(f"/api/dashboards/{d['id']}", json={"owner": {"kind": "personal"}})
        assert r.status_code == 200
        assert r.json()["owner"] == {"kind": "personal", "user_id": vid}
        assert r.json()["team_can_edit"] is False
        # team limit
        async with rt.sessionmaker() as s:
            await settings_svc.put(s, "dashboards_max_per_team", 1)
            await s.commit()
        await _team_dash(rt, tid, vid)
        r = await v.post(
            "/api/dashboards", json={"name": "t", "owner": {"kind": "team", "team_id": tid}}
        )
        assert r.status_code == 409
        assert r.json()["error"]["details"] == [{"setting": "dashboards_max_per_team", "max": 1}]
        r = await v.patch(
            f"/api/dashboards/{d['id']}", json={"owner": {"kind": "team", "team_id": tid}}
        )
        assert r.status_code == 409
    finally:
        await v.aclose()


# ------------------------------------------------------------------ delete with kiosk screens
async def test_delete_on_kiosk_needs_confirm(rt: Runtime, app: Any, on: httpx.AsyncClient) -> None:
    admin = on
    d = await _create(admin, "Wall")
    rows = await _sql(
        rt,
        "INSERT INTO kiosk_screens (name, enabled, token_hash, token_prefix, allowed_sources, "
        "widgets, language) VALUES ('NOC left', true, repeat('c', 64), 'abcd', '{10.0.0.0/8}', "
        "'{summary}', 'en') RETURNING id",
    )
    sid = rows[0]["id"]
    await _sql(
        rt,
        "INSERT INTO kiosk_screen_dashboards (screen_id, position, dashboard_id) "
        "VALUES ($1, 0, $2)",
        sid,
        d["id"],
    )
    got = (await admin.get(f"/api/dashboards/{d['id']}")).json()
    assert got["kiosk_screens"] == [
        {"id": sid, "name": "NOC left", "display": "fit", "viewport": None}  # 2026-12-03
    ]
    item = next(
        i for i in (await admin.get("/api/dashboards")).json()["items"] if i["id"] == d["id"]
    )
    assert item["on_kiosk"] is True
    r = await admin.delete(f"/api/dashboards/{d['id']}")
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "dashboard_on_kiosk"
    assert r.json()["error"]["details"] == [{"screen_id": sid, "name": "NOC left"}]
    r = await admin.delete(f"/api/dashboards/{d['id']}", params={"confirm_kiosk": "true"})
    assert r.status_code == 204
    assert (await admin.get(f"/api/dashboards/{d['id']}")).status_code == 404
    assert (await _sql(rt, "SELECT count(*) AS n FROM kiosk_screen_dashboards"))[0]["n"] == 0
    await _sql(rt, "DELETE FROM kiosk_screens WHERE id = $1", sid)


# ------------------------------------------------------------------ audit, config.changed
async def test_audit_rows(rt: Runtime, app: Any, on: httpx.AsyncClient, teams_on: None) -> None:
    admin = on
    await rt.features.apply({"audit": True})
    d = await _create(admin, "Audited")
    d = (await _put(admin, d, name="Audited 2")).json()  # ordinary saves are not audited
    await admin.patch(f"/api/dashboards/{d['id']}", json={"shared_all": True})
    await admin.post(f"/api/dashboards/{d['id']}/revisions/1/restore", headers={"If-Match": '"2"'})
    dup = (await admin.post(f"/api/dashboards/{d['id']}/duplicate", json={})).json()
    tid = await _team(rt, "Ops")
    await admin.patch(
        f"/api/dashboards/{dup['id']}", json={"owner": {"kind": "team", "team_id": tid}}
    )
    await admin.patch(f"/api/dashboards/{dup['id']}", json={"team_can_edit": True})
    await admin.delete(f"/api/dashboards/{dup['id']}")
    rows = await _sql(
        rt,
        "SELECT action, entity_type, entity_id, entity_name, changes FROM audit_log "
        "WHERE entity_type = 'dashboard' ORDER BY id",
    )
    got = [(r["action"], r["entity_id"], json.loads(r["changes"])) for r in rows]
    assert got == [
        ("dashboard.create", d["id"], {"via": [None, "new"]}),
        ("dashboard.share", d["id"], {"shared_all": [False, True]}),
        ("dashboard.restore", d["id"], {"revision": [None, 1]}),
        ("dashboard.create", dup["id"], {"via": [None, "duplicate"]}),
        (
            "dashboard.update",
            dup["id"],
            {
                "owner": [
                    {"kind": "personal", "user_id": await _uid(admin)},
                    {"kind": "team", "team_id": tid},
                ]
            },
        ),
        ("dashboard.update", dup["id"], {"team_can_edit": [False, True]}),
        ("dashboard.delete", dup["id"], {}),
    ]
    assert all(r["entity_name"] for r in rows)


async def test_config_changed_recipients(rt: Runtime, app: Any, on: httpx.AsyncClient) -> None:
    admin = on
    v = await _user(app, admin, "vera")
    w = await _user(app, admin, "walt")
    q: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    rt.hub.listeners.append(q)
    try:
        aid, vid, wid = await _uid(admin), v.user_id, w.user_id  # type: ignore[attr-defined]

        def drain() -> list[tuple[str, list[int]]]:
            out = []
            while not q.empty():
                m = q.get_nowait()
                if m["type"] == "config.changed" and m["data"].get("entity") == "dashboard":
                    out.append((m["data"]["action"], m["user_ids"]))
            return out

        drain()
        d = await _create(v, "V")
        assert drain() == [("created", [vid])]
        d = (await _put(v, d, name="V2")).json()
        assert drain() == [("updated", [vid])]
        await _put(v, d)  # unchanged: nothing sent
        assert drain() == []
        mine = await _create(admin, "A")
        drain()
        await admin.patch(f"/api/dashboards/{mine['id']}", json={"shared_all": True})
        assert drain() == [("updated", sorted([aid, vid, wid]))]
        await admin.patch(f"/api/dashboards/{mine['id']}", json={"shared_all": False})
        assert drain() == [("updated", sorted([aid, vid, wid]))]  # before and after the change
        await v.delete(f"/api/dashboards/{d['id']}")
        assert drain() == [("deleted", [vid])]
    finally:
        rt.hub.listeners.remove(q)
        await v.aclose()
        await w.aclose()


# ------------------------------------------------------------------ SQL == Python
async def test_sql_and_python_rights_agree(rt: Runtime, app: Any, on: httpx.AsyncClient) -> None:
    admin = on
    users = {"admin": await _uid(admin)}
    clients = []
    for name in ("user1", "user2"):
        c = await _user(app, admin, name)
        clients.append(c)
        users[name[0] + name[-1]] = c.user_id  # type: ignore[attr-defined]
    try:
        t1 = await _team(rt, "T1", users["u1"])
        t2 = await _team(rt, "T2", users["u2"])
        # every owner kind x shared x team_can_edit x creator
        for owner, shared, can_edit, creator in itertools.product(
            ("u1", "u2", "t1", "t2"), (False, True), (False, True), (None, "u1", "u2", "admin")
        ):
            if owner.startswith("u") and can_edit:
                continue
            if owner.startswith("u"):
                await _sql(
                    rt,
                    "INSERT INTO dashboards (name, owner_user_id, definition, created_by, "
                    "shared_all) VALUES ('p', $1, '{}', $2, $3)",
                    users[owner],
                    users.get(creator or ""),
                    shared,
                )
            else:
                team = t1 if owner == "t1" else t2
                await _sql(
                    rt,
                    "INSERT INTO dashboards (name, team_id, definition, created_by, shared_all, "
                    "team_can_edit) VALUES ('t', $1, '{}', $2, $3, $4)",
                    team,
                    users.get(creator or ""),
                    shared,
                    can_edit,
                )
        async with rt.sessionmaker() as s:
            for who in ("admin", "u1", "u2"):
                for is_admin in {True, False} if who == "admin" else {False}:
                    teams = frozenset(
                        r[0]
                        for r in await s.execute(
                            text("SELECT team_id FROM team_members WHERE user_id = :u"),
                            {"u": users[who]},
                        )
                    )
                    viewer = access.Viewer(users[who], is_admin, teams)
                    rows = (
                        await s.execute(
                            text(
                                "SELECT d.*, "
                                f"COALESCE({access.VISIBLE_SQL}, false) AS v_sql, "
                                f"COALESCE({access.EDIT_SQL}, false) AS e_sql, "
                                f"COALESCE({access.DELETE_SQL}, false) AS d_sql "
                                "FROM dashboards d"
                            ),
                            access.sql_params(viewer),
                        )
                    ).all()
                    assert len(rows) > 40
                    for row in rows:
                        assert row.v_sql == access.can_view(viewer, row), (who, row)
                        assert row.e_sql == access.can_edit(viewer, row), (who, row)
                        assert row.d_sql == access.can_delete(viewer, row), (who, row)
    finally:
        for c in clients:
            await c.aclose()
