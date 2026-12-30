"""[1.10.0 search] The flow-log filter language (architecture § 15.2.25, data-model "[search] Pure
vectors"). Pure: lexer, parser, AST, value checks, analysis. No I/O.

    filter      = [ or_expr ] ;
    or_expr     = and_expr { "OR" and_expr } ;
    and_expr    = not_expr { "AND" not_expr } ;       (no implicit AND)
    not_expr    = "NOT" not_expr | primary ;
    primary     = "(" or_expr ")" | comparison ;
    comparison  = field ( "=" | "!=" ) value | field [ "NOT" ] "IN" "(" value { "," value } ")" ;

Positions are offsets in Unicode code points of the submitted text (Python `str` indexes); the
frontend converts them to UTF-16. `a != v` is `NOT a = v`; `a NOT IN (…)` is `NOT a IN (…)`.
Values are typed and checked here; names (instance, ENI, subnet, VPC, account, source) are
resolved by `filterresolve`, compiled by `filtersql`."""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass, field
from typing import Any

# ---------------------------------------------------------------- fields
FIELDS: tuple[str, ...] = (
    "src_ip",
    "dst_ip",
    "ip",
    "src_port",
    "dst_port",
    "port",
    "protocol",
    "action",
    "direction",
    "flow_direction",
    "tcp_flags",
    "instance",
    "eni",
    "subnet",
    "vpc",
    "account",
    "region",
    "source",
)
ALIASES: dict[str, str] = {
    **{f: f for f in FIELDS},
    "srcaddr": "src_ip",
    "dstaddr": "dst_ip",
    "srcport": "src_port",
    "dstport": "dst_port",
    "flow-direction": "flow_direction",
    "flowdirection": "flow_direction",
    "tcp-flags": "tcp_flags",
    "tcpflags": "tcp_flags",
    "instance-id": "instance",
    "instanceid": "instance",
    "interface-id": "eni",
    "interfaceid": "eni",
    "subnet-id": "subnet",
    "subnetid": "subnet",
    "vpc-id": "vpc",
    "vpcid": "vpc",
    "account-id": "account",
    "accountid": "account",
}
IP_FIELDS = ("src_ip", "dst_ip", "ip")
PORT_FIELDS = ("src_port", "dst_port", "port")
NAMED_FIELDS = ("instance", "eni", "subnet", "vpc", "account", "region", "source")
COARSE_FIELDS = {
    "account": "account_id",
    "region": "region",
    "vpc": "vpc_id",
    "subnet": "subnet_id",
    "eni": "eni_id",
    "source": "source_id",
    "action": "action",
}
MIRROR = {
    "src_ip": "dst_ip",
    "dst_ip": "src_ip",
    "src_port": "dst_port",
    "dst_port": "src_port",
}
PROTOCOLS = {
    "tcp": 6,
    "udp": 17,
    "icmp": 1,
    "icmpv6": 58,
    "gre": 47,
    "esp": 50,
    "ah": 51,
    "sctp": 132,
    "ipv6": 41,
}
TCP_FLAGS = {"fin": 1, "syn": 2, "rst": 4, "syn-ack": 18}
RULES = {
    "ip": "an IPv4 / IPv6 address or a CIDR block (e.g. 10.0.0.0/8)",
    "port": "0–65535 or a range a-b",
    "protocol": "a number 0–255 or one of " + ", ".join(PROTOCOLS),
    "action": "ACCEPT or REJECT",
    "direction": "in or out",
    "flow_direction": "ingress or egress",
    "tcp_flags": "a number 0–255 (exact) or one of fin, syn, rst, syn-ack (contains)",
    "region": "an AWS region code (e.g. eu-west-1)",
    "name": "a name or an id",
}
DESCRIPTIONS = {  # the field list of `/suggest?field=fields` (en; the UI has en / he)
    "instance": "EC2 instance (name or i-… id)",
    "ip": "source or destination address or CIDR",
    "src_ip": "source address or CIDR",
    "dst_ip": "destination address or CIDR",
    "port": "source or destination port or range",
    "src_port": "source port or range",
    "dst_port": "destination port or range",
    "protocol": "IP protocol (tcp, udp, icmp, … or a number)",
    "action": "ACCEPT or REJECT",
    "direction": "in (into the ENI) or out (out of the ENI)",
    "eni": "network interface (name or eni-… id)",
    "subnet": "subnet (name or subnet-… id)",
    "vpc": "VPC (name or vpc-… id)",
    "account": "AWS account (name or 12-digit id)",
    "region": "AWS region code",
    "source": "flow-log source (name or id)",
    "flow_direction": "AWS flow-direction field: ingress or egress",
    "tcp_flags": "TCP flags: a number (exact) or fin / syn / rst / syn-ack (contains)",
}
KEYWORDS = ("AND", "OR", "NOT", "IN")
_STOP = set(" \t\r\n\f\v(),=!\"'")
DEFAULT_LIMITS = {
    "cloud_traffic_filter_max_chars": 2000,
    "cloud_traffic_filter_max_terms": 64,
    "cloud_traffic_filter_max_depth": 16,
    "cloud_traffic_filter_max_in_values": 256,
}


# ---------------------------------------------------------------- grammars (scopes)
# [1.10.0 search, on-prem] One language, two field sets: the AWS scope (`CLOUD`, the tables above,
# unchanged) and the device scope (`DEVICE`: NetFlow v5 / v9, IPFIX, sFlow conversations of the
# flow collector, architecture § 15.2.34). The lexer, the parser, the limits, the errors, the
# rendering and the analysis are shared; a grammar only says which fields exist, their aliases,
# which are names, which are coarse and which are known but not kept by that scope.
@dataclass(frozen=True)
class Grammar:
    scope: str
    fields: tuple[str, ...]
    aliases: dict[str, str]
    named: tuple[str, ...]
    coarse: dict[str, str]
    mirror: dict[str, str]
    descriptions: dict[str, str]
    # a field of the other scope (or of the language) this scope does not keep → the error
    # `field_unavailable` with this reason instead of `unknown_field`
    unavailable: dict[str, str] = field(default_factory=dict)


CLOUD = Grammar("cloud", FIELDS, ALIASES, NAMED_FIELDS, COARSE_FIELDS, MIRROR, DESCRIPTIONS)

DEVICE_FIELDS: tuple[str, ...] = (
    "src_ip",
    "dst_ip",
    "ip",
    "src_port",
    "dst_port",
    "port",
    "protocol",
    "exporter",
    "in_if",
    "out_if",
    "interface",
)
DEVICE_NAMED = ("exporter", "in_if", "out_if", "interface")
_NOT_KEPT = "not kept by the on-prem flow summaries"
DEVICE = Grammar(
    "device",
    DEVICE_FIELDS,
    {
        **{f: f for f in DEVICE_FIELDS},
        "srcaddr": "src_ip",
        "dstaddr": "dst_ip",
        "srcport": "src_port",
        "dstport": "dst_port",
        "device": "exporter",
        "input": "in_if",
        "output": "out_if",
        "ingress_if": "in_if",
        "egress_if": "out_if",
        "if": "interface",
    },
    DEVICE_NAMED,
    {"exporter": "exporter_id"},
    {**MIRROR, "in_if": "out_if", "out_if": "in_if"},
    {
        "exporter": "flow exporter: device name or exporter address",
        "ip": "source or destination address or CIDR",
        "src_ip": "source address or CIDR",
        "dst_ip": "destination address or CIDR",
        "port": "service port or range (client ports are not kept)",
        "src_port": "source port or range (the service port only)",
        "dst_port": "destination port or range (the service port only)",
        "protocol": "IP protocol (tcp, udp, icmp, … or a number)",
        "in_if": "input interface: ifName, ifAlias or ifIndex",
        "out_if": "output interface: ifName, ifAlias or ifIndex",
        "interface": "input or output interface: ifName, ifAlias or ifIndex",
    },
    {
        "tcp_flags": f"TCP flags are {_NOT_KEPT}",
        "tcp-flags": f"TCP flags are {_NOT_KEPT}",
        "tcpflags": f"TCP flags are {_NOT_KEPT}",
        "direction": f"a flow direction is {_NOT_KEPT}; use in_if / out_if",
        "flow_direction": f"a flow direction is {_NOT_KEPT}; use in_if / out_if",
        "action": "on-prem flow records carry no accept / reject action",
        **{
            a: "an AWS field (VPC Flow Logs): switch the Flows page to the AWS scope"
            for a, c in ALIASES.items()
            if c in ("instance", "eni", "subnet", "vpc", "account", "region", "source")
        },
    },
)
GRAMMARS = {"cloud": CLOUD, "device": DEVICE}


# ---------------------------------------------------------------- errors
@dataclass
class FilterError:
    code: str
    message: str
    start: int
    end: int
    field: str | None = None
    expected: list[str] | None = None
    suggestion: str | None = None
    candidates: list[dict[str, Any]] | None = None
    hint: str | None = None
    setting: str | None = None
    # [1.10.0] how many matched when `candidates` lists fewer
    # (`cloud_traffic_filter_candidates_max`)
    candidates_total: int | None = None

    def out(self) -> dict[str, Any]:
        out = {
            "code": self.code,
            "message": self.message,
            "start": self.start,
            "end": self.end,
            "field": self.field,
            "expected": self.expected,
            "suggestion": self.suggestion,
            "candidates": self.candidates,
            "hint": self.hint,
            "setting": self.setting,
        }
        if self.candidates_total is not None:  # only when the list was cut (additive)
            out["candidates_total"] = self.candidates_total
        return out


class FilterInvalid(Exception):
    """Every error found; the answer lists at most `cloud_traffic_filter_errors_max` of them
    and gives the total when it lists fewer (`search.filter_invalid`)."""

    def __init__(self, errors: list[FilterError]) -> None:
        super().__init__(errors[0].message if errors else "invalid filter")
        self.errors = list(errors)


# ---------------------------------------------------------------- tokens
@dataclass
class Tok:
    kind: str  # WORD QUOTED ( ) , = != AND OR NOT IN EOF
    text: str  # the value (quotes removed, escapes applied) or the keyword
    start: int
    end: int


def lex(s: str) -> list[Tok]:
    out: list[Tok] = []
    i, n = 0, len(s)
    while i < n:
        c = s[i]
        if c.isspace():
            i += 1
            continue
        if c in "(),=":
            out.append(Tok(c, c, i, i + 1))
            i += 1
            continue
        if c == "!":
            if i + 1 < n and s[i + 1] == "=":
                out.append(Tok("!=", "!=", i, i + 2))
                i += 2
                continue
            raise FilterInvalid(
                [FilterError("syntax", "A lone '!' (use != or NOT)", i, i + 1, expected=["!="])]
            )
        if c in "\"'":
            j, buf = i + 1, []
            while j < n and s[j] != c:
                if s[j] in "\r\n":
                    break
                if s[j] == "\\" and j + 1 < n and s[j + 1] in "\"'\\":
                    buf.append(s[j + 1])
                    j += 2
                    continue
                buf.append(s[j])
                j += 1
            if j >= n or s[j] != c:
                raise FilterInvalid(
                    [FilterError("syntax", "Unterminated quoted value", i, j, expected=[c])]
                )
            out.append(Tok("QUOTED", "".join(buf), i, j + 1))
            i = j + 1
            continue
        j = i
        while j < n and s[j] not in _STOP and not s[j].isspace():
            j += 1
        word = s[i:j]
        kw = word.upper()
        out.append(Tok(kw if kw in KEYWORDS else "WORD", word, i, j))
        i = j
    out.append(Tok("EOF", "", n, n))
    return out


# ---------------------------------------------------------------- AST
@dataclass
class Value:
    raw: str  # as written (quotes removed)
    v: Any  # typed: str | int | ("addr"|"cidr", text) | ("range", a, b) | ("exact"|"mask", n)
    start: int
    end: int
    quoted: bool = False


@dataclass
class Cmp:
    field: str | None  # canonical; None = unknown field (an error was recorded)
    op: str  # "=" | "in"
    values: list[Value]
    start: int
    end: int
    field_start: int = 0
    field_end: int = 0
    # filled by filterresolve: per value the ids / the SQL expansion
    resolved: list[Any] = field(default_factory=list)


@dataclass
class Not:
    child: Any
    start: int
    end: int


@dataclass
class Bool:
    op: str  # "and" | "or"
    children: list[Any]
    start: int
    end: int
    paren: bool = False


Node = Cmp | Not | Bool


# ---------------------------------------------------------------- value checks
def _port(raw: str) -> Any:
    if raw.isdigit() and int(raw) <= 65535:
        return int(raw)
    a, sep, b = raw.partition("-")
    if sep and a.isdigit() and b.isdigit():
        lo, hi = int(a), int(b)
        if lo <= hi <= 65535:
            return ("range", lo, hi)
    return None


def _ip(raw: str) -> Any:
    try:
        if "/" in raw:
            net = ipaddress.ip_network(raw, strict=False)
            single = net.prefixlen == net.max_prefixlen
            return ("addr", str(net.network_address)) if single else ("cidr", str(net))
        return ("addr", str(ipaddress.ip_address(raw)))
    except ValueError:
        return None


def check_value(f: str, raw: str) -> tuple[Any, str | None]:
    """(typed value, None) or (None, the field's rule)."""
    low = raw.lower()
    if f in IP_FIELDS:
        v = _ip(raw)
        return (v, None) if v is not None else (None, f"{f}: {RULES['ip']}")
    if f in PORT_FIELDS:
        v = _port(raw)
        return (v, None) if v is not None else (None, f"{f.split('_')[-1]}: {RULES['port']}")
    if f == "protocol":
        if raw.isdigit() and int(raw) <= 255:
            return int(raw), None
        if low in PROTOCOLS:
            return PROTOCOLS[low], None
        return None, f"protocol: {RULES['protocol']}"
    if f == "action":
        return (low, None) if low in ("accept", "reject") else (None, f"action: {RULES['action']}")
    if f == "direction":
        return (low, None) if low in ("in", "out") else (None, f"direction: {RULES['direction']}")
    if f == "flow_direction":
        ok = low in ("ingress", "egress")
        return (low, None) if ok else (None, f"flow_direction: {RULES['flow_direction']}")
    if f == "tcp_flags":
        if raw.isdigit() and int(raw) <= 255:
            return ("exact", int(raw)), None
        if low in TCP_FLAGS:
            return ("mask", TCP_FLAGS[low]), None
        return None, f"tcp_flags: {RULES['tcp_flags']}"
    if f == "region":
        from netmon.aws.endpoints import REGION_RE

        return (low, None) if REGION_RE.match(low) else (None, f"region: {RULES['region']}")
    if not raw.strip():
        return None, f"{f}: {RULES['name']}"
    return raw, None  # names / ids (device: exporter, interfaces): resolved later


def edit_distance(a: str, b: str) -> int:
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def suggest_field(word: str, grammar: Grammar | None = None) -> str | None:
    w = word.lower()
    best = None
    for alias, canon in (grammar or CLOUD).aliases.items():
        d = edit_distance(w, alias)
        if d <= 2 and (best is None or d < best[0]):
            best = (d, canon)
    return best[1] if best else None


# ---------------------------------------------------------------- parser
@dataclass
class Parsed:
    text: str
    ast: Node | None  # None: empty filter


class _Parser:
    def __init__(self, s: str, limits: dict[str, int], grammar: Grammar | None = None) -> None:
        self.g = grammar or CLOUD
        self.s = s
        self.toks = lex(s)
        self.i = 0
        self.lim = {**DEFAULT_LIMITS, **{k: v for k, v in limits.items() if k in DEFAULT_LIMITS}}
        self.terms = 0
        self.errors: list[FilterError] = []  # value / field errors (all reported)

    @property
    def tok(self) -> Tok:
        return self.toks[self.i]

    def _syntax(self, expected: list[str], what: str | None = None) -> FilterInvalid:
        t = self.tok
        got = "the end of the filter" if t.kind == "EOF" else f"'{self.s[t.start : t.end]}'"
        msg = what or f"Expected {' or '.join(expected)}, found {got}"
        return FilterInvalid([FilterError("syntax", msg, t.start, t.end, expected=expected)])

    def parse(self) -> Node | None:
        if self.tok.kind == "EOF":
            return None
        node = self.or_expr(0)
        if self.tok.kind != "EOF":
            raise self._syntax(["AND", "OR"])
        return node

    def or_expr(self, depth: int) -> Node:
        parts = [self.and_expr(depth)]
        while self.tok.kind == "OR":
            self.i += 1
            parts.append(self.and_expr(depth))
        return self._bool("or", parts)

    def and_expr(self, depth: int) -> Node:
        parts = [self.not_expr(depth)]
        while self.tok.kind == "AND":
            self.i += 1
            parts.append(self.not_expr(depth))
        return self._bool("and", parts)

    def _bool(self, op: str, parts: list[Node]) -> Node:
        if len(parts) == 1:
            return parts[0]
        flat: list[Node] = []
        for p in parts:
            if isinstance(p, Bool) and p.op == op and not p.paren:
                flat += p.children
            else:
                flat.append(p)
        return Bool(op, flat, parts[0].start, parts[-1].end)

    def _deeper(self, depth: int, t: Tok) -> int:
        mx = self.lim["cloud_traffic_filter_max_depth"]
        if depth + 1 > mx:
            raise FilterInvalid(
                [
                    FilterError(
                        "too_deep",
                        f"More than {mx} nested parentheses / NOT (cloud_traffic_filter_max_depth)",
                        t.start,
                        t.end,
                        setting="cloud_traffic_filter_max_depth",
                    )
                ]
            )
        return depth + 1

    def not_expr(self, depth: int) -> Node:
        t = self.tok
        if t.kind == "NOT":
            d = self._deeper(depth, t)
            self.i += 1
            child = self.not_expr(d)
            return Not(child, t.start, child.end)
        return self.primary(depth)

    def primary(self, depth: int) -> Node:
        t = self.tok
        if t.kind == "(":
            d = self._deeper(depth, t)
            self.i += 1
            node = self.or_expr(d)
            if self.tok.kind != ")":
                raise self._syntax(["AND", "OR", ")"])
            end = self.tok.end
            self.i += 1
            if isinstance(node, Bool):
                return Bool(node.op, node.children, t.start, end, paren=True)
            if isinstance(node, Cmp):
                node.start, node.end = t.start, end
                return node
            node.start, node.end = t.start, end
            return node
        if t.kind == "WORD":
            return self.comparison()
        raise self._syntax(["(", "NOT", "<field>"])

    def _value(self, f: str | None) -> Value:
        t = self.tok
        # a value position: the word `in` is a value there (the scope doc's `direction = in`);
        # every other keyword must be quoted to be a value
        if t.kind not in ("WORD", "QUOTED", "IN"):
            raise self._syntax(["<value>"])
        self.i += 1
        v: Any = t.text
        if f is not None:
            typed, rule = check_value(f, t.text)
            if rule is not None:
                self.errors.append(FilterError("bad_value", rule, t.start, t.end, field=f))
            v = typed
        return Value(t.text, v, t.start, t.end, quoted=t.kind == "QUOTED")

    def comparison(self) -> Node:
        ft = self.tok
        self.i += 1
        f = self.g.aliases.get(ft.text.lower())
        why = self.g.unavailable.get(ft.text.lower()) if f is None else None
        if why is not None:
            self.errors.append(
                FilterError(
                    "field_unavailable",
                    f"The field '{ft.text}' cannot be searched here: {why}",
                    ft.start,
                    ft.end,
                    field=ALIASES.get(ft.text.lower(), ft.text.lower()),
                )
            )
        elif f is None:
            sug = suggest_field(ft.text, self.g)
            self.errors.append(
                FilterError(
                    "unknown_field",
                    f"Unknown field '{ft.text}'" + (f" (did you mean '{sug}'?)" if sug else ""),
                    ft.start,
                    ft.end,
                    suggestion=sug,
                )
            )
        self.terms += 1
        mx = self.lim["cloud_traffic_filter_max_terms"]
        if self.terms > mx:
            raise FilterInvalid(
                [
                    FilterError(
                        "too_many_terms",
                        f"More than {mx} comparisons (cloud_traffic_filter_max_terms)",
                        ft.start,
                        ft.end,
                        setting="cloud_traffic_filter_max_terms",
                    )
                ]
            )
        op = self.tok
        negate = False
        if op.kind in ("=", "!="):
            self.i += 1
            val = self._value(f)
            node: Node = Cmp(f, "=", [val], ft.start, val.end, ft.start, ft.end)
            negate = op.kind == "!="
        else:
            if op.kind == "NOT":
                self.i += 1
                negate = True
                if self.tok.kind != "IN":
                    raise self._syntax(["IN"])
            elif op.kind != "IN":
                raise self._syntax(["=", "!=", "IN", "NOT IN"])
            self.i += 1
            if self.tok.kind != "(":
                raise self._syntax(["("])
            self.i += 1
            vals = [self._value(f)]
            mxv = self.lim["cloud_traffic_filter_max_in_values"]
            while self.tok.kind == ",":
                self.i += 1
                v = self._value(f)
                vals.append(v)
                if len(vals) > mxv:
                    raise FilterInvalid(
                        [
                            FilterError(
                                "too_many_values",
                                f"More than {mxv} values in IN "
                                "(cloud_traffic_filter_max_in_values)",
                                v.start,
                                v.end,
                                field=f,
                                setting="cloud_traffic_filter_max_in_values",
                            )
                        ]
                    )
            if self.tok.kind != ")":
                raise self._syntax([",", ")"])
            end = self.tok.end
            self.i += 1
            node = Cmp(f, "in", vals, ft.start, end, ft.start, ft.end)
        return Not(node, ft.start, node.end) if negate else node


def parse(
    text: str, limits: dict[str, int] | None = None, grammar: Grammar | None = None
) -> Parsed:
    """The AST of `text` (None: empty / blank) in `grammar` (default: the AWS scope). Raises
    FilterInvalid with the error(s)."""
    lim = {**DEFAULT_LIMITS, **(limits or {})}
    mx = int(lim["cloud_traffic_filter_max_chars"])
    if len(text) > mx:
        raise FilterInvalid(
            [
                FilterError(
                    "too_long",
                    f"The filter is longer than {mx} characters (cloud_traffic_filter_max_chars)",
                    mx,
                    len(text),
                    setting="cloud_traffic_filter_max_chars",
                )
            ]
        )
    if not text.strip():
        return Parsed(text, None)
    p = _Parser(text, lim, grammar)
    ast = p.parse()
    if p.errors:
        raise FilterInvalid(p.errors)
    return Parsed(text, ast)


# ---------------------------------------------------------------- rendering
def _value_text(v: Value) -> str:
    raw = v.raw
    bare_ok = raw.upper() not in ("AND", "OR", "NOT")  # `in` is a value word (see `_value`)
    if raw and not any(c in _STOP or c.isspace() for c in raw) and bare_ok:
        return raw
    return '"' + raw.replace("\\", "\\\\").replace('"', '\\"') + '"'


def normalized(node: Node | None) -> str:
    """Canonical spelling: canonical field names, upper-case keywords, single spaces."""
    if node is None:
        return ""
    if isinstance(node, Cmp):
        if node.op == "=":
            return f"{node.field} = {_value_text(node.values[0])}"
        return f"{node.field} IN ({', '.join(_value_text(v) for v in node.values)})"
    if isinstance(node, Not):
        c = node.child
        if isinstance(c, Cmp) and c.op == "=":
            return f"{c.field} != {_value_text(c.values[0])}"
        if isinstance(c, Cmp):
            return f"{c.field} NOT IN ({', '.join(_value_text(v) for v in c.values)})"
        inner = normalized(c)
        return f"NOT ({inner})" if isinstance(c, Bool) else f"NOT {inner}"
    sep = " AND " if node.op == "and" else " OR "
    parts = []
    for ch in node.children:
        t = normalized(ch)
        if isinstance(ch, Bool) and (ch.op == "or" and node.op == "and" or ch.paren):
            t = f"({t})"
        parts.append(t)
    return sep.join(parts)


def _sv(f: str | None, v: Value) -> str:
    x = v.v
    if f in IP_FIELDS and isinstance(x, tuple):
        return x[1]
    if isinstance(x, tuple) and x[0] == "range":
        return f"[{x[1]}, {x[2]}]"
    if isinstance(x, tuple) and x[0] == "exact":
        return str(x[1])
    if isinstance(x, tuple) and x[0] == "mask":
        return f"contains {x[1]}"
    if isinstance(x, int):
        return str(x)
    if f in ("action", "direction", "flow_direction", "region"):
        return str(x)
    return '"' + str(x) + '"'


def sexpr(node: Node | None) -> str:
    """The data-model vector notation, e.g. `(and (= dst_ip 10.0.3.15) (= dst_port 5432))`."""
    if node is None:
        return ""
    if isinstance(node, Cmp):
        vals = " ".join(_sv(node.field, v) for v in node.values)
        return f"({'=' if node.op == '=' else 'in'} {node.field} {vals})"
    if isinstance(node, Not):
        return f"(not {sexpr(node.child)})"
    return f"({node.op} " + " ".join(sexpr(c) for c in node.children) + ")"


# ---------------------------------------------------------------- analysis
def comparisons(node: Node | None) -> list[Cmp]:
    if node is None:
        return []
    if isinstance(node, Cmp):
        return [node]
    if isinstance(node, Not):
        return comparisons(node.child)
    out: list[Cmp] = []
    for c in node.children:
        out += comparisons(c)
    return out


def conjuncts(node: Node | None) -> list[Node]:
    if node is None:
        return []
    if isinstance(node, Bool) and node.op == "and" and not node.paren:
        return list(node.children)
    return [node]


def mirror(node: Node | None, grammar: Grammar | None = None) -> Node | None:
    """`src_ip↔dst_ip`, `src_port↔dst_port`, `direction in↔out`, `flow_direction
    ingress↔egress` swapped (device scope: also `in_if↔out_if`); every other field unchanged
    (a new tree)."""
    if node is None:
        return None
    swaps = (grammar or CLOUD).mirror
    if isinstance(node, Cmp):
        f = swaps.get(node.field or "", node.field)
        vals = node.values
        if node.field in ("direction", "flow_direction"):
            swap = {"in": "out", "out": "in", "ingress": "egress", "egress": "ingress"}
            vals = [Value(v.raw, swap.get(v.v, v.v), v.start, v.end, v.quoted) for v in vals]
        return Cmp(f, node.op, vals, node.start, node.end, node.field_start, node.field_end,
                   list(node.resolved))  # fmt: skip
    if isinstance(node, Not):
        return Not(mirror(node.child, grammar), node.start, node.end)
    return Bool(
        node.op, [mirror(c, grammar) for c in node.children], node.start, node.end, node.paren
    )


def _single(c: Cmp) -> Value | None:
    return c.values[0] if len(c.values) == 1 else None


def rr_info(node: Node | None) -> dict[str, Any]:
    """§ 15.2.28 eligibility: one port, or one conversation (two single-host endpoints on
    different sides, or one address and one instance / ENI)."""
    port = proto = None
    ends: list[str] = []  # src | dst | any | local
    for c in conjuncts(node):
        if not isinstance(c, Cmp):
            continue
        v = _single(c)
        if v is None:
            continue
        if c.field in PORT_FIELDS and isinstance(v.v, int) and port is None:
            port = v.v
        elif c.field == "protocol" and isinstance(v.v, int):
            proto = v.v
        elif c.field in IP_FIELDS and isinstance(v.v, tuple) and v.v[0] == "addr":
            ends.append({"src_ip": "src", "dst_ip": "dst", "ip": "any"}[c.field])
        elif c.field in ("instance", "eni"):
            ends.append("local")
    if port is not None:
        return {"eligible": True, "kind": "port", "port": port, "protocol": proto, "reason": None}
    conv = (
        len(ends) == 2
        and ends.count("local") <= 1
        and not (ends[0] == ends[1] and ends[0] in ("src", "dst"))
    )
    if conv:
        return {
            "eligible": True,
            "kind": "conversation",
            "port": None,
            "protocol": proto,
            "reason": None,
        }
    return {
        "eligible": False,
        "kind": None,
        "port": None,
        "protocol": proto,
        "reason": "not_narrow",
    }
