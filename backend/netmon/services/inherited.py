"""Shared inheritance resolver (device <- group <- parent groups <- global; for the 1.6.0 event
noise also sensor <- ...): one algorithm, two users (`netmon.services.noise_override`, 1.6.0,
and `netmon.services.alert_grouping`, 1.8.0; data-model "[grouping] Overrides").

Each level carries an override dict. A *mode* key (`inherit` / `on` / `off`) is decided by the
first level that says `on` / `off` (value: True / False); a *value* key by the first level with a
non-NULL value. Every key is resolved on its own; without a deciding level the global value
wins. Pure functions, no I/O."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

MODES = ("inherit", "on", "off")
MODE = "mode"
VALUE = "value"


@dataclass(frozen=True)
class Level:
    kind: str  # sensor | device | group
    id: int
    name: str | None
    override: dict[str, Any]


@dataclass(frozen=True)
class Resolved:
    value: Any
    source: str  # sensor | device | group | global
    source_id: int | None = None
    source_name: str | None = None

    def out(self) -> dict[str, Any]:
        return {
            "value": self.value,
            "source": self.source,
            "source_id": self.source_id,
            "source_name": self.source_name,
        }


def resolve(
    levels: list[Level], keys: Mapping[str, str], glob: Mapping[str, Any]
) -> dict[str, Resolved]:
    """`levels` most specific first; `keys`: key -> MODE | VALUE; `glob`: key -> global value.
    Returns key -> Resolved."""
    got: dict[str, Resolved] = {}
    for key, kind in keys.items():
        for lv in levels:
            v = lv.override.get(key)
            if kind == MODE:
                if v in ("on", "off"):
                    got[key] = Resolved(v == "on", lv.kind, lv.id, lv.name)
                    break
            elif v is not None:
                got[key] = Resolved(int(v), lv.kind, lv.id, lv.name)
                break
        else:
            got[key] = Resolved(glob[key], "global")
    return got


def group_levels(
    groups: Mapping[int, Mapping[str, Any]], group_id: int | None, attr: str
) -> list[Level]:
    """`groups`: id -> {"parent_id", "name", attr: override}; the chain from `group_id` up
    (cycle-safe)."""
    out: list[Level] = []
    seen: set[int] = set()
    cur = group_id
    while cur is not None and cur in groups and cur not in seen:
        seen.add(cur)
        g = groups[cur]
        out.append(Level("group", cur, g.get("name"), g.get(attr) or {}))
        cur = g.get("parent_id")
    return out
