"""[1.10.0 search] Requests vs replies, the "3343 case" (architecture § 15.2.28, api.md `RrSeries`).

Pairing: every record with `log_status = 0` and a known direction, captured at ENI
X = (cloud key of its exporter, if_index), belongs to the conversation
K = (X, protocol, local ip, local port, remote ip, remote port) — `local` is the destination of
an inbound (ingress) record and the source of an outbound one, so a request and its reply
share K. Orientation of K: forced by `orientation=in|out`, else the service port is the
filter's port (or, without one, the lower of the two ports; equal → inbound); requests are
inbound when the local port is the service port, else outbound. Per bucket and K: request /
reply packets (ACCEPT only), REJECT packets per direction, SYN / SYN-ACK records; per bucket:
`req = Σ req_K`, `rep = Σ rep_K`, `answered = Σ min(req_K, rep_K)` — one statement
(GROUP BY bucket, K; then GROUP BY bucket), no per-conversation state in Python.

States per bucket (first match wins): `pending` (AWS has not delivered both directions yet),
`missing` (a NODATA / SKIPDATA record of a scope ENI overlaps it; never red), `idle`
(`req < cloud_traffic_rr_min_requests`), `red` (`ratio < cloud_traffic_rr_red_ratio_pct / 100`),
`ok`. Consecutive red buckets merge into spans. The pure part (`states`, `spans`) is tested on
its own; the SQL through the search guard (read-only, statement timeout, concurrency)."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import text

from netmon.api.errors import validation_error
from netmon.aws.flowlogs import filterlang as fl
from netmon.aws.flowlogs import filterresolve as fr
from netmon.aws.flowlogs import names as nm
from netmon.aws.flowlogs import query as flq
from netmon.aws.flowlogs import search
from netmon.aws.flowlogs import settings as fls
from netmon.aws.flowlogs import sources as srcs
from netmon.flows import query as fq
from netmon.services.serialize import iso

EPOCH = "TIMESTAMPTZ '2000-01-01'"
WIDE_S = 90  # a record spanning more than this comes from 10-minute aggregation windows

# One statement: the matched rows (filter OR its mirror), their conversation key and side, per
# bucket and K, then per bucket. Only constant SQL; `{cond}` is search.where()'s.
# `v` [1.10.0 real-AWS fix]: a conversation logged at BOTH ends (two ENIs of the log, e.g. the
# two cluster servers of 3343 <-> 3343) is counted from ONE observing ENI, else every packet is
# counted twice: as a request where it arrives and as a reply where it leaves (the whole log
# read "59%" where each server's own view read 47%). The observer, per conversation (protocol +
# the two endpoints, unordered) over the range: the ENI where the requests are inbound (the
# service side), then the one with more request packets (the symmetric case: the side that
# received more than it answered, i.e. the per-ENI view that shows the deficit), then the
# lower ENI. A conversation logged at one end only is unchanged.
BUCKETS_SQL = """
WITH m AS (
  SELECT date_bin(make_interval(secs => :bs), r.start_ts, {epoch}) AS b,
         e.cloud_key AS ck, r.if_index, r.protocol, r.action, r.packets, r.tcp_flags,
         r.direction = 1 AS inbound,
         CASE WHEN r.direction = 1 THEN r.dst_ip ELSE r.src_ip END AS lip,
         CASE WHEN r.direction = 1 THEN r.dst_port ELSE r.src_port END AS lport,
         CASE WHEN r.direction = 1 THEN r.src_ip ELSE r.dst_ip END AS rip,
         CASE WHEN r.direction = 1 THEN r.src_port ELSE r.dst_port END AS rport
  FROM cloud_traffic_records r JOIN flow_exporters e ON e.id = r.exporter_id
  WHERE {cond} AND r.direction IN (1, 2)
), o AS (
  SELECT m.*, CASE
      WHEN :orient = 'in' THEN TRUE
      WHEN :orient = 'out' THEN FALSE
      WHEN CAST(:svc AS integer) IS NOT NULL THEN m.lport = CAST(:svc AS integer)
      ELSE m.lport <= m.rport
    END AS req_in
  FROM m
), c AS (
  SELECT o.*,
    CASE WHEN (lip, lport) <= (rip, rport) THEN lip ELSE rip END AS aip,
    CASE WHEN (lip, lport) <= (rip, rport) THEN lport ELSE rport END AS aport,
    CASE WHEN (lip, lport) <= (rip, rport) THEN rip ELSE lip END AS bip,
    CASE WHEN (lip, lport) <= (rip, rport) THEN rport ELSE lport END AS bport
  FROM o
), v AS (
  SELECT DISTINCT ON (protocol, aip, aport, bip, bport) ck, if_index, protocol, aip, aport,
    bip, bport
  FROM (
    SELECT ck, if_index, protocol, aip, aport, bip, bport, bool_and(req_in) AS ri,
      coalesce(sum(packets) FILTER (WHERE inbound = req_in AND action <> 2), 0) AS rq
    FROM c GROUP BY ck, if_index, protocol, aip, aport, bip, bport
  ) s
  ORDER BY protocol, aip, aport, bip, bport, ri DESC, rq DESC, ck, if_index
), k AS (
  SELECT b, ck, if_index, protocol, lip, lport, rip, rport, bool_and(req_in) AS req_in,
    coalesce(sum(packets) FILTER (WHERE inbound = req_in AND action <> 2), 0) AS req,
    coalesce(sum(packets) FILTER (WHERE inbound <> req_in AND action <> 2), 0) AS rep,
    coalesce(sum(packets) FILTER (WHERE inbound = req_in AND action = 2), 0) AS req_rej,
    coalesce(sum(packets) FILTER (WHERE inbound <> req_in AND action = 2), 0) AS rep_rej,
    count(*) FILTER (WHERE inbound = req_in AND (tcp_flags & 2) = 2 AND (tcp_flags & 16) = 0)
      AS syn,
    count(*) FILTER (WHERE inbound <> req_in AND (tcp_flags & 18) = 18) AS syn_ack,
    bool_or(tcp_flags IS NOT NULL) AS flags
  FROM c JOIN v USING (ck, if_index, protocol, aip, aport, bip, bport)
  GROUP BY b, ck, if_index, protocol, lip, lport, rip, rport
)
SELECT b, sum(req) AS req, sum(rep) AS rep, sum(least(req, rep)) AS answered,
  sum(req_rej) AS req_rej, sum(rep_rej) AS rep_rej, count(*) AS conversations,
  sum(syn) AS syn, sum(syn_ack) AS syn_ack, sum(greatest(0, syn - syn_ack)) AS syn_unanswered,
  bool_or(flags) AS flags,
  coalesce(sum(req) FILTER (WHERE req_in), 0) AS req_inbound,
  coalesce(sum(req) FILTER (WHERE NOT req_in), 0) AS req_outbound
FROM k GROUP BY b ORDER BY b
"""
# the scope's ENIs, the matched sources, the window length and the service port of the
# busiest conversation (without a filter port)
SCOPE_SQL = """
SELECT e.cloud_key AS ck, r.if_index, array_agg(DISTINCT r.source_id) AS sources,
  bool_or(r.end_ts - r.start_ts > make_interval(secs => :wide)) AS wide,
  sum(r.packets) AS packets,
  min(least(r.src_port, r.dst_port)) AS low_port, min(r.protocol) AS pmin, max(r.protocol) AS pmax
FROM cloud_traffic_records r JOIN flow_exporters e ON e.id = r.exporter_id
WHERE {cond} AND r.direction IN (1, 2) GROUP BY 1, 2
"""
MISSING_SQL = """
SELECT r.start_ts, r.end_ts, r.log_status, e.cloud_key AS ck, r.if_index
FROM cloud_traffic_records r JOIN flow_exporters e ON e.id = r.exporter_id
WHERE r.log_status IN (1, 2) AND r.start_ts < CAST(:until AS timestamptz)
  AND r.end_ts >= CAST(:since AS timestamptz) - make_interval(secs => 600) AND r.if_index <> 0
  AND e.cloud_key = ANY(:cks)
"""


# ---------------------------------------------------------------- pure
@dataclass
class Point:
    t: datetime
    req: int = 0
    rep: int = 0
    answered: int = 0
    req_rej: int = 0
    rep_rej: int = 0
    conversations: int = 0
    syn: int | None = None
    syn_ack: int | None = None
    syn_unanswered: int | None = None
    state: str = "idle"
    missing: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def ratio(self) -> float | None:
        return self.answered / self.req if self.req else None

    def out(self) -> dict[str, Any]:
        r = self.ratio
        return {
            "t": iso(self.t),
            "req_packets": self.req,
            "rep_packets": self.rep,
            "answered_packets": self.answered,
            "ratio": round(r, 3) if r is not None else None,
            "req_rejected_packets": self.req_rej,
            "rep_rejected_packets": self.rep_rej,
            "conversations": self.conversations,
            "syn": self.syn,
            "syn_ack": self.syn_ack,
            "syn_unanswered": self.syn_unanswered,
            "state": self.state,
            "missing": self.missing,
        }


def states(
    points: list[Point],
    *,
    bucket_s: int,
    threshold_pct: int,
    min_requests: int,
    missing: dict[datetime, str],
    pending_from: datetime | None,
) -> None:
    """Set each point's state, first match wins: pending, missing, idle, red, ok."""
    for p in points:
        p.missing = None
        if pending_from is not None and p.t >= pending_from:
            p.state = "pending"
        elif p.t in missing:
            p.state, p.missing = "missing", missing[p.t]
        elif p.req < min_requests:
            p.state = "idle"
        elif p.answered * 100 < threshold_pct * p.req:
            p.state = "red"
        else:
            p.state = "ok"


def spans(points: list[Point], bucket_s: int, records: dict[str, Any] | None = None) -> list[dict]:
    """Consecutive red buckets merged with their sums; `pct` = floor(answered / req × 100).
    `records` (additive): the records query that opens the span (its range, the filter, both
    directions)."""
    out: list[dict[str, Any]] = []
    run: list[Point] = []

    def close() -> None:
        if not run:
            return
        req = sum(p.req for p in run)
        rep = sum(p.rep for p in run)
        ans = sum(p.answered for p in run)
        start, end = run[0].t, run[-1].t + timedelta(seconds=bucket_s)
        item = {
            "start": iso(start),
            "end": iso(end),
            "state": "red",
            "req_packets": req,
            "rep_packets": rep,
            "answered_packets": ans,
            "ratio": round(ans / req, 3) if req else 0.0,
            "pct": (ans * 100) // req if req else 0,
        }
        if records is not None:
            item["records"] = {**records, "since": iso(start), "until": iso(end)}
        out.append(item)
        run.clear()

    prev: Point | None = None
    for p in points:
        adjacent = prev is not None and p.t - prev.t == timedelta(seconds=bucket_s)
        if p.state == "red":
            if run and not adjacent:
                close()
            run.append(p)
        else:
            close()
        prev = p
    close()
    return out


def bucket_seconds(requested: int | None, window_s: int, range_s: float, max_points: int) -> int:
    """The request's value rounded up to a multiple of 60, at least the window, and never more
    than `cloud_traffic_rr_max_points` buckets; auto: max(60, window, ⌈range / max / 60⌉ × 60)."""
    floor_s = max(60, window_s, math.ceil(range_s / max_points / 60) * 60)
    if requested is None:
        return floor_s
    return max(floor_s, math.ceil(requested / 60) * 60)


def missing_buckets(
    rows: list[Any], buckets: list[datetime], bucket_s: int, scope: set[tuple[str, int]]
) -> dict[datetime, str]:
    """Bucket → "nodata" | "skipdata" for the NODATA / SKIPDATA records of a scope ENI that
    overlap it (`nodata` wins when both)."""
    out: dict[datetime, str] = {}
    if not buckets:
        return out
    span = timedelta(seconds=bucket_s)
    for r in rows:
        if (str(r.ck), int(r.if_index)) not in scope:
            continue
        status = "nodata" if int(r.log_status) == 1 else "skipdata"
        for b in buckets:
            if r.start_ts < b + span and max(r.end_ts, r.start_ts + timedelta(seconds=1)) > b:
                if out.get(b) != "nodata":
                    out[b] = status
    return out


# ---------------------------------------------------------------- query
def _scope_pairs(res: fr.Resolved) -> set[tuple[str, int]]:
    """The filter's own instance / ENI interfaces (cloud keys come later from the exporters)."""
    out: set[tuple[int, int]] = set()
    for c in fl.comparisons(res.ast):
        if c.field in ("instance", "eni"):
            for e in c.resolved or []:
                for eids, ifs in getattr(e, "pairs", []):
                    out |= {(eid, i) for eid in eids for i in ifs}
    return out  # type: ignore[return-value]


async def series(
    rt: Any,
    session: Any,
    *,
    filter_: str | None,
    since: str | None,
    until: str | None,
    bucket_s: int | None,
    orientation: str,
) -> dict[str, Any]:
    cfg = await fls.load(session)
    s, u = search.parse_range(since, until)
    if bucket_s is not None and (bucket_s <= 0 or bucket_s % 60):
        raise validation_error(["query", "bucket_s"], "must be a positive multiple of 60")
    res = await search.check(rt, session, filter_, cfg)
    elig = fl.rr_info(res.ast)
    if not elig["eligible"]:
        raise validation_error(
            ["query", "filter"], "narrow the filter to one port or one conversation"
        )
    w = search.window(rt, cfg, s, u)
    cond, params = search.where(res, w, action=None, symmetric=True)
    svc = elig["port"] if elig["kind"] == "port" else None
    async with search.guard(rt, cfg) as db:
        scope_rows = (
            await db.execute(text(SCOPE_SQL.format(cond=cond)), {**params, "wide": WIDE_S})
        ).all()
        window_s = 600 if any(r.wide for r in scope_rows) else 60
        bs = bucket_seconds(
            bucket_s,
            window_s,
            (u - w.records_since).total_seconds(),
            fls.num(cfg, "cloud_traffic_rr_max_points"),
        )
        rows = (
            await db.execute(
                text(BUCKETS_SQL.format(cond=cond, epoch=EPOCH)),
                {**params, "bs": bs, "orient": orientation, "svc": svc},
            )
        ).all()
        # the scope's ENIs: those with matched records + the filter's instance / ENI interfaces
        exp_pairs = _scope_pairs(res)
        cks_of: dict[int, str] = {}
        if exp_pairs:
            ex = await flq.exporter_rows(
                db, "id = ANY(:i)", {"i": sorted({e for e, _ in exp_pairs})}
            )
            cks_of = {eid: str(x["cloud_key"]) for eid, x in ex.items()}
        scope = {(str(r.ck), int(r.if_index)) for r in scope_rows if r.if_index}
        scope |= {(cks_of[e], i) for e, i in exp_pairs if e in cks_of and i}
        miss_rows = (
            (
                await db.execute(
                    text(MISSING_SQL),
                    {"since": w.records_since, "until": u, "cks": sorted({c for c, _ in scope})},
                )
            ).all()
            if scope
            else []
        )
    rng = fq.Range(w.records_since, u, "records")
    buckets = fq._buckets(rng, bs)  # noqa: SLF001
    by_b = {r.b: r for r in rows}
    flags = any(r.flags for r in rows)
    points = []
    for b in buckets:
        r = by_b.get(b)
        p = Point(b)
        if r is not None:
            p.req, p.rep, p.answered = int(r.req), int(r.rep), int(r.answered)
            p.req_rej, p.rep_rej, p.conversations = (
                int(r.req_rej),
                int(r.rep_rej),
                int(r.conversations),
            )
        if flags:
            p.syn = int(r.syn) if r is not None else 0
            p.syn_ack = int(r.syn_ack) if r is not None else 0
            p.syn_unanswered = int(r.syn_unanswered) if r is not None else 0
        points.append(p)
    # pending: buckets ending after now − max(lag of the matched sources) − window
    src_rows = await srcs.list_rows(session)
    matched = {int(x) for r in scope_rows for x in (r.sources or [])}
    lags = [
        int((r.get("stats") or {}).get("lag_s") or 0)
        for r in src_rows
        if (int(r["id"]) in matched) or (not matched and r.get("raw_store"))
    ]
    edge = rt.clock.now() - timedelta(seconds=max(lags, default=0) + window_s)
    pending_from = next((b for b in buckets if b + timedelta(seconds=bs) > edge), None)
    states(
        points,
        bucket_s=bs,
        threshold_pct=fls.num(cfg, "cloud_traffic_rr_red_ratio_pct"),
        min_requests=fls.num(cfg, "cloud_traffic_rr_min_requests"),
        missing=missing_buckets(miss_rows, buckets, bs, scope),
        pending_from=pending_from,
    )
    in_req = sum(int(r.req_inbound) for r in rows)
    out_req = sum(int(r.req_outbound) for r in rows)
    orient = orientation if orientation in ("in", "out") else ("in" if in_req >= out_req else "out")
    if orientation in ("in", "out"):
        source = "request"
    else:
        source = "filter_port" if svc is not None else "lower_port"
    busiest = max(scope_rows, key=lambda r: int(r.packets or 0), default=None)
    protocol = elig["protocol"]
    if (
        protocol is None
        and scope_rows
        and min(r.pmin for r in scope_rows) == max(r.pmax for r in scope_rows)
    ):
        protocol = int(scope_rows[0].pmin)
    port = svc if svc is not None else (int(busiest.low_port) if busiest is not None else None)
    records_q = {"filter": fl.normalized(res.ast), "symmetric": True, "action": "all"}
    names = nm.names_for(rt, cfg)
    return {
        "since": iso(s),
        "until": iso(u),
        **(await search.meta(session, cfg, w, rt.clock.now())),
        "bucket_s": bs,
        "window_s": window_s,
        "orientation": orient,
        "orientation_source": source,
        "service": {"port": port, "protocol": protocol},
        "threshold_pct": fls.num(cfg, "cloud_traffic_rr_red_ratio_pct"),
        "min_requests": fls.num(cfg, "cloud_traffic_rr_min_requests"),
        "tcp_flags": flags,
        "pending_from": iso(pending_from) if pending_from is not None else None,
        "points": [p.out() for p in points],
        "spans": spans(points, bs, records_q),
        "filter": fr.info(res),
        "names": names.state,
        "degraded": flq.degraded(src_rows, s, u),
    }
