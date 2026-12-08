"""[infra-S2] S2-07 `/api/infra/storage/...` (api.md § [infra-S2] Endpoints): the storage sources
(`StorageSource`, viewer) and their privilege state (check / accept / withdraw, admin). Every
route answers `409 feature_disabled` (`details: [{"feature": "infra_storage"}]`) while the
feature is OFF, before any validation (router dependency, the S1 gate lesson); a `{binding_id}`
that is not a `netapp_ontap` binding is `422 not_storage_binding`."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy import text

from netmon.api.deps import DB, RT, Admin, Audit, Viewer
from netmon.api.errors import ApiError
from netmon.infra.privileges import state as pstate
from netmon.infra.privileges import store
from netmon.infra.storage import require_storage
from netmon.infra.storage import sources as st
from netmon.schemas.infra_storage import StorageAcceptIn


async def storage_gate(_: Viewer, rt: RT) -> None:
    require_storage(rt)


router = APIRouter(dependencies=[Depends(storage_gate)])


def _entity(b: Any, name: str) -> Any:
    from netmon.services import audit

    return audit.entity("device", b.device_id, name, device_id=b.device_id)


async def _device_name(session: Any, device_id: int) -> str:
    return str(
        (
            await session.execute(text("SELECT name FROM devices WHERE id = :d"), {"d": device_id})
        ).scalar_one_or_none()
        or ""
    )


def _changed(rt: Any, b: Any, mark: bool = True, run: bool = False) -> None:
    """After the commit: one `config.changed` frame for the source (admins), the device frame
    when its warning mark may have changed, and the collection at once when asked."""
    coll = getattr(rt, "infra_collector", None)
    if run and coll is not None:
        coll.force_privilege_check(b.device_id, pstate.STORAGE.source)
    if mark:
        rt.config_changed("device", b.device_id, "updated")
    rt.hub.broadcast(
        "config.changed",
        {"entity": "infra_storage_source", "id": b.id, "action": "updated"},
        admin_only=True,
    )


@router.get("/api/infra/storage")
async def storage_list(user: Viewer, rt: RT, session: DB) -> dict[str, Any]:
    """Every `netapp_ontap` binding (every device is visible to every user today);
    `privileges.excess` only for admins."""
    from netmon.models.infra import TemplateBinding

    ids = list(
        (
            await session.execute(
                text("SELECT id FROM template_bindings WHERE template_id = ANY(:t) ORDER BY id"),
                {"t": list(st.TEMPLATES)},
            )
        ).scalars()
    )
    out = []
    for bid in ids:
        b = await session.get(TemplateBinding, bid)
        if b is not None:
            out.append(await st.source_out(session, rt, b, admin=user.role == "admin"))
    return {"items": out}


@router.get("/api/infra/storage/{binding_id}")
async def storage_get(binding_id: int, user: Viewer, rt: RT, session: DB) -> dict[str, Any]:
    b = await st.storage_binding(session, binding_id)
    return await st.source_out(session, rt, b, admin=user.role == "admin")


@router.post("/api/infra/storage/{binding_id}/privileges/check")
async def storage_check(binding_id: int, _: Admin, rt: RT, session: DB) -> dict[str, Any]:
    """A fresh check now (its own short session: login, the privilege GETs, logout); the
    acceptance is not changed; the result may block or unblock per the rules."""
    from netmon.infra import credentials as cr
    from netmon.infra import kinds
    from netmon.infra.collector.interface import CollectFailure, DeviceRef
    from netmon.infra.privileges import check
    from netmon.models import Device

    b = await st.storage_binding(session, binding_id)
    dev = await session.get(Device, b.device_id)
    spec = kinds.get("rest_get")
    if spec is None:
        raise ApiError(502, "storage_api_error", "The storage collector is not available")
    res = await cr.resolve_device(session, dev, cr.STORAGE_API)
    secret = await cr.open_handle(session, res.handle) if res.handle is not None else None
    ref = DeviceRef(dev.id, dev.name, dev.host, dev.infra_kind)
    who = SimpleNamespace(id=dev.id, name=dev.name)
    bid, template_id = b.id, b.template_id
    await session.rollback()  # no transaction open while the array answers
    sess = spec.session_factory()
    try:
        await sess.open(ref, secret)
        rep, _ran = await check.maybe_check(sess, True, 0.0)
    except CollectFailure as exc:
        raise ApiError(
            502, "storage_api_error", f"Storage check failed at {exc.step}: {exc}"
        ) from None
    finally:
        await sess.close()
    out = await st.apply_report(session, rt, bid, template_id, who, rep or {})
    await session.commit()
    b = await st.storage_binding(session, bid)
    _changed(rt, b, mark=bool(out["warnings_changed"]), run=True)
    return await st.source_out(session, rt, b)


@router.post("/api/infra/storage/{binding_id}/privileges/accept")
async def storage_accept(
    binding_id: int, body: StorageAcceptIn, _: Admin, rt: RT, session: DB, ctx: Audit
) -> dict[str, Any]:
    from netmon.services import audit

    b = await st.storage_binding(session, binding_id)
    src = await store.source_row(session, pstate.STORAGE, b.id)
    if src is None or src.privilege_state != "excess":
        raise ApiError(409, "conflict", "The account has no rights beyond read to accept")
    if body.digest != src.privileges_digest:
        raise ApiError(
            409,
            "privileges_changed",
            "The privileges changed since they were shown: review them again",
            [{"digest": src.privileges_digest}],
        )
    await session.execute(
        text(
            "UPDATE infra_storage_sources SET risk_accepted_digest = :d, risk_accepted_at = :t, "
            "risk_accepted_by = :u WHERE binding_id = :b"
        ),
        {"d": body.digest, "t": datetime.now(UTC), "u": ctx.actor_user_id, "b": b.id},
    )
    await audit.record(
        session,
        ctx,
        "infra_storage.risk_accept",
        _entity(b, await _device_name(session, b.device_id)),
        {
            "privileges": [None, pstate.excess_ids({"excess": src.privileges_excess})],
            "digest": [None, body.digest],
            "binding_id": [None, b.id],
        },
    )
    await session.commit()
    _changed(rt, b, run=True)  # collection starts at once
    return await st.source_out(session, rt, b)


@router.delete("/api/infra/storage/{binding_id}/privileges/accept")
async def storage_withdraw(
    binding_id: int, _: Admin, rt: RT, session: DB, ctx: Audit
) -> dict[str, Any]:
    from netmon.services import audit
    from netmon.services import settings as settings_svc

    b = await st.storage_binding(session, binding_id)
    # lock order as the writer's: the collection state, then the source row (no deadlock)
    await store.lock_collection_state(session, b.device_id, pstate.STORAGE.source)
    src = await store.source_row(session, pstate.STORAGE, b.id)
    if src is not None and src.risk_accepted_digest is not None:
        await session.execute(
            text(
                "UPDATE infra_storage_sources SET risk_accepted_digest = NULL, "
                "risk_accepted_at = NULL, risk_accepted_by = NULL WHERE binding_id = :b"
            ),
            {"b": b.id},
        )
        await audit.record(
            session,
            ctx,
            "infra_storage.risk_withdraw",
            _entity(b, await _device_name(session, b.device_id)),
            {"digest": [src.risk_accepted_digest, None], "binding_id": [b.id, b.id]},
        )
        protection = bool(await settings_svc.get(session, pstate.STORAGE.protection_key))
        rep = {"state": src.privilege_state, "digest": src.privileges_digest,
               "excess": src.privileges_excess or []}  # fmt: skip
        if pstate.blocking(rep, None, protection):  # blocked again at once
            await session.execute(
                text(
                    "UPDATE infra_collection_state SET state = 'blocked', error_step = "
                    "'privileges', error_class = 'excess_privileges', error = :e "
                    "WHERE device_id = :d AND source = 'storage_api'"
                ),
                {"e": pstate.blocked_message(pstate.STORAGE, rep)[:300], "d": b.device_id},
            )
        await session.commit()
        _changed(rt, b)
    return await st.source_out(session, rt, b)
