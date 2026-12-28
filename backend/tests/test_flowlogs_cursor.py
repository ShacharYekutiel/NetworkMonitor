"""[1.10.0] part 2: the CloudWatch Logs cursor algebra (data-model vector, seconds × 1000) and
the exactly-once property over random ingestion / visibility orders (property test)."""

from __future__ import annotations

import random

from netmon.aws.flowlogs import cursor as cur

S = 1000
P = cur.Params(lookback_s=6 * 3600, overlap_s=1200, safety_s=60, tail_s=300, slice_s=300)


def test_vector() -> None:
    c = {
        "log_group": "g",
        "stream_prefix": None,
        "c_prev": 10000 * S,
        "c_cur": None,
        "scan_from": None,
    }
    tail = {cur.event_hash("c")}
    c = cur.plan_poll(c, 10300 * S, P, "g", None)
    assert c["c_cur"] == 10240 * S and c["scan_from"] == 8800 * S
    ev = {
        "a": (9990, 10100),
        "b": (9000, 10200),
        "c": (9950, 9980),
        "d": (9600, 9650),
        "e": (10230, 10250),
    }
    accepted = {
        k for k, (_, i) in ev.items() if cur.accept(i * S, cur.event_hash(k), c, P.tail_s * S, tail)
    }
    assert accepted == {"a", "b"}
    assert {k for k in accepted if cur.late_recovered(ev[k][0] * S, c, P.safety_s * S)} == {"b"}
    tail |= {cur.event_hash(k) for k in accepted if cur.joins_tail(ev[k][1] * S, c, P.tail_s * S)}
    c2 = cur.next_cursor(c)
    assert c2["c_prev"] == 10240 * S and c2["c_cur"] is None
    keep = {
        cur.event_hash(k) for k, (_, i) in ev.items() if i * S > cur.prune_below(c2, P.tail_s * S)
    }
    tail &= keep
    assert tail == {cur.event_hash(k) for k in ("a", "b", "c")}
    c3 = cur.plan_poll(c2, 10600 * S, P, "g", None)
    assert c3["c_cur"] == 10540 * S
    assert {
        k
        for k, (_, i) in ev.items()
        if cur.accept(i * S, cur.event_hash(k), c3, P.tail_s * S, tail)
    } == {"e"}


def test_restart_resumes_from_scan_from() -> None:
    c = cur.plan_poll(
        {
            "log_group": "g",
            "stream_prefix": None,
            "c_prev": 10000 * S,
            "c_cur": None,
            "scan_from": None,
        },
        10300 * S,
        P,
        "g",
        None,
    )
    sl = cur.slices(c["scan_from"], c["c_cur"], 300 * S)
    assert sl[0] == (8800 * S, 9100 * S) and sl[-1][1] == c["c_cur"] + 1
    c = cur.after_slice(c, sl[0][1])
    resumed = cur.plan_poll(c, 99999 * S, P, "g", None)  # c_cur set: unchanged
    assert resumed == c and resumed["scan_from"] == 9100 * S
    assert cur.slices(resumed["scan_from"], resumed["c_cur"], 300 * S)[0][0] == 9100 * S


def test_reset_on_other_group() -> None:
    c = cur.plan_poll(
        {"log_group": "g", "c_prev": 1, "stream_prefix": None}, 50000 * S, P, "h", None
    )
    assert c["c_prev"] == 50000 * S - P.lookback_s * S and c["log_group"] == "h"


def _simulate(seed: int) -> None:
    """Events with random delivery delays (< overlap) and visibility delays (< safety + tail),
    polled with random restarts: every event accepted exactly once."""
    rnd = random.Random(seed)
    events = []
    for i in range(300):
        t = rnd.randint(0, 6000) * S
        ing = t + rnd.randint(0, 900) * S
        vis = ing + rnd.randint(0, 300) * S
        events.append((f"e{i}", t, ing, vis))
    cursor = {
        "log_group": "g",
        "stream_prefix": None,
        "c_prev": -1000 * S,
        "c_cur": None,
        "scan_from": None,
    }
    tail: dict[int, int] = {}
    seen: dict[str, int] = {}
    now = 0
    while now < 9000 * S:
        now += rnd.randint(60, 400) * S
        c = cur.plan_poll(cursor, now, P, "g", None)
        for a, b in cur.slices(c["scan_from"], c["c_cur"], P.slice_s * S):
            if rnd.random() < 0.05:  # crash before this slice commits: resume later
                cursor = c
                break
            for eid, t, ing, vis in events:
                if not (a <= t < b) or vis > now:
                    continue
                h = cur.event_hash(eid)
                if cur.accept(ing, h, c, P.tail_s * S, set(tail)):
                    seen[eid] = seen.get(eid, 0) + 1
                    if cur.joins_tail(ing, c, P.tail_s * S):
                        tail[h] = ing
            c = cur.after_slice(c, b)
        else:
            cursor = cur.next_cursor(c)
            lo = cur.prune_below(cursor, P.tail_s * S)
            tail = {h: i for h, i in tail.items() if i > lo}
            continue
    # finish: polls until everything ingested and visible was accepted
    for _ in range(5):
        now += 400 * S
        c = cur.plan_poll(cursor, now, P, "g", None)
        for a, b in cur.slices(c["scan_from"], c["c_cur"], P.slice_s * S):
            for eid, t, ing, vis in events:
                if a <= t < b and vis <= now:
                    h = cur.event_hash(eid)
                    if cur.accept(ing, h, c, P.tail_s * S, set(tail)):
                        seen[eid] = seen.get(eid, 0) + 1
                        if cur.joins_tail(ing, c, P.tail_s * S):
                            tail[h] = ing
            c = cur.after_slice(c, b)
        cursor = cur.next_cursor(c)
        lo = cur.prune_below(cursor, P.tail_s * S)
        tail = {h: i for h, i in tail.items() if i > lo}
    assert all(n == 1 for n in seen.values()), seen
    assert len(seen) == len(events)


def test_exactly_once_property() -> None:
    for seed in range(25):
        _simulate(seed)
