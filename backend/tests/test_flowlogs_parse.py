"""[1.10.0] part 2: flow-log line parsing (data-model "Flow-log pure vectors")."""

from __future__ import annotations

from netmon.aws.flowlogs import fields as f
from netmon.aws.flowlogs.parse import (
    NODATA,
    PARSE_ERRORS,
    SKIPDATA,
    Parser,
    RawRecord,
    parse_header,
    parse_line,
)

V2 = list(f.DEFAULT_V2)


def rec(line: str, fields: list[str] = V2) -> RawRecord:
    r = parse_line(fields, line)
    assert isinstance(r, RawRecord), r
    return r


def test_default_v2_vectors() -> None:
    r = rec(
        "2 123456789010 eni-1235b8ca123456789 172.31.16.139 172.31.16.21 20641 22 6 20 4249 "
        "1418530010 1418530070 ACCEPT OK"
    )
    assert (r.account, r.eni, r.src, r.dst, r.sport, r.dport, r.proto) == (
        "123456789010",
        "eni-1235b8ca123456789",
        "172.31.16.139",
        "172.31.16.21",
        20641,
        22,
        6,
    )
    assert (r.packets, r.nbytes, r.start, r.end, r.action) == (
        20,
        4249,
        1418530010,
        1418530070,
        "accept",
    )
    r = rec(
        "2 123456789010 eni-1235b8ca123456789 172.31.9.69 172.31.9.12 49761 3389 6 20 4249 "
        "1418530010 1418530070 REJECT OK"
    )
    assert r.action == "reject"
    assert (
        parse_line(
            V2, "2 123456789010 eni-1235b8ca123456789 - - - - - - - 1431280876 1431280934 - NODATA"
        )
        == NODATA
    )
    assert (
        parse_line(
            V2,
            "2 123456789010 eni-11111111aaaaaaaaa - - - - - - - 1431280876 1431280934 - SKIPDATA",
        )
        == SKIPDATA
    )


def test_errors() -> None:
    ok = (
        "2 123456789010 eni-1235b8ca123456789 172.31.16.139 172.31.16.21 20641 22 6 20 4249 "
        "1418530010 1418530070 ACCEPT OK"
    )
    assert parse_line(V2, ok.rsplit(" ", 1)[0]) == PARSE_ERRORS  # 13 fields
    assert (
        parse_line(V2, ok.replace("1418530010 1418530070", "1418530070 1418530010")) == PARSE_ERRORS
    )
    assert parse_line(V2, ok.replace(" 4249 ", " -5 ")) == PARSE_ERRORS
    assert parse_line(V2, ok.replace(" 20641 ", " 70000 ")) == PARSE_ERRORS
    assert parse_line(V2, ok.replace(" 4249 ", f" {2**63} ")) == PARSE_ERRORS
    assert parse_line(V2, ok.replace("172.31.16.139", "999.1.1.1")) == PARSE_ERRORS
    # action "-" with OK: accepted, action unknown
    r = rec(ok.replace("ACCEPT", "-"))
    assert r.action is None
    # an invalid ENI id is dropped and counted
    r = rec(ok.replace("eni-1235b8ca123456789", "eni-XYZ"))
    assert r.eni is None and r.invalid_ids == 1


def test_custom_v5_header() -> None:
    header = parse_header(
        "version vpc-id subnet-id instance-id interface-id account-id type srcaddr dstaddr srcport "
        "dstport pkt-srcaddr pkt-dstaddr protocol bytes packets start end action tcp-flags "
        "log-status flow-direction traffic-path"
    )
    r = rec(
        "5 vpc-0a1b2c3d4e5f67890 subnet-0123456789abcdef0 i-0123456789abcdef0 "
        "eni-0aaaaaaaaaaaaaaaa 123456789010 IPv4 10.0.1.10 10.0.2.20 51000 443 10.0.1.10 "
        "10.0.2.20 6 1500 3 1700000000 1700000060 ACCEPT 2 OK egress 1",
        header,
    )
    assert (r.vpc, r.subnet, r.instance, r.flow_dir) == (
        "vpc-0a1b2c3d4e5f67890",
        "subnet-0123456789abcdef0",
        "i-0123456789abcdef0",
        "egress",
    )
    assert r.pkt_src == "10.0.1.10" and r.nbytes == 1500


def test_ipv6_and_whitespace() -> None:
    p = Parser(V2)
    r = p.parse(
        "2  123456789010\teni-1235b8ca123456789 2001:db8::1 2001:db8::2 1 2 17 1 100 10 20 "
        "ACCEPT OK"
    )
    assert isinstance(r, RawRecord) and r.src == "2001:db8::1" and r.proto == 17
