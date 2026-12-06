"""[grouping] Device incidents (release 1.8.0, api.md "[grouping] Endpoints"). Read: viewer;
acknowledge / unacknowledge: admin. Not `/api/incidents` (the 3b AI correlation)."""

from __future__ import annotations

from fastapi import APIRouter, Query
from sqlalchemy import text

from netmon.api.deps import DB, RT, Admin, Audit, Page, Viewer
from netmon.api.errors import ApiError, not_found
from netmon.schemas.grouping import IncidentAckIn
from netmon.services import device_incidents as svc
from netmon.services.serialize import page
from netmon.services.status import load_inventory

router = APIRouter()


@router.get("/api/device-incidents")
async def list_incidents(
    _: Viewer,
    session: DB,
    pg: Page,
    state: str = Query(default="all", pattern="^(active|closed|all)$"),
    device_id: int | None = None,
    group_id: int | None = None,
    limit: int | None = Query(default=None, ge=1, le=1000),
    offset: int | None = Query(default=None, ge=0),
) -> dict:
    where = ["TRUE"]
    params: dict = {}
    if state == "active":
        where.append("i.state IN ('open','growing','notified','partially_recovered')")
    elif state == "closed":
        where.append("i.state IN ('recovered','released')")
    if device_id is not None:
        where.append("i.device_id = :d")
        params["d"] = device_id
    if group_id is not None:
        inv = await load_inventory(session)
        params["g"] = inv.descendants(group_id) if group_id in inv.groups else [group_id]
        where.append("d.group_id = ANY(:g)")
    cond = " AND ".join(where)
    total = (
        await session.execute(
            text(
                "SELECT count(*) FROM device_incidents i JOIN devices d ON d.id = i.device_id "
                f"WHERE {cond}"  # noqa: S608 - fixed fragments
            ),
            params,
        )
    ).scalar_one()
    size = limit or pg.page_size
    skip = offset if offset is not None else pg.offset
    ids = [
        int(r[0])
        for r in await session.execute(
            text(
                "SELECT i.id FROM device_incidents i JOIN devices d ON d.id = i.device_id "
                f"WHERE {cond} ORDER BY i.opened_at DESC, i.id DESC "  # noqa: S608
                "LIMIT :lim OFFSET :off"
            ),
            {**params, "lim": size, "off": skip},
        )
    ]
    out = await svc.load(session, ids)
    page_no = (skip // size) + 1 if size else 1
    return page([out[i] for i in ids if i in out], int(total), page_no, size)


@router.get("/api/device-incidents/{incident_id}")
async def get_incident(incident_id: int, _: Viewer, session: DB) -> dict:
    out = await svc.detail(session, incident_id)
    if out is None:
        raise not_found("Device incident")
    return out


def _raise(exc: svc.IncidentError) -> ApiError:
    if exc.status == 404:
        return not_found("Device incident")
    return ApiError(exc.status, exc.code, exc.message)


@router.post("/api/device-incidents/{incident_id}/acknowledge")
async def acknowledge(
    incident_id: int,
    user: Admin,
    rt: RT,
    session: DB,
    ctx: Audit,
    body: IncidentAckIn | None = None,
) -> dict:
    body = body or IncidentAckIn()
    try:
        await svc.acknowledge(
            rt,
            session,
            incident_id,
            user_id=user.id,
            username=user.username,
            comment=body.comment,
            ctx=ctx,
        )
    except svc.IncidentError as exc:
        raise _raise(exc) from None
    out = await svc.detail(session, incident_id)
    if out is None:  # its device was deleted right after the (committed) change
        raise not_found("Device incident")
    return out


@router.delete("/api/device-incidents/{incident_id}/acknowledge")
async def unacknowledge(incident_id: int, user: Admin, rt: RT, session: DB, ctx: Audit) -> dict:
    try:
        await svc.unacknowledge(rt, session, incident_id, username=user.username, ctx=ctx)
    except svc.IncidentError as exc:
        raise _raise(exc) from None
    out = await svc.detail(session, incident_id)
    if out is None:  # its device was deleted right after the (committed) change
        raise not_found("Device incident")
    return out
