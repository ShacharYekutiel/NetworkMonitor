"""[1.10.0 search] Requests vs replies (architecture § 15.2.28, data-model "Requests vs replies"
vectors), in the suite's database mode (CI runs both):

- pure: states (pending > missing > idle > red > ok), spans and their "62%", bucket sizes;
- through ingest (the S3 stub and the simulator's scenarios, `mock_flowlogs_control.apply`): the
  3343 walkthrough numbers exactly, NODATA / SKIPDATA as missing (never red), pending at the right
  edge, both orientations (inbound requests to a local server, outbound requests to a remote
  one) incl. forced, answered = Σ min over conversations (two-K vectors), SYN without SYN-ACK,
  10-minute windows, eligibility and parameter errors, the search guard's timeout;
- the record-store usage measured right after the first stored batch (A follow-up)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest

from netmon.aws.flowlogs import rawstore, rr
from netmon.runtime import Runtime
from tests.conftest import requires_db
from tests.flowlogs_helpers import ACCT, FL, REGION, A, B, build, feats, insert_source, poll, put

VPC = "vpc-0a1b2c3d4e5f67890"
SUB = "subnet-0123456789abcdef0"
INST = "i-0123456789abcdef0"
T0 = datetime(2026, 12, 10, 14, 0, tzinfo=UTC)


# ================================================================ pure
def _pts(*vals: tuple[int, int, int]) -> list[rr.Point]:
    out = []
    for i, (req, rep, ans) in enumerate(vals):
        p = rr.Point(T0 + timedelta(minutes=i), req=req, rep=rep, answered=ans)
        out.append(p)
    return out


def _state(points: list[rr.Point], **kw: Any) -> list[str]:
    rr.states(
        points,
        bucket_s=60,
        threshold_pct=kw.get("pct", 80),
        min_requests=kw.get("min_req", 10),
        missing=kw.get("missing", {}),
        pending_from=kw.get("pending"),
    )
    return [p.state for p in points]


def test_states_vectors() -> None:
    pts = _pts((60, 37, 37), (60, 60, 60), (5, 0, 0), (120, 60, 60), (120, 120, 60), (0, 0, 0))
    assert _state(pts) == ["red", "ok", "idle", "red", "red", "idle"]
    assert pts[0].out()["ratio"] == 0.617 and pts[3].out()["ratio"] == 0.5
    assert pts[5].out()["ratio"] is None
    # a lost heartbeat of 60 (98 %) is not red; 80 % exactly is ok
    assert _state(_pts((60, 59, 59), (100, 80, 80))) == ["ok", "ok"]
    # missing wins over red, pending over everything
    pts = _pts((60, 0, 0), (60, 0, 0), (60, 0, 0))
    states = _state(pts, missing={pts[0].t: "nodata", pts[2].t: "skipdata"}, pending=pts[2].t)
    assert states == ["missing", "red", "pending"]
    assert (pts[0].missing, pts[2].missing) == ("nodata", None)


def test_spans_walkthrough_numbers() -> None:
    reps = [37] * 10 + [38] * 5
    pts = _pts((60, 60, 60), *[(60, r, r) for r in reps], (60, 60, 60))
    _state(pts)
    spans = rr.spans(pts, 60, {"filter": "port = 3343", "symmetric": True, "action": "all"})
    assert spans == [
        {
            "start": "2026-12-10T14:01:00Z",
            "end": "2026-12-10T14:16:00Z",
            "state": "red",
            "req_packets": 900,
            "rep_packets": 560,
            "answered_packets": 560,
            "ratio": 0.622,
            "pct": 62,
            "records": {
                "filter": "port = 3343",
                "symmetric": True,
                "action": "all",
                "since": "2026-12-10T14:01:00Z",
                "until": "2026-12-10T14:16:00Z",
            },
        }
    ]
    # a gap (a non-red bucket or a missing bucket) splits spans
    pts = _pts((60, 0, 0), (60, 60, 60), (60, 0, 0), (60, 0, 0))
    _state(pts)
    assert [(s["start"], s["end"]) for s in rr.spans(pts, 60)] == [
        ("2026-12-10T14:00:00Z", "2026-12-10T14:01:00Z"),
        ("2026-12-10T14:02:00Z", "2026-12-10T14:04:00Z"),
    ]
    assert "records" not in rr.spans(pts, 60)[0]


def test_bucket_seconds() -> None:
    assert rr.bucket_seconds(None, 60, 86_400, 1500) == 60
    assert rr.bucket_seconds(None, 600, 86_400, 1500) == 600
    assert rr.bucket_seconds(None, 60, 7 * 86_400, 1500) == 420  # ⌈604800 / 1500 / 60⌉ × 60
    assert rr.bucket_seconds(120, 60, 3600, 1500) == 120
    assert rr.bucket_seconds(60, 600, 3600, 1500) == 600  # never below the window
    assert rr.bucket_seconds(60, 60, 7 * 86_400, 1500) == 420  # never over the points cap


def test_missing_buckets_overlap() -> None:
    class R:
        def __init__(self, s: int, e: int, st: int, ck: str = "ck", ifx: int = 1) -> None:
            self.start_ts, self.end_ts = T0 + timedelta(seconds=s), T0 + timedelta(seconds=e)
            self.log_status, self.ck, self.if_index = st, ck, ifx

    buckets = [T0 + timedelta(minutes=i) for i in range(4)]
    got = rr.missing_buckets(
        [R(60, 120, 1), R(150, 210, 2), R(0, 60, 1, ifx=9)], buckets, 60, {("ck", 1)}
    )
    assert got == {buckets[1]: "nodata", buckets[2]: "skipdata", buckets[3]: "skipdata"}


# ================================================================ through ingest
def _mock_apply(mock: Any, body: dict[str, Any]) -> dict[str, Any]:
    import mock_flowlogs_control

    scenarios: list[dict[str, Any]] = []
    keys = mock_flowlogs_control.apply(mock.state, body, scenarios)
    return {"keys": keys, "scenarios": scenarios}


def _scenario(rt: Runtime, mock: Any, name: str, **kw: Any) -> dict[str, Any]:
    from tests.flowlogs_helpers import BUCKET

    end = int(rt.clock.now().timestamp())
    got = _mock_apply(
        mock,
        {
            "scenarios": [
                {
                    "name": name,
                    "bucket": BUCKET,
                    "prefix": "central/",
                    "account": ACCT,
                    "region": REGION,
                    "fl": FL,
                    "vpc": VPC,
                    "subnet": SUB,
                    "eni": A,
                    "end": end,
                    **kw,
                }
            ]
        },
    )
    return got["scenarios"][0]["expect"]


def _iso(t: int | datetime) -> str:
    d = datetime.fromtimestamp(t, UTC) if isinstance(t, int) else t
    return d.strftime("%Y-%m-%dT%H:%M:%SZ")


async def _source(rt: Runtime, admin: httpx.AsyncClient) -> int:
    await feats(admin, cloud_traffic=True)
    sid = await insert_source(rt, raw_store=True)
    return sid


async def _caught_up(rt: Runtime, sid: int) -> None:
    """The test records are minutes old: a source that has delivered everything (lag 0), so
    only the last window waits for AWS."""
    from tests.flowlogs_helpers import execute

    await execute(
        rt,
        "UPDATE cloud_traffic_sources SET stats = jsonb_set(stats, '{lag_s}', '0') WHERE id = :i",
        i=sid,
    )


async def _rr(admin: httpx.AsyncClient, filter_: str, since: datetime, until: datetime, **kw: Any):
    return await admin.get(
        "/api/flows/cloud/rr",
        params={"filter": filter_, "since": since.isoformat(), "until": until.isoformat(), **kw},
    )


@requires_db
async def test_3343_walkthrough(rt: Runtime, admin: httpx.AsyncClient, fl_env: Any) -> None:
    exp = _scenario(
        rt,
        fl_env["mock"],
        "heartbeat_3343",
        minutes=90,
        red_at=20,
        nodata_at=[60],
        skipdata_at=[61],
    )
    sid = await _source(rt, admin)
    assert (await poll(rt, sid))["ok"]
    t0 = datetime.fromtimestamp(exp["t0"], UTC)
    until = rt.clock.now().replace(second=0, microsecond=0) + timedelta(minutes=1)
    r = await _rr(admin, f"port = 3343 AND instance = {INST}", t0, until)
    assert r.status_code == 200, r.text
    s = r.json()
    assert (s["bucket_s"], s["window_s"], s["orientation"], s["orientation_source"]) == (
        60,
        60,
        "in",
        "filter_port",
    )
    assert s["service"] == {"port": 3343, "protocol": 17} and s["tcp_flags"] is False
    assert (s["threshold_pct"], s["min_requests"]) == (80, 10)
    assert s["filter"]["rr"]["kind"] == "port"
    pts = {p["t"]: p for p in s["points"]}
    first = pts[_iso(exp["t0"])]
    assert (first["req_packets"], first["rep_packets"], first["state"], first["ratio"]) == (
        60,
        60,
        "ok",
        1.0,
    )
    red = pts[_iso(exp["red"]["start"])]
    assert (red["req_packets"], red["rep_packets"], red["answered_packets"], red["ratio"]) == (
        60,
        37,
        37,
        0.617,
    )
    assert red["state"] == "red" and red["conversations"] == 1 and red["syn"] is None
    (span,) = s["spans"]
    assert span == {
        "start": _iso(exp["red"]["start"]),
        "end": _iso(exp["red"]["end"]),
        "state": "red",
        "req_packets": 900,
        "rep_packets": 560,
        "answered_packets": 560,
        "ratio": 0.622,
        "pct": 62,
        "records": {
            "filter": f"port = 3343 AND instance = {INST}",
            "symmetric": True,
            "action": "all",
            "since": _iso(exp["red"]["start"]),
            "until": _iso(exp["red"]["end"]),
        },
    }
    # NODATA / SKIPDATA minutes are missing data, never red, never "zero traffic"
    for t, status in ((exp["nodata"][0], "nodata"), (exp["skipdata"][0], "skipdata")):
        p = pts[_iso(t)]
        assert (p["state"], p["missing"], p["req_packets"]) == ("missing", status, 0)
    # the right edge waits for AWS
    assert s["pending_from"] is not None
    assert all(p["state"] == "pending" for p in s["points"] if p["t"] >= s["pending_from"])
    # the span's records: every request ACCEPT, both directions
    q = span["records"]
    recs = (
        await admin.get(
            "/api/flows/search/records",
            params={"source": "cloud", **q, "symmetric": "true", "limit": 100},
        )
    ).json()
    assert len(recs["items"]) == 30
    assert {(i["direction"], i["action"]) for i in recs["items"]} == {
        ("in", "accept"),
        ("out", "accept"),
    }
    assert sum(i["packets"] for i in recs["items"] if i["direction"] == "in") == 900
    assert sum(i["packets"] for i in recs["items"] if i["direction"] == "out") == 560
    # forced orientation: the replies become the requests
    f = (await _rr(admin, "port = 3343", t0, until, orientation="out")).json()
    assert (f["orientation"], f["orientation_source"]) == ("out", "request")
    rp = {p["t"]: p for p in f["points"]}[_iso(exp["red"]["start"])]
    assert (rp["req_packets"], rp["rep_packets"], rp["answered_packets"]) == (37, 60, 37)
    # coarser buckets keep the sums
    c = (await _rr(admin, "port = 3343", t0, until, bucket_s=300)).json()
    assert c["bucket_s"] == 300
    assert sum(p["req_packets"] for p in c["points"]) == sum(p["req_packets"] for p in s["points"])


@requires_db
async def test_outbound_requests_and_conversation(
    rt: Runtime, admin: httpx.AsyncClient, fl_env: Any
) -> None:
    """A local client calling a remote server: requests are OUTBOUND (the lower port is the
    remote's); the scope is one conversation (two single addresses)."""
    t = int(rt.clock.now().timestamp()) // 60 * 60 - 1800
    lines = []
    for m in range(5):
        st = t + 60 * m
        lines.append(
            build.v5x(VPC, SUB, A, "10.0.1.10", "10.0.3.15", 51000, 5432, start=st, end=st + 59,
                      direction="egress", proto=6, packets=40, tcp_flags=2)
        )  # fmt: skip
        lines.append(
            build.v5x(VPC, SUB, A, "10.0.3.15", "10.0.1.10", 5432, 51000, start=st, end=st + 59,
                      direction="ingress", proto=6, packets=40 if m != 2 else 10, tcp_flags=18)
        )  # fmt: skip
    put(fl_env["mock"], build.key("central/", ACCT, REGION, FL, rt.clock.now()),
        build.obj(lines, build.CUSTOM_V5))  # fmt: skip
    sid = await _source(rt, admin)
    assert (await poll(rt, sid))["ok"]
    await _caught_up(rt, sid)
    t0 = datetime.fromtimestamp(t, UTC)
    until = t0 + timedelta(minutes=5)
    s = (await _rr(admin, "ip = 10.0.1.10 AND ip = 10.0.3.15", t0, until)).json()
    assert s["filter"]["rr"]["kind"] == "conversation"
    assert (s["orientation"], s["orientation_source"]) == ("out", "lower_port")
    assert s["service"] == {"port": 5432, "protocol": 6} and s["tcp_flags"] is True
    got = [(p["req_packets"], p["rep_packets"], p["state"]) for p in s["points"]]
    assert got == [(40, 40, "ok"), (40, 40, "ok"), (40, 10, "red"), (40, 40, "ok"), (40, 40, "ok")]
    p0 = s["points"][0]
    assert (p0["syn"], p0["syn_ack"], p0["syn_unanswered"]) == (1, 1, 0)
    # by port: the filter port is the service: requests outbound as well
    s = (await _rr(admin, "dst_port = 5432", t0, until)).json()
    assert (s["orientation"], s["orientation_source"]) == ("out", "filter_port")
    assert s["points"][2]["state"] == "red"


@requires_db
async def test_answered_is_a_sum_of_minimums_and_syn(
    rt: Runtime, admin: httpx.AsyncClient, fl_env: Any
) -> None:
    """data-model vectors: two conversations in one bucket (K1 60/60 + K2 60/0, then K1 60/120 +
    K2 60/0); SYN flags 2, 2, 3 against one SYN-ACK (18) in one K."""
    t = int(rt.clock.now().timestamp()) // 60 * 60 - 3600
    L, P1, P2 = "10.0.2.40", "10.20.0.5", "10.20.0.6"
    lines = []

    def pair(st: int, peer: str, req: int, rep: int, port: int = 3343) -> None:
        lines.append(build.v5x(VPC, SUB, A, peer, L, port, port, start=st, end=st + 59,
                               direction="ingress", packets=req))  # fmt: skip
        if rep:
            lines.append(build.v5x(VPC, SUB, A, L, peer, port, port, start=st, end=st + 59,
                                   direction="egress", packets=rep))  # fmt: skip

    pair(t, P1, 60, 60)
    pair(t, P2, 60, 0)
    pair(t + 60, P1, 60, 120)
    pair(t + 60, P2, 60, 0)
    st = t + 120  # TCP: request records with flags 2, 2, 3 and one reply with 18, same K
    for flags in (2, 2, 3):
        lines.append(build.v5x(VPC, SUB, A, P1, L, 40000, 1433, start=st, end=st + 59, proto=6,
                               direction="ingress", packets=1, tcp_flags=flags))  # fmt: skip
    lines.append(build.v5x(VPC, SUB, A, L, P1, 1433, 40000, start=st, end=st + 59, proto=6,
                           direction="egress", packets=1, tcp_flags=18))  # fmt: skip
    put(fl_env["mock"], build.key("central/", ACCT, REGION, FL, rt.clock.now()),
        build.obj(lines, build.CUSTOM_V5))  # fmt: skip
    sid = await _source(rt, admin)
    assert (await poll(rt, sid))["ok"]
    await _caught_up(rt, sid)
    t0 = datetime.fromtimestamp(t, UTC)
    s = (await _rr(admin, "port = 3343", t0, t0 + timedelta(minutes=2))).json()
    a, b = s["points"]
    assert (a["req_packets"], a["rep_packets"], a["answered_packets"], a["ratio"]) == (
        120,
        60,
        60,
        0.5,
    )
    assert (b["req_packets"], b["rep_packets"], b["answered_packets"], b["ratio"]) == (
        120,
        120,
        60,
        0.5,
    )
    assert (a["conversations"], a["state"], b["state"]) == (2, "red", "red")
    s = (
        await _rr(admin, "port = 1433", t0 + timedelta(minutes=2), t0 + timedelta(minutes=3))
    ).json()
    (p,) = s["points"]
    assert (p["syn"], p["syn_ack"], p["syn_unanswered"], p["state"]) == (3, 1, 2, "idle")


HB_A, HB_B = "10.77.1.232", "10.77.1.233"  # the two cluster servers, ENIs A and B


def put_both_sides(rt: Runtime, mock: Any, *, a_to_b: int = 20, b_to_a: int = 40) -> datetime:
    """[1.10.0 real-AWS fix] Cluster heartbeat 3343 <-> 3343 with BOTH servers in the log: every
    packet is recorded twice (egress where it leaves, ingress where it arrives). Five minutes;
    A sends `a_to_b`, B sends `b_to_a` packets a minute."""
    t = int(rt.clock.now().timestamp()) // 60 * 60 - 1800
    lines = []
    for m in range(5):
        st = t + 60 * m
        for eni, src, dst, n, way in (
            (A, HB_A, HB_B, a_to_b, "egress"),
            (B, HB_A, HB_B, a_to_b, "ingress"),
            (B, HB_B, HB_A, b_to_a, "egress"),
            (A, HB_B, HB_A, b_to_a, "ingress"),
        ):
            lines.append(build.v5x(VPC, SUB, eni, src, dst, 3343, 3343, start=st, end=st + 59,
                                   direction=way, packets=n))  # fmt: skip
    put(mock, build.key("central/", ACCT, REGION, FL, rt.clock.now()),
        build.obj(lines, build.CUSTOM_V5))  # fmt: skip
    return datetime.fromtimestamp(t, UTC)


def _sums(s: dict[str, Any]) -> tuple[int, int, int]:
    pts = s["points"]
    return (
        sum(p["req_packets"] for p in pts),
        sum(p["rep_packets"] for p in pts),
        sum(p["answered_packets"] for p in pts),
    )


@requires_db
async def test_both_sides_logged_are_counted_once(
    rt: Runtime, admin: httpx.AsyncClient, fl_env: Any
) -> None:
    """The real-AWS 3343 case: both servers' ENIs in the log, 3343 as source AND destination. The
    whole log used to count each packet as a request where it arrived AND as a reply where it
    left (req 60 + rep 60, answered 40: "66%"); now one observer per conversation, the side that
    received more than it answered: the same numbers as that ENI's own view."""
    t0 = put_both_sides(rt, fl_env["mock"])
    sid = await _source(rt, admin)
    assert (await poll(rt, sid))["ok"]
    await _caught_up(rt, sid)
    until = t0 + timedelta(minutes=5)
    whole = (await _rr(admin, "port = 3343", t0, until)).json()
    on_a = (await _rr(admin, f"port = 3343 AND eni = {A}", t0, until)).json()
    assert _sums(whole) == _sums(on_a) == (200, 100, 100)
    assert [p["ratio"] for p in whole["points"]] == [0.5] * 5
    assert [p["conversations"] for p in whole["points"]] == [1] * 5
    assert [p["state"] for p in whole["points"]] == ["red"] * 5
    (span,) = whole["spans"]
    assert (span["req_packets"], span["rep_packets"], span["answered_packets"], span["pct"]) == (
        200, 100, 100, 50,
    )  # fmt: skip
    assert whole["spans"][0]["pct"] == on_a["spans"][0]["pct"]
    # B's own view (one side only) is unchanged: it received 20 a minute and sent 40
    on_b = (await _rr(admin, f"port = 3343 AND eni = {B}", t0, until)).json()
    assert _sums(on_b) == (100, 200, 100) and on_b["spans"] == []


@requires_db
async def test_one_side_logged_is_unchanged(
    rt: Runtime, admin: httpx.AsyncClient, fl_env: Any
) -> None:
    """Only server A in the log (its ENI's records): the numbers are A's view, as before."""
    t = int(rt.clock.now().timestamp()) // 60 * 60 - 1800
    lines = []
    for m in range(5):
        st = t + 60 * m
        lines.append(build.v5x(VPC, SUB, A, HB_B, HB_A, 3343, 3343, start=st, end=st + 59,
                               direction="ingress", packets=40))  # fmt: skip
        lines.append(build.v5x(VPC, SUB, A, HB_A, HB_B, 3343, 3343, start=st, end=st + 59,
                               direction="egress", packets=20))  # fmt: skip
    put(fl_env["mock"], build.key("central/", ACCT, REGION, FL, rt.clock.now()),
        build.obj(lines, build.CUSTOM_V5))  # fmt: skip
    sid = await _source(rt, admin)
    assert (await poll(rt, sid))["ok"]
    await _caught_up(rt, sid)
    t0 = datetime.fromtimestamp(t, UTC)
    s = (await _rr(admin, "port = 3343", t0, t0 + timedelta(minutes=5))).json()
    assert _sums(s) == (200, 100, 100)
    assert [p["ratio"] for p in s["points"]] == [0.5] * 5


@requires_db
async def test_tcp_syn_scenario_and_ten_minute_windows(
    rt: Runtime, admin: httpx.AsyncClient, fl_env: Any
) -> None:
    exp = _scenario(rt, fl_env["mock"], "tcp_syn", minutes=20, unanswered_at=5, unanswered_n=3)
    # 10-minute aggregation windows of another conversation
    t = int(rt.clock.now().timestamp()) // 600 * 600 - 3600
    lines = [
        build.v5x(VPC, SUB, A, "10.20.0.7", "10.0.2.40", 9000, 8080, start=t + 600 * i,
                  end=t + 600 * i + 599, direction="ingress", proto=6, packets=100)
        for i in range(3)
    ]  # fmt: skip
    put(fl_env["mock"], build.key("central/", ACCT, REGION, FL, rt.clock.now()),
        build.obj(lines, build.CUSTOM_V5))  # fmt: skip
    sid = await _source(rt, admin)
    assert (await poll(rt, sid))["ok"]
    t0 = datetime.fromtimestamp(exp["t0"], UTC)
    s = (await _rr(admin, "port = 1433", t0, t0 + timedelta(minutes=20))).json()
    un = exp["unanswered"]
    marked = [p["t"] for p in s["points"] if p["syn_unanswered"]]
    assert marked == [_iso(un["start"] + 60 * i) for i in range(3)]
    assert all(p["syn_unanswered"] == 1 for p in s["points"] if p["t"] in marked)
    w = (
        await _rr(
            admin,
            "port = 8080",
            datetime.fromtimestamp(t, UTC),
            datetime.fromtimestamp(t + 1800, UTC),
            bucket_s=60,
        )
    ).json()
    assert (w["window_s"], w["bucket_s"]) == (600, 600)
    assert [p["req_packets"] for p in w["points"]] == [100, 100, 100]
    assert {p["state"] for p in w["points"]} <= {"red", "pending"}  # no replies at all


@requires_db
async def test_eligibility_errors_and_timeout(
    rt: Runtime, admin: httpx.AsyncClient, fl_env: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    sid = await _source(rt, admin)
    now = rt.clock.now()
    since = now - timedelta(hours=1)
    for f in ("", "port = 1-5", "protocol = udp", "src_ip = 10.0.0.1 AND src_ip = 10.0.0.2"):
        r = await _rr(admin, f, since, now)
        assert r.status_code == 422, f
        d = r.json()["error"]["details"][0]
        assert d["loc"] == ["query", "filter"]
        assert d["msg"] == "narrow the filter to one port or one conversation"
    r = await _rr(admin, "port = 3343", since, now, bucket_s=90)
    assert r.status_code == 422 and r.json()["error"]["details"][0]["loc"] == ["query", "bucket_s"]
    r = await admin.get("/api/flows/cloud/rr", params={"filter": "port = 3343"})
    assert r.status_code == 422 and r.json()["error"]["details"][0]["loc"] == ["query", "since"]
    r = await _rr(admin, "prt = 3343", since, now)
    assert r.status_code == 422 and r.json()["error"]["code"] == "filter_invalid"
    # an eligible filter with no data: every bucket idle or pending, no span
    s = (await _rr(admin, "port = 3343", since, now)).json()
    assert s["spans"] == [] and {p["state"] for p in s["points"]} <= {"idle", "pending"}
    # the guard: a statement past the search timeout (data, so the slow expression runs)
    _scenario(rt, fl_env["mock"], "heartbeat_3343", minutes=5, red_at=1, red_replies=[0])
    assert (await poll(rt, sid))["ok"]
    await admin.put("/api/settings", json={"cloud_traffic_search_timeout_ms": 100})
    monkeypatch.setattr(rr, "EPOCH", "(SELECT TIMESTAMPTZ '2000-01-01' FROM pg_sleep(0.5))")
    r = await _rr(admin, "port = 3343", since, now)
    assert r.status_code == 503 and r.json()["error"]["code"] == "search_timeout"
    await feats(admin, cloud_traffic=False)
    assert (await _rr(admin, "port = 3343", since, now)).status_code == 409


@requires_db
async def test_usage_measured_after_the_first_stored_batch(
    rt: Runtime, admin: httpx.AsyncClient, fl_env: Any
) -> None:
    st = rawstore.state_of(rt)
    await rawstore.refresh_usage(rt)  # the empty store, just measured
    assert st.usage.get("oldest_record_at") is None
    _scenario(rt, fl_env["mock"], "heartbeat_3343", minutes=10, red_at=2, red_replies=[0])
    sid = await _source(rt, admin)
    st.usage_at = None  # measured long ago
    assert (await poll(rt, sid))["ok"]
    assert st.usage.get("oldest_record_at") is not None and st.usage["table_bytes"] > 0
    status = (await admin.get("/api/flows/search/records/status?source=cloud")).json()
    assert status["oldest_record_at"] is not None
    # within the pacing interval a further batch does not measure again
    at = st.usage_at
    assert await rawstore.refresh_usage_after_write(rt, 5) is False and st.usage_at == at
    assert await rawstore.refresh_usage_after_write(rt, 0) is False
