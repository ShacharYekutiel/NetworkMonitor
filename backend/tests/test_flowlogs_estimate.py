"""[1.10.0 search] The source Test's volume estimate (architecture § 15.2.24) against the AWS
stubs: S3 (records per object scaled from the 1 MiB `Range` read, objects in the newest hour of
the newest partition, `partial` with several accounts / regions) and CloudWatch Logs (one
bounded `FilterLogEvents` window, `lower_bound` when the page cap is reached). The Test still
writes nothing: no register row, no cursor, no record."""

from __future__ import annotations

import random
from datetime import timedelta
from typing import Any

import httpx
import pytest

from netmon.runtime import Runtime
from tests.conftest import requires_db
from tests.flowlogs_helpers import (
    ACCT,
    CWL_SOURCE,
    FL,
    REGION,
    S3_SOURCE,
    A,
    build,
    events,
    feats,
    group,
    put,
    scalar,
)

pytestmark = requires_db


def _big_lines(n: int, ts: int) -> list[str]:
    rnd = random.Random(7)  # noqa: S311 - test data
    out = []
    for _ in range(n):
        src = f"10.{rnd.randrange(256)}.{rnd.randrange(256)}.{rnd.randrange(256)}"
        dst = f"172.{rnd.randrange(16, 32)}.{rnd.randrange(256)}.{rnd.randrange(256)}"
        out.append(
            build.v2(
                A,
                src,
                dst,
                rnd.randrange(1024, 65535),
                rnd.randrange(1, 65535),
                6,
                rnd.randrange(1, 999),
                rnd.randrange(40, 999_999),
                ts,
                ts + rnd.randrange(60),
            )
        )
    return out


async def test_s3_estimate(rt: Runtime, admin: httpx.AsyncClient, fl_env: Any) -> None:
    mock = fl_env["mock"]
    await feats(admin, cloud_traffic=True)
    now = rt.clock.now()
    if (now - timedelta(minutes=5)).date() != now.date():
        pytest.skip("too close to midnight UTC: the objects would span two day partitions")
    n = 120_000
    t1 = now - timedelta(minutes=1)
    big = build.obj(_big_lines(n, int(t1.timestamp())))
    assert len(big) > 1_100_000  # larger than the Test's 1 MiB Range read
    put(mock, build.key("central/", ACCT, REGION, FL, t1), big)
    small = build.obj([build.v2(A, "10.0.0.1", "10.0.0.2", 1, 2, 6, 1, 10, 1, 1)])
    for m in (2, 3):  # the same hour: 3 objects per hour
        put(mock, build.key("central/", ACCT, REGION, FL, now - timedelta(minutes=m)), small)
    old = now - timedelta(minutes=90)
    if old.date() == now.date():  # older than the hour: not counted
        put(mock, build.key("central/", ACCT, REGION, FL, old), small)
    res = (
        await admin.post("/api/cloud/test", json={"target": "traffic_source", "source": S3_SOURCE})
    ).json()
    assert res["ok"], res
    est = res["detected"]["estimate"]
    assert est["basis"] == "s3_sample" and est["approximate"] is True
    assert est["partial"] is False and est["lower_bound"] is False
    m = est["measured"]
    assert m["objects_per_hour"] == 3
    assert m["partition"].startswith("central/AWSLogs/") and m["partition"].endswith("/")
    assert abs(m["records_per_object"] - n) < 0.05 * n
    assert est["records_per_day"] == m["records_per_object"] * 3 * 24
    rpd = est["records_per_day"]
    assert est["row_bytes"] == {"plain": 340, "timescale": 25}
    assert est["retention_h"] == 72 and est["mode"] == rt.flow_records_mode
    assert est["storage_bytes"]["plain"] == rpd * 340 * 72 // 24
    assert est["storage_bytes"]["plain_max"] == rpd * 340 * 96 // 24
    assert est["storage_bytes"]["timescale"] == rpd * (66 * 25 + 6 * 340) // 24
    assert est["budget"] == 0 and est["over_budget_per_day"] == 0
    # with a budget: what it would not store
    r = await admin.put("/api/settings", json={"cloud_traffic_raw_max_records_day": 1_000_000})
    assert r.status_code == 200
    res = (
        await admin.post("/api/cloud/test", json={"target": "traffic_source", "source": S3_SOURCE})
    ).json()
    est = res["detected"]["estimate"]
    assert est["budget"] == 1_000_000
    assert est["over_budget_per_day"] == est["records_per_day"] - 1_000_000
    # the Test writes nothing
    assert await scalar(rt, "SELECT count(*) FROM cloud_traffic_objects") == 0
    assert await scalar(rt, "SELECT count(*) FROM cloud_traffic_records") == 0


async def test_s3_estimate_partial_with_two_regions(
    rt: Runtime, admin: httpx.AsyncClient, fl_env: Any
) -> None:
    mock = fl_env["mock"]
    await feats(admin, cloud_traffic=True)
    now = rt.clock.now()
    small = build.obj([build.v2(A, "10.0.0.1", "10.0.0.2", 1, 2, 6, 1, 10, 1, 1)] * 4)
    put(mock, build.key("central/", ACCT, REGION, FL, now - timedelta(minutes=1)), small)
    put(mock, build.key("central/", ACCT, "eu-central-1", FL, now - timedelta(minutes=2)), small)
    res = (
        await admin.post("/api/cloud/test", json={"target": "traffic_source", "source": S3_SOURCE})
    ).json()
    assert res["ok"], res
    est = res["detected"]["estimate"]
    assert est["partial"] is True and est["measured"]["records_per_object"] == 4
    assert REGION in est["measured"]["partition"]


async def test_failed_test_has_no_estimate(
    rt: Runtime, admin: httpx.AsyncClient, fl_env: Any
) -> None:
    await feats(admin, cloud_traffic=True)
    res = (
        await admin.post("/api/cloud/test", json={"target": "traffic_source", "source": S3_SOURCE})
    ).json()
    assert not res["ok"] and res["detected"]["estimate"] is None  # no object: list failed


def _ev(i: int, t_ms: int) -> dict[str, Any]:
    t = t_ms // 1000
    return {
        "eventId": f"estev{i:08d}",
        "timestamp": t_ms,
        "ingestionTime": t_ms + 1000,
        "message": build.v2(A, "10.0.1.10", "10.0.2.20", 51000, 443, 6, 1, 10, t, t),
    }


async def test_cwl_estimate_and_lower_bound(
    rt: Runtime, admin: httpx.AsyncClient, fl_env: Any
) -> None:
    mock = fl_env["mock"]
    await feats(admin, cloud_traffic=True)
    group(mock)
    now_ms = int(rt.clock.now().timestamp() * 1000)
    inside = [_ev(i, now_ms - 14 * 60_000 + i * 1000) for i in range(7)]
    outside = [_ev(100 + i, now_ms - 3 * 60_000 + i * 1000) for i in range(4)]
    events(mock, inside + outside)
    mock.state.logs["page_size"] = 3
    res = (
        await admin.post("/api/cloud/test", json={"target": "traffic_source", "source": CWL_SOURCE})
    ).json()
    assert res["ok"], res
    est = res["detected"]["estimate"]
    assert est["basis"] == "cwl_window" and est["lower_bound"] is False
    assert est["measured"] == {"window_s": 300, "events": 7}
    assert est["records_per_day"] == 7 * 288
    r = await admin.put("/api/settings", json={"cloud_traffic_test_estimate_pages": 2})
    assert r.status_code == 200
    res = (
        await admin.post("/api/cloud/test", json={"target": "traffic_source", "source": CWL_SOURCE})
    ).json()
    est = res["detected"]["estimate"]
    assert est["lower_bound"] is True and est["records_per_day"] == 6 * 288
    assert await scalar(rt, "SELECT count(*) FROM cloud_traffic_records") == 0
