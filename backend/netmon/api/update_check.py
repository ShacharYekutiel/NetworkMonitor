"""[1.10.0] Owner item 8: `GET /api/update-check` (admin; api.md § [update-check]).

Reads only what is stored: this endpoint never reaches out (the check runs on its own schedule
while the setting is ON, netmon.services.update_check)."""

from __future__ import annotations

from fastapi import APIRouter

from netmon.api.deps import DB, RT, Admin
from netmon.services import update_check as svc
from netmon.services.preferences import clean as prefs_clean

router = APIRouter()


@router.get("/api/update-check")
async def get_update_check(user: Admin, rt: RT, session: DB) -> dict:
    values = await svc.load_values(session)
    state = await svc.load_state(session)
    dismissed = prefs_clean(getattr(user, "preferences", None)).get("update.dismissed")
    return svc.status_out(values, state, dismissed, rt.clock.now())
