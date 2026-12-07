"""[infra-S1] S1-05 the inventory object list (api.md § [infra-S1] Endpoints: `GET
/api/infra/objects`, `GET /api/infra/objects/{id}`; types `ObjectPage`, `InfraObject`).

`infra_virtualization` ON, else `409 feature_disabled`. A signed-in user sees every device (the
F0 rule), so the scope is every vCenter / standalone ESXi binding (`infra_vsphere_sources`), or
the one asked for. The query logic is `netmon.infra.views.objects` (bounded statements)."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from netmon.api.deps import DB, RT, Admin, Audit, Viewer
from netmon.api.errors import ApiError, validation_error
from netmon.api.infra_vsphere import vsphere_gate
from netmon.infra.bindings import service as svc
from netmon.infra.inventory.sources import require_vsphere
from netmon.infra.views import objects as ob
from netmon.models.infra import TemplateBinding

router = APIRouter(dependencies=[Depends(vsphere_gate)])  # 409 before any 422


def _not_vsphere() -> ApiError:
    return ApiError(422, "not_vsphere_binding", "Not a vCenter / ESXi binding")


async def _scope(session: Any, binding_id: int | None, source_device_id: int | None) -> list[int]:
    """The vCenter / standalone ESXi bindings in scope — by the binding itself, not its source
    row: a source with no inventory yet answers an empty (stale) page, never 422 (QA defect)."""
    from netmon.infra.inventory.sources import VSPHERE_TEMPLATES

    B = TemplateBinding  # noqa: N806
    stmt = select(B.id).where(B.template_id.in_(VSPHERE_TEMPLATES), B.via_binding_id.is_(None))
    if binding_id is not None:
        stmt = stmt.where(B.id == binding_id)
    if source_device_id is not None:
        stmt = stmt.where(B.device_id == source_device_id)
    ids = [int(r) for r in (await session.execute(stmt)).scalars()]
    if binding_id is not None and not ids:
        raise _not_vsphere()
    return ids


Str = Annotated[str | None, Query(max_length=256)]


@router.get("/api/infra/objects")
async def list_objects(
    _: Viewer,
    rt: RT,
    session: DB,
    type: Annotated[str, Query(max_length=16)] = "vm",  # noqa: A002 - the contract's name
    binding_id: int | None = None,
    source_device_id: int | None = None,
    q: Annotated[str, Query(max_length=ob.Q_MAX)] = "",
    power: Str = None,
    host: Str = None,
    cluster: Str = None,
    folder: Str = None,
    tag: Str = None,
    condition: Str = None,
    status: Str = None,
    promoted: Literal["true", "false"] | None = None,
    removed: Str = "hide",
    vm_kind: Annotated[str, Query(max_length=16)] = "vm",
    sort: Str = "name",
    direction: Annotated[str | None, Query(alias="dir", max_length=8)] = "asc",
    cursor: Annotated[str | None, Query(max_length=4096)] = None,
    limit: int | None = None,
    facets: Literal["true", "false"] | None = None,
) -> dict[str, Any]:
    require_vsphere(rt)
    req = ob.ObjectQuery(
        type=type,
        binding_id=binding_id,
        source_device_id=source_device_id,
        q=q.strip(),
        power=[p for p in (power or "").split(",") if p],
        host=host or None,
        cluster=cluster or None,
        folder=folder or None,
        tag=tag or None,
        condition=condition or None,
        status=status or None,
        promoted=None if promoted is None else promoted == "true",
        removed=removed or "hide",
        vm_kind=vm_kind or "vm",
        sort=sort or "name",
        dir=direction or "asc",
        cursor=cursor or None,
        limit=limit
        if limit is not None
        else (ob.VM_LIMIT[2] if type == "vm" else ob.PICKER_DEFAULT),
        facets=facets == "true",
    )
    picker_max = await svc.setting(session, "infra_object_picker_max")
    try:
        ob.validate(req, picker_max)
        scope = ob.Scope(
            await _scope(session, binding_id, source_device_id),
            await svc.setting(session, "infra_view_max_rows"),
        )
        return await ob.page(session, req, scope)
    except ob.ObjectRequestError as exc:
        raise validation_error(["query", exc.field], exc.message) from None


@router.get("/api/infra/objects/{object_id}")
async def get_object(object_id: int, _: Viewer, rt: RT, session: DB) -> dict[str, Any]:
    require_vsphere(rt)
    out = await ob.one(session, object_id, await _scope(session, None, None))
    if out is None:
        raise ApiError(404, "not_found", "Object not found")
    return out


# ---------------------------------------------------------------- [infra-S1] S1-13 (B2)
class PromoteIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    object_ids: list[int] = Field(min_length=1, max_length=100)
    group_id: int
    templates: list[str] = Field(default_factory=list, max_length=10)
    add_ping: bool = True
    link: dict[int, int] = Field(default_factory=dict)
    dry_run: bool = False


@router.post("/api/infra/objects/promote", response_model=None)
async def promote_objects(body: PromoteIn, user: Admin, rt: RT, session: DB, ctx: Audit) -> Any:
    """api.md `POST /api/infra/objects/promote` (manual promotion; dry run writes nothing)."""
    from fastapi.responses import JSONResponse
    from sqlalchemy import text

    from netmon.infra.inventory import promote as pm
    from netmon.models import Device, Group

    require_vsphere(rt)
    if await session.get(Group, body.group_id) is None:
        raise validation_error(["body", "group_id"], "group does not exist")
    if err := pm.check_templates(body.templates):
        raise validation_error(["body", "templates"], err)
    bids = {
        int(r)
        for r in (
            await session.execute(
                text("SELECT DISTINCT binding_id FROM infra_objects WHERE id = ANY(:i)"),
                {"i": body.object_ids},
            )
        ).scalars()
    }
    if len(bids) > 1:
        raise validation_error(["body", "object_ids"], "objects of several vCenters")
    from netmon.infra.inventory.hosts import link_target_error

    seen: set[int] = set()
    for oid, did in body.link.items():
        if oid not in body.object_ids:
            raise validation_error(["body", "link", str(oid)], "not one of object_ids")
        if await session.get(Device, did) is None:
            raise validation_error(["body", "link", str(oid)], "device does not exist")
        if did in seen:
            raise validation_error(["body", "link", str(oid)], "device linked twice")
        seen.add(did)
        if err := await link_target_error(session, did):
            raise validation_error(["body", "link", str(oid)], err)
    lang = user.language if user.language in ("en", "he") else "en"
    await session.rollback()
    out = await pm.promote(
        rt,
        pm.Request(
            list(body.object_ids),
            body.group_id,
            list(body.templates),
            body.add_ping,
            dict(body.link),
            body.dry_run,
        ),
        ctx=ctx,
        lang=lang,
    )
    return JSONResponse(out, status_code=200 if body.dry_run else 201)
