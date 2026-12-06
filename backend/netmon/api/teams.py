"""[teams-T] Teams API (api.md § [teams-T]).

Feature `user_teams` (OFF by default): every route except `GET /api/teams/mine` answers
`409 feature_disabled` while OFF; `/mine` then answers `{"items": []}`. Admin only, except
`/mine` (any signed-in user). Audit `team.*`; `config.changed` entity `team` to admins only.

[teams-T] T-B3: an `ldap` team's group is resolved at save (objectSid read; a DN that does not
resolve saves with `directory_missing: true`; without a usable directory configuration nothing is
known and the team saves unresolved). `POST /api/teams/{id}/directory-test` runs the login's
nested test with the bind account (`services/team_sync.py`).
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy import text

from netmon.api.deps import DB, RT, Admin, Audit, Viewer
from netmon.api.errors import ApiError, validation_error
from netmon.models.teams import Team
from netmon.schemas.teams import DirectoryTestIn, TeamCreate, TeamMembersPut, TeamPatch, TeamSource
from netmon.services import audit, team_sync
from netmon.services import teams as svc
from netmon.services.features import feature_disabled

router = APIRouter()
_on = [Depends(feature_disabled(svc.FEATURE))]


def _entity(t: Team) -> audit.Entity:
    return audit.entity("team", t.id, t.name)


def _changed(rt: Any, team_id: int, action: str) -> None:
    rt.hub.broadcast(
        "config.changed", {"entity": "team", "id": team_id, "action": action}, admin_only=True
    )


def _directory_ref(source: str, ref: str | None, loc: list[str | int]) -> str | None:
    if source == "local":
        if ref is not None:
            raise validation_error(loc, "must be null for a local team")
        return None
    ref = (ref or "").strip()
    if not ref:
        raise validation_error(loc, f"required for a {source} team")
    if any(ord(c) < 32 or ord(c) == 127 for c in ref):
        raise validation_error(loc, "control characters are not allowed")
    return ref


async def _get(session: DB, team_id: int, *, lock: bool = False) -> Team:
    t = await session.get(Team, team_id, with_for_update=lock)
    if t is None:
        raise ApiError(404, "not_found", "Team not found")
    return t


async def _out(session: DB, t: Team) -> dict[str, Any]:
    return (await svc.teams_out(session, [t]))[0]


def _conflict() -> ApiError:
    return ApiError(409, "conflict", "A team with this name exists", [{"field": "name"}])


# ---------------------------------------------------------------- mine (any user, any state)
@router.get("/api/teams/mine")
async def my_teams(user: Viewer, rt: RT, session: DB) -> dict:
    if not rt.features.enabled(svc.FEATURE):
        return {"items": []}
    return {"items": await svc.my_teams(session, user.id)}


# ---------------------------------------------------------------- CRUD
@router.get("/api/teams", dependencies=_on)
async def list_teams(
    _: Admin,
    session: DB,
    q: Annotated[str | None, Query(max_length=128)] = None,
    source: TeamSource | None = None,
) -> dict:
    teams = await svc.list_teams(session, q, source)
    return {"items": await svc.teams_out(session, teams)}


async def _resolve(request: Request, rt: RT, session: DB, t: Team) -> None:
    """[teams-T] T-B3: read the group's objectSid when an LDAP team is saved."""
    if t.source != "ldap" or not t.directory_ref:
        return
    res = await team_sync.resolve_on_save(request.app.state.directory, rt, session, t.directory_ref)
    if not res["available"]:
        return
    t.directory_missing = not res["found"]
    t.directory_sid = res["sid"] if res["found"] else t.directory_sid
    t.last_directory_check_at = rt.clock.now()


@router.post("/api/teams", status_code=201, dependencies=_on)
async def create_team(
    body: TeamCreate, _: Admin, request: Request, rt: RT, session: DB, ctx: Audit
) -> dict:
    ref = _directory_ref(body.source, body.directory_ref, ["body", "directory_ref"])
    await session.execute(text("LOCK TABLE teams IN SHARE ROW EXCLUSIVE MODE"))
    if await svc.name_taken(session, body.name):
        raise _conflict()
    t = Team(name=body.name, description=body.description, source=body.source, directory_ref=ref)
    await _resolve(request, rt, session, t)
    session.add(t)
    await session.flush()
    await audit.record(session, ctx, "team.create", _entity(t), audit.created(svc.audit_values(t)))
    out = await _out(session, t)
    await session.commit()
    _changed(rt, t.id, "created")
    return out


@router.get("/api/teams/{team_id}", dependencies=_on)
async def get_team(team_id: int, _: Admin, session: DB) -> dict:
    return await _out(session, await _get(session, team_id))


@router.patch("/api/teams/{team_id}", dependencies=_on)
async def patch_team(
    team_id: int, body: TeamPatch, _: Admin, request: Request, rt: RT, session: DB, ctx: Audit
) -> dict:
    t = await _get(session, team_id, lock=True)
    before = svc.audit_values(t)
    fields = body.model_fields_set
    if "source" in fields and body.source != t.source:
        raise validation_error(["body", "source"], "the source of a team cannot be changed")
    if "name" in fields:
        if body.name is None:
            raise validation_error(["body", "name"], "must be 1-128 characters")
        await session.execute(text("LOCK TABLE teams IN SHARE ROW EXCLUSIVE MODE"))
        if await svc.name_taken(session, body.name, exclude_id=t.id):
            raise _conflict()
        t.name = body.name
    if "description" in fields:
        t.description = body.description or ""
    if "directory_ref" in fields:
        ref = _directory_ref(t.source, body.directory_ref, ["body", "directory_ref"])
        if t.source != "local":
            # a changed reference re-binds; saving the unchanged one also re-binds (the
            # "re-save" of a suspended team). The SID is re-read by T-B3's resolver.
            if ref != t.directory_ref:
                t.directory_sid = None
            t.directory_ref = ref
            t.directory_missing = False
            await _resolve(request, rt, session, t)
    changes = audit.diff(before, svc.audit_values(t))
    if "directory_ref" in fields and not changes:
        changes = {"directory_ref": [t.directory_ref, t.directory_ref]}  # the re-save
    if changes:
        await audit.record(session, ctx, "team.update", _entity(t), changes)
    await session.flush()
    await session.refresh(t)
    out = await _out(session, t)
    await session.commit()
    if changes:
        _changed(rt, t.id, "updated")
    return out


@router.delete("/api/teams/{team_id}", status_code=204, dependencies=_on)
async def delete_team(
    team_id: int,
    admin: Admin,
    rt: RT,
    session: DB,
    ctx: Audit,
    dashboards: Annotated[str | None, Query(pattern="^(delete|personal)$")] = None,
) -> Response:
    t = await _get(session, team_id, lock=True)
    owned = await svc.team_dashboards(session, t.id)
    if owned and dashboards is None:
        raise ApiError(
            409,
            "team_has_dashboards",
            "The team owns dashboards: choose delete or personal",
            [{"count": len(owned)}],
        )
    # [dash-D1] audience of each dashboard before the change (admins + the team's members)
    audience = {
        r[0]
        for r in await session.execute(
            text(
                "SELECT id FROM users WHERE is_active AND (role = 'admin' OR id IN "
                "(SELECT user_id FROM team_members WHERE team_id = :t))"
            ),
            {"t": t.id},
        )
    }
    notify: list[tuple[set[int], int, str]] = []
    for d in owned:
        dent = audit.entity("dashboard", d.id, d.name)
        if dashboards == "delete":
            await session.execute(text("DELETE FROM dashboards WHERE id = :i"), {"i": d.id})
            await audit.record(session, ctx, "dashboard.delete", dent, {"via": [None, "team"]})
            notify.append((audience, d.id, "deleted"))
        else:
            owner = d.created_by if d.created_by is not None and d.creator_active else admin.id
            await session.execute(
                text(
                    "UPDATE dashboards SET owner_user_id = :o, team_id = NULL, "
                    "team_can_edit = false, updated_at = now() WHERE id = :i"
                ),
                {"o": owner, "i": d.id},
            )
            await audit.record(
                session,
                ctx,
                "dashboard.transfer",
                dent,
                {
                    "owner": [
                        {"kind": "team", "team_id": t.id},
                        {"kind": "personal", "user_id": owner},
                    ]
                },
            )
            notify.append((audience | {owner}, d.id, "updated"))
    await audit.record(session, ctx, "team.delete", _entity(t), audit.deleted(svc.audit_values(t)))
    await session.delete(t)
    await session.commit()
    for users, did, action in notify:
        if users:
            rt.hub.send_to_users(
                users, "config.changed", {"entity": "dashboard", "id": did, "action": action}
            )
    _changed(rt, team_id, "deleted")
    return Response(status_code=204)


# ---------------------------------------------------------------- members
@router.get("/api/teams/{team_id}/members", dependencies=_on)
async def list_members(team_id: int, _: Admin, session: DB) -> dict:
    t = await _get(session, team_id)
    return {"items": await svc.members(session, t.id)}


@router.put("/api/teams/{team_id}/members", dependencies=_on)
async def put_members(
    team_id: int, body: TeamMembersPut, _: Admin, rt: RT, session: DB, ctx: Audit
) -> dict:
    t = await _get(session, team_id, lock=True)
    if t.source in svc.DIRECTORY_SOURCES:
        raise ApiError(
            409,
            "team_directory_managed",
            "The members of a directory team come from the directory",
        )
    bad = await svc.unknown_users(session, body.user_ids)
    if bad:
        raise ApiError(
            422,
            "validation_error",
            "Unknown user",
            [{"loc": ["body", "user_ids", i], "msg": "user does not exist"} for i in bad],
        )
    old = await svc.manual_ids(session, t.id)
    added, removed = await svc.set_manual_members(session, t.id, body.user_ids)
    new = await svc.manual_ids(session, t.id)
    if added:
        await audit.record(session, ctx, "team.member_add", _entity(t), {"user_ids": [old, new]})
    if removed:
        await audit.record(session, ctx, "team.member_remove", _entity(t), {"user_ids": [old, new]})
    out = {"items": await svc.members(session, t.id)}
    await session.commit()
    if added or removed:
        _changed(rt, t.id, "updated")
    return out


# ---------------------------------------------------------------- directory test (T-B3)
@router.post("/api/teams/{team_id}/directory-test", dependencies=_on)
async def directory_test(
    team_id: int, body: DirectoryTestIn, _: Admin, request: Request, rt: RT, session: DB
) -> dict:
    t = await _get(session, team_id, lock=True)
    if t.source != "ldap" or not t.directory_ref:
        raise ApiError(
            422,
            "directory_test_unsupported",
            "Only directory (LDAP) teams can be tested; OIDC claims exist only in a sign-in",
        )
    res = await team_sync.directory_test(
        request.app.state.directory,
        rt,
        session,
        team_sync.LdapTeam(t.id, t.directory_ref, t.directory_sid),
        body.username,
    )
    if res is None or not res.get("available", False):
        raise ApiError(
            503, "directory_unavailable", "The directory (Active Directory) is not available"
        )
    # nothing stored except the check time and the suspended flag
    t.last_directory_check_at = rt.clock.now()
    if not res["group_found"]:
        t.directory_missing = True
    await session.commit()
    return {k: res[k] for k in ("member", "user_found", "group_found", "detail")}
