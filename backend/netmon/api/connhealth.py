"""[idea-S4] Connection health (api.md "[idea-S4] Connection health"): `GET /api/connection-health`
(viewer). No toggle of its own: on while any infra area or `cloud_inventory` is ON (as Find across
the system); all OFF -> `409 feature_disabled` like the other gated routes. Read only: what is
stored about every connection to the outside; nothing is tested or changed here."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from netmon.api.deps import DB, RT, Viewer
from netmon.infra.bindings.service import infra_used
from netmon.services import connhealth
from netmon.services.features import feature_error

router = APIRouter()


@router.get("/api/connection-health")
async def connection_health(_: Viewer, rt: RT, session: DB) -> dict[str, Any]:
    # [1.11 stage D] infrastructure in use (no area toggle any more) or cloud_inventory ON
    if not (rt.features.enabled("cloud_inventory") or await infra_used(rt, session)):
        raise feature_error("cloud_inventory")
    return await connhealth.overview(rt, session)
