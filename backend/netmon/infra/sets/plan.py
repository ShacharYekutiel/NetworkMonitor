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

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from netmon.infra.sets.rules import auto_add_matches, is_excluded, rules_match_all
from netmon.templates.schema2 import LABEL_JOIN, row_value

SAMPLE_ROWS = 20  # "≤ 20 sample rows per set"
CELL_CHARS = 256  # instance key / label length (infra_instances.key / label)


def _text(v: Any) -> str:
    if v is None or isinstance(v, bool | dict | list):
        return "" if v is None else str(v)
    return str(v).strip()


def human_size(v: Any) -> str:
    """A byte count as "614 MB" / "1.5 GB" / "100 GB" (binary units, as Windows shows them):
    one decimal below 10, else whole; "?" when not a number."""
    try:
        n = float(str(v).strip()) if v is not None and not isinstance(v, bool) else None
    except ValueError:
        n = None
    if n is None or n < 0:
        return "?"
    for unit, size in (("TB", 1024**4), ("GB", 1024**3), ("MB", 1024**2), ("KB", 1024)):
        if n >= size:
            x = n / size
            return f"{x:.1f}".removesuffix(".0") + f" {unit}" if x < 10 else f"{x:.0f} {unit}"
    return f"{n:.0f} B"


_LABEL_SLOT = re.compile(r"\{(\w+)(?::(\w+))?\}")


def label_of(set_spec: Mapping[str, Any], row: Mapping[str, Any], lang: str = "en") -> str:
    """A row's label: [win-preview] the first `label_alt` entry whose rules all match, in `lang`
    (the binding's creator's, as its sensor names; the preview's reader), else the label field."""
    for alt in set_spec.get("label_alt") or []:
        if rules_match_all(alt["when"], row):
            text = str(alt["label"].get(lang) or alt["label"].get("en") or "")

            def cell(m: re.Match[str]) -> str:
                v = row.get(m.group(1))
                return human_size(v) if m.group(2) == "size" else _text(v)

            return _LABEL_SLOT.sub(cell, text).strip()[:CELL_CHARS]
    return _text(row_value(row, set_spec["label"], LABEL_JOIN))[:CELL_CHARS]


def effective_max(template_max: int, max_setting: int) -> tuple[int, int | None]:
    """(max used, max_clamped_from): the template's `max` clamped by `infra_set_max_instances`
    (data-model: clamped at bind with a note, not an error)."""
    if template_max > max_setting:
        return max_setting, template_max
    return template_max, None


@dataclass(frozen=True)
class Classified:
    """One kept row of a set's query result: an instance."""

    key: str
    label: str
    row: Mapping[str, Any]
    match: bool  # matches auto_add (after exclude)


def classify(
    set_spec: Mapping[str, Any],
    rows: list[Mapping[str, Any]],
    *,
    exclude: list[Mapping[str, Any]] | None | object = ...,
    auto_add: list[list[Mapping[str, Any]]] | None | object = ...,
    lang: str = "en",
) -> tuple[dict[str, int], list[Classified]]:
    """The row classification shared by the bind preview and the sync (module docstring):
    (dropped counts by reason, instances in label order). `exclude` / `auto_add` default to the
    set's own (the template's); the sync passes the set row's user overrides."""
    excl = set_spec.get("exclude") if exclude is ... else exclude
    adds = set_spec.get("auto_add") if auto_add is ... else auto_add
    dropped = {"duplicate_key": 0, "missing_key": 0, "excluded": 0}
    seen: set[str] = set()
    out: list[tuple[str, str, Classified]] = []
    for row in rows:
        # [infra-S7] a key / label may join several fields (`key: [item, member]`)
        key = _text(row_value(row, set_spec["key"]))[:CELL_CHARS]
        label = label_of(set_spec, row, lang)  # [win-preview] `label_alt`
        if not key or not label:
            dropped["missing_key"] += 1
            continue
        if key in seen:
            dropped["duplicate_key"] += 1
            continue
        seen.add(key)
        if is_excluded(excl, row):  # type: ignore[arg-type]
            dropped["excluded"] += 1
            continue
        match = auto_add_matches(adds, None, row)  # type: ignore[arg-type]
        out.append((label.lower(), key, Classified(key, label, row, match)))
    out.sort(key=lambda x: (x[0], x[1]))
    return dropped, [c for _, _, c in out]


def preview_counts(
    set_spec: Mapping[str, Any],
    rows: list[Mapping[str, Any]],
    *,
    max_setting: int,
    settings: Mapping[str, Any] | None = None,
    lang: str = "en",
) -> dict[str, Any]:
    """`BindingPreview.sets[]` for one set (`set_spec`: the snapshot's set, params substituted;
    `rows`: the set query's rows). [infra-S5] a `max` that follows a setting (`max_from:
    {"setting": key}`, item 20) reads it from `settings` (the output names it: `max_setting`)."""
    from netmon.infra.collector import bounds

    dropped, kept = classify(set_spec, rows, lang=lang)
    follows = bounds.max_setting(set_spec)
    if follows is not None:
        want = (settings or {}).get(follows)
        want_n = int(want) if isinstance(want, int) and not isinstance(want, bool) else None
        limit = bounds.set_max(set_spec, settings, int(max_setting))[0]
        clamped_from = want_n if want_n is not None and want_n > int(max_setting) else None
    else:
        limit, clamped_from = effective_max(int(set_spec["max"]), int(max_setting))
    has_sensor = set_spec.get("sensor") is not None
    with_sensor = capped = rows_only = 0
    sample: list[dict[str, Any]] = []
    for c in kept:
        key, label, match = c.key, c.label, c.match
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
    n = len(kept)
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
        **({"max_setting": follows} if follows is not None else {}),  # [infra-S5]
    }
