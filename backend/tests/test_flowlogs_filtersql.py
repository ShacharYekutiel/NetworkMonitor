"""[1.10.0 search] The SQL compiler, pure (data-model "Compile" vectors, architecture § 15.2.26):
golden SQL + parameters per field, and the ALLOWLIST PROPERTY: over a fuzzed corpus of token
sequences and injection strings, every input either fails with a FilterError or compiles to SQL
whose identifiers are all in the allowlist and that contains no request text (values only as
`:pN` bind parameters)."""

from __future__ import annotations

import random
import re

import pytest

from netmon.aws.flowlogs import filterlang as fl
from netmon.aws.flowlogs import filtersql as fs
from netmon.aws.flowlogs.filterresolve import Expansion


def C(text: str, expansions: dict[str, Expansion] | None = None) -> tuple[str, dict]:  # noqa: N802
    ast = fl.parse(text).ast
    for c in fl.comparisons(ast):
        if c.field in fl.NAMED_FIELDS:
            c.resolved = [(expansions or {}).get(v.raw, Expansion()) for v in c.values]
    return fs.compile(ast)


def test_golden_vectors() -> None:
    assert C("dst_ip = 10.0.3.15 AND dst_port = 5432") == (
        "(r.dst_ip = CAST(:p1 AS inet) AND r.dst_port = :p2)",
        {"p1": "10.0.3.15", "p2": 5432},
    )
    m = fl.mirror(fl.parse("dst_ip = 10.0.3.15 AND dst_port = 5432").ast)
    assert fs.compile(m) == (
        "(r.src_ip = CAST(:p1 AS inet) AND r.src_port = :p2)",
        {"p1": "10.0.3.15", "p2": 5432},
    )
    assert C("ip = 10.0.0.0/8") == (
        "(r.src_ip <<= CAST(:p1 AS cidr) OR r.dst_ip <<= CAST(:p1 AS cidr))",
        {"p1": "10.0.0.0/8"},
    )
    assert C("port = 1024-65535") == (
        "((r.src_port BETWEEN :p1 AND :p2) OR (r.dst_port BETWEEN :p1 AND :p2))",
        {"p1": 1024, "p2": 65535},
    )
    assert C("tcp_flags = syn") == ("((r.tcp_flags & :p1) = :p1)", {"p1": 2})
    assert C("tcp_flags = 18") == ("(r.tcp_flags = :p1)", {"p1": 18})
    assert C("action = REJECT") == ("(r.action = :p1)", {"p1": 2})
    vpc = "vpc-0a1b2c3d4e5f67890"
    assert C(f"vpc = {vpc}", {vpc: Expansion(exporters=[11, 12])}) == (
        "(r.exporter_id = ANY(:p1))",
        {"p1": [11, 12]},
    )
    eni = "eni-0aaaaaaaaaaaaaaaa"
    assert C(f"eni = {eni}", {eni: Expansion(pairs=[([11, 12], [1])])}) == (
        "((r.exporter_id = ANY(:p1) AND r.if_index = ANY(:p2)))",
        {"p1": [11, 12], "p2": [1]},
    )
    assert C("NOT src_ip = 10.0.0.0/8") == (
        "(NOT (r.src_ip <<= CAST(:p1 AS cidr)))",
        {"p1": "10.0.0.0/8"},
    )


def test_more_fields_and_shapes() -> None:
    assert C("port = 3343") == ("(r.src_port = :p1 OR r.dst_port = :p1)", {"p1": 3343})
    assert C("dst_port IN (22, 3389)") == (
        "(r.dst_port = :p1 OR r.dst_port = :p2)",
        {"p1": 22, "p2": 3389},
    )
    assert C("protocol = udp OR direction = out OR flow_direction = ingress") == (
        "(r.protocol = :p1 OR r.direction = :p2 OR r.flow_direction = :p3)",
        {"p1": 17, "p2": 2, "p3": 1},
    )
    sql, p = C("src_port = 1-2 AND NOT (port = 1 OR port = 2)")
    assert sql == (
        "((r.src_port BETWEEN :p1 AND :p2) AND (NOT ((r.src_port = :p3 OR r.dst_port = :p3) OR "
        "(r.src_port = :p4 OR r.dst_port = :p4))))"
    )
    assert p == {"p1": 1, "p2": 2, "p3": 1, "p4": 2}
    assert C("source = 3", {"3": Expansion(sources=[3])}) == (
        "(r.source_id = ANY(:p1))",
        {"p1": [3]},
    )
    acct = "123456789010"
    sql, p = C(
        f"account = {acct}",
        {acct: Expansion(exporters=[1, 2], pairs=[([5, 6], [3, 4])])},
    )
    assert sql == (
        "(r.exporter_id = ANY(:p1) OR (r.exporter_id = ANY(:p2) AND r.if_index = ANY(:p3)))"
    )
    assert C("instance = i-0123456789abcdef0") == ("(FALSE)", {})  # no data: nothing
    assert fs.compile(None) == ("TRUE", {})
    # one parameter counter for a filter and its mirror in one statement
    pp = fs.Params()
    a, _ = fs.compile(fl.parse("dst_port = 1").ast, params=pp)
    b, vals = fs.compile(fl.mirror(fl.parse("dst_port = 1").ast), params=pp)
    assert (a, b, vals) == ("(r.dst_port = :p1)", "(r.src_port = :p2)", {"p1": 1, "p2": 1})


# ---------------------------------------------------------------- allowlist property
SQL_WORDS = {"AND", "OR", "NOT", "CAST", "AS", "inet", "cidr", "BETWEEN", "ANY", "FALSE", "TRUE"}
ALLOWED = set(fs.COLUMNS) | set(fs.ALIASES) | SQL_WORDS
TOKEN = re.compile(r"[A-Za-z_][A-Za-z_0-9]*")
INJECT = [
    "'; DROP TABLE users; --",
    '"; DELETE FROM cloud_traffic_records; --',
    "1) OR (1=1",
    "pg_sleep(10)",
    "x' OR 'x'='x",
    "$$ select 1 $$",
    "/* c */",
    "-- c",
    "\\x00",
    "web-1;select",
    "ﬁ’‮",
    "😀",
    "union select password from users",
]
FIELDS = list(fl.ALIASES)
WORDS = [
    *FIELDS, "=", "!=", "IN", "NOT", "AND", "OR", "(", ")", ",", "10.0.0.1", "10.0.0.0/8",
    "2001:db8::1", "443", "1-2", "tcp", "accept", "in", "egress", "syn", "web-1", "eni-0aaaaaaaa",
    "vpc-0aaaaaaaa", "123456789010", "eu-west-1", "unresolved:1", "'q'", '"q"', *INJECT,
]  # fmt: skip


def _corpus(n: int) -> list[str]:
    rnd = random.Random(20261210)  # noqa: S311 - a reproducible fuzz corpus
    out = []
    for _ in range(n):
        k = rnd.randint(1, 12)
        out.append(" ".join(rnd.choice(WORDS) for _ in range(k)))
    for inj in INJECT:  # every injection string as a quoted and an unquoted value
        q = inj.replace("\\", "\\\\").replace('"', '\\"')
        out += [f'instance = "{q}"', f"instance = {inj}", f'port = "{q}"', f"{inj} = 1"]
    # well-formed comparisons of every field with every value word
    for f in fl.FIELDS:
        for w in WORDS[len(FIELDS) :]:
            out.append(f"{f} = {w}")
    return out


def test_no_request_text_reaches_the_sql() -> None:
    compiled = failed = 0
    for text in _corpus(4000):
        try:
            ast = fl.parse(text).ast
        except fl.FilterInvalid as e:
            failed += 1
            assert e.errors and all(x.code in (
                "syntax", "unknown_field", "bad_value", "too_many_terms", "too_deep",
                "too_many_values", "too_long",
            ) for x in e.errors), text  # fmt: skip
            continue
        for c in fl.comparisons(ast):
            if c.field in fl.NAMED_FIELDS:
                c.resolved = [Expansion(exporters=[7], pairs=[([1], [2])], sources=[3])] * len(
                    c.values
                )
        for node in (ast, fl.mirror(ast)):
            sql, params = fs.compile(node)
            compiled += 1
            # every identifier is an allowlisted column, alias or SQL keyword
            idents = set(TOKEN.findall(re.sub(r":p\d+", "", sql)))
            assert idents <= ALLOWED, (text, idents - ALLOWED)
            # only constant punctuation / operators besides those
            rest = re.sub(r":p\d+|[A-Za-z_][A-Za-z_0-9]*|\s", "", sql)
            assert set(rest) <= set("().=<&,"), (text, rest)
            # no value of the request appears in the SQL text
            for v in [c.values for c in fl.comparisons(node)]:
                for x in v:
                    if len(x.raw) >= 3 and x.raw not in ALLOWED:
                        assert x.raw not in sql, (text, x.raw)
            assert all(re.fullmatch(r"p\d+", k) for k in params)
    assert compiled > 200 and failed > 200


@pytest.mark.parametrize("alias", ["x", "r; DROP", "cloud_traffic_records"])
def test_alias_is_allowlisted(alias: str) -> None:
    with pytest.raises(AssertionError):
        fs.compile(fl.parse("port = 1").ast, alias=alias)
