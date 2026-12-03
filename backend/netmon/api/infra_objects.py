"""[infra-S1] S1-05 the inventory object list (api.md § [infra-S1] Endpoints: `GET
/api/infra/objects`, `GET /api/infra/objects/{id}`; types `ObjectPage`, `InfraObject`).

`infra_virtualization` ON, else `409 feature_disabled`. A signed-in user sees every device (the
F0 rule), so the scope is every vCenter / standalone ESXi binding (`infra_vsphere_sources`), or
the one asked for. The query logic is `netmon.infra.views.objects` (bounded statements)."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query
from sqlalchemy import select

from netmon.api.deps import DB, RT, Viewer
from netmon.api.errors import ApiError, validation_error
from netmon.infra.bindings import service as svc
from netmon.infra.inventory.sources import require_vsphere
from netmon.infra.views import objects as ob
from netmon.models.infra import TemplateBinding
from netmon.models.infra_vmware import InfraVsphereSource

router = APIRouter()


def _not_vsphere() -> ApiError:
    return ApiError(422, "not_vsphere_binding", "Not a vCenter / ESXi binding")


async def _scope(session: Any, binding_id: int | None, source_device_id: int | None) -> list[int]:
    stmt = select(InfraVsphereSource.binding_id)
    if binding_id is not None:
        stmt = stmt.where(InfraVsphereSource.binding_id == binding_id)
    if source_device_id is not None:
        stmt = stmt.join(
            TemplateBinding, TemplateBinding.id == InfraVsphereSource.binding_id
        ).where(TemplateBinding.device_id == source_device_id)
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
