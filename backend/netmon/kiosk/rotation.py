"""[dash-D1] Kiosk rotation: the dashboards a kiosk screen shows (api.md § [dash-D1] Kiosk
screens; data-model § `kiosk_screen_dashboards`).

- `screen_dashboards` / `rotation_of`: the stored rotation rows (in `position` order; a deleted
  dashboard has cascaded out).
- `write_rotation`: replaces a screen's list (positions 0..n-1).
- `rotation_view`: the `rotation` and `dashboard` keys of `KioskView` for `?step=n` — the
  dashboard of step `n mod count`, computed with the **kiosk principal** (the screen's scope,
  addresses hidden unless `show_addresses`, variables at their defaults, blocks with controls
  rendering nothing).

No rotation rows, or the feature `dashboards` OFF, means today's fixed widgets.
"""

from __future__ import annotations

import re
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

FIXED_KEYS = ("summary", "down_devices", "problems", "recent_alerts", "group_tiles", "map")


DISPLAYS = ("fit", "scroll")
VIEWPORT_MIN, VIEWPORT_MAX = 100, 20000  # CSS pixels (the column CHECK)
_VIEWPORT = re.compile(r"^(\d{3,5})x(\d{3,5})$")


def parse_viewport(q: str | None) -> tuple[int, int] | None:
    """`"1920x1080"` -> (1920, 1080); anything else (or out of range) -> None."""
    m = _VIEWPORT.match(q or "")
    if m is None:
        return None
    w, h = int(m.group(1)), int(m.group(2))
    ok = all(VIEWPORT_MIN <= v <= VIEWPORT_MAX for v in (w, h))
    return (w, h) if ok else None


def viewport_out(r: Any) -> dict[str, int] | None:
    """`KioskScreen.viewport` / the editor's screen size: null until the kiosk reported one."""
    if r.viewport_w is None or r.viewport_h is None:
        return None
    return {"w": r.viewport_w, "h": r.viewport_h}


async def rotation_of(session: AsyncSession, screen_ids: list[int]) -> dict[int, list[Any]]:
    """screen id -> its rotation rows (dashboard_id, name, dwell_s, revision, definition)."""
    if not screen_ids:
        return {}
    rows = await session.execute(
        text(
            "SELECT r.screen_id, r.position, r.dashboard_id, r.dwell_s, d.name, d.revision, "
            "d.definition FROM kiosk_screen_dashboards r JOIN dashboards d "
            "ON d.id = r.dashboard_id WHERE r.screen_id = ANY(:s) ORDER BY r.screen_id, r.position"
        ),
        {"s": screen_ids},
    )
    out: dict[int, list[Any]] = {}
    for r in rows:
        out.setdefault(r.screen_id, []).append(r)
    return out


def dashboards_out(rows: list[Any]) -> list[dict[str, Any]]:
    """`KioskScreen.dashboards`."""
    return [
        {"dashboard_id": r.dashboard_id, "name": r.name, "dwell_s": r.dwell_s, "exists": True}
        for r in rows
    ]


async def write_rotation(
    session: AsyncSession, screen_id: int, items: list[tuple[int, int | None]]
) -> None:
    await session.execute(
        text("DELETE FROM kiosk_screen_dashboards WHERE screen_id = :s"), {"s": screen_id}
    )
    for pos, (did, dwell) in enumerate(items):
        await session.execute(
            text(
                "INSERT INTO kiosk_screen_dashboards (screen_id, position, dashboard_id, dwell_s) "
                "VALUES (:s, :p, :d, :w)"
            ),
            {"s": screen_id, "p": pos, "d": did, "w": dwell},
        )


async def screens_showing(session: AsyncSession, dashboard_id: int) -> list[int]:
    rows = await session.execute(
        text("SELECT DISTINCT screen_id FROM kiosk_screen_dashboards WHERE dashboard_id = :d"),
        {"d": dashboard_id},
    )
    return sorted(r[0] for r in rows)


async def rotation_view(
    rt: Any, session: AsyncSession, screen: Any, rows: list[Any], step: int
) -> dict[str, Any]:
    """The `rotation` and `dashboard` keys for a screen with rotation rows (non-empty)."""
    from netmon.dashboards import store
    from netmon.dashboards.data import engine
    from netmon.dashboards.data.principal import Principal

    count = len(rows)
    step = step % count
    r = rows[step]
    dwell = r.dwell_s if r.dwell_s is not None else screen.rotation_s
    limits = await store.load_limits(session)
    principal = Principal.for_kiosk(
        screen.id, screen.scope_group_id, bool(screen.show_addresses), screen.language or "en"
    )
    data = await engine.compute(
        rt,
        dashboard_id=r.dashboard_id,
        revision=r.revision,
        definition=r.definition,
        principal=principal,
        limits=limits,
    )
    return {
        "rotation": {
            "count": count,
            "step": step,
            "dwell_s": dwell,
            "next_step": (step + 1) % count,
            "display": screen.display,  # [dash-D1] 2026-12-03: fit | scroll
        },
        "dashboard": {
            "id": r.dashboard_id,
            "name": r.name,
            "revision": r.revision,
            "definition": r.definition,
            "data": data,
        },
    }
