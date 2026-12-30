"""[1.10.0 search] Milestone A API (api.md § "[1.10.0 search]"): `FlowLogSource.raw_store` / `raw`,
`FlowLogSourceIn.raw_store` (no Test needed: not part of `source_hash`), the audit actions
`aws_flowlog_source.raw_store_on|off`, the `cloud_traffic_raw_*` / `…_test_estimate_pages`
settings (defaults, ranges), `GET /api/flows/cloud/records/status` (viewer; no bucket / prefix
/ log group), and with `cloud_traffic` OFF: 409, no partition, no row, retention still runs;
dimension rows kept while a stored record may reference them."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import httpx

from netmon.aws.flowlogs import rawstore
from netmon.runtime import Runtime
from tests.conftest import requires_db
from tests.flowlogs_helpers import (
    BUCKET,
    S3_SOURCE,
    execute,
    feats,
    insert_source,
    rows,
    scalar,
)

pytestmark = requires_db

RAW_DEFAULTS = {
    "cloud_traffic_raw_retention_hours": 72,
    "cloud_traffic_raw_max_records_day": 0,
    "cloud_traffic_raw_compress_after_hours": 6,
    "cloud_traffic_raw_chunk_minutes": 60,
    "cloud_traffic_raw_partitions_ahead_days": 2,
    "cloud_traffic_test_estimate_pages": 5,
}


async def test_settings_defaults_and_ranges(rt: Runtime, admin: httpx.AsyncClient) -> None:
    s = (await admin.get("/api/settings")).json()
    for k, v in RAW_DEFAULTS.items():
        assert s[k] == v, k
    for k, bad in (
        ("cloud_traffic_raw_retention_hours", 0),
        ("cloud_traffic_raw_retention_hours", 87_601),
        ("cloud_traffic_raw_max_records_day", -1),
        ("cloud_traffic_raw_max_records_day", 10_000_000_001),
        ("cloud_traffic_raw_chunk_minutes", 14),
        ("cloud_traffic_raw_partitions_ahead_days", 0),
        ("cloud_traffic_test_estimate_pages", 0),
    ):
        r = await admin.put("/api/settings", json={k: bad})
        assert r.status_code == 422, (k, bad)
    r = await admin.put(
        "/api/settings",
        json={
            "cloud_traffic_raw_max_records_day": 10_000_000_000,
            "cloud_traffic_raw_retention_hours": 24,
        },
    )
    assert r.status_code == 200, r.text
    s = (await admin.get("/api/settings")).json()
    assert s["cloud_traffic_raw_max_records_day"] == 10_000_000_000
    assert s["cloud_traffic_raw_retention_hours"] == 24
    from netmon.aws.flowlogs import settings as fls

    for k in RAW_DEFAULTS:  # every limit has its reason
        assert len(fls.reason(k)) > 20, k


async def test_raw_store_toggle_needs_no_test_and_is_audited(
    rt: Runtime, admin: httpx.AsyncClient, fl_env: Any
) -> None:
    await feats(admin, audit=True, cloud_traffic=True)
    sid = await insert_source(rt)  # enabled; the Test is required for bound changes
    r = await admin.get(f"/api/cloud/traffic/sources/{sid}")
    src = r.json()
    assert src["raw_store"] is False
    assert src["raw"] == {
        "day": src["raw"]["day"],
        "stored_today": 0,
        "dropped_today": 0,
        "stored_total": 0,
        "dropped_total": 0,
        "too_old_total": 0,
        "errors_total": 0,
        "first_stored_at": None,
        "last_stored_at": None,
        "approx_bytes": src["raw"]["approx_bytes"],
        "budget": 0,
        "over_budget": False,
    }
    r = await admin.patch(f"/api/cloud/traffic/sources/{sid}", json={"raw_store": True})
    assert r.status_code == 200, r.text
    assert r.json()["raw_store"] is True and r.json()["enabled"] is True
    r = await admin.patch(f"/api/cloud/traffic/sources/{sid}", json={"raw_store": None})
    assert r.status_code == 200 and r.json()["raw_store"] is True  # null keeps the value
    r = await admin.patch(f"/api/cloud/traffic/sources/{sid}", json={"raw_store": False})
    assert r.status_code == 200 and r.json()["raw_store"] is False
    r = await admin.post(
        "/api/cloud/traffic/sources", json={**S3_SOURCE, "name": "second", "raw_store": True}
    )
    assert r.status_code == 201, r.text
    assert r.json()["raw_store"] is True
    audit = await rows(
        rt,
        "SELECT action, entity_id FROM audit_log WHERE action LIKE 'aws_flowlog_source.%' "
        "ORDER BY id",
    )
    acts = [a.action for a in audit]
    assert acts.count("aws_flowlog_source.raw_store_on") == 2
    assert acts.count("aws_flowlog_source.raw_store_off") == 1
    assert "aws_flowlog_source.update" not in acts  # the toggle is its own action
    r = await admin.patch(f"/api/cloud/traffic/sources/{sid}", json={"raw_store": "maybe"})
    assert r.status_code == 422


async def test_records_status_viewer_and_no_location_fields(
    rt: Runtime, admin: httpx.AsyncClient, viewer: httpx.AsyncClient, fl_env: Any
) -> None:
    await feats(admin, cloud_traffic=True)
    await insert_source(rt, raw_store=True)
    r = await viewer.get("/api/flows/search/records/status?source=cloud")
    assert r.status_code == 200, r.text
    st = r.json()
    assert set(st) == {
        "mode",
        "retention_h",
        "compress_after_h",
        "compression",
        "table_bytes",
        "uncompressed_bytes",
        "measured_row_bytes",
        "oldest_record_at",
        "boundary",
        "sources",
    }
    assert st["mode"] == rt.flow_records_mode
    if st["mode"] == "hypertable":
        assert st["compress_after_h"] == 6 and st["compression"] is True
    else:
        assert st["compress_after_h"] is None and st["compression"] is None
    (s,) = st["sources"]
    assert set(s) == {"id", "name", "raw_store", "records_from", "deleted", "usage"}
    assert s["raw_store"] is True and s["records_from"] is None
    from tests.test_flowlogs_search import _walk

    keys, values = _walk(st)
    assert not keys & {"bucket", "bucket_owner", "prefix", "log_group", "connection", "access"}
    assert not values & {BUCKET, "central/"}


async def test_feature_off_no_partition_no_row_retention_runs(
    rt: Runtime, admin: httpx.AsyncClient, fl_env: Any
) -> None:
    await feats(admin, cloud_traffic=False)
    r = await admin.get("/api/flows/search/records/status?source=cloud")
    assert r.status_code == 409 and r.json()["error"]["code"] == "feature_disabled"
    r = await admin.get("/api/cloud/traffic/sources")
    assert r.status_code == 409
    from netmon.services import retention

    mode = rawstore.state_of(rt).mode
    before = await scalar(
        rt,
        "SELECT count(*) FROM pg_inherits i JOIN pg_class p ON p.oid = i.inhparent "
        "WHERE p.relname = 'cloud_traffic_records'",
    )
    now = rt.clock.now()
    if mode == "partitioned":  # an old day partition holding a record
        old = (now - timedelta(days=10)).date()
        await rawstore.ensure_partitions(rt, [old])
    await execute(
        rt,
        "INSERT INTO cloud_traffic_records (start_ts, end_ts, source_id, exporter_id, src_ip, "
        "dst_ip, "
        "action, direction, counted) VALUES (:t, :t, 1, 1, '10.0.0.1', '10.0.0.2', 1, 2, true)",
        t=now - timedelta(days=10),
    )
    out = await retention.run_once(rt)
    assert "flow_records" in out
    if mode == "hypertable":  # the Timescale retention policy (a background job) removes them
        job = await scalar(
            rt,
            "SELECT job_id FROM timescaledb_information.jobs WHERE hypertable_name = "
            "'cloud_traffic_records' AND proc_name = 'policy_retention'",
        )
        await execute(rt, f"CALL run_job({int(job)})")
    assert await scalar(rt, "SELECT count(*) FROM cloud_traffic_records") == 0
    if mode == "partitioned":
        after = await scalar(
            rt,
            "SELECT count(*) FROM pg_inherits i JOIN pg_class p ON p.oid = i.inhparent "
            "WHERE p.relname = 'cloud_traffic_records'",
        )
        assert after == before  # dropped, and nothing created ahead while OFF
        assert out["flow_record_partitions"] >= 1
    assert rawstore.state_of(rt).usage.get("table_bytes") is not None  # refreshed while OFF


async def test_dimension_rows_kept_for_stored_records(
    rt: Runtime, admin: httpx.AsyncClient, fl_env: Any
) -> None:
    """Interfaces / addresses / cloud exporters are retired only after
    max(rollup retention + 1 d, record retention + 24 h); an exporter a record inside the
    record retention references is kept."""
    svc = rt.flowlogs
    now = rt.clock.now()
    old_cfg = dict(svc.cfg)
    try:
        svc.configure({"flow_rollup_retention_days": 7, "cloud_traffic_raw_retention_hours": 720})
        assert svc.dimension_keep() == timedelta(hours=744)
        ck = "aws:123456789010:eu-west-1:vpc-0a1b2c3d4e5f67890"
        seen = now - timedelta(days=20)  # older than 8 days, newer than 31
        await execute(
            rt,
            "INSERT INTO cloud_traffic_interfaces (cloud_key, eni_id, if_index, first_seen, "
            "last_seen) "
            "VALUES (:ck, 'eni-0aaaaaaaaaaaaaaaa', 1, :t, :t)",
            ck=ck,
            t=seen,
        )
        await execute(
            rt,
            "INSERT INTO flow_exporters (address, provider, kind, ext_key, cloud_key, action, "
            "state, "
            "protocols, sampling_seen, first_seen, last_seen) VALUES (NULL, 'aws', "
            "'cloud_network', :e, :ck, "
            "'accept', 'accepted', ARRAY['vpc_flow_log'], 1, :t, :t)",
            e=f"{ck}:accept",
            ck=ck,
            t=now - timedelta(days=40),
        )
        eid = await scalar(rt, "SELECT id FROM flow_exporters WHERE ext_key = :e", e=f"{ck}:accept")
        # the exporter (unseen 40 days, no source) is kept while a stored record references it
        if rawstore.state_of(rt).mode == "partitioned":
            # the record is an hour old: between 00:00 and 01:00 UTC that is yesterday's partition
            await rawstore.ensure_partitions(rt, [(now - timedelta(hours=1)).date(), now.date()])
        await execute(
            rt,
            "INSERT INTO cloud_traffic_records (start_ts, end_ts, source_id, exporter_id, src_ip, "
            "dst_ip, action, direction, counted) VALUES (:t, :t, 1, :e, '10.0.0.1', '10.0.0.2', "
            "1, 2, true)",
            t=now - timedelta(hours=1),
            e=eid,
        )
        await svc.maintenance()
        assert await scalar(rt, "SELECT count(*) FROM cloud_traffic_interfaces") == 1
        assert await scalar(rt, "SELECT count(*) FROM flow_exporters WHERE id = :e", e=eid) == 1
        assert await svc.retire_exporters(now) == 0
        await execute(rt, "TRUNCATE cloud_traffic_records")
        assert await svc.retire_exporters(now) == 1
        # the default settings: rollup 30 + 1 days dominate 72 h + 24 h
        svc.configure({"flow_rollup_retention_days": 30, "cloud_traffic_raw_retention_hours": 72})
        assert svc.dimension_keep() == timedelta(days=31)
    finally:
        svc.cfg = old_cfg
