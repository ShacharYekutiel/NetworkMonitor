"""[1.10.0] part 2: the CloudWatch Logs cursor algebra (architecture § 15.2.6 / § 15.2.7,
data-model "CloudWatch Logs cursor" vector). Pure; times in milliseconds.

Cursor `{"log_group", "stream_prefix", "c_prev", "c_cur", "scan_from"}`:
- a poll fixes `c_cur = now − safety` and scans event times `[c_prev − overlap, c_cur]` in
  slices starting at `scan_from`;
- an event is accepted iff `c_prev − tail < ingestion ≤ c_cur` and its id hash is not in the
  tail; accepted ids with `ingestion > c_cur − tail` join the tail;
- each slice commits its aggregates, its tail rows and `scan_from = slice end` together; after
  the last slice `c_prev = c_cur`, `c_cur = null` and tail rows with
  `ingestion ≤ c_prev − tail` are pruned (same transaction).
So every event is accepted by exactly one poll (its ingestion time is in exactly one window
`(c_prev, c_cur]`, and the band `(c_prev − tail, c_prev]` re-seen by the next poll is covered by
the tail), and a restart resumes at `scan_from` without re-reading a committed slice."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Params:
    lookback_s: int
    overlap_s: int
    safety_s: int
    tail_s: int
    slice_s: int


def params_of(src: dict[str, Any]) -> Params:
    return Params(
        int(src["lookback_h"]) * 3600,
        int(src["cwl_overlap_s"]),
        int(src["cwl_safety_s"]),
        int(src["cwl_tail_s"]),
        int(src["cwl_slice_s"]),
    )


def event_hash(event_id: str) -> int:
    """First 8 bytes of SHA-256 of the event id, as a signed 64-bit integer."""
    return int.from_bytes(hashlib.sha256(event_id.encode()).digest()[:8], "big", signed=True)


def plan_poll(
    cursor: dict[str, Any] | None,
    now_ms: int,
    p: Params,
    log_group: str,
    stream_prefix: str | None,
) -> dict[str, Any]:
    """The cursor a poll runs with. A new / reset cursor (other log group or stream prefix)
    starts at `now − lookback`. A cursor with `c_cur` set is a poll interrupted by a restart:
    it is resumed unchanged."""
    cur = dict(cursor or {})
    if (
        cur.get("log_group") != log_group
        or cur.get("stream_prefix") != stream_prefix
        or cur.get("c_prev") is None
    ):
        cur = {
            "log_group": log_group,
            "stream_prefix": stream_prefix,
            "c_prev": now_ms - p.lookback_s * 1000,
            "c_cur": None,
            "scan_from": None,
        }
    if cur.get("c_cur") is None:
        c_cur = max(now_ms - p.safety_s * 1000, int(cur["c_prev"]))
        cur["c_cur"] = c_cur
        cur["scan_from"] = int(cur["c_prev"]) - p.overlap_s * 1000
    return cur


def slices(scan_from: int, c_cur: int, slice_ms: int) -> list[tuple[int, int]]:
    """Half-open event-time slices `[a, b)` from `scan_from` through `c_cur` (inclusive)."""
    out = []
    a = scan_from
    end = c_cur + 1
    while a < end:
        b = min(a + slice_ms, end)
        out.append((a, b))
        a = b
    return out


def accept(
    ingestion_ms: int, ev_hash: int, cursor: dict[str, Any], tail_ms: int, tail: set[int]
) -> bool:
    lo = int(cursor["c_prev"]) - tail_ms
    return lo < ingestion_ms <= int(cursor["c_cur"]) and ev_hash not in tail


def joins_tail(ingestion_ms: int, cursor: dict[str, Any], tail_ms: int) -> bool:
    return ingestion_ms > int(cursor["c_cur"]) - tail_ms


def late_recovered(event_ms: int, cursor: dict[str, Any], safety_ms: int) -> bool:
    """An event the previous poll could already have seen by event time but had not accepted:
    its event time is before that poll's reach `c_prev − safety` (normal boundary events, whose
    ingestion merely followed `c_prev`, are not counted)."""
    return event_ms < int(cursor["c_prev"]) - safety_ms


def after_slice(cursor: dict[str, Any], slice_end: int) -> dict[str, Any]:
    out = dict(cursor)
    out["scan_from"] = max(int(out.get("scan_from") or slice_end), slice_end)
    return out


def next_cursor(cursor: dict[str, Any]) -> dict[str, Any]:
    out = dict(cursor)
    out["c_prev"] = int(cursor["c_cur"])
    out["c_cur"] = None
    out["scan_from"] = None
    return out


def prune_below(cursor_after: dict[str, Any], tail_ms: int) -> int:
    """Tail rows with `ingestion_ms <=` this value are deleted after a poll."""
    return int(cursor_after["c_prev"]) - tail_ms
