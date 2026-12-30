"""[1.10.0 search] Record-store rows, pure (data-model "[search] Pure vectors": budget, direction /
counted, estimate; architecture § 15.2.23): direction kept unknown, counted vs twin-skipped vs
too_old, status rows and their exporter, `tcp-flags` parsing that adds no parse error, the
parser's `keep_status`, and the volume-estimate arithmetic."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from netmon.aws.flowlogs import fields as f
from netmon.aws.flowlogs import normalize as nz
from netmon.aws.flowlogs import rawrows, rawstore
from netmon.aws.flowlogs.parse import NODATA, SKIPDATA, Parser, RawRecord, parse_line

V2 = list(f.DEFAULT_V2)
V5 = (
    "version vpc-id subnet-id instance-id interface-id account-id type srcaddr dstaddr srcport "
    "dstport pkt-srcaddr pkt-dstaddr protocol bytes packets start end action tcp-flags "
    "log-status flow-direction traffic-path"
).split()
A, B = "eni-0aaaaaaaaaaaaaaaa", "eni-0bbbbbbbbbbbbbbbb"
T0 = 1700000000


def _r(eni: str, src: str, dst: str, sport: int, dport: int, action: str, nbytes: int) -> RawRecord:
    r = parse_line(
        V2, f"2 123456789010 {eni} {src} {dst} {sport} {dport} 6 1 {nbytes} {T0} {T0} {action} OK"
    )
    assert isinstance(r, RawRecord)
    r.vpc = "vpc-1"
    r.region = "eu-west-1"
    return r


def _classify(recs: list[RawRecord]) -> list[nz.Item]:
    return nz.classify(
        recs, source_id=1, default_account=None, default_region="eu-west-1", flow_logs={}
    )


# ---------------------------------------------------------------- budget
@pytest.mark.parametrize(
    ("args", "want"),
    [
        ((10, 95, 100), (5, 5)),
        ((10, 0, 0), (10, 0)),
        ((10, 100, 100), (0, 10)),
        ((3, 0, 5), (3, 0)),
    ],
)
def test_split_budget(args: tuple[int, int, int], want: tuple[int, int]) -> None:
    assert rawrows.split_budget(*args) == want


def test_new_utc_day_resets_today() -> None:
    raw = {**rawstore.RAW_ZERO, "day": "2026-12-09", "stored_today": 100, "dropped_today": 7}
    rolled = rawstore.roll_day(raw, "2026-12-10")
    assert (rolled["day"], rolled["stored_today"], rolled["dropped_today"]) == ("2026-12-10", 0, 0)
    assert rawstore.roll_day(rolled, "2026-12-10") is rolled


# ---------------------------------------------------------------- direction / counted
def test_direction_counted_vector_and_nodata() -> None:
    r1 = _r(A, "10.0.1.10", "10.0.2.20", 51000, 443, "ACCEPT", 1000)
    r2 = _r(B, "10.0.1.10", "10.0.2.20", 51000, 443, "ACCEPT", 1000)
    r3 = _r(B, "198.51.100.7", "10.0.2.20", 40000, 22, "REJECT", 60)
    r4 = _r(B, "10.0.1.10", "10.0.2.20", 52000, 5432, "REJECT", 120)
    nod = Parser(V2, keep_status=True).parse(
        f"2 123456789010 {A} - - - - - - - {T0} {T0 + 60} - NODATA"
    )
    assert isinstance(nod, RawRecord) and nod.status == NODATA
    nod.vpc, nod.region = "vpc-1", "eu-west-1"
    items = _classify([r1, r2, r3, r4])
    ck = items[0].ck.cloud_key
    addrs = {ck: {"10.0.1.10": A, "10.0.2.20": B}}
    ifx = {(ck, A): 1, (ck, B): 2}
    res = nz.to_flow_records(items, if_index=ifx, addresses=addrs, want_counted=True)
    assert res.counted_ids == {0, 2, 3} and res.counters["twin_skipped"] == 1
    # the aggregates are identical with and without `want_counted`
    plain = nz.to_flow_records(items, if_index=ifx, addresses=addrs)
    assert plain.counters == res.counters and plain.records.keys() == res.records.keys()
    assert plain.counted_ids == set()
    ids = {f"{ck}:accept": 11, f"{ck}:reject": 12, "awsfl:1:accept": 13, "awsfl:1:reject": 14}
    rows = list(
        rawrows.rows(
            items + _classify([nod]),
            source_id=1,
            exporter_ids=ids,
            unresolved_id=13,
            if_index=ifx,
            addresses=addrs,
            counted_ids=res.counted_ids,
        )
    )
    col = {c: i for i, c in enumerate(rawrows.COLUMNS)}

    def pick(row: tuple, *names: str) -> tuple:
        return tuple(row[col[n]] for n in names)

    names = ("exporter_id", "if_index", "direction", "counted", "action", "log_status")
    assert [pick(r, *names) for r in rows] == [
        (11, 1, 2, True, 1, 0),  # r1: out, counted
        (11, 2, 1, False, 1, 0),  # r2: in, the twin: stored, not counted
        (12, 2, 1, True, 2, 0),  # r3
        (12, 2, 1, True, 2, 0),  # r4
        (11, 1, 0, False, 0, 1),  # NODATA at A: that VPC's exporter, addresses NULL
    ]
    assert pick(rows[4], "src_ip", "dst_ip", "packets", "bytes") == (None, None, 0, 0)
    assert pick(rows[0], "start_ts", "src_ip", "dst_port", "bytes") == (
        datetime.fromtimestamp(T0, UTC),
        "10.0.1.10",
        443,
        1000,
    )


def test_unknown_direction_stays_unknown_and_status_goes_to_unresolved() -> None:
    r = _r(A, "192.0.2.1", "192.0.2.2", 1, 2, "ACCEPT", 10)
    items = _classify([r])
    ck = items[0].ck.cloud_key
    res = nz.to_flow_records(items, if_index={}, addresses={}, want_counted=True)
    assert res.counters["direction_unknown"] == 1 and res.counted_ids == {0}
    sk = Parser(V2, keep_status=True).parse(
        f"2 123456789010 {B} - - - - - - - {T0} {T0 + 60} - SKIPDATA"
    )
    assert isinstance(sk, RawRecord)
    sk.vpc, sk.region = "vpc-9", "eu-west-1"  # a VPC with no exporter: never created for it
    rows = list(
        rawrows.rows(
            items + _classify([sk]),
            source_id=1,
            exporter_ids={f"{ck}:accept": 11, "awsfl:1:accept": 13},
            unresolved_id=13,
            if_index={("awsfl:1", B): 4},
            addresses={},
            counted_ids=res.counted_ids,
        )
    )
    d, e, x, s = (
        rawrows.COLUMNS.index(c) for c in ("direction", "exporter_id", "if_index", "log_status")
    )
    assert rows[0][d] == 0
    assert (rows[1][e], rows[1][x], rows[1][s]) == (13, 4, 2)


def test_too_old_is_not_counted() -> None:
    r = _r(A, "10.0.1.10", "10.0.2.20", 1, 2, "ACCEPT", 10)
    res = nz.to_flow_records(
        _classify([r]), if_index={}, addresses={}, min_minute=T0 + 600, want_counted=True
    )
    assert res.counters["too_old"] == 1 and res.counted_ids == set()


# ---------------------------------------------------------------- parser
def test_tcp_flags_and_flow_direction_parsed_without_new_errors() -> None:
    line = (
        "5 vpc-0a1b2c3d4e5f67890 subnet-0123456789abcdef0 i-0123456789abcdef0 {eni} "
        "123456789010 IPv4 10.0.1.10 10.0.2.20 51000 443 10.0.1.10 10.0.2.20 6 1500 3 "
        "1700000000 1700000060 ACCEPT {flags} OK egress 1"
    )
    p = Parser(V5)
    r = p.parse(line.format(eni=A, flags=18))
    assert isinstance(r, RawRecord) and r.tcp_flags == 18 and r.flow_dir == "egress"
    assert r.pkt_src == "10.0.1.10" and r.status is None
    for bad in ("-", "x", "256", "-1"):
        r = p.parse(line.format(eni=A, flags=bad))
        assert isinstance(r, RawRecord) and r.tcp_flags is None, bad
    r = Parser(V2).parse(f"2 123456789010 {A} 10.0.0.1 10.0.0.2 1 2 6 1 10 {T0} {T0} ACCEPT OK")
    assert isinstance(r, RawRecord) and r.tcp_flags is None


def test_keep_status() -> None:
    line = f"2 123456789010 {A} - - - - - - - {T0} {T0 + 58} - NODATA"
    assert Parser(V2).parse(line) == NODATA
    r = Parser(V2, keep_status=True).parse(line)
    assert isinstance(r, RawRecord)
    assert (r.status, r.eni, r.account, r.start, r.end, r.src) == (
        NODATA,
        A,
        "123456789010",
        T0,
        T0 + 58,
        "",
    )
    sk = Parser(V2, keep_status=True).parse(line.replace("NODATA", "SKIPDATA"))
    assert isinstance(sk, RawRecord) and sk.status == SKIPDATA
    # no usable window: still the issue string (counted exactly as before)
    no_window = f"2 123456789010 {A} - - - - - - - - - - NODATA"
    assert Parser(V2, keep_status=True).parse(no_window) == NODATA


def test_tcp_flag_names() -> None:
    assert rawrows.tcp_flag_names(None) == []
    assert rawrows.tcp_flag_names(2) == ["syn"]
    assert rawrows.tcp_flag_names(18) == ["syn-ack"]
    assert rawrows.tcp_flag_names(3) == ["syn", "fin"]
    assert rawrows.tcp_flag_names(4) == ["rst"]


# ---------------------------------------------------------------- estimate
CFG = {"cloud_traffic_raw_retention_hours": 72, "cloud_traffic_raw_compress_after_hours": 6}


def test_estimate_vector_s3() -> None:
    per_object = rawstore.s3_records_per_object(25_000, 2_000_000, 1_048_576)
    assert per_object == 47_683
    est = rawstore.estimate(
        records_per_day=per_object * 12 * 24,
        basis="s3_sample",
        fields=f.DEFAULT_V2,
        cfg=CFG,
        mode="partitioned",
        measured={"objects_per_hour": 12, "records_per_object": per_object},
    )
    assert est["records_per_day"] == 13_732_704
    assert est["row_bytes"] == {"plain": 340, "timescale": 25}
    assert est["storage_bytes"] == {
        "plain": 14_007_358_080,
        "plain_max": 18_676_477_440,
        "timescale": 2_111_403_240,
    }
    assert est["approximate"] is True and est["budget"] == 0 and est["over_budget_per_day"] == 0
    one_m = rawstore.estimate(
        records_per_day=1_000_000, basis="cwl_window", fields=None, cfg=CFG, mode=None
    )
    assert one_m["storage_bytes"]["plain"] == 1_020_000_000
    assert one_m["storage_bytes"]["timescale"] == 153_750_000


def test_estimate_budget_and_row_bytes() -> None:
    est = rawstore.estimate(
        records_per_day=5_000,
        basis="cwl_window",
        fields=None,
        cfg={**CFG, "cloud_traffic_raw_max_records_day": 1_000},
        mode="hypertable",
        lower_bound=True,
    )
    assert est["over_budget_per_day"] == 4_000 and est["lower_bound"] is True
    assert rawstore.s3_records_per_object(100, 500, 1_048_576) == 100  # whole object read
    v5 = rawstore.row_bytes(V5)
    assert v5["plain"] == 340 + 2 + 2 + 16
    assert rawstore.row_bytes(None, ipv6_share=1.0)["plain"] == 340 + 56


def test_health_reasons_of_raw_stats() -> None:
    now = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
    st = {"raw": {"day": "2026-12-10", "dropped_today": 3, "last_error_at": "2026-12-10T11:30:00Z"}}
    assert rawstore.health_reasons(st, now) == [
        "limit:cloud_traffic_raw_max_records_day",
        "raw_store_error",
    ]
    st = {"raw": {"day": "2026-12-09", "dropped_today": 3, "last_error_at": "2026-12-10T10:30:00Z"}}
    assert rawstore.health_reasons(st, now) == []
    assert rawstore.health_reasons({}, now) == []
