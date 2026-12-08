"""[infra-S2] Field conversions of `rest_get` extracts (architecture § IT.7.2). Pure.

- `duration_s`: an ISO 8601 duration `P[nW][nD]T[nH][nM][nS]` → seconds (a week is 7 days);
  months, years (no fixed length) and negative durations → null, counted as unconvertible
  (`failed`) so the query's result says so — never a silent null (lead ruling on S2-02 reading 1).
- `{scale: n}`: a number × n (e.g. 0.001 for µs → ms).
- `present`: true when the pointer resolves to a non-null value.
- `join`: a list of scalars → `,`-joined (≤ 16 items, as S1); `{join: {key: k}}` joins the
  member `k` of a list of objects (ONTAP `aggregates: [{name}]`, a FlexGroup's several local
  tiers; S2-08 follow-up).
- `{format: "{/svm/name}:{}"}`: a label built from the record — `{}` is the field's own value,
  `{/pointer}` a value of the same record; every part must be a present scalar, else null and
  counted as unconvertible (S2-08 follow-up: names unique only per SVM / node). A list of 1-3
  formats is tried in order, the first whose parts are all present wins (owner finding
  2026-12-07: a cluster-scoped LIF has no `svm` — `["{/svm/name}:{}", "{}"]`).
- `first`: the first element of a list.
- `{pct_of: {whole: <pointer>}}`: 100 × value / whole (pointer into the same record); null
  when whole ≤ 0 or either is not a number.
- `{map: {<value>: <result>}}`: a scalar's text (booleans true / false) looked up; a value not
  listed (or not a scalar) → null, a defined null (owner finding 2026-12-07: ONTAP before
  `ha.takeover_check` reports `ha.takeover.state` only)."""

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


MAP_MAX = 32
MAP_TEXT_MAX = 128
FORMAT_PART = re.compile(r"\{(/[^{}]*)?\}")
FORMAT_MAX = 200
FORMAT_POINTERS = 4
FORMAT_ALTERNATIVES = 3


def format_pointers(fmt: str) -> list[str]:
    """The record pointers a format names (`{}` excluded), in order."""
    return [m.group(1) for m in FORMAT_PART.finditer(fmt) if m.group(1)]


def _scalar_text(v: Any) -> str | None:
    if v is None or isinstance(v, dict | list):
        return None
    if isinstance(v, bool):
        return "true" if v else "false"
    return str(v)


def scalar_text(v: Any) -> str | None:
    """The text a scalar is matched / printed by (booleans true / false); None otherwise."""
    return _scalar_text(v)


def format_value(fmt: str | list[str], value: Any, record: Any) -> str | None:
    if isinstance(fmt, list):  # alternatives: the first that resolves
        for f in fmt:
            out = format_value(str(f), value, record)
            if out is not None:
                return out
        return None
    from netmon.infra.kinds.http_get import _MISSING, resolve_pointer

    out: list[str] = []
    pos = 0
    for m in FORMAT_PART.finditer(fmt):
        out.append(fmt[pos : m.start()])
        part = value if m.group(1) is None else resolve_pointer(record, m.group(1))
        t = None if part is _MISSING else _scalar_text(part)
        if t is None:  # absent (_MISSING / None) or not a scalar
            return None
        out.append(t)
        pos = m.end()
    out.append(fmt[pos:])
    return "".join(out)


def failed(conv: Any, value: Any, result: Any) -> bool:
    """A value was there but could not be converted (`duration_s` / `scale` / `format` only:
    `pct_of` with a zero whole and the other conversions have a defined null)."""
    if value is None or result is not None:
        return False
    return conv == "duration_s" or (
        isinstance(conv, Mapping) and ("scale" in conv or "format" in conv)
    )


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
    if isinstance(conv, Mapping) and "join" in conv:
        if not isinstance(value, list):
            return None
        key = str(conv["join"]["key"])
        items = [
            str(x[key])
            for x in value
            if isinstance(x, Mapping)
            and x.get(key) is not None
            and not isinstance(x[key], dict | list)
        ]
        return ",".join(items[:JOIN_MAX])
    if isinstance(conv, Mapping) and "format" in conv:
        f = conv["format"]
        return format_value(f if isinstance(f, list) else str(f), value, record)
    if isinstance(conv, Mapping) and "map" in conv:
        key = _scalar_text(value)
        return None if key is None else conv["map"].get(key)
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
