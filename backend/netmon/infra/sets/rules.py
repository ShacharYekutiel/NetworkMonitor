"""[infra-F0] Instance-set rules `{field, op, value}` over one result row (data-model
§ `instance_sets[]`). Pure; params are already substituted (the binding snapshot).

Readings (the same as F0-07a's first version in `bindings/preview.py`, which moves here):
string comparisons are case-insensitive; numbers compare as floats; booleans only equal
booleans; a missing field matches only `ne` / `not_in`; a set without `auto_add` monitors every
row it keeps (the template gave no filter)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from netmon.util.saferegex import compile_safe


def _num(v: Any) -> float | None:
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, int | float):
        return float(v)
    try:
        return float(str(v).strip())
    except ValueError:
        return None


def _norm(v: Any) -> Any:
    if isinstance(v, bool) or v is None:
        return v
    if isinstance(v, int | float):
        return float(v)
    return str(v).strip().lower()


def rule_matches(rule: Mapping[str, Any], row: Mapping[str, Any]) -> bool:
    op = rule["op"]
    value = rule["value"]
    cell = row.get(rule["field"])
    if op == "equals":
        return cell is not None and _norm(cell) == _norm(value)
    if op == "ne":
        return cell is None or _norm(cell) != _norm(value)
    if op in ("in", "not_in"):
        inside = cell is not None and _norm(cell) in {_norm(x) for x in (value or [])}
        return inside if op == "in" else not inside
    if op == "prefix":
        return cell is not None and str(cell).lower().startswith(str(value).lower())
    if op == "regex":
        if cell is None:
            return False
        text = str(cell)
        rx = compile_safe(str(value), ignorecase=False, max_input=max(len(text), 1))
        return rx is not None and rx.search(text) is not None
    if op in ("gt", "lt"):
        a, b = _num(cell), _num(value)
        if a is None or b is None:
            return False
        return a > b if op == "gt" else a < b
    return False


def rules_match_all(rules: list[Mapping[str, Any]], row: Mapping[str, Any]) -> bool:
    return all(rule_matches(r, row) for r in rules)


def is_excluded(exclude: list[Mapping[str, Any]] | None, row: Mapping[str, Any]) -> bool:
    """`exclude`: any one rule excludes the row."""
    return bool(exclude) and any(rule_matches(r, row) for r in exclude or [])


def auto_add_matches(
    auto_add: list[list[Mapping[str, Any]]] | None,
    exclude: list[Mapping[str, Any]] | None,
    row: Mapping[str, Any],
) -> bool:
    """`auto_add` = rule lists OR-ed (each list AND-ed), after `exclude`."""
    if is_excluded(exclude, row):
        return False
    if not auto_add:
        return True
    return any(rules_match_all(lst, row) for lst in auto_add)
