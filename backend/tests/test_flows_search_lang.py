"""[1.10.0 search, on-prem] The device-scope grammar and compiler, pure (architecture § 15.2.34):
the device fields and aliases, `field_unavailable` for fields the conversation summaries do not
keep (and for the AWS fields), the mirror (`in_if↔out_if`), golden SQL over `flow_conv_1m c`, the
coarse rule, and the ALLOWLIST PROPERTY over a fuzzed corpus (no request text in the SQL; every
identifier a device column, the alias `c` or an SQL word). The AWS grammar is unchanged (its own
tests, `test_flowlogs_filterlang` / `test_flowlogs_filtersql`, run as they were)."""

from __future__ import annotations

import random
import re

import pytest

from netmon.aws.flowlogs import filterlang as fl
from netmon.aws.flowlogs import filterresolve as fr
from netmon.aws.flowlogs import filtersql as fs
from netmon.aws.flowlogs.filterresolve import Expansion
from netmon.flows import search as dsearch

G = fl.DEVICE


def P(text: str) -> fl.Node | None:  # noqa: N802
    return fl.parse(text, None, G).ast


def C(text: str, exps: dict[str, Expansion] | None = None) -> tuple[str, dict]:  # noqa: N802
    ast = P(text)
    for c in fl.comparisons(ast):
        if c.field in G.named:
            c.resolved = [
                (exps or {}).get(v.raw, Expansion(if_cols=dsearch.IF_COLS.get(c.field, ("in_if",))))
                for v in c.values
            ]
    return fs.compile(ast, alias="c", schema=fs.DEVICE)


def errs(text: str, grammar: fl.Grammar = G) -> list[tuple[str, int, int, str | None]]:
    with pytest.raises(fl.FilterInvalid) as e:
        fl.parse(text, None, grammar)
    return [(x.code, x.start, x.end, x.field) for x in e.value.errors]


# ---------------------------------------------------------------- grammar
def test_device_fields_and_aliases() -> None:
    assert fl.sexpr(P("exporter = core AND in_if = 3 AND port = 443")) == (
        '(and (= exporter "core") (= in_if "3") (= port 443))'
    )
    assert fl.sexpr(P("device = 10.0.0.1 OR input = Gi0/1 OR output = 2 OR if = te1")) == (
        '(or (= exporter "10.0.0.1") (= in_if "Gi0/1") (= out_if "2") (= interface "te1"))'
    )
    assert fl.normalized(P("srcaddr = 10.1.1.1 and dstport in (22, 3389)")) == (
        "src_ip = 10.1.1.1 AND dst_port IN (22, 3389)"
    )
    assert fl.sexpr(P("NOT (ip = 10.0.0.0/8 OR protocol = udp)")) == (
        "(not (or (= ip 10.0.0.0/8) (= protocol 17)))"
    )
    # the values are checked as in the AWS scope
    assert errs("port = 70000") == [("bad_value", 7, 12, "port")]
    assert errs("dst_ip = 10.0.0.300") == [("bad_value", 9, 19, "dst_ip")]


def test_unavailable_and_aws_fields() -> None:
    assert errs("tcp_flags = syn") == [("field_unavailable", 0, 9, "tcp_flags")]
    assert errs("tcp-flags = 2 AND direction = in") == [
        ("field_unavailable", 0, 9, "tcp_flags"),
        ("field_unavailable", 18, 27, "direction"),
    ]
    assert errs("action = ACCEPT")[0][0] == "field_unavailable"
    for f in ("vpc", "instance", "eni", "interface-id", "subnet", "account", "region", "source"):
        assert errs(f"{f} = x")[0][0] == "field_unavailable", f
    with pytest.raises(fl.FilterInvalid) as e:
        fl.parse("tcp_flags = syn", None, G)
    assert "not kept by the on-prem flow summaries" in e.value.errors[0].message
    # an unknown word stays `unknown_field`, with the device field list's suggestion
    with pytest.raises(fl.FilterInvalid) as e:
        fl.parse("exportr = core", None, G)
    assert (e.value.errors[0].code, e.value.errors[0].suggestion) == ("unknown_field", "exporter")
    # and the AWS grammar does not know the device fields (each scope its own list)
    assert errs("exporter = core", fl.CLOUD)[0][0] == "unknown_field"
    assert errs("in_if = 1", fl.CLOUD)[0][0] == "unknown_field"


def test_mirror_swaps_interfaces() -> None:
    m = fl.mirror(P("in_if = 1 AND src_ip = 10.0.0.1 AND dst_port = 443"), G)
    assert fl.sexpr(m) == '(and (= out_if "1") (= dst_ip 10.0.0.1) (= src_port 443))'


# ---------------------------------------------------------------- compile
def test_device_golden_sql() -> None:
    assert C("dst_ip = 10.0.0.9 AND port = 443") == (
        "(c.dst_ip = CAST(:p1 AS inet) AND (c.src_port = :p2 OR c.dst_port = :p2))",
        {"p1": "10.0.0.9", "p2": 443},
    )
    assert C("ip = 10.0.0.0/8 AND NOT protocol = udp") == (
        "((c.src_ip <<= CAST(:p1 AS cidr) OR c.dst_ip <<= CAST(:p1 AS cidr)) AND "
        "(NOT (c.protocol = :p2)))",
        {"p1": "10.0.0.0/8", "p2": 17},
    )
    assert C("exporter = core", {"core": Expansion(exporters=[4, 5])}) == (
        "(c.exporter_id = ANY(:p1))",
        {"p1": [4, 5]},
    )
    assert C("in_if = Gi0/1", {"Gi0/1": Expansion(pairs=[([4], [1])], if_cols=("in_if",))}) == (
        "((c.exporter_id = ANY(:p1) AND c.in_if = ANY(:p2)))",
        {"p1": [4], "p2": [1]},
    )
    both = Expansion(pairs=[([4], [1, 2]), ([7], [9])], if_cols=("in_if", "out_if"))
    assert C("interface = te1", {"te1": both}) == (
        "((c.exporter_id = ANY(:p1) AND (c.in_if = ANY(:p2) OR c.out_if = ANY(:p2))) OR "
        "(c.exporter_id = ANY(:p3) AND (c.in_if = ANY(:p4) OR c.out_if = ANY(:p4))))",
        {"p1": [4], "p2": [1, 2], "p3": [7], "p4": [9]},
    )
    assert C("exporter = nowhere") == ("(FALSE)", {})
    assert fs.compile(None, alias="c", schema=fs.DEVICE) == ("TRUE", {})


@pytest.mark.parametrize("alias", ["r", "x", "flow_conv_1m; DROP"])
def test_device_alias_is_allowlisted(alias: str) -> None:
    with pytest.raises(AssertionError):
        fs.compile(P("port = 1"), alias=alias, schema=fs.DEVICE)


def test_aws_alias_cannot_compile_device_fields() -> None:
    with pytest.raises(AssertionError):
        fs.compile(P("exporter = core"), alias="r")


def test_coarse_device() -> None:
    def co(text: str, exps: dict[str, Expansion]) -> object:
        ast = P(text)
        for c in fl.comparisons(ast):
            if c.field in G.named:
                c.resolved = [exps.get(v.raw, Expansion()) for v in c.values]
        return fr.coarse(ast, G)

    one = {"core": Expansion(exporters=[4], ids=["4"])}
    two = {"core": Expansion(exporters=[4, 5], ids=["4", "5"])}
    assert co("exporter = core", one) == {"exporter_id": 4}
    assert co("exporter = core", two) is None  # a device with two exporters: conversations
    assert co("exporter = core AND port = 443", one) is None
    assert co("NOT exporter = core", one) is None
    assert co("in_if = 1", {}) is None
    assert fr.coarse(None, G) == {}


# ---------------------------------------------------------------- allowlist property
SQL_WORDS = {"AND", "OR", "NOT", "CAST", "AS", "inet", "cidr", "BETWEEN", "ANY", "FALSE", "TRUE"}
ALLOWED = set(fs.DEVICE.columns) | set(fs.DEVICE.aliases) | SQL_WORDS
TOKEN = re.compile(r"[A-Za-z_][A-Za-z_0-9]*")
INJECT = [
    "'; DROP TABLE flow_conv_1m; --",
    '"; DELETE FROM devices; --',
    "1) OR (1=1",
    "pg_sleep(10)",
    "x' OR 'x'='x",
    "$$ select 1 $$",
    "/* c */",
    "-- c",
    "Gi0/1;select",
    "ﬁ’‮",
    "😀",
    "union select password_hash from users",
]
WORDS = [
    *G.aliases, "=", "!=", "IN", "NOT", "AND", "OR", "(", ")", ",", "10.0.0.1", "10.0.0.0/8",
    "2001:db8::1", "443", "1-2", "tcp", "core", "Gi0/1", "3", "'q'", '"q"', "tcp_flags", "vpc",
    *INJECT,
]  # fmt: skip


def _corpus(n: int) -> list[str]:
    rnd = random.Random(20261211)  # noqa: S311 - a reproducible fuzz corpus
    out = []
    for _ in range(n):
        out.append(" ".join(rnd.choice(WORDS) for _ in range(rnd.randint(1, 12))))
    for inj in INJECT:
        q = inj.replace("\\", "\\\\").replace('"', '\\"')
        out += [
            f'exporter = "{q}"',
            f"exporter = {inj}",
            f'interface = "{q}"',
            f'in_if = "{q}"',
            f'port = "{q}"',
            f"{inj} = 1",
        ]
    for f in G.fields:
        for w in WORDS[len(G.aliases) :]:
            out.append(f"{f} = {w}")
    return out


def test_no_request_text_reaches_the_device_sql() -> None:
    compiled = failed = 0
    for text in _corpus(4000):
        try:
            ast = P(text)
        except fl.FilterInvalid as e:
            failed += 1
            assert e.errors and all(x.code in (
                "syntax", "unknown_field", "field_unavailable", "bad_value", "too_many_terms",
                "too_deep", "too_many_values", "too_long",
            ) for x in e.errors), text  # fmt: skip
            continue
        for c in fl.comparisons(ast):
            if c.field in G.named:
                c.resolved = [
                    Expansion(exporters=[7], pairs=[([1], [2])], if_cols=("in_if", "out_if"))
                ] * len(c.values)
        for node in (ast, fl.mirror(ast, G)):
            sql, params = fs.compile(node, alias="c", schema=fs.DEVICE)
            compiled += 1
            idents = set(TOKEN.findall(re.sub(r":p\d+", "", sql)))
            assert idents <= ALLOWED, (text, idents - ALLOWED)
            rest = re.sub(r":p\d+|[A-Za-z_][A-Za-z_0-9]*|\s", "", sql)
            assert set(rest) <= set("().=<,"), (text, rest)
            for v in [c.values for c in fl.comparisons(node)]:
                for x in v:
                    if len(x.raw) >= 3 and x.raw not in ALLOWED:
                        assert x.raw not in sql, (text, x.raw)
            assert all(re.fullmatch(r"p\d+", k) for k in params)
    assert compiled > 200 and failed > 200


def test_device_where_is_constant_text() -> None:
    """The full WHERE of a device query: the fixed scope part plus the compiled filter."""
    ast = P("port = 443")
    res = fr.Resolved(fl.Parsed("port = 443", ast), grammar=G)
    from datetime import UTC, datetime

    t0 = datetime(2026, 12, 11, tzinfo=UTC)
    w = dsearch.Window(t0, t0, t0, False, 24)
    cond, params = dsearch.where(res, w, [1, 2])
    assert cond == (
        "c.exporter_id = ANY(:ids) AND c.time >= :since AND c.time < :until AND NOT c.other AND "
        "(c.src_port = :p1 OR c.dst_port = :p1)"
    )
    assert params == {"p1": 443, "ids": [1, 2], "since": t0, "until": t0}
