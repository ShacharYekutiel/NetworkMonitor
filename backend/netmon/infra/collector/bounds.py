"""[infra-S5] Setting-backed values of schema-2 templates, resolved at evaluation / sync (owner
items 19–21; architecture § IT.10.8 / IT.10.11; data-model § Schema 2 `sensors[]`).

Normalised shape (B1's loader, S5-05): the plain values stay as they were (numbers), and beside
them, only when used:

- **channel** `bounds_from: {<bound>: {"setting": <key>, "param": <key> | None}}` ([infra-S7] or
  `{"setting", "item": <field>, "value": <the item's value>}` on a `for_each` copy) — the bound
  (`warning_min` / `warning_max` / `down_min` / `down_max`) follows a setting. Value at
  evaluation: the sensor's own stored threshold (the F0 per-sensor override) first; else the
  binding's param when it is a number > 0; else the setting's current value; the plain number
  (the setting's default) only when the setting cannot be read. The channel row stores NULL
  for such a bound until a user sets an override (`stored_bound`).
- **instance set** `max_from: {"setting": <key>}` (item 20) — `max` follows the setting, read at
  each sync and preview, clamped to `infra_set_max_instances`.
- **channel** `skip_when: {"field", "in_setting"}` (item 19) — rows whose field is in the list
  setting: a set sensor's channel is not evaluated (no value, no status); a rollup's (or a
  scalar sensor's) channel leaves those rows out of its computation.
- **rollup channel** `status_from: {"setting"}` (item 21) — a crossed bound gives the setting's
  status (`warning` | `down`).

Pure: the writer / the sync read the settings and the bindings' params once per batch."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

BOUNDS = ("warning_min", "warning_max", "down_min", "down_max")
STATUSES = ("warning", "down")
# [infra-S6] items 26 / 27: a status setting may be `off` — the channel is collected and shown,
# its crossed bound never drives the status
STATUS_OFF = "off"


def _number(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return float(v)


def _ref(v: Any) -> Mapping[str, Any] | None:
    return v if isinstance(v, Mapping) and isinstance(v.get("setting"), str) else None


def _item_value(ref: Mapping[str, Any]) -> float | None:
    """[infra-S7] A `{setting, item}` bound's item value (put on the `for_each` copy by the
    resolver as `value`): a number > 0, else None (follow the setting)."""
    if not isinstance(ref.get("item"), str):
        return None
    v = _number(ref.get("value"))
    return v if v is not None and v > 0 else None


def bound_refs(c: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    """bound → `{"setting", "param"}` of a channel's `bounds_from` (only valid entries)."""
    bf = c.get("bounds_from")
    if not isinstance(bf, Mapping):
        return {}
    return {b: r for b in BOUNDS if (r := _ref(bf.get(b))) is not None}


def stored_bound(c: Mapping[str, Any], b: str) -> float | None:
    """What a channel row stores for bound `b`: NULL while it follows a setting, else the
    template's number."""
    if b in bound_refs(c):
        return None
    return _number(c.get(b))


def has_refs(defs: Iterable[Mapping[str, Any]]) -> bool:
    return any(bound_refs(c) for c in defs)


def resolve_ref(
    ref: Mapping[str, Any],
    params: Mapping[str, Any],
    settings: Mapping[str, Any],
    fallback: Any = None,
) -> float | None:
    """The bound's value now: the binding's param when it is a number > 0, else the setting
    (else the template's number)."""
    pkey = ref.get("param")
    if isinstance(pkey, str):
        pv = _number(params.get(pkey))
        if pv is not None and pv > 0:  # 0 (the default) or below: follow the setting
            return pv
    iv = _item_value(ref)
    if iv is not None:  # [infra-S7] `{setting, item}`: the list item's own value
        return iv
    v = _number(settings.get(str(ref["setting"])))
    return v if v is not None else _number(fallback)


def dynamic_bounds(
    defs: Iterable[Mapping[str, Any]], params: Mapping[str, Any], settings: Mapping[str, Any]
) -> dict[str, dict[str, float | None]]:
    """channel key → bound → resolved value, for the setting-backed bounds of `defs` only."""
    out: dict[str, dict[str, float | None]] = {}
    for c in defs:
        for b, ref in bound_refs(c).items():
            out.setdefault(str(c["key"]), {})[b] = resolve_ref(ref, params, settings, c.get(b))
    return out


def effective(
    defs: Iterable[Mapping[str, Any]],
    rows: Mapping[str, Any],
    params: Mapping[str, Any],
    settings: Mapping[str, Any],
) -> dict[str, dict[str, dict[str, Any]]]:
    """What the API shows for the setting-backed bounds of `defs` (channel key → bound →
    `{"value", "source": "sensor" | "param" | "setting", "setting", "param"}`): the sensor's own
    stored threshold (`rows[key]`, a channel row) when set, else the param when > 0, else the
    setting. Bounds that do not follow a setting are not listed."""
    out: dict[str, dict[str, dict[str, Any]]] = {}
    for c in defs:
        key = str(c["key"])
        row = rows.get(key)
        for b, ref in bound_refs(c).items():
            own = _number(getattr(row, b, None)) if row is not None else None
            pkey = ref.get("param") if isinstance(ref.get("param"), str) else None
            pv = _number(params.get(pkey)) if pkey else None
            iv = _item_value(ref)
            if own is not None:
                value, source = own, "sensor"
            elif pv is not None and pv > 0:
                value, source = pv, "param"
            elif iv is not None:  # [infra-S7] api.md `effective_thresholds.source: "item"`
                value, source = iv, "item"
            else:
                value = resolve_ref({"setting": ref["setting"]}, {}, settings, c.get(b))
                source = "setting"
            out.setdefault(key, {})[b] = {
                "value": value,
                "source": source,
                "setting": str(ref["setting"]),
                "param": pkey,
            }
        sref = _ref(c.get("status_from"))
        if sref is not None:  # [infra-S6] the crossed status (warning / down / off) and its setting
            out.setdefault(key, {})["status"] = {
                "value": status_from(c, settings),
                "source": "setting",
                "setting": str(sref["setting"]),
                "param": None,
            }
    return out


# ---------------------------------------------------------------- set max (item 20)
def max_setting(spec: Mapping[str, Any]) -> str | None:
    """The setting an instance set's `max` follows (`max_from`), or None."""
    r = _ref(spec.get("max_from"))
    return str(r["setting"]) if r is not None else None


def set_max(
    spec: Mapping[str, Any], settings: Mapping[str, Any] | None, ceiling: int
) -> tuple[int, str | None]:
    """(the set's max now, the setting it follows or None): the setting's current value when
    `max_from` is used (else `max`, the template's number), clamped to `ceiling`
    (infra_set_max_instances) and at least 1."""
    key = max_setting(spec)
    want = _number((settings or {}).get(key)) if key is not None else None
    base = int(want) if want is not None else int(spec["max"])
    return max(1, min(base, int(ceiling))), key


# ---------------------------------------------------------------- skip_when (item 19)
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


def _listed(c: Mapping[str, Any], settings: Mapping[str, Any]) -> tuple[str, set[str]] | None:
    sw = skip_when(c)
    if sw is None:
        return None
    names = {str(x).lower() for x in (settings.get(sw[1]) or []) if isinstance(x, str)}
    return sw[0], names


def _in(row: Mapping[str, Any], field: str, names: set[str]) -> bool:
    v = row.get(field)
    return v is not None and str(v).lower() in names  # case-insensitive (SQL Server collation)


def skipped(
    c: Mapping[str, Any], rows: list[Mapping[str, Any]], settings: Mapping[str, Any]
) -> bool:
    """A set sensor's channel: not evaluated when its row's field is in the list setting."""
    lst = _listed(c, settings)
    return lst is not None and bool(rows) and _in(rows[0], lst[0], lst[1])


def kept_rows(
    c: Mapping[str, Any], rows: list[Mapping[str, Any]], settings: Mapping[str, Any]
) -> list[Mapping[str, Any]] | None:
    """A rollup's (or a scalar sensor's) channel: the rows left after the listed ones are left
    out; None when the channel has no `skip_when` (all rows)."""
    lst = _listed(c, settings)
    if lst is None:
        return None
    return [r for r in rows if not _in(r, lst[0], lst[1])]


# ---------------------------------------------------------------- status_from (item 21)
def status_from(c: Mapping[str, Any], settings: Mapping[str, Any]) -> str | None:
    """A rollup channel's `status_from: {"setting"}` → the status a crossed bound gives
    (`warning` | `down`), or `off` ([infra-S6] shown only: the channel never drives the status);
    None when absent or not a status."""
    r = _ref(c.get("status_from"))
    if r is None:
        return None
    v = settings.get(str(r["setting"]))
    return v if v in (*STATUSES, STATUS_OFF) else None


def uses_settings(defs: Iterable[Mapping[str, Any]]) -> bool:
    """Whether evaluating these channels reads a setting (bounds, skip_when, status_from)."""
    return any(
        bound_refs(c) or skip_when(c) is not None or _ref(c.get("status_from")) is not None
        for c in defs
    )
