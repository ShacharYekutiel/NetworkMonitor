"""[idea-S4] Connection health (api.md "[idea-S4] Connection health"): `GET /api/connection-health`
(viewer), feature `connection_health` (OFF by default: `409 feature_disabled`). Read only: what is
stored about every connection to the outside; nothing is tested or changed here."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from netmon.api.deps import DB, RT, Viewer
from netmon.services import connhealth
from netmon.services.features import feature_disabled

router = APIRouter(dependencies=[Depends(feature_disabled("connection_health"))])


@router.get("/api/connection-health")
async def connection_health(_: Viewer, rt: RT, session: DB) -> dict[str, Any]:
    return await connhealth.overview(rt, session)
