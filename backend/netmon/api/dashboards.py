"""[dash-D1] Dashboard builder API (api.md § [dash-D1] Endpoints): list, create, get, whole-
document save with `If-Match` / `409 dashboard_changed`, flags / owner, delete (kiosk confirm),
duplicate, revisions + restore.

Feature `dashboards` (OFF by default): every route answers `409 feature_disabled` while OFF.
A dashboard that does not exist or is not visible is `404 not_found` (no existence oracle).
Team owners need feature `teams` ([teams-T]): while it is OFF (or not built yet) a team owner
in a request answers `409 feature_disabled` (`teams`); stored team dashboards stay visible.
"""

from __future__ import annotations

import re
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, Query, Response
from sqlalchemy import text

from netmon.api.deps import DB, RT, Audit, Viewer
from netmon.api.errors import ApiError
from netmon.dashboards import access, store
from netmon.dashboards.access import Viewer as DashViewer
from netmon.dashboards.definition import DefinitionInvalid, empty_definition, validate
from netmon.schemas.dashboards import (
    DashboardCreate,
    DashboardDataRequest,
    DashboardDuplicate,
    DashboardPatch,
    DashboardPreviewRequest,
    DashboardPut,
    DashKind,
    OwnerIn,
    check_name,
)
from netmon.services import audit
from netmon.services.features import FEATURES, feature_disabled, feature_error

router = APIRouter(dependencies=[Depends(feature_disabled("dashboards"))])

_IF_MATCH = re.compile(r'^\s*(?:W/)?"?(\d{1,9})"?\s*$')
_CATEGORY = {"builtin": 0, "personal": 1, "team": 2, "shared": 3}


# ---------------------------------------------------------------- helpers
def _teams_on(rt: Any) -> bool:
    """[teams-T] feature `user_teams` (absent until task T-B2 registers it: then always OFF)."""
    return "user_teams" in FEATURES and bool(rt.features.enabled("user_teams"))


def _not_found() -> ApiError:
    return ApiError(404, "not_found", "Dashboard not found")


def _forbidden(msg: str = "You may not change this dashboard") -> ApiError:
    return ApiError(403, "forbidden", msg)


def _builtin() -> ApiError:
    return ApiError(409, "dashboard_builtin", "The Overview cannot be changed or deleted")


def _definition(
    doc: Any, limits: dict[str, int], loc: tuple[str | int, ...] = ("body", "definition")
) -> dict[str, Any]:
    try:
        return validate(doc, store.definition_context(limits), loc=loc)
    except DefinitionInvalid as exc:
        first = exc.issues[0]
        raise ApiError(422, "validation_error", first.msg, exc.details()) from None


def _if_match(value: str | None) -> int:
    if value is None:
        raise ApiError(
            428, "precondition_required", 'Send If-Match: "<revision>" (the revision you edited)'
        )
    m = _IF_MATCH.match(value)
    if m is None:
        raise ApiError(428, "precondition_required", 'If-Match must be "<revision>"')
    return int(m.group(1))


async def _visible(
    session: Any, viewer: DashViewer, dashboard_id: int, *, lock: bool = False
) -> Any:
    row = await store.get_row(session, dashboard_id, lock=lock)
    if row is None or not access.can_view(viewer, row):
        raise _not_found()
    return row


async def _dashboard_out(session: Any, viewer: DashViewer, dashboard_id: int) -> dict[str, Any]:
    row = await store.get_row(session, dashboard_id)
    assert row is not None
    rights = access.rights(viewer, row)
    out = store.item_out(row, rights)
    out["definition"] = row.definition
    out["kiosk_screens"] = await store.kiosk_screens(session, row.id) if rights["can_edit"] else []
    return out


async def _target_owner(
    rt: Any,
    session: Any,
    viewer: DashViewer,
    owner: OwnerIn,
    team_can_edit: bool,
    limits: dict[str, int],
    loc: tuple[str | int, ...] = ("body", "owner"),
) -> tuple[int | None, int | None]:
    """(owner_user_id, team_id) of a new / moved dashboard, after the team rules and limits.
    Takes the per-owner advisory lock (held until commit)."""
    if owner.kind == "personal":
        if owner.team_id is not None:
            raise _invalid((*loc, "team_id"), "only for a team owner")
        if team_can_edit:
            raise _invalid(("body", "team_can_edit"), "only for team dashboards")
        await store.lock_owner(session, "user", viewer.user_id)
        n = await store.count_owned(session, user_id=viewer.user_id, team_id=None)
        _limit(n, limits, "dashboards_max_per_user")
        return viewer.user_id, None
    if not _teams_on(rt):
        raise feature_error("user_teams")
    if owner.team_id is None:
        raise _invalid((*loc, "team_id"), "required for a team owner")
    exists = (
        await session.execute(text("SELECT 1 FROM teams WHERE id = :t"), {"t": owner.team_id})
    ).first()
    if exists is None:
        raise _invalid((*loc, "team_id"), "no such team")
    if not viewer.is_admin and owner.team_id not in viewer.team_ids:
        raise _forbidden("You are not a member of this team")
    await store.lock_owner(session, "team", owner.team_id)
    n = await store.count_owned(session, user_id=None, team_id=owner.team_id)
    _limit(n, limits, "dashboards_max_per_team")
    return None, owner.team_id


def _limit(count: int, limits: dict[str, int], key: str) -> None:
    if count >= limits[key]:
        raise ApiError(
            409,
            "dashboard_limit",
            f"At most {limits[key]} dashboards (setting {key})",
            [{"setting": key, "max": limits[key]}],
        )


def _invalid(loc: tuple[str | int, ...], msg: str) -> ApiError:
    return ApiError(
        422, "validation_error", msg, [{"loc": list(loc), "msg": msg, "code": "invalid_value"}]
    )


def _entity(row: Any, name: str | None = None) -> audit.Entity:
    return audit.entity("dashboard", row.id, name or row.name)


def _notify(rt: Any, users: set[int], dashboard_id: int, action: str) -> None:
    if users:
        rt.hub.send_to_users(
            users, "config.changed", {"entity": "dashboard", "id": dashboard_id, "action": action}
        )


# ---------------------------------------------------------------- list / create / get
@router.get("/api/dashboards")
async def list_dashboards(
    user: Viewer,
    session: DB,
    kind: Annotated[DashKind, Query()] = "all",
    team_id: Annotated[int | None, Query(ge=1)] = None,
) -> dict[str, Any]:
    viewer = await access.viewer_of(session, user)
    rows = await store.list_rows(session, access.VISIBLE_SQL, access.sql_params(viewer))
    items = []
    for row in rows:
        if row.builtin_key is not None:
            cat = "builtin"
        elif row.owner_user_id == viewer.user_id:
            cat = "personal"
        elif row.team_id is not None and (viewer.is_admin or row.team_id in viewer.team_ids):
            cat = "team"
        else:
            cat = "shared"
        if kind != "all" and cat != kind:
            continue
        if team_id is not None and row.team_id != team_id:
            continue
        item = store.item_out(row, access.rights(viewer, row))
        item["widget_count"] = row.widget_count
        item["on_kiosk"] = row.on_kiosk
        team_key = (row.team_name or "").lower() if cat == "team" else ""
        items.append(((_CATEGORY[cat], team_key, row.name.lower(), row.id), item))
    items.sort(key=lambda x: x[0])
    return {"items": [i for _, i in items]}


@router.post("/api/dashboards", status_code=201)
async def create_dashboard(
    body: DashboardCreate, user: Viewer, session: DB, rt: RT, actx: Audit
) -> dict[str, Any]:
    viewer = await access.viewer_of(session, user)
    name = check_name(body.name)
    limits = await store.load_limits(session)
    definition = (
        empty_definition() if body.definition is None else _definition(body.definition, limits)
    )
    owner_user_id, team_id = await _target_owner(
        rt, session, viewer, body.owner, body.team_can_edit, limits
    )
    did = await store.insert(
        session,
        name=name,
        owner_user_id=owner_user_id,
        team_id=team_id,
        team_can_edit=body.team_can_edit,
        definition=definition,
        source=None,
        actor_id=user.id,
    )
    row = await store.get_row(session, did)
    await audit.record(session, actx, "dashboard.create", _entity(row), {"via": [None, "new"]})
    users = await access.recipients(session, row)
    out = await _dashboard_out(session, viewer, did)
    await session.commit()
    _notify(rt, users, did, "created")
    return out


@router.get("/api/dashboards/{dashboard_id}")
async def get_dashboard(
    dashboard_id: int, user: Viewer, session: DB, response: Response
) -> dict[str, Any]:
    viewer = await access.viewer_of(session, user)
    row = await _visible(session, viewer, dashboard_id)
    response.headers["ETag"] = f'"{row.revision}"'
    return await _dashboard_out(session, viewer, dashboard_id)


# ---------------------------------------------------------------- save / restore
async def _save(
    rt: Any,
    session: Any,
    user: Any,
    dashboard_id: int,
    if_match: str | None,
    name_in: str,
    definition_in: Any,
    response: Response,
    *,
    restore_of: int | None = None,
    actx: Any = None,
) -> dict[str, Any]:
    viewer = await access.viewer_of(session, user)
    row = await _visible(session, viewer, dashboard_id, lock=True)
    if row.builtin_key is not None:
        raise _builtin()
    if not access.can_edit(viewer, row):
        raise _forbidden()
    expected = _if_match(if_match)
    limits = await store.load_limits(session)
    if restore_of is None:
        name = check_name(name_in)
        definition = _definition(definition_in, limits)
    else:
        old = await store.revision(session, dashboard_id, restore_of)
        if old is None:
            raise ApiError(404, "not_found", "Revision not found")
        name = old.name
        definition = _definition(old.definition, limits)
    if expected != row.revision:
        raise ApiError(
            409,
            "dashboard_changed",
            "The dashboard was changed by someone else",
            [
                {
                    "current_revision": row.revision,
                    "updated_by_name": row.updated_by_name,
                    "updated_at": row.updated_at.isoformat(),
                }
            ],
        )
    saved = await store.save(
        session,
        row,
        name=name,
        definition=definition,
        actor_id=user.id,
        keep=limits["dashboards_revisions_kept"],
    )
    if restore_of is not None:
        await audit.record(
            session, actx, "dashboard.restore", _entity(row, name), {"revision": [None, restore_of]}
        )
    users = await access.recipients(session, row) if saved else set()
    out = await _dashboard_out(session, viewer, dashboard_id)
    await session.commit()
    _notify(rt, users, dashboard_id, "updated")
    response.headers["ETag"] = f'"{out["revision"]}"'
    return out


@router.put("/api/dashboards/{dashboard_id}")
async def put_dashboard(
    dashboard_id: int,
    body: DashboardPut,
    user: Viewer,
    session: DB,
    rt: RT,
    response: Response,
    if_match: Annotated[str | None, Header(alias="If-Match")] = None,
) -> dict[str, Any]:
    return await _save(
        rt, session, user, dashboard_id, if_match, body.name, body.definition, response
    )


@router.post("/api/dashboards/{dashboard_id}/revisions/{number}/restore")
async def restore_revision(
    dashboard_id: int,
    number: int,
    user: Viewer,
    session: DB,
    rt: RT,
    actx: Audit,
    response: Response,
    if_match: Annotated[str | None, Header(alias="If-Match")] = None,
) -> dict[str, Any]:
    return await _save(
        rt,
        session,
        user,
        dashboard_id,
        if_match,
        "",
        None,
        response,
        restore_of=number,
        actx=actx,
    )


# ---------------------------------------------------------------- flags / owner
@router.patch("/api/dashboards/{dashboard_id}")
async def patch_dashboard(
    dashboard_id: int, body: DashboardPatch, user: Viewer, session: DB, rt: RT, actx: Audit
) -> dict[str, Any]:
    viewer = await access.viewer_of(session, user)
    row = await _visible(session, viewer, dashboard_id, lock=True)
    fields = body.model_fields_set
    if not fields:
        return await _dashboard_out(session, viewer, dashboard_id)
    if row.builtin_key is not None:
        raise _builtin()
    before_users = await access.recipients(session, row)
    entity = _entity(row)
    updates: dict[str, Any] = {}
    if "shared_all" in fields and body.shared_all is not None:
        if not access.can_share(viewer, row):
            raise _forbidden("Only administrators share dashboards with everyone")
        if body.shared_all != row.shared_all:
            updates["shared_all"] = body.shared_all
            await audit.record(
                session,
                actx,
                "dashboard.share",
                entity,
                {"shared_all": [row.shared_all, body.shared_all]},
            )
    owner_user_id, team_id = row.owner_user_id, row.team_id
    if "owner" in fields and body.owner is not None:
        if not access.can_delete(viewer, row):
            raise _forbidden()
        target = body.owner
        current = "team" if row.team_id is not None else "personal"
        same = (target.kind == current == "personal" and row.owner_user_id == viewer.user_id) or (
            target.kind == current == "team" and target.team_id == row.team_id
        )
        if not same:
            if target.kind == "personal" and row.created_by != viewer.user_id:
                raise _forbidden("Only its creator can make a team dashboard personal")
            limits = await store.load_limits(session)
            owner_user_id, team_id = await _target_owner(rt, session, viewer, target, False, limits)
            updates.update(owner_user_id=owner_user_id, team_id=team_id)
            if team_id is None and row.team_can_edit:
                updates["team_can_edit"] = False
            await audit.record(
                session,
                actx,
                "dashboard.update",
                entity,
                {"owner": [store.owner_of(row), {"kind": target.kind, "team_id": team_id}]},
            )
    if "team_can_edit" in fields and body.team_can_edit is not None:
        if team_id is None:
            raise _invalid(("body", "team_can_edit"), "only for team dashboards")
        if not access.can_set_team_edit(viewer, row):
            raise _forbidden("Only the creator or an administrator sets this")
        if body.team_can_edit != row.team_can_edit or "team_can_edit" in updates:
            updates["team_can_edit"] = body.team_can_edit
            await audit.record(
                session,
                actx,
                "dashboard.update",
                entity,
                {"team_can_edit": [row.team_can_edit, body.team_can_edit]},
            )
    if updates:
        await store.set_flags(session, dashboard_id, **updates)
    after = await store.get_row(session, dashboard_id)
    users = before_users | await access.recipients(session, after) if updates else set()
    out = await _dashboard_out(session, viewer, dashboard_id)
    await session.commit()
    _notify(rt, users, dashboard_id, "updated")
    return out


# ---------------------------------------------------------------- delete / duplicate
@router.delete("/api/dashboards/{dashboard_id}", status_code=204)
async def delete_dashboard(
    dashboard_id: int,
    user: Viewer,
    session: DB,
    rt: RT,
    actx: Audit,
    confirm_kiosk: bool = False,
) -> Response:
    viewer = await access.viewer_of(session, user)
    row = await _visible(session, viewer, dashboard_id, lock=True)
    if row.builtin_key is not None:
        raise _builtin()
    if not access.can_delete(viewer, row):
        raise _forbidden()
    screens = await store.kiosk_screens(session, dashboard_id)
    if screens and not confirm_kiosk:
        raise ApiError(
            409,
            "dashboard_on_kiosk",
            "The dashboard is shown on kiosk screens",
            [{"screen_id": s["id"], "name": s["name"]} for s in screens],
        )
    users = await access.recipients(session, row)
    await store.delete(session, dashboard_id)
    await audit.record(session, actx, "dashboard.delete", _entity(row))
    await session.commit()
    _notify(rt, users, dashboard_id, "deleted")
    return Response(status_code=204)


@router.post("/api/dashboards/{dashboard_id}/duplicate", status_code=201)
async def duplicate_dashboard(
    dashboard_id: int,
    user: Viewer,
    session: DB,
    rt: RT,
    actx: Audit,
    body: DashboardDuplicate | None = None,
) -> dict[str, Any]:
    body = body or DashboardDuplicate()
    viewer = await access.viewer_of(session, user)
    row = await _visible(session, viewer, dashboard_id)
    name = check_name(body.name) if body.name is not None else f"Copy of {row.name}"[:128]
    limits = await store.load_limits(session)
    definition = _definition(row.definition, limits)
    owner_user_id, team_id = await _target_owner(rt, session, viewer, body.owner, False, limits)
    did = await store.insert(
        session,
        name=name,
        owner_user_id=owner_user_id,
        team_id=team_id,
        team_can_edit=False,
        definition=definition,
        source={"kind": "duplicate", "dashboard_id": row.id, "revision": row.revision},
        actor_id=user.id,
    )
    new = await store.get_row(session, did)
    await audit.record(
        session, actx, "dashboard.create", _entity(new), {"via": [None, "duplicate"]}
    )
    users = await access.recipients(session, new)
    out = await _dashboard_out(session, viewer, did)
    await session.commit()
    _notify(rt, users, did, "created")
    return out


# ---------------------------------------------------------------- revisions
async def _editable(session: Any, user: Any, dashboard_id: int) -> Any:
    viewer = await access.viewer_of(session, user)
    row = await _visible(session, viewer, dashboard_id)
    if not access.can_edit(viewer, row):
        raise _forbidden("Revisions are shown to those who may edit the dashboard")
    return row


@router.get("/api/dashboards/{dashboard_id}/revisions")
async def list_revisions(dashboard_id: int, user: Viewer, session: DB) -> dict[str, Any]:
    await _editable(session, user, dashboard_id)
    rows = await store.revisions(session, dashboard_id)
    return {"items": [store.revision_out(r, with_definition=False) for r in rows]}


@router.get("/api/dashboards/{dashboard_id}/revisions/{number}")
async def get_revision(dashboard_id: int, number: int, user: Viewer, session: DB) -> dict[str, Any]:
    await _editable(session, user, dashboard_id)
    r = await store.revision(session, dashboard_id, number)
    if r is None:
        raise ApiError(404, "not_found", "Revision not found")
    return store.revision_out(r, with_definition=True)


# ---------------------------------------------------------------- batch data
@router.post("/api/dashboards/data-preview")
async def dashboard_data_preview(
    body: DashboardPreviewRequest, user: Viewer, session: DB, rt: RT
) -> dict[str, Any]:
    """The editor's live preview of an unsaved definition: validated like PUT (422), computed
    with the caller's principal, never cached (`dashboard_id` / `revision` null)."""
    from netmon.dashboards.data import engine
    from netmon.dashboards.data.principal import Principal

    limits = await store.load_limits(session)
    definition = _definition(body.definition, limits)
    ids = {w["id"] for w in definition["widgets"]}
    for key in body.pages:
        if key not in ids:
            raise _invalid(("body", "pages", key), "not a widget of this definition")
    principal = Principal.for_user(user)
    await session.rollback()  # the engine uses its own sessions; release this connection
    return await engine.compute(
        rt,
        dashboard_id=None,
        revision=None,
        definition=definition,
        principal=principal,
        limits=limits,
        variables=body.variables,
        widget_ids=body.widgets,
        pages={k: v.model_dump() for k, v in body.pages.items()},
        use_cache=False,
    )


@router.post("/api/dashboards/{dashboard_id}/data")
async def dashboard_data(
    dashboard_id: int, body: DashboardDataRequest, user: Viewer, session: DB, rt: RT
) -> dict[str, Any]:
    """api.md § [dash-D1] Batch data: every widget computed with the caller's principal."""
    from netmon.dashboards.data import engine
    from netmon.dashboards.data.principal import Principal

    viewer = await access.viewer_of(session, user)
    row = await _visible(session, viewer, dashboard_id)
    ids = {w["id"] for w in row.definition["widgets"]}
    for key in body.pages:
        if key not in ids:
            raise _invalid(("body", "pages", key), "not a widget of this dashboard")
    limits = await store.load_limits(session)
    principal = Principal.for_user(user)
    await session.rollback()  # the engine uses its own sessions; release this connection
    return await engine.compute(
        rt,
        dashboard_id=row.id,
        revision=row.revision,
        definition=row.definition,
        principal=principal,
        limits=limits,
        variables=body.variables,
        widget_ids=body.widgets,
        pages={k: v.model_dump() for k, v in body.pages.items()},
        definition_changed=body.revision is not None and body.revision != row.revision,
    )
