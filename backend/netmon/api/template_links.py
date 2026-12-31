"""[1.11 stage B] Sensor per service, one binding (api.md § [1.11 stage B]):

- templates by kind: `GET /api/devices/{id}/templates` (viewer) — both template schemas in one
  shape — and `POST /api/devices/{id}/template-links` (admin): one endpoint that links a
  template of either schema (schema 1: the apply of `POST /api/devices/{id}/apply-template`;
  schema 2: the bind of `POST /api/devices/{id}/bindings`, dry run included);
- the templates tab: `GET /api/devices/{id}/template-links` (viewer), the unlink preview
  `GET /api/template-links/{id}/unlink?choice=` and `POST /api/template-links/{id}/unlink`
  (admin, with the preview's token).

The device kind is `netmon.api.device_kind`, "Add sensor" by kind `netmon.api.sensor_catalog`.

Every existing endpoint is unchanged; these are additive. [1.11 stage D] no area toggle hides a
schema-2 template or link any more. No response carries a credential or a secret."""

from __future__ import annotations

import logging
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from netmon.api.deps import DB, RT, Admin, Audit, Viewer
from netmon.api.device_kind import _device
from netmon.api.errors import ApiError, not_found, validation_error
from netmon.links import catalog
from netmon.links import device_links as dl

router = APIRouter()
log = logging.getLogger("netmon.api.template_links")

Choice = Literal["keep", "pause", "remove"]


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LinkCreate(_In):
    template_id: str = Field(min_length=1, max_length=64)
    # schema 1: the body of POST /api/devices/{id}/apply-template without `template_id`
    apply: dict[str, Any] | None = None
    # schema 2: the body of POST /api/devices/{id}/bindings without `template_id`
    bind: dict[str, Any] | None = None


class UnlinkIn(_In):
    choice: Choice
    token: str = Field(min_length=64, max_length=64)


# ---------------------------------------------------------------- templates by kind
def _listed_service_templates(rt: Any) -> list[dict[str, Any]]:
    from netmon.api.templates import _listed
    from netmon.templates import registry

    return [t for t in registry.current().service_templates if _listed(rt, t)]


@router.get("/api/devices/{device_id}/templates")
async def templates_by_kind(
    device_id: int,
    _: Viewer,
    rt: RT,
    session: DB,
    include_all: Annotated[bool, Query(alias="all")] = False,
) -> dict[str, Any]:
    from netmon.templates import registry

    d = await _device(session, device_id)
    links = [
        {
            "id": b.id,
            "template_id": b.template_id,
            "instance_key": b.instance_key,
            "state": b.state,
        }
        for b in await dl.links_of(session, d.id)
        if dl.visible(rt, b)
    ]
    items = catalog.choices(
        device_kind=d.kind or "unknown",
        identity=d.identity,
        schema1=list(registry.current().templates),
        schema2=_listed_service_templates(rt),
        links=links,
        include_all=include_all,
    )
    return {
        "device_id": d.id,
        "kind": d.kind or "unknown",
        "kind_source": d.kind_source or "discovery",
        "items": items,
    }


def _body_error(exc: ValidationError, part: str) -> ApiError:
    details = [
        {"loc": ["body", part, *[x for x in e.get("loc", ())]], "msg": e.get("msg", "")}
        for e in exc.errors()
    ]
    return ApiError(422, "validation_error", "Invalid request", details)


@router.post("/api/devices/{device_id}/template-links", response_model=None)
async def create_link(
    device_id: int, body: LinkCreate, user: Admin, rt: RT, session: DB, actx: Audit
) -> Any:
    """Link a template of either schema. Schema 1 applies it (the 1.10 apply: the template's
    missing sensors are created and linked); schema 2 binds it (the 1.10 bind: `bind.dry_run`
    returns the preview, area toggles gate it exactly as `POST /api/devices/{id}/bindings`)."""
    from netmon.api.bindings import create_binding
    from netmon.api.templates import apply_device_template
    from netmon.links.schema1 import ensure_link
    from netmon.schemas import ApplyTemplateRequest
    from netmon.schemas.infra import BindingCreate
    from netmon.templates import registry

    await _device(session, device_id)
    reg = registry.current()
    tid = body.template_id
    if tid in reg.by_id:
        if body.bind is not None:
            raise validation_error(["body", "bind"], "a device template is applied, not bound")
        try:
            req = ApplyTemplateRequest(**{**(body.apply or {}), "template_id": tid})
        except ValidationError as exc:
            raise _body_error(exc, "apply") from None
        result = await apply_device_template(device_id, req, user, rt, session, actx)
        async with rt.sessionmaker() as s2:
            link_id = await ensure_link(s2, device_id, reg.by_id[tid])
            await s2.commit()
        return JSONResponse({"schema": 1, "link_id": link_id, "result": result}, status_code=201)
    if tid in reg.service_by_id:
        if body.apply is not None:
            raise validation_error(["body", "apply"], "a service template is bound, not applied")
        try:
            req2 = BindingCreate(**{**(body.bind or {}), "template_id": tid})
        except ValidationError as exc:
            raise _body_error(exc, "bind") from None
        got = await create_binding(device_id, req2, user, rt, session, actx)
        if isinstance(got, JSONResponse):
            import json

            out = json.loads(bytes(got.body))
            return JSONResponse(
                {"schema": 2, "link_id": out.get("id"), "result": out}, status_code=201
            )
        return {"schema": 2, "link_id": None, "dry_run": True, "result": got}
    raise validation_error(["body", "template_id"], "unknown template")


# ---------------------------------------------------------------- templates tab
@router.get("/api/devices/{device_id}/template-links")
async def device_links(device_id: int, _: Viewer, rt: RT, session: DB) -> dict[str, Any]:
    await _device(session, device_id)
    return await dl.device_view(session, rt, device_id)


async def _link(session: Any, rt: Any, link_id: int, *, lock: bool = False) -> Any:
    from netmon.infra.bindings import service as svc

    link = await dl.get_link(session, link_id, lock=lock)
    if link is None:
        raise not_found("Template link")
    if int(link.schema) == 2:  # exactly the gate of the 1.10 binding routes
        svc.require_infra(rt)
        svc.require_feature(rt, dl.feature_of(link))
    return link


@router.get("/api/template-links/{link_id}/unlink")
async def unlink_preview(
    link_id: int, choice: Annotated[Choice, Query()], _: Admin, rt: RT, session: DB
) -> dict[str, Any]:
    link = await _link(session, rt, link_id)
    return await dl.plan(session, link, choice)


def _changed() -> ApiError:
    return ApiError(
        409,
        "preview_changed",
        "The link changed since the preview: preview the unlink again",
        [{"field": "token"}],
    )


@router.post("/api/template-links/{link_id}/unlink")
async def unlink(
    link_id: int, body: UnlinkIn, _: Admin, rt: RT, session: DB, actx: Audit
) -> dict[str, Any]:
    from netmon.services import events as events_svc
    from netmon.services.sensors import lock_roots

    link = await _link(session, rt, link_id)
    view = await dl.plan(session, link, body.choice)
    if view["token"] != body.token:
        raise _changed()
    kids = view.get("child_links") or []  # [1.11 H7] the parent's child links go with it
    if int(link.schema) == 2:
        from netmon.api.bindings import unbind

        sensors = {"keep": "keep", "pause": "pause", "remove": "delete"}[body.choice]
        await session.rollback()  # the unbind takes its locks root first (locks.py)
        session.expunge_all()
        done: dict[str, Any] = {}
        for k in [*reversed(kids), view]:  # the deepest child first, the parent last
            done = await unbind(
                session,
                rt,
                actx,
                int(k["link_id"]),
                sensors,
                "keep" if k["devices_kept"] else None,
                keep_history=True,
                children_ok=True,
            )
            session.expunge_all()
        msg = dl.event_message({**view, "device_name": done["device_name"]})
        await events_svc.write_system_event(rt, msg, device_id=view["device_id"])
        return {"link_id": link_id, "choice": body.choice, "counts": view["counts"]}
    # schema 1: root first (groups, devices), then the link and the sensors; the plan again
    ids = [i["id"] for i in view["sensors"]] + [i["id"] for k in kids for i in k["sensors"]]
    await lock_roots(session, ids, dependents=body.choice == "remove")
    link = await _link(session, rt, link_id, lock=True)
    view = await dl.plan(session, link, body.choice)
    if view["token"] != body.token:
        raise _changed()
    evs, deleted = [], []
    for k in reversed(view.get("child_links") or []):  # the deepest child first
        child = await _link(session, rt, int(k["link_id"]), lock=True)
        cev, cdel = await dl.apply_schema1(
            session, rt, actx, child, {**k, "choice": body.choice,
                                       "device_name": view["device_name"]}
        )  # fmt: skip
        evs += cev
        deleted += cdel
    pev, pdel = await dl.apply_schema1(session, rt, actx, link, view)
    evs += pev
    deleted += pdel
    ev = await events_svc.add_event(
        session, "system", dl.event_message(view), device_id=view["device_id"]
    )
    await session.commit()
    events_svc.published(rt, [*evs, ev])
    if deleted:
        if rt.alerts is not None:
            await rt.alerts.members_changed([view["device_id"]])
        if rt.scheduler:
            rt.scheduler.remove_many(deleted)
        # the history stays: the retention removes it with its age (no measurement delete)
        for sid in deleted:
            rt.config_changed("sensor", sid, "deleted")
    else:
        for sid in ids:
            if rt.scheduler:
                await rt.scheduler.upsert(sid)
            rt.config_changed("sensor", sid, "updated")
    rt.config_changed("device", view["device_id"], "updated")
    return {"link_id": link_id, "choice": body.choice, "counts": view["counts"]}
