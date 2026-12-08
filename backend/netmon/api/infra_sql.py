"""[infra-S5] S5-08 / S5-09 `/api/infra/sql/...` (api.md § [infra-S5] Endpoints): the SQL Server
instances (`SqlSource`, viewer), their privilege state (check / accept / withdraw, admin) and the
AG device of owner item 22 (admin). Every route answers `409 feature_disabled` (`details:
[{"feature": "infra_applications"}]`) while the feature is OFF, before any validation (router
dependency, the S1 gate lesson); a `{binding_id}` that is not an `mssql_instance` binding is
`422 not_sql_binding`. Audit values carry ids, digests and privilege names only (NL-3); one
`config.changed` `{"entity": "infra_sql_source", "id": <binding id>}` frame per change."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Path, Query
from fastapi.responses import JSONResponse
from sqlalchemy import text

from netmon.api.deps import DB, RT, Admin, Audit, Viewer
from netmon.api.errors import ApiError
from netmon.infra.privileges import state as pstate
from netmon.infra.privileges import store
from netmon.infra.sql import store as sql
from netmon.schemas.infra_sql import SqlAcceptIn, SqlAgDeviceIn

SRC = pstate.SQL


async def sql_gate(_: Viewer, rt: RT) -> None:
    from netmon.infra.bindings.service import require_feature

    require_feature(rt, SRC.feature)


router = APIRouter(dependencies=[Depends(sql_gate)])


def _changed(rt: Any, b: Any, mark: bool = True, run: bool = False) -> None:
    """After the commit: the source frame (admins), the device frame when its warning mark may
    have changed, and the collection at once when asked."""
    coll = getattr(rt, "infra_collector", None)
    if run and coll is not None:
        coll.force_privilege_check(b.device_id, SRC.source)
    if mark:
        rt.config_changed("device", b.device_id, "updated")
    rt.hub.broadcast(
        "config.changed",
        {"entity": "infra_sql_source", "id": b.id, "action": "updated"},
        admin_only=True,
    )


async def _device_name(session: Any, device_id: int) -> str:
    return str(
        (
            await session.execute(text("SELECT name FROM devices WHERE id = :d"), {"d": device_id})
        ).scalar_one_or_none()
        or ""
    )


def _entity(b: Any, name: str) -> Any:
    from netmon.services import audit

    return audit.entity("device", b.device_id, name, device_id=b.device_id)


@router.get("/api/infra/sql")
async def sql_list(
    user: Viewer,
    rt: RT,
    session: DB,
    q: Annotated[str | None, Query(max_length=256)] = None,
    cursor: Annotated[str | None, Query(max_length=1024)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    state: Annotated[Literal["blocked", "excess", "unknown"] | None, Query()] = None,
) -> dict[str, Any]:
    """Every `mssql_instance` binding, ordered by device name and binding id; `state` filters
    by the privilege state (`blocked`: blocking now). `privileges.excess` only for admins."""
    after = sql.decode_cursor(cursor) if cursor else None
    items = await sql.page(
        session, rt, admin=user.role == "admin", q=q or None, state=state, after=after,
        limit=limit + 1,
    )  # fmt: skip
    nxt = None
    if len(items) > limit:
        items = items[:limit]
        nxt = sql.encode_cursor(items[-1]["device_name"], items[-1]["binding_id"])
    return {"items": items, "next_cursor": nxt}


@router.get("/api/infra/sql/{binding_id}")
async def sql_get(binding_id: int, user: Viewer, rt: RT, session: DB) -> dict[str, Any]:
    b = await sql.sql_binding(session, binding_id)
    return await sql.one(session, rt, b.id, admin=user.role == "admin")


@router.post("/api/infra/sql/{binding_id}/privileges/check")
async def sql_check(binding_id: int, _: Admin, rt: RT, session: DB) -> dict[str, Any]:
    """A fresh check now on its own short SQL session with the device's effective `db`
    credential (NL-1: never another credential); the acceptance is not changed; the result may
    block or unblock per the rules."""
    from netmon.models import Device

    b = await sql.sql_binding(session, binding_id)
    dev = await session.get(Device, b.device_id)
    who = SimpleNamespace(id=dev.id, name=dev.name)
    bid = b.id
    params = dict(b.params or {})  # [S5-04] the binding's own instance
    rep = await sql.fresh_check(session, dev, params)  # the transaction ends before the answer
    out = await sql.apply_report(session, rt, bid, who, rep)
    await session.commit()
    b = await sql.sql_binding(session, bid)
    _changed(rt, b, mark=bool(out["warnings_changed"]), run=True)
    return await sql.one(session, rt, b.id)


@router.post("/api/infra/sql/{binding_id}/privileges/accept")
async def sql_accept(
    binding_id: int, body: SqlAcceptIn, _: Admin, rt: RT, session: DB, ctx: Audit
) -> dict[str, Any]:
    from netmon.services import audit

    b = await sql.sql_binding(session, binding_id)
    src = await store.source_row(session, SRC, b.id)
    if src is None or src.privilege_state != "excess":
        raise ApiError(409, "conflict", "The login has no rights beyond read to accept")
    if body.digest != src.privileges_digest:
        raise ApiError(
            409,
            "privileges_changed",
            "The privileges changed since they were shown: review them again",
            [{"digest": src.privileges_digest}],
        )
    await session.execute(
        text(
            "UPDATE infra_sql_sources SET risk_accepted_digest = :d, risk_accepted_at = :t, "
            "risk_accepted_by = :u WHERE binding_id = :b"
        ),
        {"d": body.digest, "t": datetime.now(UTC), "u": ctx.actor_user_id, "b": b.id},
    )
    await audit.record(
        session,
        ctx,
        "infra_sql.risk_accept",
        _entity(b, await _device_name(session, b.device_id)),
        {
            "privileges": [None, pstate.excess_ids({"excess": src.privileges_excess})],
            "digest": [None, body.digest],
            "binding_id": [None, b.id],
        },
    )
    await session.commit()
    _changed(rt, b, run=True)  # collection starts at once
    return await sql.one(session, rt, b.id)


@router.delete("/api/infra/sql/{binding_id}/privileges/accept")
async def sql_withdraw(
    binding_id: int, _: Admin, rt: RT, session: DB, ctx: Audit
) -> dict[str, Any]:
    from netmon.services import audit
    from netmon.services import settings as settings_svc

    b = await sql.sql_binding(session, binding_id)
    # lock order as the writer's: the collection state, then the source row (no deadlock)
    await store.lock_collection_state(session, b.device_id, SRC.source)
    src = await store.source_row(session, SRC, b.id)
    if src is not None and src.risk_accepted_digest is not None:
        await session.execute(
            text(
                "UPDATE infra_sql_sources SET risk_accepted_digest = NULL, "
                "risk_accepted_at = NULL, risk_accepted_by = NULL WHERE binding_id = :b"
            ),
            {"b": b.id},
        )
        await audit.record(
            session,
            ctx,
            "infra_sql.risk_withdraw",
            _entity(b, await _device_name(session, b.device_id)),
            {"digest": [src.risk_accepted_digest, None], "binding_id": [b.id, b.id]},
        )
        protection = bool(await settings_svc.get(session, SRC.protection_key))
        rep = {"state": src.privilege_state, "digest": src.privileges_digest,
               "excess": src.privileges_excess or []}  # fmt: skip
        if pstate.blocking(rep, None, protection):  # blocked again at once
            await session.execute(
                text(
                    "UPDATE infra_collection_state SET state = 'blocked', error_step = "
                    "'privileges', error_class = 'excess_privileges', error = :e "
                    "WHERE device_id = :d AND source = 'db'"
                ),
                {"e": pstate.blocked_message(SRC, rep)[:300], "d": b.device_id},
            )
        await session.commit()
        _changed(rt, b)
    return await sql.one(session, rt, b.id)


@router.post("/api/infra/sql/{binding_id}/ag/{ag}/device", status_code=201)
async def sql_ag_device(
    binding_id: int,
    ag: Annotated[str, Path(min_length=1, max_length=128)],
    body: SqlAgDeviceIn,
    _: Admin,
    rt: RT,
    session: DB,
    ctx: Audit,
) -> JSONResponse:
    """[S5-09] Owner item 22 "confirm": the AG device (host = the listener unless given), its
    non-collecting `mssql_ag` marker binding and the replicas' `member_of` relations. No
    connection is made (nothing is read through the listener)."""
    from netmon.infra.sql import ag as sql_ag

    b = await sql.sql_binding(session, binding_id)
    host = body.host.strip() if body.host else None
    out = await sql_ag.create_device(session, rt, ctx, b, ag, group_id=body.group_id, host=host)
    await session.commit()
    sql_ag.after_commit(rt, out)
    from netmon.infra.bindings import service as svc

    svc.collector_changed(rt, b.id)
    return JSONResponse(
        {"device_id": out["device_id"], "linked_replicas": out["linked_replicas"]},
        status_code=201,
    )
