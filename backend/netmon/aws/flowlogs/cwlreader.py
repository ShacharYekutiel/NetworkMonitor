"""[1.10.0] part 2: one CloudWatch Logs poll (architecture § 15.2.6): plan the cursor → slices
→ FilterLogEvents → accept → commit per slice (aggregates + tail + `scan_from`)."""

from __future__ import annotations

import asyncio
import logging
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import text

from netmon.aws.errors import AssistantError, make
from netmon.aws.flowlogs import commit as cm
from netmon.aws.flowlogs import cursor as cur
from netmon.aws.flowlogs import fields as flf
from netmon.aws.flowlogs import normalize as nz
from netmon.aws.flowlogs import settings as fls
from netmon.aws.flowlogs import sources as srcs
from netmon.aws.flowlogs.logsapi import LogEvent, LogsApi
from netmon.aws.flowlogs.parse import Parser, RawRecord

log = logging.getLogger("netmon.aws.flowlogs")

MIN_SLICE_MS = 10_000
BACKOFF_S = (1, 2, 4, 8, 16, 32, 60)


@dataclass
class CwlState:
    counters: Counter[str] = field(default_factory=Counter)
    committed: Counter[str] = field(default_factory=Counter)
    errors: list[str] = field(default_factory=list)
    delays: list[int] = field(default_factory=list)
    newest_end: int | None = None
    events: int = 0
    records: int = 0
    objects: int = 0
    detected: dict[str, Any] = field(default_factory=dict)


def field_list(src: dict[str, Any], detected: dict[str, Any]) -> tuple[list[str], str]:
    """(fields, field_source): DescribeFlowLogs when one format → the admin's list → v2."""
    if detected.get("describe") == "ok" and detected.get("describe_fields"):
        return list(detected["describe_fields"]), "describe"
    if src.get("fields"):
        return list(src["fields"]), "admin"
    return list(flf.DEFAULT_V2), "default"


class CwlPoll:
    def __init__(
        self, svc: Any, src: dict[str, Any], api: LogsApi, cfg: dict[str, Any], now: datetime
    ) -> None:
        self.svc = svc
        self.rt = svc.rt
        self.src = src
        self.api = api
        self.cfg = cfg
        self.now = now
        self.st = CwlState()
        self.st.detected = dict(src.get("detected") or {})
        self.p = cur.params_of(src)

    async def check_clock(self) -> None:
        """Clock-skew pre-check (architecture § 15.2.14): the cursor is computed from this
        server's clock, so a skew above `cwl_safety_s / 2` fails the poll BEFORE reading, the
        cursor unchanged (one small FilterLogEvents call; AWS's `Date` header)."""
        from netmon.aws.flowlogs.logsapi import skew_s

        now_ms = int(self.rt.clock.now().timestamp() * 1000)
        await self.api.page(now_ms - 1000, now_ms, limit=1)
        skew = skew_s(self.rt.clock.now(), self.api.last_date)
        limit = self.p.safety_s / 2
        if skew is not None and skew > limit:
            log.warning(
                "Flow-log source %s: the server clock differs from AWS time by %.0f s (more than "
                "cwl_safety_s / 2 = %.0f s); not reading",
                self.src["id"],
                skew,
                limit,
            )
            raise make(
                "aws_clock_skew",
                details=[{"skew_s": round(skew), "limit_s": limit, "setting": "cwl_safety_s"}],
            )

    async def _tail(self, c_prev: int) -> set[int]:
        async with self.rt.sessionmaker() as s:
            rows = await s.execute(
                text(
                    "SELECT event_hash FROM cloud_traffic_tail WHERE source_id = :sid AND "
                    "ingestion_ms > :lo"
                ),
                {"sid": self.src["id"], "lo": c_prev - self.p.tail_s * 1000},
            )
            return {int(r[0]) for r in rows}

    async def _fetch(self, a: int, b: int) -> list[LogEvent] | None:
        """All events of `[a, b)` (None: more than `cloud_traffic_cwl_max_pages` pages)."""
        max_pages = fls.num(self.cfg, "cloud_traffic_cwl_max_pages")
        out: list[LogEvent] = []
        token = None
        pages = 0
        while True:
            if pages >= max_pages:
                return None
            for attempt, wait in enumerate((*BACKOFF_S, None)):
                try:
                    evs, token = await self.api.page(a, b - 1, token)
                    break
                except AssistantError as err:
                    if err.code != "aws_throttled" or wait is None:
                        raise
                    self.st.counters["throttled"] += 1
                    await self.svc.sleep(wait if attempt < len(BACKOFF_S) else 60)
            pages += 1
            out += [e for e in evs if a <= e.timestamp < b]
            if not token:
                return out

    async def run(self) -> CwlState:
        src, st = self.src, self.st
        fields, how = field_list(src, st.detected)
        st.detected.update(fields=fields, field_source=how)
        if flf.unusable(fields):
            raise make("flowlog_format_unusable")
        parser = Parser(fields, keep_status=bool(src.get("raw_store")))  # [1.10.0 search]
        await self.check_clock()
        now_ms = int(self.now.timestamp() * 1000)
        stored = dict(src.get("cursor") or {})
        c = cur.plan_poll(stored, now_ms, self.p, src["log_group"], src.get("stream_prefix"))
        if c != stored:
            await cm.set_cursor(self.rt, src["id"], stored, c)
        tail = await self._tail(int(c["c_prev"]))
        _, acct, _ = srcs.log_group_parts(src["log_group"])
        default_account = acct or (src.get("last_test") or {}).get("account")
        single = self.svc.single_flow_log(st.detected)
        budget = int(src["max_records_per_poll"])
        pending = cur.slices(int(c["scan_from"]), int(c["c_cur"]), self.p.slice_s * 1000)
        while pending:
            a, b = pending.pop(0)
            evs = await self._fetch(a, b)
            if evs is None:
                if b - a <= MIN_SLICE_MS:
                    await self.svc.limit_hit(
                        src,
                        "cloud_traffic_cwl_max_pages",
                        fls.num(self.cfg, "cloud_traffic_cwl_max_pages"),
                        "a 10-second slice needs more pages",
                    )
                    raise make("cwl_slice_too_large")
                mid = a + max(MIN_SLICE_MS, (b - a) // 2)
                mid = min(mid, b - 1) if mid >= b else mid
                pending[:0] = [(a, mid), (mid, b)]
                continue
            c = await self._slice(
                c, a, b, evs, parser, tail, single, default_account, final=not pending
            )
            if st.records >= budget and pending:
                st.counters["deferred_polls"] += 1
                break
        return st

    async def _slice(
        self,
        c: dict[str, Any],
        a: int,
        b: int,
        evs: list[LogEvent],
        parser: Parser,
        tail: set[int],
        single: nz.FlowLogInfo | None,
        default_account: str | None,
        *,
        final: bool,
    ) -> dict[str, Any]:
        st = self.st
        tail_ms = self.p.tail_s * 1000
        records: list[RawRecord] = []
        status_records: list[RawRecord] = []
        delta: Counter[str] = Counter()
        tail_rows: list[tuple[int, int]] = []
        for e in evs:
            h = cur.event_hash(e.event_id)
            if not cur.accept(e.ingestion, h, c, tail_ms, tail):
                continue
            if cur.late_recovered(e.timestamp, c, self.p.safety_s * 1000):
                delta["late_recovered"] += 1
            if cur.joins_tail(e.ingestion, c, tail_ms):
                tail_rows.append((h, e.ingestion))
                tail.add(h)
            st.delays.append(max(0, e.ingestion - e.timestamp))
            delta["events"] += 1
            r = parser.parse(e.message)
            if isinstance(r, str):
                delta[r] += 1
                continue
            if single is not None:
                r.flow_log = single.id
            if r.status is not None:  # counted as before; kept for the record store only
                delta[r.status] += 1
                status_records.append(r)
                continue
            records.append(r)
        if records:
            await self.svc.take_records(len(records))
        delta["records"] += len(records)
        delta["bytes"] += sum(r.nbytes for r in records)
        prep = await cm.prepare(
            self.rt,
            self.src,
            records,
            cfg=self.cfg,
            default_account=default_account,
            flow_logs={},
            single=single,
            now=self.now,
            status_records=status_records,
        )
        delta.update(prep.counters)
        await self.svc.report_prep(self.src, prep.counters)
        new = cur.after_slice(c, b)
        if final:
            new = cur.next_cursor(new)
        dropped = await cm.commit_cwl(
            self.rt,
            self.src["id"],
            prep,
            c,
            new,
            tail_rows,
            dict(delta),
            self.now,
            final=final,
            tail_ms=tail_ms,
            tail_max=fls.num(self.cfg, "cloud_traffic_cwl_tail_max"),
            fail_after_write=self.svc.fail_after_write,
        )
        if dropped:
            delta["tail_overflow"] += dropped
            await self.svc.limit_hit(
                self.src,
                "cloud_traffic_cwl_tail_max",
                fls.num(self.cfg, "cloud_traffic_cwl_tail_max"),
                f"dropped {dropped} ids from the CloudWatch Logs tail",
            )
        if prep.newest_end and (st.newest_end is None or prep.newest_end > st.newest_end):
            st.newest_end = prep.newest_end
        st.events += delta["events"]
        st.records += len(records)
        st.committed.update(delta)
        await self.svc.report_raw(self.src, prep.raw_outcome)
        await asyncio.sleep(0)
        return new
