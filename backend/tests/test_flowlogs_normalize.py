"""[1.10.0] part 2: normalisation (data-model vectors: exporter keys, minute spreading,
direction / twins / interfaces, address learning, VPC resolution)."""

from __future__ import annotations

from netmon.aws.flowlogs import fields as f
from netmon.aws.flowlogs import normalize as nz
from netmon.aws.flowlogs.parse import RawRecord, parse_line
from netmon.flows.aggregate import MinuteAggregator

V2 = list(f.DEFAULT_V2)
A, B = "eni-0aaaaaaaaaaaaaaaa", "eni-0bbbbbbbbbbbbbbbb"


def test_exporter_keys() -> None:
    ck = "aws:123456789010:eu-west-1:vpc-0a1b2c3d4e5f67890"
    assert nz.exporter_keys("123456789010", "eu-west-1", "vpc-0a1b2c3d4e5f67890", "ACCEPT", 7) == (
        ck,
        f"{ck}:accept",
    )
    assert (
        nz.exporter_keys("123456789010", "eu-west-1", "vpc-0a1b2c3d4e5f67890", "REJECT", 7)[1]
        == f"{ck}:reject"
    )
    assert (
        nz.exporter_keys("123456789010", "eu-west-1", "vpc-0a1b2c3d4e5f67890", None, 7)[1]
        == f"{ck}:accept"
    )
    assert nz.exporter_keys(None, "eu-west-1", None, "accept", 7) == ("awsfl:7", "awsfl:7:accept")


def test_spread_minutes() -> None:
    assert nz.spread_minutes(1418530010, 1418530070, 4249, 20) == [
        (1418529960, 708, 3, 1),
        (1418530020, 3541, 17, 0),
    ]
    assert nz.spread_minutes(1418530010, 1418530010, 4249, 20) == [(1418529960, 4249, 20, 1)]
    three = nz.spread_minutes(1000, 1180, 1000, 7)
    assert len(three) == 4 and sum(x[1] for x in three) == 1000 and sum(x[2] for x in three) == 7
    assert sum(x[3] for x in three) == 1


def _r(eni: str, src: str, dst: str, sport: int, dport: int, action: str, nbytes: int) -> RawRecord:
    r = parse_line(
        V2,
        f"2 123456789010 {eni} {src} {dst} {sport} {dport} 6 1 {nbytes} 1700000000 "
        f"1700000000 {action} OK",
    )
    assert isinstance(r, RawRecord)
    r.vpc = "vpc-1"
    r.region = "eu-west-1"
    return r


def _items(recs: list[RawRecord]) -> list[nz.Item]:
    return nz.classify(
        recs, source_id=1, default_account=None, default_region="eu-west-1", flow_logs={}
    )


def test_direction_twins_interfaces_vector() -> None:
    r1 = _r(A, "10.0.1.10", "10.0.2.20", 51000, 443, "ACCEPT", 1000)
    r2 = _r(B, "10.0.1.10", "10.0.2.20", 51000, 443, "ACCEPT", 1000)
    r3 = _r(B, "198.51.100.7", "10.0.2.20", 40000, 22, "REJECT", 60)
    r4 = _r(B, "10.0.1.10", "10.0.2.20", 52000, 5432, "REJECT", 120)
    items = _items([r1, r2, r3, r4])
    ck = items[0].ck.cloud_key
    assert ck == "aws:123456789010:eu-west-1:vpc-1"
    res = nz.to_flow_records(
        items, if_index={(ck, A): 1, (ck, B): 2}, addresses={ck: {"10.0.1.10": A, "10.0.2.20": B}}
    )
    assert res.counters["twin_skipped"] == 1 and res.counters["direction_unknown"] == 0
    agg = MinuteAggregator()
    for ext, minutes in res.records.items():
        for m, recs in minutes.items():
            agg.add(ext, m, recs)
    fl = {x.exporter: x for x in agg.flush()}
    acc, rej = fl[f"{ck}:accept"], fl[f"{ck}:reject"]
    assert sorted((r[0], r[1], r[2]) for r in acc.if_rows) == [(1, "in", 1000), (2, "out", 1000)]
    assert [(r[0], r[1], r[2]) for r in acc.app_rows] == [(6, 443, 1000)]
    assert sorted((r[0], r[1], r[2]) for r in rej.if_rows) == [(1, "in", 120), (2, "out", 180)]
    assert sorted((r[0], r[1], r[2]) for r in rej.app_rows) == [(6, 22, 60), (6, 5432, 120)]


def test_direction_unknown_counted_as_egress() -> None:
    r = _r(A, "10.9.9.9", "10.9.9.8", 1, 2, "ACCEPT", 10)
    items = _items([r])
    ck = items[0].ck.cloud_key
    res = nz.to_flow_records(items, if_index={(ck, A): 1}, addresses={ck: {"10.0.1.10": A}})
    assert res.counters["direction_unknown"] == 1
    rec = next(iter(next(iter(res.records.values())).values()))[0]
    assert (rec.in_if, rec.out_if) == (1, 0)


def test_learn_addresses() -> None:
    rows = [("10.0.1.10", f"192.0.2.{i}") for i in range(10)]
    assert nz.learn_addresses({A: rows}) == {A: {"10.0.1.10"}}
    assert nz.learn_addresses({A: rows[:9]}) == {}
    mixed = rows[:8] + [("10.0.9.9", "192.0.2.50"), ("10.0.9.8", "192.0.2.51")]
    assert nz.learn_addresses({A: mixed}) == {}


def test_resolve_vpc() -> None:
    r = _r(A, "10.0.1.10", "10.0.2.20", 1, 2, "ACCEPT", 1)
    assert nz.resolve_vpc(r, {}, {}) == ("vpc-1", "record")
    r.vpc = None
    r.flow_log = "fl-0123456789abcdef0"
    fls = {"fl-0123456789abcdef0": nz.FlowLogInfo("fl-0123456789abcdef0", "vpc-2", "vpc")}
    assert nz.resolve_vpc(r, fls, {}) == ("vpc-2", "flow_log")
    sub = {
        "fl-0123456789abcdef0": nz.FlowLogInfo(
            "fl-0123456789abcdef0", "subnet-0123456789abcdef0", "subnet"
        )
    }
    assert nz.resolve_vpc(r, sub, {A: "vpc-3"}) == ("vpc-3", "lookup")
    assert nz.resolve_vpc(r, sub, {}) == (None, None)
    assert nz.resolve_subnet(r, sub, {}) == "subnet-0123456789abcdef0"
    items = nz.classify(
        [r], source_id=5, default_account="123456789010", default_region="eu-west-1", flow_logs=sub
    )
    assert items[0].ck.cloud_key == "awsfl:5"


def test_vpc_cap_remap_and_too_old() -> None:
    r = _r(A, "10.0.1.10", "10.0.2.20", 1, 2, "ACCEPT", 100)
    items = _items([r])
    assert nz.remap_unresolved(items, set(), 9) == 1 and items[0].ck.cloud_key == "awsfl:9"
    res = nz.to_flow_records(items, if_index={}, addresses={}, min_minute=1700000000 + 60)
    assert res.counters["too_old"] == 1 and not any(res.records.values())
