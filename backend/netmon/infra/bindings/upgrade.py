"""[infra-F0] Template upgrades of a binding (architecture § IT.3.6; design § 4.8; api.md
`UpgradePreview`, `GET / POST /api/bindings/{id}/upgrade`, `…/upgrade/skip`).

A template never changes monitoring silently: a binding keeps its snapshot until the user
applies an upgrade after a preview (manual by default). The optional setting
`templates_auto_upgrade` (OFF) applies, at registry reload, only upgrades whose preview **only
adds** things (actor `system`, audit `binding.upgrade` with `auto: true`). Upgrades never write a
template file: a user's own copy (an override in the user directory) is what the registry holds
under that id and is never overwritten.

`preview(binding, sensors, template)` is pure: a structural diff of the old snapshot and the new
one (queries by id, sensors by id, channels by key, thresholds by value, sets / views /
dashboards by id). Reading: a query whose new form only **adds** (a new extracted field, a new
variant; everything the old form had is unchanged) is listed as `changed` but keeps
`only_adds` true — the QA fixture v1 -> v2 (`metrics` gains a field for the new sensor).

IT-X8 params: the preview lists `params_added` (full definition; `needs_value` when required
without a default), `params_removed` (the value that will be dropped) and `params_changed`
(a definition change; "the current value is no longer valid" when the kept value fails it).
`only_adds` is false when an added param needs a value, a param is removed, or a kept value
fails its new definition. The apply carries `params` (`upgrade_params`, strict: 422 on
`body.params.<key>`, nothing applied)."""

from __future__ import annotations

import copy
from collections.abc import Mapping
from typing import Any

from netmon.infra.bindings import resolve
from netmon.templates import schema2
from netmon.templates.library import BOUNDS


def superset(old: Any, new: Any) -> bool:
    """Whether `new` keeps everything `old` has (dict keys with superset values, list items
    in order with possibly more appended, equal scalars)."""
    if isinstance(old, Mapping):
        return isinstance(new, Mapping) and all(
            k in new and superset(v, new[k]) for k, v in old.items()
        )
    if isinstance(old, list):
        return (
            isinstance(new, list)
            and len(new) >= len(old)
            and all(superset(a, b) for a, b in zip(old, new, strict=False))
        )
    return old == new


def _by_id(items: list[Mapping[str, Any]] | None) -> dict[str, Mapping[str, Any]]:
    return {str(x["id"]): x for x in items or []}


def _sensor_defs(snap: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    """Template sensors and rollups by id (one id space, as the loader checks)."""
    return {**_by_id(snap.get("sensors")), **_by_id(snap.get("rollups"))}


def _bounds(ch: Mapping[str, Any]) -> dict[str, float | None]:
    return {b: ch.get(b) for b in BOUNDS}


def new_params(template: Mapping[str, Any], current: Mapping[str, Any]) -> dict[str, Any]:
    """The binding's params for the new version: kept where still declared and valid, the new
    template's default otherwise (a new param, or a value the new declaration refuses)."""
    out = {}
    for spec in template.get("params") or []:
        key = spec["key"]
        value = current.get(key, spec["default"])
        if not schema2.validate_param_value(spec, value):
            value = spec["default"]
        out[key] = copy.deepcopy(value)
    return out


PARAM_DEF_KEYS = ("type", "required", "default", "min", "max", "max_len", "max_items", "values")


def _specs(template: Mapping[str, Any] | None) -> dict[str, Mapping[str, Any]]:
    return {str(p["key"]): p for p in (template or {}).get("params") or []}


def _needs_value(spec: Mapping[str, Any]) -> bool:
    return bool(spec.get("required")) and spec.get("default") is None


def _valid(spec: Mapping[str, Any], value: Any) -> bool:
    if value is None:
        return not spec.get("required")
    if not schema2.validate_param_value(spec, value):
        return False
    return not (spec.get("required") and value in ("", []))


def _rng(spec: Mapping[str, Any]) -> str:
    lo, hi = spec.get("min"), spec.get("max")
    return f"{'' if lo is None else lo}-{'' if hi is None else hi}"


def _describe_change(old: Mapping[str, Any], new: Mapping[str, Any]) -> list[str]:
    out = []
    if old.get("type") != new.get("type"):
        out.append(f"type {old.get('type')} -> {new.get('type')}")
    if (old.get("min"), old.get("max")) != (new.get("min"), new.get("max")):
        out.append(f"range {_rng(old)} -> {_rng(new)}")
    for k, what in (("max_len", "maximum length"), ("max_items", "maximum items")):
        if old.get(k) != new.get(k) and new.get(k) is not None:
            out.append(f"{what} {old.get(k)} -> {new.get(k)}")
    if schema2.enum_values(old) != schema2.enum_values(new):
        out.append("allowed values changed")
    if bool(old.get("required")) != bool(new.get("required")):
        out.append("now required" if new.get("required") else "no longer required")
    if old.get("default") != new.get("default"):
        out.append("default changed")
    return out


def param_changes(
    old_template: Mapping[str, Any] | None,
    template: Mapping[str, Any],
    current: Mapping[str, Any],
) -> dict[str, list[dict[str, Any]]]:
    """The `params_added` / `params_removed` / `params_changed` items of an UpgradePreview."""
    old, new = _specs(old_template), _specs(template)
    added = [
        {
            "key": k,
            "label": spec["label"],
            "help": spec.get("help"),
            "type": spec["type"],
            "required": bool(spec.get("required")),
            "default": copy.deepcopy(spec.get("default")),
            "min": spec.get("min"),
            "max": spec.get("max"),
            "unit": spec.get("unit") or None,
            "values": copy.deepcopy(spec.get("values")) if spec["type"] == "enum" else None,
            "needs_value": _needs_value(spec),
        }
        for k, spec in new.items()
        if k not in old
    ]
    removed = [{"key": k, "value": copy.deepcopy(current.get(k))} for k in old if k not in new]
    changed = []
    for k, spec in new.items():
        if k not in old:
            continue
        parts = (
            _describe_change(old[k], spec)
            if any(old[k].get(x) != spec.get(x) for x in PARAM_DEF_KEYS)
            else []
        )
        value = current.get(k, old[k].get("default"))
        if not _valid(spec, value):
            parts.append("the current value is no longer valid: a new value is needed")
        if parts:
            changed.append({"key": k, "change": "; ".join(parts)})
    return {"params_added": added, "params_removed": removed, "params_changed": changed}


def upgrade_params(
    template: Mapping[str, Any],
    current: Mapping[str, Any],
    given: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """The params of the applied upgrade (strict): `given` values, else the kept value, else
    the new default. A param that needs a value and gets none, a value failing the new
    definition (also a kept one) or an undeclared key -> `resolve.ParamError`."""
    specs = _specs(template)
    given = dict(given or {})
    for key in given:
        if key not in specs:
            raise resolve.ParamError(str(key), f"unknown param: {key}")
    out: dict[str, Any] = {}
    for key, spec in specs.items():
        if key in given:
            value = given[key]
        elif key in current:
            value = current[key]
        else:
            value = spec.get("default")
        if value is None and spec.get("required"):
            raise resolve.ParamError(key, "a value is required")
        if not _valid(spec, value):
            raise resolve.ParamError(key, "invalid value: " + resolve.type_message(spec))
        out[key] = copy.deepcopy(value)
    return out


def _id_changes(
    old: Mapping[str, Mapping[str, Any]], new: Mapping[str, Mapping[str, Any]]
) -> tuple[list[str], list[str], list[str]]:
    added = [k for k in new if k not in old]
    removed = [k for k in old if k not in new]
    changed = [k for k in new if k in old and new[k] != old[k]]
    return added, removed, changed


def preview(
    binding: Any,
    sensors: list[Any],
    template: Mapping[str, Any],
    params: Mapping[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """(UpgradePreview, the new snapshot). `sensors`: the binding's sensors (their channel rows
    tell which thresholds the user edited). `params`: the checked params of an apply
    (`upgrade_params`); a preview uses the kept values / new defaults."""
    old = binding.resolved
    if params is None:
        params = new_params(template, binding.params)
    snap = resolve.resolve(template, params)
    only_adds = True
    pch = param_changes(old.get("source_template"), template, binding.params or {})
    if (
        any(p["needs_value"] for p in pch["params_added"])
        or pch["params_removed"]
        or any("no longer valid" in p["change"] for p in pch["params_changed"])
    ):
        only_adds = False

    oq, nq = _by_id(old.get("queries")), _by_id(snap.get("queries"))
    q_added, q_removed, q_changed = _id_changes(oq, nq)
    queries_changed = (
        [{"id": k, "change": "added"} for k in q_added]
        + [{"id": k, "change": "removed"} for k in q_removed]
        + [{"id": k, "change": "changed"} for k in q_changed]
    )
    if q_removed or any(not superset(oq[k], nq[k]) for k in q_changed):
        only_adds = False

    os_, ns = _sensor_defs(old), _sensor_defs(snap)
    sensors_added = [k for k in ns if k not in os_]
    unfed = [k for k in os_ if k not in ns]
    # a sensor whose query is gone is not fed either
    for k, d in ns.items():
        q = d.get("query") or (resolve.set_of(snap, d.get("set", "")) or {}).get("query")
        if k in os_ and q is not None and q not in nq and k not in unfed:
            unfed.append(k)
    if unfed:
        only_adds = False

    rows: dict[tuple[str, str], Any] = {}
    for s in sensors:
        cfg = s.config or {}
        sid = cfg.get("sensor") or cfg.get("rollup")
        if sid:
            for c in s.channels:
                rows[(sid, c.key)] = c
    thresholds_changed = []
    for k, nd in ns.items():
        od = os_.get(k)
        if od is None:
            continue
        if nd != od and not superset(od, nd):
            only_adds = False
        och = {c["key"]: c for c in od.get("channels") or []}
        for c in nd.get("channels") or []:
            prev = och.get(c["key"])
            if prev is None:
                continue
            ob, nb = _bounds(prev), _bounds(c)
            if ob == nb:
                continue
            diff = [b for b in BOUNDS if ob[b] != nb[b]]
            row = rows.get((k, c["key"]))
            edited = row is not None and any(getattr(row, b) != ob[b] for b in BOUNDS)
            thresholds_changed.append(
                {
                    "sensor": k,
                    "channel": c["key"],
                    "from": {b: ob[b] for b in diff},
                    "to": {b: nb[b] for b in diff},
                    "user_edited": edited,
                }
            )
            only_adds = False

    def section(name: str) -> tuple[list[str], list[str]]:
        a, r, c = _id_changes(_by_id(old.get(name)), _by_id(snap.get(name)))
        return a, [*r, *c]

    sets_added, sets_other = section("instance_sets")
    views_added, views_other = section("views")
    dash_added, dash_other = section("dashboards")
    if sets_other or views_other or dash_other:
        only_adds = False
    # [1.11 H7] the templates the new version includes / no longer includes (present only when
    # either version includes something): added ones are bound as child bindings, removed ones
    # are paused and kept; neither is "only adds"
    inc_old = list((old.get("source_template") or {}).get("include") or [])
    inc_new = list(template.get("include") or [])
    inc: dict[str, Any] = {}
    if inc_old or inc_new:
        inc = {
            "includes_added": [x for x in inc_new if x not in inc_old],
            "includes_removed": [x for x in inc_old if x not in inc_new],
        }
        if inc["includes_added"] or inc["includes_removed"]:
            only_adds = False
    out = {
        **inc,
        "binding_id": binding.id,
        "from_version": binding.template_version,
        "to_version": int(template["version"]),
        "digest": schema2.template_digest(template),
        "only_adds": only_adds,
        "queries_changed": queries_changed,
        "sensors_added": sensors_added,
        "sensors_unfed": unfed,
        "thresholds_changed": thresholds_changed,
        "sets_added": sets_added,
        "sets_changed": sets_other,
        "views_changed": [*views_added, *views_other],
        "dashboards_changed": [*dash_added, *dash_other],
        **pch,
    }
    return out, snap
