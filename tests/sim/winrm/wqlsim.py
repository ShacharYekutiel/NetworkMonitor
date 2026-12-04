"""[infra-S3] S3-Q0 — the WS-Man simulator's WQL evaluator (standard library only).

Accepts the forms the product's builder emits (backend/netmon/infra/winrm/wql.py) and a little more:

    SELECT <* | prop, prop, …> FROM <Class> [WHERE <term> [AND <term>]…]
    term := prop (= | <> | != | < | > | <= | >=) literal
          | prop LIKE "pattern"          (% any, _ one, [x] a character class; the builder's [%] [_] [[] escapes)
          | prop IS [NOT] NULL
          | ( prop = literal [OR prop = literal]… )
    literal := "string with \\" and \\\\ escapes" | 'string' | integer | decimal | TRUE | FALSE

String comparison is case-insensitive (as WMI). Anything else → `WqlSyntax` (the server answers the WMI
"invalid query" fault, 0x80041017).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

TOKEN = re.compile(
    r"""\s*(?:
        (?P<str>"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')
      | (?P<num>-?\d+(?:\.\d+)?)
      | (?P<op><>|!=|<=|>=|=|<|>)
      | (?P<punct>[(),*])
      | (?P<word>[A-Za-z_][A-Za-z0-9_]*)
    )""",
    re.VERBOSE,
)


class WqlSyntax(ValueError):
    pass


@dataclass
class Query:
    cls: str
    properties: list[str] | None  # None: *
    where: list[Any]  # AND list of terms; an OR group is ("or", [terms])


def tokens(text: str) -> list[tuple[str, str]]:
    out = []
    pos = 0
    text = text.strip()
    while pos < len(text):
        m = TOKEN.match(text, pos)
        if not m or m.end() == pos:
            raise WqlSyntax(f"unexpected text at {pos}")
        kind = m.lastgroup or ""
        out.append((kind, m.group(kind)))
        pos = m.end()
    return out


def _unquote(s: str) -> str:
    body = s[1:-1]
    return re.sub(r"\\(.)", r"\1", body)


def _literal(tok: tuple[str, str]) -> Any:
    kind, v = tok
    if kind == "str":
        return _unquote(v)
    if kind == "num":
        return float(v) if "." in v else int(v)
    if kind == "word" and v.upper() in ("TRUE", "FALSE"):
        return v.upper() == "TRUE"
    raise WqlSyntax(f"expected a literal, got {v!r}")


def parse(text: str) -> Query:
    t = tokens(text)
    i = 0

    def peek(k: int = 0) -> tuple[str, str]:
        return t[i + k] if i + k < len(t) else ("eof", "")

    def word(w: str) -> None:
        nonlocal i
        if peek()[0] != "word" or peek()[1].upper() != w:
            raise WqlSyntax(f"expected {w}")
        i += 1

    word("SELECT")
    props: list[str] | None = []
    if peek() == ("punct", "*"):
        props = None
        i += 1
    else:
        while True:
            k, v = peek()
            if k != "word":
                raise WqlSyntax("expected a property name")
            props.append(v)
            i += 1
            if peek() == ("punct", ","):
                i += 1
                continue
            break
    word("FROM")
    k, cls = peek()
    if k != "word":
        raise WqlSyntax("expected a class name")
    i += 1
    where: list[Any] = []

    def term() -> Any:
        nonlocal i
        if peek() == ("punct", "("):
            i += 1
            alts = []
            while True:
                alts.append(simple())
                if peek()[0] == "word" and peek()[1].upper() == "OR":
                    i += 1
                    continue
                break
            if peek() != ("punct", ")"):
                raise WqlSyntax("expected )")
            i += 1
            return ("or", alts)
        return simple()

    def simple() -> Any:
        nonlocal i
        k, prop = peek()
        if k != "word":
            raise WqlSyntax("expected a property name")
        i += 1
        k, v = peek()
        if k == "op":
            i += 1
            lit = _literal(peek())
            i += 1
            return (prop, "<>" if v == "!=" else v, lit)
        if k == "word" and v.upper() == "LIKE":
            i += 1
            kk, s = peek()
            if kk != "str":
                raise WqlSyntax("LIKE needs a string")
            i += 1
            return (prop, "LIKE", _unquote(s))
        if k == "word" and v.upper() == "IS":
            i += 1
            neg = False
            if peek()[0] == "word" and peek()[1].upper() == "NOT":
                neg = True
                i += 1
            word("NULL")
            return (prop, "IS NOT NULL" if neg else "IS NULL", None)
        raise WqlSyntax(f"unexpected {v!r}")

    if peek()[0] == "word" and peek()[1].upper() == "WHERE":
        i += 1
        while True:
            where.append(term())
            if peek()[0] == "word" and peek()[1].upper() == "AND":
                i += 1
                continue
            break
    if peek()[0] != "eof":
        raise WqlSyntax(f"unexpected {peek()[1]!r}")
    return Query(cls, props, where)


def like_regex(pattern: str) -> re.Pattern[str]:
    out = []
    j = 0
    while j < len(pattern):
        c = pattern[j]
        if c == "[":
            end = pattern.find("]", j + 2 if pattern[j + 1 : j + 2] == "]" else j + 1)
            if end < 0:
                raise WqlSyntax("unclosed [ in LIKE")
            inner = pattern[j + 1 : end]
            out.append(re.escape(inner) if len(inner) == 1 else "[" + inner.replace("\\", "\\\\") + "]")
            j = end + 1
            continue
        out.append(".*" if c == "%" else "." if c == "_" else re.escape(c))
        j += 1
    return re.compile("^" + "".join(out) + "$", re.IGNORECASE | re.DOTALL)


def properties_of(q: Query) -> set[str]:
    names = set(q.properties or [])
    for t in q.where:
        for s in t[1] if t[0] == "or" else [t]:
            names.add(s[0])
    return names


DMTF_RE = re.compile(r"^(\d{14})\.(\d{6})([+-])(\d{3})$")  # yyyymmddHHMMSS.mmmmmm+UUU (offset in minutes)


def as_instant(v: Any) -> datetime | None:
    """A datetime in either form WMI uses: DMTF (`20261204094500.000000+000`, WQL literals) or ISO 8601
    (`2026-12-04T09:45:00Z`, how WinRM answers `<cim:Datetime>`); None for anything else."""
    if not isinstance(v, str):
        return None
    m = DMTF_RE.match(v)
    if m:
        base = datetime.strptime(m.group(1), "%Y%m%d%H%M%S").replace(microsecond=int(m.group(2)))
        off = int(m.group(4)) * (1 if m.group(3) == "+" else -1)
        return base.replace(tzinfo=timezone(timedelta(minutes=off)))
    if "T" in v and re.match(r"^\d{4}-\d\d-\d\dT", v):
        try:
            d = datetime.fromisoformat(v)
        except ValueError:
            return None
        return d if d.tzinfo else d.replace(tzinfo=UTC)
    return None


def _norm(v: Any) -> Any:
    if isinstance(v, str):
        return v.casefold()
    if isinstance(v, bool):
        return int(v)
    return v


def _cmp(value: Any, op: str, lit: Any) -> bool:
    if op == "IS NULL":
        return value is None
    if op == "IS NOT NULL":
        return value is not None
    if value is None:
        return False
    if op == "LIKE":
        return bool(like_regex(lit).match(str(value)))
    ta, tb = as_instant(value), as_instant(lit)
    if ta is not None and tb is not None:  # datetimes compare as instants, whatever their forms
        a, b = ta, tb
        return {"=": a == b, "<>": a != b, "<": a < b, ">": a > b, "<=": a <= b, ">=": a >= b}[op]
    a, b = _norm(value), _norm(lit)
    if isinstance(a, str) != isinstance(b, str):  # "3" vs 3: compare as text
        a, b = str(a).casefold(), str(b).casefold()
    try:
        return {"=": a == b, "<>": a != b, "<": a < b, ">": a > b, "<=": a <= b, ">=": a >= b}[op]
    except TypeError:
        return False


def matches(row: dict[str, Any], where: list[Any]) -> bool:
    for t in where:
        alts = t[1] if t[0] == "or" else [t]
        if not any(_cmp(_get(row, s[0]), s[1], s[2]) for s in alts):
            return False
    return True


def _get(row: dict[str, Any], prop: str) -> Any:
    for k, v in row.items():
        if k.lower() == prop.lower():
            return v
    return None
