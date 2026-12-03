"""[infra-S1] `/api/infra/vsphere/...` (api.md § [infra-S1] Endpoints). Shared by route group:
privileges (B2, S1-09) here; hosts (B2, S1-10), conditions and the GET routes (B1, S1-11 /
S1-14) and promotion rules (B2, S1-13) append their own blocks. Every route answers
`409 feature_disabled` (`details: [{"feature": "infra_virtualization"}]`) while the feature is
OFF; a `{binding_id}` that is not a vCenter / standalone ESXi binding is `422
not_vsphere_binding`."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Literal

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text

from netmon.api.deps import DB, RT, Admin, Audit
from netmon.api.errors import ApiError, validation_error
from netmon.infra.inventory import sources

router = APIRouter()


# ---------------------------------------------------------------- privileges (S1-09)
class AcceptIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    confirm: str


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


def _collector(rt: Any) -> Any:
    return getattr(rt, "infra_collector", None)


@router.post("/api/infra/vsphere/{binding_id}/privileges/check")
async def privileges_check(binding_id: int, _: Admin, rt: RT, session: DB) -> dict[str, Any]:
    """A fresh check now (its own short session: login, check, logout); the acceptance is not
    changed; the result may block or unblock per the rules."""
    from netmon.infra import credentials as cr
    from netmon.infra.collector.interface import CollectFailure, DeviceRef
    from netmon.infra.vsphere import client, privileges
    from netmon.infra.vsphere.session import VsphereSession
    from netmon.models import Device
    from netmon.services import settings as settings_svc

    sources.require_vsphere(rt)
    b = await sources.vsphere_binding(session, binding_id)
    dev = await session.get(Device, b.device_id)
    if not client.installed():
        raise ApiError(502, "vsphere_error", "vSphere collector not installed")
    res = await cr.resolve_device(session, dev, cr.VSPHERE)
    secret = await cr.open_handle(session, res.handle) if res.handle is not None else None
    batch = int(await settings_svc.get(session, "infra_vsphere_privilege_batch"))
    ref = DeviceRef(dev.id, dev.name, dev.host, dev.infra_kind)
    who = SimpleNamespace(id=dev.id, name=dev.name)
    bid = b.id
    await session.rollback()  # no transaction open while the vCenter answers
    sess = VsphereSession()
    try:
        await sess.open(ref, secret)
        rep = await privileges.check(sess, batch)
    except CollectFailure as exc:
        raise ApiError(502, "vsphere_error", f"vSphere check failed at {exc.step}: {exc}") from None
    finally:
        await sess.close()
    out = await sources.apply_report(session, rt, bid, who, rep)
    await session.commit()
    b = await sources.vsphere_binding(session, bid)
    coll = _collector(rt)
    if coll is not None:
        coll.force_privilege_check(b.device_id)
    if out["warnings_changed"]:
        rt.config_changed("device", b.device_id, "updated")
    rt.hub.broadcast(
        "config.changed",
        {"entity": "infra_vsphere_source", "id": b.id, "action": "updated"},
        admin_only=True,
    )
    return await sources.vsphere_source_out(session, rt, b)


@router.post("/api/infra/vsphere/{binding_id}/privileges/accept")
async def privileges_accept(
    binding_id: int, body: AcceptIn, _: Admin, rt: RT, session: DB, ctx: Audit
) -> dict[str, Any]:
    from datetime import UTC, datetime

    from netmon.services import audit

    sources.require_vsphere(rt)
    if body.confirm != "accept_risk":
        raise validation_error(["body", "confirm"], 'must be "accept_risk"')
    b = await sources.vsphere_binding(session, binding_id)
    src = await sources.source_row(session, b.id)
    if src is None or src.privilege_state != "excess":
        raise ApiError(409, "conflict", "The account has no privileges beyond read to accept")
    if body.digest != src.privileges_digest:
        raise ApiError(
            409,
            "privileges_changed",
            "The privileges changed since they were shown: review them again",
            [{"digest": src.privileges_digest}],
        )
    await session.execute(
        text(
            "UPDATE infra_vsphere_sources SET risk_accepted_digest = :d, risk_accepted_at = :t, "
            "risk_accepted_by = :u WHERE binding_id = :b"
        ),
        {"d": body.digest, "t": datetime.now(UTC), "u": ctx.actor_user_id, "b": b.id},
    )
    ids = sorted(str(e.get("privilege")) for e in src.privileges_excess or [])
    await audit.record(
        session,
        ctx,
        "infra_vsphere.risk_accept",
        _entity(b, await _device_name(session, b.device_id)),
        {"privileges": [None, ids], "digest": [None, body.digest], "binding_id": [None, b.id]},
    )
    await session.commit()
    await _after_risk(rt, b)
    return await sources.vsphere_source_out(session, rt, b)


@router.delete("/api/infra/vsphere/{binding_id}/privileges/accept")
async def privileges_withdraw(
    binding_id: int, _: Admin, rt: RT, session: DB, ctx: Audit
) -> dict[str, Any]:
    from netmon.infra.vsphere import privileges
    from netmon.services import audit
    from netmon.services import settings as settings_svc

    sources.require_vsphere(rt)
    b = await sources.vsphere_binding(session, binding_id)
    src = await sources.source_row(session, b.id)
    if src is not None and src.risk_accepted_digest is not None:
        await session.execute(
            text(
                "UPDATE infra_vsphere_sources SET risk_accepted_digest = NULL, "
                "risk_accepted_at = NULL, risk_accepted_by = NULL WHERE binding_id = :b"
            ),
            {"b": b.id},
        )
        await audit.record(
            session,
            ctx,
            "infra_vsphere.risk_withdraw",
            _entity(b, await _device_name(session, b.device_id)),
            {"digest": [src.risk_accepted_digest, None], "binding_id": [b.id, b.id]},
        )
        protection = bool(await settings_svc.get(session, "infra_vsphere_block_excess_privileges"))
        rep = {"state": src.privilege_state, "digest": src.privileges_digest,
               "excess": src.privileges_excess or []}  # fmt: skip
        if privileges.blocking(rep, None, protection):  # blocked again at once
            await session.execute(
                text(
                    "UPDATE infra_collection_state SET state = 'blocked', error_step = "
                    "'privileges', error_class = 'excess_privileges', error = :e "
                    "WHERE device_id = :d AND source = 'vsphere'"
                ),
                {"e": privileges.blocked_message(rep)[:300], "d": b.device_id},
            )
        await session.commit()
        await _after_risk(rt, b, run=False)
    return await sources.vsphere_source_out(session, rt, b)


async def _after_risk(rt: Any, b: Any, run: bool = True) -> None:
    coll = _collector(rt)
    if run and coll is not None:
        coll.force_privilege_check(b.device_id)  # collection starts at once (run_soon)
    rt.config_changed("device", b.device_id, "updated")  # the warning mark changed
    rt.hub.broadcast(
        "config.changed",
        {"entity": "infra_vsphere_source", "id": b.id, "action": "updated"},
        admin_only=True,
    )


# ---------------------------------------------------------------- hosts (S1-10)
class HostsConfirmIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    group_id: int
    auto_add: bool = True
    overrides: dict[str, Literal["link", "create", "skip"]] | None = None


@router.get("/api/infra/vsphere/{binding_id}/hosts/preview")
async def hosts_preview(binding_id: int, _: Admin, rt: RT, session: DB) -> dict[str, Any]:
    from netmon.infra.inventory import hosts

    sources.require_vsphere(rt)
    b = await sources.vsphere_binding(session, binding_id)
    return (await hosts.preview(session, b.id)).out()


@router.post("/api/infra/vsphere/{binding_id}/hosts/confirm")
async def hosts_confirm(
    binding_id: int, body: HostsConfirmIn, _: Admin, rt: RT, session: DB, ctx: Audit
) -> dict[str, Any]:
    from netmon.infra.inventory import hosts
    from netmon.models import Group

    sources.require_vsphere(rt)
    b = await sources.vsphere_binding(session, binding_id)
    if await session.get(Group, body.group_id) is None:
        raise validation_error(["body", "group_id"], "group does not exist")
    plan = await hosts.preview(session, b.id)
    by_ref = {i.ref: i for i in plan.items}
    for ref, how in (body.overrides or {}).items():
        item = by_ref.get(ref)
        if item is None:
            raise validation_error(["body", "overrides", ref], "not a host of this vCenter")
        if how == "link" and (item.match is None or item.ambiguous):
            raise validation_error(["body", "overrides", ref], "no unique matching device to link")
    bid = b.id
    await session.rollback()
    res = await hosts.apply(
        rt.sessionmaker,
        rt,
        bid,
        group_id=body.group_id,
        overrides=body.overrides,
        ctx=ctx,
        auto_add=body.auto_add,
    )
    b = await sources.vsphere_binding(session, bid)
    return {
        "created": len(res.created),
        "linked": len(res.linked),
        "skipped": res.skipped,
        "over_cap": res.over_cap,
        "source": await sources.vsphere_source_out(session, rt, b),
    }
