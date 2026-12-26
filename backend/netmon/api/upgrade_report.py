"""[1.11] `GET /api/upgrade-report`: the report of the upgrade to 1.11 (links created, template
sensors left standalone, paused links, protection exceptions). Admin only; read-only."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from netmon.api.deps import DB, require_admin
from netmon.api.errors import not_found
from netmon.links import report

router = APIRouter(dependencies=[Depends(require_admin)])


@router.get("/api/upgrade-report")
async def get_upgrade_report(session: DB) -> dict[str, Any]:
    got = await report.load(session)
    if got is None:
        raise not_found("Upgrade report")
    return got
