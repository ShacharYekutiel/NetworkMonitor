"""[idea-S2] One Find for the whole system (api.md "[idea-S2] Find across the system").

`GET /api/search/objects?q=` (viewer): an IP address or a name -> the matching devices, vCenter
VMs / ESXi hosts, Windows servers and AWS inventory rows, each part under its own feature. While
no infrastructure is in use ([1.11 stage D]: no area toggle any more, `infra_in_use`) and
`cloud_inventory` is OFF: `409 feature_disabled` (the Find page then searches MAC / IP exactly as
before). Read only: the stored inventory, never a monitored system."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Query

from netmon.api.deps import DB, RT, Viewer
from netmon.api.errors import validation_error
from netmon.infra.bindings.service import setting
from netmon.services import find
from netmon.services.features import feature_error

router = APIRouter()


@router.get("/api/search/objects")
async def search_objects(
    _: Viewer,
    rt: RT,
    session: DB,
    q: Annotated[str, Query(max_length=find.Q_MAX)],
    limit: Annotated[int, Query(ge=1)] = find.LIMIT_DEFAULT,
) -> dict[str, Any]:
    if not await find.enabled(rt, session):
        raise feature_error("cloud_inventory")
    ip, s = find.parse(q)
    if ip is None and len(s) < find.Q_MIN:
        raise validation_error(
            ["query", "q"], f"at least {find.Q_MIN} characters, or an IP address"
        )
    cap = await setting(session, "infra_view_max_rows")  # no fixed ceiling: the setting's
    if limit > cap:
        raise validation_error(["query", "limit"], f"at most {cap} (infra_view_max_rows)")
    return await find.search(session, rt, q, limit)
