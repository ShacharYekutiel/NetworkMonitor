"""[1.10.0 search] Raw rows in the batch transaction (architecture § 15.2.23), in the suite's
database mode (CI runs both: TimescaleDB hypertable and NETMON_DISABLE_TIMESCALE=1 partitions).

- store ON: one row per record, both directions kept (`counted` false for the twin), NODATA /
  SKIPDATA rows with their status; the summaries, counters and dimension rows are byte-identical
  to the same input with the store OFF; store OFF writes no row and no `stats.raw`;
- exactly once: a crash between the writes and the commit leaves no raw row (S3), a crash
  between two CloudWatch Logs slices leaves the first slice's rows and the re-read adds the rest
  once;
- the daily budget: rows over it are counted (`dropped_*`), the health reason
  `limit:cloud_traffic_raw_max_records_day` and one `system` event, the summaries complete; a new
  UTC day resets it;
- the savepoint: a database error in the raw write commits the aggregates and the register,
  counts `errors_total`, sets `raw_store_error`;
- records older than the record retention are not written (`too_old_total`);
- `raw_store` turned OFF mid-poll: the locked row is re-read, nothing stored."""

from __future__ import annotations

import itertools
from datetime import timedelta
from typing import Any

import httpx
from sqlalchemy import text

from netmon.runtime import Runtime
from tests.conftest import requires_db
from tests.flowlogs_helpers import (
    ACCT,
    CWL_SOURCE,
    FL,
    REGION,
    A,
    B,
    build,
    events,
    execute,
    feats,
    group,
    insert_source,
    poll,
    put,
    rows,
    scalar,
    source,
    totals,
)

pytestmark = requires_db
VPC = "vpc-0a1b2c3d4e5f67890"
SUB = "subnet-0123456789abcdef0"
CK = f"aws:{ACCT}:{REGION}:{VPC}"
V5_FLAGS = build.CUSTOM_V5  # has tcp-flags (column 20) and flow-direction


def _v5(eni: str, src: str, dst: str, sport: int, dport: int, n: int, ts: int, d: str, **kw: Any):
    return build.v5(VPC, SUB, eni, src, dst, sport, dport, n, ts, ts, d, **kw)


def _lines(ts: int) -> list[str]:
    return [
        _v5(A, "10.0.1.10", "10.0.2.20", 51000, 443, 1000, ts, "egress"),
        _v5(B, "10.0.1.10", "10.0.2.20", 51000, 443, 1000, ts, "ingress"),  # the twin
        _v5(B, "198.51.100.7", "10.0.2.20", 40000, 22, 60, ts, "ingress", action="REJECT"),
        _v5(B, "10.0.1.10", "10.0.2.20", 52000, 5432, 120, ts, "ingress", action="REJECT"),
        # NODATA / SKIPDATA in the v5 format (24 fields)
        f"5 {VPC} {SUB} - {A} {ACCT} - - - - - - - - - - {ts} {ts + 60} - - NODATA - -",
        f"5 {VPC} {SUB} - {B} {ACCT} - - - - - - - - - - {ts} {ts + 60} - - SKIPDATA - -",
    ]


def _object(rt: Runtime, minutes_ago: int = 20) -> tuple[str, bytes]:
    t = rt.clock.now() - timedelta(minutes=minutes_ago)
    return build.key("central/", ACCT, REGION, FL, t), build.obj(
        _lines(int(t.timestamp())), V5_FLAGS
    )


async def _addresses(rt: Runtime) -> None:
    for eni, ip in ((A, "10.0.1.10"), (B, "10.0.2.20")):
        await execute(
            rt,
            "INSERT INTO cloud_addresses (traffic_key, ip, interface_id, origin, last_seen) "
            "VALUES (:ck, CAST(:ip AS inet), :eni, 'lookup', now()) "
            "ON CONFLICT DO NOTHING",
            ck=CK,
            ip=ip,
            eni=eni,
        )


async def _snapshot(rt: Runtime, sid: int) -> dict[str, Any]:
    """Everything the summaries show (ids replaced by the exporter keys)."""
    out: dict[str, Any] = {}
    for t in ("flow_if_1m", "flow_app_1m", "flow_host_1m", "flow_conv_1m"):
        rs = await rows(
            rt,
            f"SELECT e.ext_key, row_to_json(x)::jsonb - 'exporter_id' AS r FROM {t} x "  # noqa: S608
            "JOIN flow_exporters e ON e.id = x.exporter_id ORDER BY 1, 2::text",
        )
        out[t] = [(r.ext_key, r.r) for r in rs]
    out["exporters"] = [
        tuple(r)
        for r in await rows(
            rt,
            "SELECT ext_key, kind, records_total FROM flow_exporters WHERE kind <> 'device' "
            "ORDER BY ext_key",
        )
    ]
    out["interfaces"] = [
        tuple(r)
        for r in await rows(
            rt, "SELECT cloud_key, eni_id, if_index FROM cloud_traffic_interfaces ORDER BY 1, 2"
        )
    ]
    src = await source(rt, sid)
    out["counters"] = src["stats"]["counters"]
    out["register"] = [
        tuple(r) for r in await rows(rt, "SELECT state, records FROM cloud_traffic_objects")
    ]
    return out


async def _restart_tables(rt: Runtime) -> None:
    await execute(
        rt,
        "TRUNCATE flow_exporters, flow_if_1m, flow_app_1m, flow_host_1m, flow_conv_1m, "
        "cloud_traffic_sources, cloud_traffic_objects, cloud_traffic_tail, "
        "cloud_traffic_interfaces, "
        "cloud_addresses, cloud_traffic_records, events RESTART IDENTITY CASCADE",
    )
    rt.flowlogs.reset_state()


async def _records(rt: Runtime) -> list[Any]:
    return await rows(
        rt,
        "SELECT host(src_ip) AS src, host(dst_ip) AS dst, src_port, dst_port, protocol, packets, "
        "bytes, action, direction, counted, log_status, tcp_flags, flow_direction, "
        "host(pkt_src_ip) AS pkt_src, if_index, exporter_id, source_id, start_ts, end_ts "
        "FROM cloud_traffic_records ORDER BY id",
    )


async def test_store_on_keeps_summaries_identical(
    rt: Runtime, admin: httpx.AsyncClient, fl_env: Any
) -> None:
    mock = fl_env["mock"]
    key, body = _object(rt)
    put(mock, key, body)
    # store OFF: today's behaviour, no row, no `stats.raw`
    await _addresses(rt)
    sid = await insert_source(rt)
    out = await poll(rt, sid)
    assert out["ok"], out
    off = await _snapshot(rt, sid)
    assert await scalar(rt, "SELECT count(*) FROM cloud_traffic_records") == 0
    assert "raw" not in (await source(rt, sid))["stats"]
    assert off["counters"]["twin_skipped"] == 1 and off["counters"]["nodata"] == 1
    # the same object with the store ON
    await _restart_tables(rt)
    await _addresses(rt)
    sid = await insert_source(rt, raw_store=True)
    out = await poll(rt, sid)
    assert out["ok"], out
    on = await _snapshot(rt, sid)
    assert on == off
    recs = await _records(rt)
    assert len(recs) == 6
    by = [(r.src, r.dst_port, r.direction, r.counted, r.action, r.log_status) for r in recs]
    assert by == [
        ("10.0.1.10", 443, 2, True, 1, 0),
        ("10.0.1.10", 443, 1, False, 1, 0),  # the twin: kept, not counted
        ("198.51.100.7", 22, 1, True, 2, 0),
        ("10.0.1.10", 5432, 1, True, 2, 0),
        (None, 0, 0, False, 0, 1),  # NODATA
        (None, 0, 0, False, 0, 2),  # SKIPDATA
    ]
    assert recs[0].tcp_flags == 2 and recs[0].flow_direction == 2 and recs[1].flow_direction == 1
    assert recs[0].pkt_src == "10.0.1.10" and {r.source_id for r in recs} == {sid}
    acc = await scalar(rt, "SELECT id FROM flow_exporters WHERE ext_key = :k", k=f"{CK}:accept")
    rej = await scalar(rt, "SELECT id FROM flow_exporters WHERE ext_key = :k", k=f"{CK}:reject")
    assert [r.exporter_id for r in recs] == [acc, acc, rej, rej, acc, acc]
    ifx = {
        r.eni_id: r.if_index
        for r in await rows(rt, "SELECT eni_id, if_index FROM cloud_traffic_interfaces")
    }
    assert [r.if_index for r in recs] == [ifx[A], ifx[B], ifx[B], ifx[B], ifx[A], ifx[B]]
    raw = (await source(rt, sid))["stats"]["raw"]
    assert raw["stored_today"] == 6 and raw["stored_total"] == 6 and raw["dropped_today"] == 0
    assert raw["first_stored_at"] and sum(raw["days"].values()) == 6
    # the source answer and the records status (viewer) carry the usage
    await feats(admin, cloud_traffic=True)
    r = await admin.get(f"/api/cloud/traffic/sources/{sid}")
    assert r.status_code == 200
    body_ = r.json()
    assert body_["raw_store"] is True and body_["raw"]["stored_today"] == 6
    assert body_["raw"]["over_budget"] is False and body_["raw"]["budget"] == 0
    st = (await admin.get("/api/flows/search/records/status?source=cloud")).json()
    assert st["mode"] == rt.flow_records_mode and st["retention_h"] == 72
    assert [(s["id"], s["raw_store"], s["usage"]["stored_today"]) for s in st["sources"]] == [
        (sid, True, 6)
    ]
    assert st["sources"][0]["records_from"] is not None
    cs = (await admin.get("/api/flows/cloud/status")).json()
    assert [s["raw_store"] for s in cs["sources"]] == [True]
    # a second poll reads nothing again: no duplicate row
    out = await poll(rt, sid)
    assert out["ok"] and await scalar(rt, "SELECT count(*) FROM cloud_traffic_records") == 6


async def test_s3_crash_between_write_and_commit(
    rt: Runtime, admin: httpx.AsyncClient, fl_env: Any
) -> None:
    mock = fl_env["mock"]
    key, body = _object(rt)
    put(mock, key, body)
    sid = await insert_source(rt, raw_store=True)

    async def crash() -> None:
        raise RuntimeError("simulated crash before commit")

    rt.flowlogs.fail_after_write = crash
    out = await poll(rt, sid)
    assert not out["ok"]
    assert await scalar(rt, "SELECT count(*) FROM cloud_traffic_records") == 0
    assert await scalar(rt, "SELECT count(*) FROM cloud_traffic_objects") == 0
    assert "raw" not in (await source(rt, sid))["stats"]
    rt.flowlogs.fail_after_write = None
    rt.flowlogs.reset_state()  # a restart
    assert (await poll(rt, sid))["ok"]
    assert await scalar(rt, "SELECT count(*) FROM cloud_traffic_records") == 6
    assert (await poll(rt, sid))["ok"]
    assert await scalar(rt, "SELECT count(*) FROM cloud_traffic_records") == 6
    assert (await source(rt, sid))["stats"]["raw"]["stored_total"] == 6


_ids = itertools.count(1)


def _ev(now_ms: int, event_ago_s: int, ingest_ago_s: int, nbytes: int) -> dict:
    t = (now_ms // 1000) - event_ago_s
    return {
        "eventId": f"rawev{next(_ids):08d}",
        "timestamp": t * 1000,
        "ingestionTime": now_ms - ingest_ago_s * 1000,
        "message": build.v2(A, "10.0.1.10", "10.0.2.20", 51000, 443, 6, 1, nbytes, t, t),
    }


async def test_cwl_exactly_once_across_a_crash_between_slices(
    rt: Runtime, admin: httpx.AsyncClient, fl_env: Any
) -> None:
    mock = fl_env["mock"]
    group(mock)
    now = int(rt.clock.now().timestamp() * 1000)
    evs = [_ev(now, s, s - 30, 10 + i) for i, s in enumerate((3500, 2500, 1500, 400))]
    nod = dict(_ev(now, 2400, 2370, 0))
    t = nod["timestamp"] // 1000
    nod["message"] = build.nodata(B, t)
    events(mock, [*evs, nod])
    sid = await insert_source(
        rt,
        **{**CWL_SOURCE, "lookback_h": 1, "cwl_slice_s": 1800, "cwl_overlap_s": 1200},
        raw_store=True,
    )
    calls = {"n": 0}

    async def crash_on_second() -> None:
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("simulated crash between two slices")

    rt.flowlogs.fail_after_write = crash_on_second
    out = await poll(rt, sid)
    assert not out["ok"]
    partial = int(await scalar(rt, "SELECT count(*) FROM cloud_traffic_records"))
    assert 0 < partial < 5
    assert partial == (await source(rt, sid))["stats"]["raw"]["stored_total"]
    rt.flowlogs.fail_after_write = None
    rt.flowlogs.reset_state()
    assert (await poll(rt, sid))["ok"]
    recs = await _records(rt)
    assert len(recs) == 5
    assert sorted(r.bytes for r in recs if r.log_status == 0) == [10, 11, 12, 13]
    assert [r.log_status for r in recs].count(1) == 1
    assert (await totals(rt))["flow_app_1m"] == 10 + 11 + 12 + 13
    assert (await source(rt, sid))["stats"]["raw"]["stored_total"] == 5
    assert (await source(rt, sid))["stats"]["counters"]["nodata"] == 1


async def test_daily_budget(rt: Runtime, admin: httpx.AsyncClient, fl_env: Any) -> None:
    mock = fl_env["mock"]
    r = await admin.put("/api/settings", json={"cloud_traffic_raw_max_records_day": 2})
    assert r.status_code == 200, r.text
    key, body = _object(rt)
    put(mock, key, body)
    await _addresses(rt)  # the twin is skipped by the summaries
    sid = await insert_source(rt, raw_store=True)
    out = await poll(rt, sid)
    assert out["ok"], out
    assert await scalar(rt, "SELECT count(*) FROM cloud_traffic_records") == 2
    src = await source(rt, sid)
    raw = src["stats"]["raw"]
    assert (raw["stored_today"], raw["dropped_today"], raw["dropped_total"]) == (2, 4, 4)
    assert "limit:cloud_traffic_raw_max_records_day" in src["health_reasons"]
    assert src["health"] == "warning"
    ev = await rows(rt, "SELECT message FROM events WHERE message LIKE '%daily record budget%'")
    assert len(ev) == 1 and "cloud_traffic_raw_max_records_day" in ev[0].message
    assert "summaries are complete" in ev[0].message
    # the summaries are complete (twin skipped as always)
    assert (await totals(rt))["flow_app_1m"] == 1000 + 60 + 120
    await feats(admin, cloud_traffic=True)
    api = (await admin.get(f"/api/cloud/traffic/sources/{sid}")).json()["raw"]
    assert api["over_budget"] is True and api["budget"] == 2 and api["dropped_today"] == 4
    # a second object the same day: all over budget
    k2, b2 = _object(rt, 10)
    put(mock, k2, b2)
    assert (await poll(rt, sid))["ok"]
    assert await scalar(rt, "SELECT count(*) FROM cloud_traffic_records") == 2
    assert (await source(rt, sid))["stats"]["raw"]["dropped_today"] == 10
    # a new UTC day: the budget starts again
    await execute(
        rt,
        "UPDATE cloud_traffic_sources SET stats = jsonb_set(stats, '{raw,day}', '\"2000-01-01\"')",
    )
    k3, b3 = _object(rt, 5)
    put(mock, k3, b3)
    assert (await poll(rt, sid))["ok"]
    assert await scalar(rt, "SELECT count(*) FROM cloud_traffic_records") == 4
    raw = (await source(rt, sid))["stats"]["raw"]
    assert (raw["stored_today"], raw["dropped_today"], raw["stored_total"]) == (2, 4, 4)


async def test_raw_error_rolls_back_to_the_savepoint_only(
    rt: Runtime, admin: httpx.AsyncClient, fl_env: Any, monkeypatch: Any
) -> None:
    from netmon.aws.flowlogs import rawstore

    mock = fl_env["mock"]
    real_copy = rawstore._copy  # noqa: SLF001

    async def failing_copy(session: Any, gen: Any) -> int:
        n = await real_copy(session, gen)  # the rows reach the table, then a database error
        await session.execute(text("SELECT 1 / 0"))
        return n

    monkeypatch.setattr(rawstore, "_copy", failing_copy)
    key, body = _object(rt)
    put(mock, key, body)
    await _addresses(rt)  # the twin is skipped by the summaries
    sid = await insert_source(rt, raw_store=True)
    out = await poll(rt, sid)
    assert out["ok"], out
    assert await scalar(rt, "SELECT count(*) FROM cloud_traffic_records") == 0
    assert await scalar(rt, "SELECT count(*) FROM cloud_traffic_objects WHERE state = 'done'") == 1
    assert (await totals(rt))["flow_app_1m"] == 1000 + 60 + 120
    src = await source(rt, sid)
    assert src["stats"]["raw"]["errors_total"] == 6 and src["stats"]["raw"]["stored_total"] == 0
    assert "raw_store_error" in src["health_reasons"] and src["health"] == "warning"
    ev = await rows(rt, "SELECT message FROM events WHERE message LIKE '%stored for search%'")
    assert len(ev) == 1 and "22012" in ev[0].message  # the SQLSTATE only (division_by_zero)
    monkeypatch.setattr(rawstore, "_copy", real_copy)
    # the error is not retried for that object (its marker committed); a new one is stored
    k2, b2 = _object(rt, 10)
    put(mock, k2, b2)
    assert (await poll(rt, sid))["ok"]
    assert await scalar(rt, "SELECT count(*) FROM cloud_traffic_records") == 6


async def test_too_old_and_turned_off_mid_poll(
    rt: Runtime, admin: httpx.AsyncClient, fl_env: Any, monkeypatch: Any
) -> None:
    mock = fl_env["mock"]
    r = await admin.put("/api/settings", json={"cloud_traffic_raw_retention_hours": 1})
    assert r.status_code == 200, r.text
    key, body = _object(rt, 90)  # inside the 6 h lookback, older than the record retention
    put(mock, key, body)
    await _addresses(rt)  # the twin is skipped by the summaries
    sid = await insert_source(rt, raw_store=True)
    assert (await poll(rt, sid))["ok"]
    assert await scalar(rt, "SELECT count(*) FROM cloud_traffic_records") == 0
    raw = (await source(rt, sid))["stats"]["raw"]
    assert raw["too_old_total"] == 6 and raw["stored_total"] == 0
    assert (await totals(rt))["flow_app_1m"] == 1000 + 60 + 120  # the summaries have them
    # turned OFF after the poll started (before its commit): the locked row decides
    k2, b2 = _object(rt, 10)
    put(mock, k2, b2)
    real = rt.flowlogs.report_prep

    async def switch_off(src: dict[str, Any], counters: Any) -> None:
        await execute(rt, "UPDATE cloud_traffic_sources SET raw_store = false")
        await real(src, counters)

    monkeypatch.setattr(rt.flowlogs, "report_prep", switch_off)
    assert (await poll(rt, sid))["ok"]
    assert await scalar(rt, "SELECT count(*) FROM cloud_traffic_records") == 0
    assert (await source(rt, sid))["stats"]["raw"]["stored_total"] == 0
    assert (await totals(rt))["flow_app_1m"] == 2 * (1000 + 60 + 120)
