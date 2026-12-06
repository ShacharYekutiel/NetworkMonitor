"""[1.8.1] Dashboard: `problem_count` is the exact number behind the capped problem list."""

from __future__ import annotations

from typing import Any

import httpx
from sqlalchemy import text

from tests.conftest import make_device, make_sensor, requires_db


@requires_db
async def test_problem_count_is_not_capped(rt: Any, admin: httpx.AsyncClient) -> None:
    """The owner's round: 155 sensors down, the headline said "20 need attention"."""
    d0 = (await admin.get("/api/dashboard")).json()
    assert d0["problem_count"] == 0 and d0["problem_sensors"] == []
    devs = [await make_device(admin, name=f"d{i}", host=f"198.51.100.{i + 1}") for i in range(2)]
    ids: list[int] = []
    for i in range(30):
        ids.append((await make_sensor(admin, devs[i % 2]["id"], "ping", name=f"p{i}"))["id"])
    down, warning, acked, up = ids[:15], ids[15:25], ids[25:28], ids[28:]
    async with rt.sessionmaker() as s:
        await s.execute(text("UPDATE sensors SET status = 'down' WHERE id = ANY(:i)"), {"i": down})
        await s.execute(
            text("UPDATE sensors SET status = 'warning' WHERE id = ANY(:i)"), {"i": warning}
        )
        await s.execute(
            text(
                "UPDATE sensors SET status = 'down', ack_at = now(), ack_by = 'admin',"
                " ack_status = 'down' WHERE id = ANY(:i)"
            ),
            {"i": acked},
        )
        await s.execute(text("UPDATE sensors SET status = 'up' WHERE id = ANY(:i)"), {"i": up})
        await s.commit()
    d = (await admin.get("/api/dashboard")).json()
    assert d["problem_count"] == 25  # down + warning, not acknowledged; no limit
    assert len(d["problem_sensors"]) == 20  # the list keeps its limit
    assert {x["id"] for x in d["problem_sensors"]} <= set(down) | set(warning)
    assert d["acknowledged_count"] == 3
