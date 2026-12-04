"""[infra-S2] Field conversions of `rest_get` extracts (architecture § IT.7.2). Pure.

- `duration_s`: an ISO 8601 duration `P[nW][nD]T[nH][nM][nS]` → seconds (a week is 7 days);
  months, years (no fixed length) and negative durations → null, counted as unconvertible
  (`failed`) so the query's result says so — never a silent null (lead ruling on S2-02 reading 1).
- `{scale: n}`: a number × n (e.g. 0.001 for µs → ms).
- `present`: true when the pointer resolves to a non-null value.
- `join`: a list of scalars → `,`-joined (≤ 16 items, as S1).
- `first`: the first element of a list.
- `{pct_of: {whole: <pointer>}}`: 100 × value / whole (pointer into the same record); null
  when whole ≤ 0 or either is not a number."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

JOIN_MAX = 16
_DURATION = re.compile(
    r"^P(?:(?P<w>\d+(?:\.\d+)?)W)?(?:(?P<d>\d+(?:\.\d+)?)D)?"
    r"(?:T(?:(?P<h>\d+(?:\.\d+)?)H)?(?:(?P<m>\d+(?:\.\d+)?)M)?(?:(?P<s>\d+(?:\.\d+)?)S)?)?$"
)


def _num(v: Any) -> float | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, int | float):
        return float(v)
    if isinstance(v, str):
        try:
            return float(v)
        except ValueError:
            return None
    return None


def duration_s(v: Any) -> float | None:
    if not isinstance(v, str) or v in ("P", "PT") or v.endswith("T"):
        return None
    m = _DURATION.match(v.strip())
    if m is None:
        return None
    w, d, h, mi, s = (float(m.group(k) or 0) for k in ("w", "d", "h", "m", "s"))
    total = w * 604800 + d * 86400 + h * 3600 + mi * 60 + s
    return int(total) if total.is_integer() else total


def failed(conv: Any, value: Any, result: Any) -> bool:
    """A value was there but could not be converted (`duration_s` / `scale` only: `pct_of`
    with a zero whole and the other conversions have a defined null)."""
    if value is None or result is not None:
        return False
    return conv == "duration_s" or (isinstance(conv, Mapping) and "scale" in conv)


def apply(conv: Any, value: Any, record: Any) -> Any:
    """`value` (None when the pointer did not resolve) converted by `conv`."""
    if conv == "duration_s":
        return duration_s(value)
    if conv == "present":
        return value is not None
    if conv == "first":
        return value[0] if isinstance(value, list) and value else None
    if conv == "join":
        if not isinstance(value, list):
            return value
        items = [str(x) for x in value if x is not None and not isinstance(x, dict | list)]
        return ",".join(items[:JOIN_MAX])
    if isinstance(conv, Mapping) and "scale" in conv:
        n = _num(value)
        return None if n is None else n * float(conv["scale"])
    if isinstance(conv, Mapping) and "pct_of" in conv:
        from netmon.infra.kinds.http_get import resolve_pointer

        whole = _num(resolve_pointer(record, str(conv["pct_of"]["whole"])))
        n = _num(value)
        if n is None or whole is None or whole <= 0:
            return None
        return round(100.0 * n / whole, 4)
    return value
