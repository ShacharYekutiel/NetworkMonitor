"""[grouping] Resolution of the per-device alert grouping (release 1.8.0, data-model
"[grouping] Overrides"): the four keys `grouping` (on / off), `min_sensors` (N), `window_s` (W)
and `join_max_age_h` (A), each inherited device <- group <- parent groups <- global settings
with the shared resolver `netmon.services.inherited`; the device facts the engine needs (enabled,
non-paused sensor count, reachability sensor) and the wording (`kind`).

No imports of the services layer at module level, so `services.status` can use it."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from sqlalchemy import text

from netmon.services import inherited
from netmon.services.inherited import Level, Resolved

KEYS = ("grouping", "min_sensors", "window_s", "join_max_age_h")
COLUMNS = {
    "grouping": "alert_grouping",
    "min_sensors": "alert_grouping_min_sensors",
    "window_s": "alert_grouping_window_s",
    "join_max_age_h": "alert_grouping_join_max_age_h",
}
GLOBAL_KEYS = {
    "grouping": "alert_grouping_enabled",
    "min_sensors": "alert_grouping_min_sensors",
    "window_s": "alert_grouping_window_s",
    "join_max_age_h": "alert_grouping_join_max_age_h",
}
KEY_KINDS = {
    "grouping": inherited.MODE,
    "min_sensors": inherited.VALUE,
    "window_s": inherited.VALUE,
    "join_max_age_h": inherited.VALUE,
}
# settings keys (all six; defaults in netmon.services.settings.DEFAULTS)
SETTINGS_KEYS = (
    "alert_grouping_enabled",
    "alert_grouping_min_sensors",
    "alert_grouping_window_s",
    "alert_grouping_join_max_age_h",
    "alert_grouping_mode",
    "alert_hold_events_enabled",
)
SETTINGS_DEFAULTS: dict[str, Any] = {
    "alert_grouping_enabled": True,
    "alert_grouping_min_sensors": 3,
    "alert_grouping_window_s": 30,
    "alert_grouping_join_max_age_h": 24,
    "alert_grouping_mode": "wait",
    "alert_hold_events_enabled": True,
}
LIMITS = {"min_sensors": (2, 50), "window_s": (0, 300), "join_max_age_h": (0, 720)}
# sensor types never held, collected, joined or counted by per-device grouping (1.8.0, owner
# decision): a backup failure is sent at once or in its backup run's report
UNGROUPED_TYPES = ("config_backup",)
AUDIT_NAMES = dict(COLUMNS)  # audit diff keys = the column names (api.md § Audit actions)


def glob_of(cfg: Mapping[str, Any]) -> dict[str, Any]:
    """The global level from the settings values (`settings.get_all`)."""
    return {
        key: (
            bool(cfg.get(gk, SETTINGS_DEFAULTS[gk]))
            if key == "grouping"
            else int(cfg.get(gk, SETTINGS_DEFAULTS[gk]))
        )
        for key, gk in GLOBAL_KEYS.items()
    }


def override_of(obj: Any) -> dict[str, Any]:
    """`AlertGroupingOverride` of a group / device (ORM object, row mapping or dict)."""

    def get(col: str) -> Any:
        if isinstance(obj, Mapping):
            return obj.get(col)
        return getattr(obj, col, None)

    return {
        "grouping": get("alert_grouping") or "inherit",
        "min_sensors": get("alert_grouping_min_sensors"),
        "window_s": get("alert_grouping_window_s"),
        "join_max_age_h": get("alert_grouping_join_max_age_h"),
    }


def apply(obj: Any, changes: dict[str, Any]) -> bool:
    """Write `alert_grouping` changes onto a group / device row; True when something changed."""
    changed = False
    for key, value in changes.items():
        col = COLUMNS[key]
        if key == "grouping" and value is None:
            value = "inherit"
        if getattr(obj, col) != value:
            setattr(obj, col, value)
            changed = True
    return changed


def audit_values(obj: Any) -> dict[str, Any]:
    return {col: getattr(obj, col, None) for col in COLUMNS.values()}


@dataclass(frozen=True)
class Effective:
    grouping: Resolved
    min_sensors: Resolved
    window_s: Resolved
    join_max_age_h: Resolved
    sensor_count: int | None = None  # enabled, non-paused sensors (devices only)

    @property
    def too_few_sensors(self) -> bool:
        return self.sensor_count is not None and self.sensor_count < int(self.min_sensors.value)

    @property
    def effective(self) -> bool:
        return bool(self.grouping.value) and not self.too_few_sensors

    @property
    def n(self) -> int:
        return int(self.min_sensors.value)

    @property
    def w(self) -> int:
        return int(self.window_s.value)

    @property
    def a_s(self) -> int:
        return int(self.join_max_age_h.value) * 3600

    def out(self) -> dict[str, Any]:
        return {
            **{k: getattr(self, k).out() for k in KEYS},
            "too_few_sensors": self.too_few_sensors,
            "effective": self.effective,
        }


def resolve(levels: list[Level], glob: Mapping[str, Any], sensor_count: int | None) -> Effective:
    got = inherited.resolve(levels, KEY_KINDS, glob)
    return Effective(**got, sensor_count=sensor_count)


def inv_levels(
    inv: Any, *, device_id: int | None = None, group_id: int | None = None
) -> list[Level]:
    out: list[Level] = []
    if device_id is not None:
        d = inv.devices.get(device_id)
        if d is None:
            return out
        out.append(Level("device", device_id, d.get("name"), d.get("grouping") or {}))
        group_id = d.get("group_id")
    return out + inherited.group_levels(inv.groups, group_id, "grouping")


def inv_sensor_count(inv: Any, device_id: int) -> int:
    d = inv.devices.get(device_id) or {}
    if not d.get("enabled", True):
        return 0
    return sum(
        1
        for sid in inv.device_sensors.get(device_id, [])
        if inv.sensors[sid].get("enabled", True) and inv.sensors[sid].get("status") != "paused"
    )


def effective_from_inv(
    inv: Any, glob: Mapping[str, Any], *, device_id: int | None = None, group_id: int | None = None
) -> Effective | None:
    if device_id is not None:
        if device_id not in inv.devices:
            return None
        return resolve(inv_levels(inv, device_id=device_id), glob, inv_sensor_count(inv, device_id))
    if group_id is not None and group_id in inv.groups:
        return resolve(inv_levels(inv, group_id=group_id), glob, None)
    return None


async def load_groups(session: Any, group_ids: set[int]) -> dict[int, dict[str, Any]]:
    """The given groups and their ancestors with their grouping overrides (one query)."""
    if not group_ids:
        return {}
    res = await session.execute(
        text(
            """
            WITH RECURSIVE chain AS (
                SELECT id, parent_id, name, alert_grouping, alert_grouping_min_sensors,
                       alert_grouping_window_s, alert_grouping_join_max_age_h
                FROM groups WHERE id = ANY(:ids)
                UNION
                SELECT g.id, g.parent_id, g.name, g.alert_grouping, g.alert_grouping_min_sensors,
                       g.alert_grouping_window_s, g.alert_grouping_join_max_age_h
                FROM groups g JOIN chain c ON g.id = c.parent_id
            )
            SELECT * FROM chain
            """
        ),
        {"ids": sorted(group_ids)},
    )
    return {
        int(r.id): {"parent_id": r.parent_id, "name": r.name, "grouping": override_of(r._mapping)}
        for r in res
    }


async def effective(
    session: Any, device_ids: list[int] | set[int], glob: Mapping[str, Any]
) -> dict[int, Effective]:
    """device id -> Effective (two queries for any number of devices)."""
    ids = sorted(set(device_ids))
    if not ids:
        return {}
    rows = (
        await session.execute(
            text(
                """
                SELECT d.id, d.name, d.group_id, d.alert_grouping, d.alert_grouping_min_sensors,
                       d.alert_grouping_window_s, d.alert_grouping_join_max_age_h,
                       CASE WHEN d.enabled THEN (
                           SELECT count(*) FROM sensors s WHERE s.device_id = d.id
                           AND s.enabled AND s.status <> 'paused') ELSE 0 END AS n
                FROM devices d WHERE d.id = ANY(:ids)
                """
            ),
            {"ids": ids},
        )
    ).all()
    groups = await load_groups(session, {int(r.group_id) for r in rows})
    return {
        int(r.id): resolve(
            [
                Level("device", int(r.id), r.name, override_of(r._mapping)),
                *inherited.group_levels(groups, int(r.group_id), "grouping"),
            ],
            glob,
            int(r.n),
        )
        for r in rows
    }


# ------------------------------------------------------------------ device facts
def reachability_sensor(sensors: list[Mapping[str, Any]]) -> Mapping[str, Any] | None:
    """The device's primary availability sensor: the enabled `ping` sensor with the lowest
    (sort_order, id) (the dependency definition, 2b-1)."""
    pings = [s for s in sensors if s.get("type") == "ping" and s.get("enabled", True)]
    if not pings:
        return None
    return min(pings, key=lambda s: (int(s.get("sort_order") or 0), int(s["id"])))


def counted_sensors(sensors: list[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """Enabled, non-paused sensors (the device's `device_sensor_count`)."""
    return [s for s in sensors if s.get("enabled", True) and s.get("status") != "paused"]


def kind(sensors: list[Mapping[str, Any]]) -> str:
    """data-model "[grouping] Wording": `probably_down` when the reachability sensor is down or
    every enabled, non-paused sensor (at least two) is down; else `multiple_problems`."""
    reach = reachability_sensor(sensors)
    if reach is not None and reach.get("status") == "down":
        return "probably_down"
    live = counted_sensors(sensors)
    if len(live) >= 2 and all(s.get("status") == "down" for s in live):
        return "probably_down"
    return "multiple_problems"
