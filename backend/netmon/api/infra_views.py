"""[infra-F0] F0-06 the two view endpoints (api.md § [infra-F0] Endpoints: `GET
/api/bindings/{id}/views/{view}`, `GET /api/views`; type `ViewPage`).

Own router (not `api/bindings.py`, F0-07a's). "infra ON" (at least one area toggle) and the
template's `requires.feature`, else `409 feature_disabled`. A signed-in user sees every device,
so the endpoints evaluate over every binding asked for; the dashboard widgets evaluate with the
viewer's principal instead (`infra/views/widgets.py`: kiosk scope and address blanking).

`GET /api/views` aggregates over every binding of the template whose device is in the group
subtree (`group_id` omitted: every binding of the template). The view definition is the one of
the newest bound template version holding the view (bindings follow their own snapshot, never
the registry); with no binding at all, the registry's template (an empty page)."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query
from sqlalchemy import text

from netmon.api.deps import DB, RT, Viewer
from netmon.api.errors import ApiError, validation_error
from netmon.infra.bindings import service as svc
from netmon.infra.views import engine
from netmon.models.infra import TemplateBinding

router = APIRouter()

SETTING = "infra_view_max_rows"


def _view_not_found() -> ApiError:
    return ApiError(404, "not_found", "View not found")


def _request(
    cursor: str | None, limit: int, sort: str | None, direction: str | None, q: str
) -> engine.PageRequest:
    return engine.PageRequest(cursor=cursor, limit=limit, sort=sort or None, dir=direction, q=q)


async def _evaluate(
    rt: Any,
    session: Any,
    view: dict[str, Any],
    binding_ids: list[int],
    req: engine.PageRequest,
) -> dict[str, Any]:
    max_rows = await svc.setting(session, SETTING)
    # S2-15: a signed-in user sees every device (as above), so `backed_by` candidates are all
    # groups' bindings; the dashboard widgets pass the viewer's scope instead
    reader = engine.Reader.of(None, rt.features.enabled)
    try:
        page = await engine.evaluate(
            session,
            view=view,
            binding_ids=binding_ids,
            req=req,
            max_rows=max_rows,
            reader=reader,
        )
    except engine.ViewRequestError as exc:
        raise validation_error(["query", exc.field], exc.message) from None
    return page.as_dict()


Limit = Annotated[int, Query(ge=engine.LIMIT_MIN, le=engine.LIMIT_MAX)]
Cursor = Annotated[str | None, Query(max_length=4096)]
Sort = Annotated[str | None, Query(max_length=80)]
Dir = Annotated[Literal["asc", "desc"] | None, Query(alias="dir")]
Q = Annotated[str, Query(max_length=engine.Q_MAX)]


@router.get("/api/bindings/{binding_id}/views/{view_id}")
async def binding_view(
    binding_id: int,
    view_id: str,
    _: Viewer,
    rt: RT,
    session: DB,
    cursor: Cursor = None,
    limit: Limit = engine.LIMIT_DEFAULT,
    sort: Sort = None,
    direction: Dir = None,
    q: Q = "",
    scope: Annotated[Literal["binding", "service"], Query()] = "binding",
) -> dict[str, Any]:
    svc.require_infra(rt)
    b = await session.get(TemplateBinding, binding_id)
    if b is None:
        raise svc.not_found()
    svc.require_feature(rt, svc.feature_of(b.resolved))
    view = engine.view_of(b.resolved, view_id)
    if view is None:
        raise _view_not_found()
    # scope "service" (a service device and its `member_of` members) needs the relations of
    # S1; until then a service device has no members and both scopes are the binding itself
    page = await _evaluate(rt, session, view, [b.id], _request(cursor, limit, sort, direction, q))
    return {
        "binding_id": b.id,
        "template": b.template_id,
        "view": view["id"],
        "title": view["title"],
        **page,
    }


@router.get("/api/views")
async def aggregated_view(
    _: Viewer,
    rt: RT,
    session: DB,
    template: Annotated[str, Query(min_length=1, max_length=32)],
    view: Annotated[str, Query(min_length=1, max_length=64)],
    group_id: Annotated[int | None, Query()] = None,
    cursor: Cursor = None,
    limit: Limit = engine.LIMIT_DEFAULT,
    sort: Sort = None,
    direction: Dir = None,
    q: Q = "",
) -> dict[str, Any]:
    svc.require_infra(rt)
    if group_id is not None:
        found = (
            await session.execute(text("SELECT 1 FROM groups WHERE id = :g"), {"g": group_id})
        ).first()
        if found is None:
            raise ApiError(404, "not_found", "Group not found")
    ids = await engine.template_bindings(session, template, group_id)
    spec = await engine.view_definition(session, template, view, ids)
    if spec is None:
        raise _view_not_found()
    definition, feature = spec
    if feature:
        svc.require_feature(rt, feature)
    page = await _evaluate(
        rt, session, definition, ids, _request(cursor, limit, sort, direction, q)
    )
    return {
        "binding_id": None,
        "template": template,
        "view": definition["id"],
        "title": definition["title"],
        **page,
    }
