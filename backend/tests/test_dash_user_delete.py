"""[dash-D1] D1-B8: the dashboards choice of `DELETE /api/users/{id}` (api.md § [dash-D1] User
and team deletion): a user without dashboards is deleted as today; with personal dashboards the
request needs `dashboards=delete|transfer` (409 user_has_dashboards with the count); transfer
to a user or to a team (feature user_teams), audit `dashboard.transfer` per dashboard."""

from __future__ import annotations

import json
from typing import Any

import httpx

from netmon.runtime import Runtime
from tests.conftest import requires_db
from tests.test_dash_api import (  # noqa: F401 - fixture
    _sql,
    _team,
    _user,
    mounted,
    on,  # noqa: F401 - the `on` fixture
)

pytestmark = requires_db


async def _two_boards(app: Any, admin: httpx.AsyncClient, name: str) -> tuple[int, list[int]]:
    c = await _user(app, admin, name)
    try:
        ids = []
        for n in ("A", "B"):
            r = await c.post("/api/dashboards", json={"name": f"{name} {n}"})
            assert r.status_code == 201, r.text
            ids.append(r.json()["id"])
        return c.user_id, ids  # type: ignore[attr-defined]
    finally:
        await c.aclose()


async def _owners(rt: Runtime, ids: list[int]) -> list[tuple[Any, Any, Any]]:
    rows = await _sql(
        rt,
        "SELECT owner_user_id, team_id, created_by FROM dashboards WHERE id = ANY($1) ORDER BY id",
        ids,
    )
    return [(r["owner_user_id"], r["team_id"], r["created_by"]) for r in rows]


async def test_user_without_dashboards_unchanged(
    rt: Runtime,
    app: Any,
    on: httpx.AsyncClient,  # noqa: F811
) -> None:
    c = await _user(app, on, "plain")
    await c.aclose()
    r = await on.delete(f"/api/users/{c.user_id}")  # type: ignore[attr-defined]
    assert r.status_code == 204


async def test_choice_required_then_delete(
    rt: Runtime,
    app: Any,
    on: httpx.AsyncClient,  # noqa: F811
) -> None:
    uid, ids = await _two_boards(app, on, "dana")
    r = await on.delete(f"/api/users/{uid}")
    assert r.status_code == 409
    err = r.json()["error"]
    assert err["code"] == "user_has_dashboards" and err["details"] == [{"count": 2}]
    # also while the feature is OFF (the dashboards exist)
    await rt.features.apply({"dashboards": False})
    assert (await on.delete(f"/api/users/{uid}")).status_code == 409
    r = await on.delete(f"/api/users/{uid}", params={"dashboards": "delete"})
    assert r.status_code == 204
    assert await _owners(rt, ids) == []


async def test_transfer_to_user_and_team(
    rt: Runtime,
    app: Any,
    on: httpx.AsyncClient,  # noqa: F811
) -> None:
    admin = on
    await rt.features.apply({"audit": True})
    me = int((await admin.get("/api/auth/me")).json()["user"]["id"])
    uid, ids = await _two_boards(app, admin, "eli")
    base = f"/api/users/{uid}"
    for params in (
        {"dashboards": "transfer"},
        {"dashboards": "transfer", "to_user_id": me, "to_team_id": 1},
        {"dashboards": "transfer", "to_user_id": uid},
        {"dashboards": "transfer", "to_user_id": 999999},
        {"dashboards": "keep"},
    ):
        r = await admin.delete(base, params=params)
        assert r.status_code == 422, params
    r = await admin.delete(base, params={"dashboards": "transfer", "to_user_id": me})
    assert r.status_code == 204, r.text
    assert await _owners(rt, ids) == [(me, None, None), (me, None, None)]  # creator gone: NULL
    rows = await _sql(
        rt,
        "SELECT entity_id, changes::text AS c FROM audit_log WHERE action = 'dashboard.transfer' "
        "ORDER BY entity_id",
    )
    assert sorted(int(r["entity_id"]) for r in rows) == ids  # one row per dashboard
    change = json.loads(rows[0]["c"])["owner"]
    assert change[0]["kind"] == "user" and change[1] == {"kind": "user", "id": me, "name": "admin"}
    # to a team: needs user_teams
    uid2, ids2 = await _two_boards(app, admin, "fay")
    tid = await _team(rt, "Ops")
    r = await admin.delete(
        f"/api/users/{uid2}", params={"dashboards": "transfer", "to_team_id": tid}
    )
    assert r.status_code == 409 and r.json()["error"]["code"] == "feature_disabled"
    await rt.features.apply({"user_teams": True})
    r = await admin.delete(
        f"/api/users/{uid2}", params={"dashboards": "transfer", "to_team_id": 999999}
    )
    assert r.status_code == 422
    r = await admin.delete(
        f"/api/users/{uid2}", params={"dashboards": "transfer", "to_team_id": tid}
    )
    assert r.status_code == 204, r.text
    assert await _owners(rt, ids2) == [(None, tid, None), (None, tid, None)]
