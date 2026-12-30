"""[1.10.0] part 2: the CloudWatch Logs reader against the logs stub (architecture § 15.2.6 /
§ 15.2.7): late events in the overlap, a restart mid-poll (no slice re-read, nothing doubled),
tail pruning, delayed visibility, throttling with backoff."""

from __future__ import annotations

import itertools
from typing import Any

import httpx

from netmon.runtime import Runtime
from tests.conftest import requires_db
from tests.flowlogs_helpers import (
    CWL_SOURCE,
    A,
    build,
    events,
    group,
    insert_source,
    poll,
    rows,
    scalar,
    source,
    totals,
)

pytestmark = requires_db
_ids = itertools.count(1)


def _ev(now_ms: int, event_ago_s: int, ingest_ago_s: int, nbytes: int, **kw: Any) -> dict:
    t = (now_ms // 1000) - event_ago_s
    return {
        "eventId": f"ev{next(_ids):08d}",
        "timestamp": t * 1000,
        "ingestionTime": now_ms - ingest_ago_s * 1000,
        "message": build.v2(A, "10.0.1.10", "10.0.2.20", 51000, 443, 6, 1, nbytes, t, t),
        **kw,
    }


async def _src(rt: Runtime, **kw: Any) -> int:
    return await insert_source(
        rt, **{**CWL_SOURCE, "lookback_h": 1, "cwl_slice_s": 1800, "cwl_overlap_s": 1200, **kw}
    )


async def _no_clock_check(self: Any) -> None:
    """These tests move the server clock forward to simulate later polls; the skew pre-check
    (tested in `test_clock_skew_precheck`) would refuse that, so it is skipped here."""


def _now_ms(rt: Runtime) -> int:
    return int(rt.clock.now().timestamp() * 1000)


async def test_poll_late_events_and_no_duplicates(
    rt: Runtime, admin: httpx.AsyncClient, fl_env: Any, monkeypatch: Any
) -> None:
    from netmon.aws.flowlogs.cwlreader import CwlPoll

    monkeypatch.setattr(CwlPoll, "check_clock", _no_clock_check)
    mock = fl_env["mock"]
    group(mock)
    now = _now_ms(rt)
    events(mock, [_ev(now, 900, 800, 100), _ev(now, 600, 500, 200), _ev(now, 30, 10, 999)])
    sid = await _src(rt)
    out = await poll(rt, sid)
    assert out["ok"], out
    assert out["committed"]["events"] == 2 and out["committed"]["records"] == 2  # 999: after c_cur
    assert (await totals(rt))["flow_app_1m"] == 300
    src = await source(rt, sid)
    cur = src["cursor"]
    assert cur["c_cur"] is None and cur["log_group"] == CWL_SOURCE["log_group"]
    assert src["detected"]["field_source"] in ("default", "describe")
    # a late event: event time inside the overlap, ingested after the first poll's c_cur
    rt.clock.set_offset(120)
    now2 = _now_ms(rt)
    events(mock, [_ev(now2, 900, 100, 50)])
    out = await poll(rt, sid)
    assert out["ok"]
    assert out["committed"]["late_recovered"] == 1
    assert (await totals(rt))["flow_app_1m"] == 300 + 999 + 50
    out = await poll(rt, sid)
    assert (await totals(rt))["flow_app_1m"] == 300 + 999 + 50  # nothing twice
    rt.clock.set_offset(0)


async def test_restart_mid_poll(rt: Runtime, admin: httpx.AsyncClient, fl_env: Any) -> None:
    mock = fl_env["mock"]
    group(mock)
    now = _now_ms(rt)
    evs = [_ev(now, s, s - 30, 10 + i) for i, s in enumerate((3500, 2500, 1500, 400))]
    events(mock, evs)
    want = sum(10 + i for i in range(4))
    sid = await _src(rt)
    calls = {"n": 0}

    async def crash_on_second() -> None:
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("simulated crash between two slices")

    rt.flowlogs.fail_after_write = crash_on_second
    out = await poll(rt, sid)
    assert not out["ok"]
    cur = (await source(rt, sid))["cursor"]
    assert cur["c_cur"] is not None and cur["scan_from"] is not None  # slice 1 committed
    partial = (await totals(rt))["flow_app_1m"]
    assert 0 < partial < want
    rt.flowlogs.fail_after_write = None
    rt.flowlogs.reset_state()
    out = await poll(rt, sid)
    assert out["ok"]
    assert (await totals(rt))["flow_app_1m"] == want
    cur = (await source(rt, sid))["cursor"]
    assert cur["c_cur"] is None
    # tail: only ids with ingestion after c_prev - tail
    lo = cur["c_prev"] - 300_000
    assert (
        await scalar(rt, "SELECT count(*) FROM cloud_traffic_tail WHERE ingestion_ms <= :lo", lo=lo)
        == 0
    )


async def test_delayed_visibility_and_throttle(
    rt: Runtime, admin: httpx.AsyncClient, fl_env: Any, monkeypatch: Any
) -> None:
    from netmon.aws.flowlogs.cwlreader import CwlPoll

    monkeypatch.setattr(CwlPoll, "check_clock", _no_clock_check)
    mock = fl_env["mock"]
    group(mock)

    async def no_sleep(_: float) -> None:
        return None

    monkeypatch.setattr(rt.flowlogs, "sleep", no_sleep)
    now = _now_ms(rt)
    hidden = _ev(now, 200, 100, 77, visible=False)
    events(mock, [_ev(now, 300, 200, 5), hidden])
    mock.state.logs["modes"]["throttle"] = 1
    sid = await _src(rt)
    out = await poll(rt, sid)
    assert out["ok"] and out["counters"]["throttled"] == 1
    assert (await totals(rt))["flow_app_1m"] == 5
    for e in mock.state.logs["groups"][CWL_SOURCE["log_group"]]["events"]:
        e["visible"] = True  # became visible after the poll (inside safety + tail)
    rt.clock.set_offset(60)
    out = await poll(rt, sid)
    assert (await totals(rt))["flow_app_1m"] == 5 + 77
    await poll(rt, sid)
    assert (await totals(rt))["flow_app_1m"] == 5 + 77
    rt.clock.set_offset(0)


async def test_unknown_group_and_unusable_fields(
    rt: Runtime, admin: httpx.AsyncClient, fl_env: Any
) -> None:
    sid = await _src(rt)
    out = await poll(rt, sid)
    assert out["error_code"] == "aws_logs_not_found"
    assert (await source(rt, sid))["health"] == "error"
    assert await rows(rt, "SELECT 1 FROM cloud_traffic_tail") == []


async def test_clock_skew_precheck(rt: Runtime, admin: httpx.AsyncClient, fl_env: Any) -> None:
    """Skew above cwl_safety_s / 2: the poll fails before reading (cursor unchanged, health
    error `aws_clock_skew`), and the Test's `filter` step fails with the `clock_skew` hint."""
    from tests.flowlogs_helpers import feats

    mock = fl_env["mock"]
    group(mock)
    events(mock, [_ev(_now_ms(rt), 600, 500, 100)])
    sid = await _src(rt)
    rt.clock.set_offset(200)  # > 60 / 2; within the stub's 5-minute signature tolerance
    try:
        out = await poll(rt, sid)
        assert out["error_code"] == "aws_clock_skew"
        src = await source(rt, sid)
        assert src["cursor"] == {} and src["health"] == "error"
        assert src["health_reasons"] == ["aws_clock_skew"]
        assert (await totals(rt))["flow_app_1m"] == 0
        await feats(admin, cloud_traffic=True)
        res = (
            await admin.post("/api/cloud/test", json={"target": "traffic_source", "source_id": sid})
        ).json()
        st = next(s for s in res["steps"] if not s["ok"])
        assert st["step"] == "filter" and st["error_code"] == "aws_clock_skew"
        assert st["hints"][0]["code"] == "clock_skew"
        assert st["hints"][0]["values"]["limit_s"] == "30.0"
    finally:
        rt.clock.set_offset(0)
    out = await poll(rt, sid)
    assert out["ok"] and (await totals(rt))["flow_app_1m"] == 100
