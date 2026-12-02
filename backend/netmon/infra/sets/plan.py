"""[infra-F0] F0-04c: the counts of what the first sync of an instance set would do with one
query result — the bind preview's `BindingPreview.sets[]` item (api.md § [infra-F0] Types).
Pure. F0-07a's preview passes the result through unchanged; F0-05's sync uses the same
row classification.

Order of the checks per row (first match wins): key or label empty / absent → `missing_key`;
key seen in an earlier row → `duplicate_key` (the first row is kept); the set's `exclude` rules
→ `excluded`; else an **instance**. Instances in label order (case-insensitive, then key):
matching `auto_add` and within `max` → `with_sensor`, matching beyond `max` → `capped`, the
rest (no match, or an attributes-only set) → `rows_only`. Invariants (asserted):
instances = with_sensor + capped + rows_only; rows = instances + Σ dropped."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from netmon.infra.sets.rules import auto_add_matches, is_excluded

SAMPLE_ROWS = 20  # "≤ 20 sample rows per set"
CELL_CHARS = 256  # instance key / label length (infra_instances.key / label)


def _text(v: Any) -> str:
    if v is None or isinstance(v, bool | dict | list):
        return "" if v is None else str(v)
    return str(v).strip()


def effective_max(template_max: int, max_setting: int) -> tuple[int, int | None]:
    """(max used, max_clamped_from): the template's `max` clamped by `infra_set_max_instances`
    (data-model: clamped at bind with a note, not an error)."""
    if template_max > max_setting:
        return max_setting, template_max
    return template_max, None


def preview_counts(
    set_spec: Mapping[str, Any], rows: list[Mapping[str, Any]], *, max_setting: int
) -> dict[str, Any]:
    """`BindingPreview.sets[]` for one set (`set_spec`: the snapshot's set, params substituted;
    `rows`: the set query's rows)."""
    dropped = {"duplicate_key": 0, "missing_key": 0, "excluded": 0}
    seen: set[str] = set()
    instances: list[tuple[str, str, str, bool]] = []
    for row in rows:
        key = _text(row.get(set_spec["key"]))[:CELL_CHARS]
        label = _text(row.get(set_spec["label"]))[:CELL_CHARS]
        if not key or not label:
            dropped["missing_key"] += 1
            continue
        if key in seen:
            dropped["duplicate_key"] += 1
            continue
        seen.add(key)
        if is_excluded(set_spec.get("exclude"), row):
            dropped["excluded"] += 1
            continue
        match = auto_add_matches(set_spec.get("auto_add"), None, row)
        instances.append((label.lower(), key, label, match))
    instances.sort()
    limit, clamped_from = effective_max(int(set_spec["max"]), int(max_setting))
    has_sensor = set_spec.get("sensor") is not None
    with_sensor = capped = rows_only = 0
    sample: list[dict[str, Any]] = []
    for _, key, label, match in instances:
        will = False
        if has_sensor and match:
            if with_sensor < limit:
                with_sensor += 1
                will = True
            else:
                capped += 1
        else:
            rows_only += 1
        if len(sample) < SAMPLE_ROWS:
            sample.append({"key": key, "label": label, "will_monitor": will})
    n = len(instances)
    assert n == with_sensor + capped + rows_only
    assert len(rows) == n + sum(dropped.values())
    name = set_spec.get("name") or {"en": set_spec["id"], "he": set_spec["id"]}
    return {
        "set": set_spec["id"],
        "name": name,
        "query": set_spec["query"],
        "rows": len(rows),
        "dropped": dropped,
        "instances": n,
        "with_sensor": with_sensor,
        "capped": capped,
        "rows_only": rows_only,
        "max": limit,
        "max_clamped_from": clamped_from,
        "sample": sample,
    }
