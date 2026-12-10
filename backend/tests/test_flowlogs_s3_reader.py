"""[1.10.0] part 2: the S3 reader against the S3 stub (architecture § 15.2.5 / § 15.2.7), in
the suite's database mode (CI runs both: TimescaleDB and NETMON_DISABLE_TIMESCALE=1).

Exactly once: a crash between the writes and the commit leaves nothing and the next poll
commits once; a crash after the commit (process memory lost) never reads the object again;
late objects inside the lookback are read; old ones are registered `skipped`; an ETag change
after `done` is counted, not re-read; a failed read is retried; budgets defer and count."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import httpx

from netmon.runtime import Runtime
from tests.conftest import requires_db
from tests.flowlogs_helpers import (
    ACCT,
    FL,
    REGION,
    A,
    B,
    build,
    execute,
    forbidden,
    gets,
    insert_source,
    poll,
    put,
    rows,
    scalar,
    source,
    totals,
)

pytestmark = requires_db


def _obj(
    rt: Runtime, minutes_ago: int, nbytes: int = 1000, *, hive: bool = False, fl: str = FL
) -> tuple[str, bytes]:
    t = rt.clock.now() - timedelta(minutes=minutes_ago)
    ts = int(t.timestamp()) - 60
    lines = [
        build.v2(A, "10.0.1.10", "10.0.2.20", 51000, 443, 6, 10, nbytes, ts, ts),
        build.v2(B, "198.51.100.7", "10.0.2.20", 40000, 22, 6, 1, 60, ts, ts, "REJECT"),
        build.nodata(A, ts),
    ]
    k = build.key("central/", ACCT, REGION, fl, t, hive=hive)
    return k, build.obj(lines)


async def test_end_to_end_and_no_reread(rt: Runtime, admin: httpx.AsyncClient, fl_env: Any) -> None:
    mock = fl_env["mock"]
    k1, b1 = _obj(rt, 30)
    k2, b2 = _obj(rt, 20, 2000)
    put(mock, k1, b1)
    put(mock, k2, b2)
    sid = await insert_source(rt)
    out = await poll(rt, sid)
    assert out["ok"], out
    assert out["committed"]["objects"] == 2 and out["committed"]["records"] == 4
    assert out["committed"]["nodata"] == 2
    t = await totals(rt)
    assert t["flow_app_1m"] == 1000 + 2000 + 60 + 60
    reg = await rows(rt, "SELECT key, state, records FROM aws_flowlog_objects ORDER BY key")
    assert [(r.state, r.records) for r in reg] == [("done", 2), ("done", 2)]
    kinds = await rows(rt, "SELECT kind, action, cloud_key FROM flow_exporters ORDER BY ext_key")
    assert {k.kind for k in kinds} == {"aws_unresolved"}  # v2: no vpc-id, no DescribeFlowLogs
    src = await source(rt, sid)
    assert src["health"] in ("ok", "warning") and src["detected"]["layout"] == "plain"
    assert src["stats"]["counters"]["objects"] == 2
    n = len(gets(mock))
    out2 = await poll(rt, sid)
    assert out2["ok"] and len(gets(mock)) == n and await totals(rt) == t
    assert forbidden(mock) == []


async def test_crash_between_write_and_commit(
    rt: Runtime, admin: httpx.AsyncClient, fl_env: Any
) -> None:
    mock = fl_env["mock"]
    k1, b1 = _obj(rt, 30)
    put(mock, k1, b1)
    sid = await insert_source(rt)

    async def crash() -> None:
        raise RuntimeError("simulated crash before commit")

    rt.flowlogs.fail_after_write = crash
    out = await poll(rt, sid)
    assert not out["ok"]
    assert await scalar(rt, "SELECT count(*) FROM aws_flowlog_objects") == 0
    assert sum((await totals(rt)).values()) == 0
    rt.flowlogs.fail_after_write = None
    rt.flowlogs.reset_state()  # a restart
    out = await poll(rt, sid)
    assert out["ok"]
    assert (await totals(rt))["flow_app_1m"] == 1060
    out = await poll(rt, sid)
    assert (await totals(rt))["flow_app_1m"] == 1060


async def test_crash_after_commit_no_reread(
    rt: Runtime, admin: httpx.AsyncClient, fl_env: Any
) -> None:
    mock = fl_env["mock"]
    k1, b1 = _obj(rt, 30)
    put(mock, k1, b1)
    sid = await insert_source(rt)
    await poll(rt, sid)
    n = len(gets(mock))
    rt.flowlogs.reset_state()  # process memory lost after the commit
    await poll(rt, sid)
    assert len(gets(mock)) == n and (await totals(rt))["flow_app_1m"] == 1060


async def test_late_old_etag_failed_retry(
    rt: Runtime, admin: httpx.AsyncClient, fl_env: Any
) -> None:
    mock = fl_env["mock"]
    sid = await insert_source(rt, lookback_h=2)
    k1, b1 = _obj(rt, 10)
    put(mock, k1, b1)
    await poll(rt, sid)
    # late delivery inside the lookback (an older key time) and one older than the lookback
    late, lb = _obj(rt, 90, 500)
    old_t = rt.clock.now() - timedelta(hours=3)
    old = build.key("central/", ACCT, REGION, FL, old_t)
    if old_t.date() == rt.clock.now().date():  # only listed when its partition is in the window
        put(mock, old, lb)
    put(mock, late, lb)
    out = await poll(rt, sid)
    assert out["ok"] and out["committed"]["objects"] == 1
    if old_t.date() == rt.clock.now().date():
        assert out["counters"]["skipped_old"] == 1
        st = await scalar(
            rt, "SELECT state || '/' || reason FROM aws_flowlog_objects WHERE key = :k", k=old
        )
        assert st == "skipped/too_old"
    # ETag changed after `done`: counted, not re-read
    n = len(gets(mock))
    mock.state.s3["buckets"]["example-flow-logs"]["objects"][k1]["etag"] = '"changed"'
    out = await poll(rt, sid)
    assert out["counters"]["changed_after_read"] == 1 and len(gets(mock)) == n
    # a failed read is registered failed with retry_at, then retried
    k3, b3 = _obj(rt, 5, 700)
    put(mock, k3, b3)
    mock.state.s3["modes"]["get_error"] = 1
    out = await poll(rt, sid)
    r = (
        await rows(
            rt,
            "SELECT state, reason, attempts, retry_at FROM aws_flowlog_objects WHERE key = :k",
            k=k3,
        )
    )[0]
    assert (r.state, r.reason, r.attempts) == ("failed", "aws_error", 1) and r.retry_at is not None
    before = (await totals(rt))["flow_app_1m"]
    await execute(
        rt,
        "UPDATE aws_flowlog_objects SET retry_at = now() - interval '1 minute' WHERE key = :k",
        k=k3,
    )
    out = await poll(rt, sid)
    assert await scalar(rt, "SELECT state FROM aws_flowlog_objects WHERE key = :k", k=k3) == "done"
    assert (await totals(rt))["flow_app_1m"] == before + 760


async def test_unsupported_bomb_foreign_and_budgets(
    rt: Runtime, admin: httpx.AsyncClient, fl_env: Any
) -> None:
    mock = fl_env["mock"]
    await admin.put(
        "/api/settings",
        json={"aws_flowlogs_max_decompressed_mb": 64, "aws_flowlogs_batch_objects": 1},
    )
    t = rt.clock.now() - timedelta(minutes=15)
    put(mock, build.key("central/", ACCT, REGION, FL, t, ext=".log.parquet"), build.PARQUET)
    put(mock, build.key("central/", ACCT, REGION, FL, t), build.bomb(70))
    part = build.key("central/", ACCT, REGION, FL, t).rsplit("/", 1)[0]
    put(mock, f"{part}/README.txt", b"x")
    for i in range(3):
        k, b = _obj(rt, 25 - i)
        put(mock, k, b)
    sid = await insert_source(rt)
    out = await poll(rt, sid)
    c = {**out["counters"], **{k: v for k, v in out["committed"].items()}}
    assert c["unsupported_format"] == 1 and c["foreign_keys"] == 1
    assert c["too_large"] == 1 and c["failed_objects"] == 1
    assert out["committed"]["objects"] == 3
    reasons = {r.reason for r in await rows(rt, "SELECT reason FROM aws_flowlog_objects")}
    assert reasons >= {"unsupported_format", "too_large", None}
    src = await source(rt, sid)
    assert "limit:aws_flowlogs_max_decompressed_mb" in src["health_reasons"]
    ev = await rows(rt, "SELECT message FROM events WHERE kind = 'system'")
    assert any("aws_flowlogs_max_decompressed_mb" in e.message for e in ev)


async def test_list_page_budget_defers(rt: Runtime, admin: httpx.AsyncClient, fl_env: Any) -> None:
    mock = fl_env["mock"]
    await admin.put("/api/settings", json={"aws_flowlogs_max_list_pages": 3})
    mock.state.s3["page_size"] = 1
    for i in range(4):
        k, b = _obj(rt, 30 - i)
        put(mock, k, b)
    sid = await insert_source(rt)
    out = await poll(rt, sid)
    assert out["counters"]["deferred_pages"] >= 1
    src = await source(rt, sid)
    assert src["stats"]["counters"]["deferred_pages"] >= 1
    assert "limit:aws_flowlogs_max_list_pages" in src["health_reasons"]


async def test_hive_v5_vpc_exporters(rt: Runtime, admin: httpx.AsyncClient, fl_env: Any) -> None:
    mock = fl_env["mock"]
    t = rt.clock.now() - timedelta(minutes=20)
    ts = int(t.timestamp())
    vpc, sub = "vpc-0a1b2c3d4e5f67890", "subnet-0123456789abcdef0"
    lines = [
        build.v5(vpc, sub, A, "10.0.1.10", "10.0.2.20", 51000, 443, 1500, ts, ts + 60, "egress"),
        build.v5(vpc, sub, B, "10.0.1.10", "10.0.2.20", 51000, 443, 1500, ts, ts + 60, "ingress"),
    ]
    for i in range(10):  # learning: B's address seen in 10 records
        lines.append(
            build.v5(vpc, sub, B, "10.0.2.20", f"192.0.2.{i}", 443, 50000 + i, 10, ts, ts, "egress")
        )
    put(
        mock,
        build.key("central/", ACCT, REGION, FL, t, hive=True, hourly=True),
        build.obj(lines, build.CUSTOM_V5),
    )
    sid = await insert_source(rt)
    out = await poll(rt, sid)
    assert out["ok"], out
    src = await source(rt, sid)
    assert src["detected"]["layout"] == "hive" and src["detected"]["hourly"] is True
    ex = await rows(
        rt, "SELECT kind, cloud_key, action, vpc_id FROM flow_exporters ORDER BY ext_key"
    )
    ck = f"aws:{ACCT}:{REGION}:{vpc}"
    assert {(e.kind, e.cloud_key, e.action) for e in ex} >= {
        ("aws_vpc", ck, "accept"),
        ("aws_vpc", ck, "reject"),
    }
    ifs = await rows(
        rt, "SELECT eni_id, if_index, subnet_id FROM aws_flow_interfaces ORDER BY if_index"
    )
    assert [(i.eni_id, i.if_index, i.subnet_id) for i in ifs] == [(A, 1, sub), (B, 2, sub)]
    # the ingress at B is a twin of A's egress only once A's address is known (not learned
    # from 1 record): counted here, as the design's approximation allows
    assert (await totals(rt))["flow_app_1m"] == 1500 * 2 + 100


async def test_no_such_bucket_is_an_error(
    rt: Runtime, admin: httpx.AsyncClient, fl_env: Any
) -> None:
    sid = await insert_source(rt, bucket="other-bucket-name")
    out = await poll(rt, sid)
    assert out["error_code"] == "aws_s3_no_such_bucket"
    src = await source(rt, sid)
    assert (
        src["health"] == "error" and src["stats"]["last_error"]["code"] == "aws_s3_no_such_bucket"
    )
    ev = await rows(rt, "SELECT message FROM events WHERE kind = 'system'")
    assert any("is in error" in e.message for e in ev)


async def test_truncated_body_is_a_failed_read(
    rt: Runtime, admin: httpx.AsyncClient, fl_env: Any
) -> None:
    """The S3 stub's `truncate` mode sends half the object: a gzip stream cut short is a
    `gzip_error` (no aggregate written, registered failed with a retry), read again later."""
    mock = fl_env["mock"]
    k, b = _obj(rt, 30, 4000)
    put(mock, k, b)
    sid = await insert_source(rt)
    mock.state.s3["modes"]["truncate"] = 1
    out = await poll(rt, sid)
    assert out["ok"] and out["committed"]["failed_objects"] == 1
    assert any(e.get("truncated") for e in gets(mock))
    r = (
        await rows(
            rt, "SELECT state, reason, attempts FROM aws_flowlog_objects WHERE key = :k", k=k
        )
    )[0]
    assert (r.state, r.reason, r.attempts) == ("failed", "gzip_error", 1)
    assert sum((await totals(rt)).values()) == 0
    await execute(
        rt,
        "UPDATE aws_flowlog_objects SET retry_at = now() - interval '1 minute' WHERE key = :k",
        k=k,
    )
    out = await poll(rt, sid)
    assert await scalar(rt, "SELECT state FROM aws_flowlog_objects WHERE key = :k", k=k) == "done"
    assert (await totals(rt))["flow_app_1m"] == 4060
