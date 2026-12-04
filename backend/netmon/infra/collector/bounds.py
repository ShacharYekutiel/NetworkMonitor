"""[infra-S5] Setting-bound channel thresholds (owner item 19; architecture § IT.10.8 "thresholds
of the backup channels default to the item 19 settings").

A schema-2 channel bound (`warning_min` / `warning_max` / `down_min` / `down_max`) may be a
reference `{"setting": <settings key>, "param": <integer param key> | null}` instead of a
number. It is resolved **at evaluation** (pure; the writer reads the settings and the bindings'
params once per batch):

1. the sensor's own stored threshold (the F0 per-sensor override, a number on the channel row)
   wins over everything;
2. else the binding's param value when set and non-zero;
3. else the setting's current value — so a settings change applies at the next evaluation,
   with no rebind.

A reference is never stored on the channel row: the row keeps `NULL` (`stored_bound`) until a
user sets an override."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

BOUNDS = ("warning_min", "warning_max", "down_min", "down_max")


def is_ref(v: Any) -> bool:
    return isinstance(v, Mapping) and isinstance(v.get("setting"), str)


def stored_bound(v: Any) -> float | None:
    """What a channel row stores for a template bound: the number, or NULL for a reference."""
    if is_ref(v) or isinstance(v, bool):
        return None
    return float(v) if isinstance(v, (int, float)) else None


def has_refs(defs: Iterable[Mapping[str, Any]]) -> bool:
    return any(is_ref(c.get(b)) for c in defs for b in BOUNDS)


def _number(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return float(v)


def resolve_ref(
    ref: Mapping[str, Any], params: Mapping[str, Any], settings: Mapping[str, Any]
) -> float | None:
    """The bound's value now: the binding's param when it is a number > 0, else the setting."""
    pkey = ref.get("param")
    if isinstance(pkey, str):
        pv = _number(params.get(pkey))
        if pv is not None and pv > 0:  # 0 (the default) or below: follow the setting
            return pv
    return _number(settings.get(str(ref["setting"])))


def dynamic_bounds(
    defs: Iterable[Mapping[str, Any]], params: Mapping[str, Any], settings: Mapping[str, Any]
) -> dict[str, dict[str, float | None]]:
    """channel key → bound → resolved value, for the reference bounds of `defs` only."""
    out: dict[str, dict[str, float | None]] = {}
    for c in defs:
        for b in BOUNDS:
            v = c.get(b)
            if is_ref(v):
                out.setdefault(str(c["key"]), {})[b] = resolve_ref(v, params, settings)
    return out


def settings_keys(defs: Iterable[Mapping[str, Any]]) -> set[str]:
    return {str(c[b]["setting"]) for c in defs for b in BOUNDS if is_ref(c.get(b))}


def effective(
    defs: Iterable[Mapping[str, Any]],
    rows: Mapping[str, Any],
    params: Mapping[str, Any],
    settings: Mapping[str, Any],
) -> dict[str, dict[str, dict[str, Any]]]:
    """What the API shows for the setting-bound bounds of `defs` (channel key → bound →
    `{"value", "source": "sensor" | "param" | "setting", "setting", "param"}`): the sensor's own
    stored threshold (`rows[key]`, a channel row) when set, else the param when > 0, else the
    setting. Bounds written as plain numbers are not listed."""
    out: dict[str, dict[str, dict[str, Any]]] = {}
    for c in defs:
        key = str(c["key"])
        row = rows.get(key)
        for b in BOUNDS:
            ref = c.get(b)
            if not is_ref(ref):
                continue
            own = _number(getattr(row, b, None)) if row is not None else None
            pkey = ref.get("param") if isinstance(ref.get("param"), str) else None
            pv = _number(params.get(pkey)) if pkey else None
            if own is not None:
                value, source = own, "sensor"
            elif pv is not None and pv > 0:
                value, source = pv, "param"
            else:
                value, source = _number(settings.get(str(ref["setting"]))), "setting"
            out.setdefault(key, {})[b] = {
                "value": value,
                "source": source,
                "setting": str(ref["setting"]),
                "param": pkey,
            }
    return out


# ---------------------------------------------------------------- [infra-S5] other setting forms
STATUSES = ("warning", "down")


def setting_ref(v: Any) -> str | None:
    """`{"setting": key}` → key (an instance set's `max`, a rollup channel's `status_from`)."""
    return str(v["setting"]) if is_ref(v) else None


def set_max(
    spec_max: Any, settings: Mapping[str, Any] | None, ceiling: int
) -> tuple[int, str | None]:
    """(the set's max now, the setting it follows or None): a number as written, or the
    setting's current value (owner item 20); clamped to `ceiling` (infra_set_max_instances) and
    at least 1. Without settings a reference reads as the ceiling (the sync resolves it)."""
    key = setting_ref(spec_max)
    if key is None:
        return max(1, min(int(spec_max), int(ceiling))), None
    v = _number((settings or {}).get(key))
    return max(1, min(int(v) if v is not None else int(ceiling), int(ceiling))), key


def skip_when(c: Mapping[str, Any]) -> tuple[str, str] | None:
    """A channel's `skip_when: {"field", "in_setting"}` → (row field, list setting key)."""
    sw = c.get("skip_when")
    if (
        isinstance(sw, Mapping)
        and isinstance(sw.get("field"), str)
        and isinstance(sw.get("in_setting"), str)
    ):
        return str(sw["field"]), str(sw["in_setting"])
    return None


def skipped(
    c: Mapping[str, Any], rows: list[Mapping[str, Any]], settings: Mapping[str, Any]
) -> bool:
    """Whether the channel is not evaluated for these rows (item 19: a database whose backups
    are never checked): the first row's field value is in the list setting (case-insensitive,
    as SQL Server's default collation)."""
    sw = skip_when(c)
    if sw is None or not rows:
        return False
    names = {str(x).lower() for x in (settings.get(sw[1]) or []) if isinstance(x, str)}
    v = rows[0].get(sw[0])
    return v is not None and str(v).lower() in names


def status_from(c: Mapping[str, Any], settings: Mapping[str, Any]) -> str | None:
    """A rollup channel's `status_from: {"setting": key}` → the status a crossed bound gives
    (item 21: "warning" | "down"); None when absent or not a status."""
    key = setting_ref(c.get("status_from"))
    if key is None:
        return None
    v = settings.get(key)
    return v if v in STATUSES else None


def uses_settings(defs: Iterable[Mapping[str, Any]]) -> bool:
    """Whether evaluating these channels reads a setting (bounds, skip_when, status_from)."""
    return any(is_ref(c.get(b)) for c in defs for b in BOUNDS) or any(
        skip_when(c) is not None or is_ref(c.get("status_from")) for c in defs
    )
