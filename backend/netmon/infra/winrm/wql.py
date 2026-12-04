"""[infra-S3] WQL text from typed fields (architecture § IT.8.4). Pure; collector code.

The WS-Man client sends WQL only as built here: `SELECT <properties> FROM <class> [WHERE …]`.
Identifiers (class, properties) must match the identifier syntax; values are typed scalars:

- strings in double quotes, `\\` and `"` escaped with a backslash; control characters refused;
- `prefix` → `LIKE "abc%"` with the LIKE metacharacters `%`, `_`, `[` escaped as `[%]`, `[_]`,
  `[[]` (and the result string-escaped as above);
- numbers as literals (no NaN / infinity), booleans `TRUE` / `FALSE`, `None` → `IS NULL` /
  `IS NOT NULL` (`eq` / `ne` only);
- `in` → `(p = v1 OR p = v2 …)` (WQL has no IN), ≤ 50 values.

An instance name or any row value is never put into a request (the callers pass template
values only). S3-03 adds `{param}` values (typed by their declaration) on top of this."""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
NAMESPACE_RE = re.compile(r"^root(/[A-Za-z0-9_]{1,64}){0,6}$")
OPS = {"eq": "=", "ne": "<>", "lt": "<", "gt": ">", "le": "<=", "ge": ">="}
ALL_OPS = (*OPS, "prefix", "in")
MAX_TERMS = 8
MAX_IN = 50
MAX_PROPERTIES = 32
MAX_STRING = 1024
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


class WqlError(ValueError):
    """A value or identifier that cannot be put into WQL (the message names it, never a
    secret: only template values reach here)."""


def identifier(name: Any, what: str = "identifier") -> str:
    if not isinstance(name, str) or not IDENT_RE.match(name):
        raise WqlError(f"invalid {what}: must match {IDENT_RE.pattern}")
    return name


def namespace(ns: Any) -> str:
    if not isinstance(ns, str) or not NAMESPACE_RE.match(ns):
        raise WqlError(f"invalid namespace: must match {NAMESPACE_RE.pattern}")
    return ns


def string_literal(value: str) -> str:
    if len(value) > MAX_STRING:
        raise WqlError(f"a WQL string is limited to {MAX_STRING} characters")
    if _CONTROL.search(value):
        raise WqlError("a WQL string may not contain control characters")
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def like_prefix(value: str) -> str:
    """`abc` → `"abc%"` with `[`, `%`, `_` escaped as LIKE character classes."""
    esc = value.replace("[", "[[]").replace("%", "[%]").replace("_", "[_]")
    return string_literal(esc + "%")


def literal(value: Any) -> str:
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise WqlError("a WQL number must be finite")
        return repr(value)
    if isinstance(value, str):
        return string_literal(value)
    raise WqlError("a WQL value must be a string, number or boolean")


def term(t: Mapping[str, Any]) -> str:
    prop = identifier(t.get("property"), "property")
    op = t.get("op")
    value = t.get("value")
    if op in OPS:
        if value is None:
            if op not in ("eq", "ne"):
                raise WqlError(f"{op} needs a value")
            return f"{prop} IS {'NOT ' if op == 'ne' else ''}NULL"
        return f"{prop} {OPS[op]} {literal(value)}"
    if op == "prefix":
        if not isinstance(value, str):
            raise WqlError("prefix needs a string")
        return f"{prop} LIKE {like_prefix(value)}"
    if op == "in":
        if not isinstance(value, list | tuple) or not 1 <= len(value) <= MAX_IN:
            raise WqlError(f"in needs a list of 1-{MAX_IN} values")
        return "(" + " OR ".join(f"{prop} = {literal(v)}" for v in value) + ")"
    raise WqlError(f"invalid op: must be one of {', '.join(ALL_OPS)}")


def select(cls: str, properties: Sequence[str], where: Iterable[Mapping[str, Any]] = ()) -> str:
    """The WQL text of one query (terms joined with AND)."""
    identifier(cls, "class")
    if not properties or len(properties) > MAX_PROPERTIES:
        raise WqlError(f"properties must be a list of 1-{MAX_PROPERTIES} identifiers")
    props = ", ".join(identifier(p, "property") for p in properties)
    terms = list(where)
    if len(terms) > MAX_TERMS:
        raise WqlError(f"at most {MAX_TERMS} where terms")
    text = f"SELECT {props} FROM {cls}"
    if terms:
        text += " WHERE " + " AND ".join(term(t) for t in terms)
    return text


# ------------------------------------------------------------------ [S3-03] load-time checks
SCALAR_PARAM_TYPES = ("string", "integer", "number", "boolean", "enum")
LIST_PARAM_TYPES = ("string_list",)


def check_where(
    v: Any, path: str
) -> tuple[list[dict[str, Any]], list[tuple[str, str, tuple[str, ...]]]]:
    """A template's `where` (≤ 8 terms `{property, op, value}`; value a scalar, a list ≤ 50
    for `in`, or `{param: key}`) → (normalised terms, param fields `(path, key, types)`).
    The literal values are checked by building their WQL now (the same code as at run time)."""
    from netmon.infra import denylist
    from netmon.infra.kinds.base import (
        PARAM_KEY_RE,
        KindFieldError,
        join,
        known_keys,
        mapping,
        param_ref,
    )

    if v is None:
        return [], []
    if not isinstance(v, list) or len(v) > MAX_TERMS:
        raise KindFieldError(path, f"invalid value: must be a list of at most {MAX_TERMS} terms")
    terms: list[dict[str, Any]] = []
    params: list[tuple[str, str, tuple[str, ...]]] = []
    for i, t in enumerate(v):
        p = join(path, i)
        d = mapping(t, p)
        known_keys(d, p, ("property", "op", "value"))
        for k in ("property", "op"):
            if k not in d:
                raise KindFieldError(p, f"missing key: {k}")
        prop = d["property"]
        if not isinstance(prop, str) or not IDENT_RE.match(prop):
            raise KindFieldError(join(p, "property"), f"invalid property name: {prop}")
        if denylist.wmi_property_denied(prop):
            raise KindFieldError(join(p, "property"), denylist.wmi_message(prop))
        op = d["op"]
        if op not in ALL_OPS:
            raise KindFieldError(
                join(p, "op"), f"invalid value: must be one of {', '.join(ALL_OPS)}"
            )
        val = d.get("value")
        ref = param_ref(val)
        if ref is not None:
            if not PARAM_KEY_RE.match(ref):
                raise KindFieldError(
                    join(p, "value"), f"invalid value: invalid parameter name: {ref}"
                )
            types = LIST_PARAM_TYPES if op == "in" else SCALAR_PARAM_TYPES
            params.append((f"where[{i}].value", ref, types))
            terms.append({"property": prop, "op": op, "value": {"param": ref}})
            continue
        norm = {
            "property": prop,
            "op": op,
            "value": list(val) if isinstance(val, list | tuple) else val,
        }
        try:
            term(norm)
        except WqlError as exc:
            raise KindFieldError(join(p, "value"), f"invalid value: {exc}") from None
        terms.append(norm)
    return terms, params
