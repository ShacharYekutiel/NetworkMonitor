from __future__ import annotations

from fastapi import APIRouter

from netmon.api.deps import DB, RT, Viewer
from netmon.dashboards.data.principal import Principal
from netmon.services import home_dashboard

router = APIRouter()


@router.get("/api/dashboard")
async def dashboard(user: Viewer, rt: RT, session: DB) -> dict:
    # [dash-D1] the body lives in services/home_dashboard.py (shared with the dashboards' scoped
    # blocks and the kiosk); the response is unchanged (golden: tests/test_dash_home_golden.py)
    return await home_dashboard.build(session, rt, Principal.for_user(user))
