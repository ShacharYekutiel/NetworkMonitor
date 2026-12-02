"""[dash-D1] Dashboard storage.

D1-B1: the start-up re-sync of the Overview row from the code constant. CRUD, revisions,
duplicate and transfer follow in D1-B3.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from netmon.dashboards.builtin import OVERVIEW, OVERVIEW_KEY, OVERVIEW_NAME

log = logging.getLogger("netmon.dashboards")


async def sync_overview(session: AsyncSession) -> str:
    """Make the Overview row follow `builtin.OVERVIEW`: only `definition` and `revision` change
    (`revision` + 1, only when the definition differs). The row is inserted when absent (the
    migration inserts it; an absent row means it was removed outside the API).
    Returns "inserted", "updated" or "unchanged". The caller commits."""
    row = (
        await session.execute(
            text("SELECT id, definition FROM dashboards WHERE builtin_key = :k FOR UPDATE"),
            {"k": OVERVIEW_KEY},
        )
    ).first()
    payload = json.dumps(OVERVIEW)
    if row is None:
        await session.execute(
            text(
                "INSERT INTO dashboards (name, builtin_key, definition) "
                "VALUES (:n, :k, CAST(:d AS jsonb)) ON CONFLICT (builtin_key) DO NOTHING"
            ),
            {"n": OVERVIEW_NAME, "k": OVERVIEW_KEY, "d": payload},
        )
        return "inserted"
    stored: Any = row.definition
    if stored == OVERVIEW:
        return "unchanged"
    await session.execute(
        text(
            "UPDATE dashboards SET definition = CAST(:d AS jsonb), revision = revision + 1, "
            "updated_at = now() WHERE id = :id"
        ),
        {"d": payload, "id": row.id},
    )
    return "updated"


async def sync_overview_at_start(rt: Any) -> None:
    """Runtime start: re-sync the Overview (never fails the start)."""
    try:
        async with rt.sessionmaker() as session:
            result = await sync_overview(session)
            await session.commit()
        if result != "unchanged":
            log.info("Overview dashboard %s from the code definition", result)
    except Exception:  # noqa: BLE001 - the server always starts
        log.exception("Re-syncing the Overview dashboard failed")
