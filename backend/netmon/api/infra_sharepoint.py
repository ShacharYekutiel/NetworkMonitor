"""[infra-S7] S7-08 `/api/infra/sharepoint/{binding_id}/members...` (api.md § [infra-S7]
Endpoints, § [1.11 stage D]): the members preview / confirm / remove (admin).

[1.11 stage D] owner H1: the farm list and card routes are removed; the members routes set up
collection, so they stay; no area toggle gates them any more. A `{binding_id}` that is not a
`sharepoint_farm` binding → `422 not_sharepoint_binding`. Audit values carry ids, counts and
server names only (NL-3); one `config.changed` `{"entity": "infra_sharepoint_farm", "id",
"action"}` frame per change. Nothing here contacts a server."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy import text

from netmon.api.deps import DB, RT, Admin, Audit, Viewer
from netmon.infra.sharepoint import card
from netmon.infra.sharepoint import farm as spfarm
from netmon.schemas.infra_sharepoint import SharePointMembersIn


async def sharepoint_gate(_: Viewer, rt: RT) -> None:
    from netmon.infra.bindings.service import require_feature

    require_feature(rt, card.AREA_FEATURE)


router = APIRouter(dependencies=[Depends(sharepoint_gate)])


def _entity(b: Any, name: str) -> Any:
    from netmon.services import audit

    return audit.entity("device", b.device_id, name, device_id=b.device_id)


async def _device(session: Any, device_id: int) -> Any:
    from netmon.models import Device

    return await session.get(Device, device_id)


@router.get("/api/infra/sharepoint/{binding_id}/members/preview")
async def sharepoint_members_preview(
    binding_id: int,
    _: Admin,
    session: DB,
    add_by_name: Annotated[list[str] | None, Query(max_length=50)] = None,
) -> dict[str, Any]:
    """From the **stored** `setup` rows (same farm id), matched to today's devices, plus the
    typed names — no remote call. [1.11 stage D] `members`: the farm's confirmed members (the
    `items` are the servers that are not members yet)."""
    b = await card.farm_binding(session, binding_id)
    return {
        "items": await spfarm.members_preview(session, b.id, b.device_id, add_by_name),
        "members": await spfarm.member_rows(session, b.id, b.device_id),
    }


@router.post("/api/infra/sharepoint/{binding_id}/members")
async def sharepoint_members(
    binding_id: int, body: SharePointMembersIn, user: Admin, rt: RT, session: DB, ctx: Audit
) -> dict[str, Any]:
    """The admin's choices for the servers of the current preview (the stored rows and the
    typed `add_by_name`); `422 unknown_server` otherwise, nothing written."""
    from netmon.infra.exchange.org import create_group_ids
    from netmon.services import audit

    b = await card.farm_binding(session, binding_id, create_group_ids(body.items))
    bid, did = b.id, b.device_id
    dev = await _device(session, did)
    current = await spfarm.members_preview(session, bid, did, body.add_by_name)
    lang = user.language if user.language in ("en", "he") else "en"
    counts = await spfarm.confirm(session, rt, b, dev, current, body.items, lang)
    await audit.record(
        session,
        ctx,
        "infra_sharepoint.members",
        _entity(b, dev.name),
        {k: [None, v] for k, v in counts.items()} | {"binding_id": [None, bid]},
    )
    await session.commit()
    from netmon.infra.bindings import service as svc  # [infra-S6] the bindings it created

    svc.first_run(rt, svc.take_new_bindings(session))
    rt.config_changed("device", did, "updated")
    card.frame(rt, bid)
    return counts


@router.delete("/api/infra/sharepoint/{binding_id}/members/{device_id}", status_code=204)
async def sharepoint_member_remove(
    binding_id: int, device_id: int, _: Admin, rt: RT, session: DB, ctx: Audit
) -> Response:
    """Removes the `member_of` row only (never the device or its bindings); the device's open
    notices of this farm leave the list."""
    import json

    from netmon.api.errors import not_found
    from netmon.services import audit

    b = await card.farm_binding(session, binding_id)
    bid, did = b.id, b.device_id
    member = (
        await session.execute(
            text(
                "SELECT d.name FROM infra_relations r JOIN devices d ON d.id = r.from_device_id "
                "WHERE r.binding_id = :b AND r.to_device_id = :o AND r.from_device_id = :m "
                "AND r.kind = 'member_of' AND r.source = 'winrm'"
            ),
            {"b": bid, "o": did, "m": device_id},
        )
    ).first()
    if member is None:
        raise not_found("Member")
    await session.execute(
        text(
            "DELETE FROM infra_relations WHERE binding_id = :b AND to_device_id = :o "
            "AND from_device_id = :m AND kind = 'member_of' AND source = 'winrm'"
        ),
        {"b": bid, "o": did, "m": device_id},
    )
    row = await spfarm.farm_row(session, bid)
    if row is not None:
        keep = [n for n in row.member_notices or [] if n.get("device_id") != device_id]
        await session.execute(
            text(
                "UPDATE infra_sharepoint_farms SET member_notices = CAST(:n AS jsonb) "
                "WHERE binding_id = :b"
            ),
            {"b": bid, "n": json.dumps(keep)},
        )
    dev = await _device(session, did)
    await audit.record(
        session,
        ctx,
        "infra_sharepoint.member_remove",
        _entity(b, dev.name),
        {"binding_id": [bid, bid], "member": [member.name, None]},
    )
    await session.commit()
    rt.config_changed("device", did, "updated")
    rt.config_changed("device", device_id, "updated")
    card.frame(rt, bid)
    return Response(status_code=204)
