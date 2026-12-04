"""[infra-S3] S3-08 `/api/infra/servers/...` (api.md § [infra-S3] Endpoints): the Windows servers
(`WinrmHost`, viewer) and their privilege state (check / accept / withdraw / accept-bulk, admin).
Every route answers `409 feature_disabled` (`details: [{"feature": "infra_servers"}]`) while the
feature is OFF, before any validation (router dependency, the S1 gate lesson); a device without a
`winrm` binding (no `infra_winrm_hosts` row) is `404`. One `config.changed`
`{"entity": "infra_winrm_host", "id": <device id>}` frame per changed device."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy import text

from netmon.api.deps import DB, RT, Admin, Audit, Viewer
from netmon.api.errors import ApiError, not_found
from netmon.infra.privileges import state as pstate
from netmon.infra.servers import hosts, require_servers
from netmon.schemas.infra_servers import ServerAcceptBulkIn, ServerAcceptIn

SRC = pstate.WINRM


async def servers_gate(_: Viewer, rt: RT) -> None:
    require_servers(rt)


router = APIRouter(dependencies=[Depends(servers_gate)])


def _changed(rt: Any, device_id: int, mark: bool = True, run: bool = False) -> None:
    """After the commit: the device frame when its warning mark may have changed, the host
    frame (admins), and the collection at once when asked."""
    coll = getattr(rt, "infra_collector", None)
    if run and coll is not None:
        coll.force_privilege_check(device_id, SRC.source)
    if mark:
        rt.config_changed("device", device_id, "updated")
    rt.hub.broadcast(
        "config.changed",
        {"entity": "infra_winrm_host", "id": device_id, "action": "updated"},
        admin_only=True,
    )


async def _host_row(session: Any, device_id: int, lock: bool = False) -> Any:
    """The device's row with its name (`FOR UPDATE` of the row when `lock`)."""
    return (
        await session.execute(
            text(
                "SELECT h.*, d.name AS device_name FROM infra_winrm_hosts h "
                "JOIN devices d ON d.id = h.device_id WHERE h.device_id = :d"
                + (" FOR UPDATE OF h" if lock else "")
            ),
            {"d": device_id},
        )
    ).first()


async def _one(session: Any, rt: Any, device_id: int, admin: bool = True) -> dict[str, Any]:
    out = await hosts.one(session, rt, device_id, admin=admin)
    if out is None:
        raise not_found("Server")
    return out


def _entity(device_id: int, name: str) -> Any:
    from netmon.services import audit

    return audit.entity("device", device_id, name, device_id=device_id)


@router.get("/api/infra/servers")
async def servers_list(
    user: Viewer,
    rt: RT,
    session: DB,
    q: Annotated[str | None, Query(max_length=256)] = None,
    cursor: Annotated[str | None, Query(max_length=1024)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    state: Annotated[Literal["blocked", "excess", "unknown"] | None, Query()] = None,
) -> dict[str, Any]:
    """Every server with a `winrm` binding (every device is visible to every user today),
    ordered by device name; `privileges.excess` only for admins."""
    after = hosts.decode_cursor(cursor) if cursor else None
    items = await hosts.page(
        session,
        rt,
        admin=user.role == "admin",
        q=q or None,
        state=state,
        after=after,
        limit=limit + 1,
    )
    nxt = None
    if len(items) > limit:
        items = items[:limit]
        nxt = hosts.encode_cursor(items[-1]["device_name"], items[-1]["device_id"])
    return {"items": items, "next_cursor": nxt}


@router.get("/api/infra/servers/{device_id}")
async def servers_get(device_id: int, user: Viewer, rt: RT, session: DB) -> dict[str, Any]:
    return await _one(session, rt, device_id, admin=user.role == "admin")


@router.post("/api/infra/servers/{device_id}/privileges/check")
async def servers_check(device_id: int, _: Admin, rt: RT, session: DB) -> dict[str, Any]:
    """A fresh check now (its own short session: connect, the privilege reads, close); the
    acceptance is not changed; the result may block or unblock per the rules."""
    from netmon.infra import credentials as cr
    from netmon.infra import kinds
    from netmon.infra.collector.interface import CollectFailure, DeviceRef
    from netmon.infra.privileges import check
    from netmon.models import Device

    if await _host_row(session, device_id) is None:
        raise not_found("Server")
    dev = await session.get(Device, device_id)
    spec = kinds.get("wmi_class")
    if dev is None or spec is None or spec.session_factory is None:
        raise ApiError(502, "winrm_error", "The WinRM collector is not available")
    res = await cr.resolve_device(session, dev, cr.WINRM)
    secret = await cr.open_handle(session, res.handle) if res.handle is not None else None
    ref = DeviceRef(dev.id, dev.name, dev.host, dev.infra_kind)
    who = SimpleNamespace(id=dev.id, name=dev.name)
    await session.rollback()  # no transaction open while the server answers
    sess = spec.session_factory()
    try:
        await sess.open(ref, secret)
        rep, _ran = await check.maybe_check(sess, True, 0.0, check.winrm_checker())
    except CollectFailure as exc:
        raise ApiError(
            502,
            "winrm_error",
            f"Privilege check failed at {exc.step}",
            [{"step": exc.step, "reason": exc.error_class}],
        ) from None
    finally:
        await sess.close()
    out = await hosts.apply_report(session, rt, who, rep or {})
    await session.commit()
    _changed(rt, device_id, mark=bool(out["warnings_changed"]), run=True)
    return await _one(session, rt, device_id)


async def _accept(session: Any, ctx: Any, row: Any, digest: str) -> None:
    from netmon.services import audit

    await session.execute(
        text(
            "UPDATE infra_winrm_hosts SET risk_accepted_digest = :g, risk_accepted_at = :t, "
            "risk_accepted_by = :u WHERE device_id = :d"
        ),
        {"g": digest, "t": datetime.now(UTC), "u": ctx.actor_user_id, "d": row.device_id},
    )
    await audit.record(
        session,
        ctx,
        "infra_servers.risk_accept",
        _entity(row.device_id, row.device_name),
        {
            "privileges": [None, pstate.excess_ids({"excess": row.privileges_excess})],
            "digest": [None, digest],
        },
    )


def _refusal(row: Any, digest: str) -> str | None:
    if row is None:
        return "not_found"
    if row.privilege_state != "excess":
        return "not_excess"
    if digest != row.privileges_digest:
        return "privileges_changed"
    return None


@router.post("/api/infra/servers/{device_id}/privileges/accept")
async def servers_accept(
    device_id: int, body: ServerAcceptIn, _: Admin, rt: RT, session: DB, ctx: Audit
) -> dict[str, Any]:
    row = await _host_row(session, device_id, lock=True)
    why = _refusal(row, body.digest)
    if why == "not_found":
        raise not_found("Server")
    if why == "not_excess":
        raise ApiError(409, "conflict", "The account has no rights beyond read to accept")
    if why == "privileges_changed":
        raise ApiError(
            409,
            "privileges_changed",
            "The privileges changed since they were shown: review them again",
            [{"digest": row.privileges_digest}],
        )
    await _accept(session, ctx, row, body.digest)
    await session.commit()
    _changed(rt, device_id, run=True)  # collection starts at once
    return await _one(session, rt, device_id)


@router.post("/api/infra/servers/privileges/accept-bulk")
async def servers_accept_bulk(
    body: ServerAcceptBulkIn, _: Admin, rt: RT, session: DB, ctx: Audit
) -> dict[str, Any]:
    """Each item exactly a single acceptance (its own checks, its own audit row); a refused
    item changes nothing; nothing outside the list is touched. One transaction."""
    seen: set[int] = set()
    for i, it in enumerate(body.items):
        if it.device_id in seen:
            raise ApiError(
                422,
                "validation_error",
                "Request validation failed",
                [{"loc": ["body", "items", i, "device_id"], "msg": "listed twice"}],
            )
        seen.add(it.device_id)
    accepted: list[int] = []
    refused: list[dict[str, Any]] = []
    for it in sorted(body.items, key=lambda x: x.device_id):  # one lock order
        row = await _host_row(session, it.device_id, lock=True)
        why = _refusal(row, it.digest)
        if why is not None:
            refused.append({"device_id": it.device_id, "reason": why})
            continue
        await _accept(session, ctx, row, it.digest)
        accepted.append(it.device_id)
    await session.commit()
    for did in accepted:
        _changed(rt, did, run=True)
    order = {it.device_id: i for i, it in enumerate(body.items)}  # answer in request order
    return {
        "accepted": sorted(accepted, key=order.__getitem__),
        "refused": sorted(refused, key=lambda r: order[r["device_id"]]),
    }


@router.delete("/api/infra/servers/{device_id}/privileges/accept")
async def servers_withdraw(
    device_id: int, _: Admin, rt: RT, session: DB, ctx: Audit
) -> dict[str, Any]:
    from netmon.services import audit
    from netmon.services import settings as settings_svc

    row = await _host_row(session, device_id, lock=True)
    if row is None:
        raise not_found("Server")
    if row.risk_accepted_digest is not None:
        await session.execute(
            text(
                "UPDATE infra_winrm_hosts SET risk_accepted_digest = NULL, "
                "risk_accepted_at = NULL, risk_accepted_by = NULL WHERE device_id = :d"
            ),
            {"d": device_id},
        )
        await audit.record(
            session,
            ctx,
            "infra_servers.risk_withdraw",
            _entity(device_id, row.device_name),
            {"digest": [row.risk_accepted_digest, None]},
        )
        protection = bool(await settings_svc.get(session, SRC.protection_key))
        rep = {"state": row.privilege_state, "digest": row.privileges_digest,
               "excess": row.privileges_excess or []}  # fmt: skip
        if pstate.blocking(rep, None, protection):  # blocked again at once
            await session.execute(
                text(
                    "UPDATE infra_collection_state SET state = 'blocked', error_step = "
                    "'privileges', error_class = 'excess_privileges', error = :e "
                    "WHERE device_id = :d AND source = 'winrm'"
                ),
                {"e": pstate.blocked_message(SRC, rep)[:300], "d": device_id},
            )
        await session.commit()
        _changed(rt, device_id)
    return await _one(session, rt, device_id)
