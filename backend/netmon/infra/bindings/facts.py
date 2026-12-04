"""[infra-S4] S4-04 binding facts declared by a template (`facts: [{fact, query, op: rows}]`,
lead ruling (a); fact names are code-known: `schema2.FACT_NAMES`). Pure; collector-side code may
call it.

`facts_from(declared, results, previous)` → the binding's `detected_facts` after one collection:
- a declared query that answered `ok` sets its fact (`op: rows`: true when it returned at least
  one row, false when none);
- a query that failed, timed out, was denied, is `not_present` / `unsupported_version`, was
  truncated or did not run in this collection **keeps the previous value** (absent stays absent):
  an error never flips a fact to false;
- every other key of `previous` (the version probe's `edition` / `platform` / `build`) is kept.

Returns None when nothing changes, so the caller writes only on a change."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any


def _status(r: Any) -> str | None:
    return r.get("status") if isinstance(r, Mapping) else getattr(r, "status", None)


def _rows(r: Any) -> list[Any]:
    rows = r.get("rows") if isinstance(r, Mapping) else getattr(r, "rows", None)
    return list(rows or [])


def _truncated(r: Any) -> bool:
    t = r.get("truncated") if isinstance(r, Mapping) else getattr(r, "truncated", False)
    return bool(t)


def facts_from(
    declared: Iterable[Mapping[str, Any]] | None,
    results: Mapping[str, Any],
    previous: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    """`declared`: the snapshot template's `facts` (or None); `results`: this collection's
    results of the binding by query id (`QueryResult` or its dict); `previous`: the stored
    `detected_facts`. The new `detected_facts`, or None when unchanged."""
    out = dict(previous or {})
    for d in declared or []:
        r = results.get(str(d.get("query")))
        if r is None or _status(r) != "ok" or _truncated(r):
            continue  # keep the previous value: an error never flips a fact
        if d.get("op") == "rows":
            out[str(d["fact"])] = bool(_rows(r))
    return out if out != dict(previous or {}) else None
