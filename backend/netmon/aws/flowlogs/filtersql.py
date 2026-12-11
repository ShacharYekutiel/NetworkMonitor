"""[1.10.0 search] Compile a resolved filter AST to a SQL condition over `aws_flow_records`
(architecture § 15.2.25 / § 15.2.26, data-model "Compile" vectors). Pure.

Only constant fragments are written here: the column names of `COLUMNS`, the operators of the
table below, `AND` / `OR` / `NOT`, parentheses. Every value is a bind parameter (`:p1`, `:p2`, …
in order) with an explicit cast where the type is not a column's own; no request text ever
becomes SQL (a test walks the SQL of a fuzzed corpus against this allowlist)."""

from __future__ import annotations

from typing import Any

from netmon.aws.flowlogs import filterlang as fl

COLUMNS = (
    "src_ip",
    "dst_ip",
    "src_port",
    "dst_port",
    "protocol",
    "action",
    "direction",
    "flow_direction",
    "tcp_flags",
    "exporter_id",
    "if_index",
    "source_id",
)
ALIASES = ("r",)  # the only table alias a caller may pass
ACTION = {"accept": 1, "reject": 2}
DIRECTION = {"in": 1, "out": 2}
FLOW_DIRECTION = {"ingress": 1, "egress": 2}


class Params:
    """`p1`, `p2`, … in order (shared by a filter and its mirror in one statement)."""

    def __init__(self, start: int = 0) -> None:
        self.n = start
        self.values: dict[str, Any] = {}

    def add(self, v: Any) -> str:
        self.n += 1
        name = f"p{self.n}"
        self.values[name] = v
        return f":{name}"


def _col(a: str, c: str) -> str:
    assert a in ALIASES and c in COLUMNS, (a, c)  # never request text
    return f"{a}.{c}"


def _ip(a: str, col: str, v: tuple[str, str], p: Params) -> str:
    kind, txt = v
    if kind == "addr":
        return f"{_col(a, col)} = CAST({p.add(txt)} AS inet)"
    return f"{_col(a, col)} <<= CAST({p.add(txt)} AS cidr)"


def _port(a: str, col: str, v: Any, p: Params, pp: tuple[str, ...] | None = None) -> str:
    if isinstance(v, tuple):
        lo, hi = pp or (p.add(v[1]), p.add(v[2]))
        return f"({_col(a, col)} BETWEEN {lo} AND {hi})"
    return f"{_col(a, col)} = {pp[0] if pp else p.add(v)}"


def _value(a: str, f: str, val: fl.Value, exp: Any, p: Params) -> tuple[str, bool]:
    """(expression, wrapped): `wrapped` = already one parenthesised group."""
    v = val.v
    if f in ("src_ip", "dst_ip"):
        return _ip(a, f, v, p), False
    if f == "ip":
        kind, txt = v
        ph = p.add(txt)
        cast, op = ("inet", "=") if kind == "addr" else ("cidr", "<<=")
        return (
            f"({_col(a, 'src_ip')} {op} CAST({ph} AS {cast}) OR "
            f"{_col(a, 'dst_ip')} {op} CAST({ph} AS {cast}))"
        ), True
    if f in ("src_port", "dst_port"):
        return _port(a, f, v, p), isinstance(v, tuple)
    if f == "port":
        pp = (p.add(v[1]), p.add(v[2])) if isinstance(v, tuple) else (p.add(v),)
        return f"({_port(a, 'src_port', v, p, pp)} OR {_port(a, 'dst_port', v, p, pp)})", True
    if f == "protocol":
        return f"{_col(a, 'protocol')} = {p.add(int(v))}", False
    if f == "action":
        return f"{_col(a, 'action')} = {p.add(ACTION[v])}", False
    if f == "direction":
        return f"{_col(a, 'direction')} = {p.add(DIRECTION[v])}", False
    if f == "flow_direction":
        return f"{_col(a, 'flow_direction')} = {p.add(FLOW_DIRECTION[v])}", False
    if f == "tcp_flags":
        kind, n = v
        if kind == "exact":
            return f"{_col(a, 'tcp_flags')} = {p.add(int(n))}", False
        ph = p.add(int(n))
        return f"({_col(a, 'tcp_flags')} & {ph}) = {ph}", False
    # named fields: the resolved expansion, one group of alternatives
    parts: list[str] = []
    if exp is not None:
        if exp.exporters:
            parts.append(f"{_col(a, 'exporter_id')} = ANY({p.add(list(exp.exporters))})")
        for eids, ifs in exp.pairs:
            parts.append(
                f"({_col(a, 'exporter_id')} = ANY({p.add(list(eids))}) AND "
                f"{_col(a, 'if_index')} = ANY({p.add(list(ifs))}))"
            )
        if exp.sources:
            parts.append(f"{_col(a, 'source_id')} = ANY({p.add(list(exp.sources))})")
    if not parts:
        return "(FALSE)", True  # an id with no data: matches nothing
    return "(" + " OR ".join(parts) + ")", True


def _wrap(e: tuple[str, bool]) -> str:
    return e[0] if e[1] else f"({e[0]})"


def _node(n: fl.Node, a: str, p: Params) -> tuple[str, bool]:
    if isinstance(n, fl.Cmp):
        assert n.field in fl.FIELDS, n.field
        exps = n.resolved or [None] * len(n.values)
        vals = [_value(a, n.field, v, e, p) for v, e in zip(n.values, exps, strict=True)]
        if len(vals) == 1:
            return vals[0]
        return "(" + " OR ".join(v[0] for v in vals) + ")", True
    if isinstance(n, fl.Not):
        return f"(NOT {_wrap(_node(n.child, a, p))})", True
    sep = " AND " if n.op == "and" else " OR "
    return "(" + sep.join(_node(c, a, p)[0] for c in n.children) + ")", True


def compile(
    node: fl.Node | None, alias: str = "r", params: Params | None = None
) -> tuple[str, dict[str, Any]]:
    """(SQL condition, params); an empty filter is `TRUE`."""
    assert alias in ALIASES
    p = params or Params()
    if node is None:
        return "TRUE", p.values
    return _wrap(_node(node, alias, p)), p.values
