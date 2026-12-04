"""[dash-D1] Built-in blocks and the shipped Overview dashboard (data-model § [dash-D1] Built-in
blocks).

`BLOCKS` is the block registry (name -> scope support and kiosk behaviour): the definition
validator, the data engine and the kiosk read it. `OVERVIEW` is today's home page as a
dashboard, in the **normalised** form of the definition document (every key present), so the
stored row equals what the validator returns for it. The row is inserted by the migration and
re-synced from this constant at every start (`netmon.dashboards.store.sync_overview`).
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Any, Literal

OVERVIEW_KEY = "overview"
OVERVIEW_NAME = "Overview"

KioskBehaviour = Literal["yes", "headline", "read_only", "omitted"]


@dataclass(frozen=True)
class BlockSpec:
    name: str
    scope: bool  # accepts a {"group_id"} scope
    kiosk: KioskBehaviour  # how a kiosk screen renders it


BLOCKS: dict[str, BlockSpec] = {
    b.name: b
    for b in (
        BlockSpec("home_header", scope=False, kiosk="headline"),
        BlockSpec("home_map", scope=False, kiosk="read_only"),
        BlockSpec("quick_actions", scope=False, kiosk="omitted"),
        BlockSpec("status_counts", scope=True, kiosk="yes"),
        BlockSpec("maintenance_banner", scope=False, kiosk="yes"),
        BlockSpec("ai_incidents", scope=False, kiosk="omitted"),
        BlockSpec("problems", scope=True, kiosk="yes"),
        BlockSpec("acknowledged", scope=True, kiosk="yes"),
        BlockSpec("unreachable", scope=True, kiosk="yes"),
        BlockSpec("screens_nav", scope=False, kiosk="omitted"),
        BlockSpec("recent_events", scope=True, kiosk="yes"),
        BlockSpec("group_tiles", scope=True, kiosk="yes"),
        BlockSpec("topology_map", scope=True, kiosk="yes"),
    )
}

# (block, x, y, w, h) in the order of data-model § [dash-D1] "The Overview definition"
_OVERVIEW_LAYOUT: tuple[tuple[str, int, int, int, int], ...] = (
    ("home_header", 0, 0, 12, 3),
    ("home_map", 0, 3, 12, 8),
    ("quick_actions", 0, 11, 12, 2),
    ("status_counts", 0, 13, 12, 2),
    ("maintenance_banner", 0, 15, 12, 1),
    ("ai_incidents", 0, 16, 12, 1),
    ("problems", 0, 17, 6, 6),
    ("acknowledged", 0, 23, 6, 3),
    ("unreachable", 0, 26, 6, 3),
    ("screens_nav", 6, 17, 6, 12),
    ("recent_events", 0, 29, 12, 6),
)


def _overview() -> dict[str, Any]:
    widgets = [
        {
            "id": block,
            "type": "builtin",
            "x": x,
            "y": y,
            "w": w,
            "h": h,
            "title": None,
            "bind": {"builtin": {"block": block, "scope": None}},
            "options": {},
        }
        for block, x, y, w, h in _OVERVIEW_LAYOUT
    ]
    return {
        "schema": 1,
        "variables": [],
        # stored in reading order (y, x), like every saved definition
        "widgets": sorted(widgets, key=lambda wd: (wd["y"], wd["x"])),
        # Phone order = the list order above, which is today's phone order: today's page stacks
        # its left column (problems, acknowledged, unreachable) before the right one (screens).
        # The pure reading order (y, x) would put screens_nav right after problems, so the
        # order is explicit (contract note: data-model says "the reading order above").
        "mobile": {"order": [b[0] for b in _OVERVIEW_LAYOUT], "heights": {}},
    }


OVERVIEW: dict[str, Any] = _overview()


def overview_definition() -> dict[str, Any]:
    """A deep copy of the Overview definition (callers may mutate it)."""
    return copy.deepcopy(OVERVIEW)
