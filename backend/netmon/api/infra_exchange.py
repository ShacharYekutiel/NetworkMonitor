"""[infra-S6] S6-06 / S6-09 / S6-10 `/api/infra/exchange/...` (api.md § [infra-S6] Endpoints):
the Exchange organisations (`ExchangeOrg`, viewer), the members confirm and server order
(admin), the option-B opt-in and the cmdlet account's privilege state (admin).

Every route answers `409 feature_disabled` (`details: [{"feature": "infra_applications"}]`)
while the area is OFF, before any validation (router dependency, the S1 gate lesson); enabling
the cmdlets and the privilege routes also need `infra_mgmt_cmdlets` (named when only that one
is OFF). A `{binding_id}` that is not an `exchange_org` binding → `422 not_exchange_binding`.
Audit values carry ids, counts, digests and cmdlet names only (NL-3); one `config.changed`
`{"entity": "infra_exchange_org", "id": <binding id>, "action"}` frame per change."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import text

from netmon.api.deps import DB, RT, Admin, Audit, Viewer
from netmon.api.errors import ApiError, validation_error
from netmon.infra.exchange import org as xorg
from netmon.infra.exchange import store as xs
from netmon.infra.privileges import state as pstate
from netmon.schemas.infra_exchange import (
    ExchangeAcceptIn,
    ExchangeCmdletsIn,
    ExchangeMembersIn,
    ExchangeServerOrderIn,
)


async def exchange_gate(_: Viewer, rt: RT) -> None:
    from netmon.infra.bindings.service import require_feature

    require_feature(rt, xs.AREA_FEATURE)


def _cmdlets_gate(rt: Any) -> None:
    from netmon.infra.bindings.service import require_feature

    require_feature(rt, xs.MGMT_FEATURE)


router = APIRouter(dependencies=[Depends(exchange_gate)])


def _changed(rt: Any, b: Any, mark: bool = False, run: bool = False) -> None:
    coll = getattr(rt, "infra_collector", None)
    if run and coll is not None:
        coll.force_privilege_check(b.device_id, "psrp")
    if mark:
        rt.config_changed("device", b.device_id, "updated")
    xs.frame(rt, b.template_id, b.id, "updated")


async def _device(session: Any, device_id: int) -> Any:
    from netmon.models import Device

    return await session.get(Device, device_id)


def _entity(b: Any, name: str) -> Any:
    from netmon.services import audit

    return audit.entity("device", b.device_id, name, device_id=b.device_id)


@router.get("/api/infra/exchange")
async def exchange_list(
    user: Viewer,
    rt: RT,
    session: DB,
    q: Annotated[str | None, Query(max_length=256)] = None,
    cursor: Annotated[str | None, Query(max_length=1024)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> dict[str, Any]:
    after = xs.decode_cursor(cursor) if cursor else None
    items = await xs.page(
        session, rt, admin=user.role == "admin", q=q or None, after=after, limit=limit + 1
    )
    nxt = None
    if len(items) > limit:
        items = items[:limit]
        nxt = xs.encode_cursor(items[-1]["device_name"], items[-1]["binding_id"])
    return {"items": items, "next_cursor": nxt}


@router.get("/api/infra/exchange/{binding_id}")
async def exchange_get(binding_id: int, user: Viewer, rt: RT, session: DB) -> dict[str, Any]:
    b = await xs.org_binding(session, binding_id)
    return await xs.one(session, rt, b.id, admin=user.role == "admin")


@router.get("/api/infra/exchange/{binding_id}/members/preview")
async def exchange_members_preview(
    binding_id: int, _: Admin, rt: RT, session: DB
) -> dict[str, Any]:
    """The organisation's servers from its stored `servers` set (the last collection), matched
    to today's devices — no remote call (an already bound organisation cannot dry-run again)."""
    b = await xs.org_binding(session, binding_id)
    return {"items": await xorg.current_preview(session, b.id, b.device_id)}


@router.post("/api/infra/exchange/{binding_id}/members")
async def exchange_members(
    binding_id: int, body: ExchangeMembersIn, user: Admin, rt: RT, session: DB, ctx: Audit
) -> dict[str, Any]:
    """The admin's choices for the servers of the current preview (the stored `servers` set,
    as `GET …/members/preview`; no remote call); nothing is created before this confirm and
    only servers of that preview are accepted (`422 unknown_server`)."""
    from netmon.services import audit

    b = await xs.org_binding(session, binding_id, xorg.create_group_ids(body.items))
    bid, did = b.id, b.device_id
    dev = await _device(session, did)
    current = await xorg.current_preview(session, bid, did)
    lang = user.language if user.language in ("en", "he") else "en"
    counts = await xorg.confirm(session, rt, b, dev, current, body.items, lang)
    await audit.record(
        session,
        ctx,
        "infra_exchange.members",
        _entity(b, dev.name),
        {k: [None, v] for k, v in counts.items()} | {"binding_id": [None, bid]},
    )
    await session.commit()
    from netmon.infra.bindings import service as svc  # [infra-S6] the bindings it created

    svc.first_run(rt, svc.take_new_bindings(session))
    rt.config_changed("device", did, "updated")
    xs.frame(rt, xorg.TEMPLATE, bid, "updated")
    return counts


@router.put("/api/infra/exchange/{binding_id}/server-order")
async def exchange_server_order(
    binding_id: int, body: ExchangeServerOrderIn, _: Admin, rt: RT, session: DB, ctx: Audit
) -> dict[str, Any]:
    import json

    from netmon.infra import credentials as cr
    from netmon.services import audit

    b = await xs.org_binding(session, binding_id)
    members = {int(m.id) for m in await cr.psrp_members(session, b.device_id)}
    if len(set(body.device_ids)) != len(body.device_ids):
        raise validation_error(["body", "device_ids"], "each member once")
    for i, d in enumerate(body.device_ids):
        if d not in members:
            raise validation_error(["body", "device_ids", i], "not a member server")
    row = await xs.org_row(session, b.id)
    before = list(row.server_order or []) if row is not None else []
    await session.execute(
        text(
            "INSERT INTO infra_exchange_orgs (binding_id, server_order) "
            "VALUES (:b, CAST(:o AS jsonb)) ON CONFLICT (binding_id) DO UPDATE "
            "SET server_order = EXCLUDED.server_order"
        ),
        {"b": b.id, "o": json.dumps(list(body.device_ids))},
    )
    dev = await _device(session, b.device_id)
    await audit.record(
        session,
        ctx,
        "infra_exchange.server_order",
        _entity(b, dev.name),
        {"server_order": [before, list(body.device_ids)], "binding_id": [b.id, b.id]},
    )
    await session.commit()
    _changed(rt, b)
    return await xs.one(session, rt, b.id)


@router.put("/api/infra/exchange/{binding_id}/cmdlets")
async def exchange_cmdlets(
    binding_id: int, body: ExchangeCmdletsIn, _: Admin, rt: RT, session: DB, ctx: Audit
) -> dict[str, Any]:
    """Option B per organisation (architecture § IT.11.9). Enabling: the cmdlets toggle ON
    (`409 feature_disabled`), the confirm literal (`422 confirm_required`), a `psrp` credential
    that resolves (`422 no_psrp_credential`); the privilege check runs first (an excess with the
    protection ON → enabled but blocked). Disabling stops PSRP at once (never needs the
    toggle); the cmdlet-fed sensors then read unknown "Management cmdlets are off"."""
    from netmon.infra import credentials as cr
    from netmon.services import audit

    b = await xs.org_binding(session, binding_id)
    bid, did = b.id, b.device_id
    dev = await _device(session, did)
    row = await xs.org_row(session, bid)
    was = bool(row.cmdlets_opt_in) if row is not None else False
    rep = None
    if body.enabled:
        _cmdlets_gate(rt)
        if body.confirm != "enable_cmdlets":
            raise ApiError(
                422,
                "confirm_required",
                "Confirm turning the management cmdlets on",
                [{"loc": ["body", "confirm"], "msg": 'must be "enable_cmdlets"'}],
            )
        if (await cr.resolve_device(session, dev, cr.PSRP)).handle is None:
            raise ApiError(
                422,
                "no_psrp_credential",
                "The organisation has no management cmdlets credential",
                [{"loc": ["body", "enabled"], "msg": "assign a psrp credential first"}],
            )
        if not was:
            rep = await xs.fresh_check(session, rt, dev)  # ends the transaction first
            b = await xs.org_binding(session, bid)
            dev = await _device(session, did)
    if body.enabled == was:
        return await _cmdlets(session, rt, bid)
    out = {"warnings_changed": False}
    if rep is not None:
        out = await xs.apply_report(session, rt, bid, dev, rep)
    now = datetime.now(UTC)
    await session.execute(
        text(
            "INSERT INTO infra_exchange_orgs (binding_id, cmdlets_opt_in, cmdlets_opt_in_by, "
            "cmdlets_opt_in_at) VALUES (:b, :on, :u, :t) ON CONFLICT (binding_id) DO UPDATE SET "
            "cmdlets_opt_in = EXCLUDED.cmdlets_opt_in, cmdlets_opt_in_by = "
            "EXCLUDED.cmdlets_opt_in_by, cmdlets_opt_in_at = EXCLUDED.cmdlets_opt_in_at"
        ),
        {"b": bid, "on": body.enabled, "u": ctx.actor_user_id if body.enabled else None,
         "t": now if body.enabled else None},
    )  # fmt: skip
    await audit.record(
        session,
        ctx,
        "infra_exchange.cmdlets_on" if body.enabled else "infra_exchange.cmdlets_off",
        _entity(b, dev.name),
        {"cmdlets_opt_in": [was, body.enabled], "binding_id": [bid, bid]},
    )
    await session.commit()
    b = await xs.org_binding(session, bid)
    _changed(rt, b, mark=bool(out["warnings_changed"]))
    rt.config_changed("binding", bid, "updated")  # the option-B queries appear / go unknown
    return await _cmdlets(session, rt, bid)


async def _cmdlets(session: Any, rt: Any, binding_id: int) -> dict[str, Any]:
    out: dict[str, Any] = (await xs.one(session, rt, binding_id))["cmdlets"]
    return out


@router.post("/api/infra/exchange/{binding_id}/privileges/check")
async def exchange_check(binding_id: int, _: Admin, rt: RT, session: DB) -> dict[str, Any]:
    _cmdlets_gate(rt)
    b = await xs.org_binding(session, binding_id)
    bid, did = b.id, b.device_id
    dev = await _device(session, did)
    rep = await xs.fresh_check(session, rt, dev)
    dev = await _device(session, did)
    out = await xs.apply_report(session, rt, bid, dev, rep)
    await session.commit()
    b = await xs.org_binding(session, bid)
    _changed(rt, b, mark=bool(out["warnings_changed"]), run=True)
    return await _cmdlets(session, rt, bid)


@router.post("/api/infra/exchange/{binding_id}/privileges/accept")
async def exchange_accept(
    binding_id: int, body: ExchangeAcceptIn, _: Admin, rt: RT, session: DB, ctx: Audit
) -> dict[str, Any]:
    from netmon.infra.privileges import store
    from netmon.services import audit

    _cmdlets_gate(rt)
    b = await xs.org_binding(session, binding_id)
    src = await store.source_row(session, xs.src(), b.id)
    if src is None or src.privilege_state != "excess":
        raise ApiError(409, "conflict", "The cmdlet account has no excess commands to accept")
    if body.digest != src.privileges_digest:
        raise ApiError(
            409,
            "privileges_changed",
            "The privileges changed since they were shown: review them again",
            [{"digest": src.privileges_digest}],
        )
    await session.execute(
        text(
            "UPDATE infra_exchange_orgs SET risk_accepted_digest = :d, risk_accepted_at = :t, "
            "risk_accepted_by = :u WHERE binding_id = :b"
        ),
        {"d": body.digest, "t": datetime.now(UTC), "u": ctx.actor_user_id, "b": b.id},
    )
    dev = await _device(session, b.device_id)
    await audit.record(
        session,
        ctx,
        "infra_exchange.risk_accept",
        _entity(b, dev.name),
        {
            "privileges": [None, pstate.excess_ids({"excess": src.privileges_excess})],
            "digest": [None, body.digest],
            "binding_id": [None, b.id],
        },
    )
    await session.commit()
    _changed(rt, b, mark=True, run=True)
    return await _cmdlets(session, rt, b.id)


@router.delete("/api/infra/exchange/{binding_id}/privileges/accept")
async def exchange_withdraw(
    binding_id: int, _: Admin, rt: RT, session: DB, ctx: Audit
) -> dict[str, Any]:
    from netmon.infra.privileges import store
    from netmon.services import audit
    from netmon.services import settings as settings_svc

    _cmdlets_gate(rt)
    b = await xs.org_binding(session, binding_id)
    # lock order as the writer's: the collection state, then the source row (no deadlock)
    await store.lock_collection_state(session, b.device_id, xs.src().source)
    src = await store.source_row(session, xs.src(), b.id)
    if src is not None and src.risk_accepted_digest is not None:
        await session.execute(
            text(
                "UPDATE infra_exchange_orgs SET risk_accepted_digest = NULL, "
                "risk_accepted_at = NULL, risk_accepted_by = NULL WHERE binding_id = :b"
            ),
            {"b": b.id},
        )
        dev = await _device(session, b.device_id)
        await audit.record(
            session,
            ctx,
            "infra_exchange.risk_withdraw",
            _entity(b, dev.name),
            {"digest": [src.risk_accepted_digest, None], "binding_id": [b.id, b.id]},
        )
        protection = bool(await settings_svc.get(session, xs.src().protection_key))
        rep = {"state": src.privilege_state, "digest": src.privileges_digest,
               "excess": src.privileges_excess or []}  # fmt: skip
        if pstate.blocking(rep, None, protection):  # blocked again at once
            await session.execute(
                text(
                    "UPDATE infra_collection_state SET state = 'blocked', error_step = "
                    "'privileges', error_class = 'excess_privileges', error = :e "
                    "WHERE device_id = :d AND source = 'psrp'"
                ),
                {"e": pstate.blocked_message(xs.src(), rep)[:300], "d": b.device_id},
            )
        await session.commit()
        _changed(rt, b, mark=True)
    return await _cmdlets(session, rt, b.id)
