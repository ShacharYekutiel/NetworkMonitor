"""[1.10.0 search] The filter language, pure (architecture § 15.2.25, data-model "[search] Pure
vectors"): grammar and precedence, sugar, aliases, quoting, every scope-doc example, error codes
and exact positions in code points (incl. Hebrew / non-BMP), limits, analysis (conjuncts,
coarse, rr, mirror, normalized)."""

from __future__ import annotations

import pytest

from netmon.aws.flowlogs import filterlang as fl
from netmon.aws.flowlogs import filterresolve as fr


def S(text: str) -> str:  # noqa: N802
    return fl.sexpr(fl.parse(text).ast)


def err(text: str, **lim: int) -> fl.FilterError:
    with pytest.raises(fl.FilterInvalid) as e:
        fl.parse(text, lim or None)
    return e.value.errors[0]


@pytest.mark.parametrize(
    ("text", "want"),
    [
        ("instance = web-1", '(= instance "web-1")'),
        ("dst_ip = 10.0.3.15 AND dst_port = 5432", "(and (= dst_ip 10.0.3.15) (= dst_port 5432))"),
        ("subnet = web-a AND action = REJECT", '(and (= subnet "web-a") (= action reject))'),
        (
            "src_ip = 192.168.0.0/16 AND direction = in",
            "(and (= src_ip 192.168.0.0/16) (= direction in))",
        ),
        (
            "dst_port IN (22, 3389) AND NOT src_ip = 10.0.0.0/8",
            "(and (in dst_port 22 3389) (not (= src_ip 10.0.0.0/8)))",
        ),
        ("port = 3343", "(= port 3343)"),
        (
            "instance = app-2 AND protocol = udp AND NOT port = 53",
            '(and (= instance "app-2") (= protocol 17) (not (= port 53)))',
        ),
        (
            "port = 22 OR port = 3389 AND action = REJECT",
            "(or (= port 22) (and (= port 3389) (= action reject)))",
        ),
        ("NOT port = 53 OR port = 54", "(or (not (= port 53)) (= port 54))"),
        ("port != 53", "(not (= port 53))"),
        ("port NOT IN (53, 123)", "(not (in port 53 123))"),
        ("port = 1024-65535", "(= port [1024, 65535])"),
        ('instance = "and"', '(= instance "and")'),
        ("tcp_flags = syn-ack", "(= tcp_flags contains 18)"),
        ("tcp_flags = 18", "(= tcp_flags 18)"),
        ("srcAddr = 10.0.0.1", "(= src_ip 10.0.0.1)"),
        ("dstPort = 443 and Protocol = TCP", "(and (= dst_port 443) (= protocol 6))"),
        ("ip = 2001:db8::/32", "(= ip 2001:db8::/32)"),
        ("ip = 10.0.0.1/32", "(= ip 10.0.0.1)"),
        ("flow-direction = Egress", "(= flow_direction egress)"),
        (
            "(port = 1 OR port = 2) AND action = accept",
            "(and (or (= port 1) (= port 2)) (= action accept))",
        ),
        ("instance = 'it\\'s'", '(= instance "it\'s")'),
        ("region = EU-WEST-1", "(= region eu-west-1)"),
        ("vpc = unresolved:3", '(= vpc "unresolved:3")'),
    ],
)
def test_vectors(text: str, want: str) -> None:
    assert S(text) == want


@pytest.mark.parametrize("text", ["", "   ", "\t\n"])
def test_empty_is_no_filter(text: str) -> None:
    assert fl.parse(text).ast is None


@pytest.mark.parametrize(
    ("text", "code", "start", "end", "extra"),
    [
        ("dst_port = abc", "bad_value", 11, 14, {"message": "port: 0–65535 or a range a-b"}),
        ("src_ip = 10.0.0.300", "bad_value", 9, 19, {"field": "src_ip"}),
        ("port = 70000-80", "bad_value", 7, 15, {}),
        ("instance = web-1 AND", "syntax", 20, 20, {"expected": ["(", "NOT", "<field>"]}),
        ("port = 3343 AND (ip = 10.20.0.5", "syntax", 31, 31, {"expected": ["AND", "OR", ")"]}),
        ("port = 22 port = 23", "syntax", 10, 14, {"expected": ["AND", "OR"]}),
        ("protocl = udp", "unknown_field", 0, 7, {"suggestion": "protocol"}),
        ('instance = "a😀b" AND prt = 1', "unknown_field", 21, 24, {"suggestion": "port"}),
        ("port = 1 ! port = 2", "syntax", 9, 10, {}),
        ("port =", "syntax", 6, 6, {"expected": ["<value>"]}),
        ("port 22", "syntax", 5, 7, {"expected": ["=", "!=", "IN", "NOT IN"]}),
        ("port = AND", "syntax", 7, 10, {"expected": ["<value>"]}),
        ('instance = "web', "syntax", 11, 15, {}),
        ("action = maybe", "bad_value", 9, 14, {}),
        ("protocol = 300", "bad_value", 11, 14, {}),
        ("tcp_flags = psh", "bad_value", 12, 15, {}),
        ("region = moon", "bad_value", 9, 13, {}),
        ("direction = sideways", "bad_value", 12, 20, {}),
        ("זמן = 5", "unknown_field", 0, 3, {"suggestion": None}),
    ],
)
def test_errors_and_positions(text: str, code: str, start: int, end: int, extra: dict) -> None:
    e = err(text)
    assert (e.code, e.start, e.end) == (code, start, end), e
    for k, v in extra.items():
        assert getattr(e, k) == v, (k, getattr(e, k))
    assert e.out()["code"] == code and set(e.out()) == {
        "code", "message", "start", "end", "field", "expected", "suggestion", "candidates",
        "hint", "setting",
    }  # fmt: skip


def test_non_bmp_positions_are_code_points() -> None:
    text = 'instance = "a😀b" AND prt = 1'
    e = err(text)
    assert text[e.start : e.end] == "prt"
    # UTF-16 (what the frontend marks) is one unit longer before the error
    assert len(text[: e.start].encode("utf-16-le")) // 2 == 22


def test_value_errors_are_all_reported() -> None:
    with pytest.raises(fl.FilterInvalid) as e:
        fl.parse("port = x AND protocl = 1 AND src_ip = y")
    assert [x.code for x in e.value.errors] == ["bad_value", "unknown_field", "bad_value"]


def test_limits() -> None:
    e = err("x" * 2001)
    assert (e.code, e.start, e.end, e.setting) == (
        "too_long",
        2000,
        2001,
        "cloud_traffic_filter_max_chars",
    )
    text = " AND ".join(f"port = {i}" for i in range(65))
    e = err(text)
    assert e.code == "too_many_terms" and e.setting == "cloud_traffic_filter_max_terms"
    assert e.start == text.rindex("port")
    assert fl.parse(" AND ".join(f"port = {i}" for i in range(64))).ast is not None
    deep = "(" * 17 + "port = 1" + ")" * 17
    e = err(deep)
    assert (e.code, e.start, e.end) == ("too_deep", 16, 17)
    assert fl.parse("(" * 16 + "port = 1" + ")" * 16).ast is not None
    assert err("NOT " * 3 + "port = 1", cloud_traffic_filter_max_depth=2).code == "too_deep"
    e = err("port IN (1, 2, 3)", cloud_traffic_filter_max_in_values=2)
    assert (e.code, e.start, e.end) == ("too_many_values", 15, 16)


def _info(text: str) -> dict:
    return fr.info(fr.Resolved(fl.parse(text)))


def test_analysis_conjuncts_normalized() -> None:
    i = _info("port = 3343   and  instance = sql-node-2")
    assert i["normalized"] == "port = 3343 AND instance = sql-node-2"
    assert [
        (c["start"], c["end"], c["field"], c["values"], c["simple"]) for c in i["conjuncts"]
    ] == [
        (0, 11, "port", ["3343"], True),
        (19, 40, "instance", ["sql-node-2"], True),
    ]
    assert i["rr"] == {
        "eligible": True,
        "kind": "port",
        "port": 3343,
        "protocol": None,
        "reason": None,
    }
    i = _info("NOT port = 53 AND (ip = 10.0.0.1 OR ip = 10.0.0.2)")
    c = i["conjuncts"]
    assert (c[0]["simple"], c[0]["negated"], c[0]["field"]) == (True, True, "port")
    assert (c[1]["simple"], c[1]["start"], c[1]["end"]) == (False, 18, 50)
    assert i["normalized"] == "port != 53 AND (ip = 10.0.0.1 OR ip = 10.0.0.2)"
    assert _info('instance = "a b" OR port IN (1,2)')["normalized"] == (
        'instance = "a b" OR port IN (1, 2)'
    )
    assert _info('instance = "and"')["normalized"] == 'instance = "and"'
    assert _info("direction = in")["normalized"] == "direction = in"
    e = _info("")
    assert e["empty"] and e["coarse"] == {} and e["conjuncts"] == [] and e["normalized"] == ""


def test_coarse() -> None:
    assert _info("action = REJECT")["coarse"] == {"action": "reject"}
    assert _info("port = 1")["coarse"] is None
    assert _info("action = accept AND action = reject")["coarse"] is None
    assert _info("action != accept")["coarse"] is None
    assert _info("action IN (accept)")["coarse"] is None


def test_rr_eligibility() -> None:
    rr = lambda t: _info(t)["rr"]  # noqa: E731
    assert rr("port = 3343 AND protocol = udp")["protocol"] == 17
    assert rr("port = 1-5")["eligible"] is False
    assert rr("dst_port IN (5432)")["port"] == 5432
    conv = rr("src_ip = 10.0.0.1 AND dst_ip = 10.0.0.2")
    assert conv["eligible"] and conv["kind"] == "conversation"
    assert rr("ip = 10.0.0.1 AND instance = web-1")["kind"] == "conversation"
    assert rr("src_ip = 10.0.0.1 AND src_ip = 10.0.0.2")["eligible"] is False
    assert rr("ip = 10.0.0.0/8 AND ip = 10.0.0.2")["eligible"] is False
    assert rr("instance = a AND eni = b")["eligible"] is False
    assert rr("") == {
        "eligible": False,
        "kind": None,
        "port": None,
        "protocol": None,
        "reason": "not_narrow",
    }


def test_mirror() -> None:
    m = fl.mirror(fl.parse("dst_ip = 10.0.3.15 AND dst_port = 5432 AND direction = in").ast)
    assert fl.sexpr(m) == "(and (= src_ip 10.0.3.15) (= src_port 5432) (= direction out))"
    m = fl.mirror(fl.parse("NOT flow_direction = ingress OR ip = 10.0.0.1").ast)
    assert fl.sexpr(m) == "(or (not (= flow_direction egress)) (= ip 10.0.0.1))"
    assert fl.mirror(None) is None
