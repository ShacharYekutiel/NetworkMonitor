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
    BUCKET,
    FL,
    REGION,
    A,
    B,
    build,
    execute,
    feats,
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
    reg = await rows(rt, "SELECT key, state, records FROM cloud_traffic_objects ORDER BY key")
    assert [(r.state, r.records) for r in reg] == [("done", 2), ("done", 2)]
    kinds = await rows(rt, "SELECT kind, action, cloud_key FROM flow_exporters ORDER BY ext_key")
    assert {k.kind for k in kinds} == {"cloud_unresolved"}  # v2: no vpc-id, no DescribeFlowLogs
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
    assert await scalar(rt, "SELECT count(*) FROM cloud_traffic_objects") == 0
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
            rt, "SELECT state || '/' || reason FROM cloud_traffic_objects WHERE key = :k", k=old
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
            "SELECT state, reason, attempts, retry_at FROM cloud_traffic_objects WHERE key = :k",
            k=k3,
        )
    )[0]
    assert (r.state, r.reason, r.attempts) == ("failed", "aws_error", 1) and r.retry_at is not None
    before = (await totals(rt))["flow_app_1m"]
    await execute(
        rt,
        "UPDATE cloud_traffic_objects SET retry_at = now() - interval '1 minute' WHERE key = :k",
        k=k3,
    )
    out = await poll(rt, sid)
    assert (
        await scalar(rt, "SELECT state FROM cloud_traffic_objects WHERE key = :k", k=k3) == "done"
    )
    assert (await totals(rt))["flow_app_1m"] == before + 760


async def test_unsupported_bomb_foreign_and_budgets(
    rt: Runtime, admin: httpx.AsyncClient, fl_env: Any
) -> None:
    mock = fl_env["mock"]
    await admin.put(
        "/api/settings",
        json={"cloud_traffic_max_decompressed_mb": 64, "cloud_traffic_batch_objects": 1},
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
    reasons = {r.reason for r in await rows(rt, "SELECT reason FROM cloud_traffic_objects")}
    assert reasons >= {"unsupported_format", "too_large", None}
    src = await source(rt, sid)
    assert "limit:cloud_traffic_max_decompressed_mb" in src["health_reasons"]
    ev = await rows(rt, "SELECT message FROM events WHERE kind = 'system'")
    assert any("cloud_traffic_max_decompressed_mb" in e.message for e in ev)


async def test_list_page_budget_defers(rt: Runtime, admin: httpx.AsyncClient, fl_env: Any) -> None:
    mock = fl_env["mock"]
    await admin.put("/api/settings", json={"cloud_traffic_max_list_pages": 3})
    mock.state.s3["page_size"] = 1
    for i in range(4):
        k, b = _obj(rt, 30 - i)
        put(mock, k, b)
    sid = await insert_source(rt)
    out = await poll(rt, sid)
    assert out["counters"]["deferred_pages"] >= 1
    src = await source(rt, sid)
    assert src["stats"]["counters"]["deferred_pages"] >= 1
    assert "limit:cloud_traffic_max_list_pages" in src["health_reasons"]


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
        ("cloud_network", ck, "accept"),
        ("cloud_network", ck, "reject"),
    }
    ifs = await rows(
        rt, "SELECT eni_id, if_index, subnet_id FROM cloud_traffic_interfaces ORDER BY if_index"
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
            rt, "SELECT state, reason, attempts FROM cloud_traffic_objects WHERE key = :k", k=k
        )
    )[0]
    assert (r.state, r.reason, r.attempts) == ("failed", "gzip_error", 1)
    assert sum((await totals(rt)).values()) == 0
    src = await source(rt, sid)
    assert src["health"] == "warning" and "failed_objects:gzip_error" in src["health_reasons"]
    await execute(
        rt,
        "UPDATE cloud_traffic_objects SET retry_at = now() - interval '1 minute' WHERE key = :k",
        k=k,
    )
    out = await poll(rt, sid)
    assert await scalar(rt, "SELECT state FROM cloud_traffic_objects WHERE key = :k", k=k) == "done"
    assert (await totals(rt))["flow_app_1m"] == 4060
    assert not any(
        r.startswith("failed_objects:") for r in (await source(rt, sid))["health_reasons"]
    )


async def test_twin_skip_only_once_addresses_are_known(
    rt: Runtime, admin: httpx.AsyncClient, fl_env: Any
) -> None:
    """§ 15.2.9 "Counting each flow once" and its approximation: a flow between two logged ENIs
    of one VPC is logged twice (egress at A, ingress at B). While A's address is unknown (no
    lookup, fewer than 10 records of A in a batch) the ingress at B cannot be recognised as a
    twin: both records are counted. Once A's address is learned (≥ 90 % of ≥ 10 records of A
    in one batch: learning runs before normalising, so the same batch already uses it) the
    ingress twin is skipped and counted `twin_skipped`; the learned address is stored and
    skips the twins of later batches too. A REJECT at B is never a twin; B's own address is
    still unknown, so an ingress at A from B is counted (the approximation)."""
    mock = fl_env["mock"]
    vpc, sub = "vpc-0a1b2c3d4e5f67890", "subnet-0123456789abcdef0"
    ck = f"aws:{ACCT}:{REGION}:{vpc}"
    a_ip, b_ip = "10.0.1.10", "10.0.2.20"

    def obj(minutes_ago: int, lines_of: Any) -> None:
        t = rt.clock.now() - timedelta(minutes=minutes_ago)
        ts = int(t.timestamp()) - 120
        put(
            mock,
            build.key("central/", ACCT, REGION, FL, t),
            build.obj(lines_of(ts), build.CUSTOM_V5),
        )

    def pair(ts: int, n: int, port: int) -> list[str]:
        return [
            build.v5(vpc, sub, A, a_ip, b_ip, port, 443, n, ts, ts + 60, "egress"),
            build.v5(vpc, sub, B, a_ip, b_ip, port, 443, n, ts, ts + 60, "ingress"),
        ]

    sid = await insert_source(rt)
    # poll 1: one flow A → B, nothing known about A: both records counted
    obj(40, lambda ts: pair(ts, 1500, 51000))
    out = await poll(rt, sid)
    assert out["ok"], out
    assert out["committed"].get("twin_skipped", 0) == 0
    assert (await totals(rt))["flow_app_1m"] == 2 * 1500
    assert await scalar(rt, "SELECT count(*) FROM cloud_addresses WHERE origin <> 'inventory'") == 0

    # poll 2: ten records of A from a_ip (A's address is learned in this batch) and a new flow
    # A → B in the same batch: its ingress twin is already skipped
    def learn(ts: int) -> list[str]:
        out = [
            build.v5(vpc, sub, A, a_ip, f"192.0.2.{i}", 52000 + i, 443, 10, ts, ts, "egress")
            for i in range(10)
        ]
        return out + pair(ts, 700, 51001)

    obj(30, learn)
    out = await poll(rt, sid)
    assert out["ok"], out
    assert out["committed"]["twin_skipped"] == 1
    assert (await totals(rt))["flow_app_1m"] == 2 * 1500 + 100 + 700
    learned = await rows(
        rt,
        "SELECT host(ip) AS ip, interface_id AS eni_id, origin FROM cloud_addresses WHERE "
        "traffic_key = :ck",
        ck=ck,
    )
    assert [(r.ip, r.eni_id, r.origin) for r in learned] == [(a_ip, A, "learned")]

    # poll 3: no learning records in this batch — the stored address skips the twin; a REJECT
    # ingress at B from A is counted; an ingress at A from B (B's address unknown) is counted
    def later(ts: int) -> list[str]:
        return pair(ts, 400, 51002) + [
            build.v5(vpc, sub, B, a_ip, b_ip, 51003, 22, 90, ts, ts + 60, "ingress", "REJECT"),
            build.v5(vpc, sub, B, b_ip, a_ip, 443, 51004, 30, ts, ts + 60, "egress"),
            build.v5(vpc, sub, A, b_ip, a_ip, 443, 51004, 30, ts, ts + 60, "ingress"),
        ]

    obj(20, later)
    out = await poll(rt, sid)
    assert out["ok"], out
    assert out["committed"]["twin_skipped"] == 1
    assert (await totals(rt))["flow_app_1m"] == 2 * 1500 + 100 + 700 + 400 + 90 + 2 * 30
    src = await source(rt, sid)
    assert src["stats"]["counters"]["twin_skipped"] == 2
    # per-ENI sent bytes of A: its egress records, plus the REJECT ingress at B whose source is
    # A's (now known) address (ingress at X: in_if = the ENI owning srcaddr); the twins skipped
    # at B add nothing to A
    a_if = await scalar(
        rt,
        "SELECT if_index FROM cloud_traffic_interfaces WHERE cloud_key = :ck AND eni_id = :e",
        ck=ck,
        e=A,
    )
    sent_a = await scalar(
        rt,
        "SELECT coalesce(sum(bytes), 0) FROM flow_if_1m WHERE if_index = :i AND direction = 'in' "
        "AND exporter_id IN (SELECT id FROM flow_exporters WHERE cloud_key = :ck)",
        i=a_if,
        ck=ck,
    )
    assert int(sent_a) == 1500 + 100 + 700 + 400 + 90


async def test_sse_kms_denied_object_is_failed_then_retried(
    rt: Runtime, admin: httpx.AsyncClient, fl_env: Any
) -> None:
    """An SSE-KMS object whose key policy does not allow the reader (GetObject → AccessDenied
    "… kms:Decrypt"): registered `failed` / `aws_error` with a retry, counted `failed_objects`
    (a degrading counter: the Flows banner names it); the other objects of the poll are read.
    Once the key policy allows the reader, the retry reads it — once."""
    mock = fl_env["mock"]
    k1, b1 = _obj(rt, 30)
    k2, b2 = _obj(rt, 20, 2000)
    put(mock, k1, b1, kms_denied=True)
    put(mock, k2, b2)
    sid = await insert_source(rt, kms_key_arn=f"arn:aws:kms:{REGION}:{ACCT}:key/qa-test-key")
    out = await poll(rt, sid)
    assert out["ok"], out
    assert out["committed"]["failed_objects"] == 1 and out["committed"]["objects"] == 1
    r = (
        await rows(
            rt,
            "SELECT state, reason, attempts, retry_at FROM cloud_traffic_objects WHERE key = :k",
            k=k1,
        )
    )[0]
    assert (r.state, r.reason, r.attempts) == ("failed", "aws_error", 1) and r.retry_at
    assert (await totals(rt))["flow_app_1m"] == 2000 + 60
    await feats(admin, cloud_traffic=True)
    st = (await admin.get("/api/flows/cloud/status")).json()
    assert any(
        d["code"] == "failed_objects" and d["source_id"] == sid and d["count"] == 1
        for d in st["degraded"]
    ), st["degraded"]
    # the key policy now allows the reader; the retry is due
    mock.state.s3["buckets"][BUCKET]["objects"][k1]["kms_denied"] = False
    await execute(
        rt,
        "UPDATE cloud_traffic_objects SET retry_at = now() - interval '1 minute' WHERE key = :k",
        k=k1,
    )
    out = await poll(rt, sid)
    assert out["ok"] and out["committed"]["objects"] == 1
    assert (
        await scalar(rt, "SELECT state FROM cloud_traffic_objects WHERE key = :k", k=k1) == "done"
    )
    assert (await totals(rt))["flow_app_1m"] == 1000 + 2000 + 2 * 60
    await poll(rt, sid)
    assert (await totals(rt))["flow_app_1m"] == 1000 + 2000 + 2 * 60
    assert forbidden(mock) == []


async def test_wrong_region_bucket_is_a_poll_error(
    rt: Runtime, admin: httpx.AsyncClient, fl_env: Any
) -> None:
    """A bucket in another region (301 PermanentRedirect, x-amz-bucket-region): the poll fails
    with `aws_s3_wrong_region` (health `error`); the redirect is never followed."""
    mock = fl_env["mock"]
    mock.state.s3["buckets"][BUCKET]["region"] = "eu-central-1"
    k, b = _obj(rt, 30)
    put(mock, k, b)
    sid = await insert_source(rt)
    n = len(mock.state.log)
    out = await poll(rt, sid)
    assert out["error_code"] == "aws_s3_wrong_region"
    src = await source(rt, sid)
    assert src["health"] == "error" and src["stats"]["last_error"]["code"] == "aws_s3_wrong_region"
    s3 = [e for e in mock.state.log[n:] if str(e.get("op", "")).startswith("s3_")]
    assert s3 and {e.get("region") for e in s3} == {REGION}
    assert gets(mock) == [] and sum((await totals(rt)).values()) == 0


async def test_all_objects_kms_denied_health_names_the_code(
    rt: Runtime, admin: httpx.AsyncClient, fl_env: Any
) -> None:
    """Visible degradation (§ 15.2.11): when every object is refused by the bucket's KMS key the
    poll itself succeeds, so the source must still say why nothing arrives — health `warning`
    with the reason `failed_objects:aws_kms_denied` (event on the transition), kept by polls
    that read nothing (retry not due yet), cleared when the retry reads the objects."""
    mock = fl_env["mock"]
    keys = []
    for m in (30, 20):
        k, b = _obj(rt, m)
        put(mock, k, b, kms_denied=True)
        keys.append(k)
    sid = await insert_source(rt)
    out = await poll(rt, sid)
    assert out["ok"] and out["committed"]["failed_objects"] == 2
    assert out["health"] == "warning"
    assert out["reasons"] == ["failed_objects:aws_kms_denied"], out["reasons"]
    src = await source(rt, sid)
    assert src["health"] == "warning"
    assert src["health_reasons"] == ["failed_objects:aws_kms_denied"]
    ev = await rows(rt, "SELECT message FROM events WHERE kind = 'system'")
    assert any("failed_objects:aws_kms_denied" in e.message for e in ev), [e.message for e in ev]
    # a poll before the retry is due reads nothing and keeps the reason
    out = await poll(rt, sid)
    assert out["committed"].get("failed_objects", 0) == 0
    assert out["reasons"] == ["failed_objects:aws_kms_denied"]
    # the key policy allows the reader; the retries are due → read, reason cleared, ok
    for k in keys:
        mock.state.s3["buckets"][BUCKET]["objects"][k]["kms_denied"] = False
    await execute(
        rt,
        "UPDATE cloud_traffic_objects SET retry_at = now() - interval '1 minute' "
        "WHERE source_id = :s",
        s=sid,
    )
    out = await poll(rt, sid)
    assert out["ok"] and out["committed"]["objects"] == 2
    assert out["health"] == "ok" and out["reasons"] == [], out["reasons"]
    src = await source(rt, sid)
    assert src["health"] == "ok" and src["health_reasons"] == []
    assert (await totals(rt))["flow_app_1m"] == 2 * (1000 + 60)
    ev = await rows(rt, "SELECT message FROM events WHERE kind = 'system'")
    assert any("is ok again" in e.message for e in ev)


async def test_deleted_or_disabled_source_leaves_the_connection_chains(
    rt: Runtime, admin: httpx.AsyncClient, fl_env: Any
) -> None:
    """A polled source's credential chain ("flowlog:<id>") is listed on its connection; deleting
    the source (or disabling it, or the feature OFF) removes it from rt.aws and from `chains`
    (release-1.10 CI: a stale chain of a deleted source showed first in a later test's list)."""
    mock = fl_env["mock"]
    await feats(admin, cloud_traffic=True)
    k1, b1 = _obj(rt, 30)
    put(mock, k1, b1)
    sid = await insert_source(rt)
    assert (await poll(rt, sid))["ok"]
    src = await source(rt, sid)
    cid = src["connection_id"] or (await admin.get("/api/cloud/connections")).json()[0]["id"]

    async def consumers() -> list[str]:
        r = await admin.get(f"/api/cloud/connections/{cid}")
        assert r.status_code == 200, r.text
        return [c["consumer"] for c in r.json()["chains"]]

    assert f"flowlog:{sid}" in await consumers()
    # disabled through the API: the chain goes
    r = await admin.patch(f"/api/cloud/traffic/sources/{sid}", json={"enabled": False})
    assert r.status_code == 200, r.text
    assert f"flowlog:{sid}" not in await consumers()
    # enabled again and polled: back; deleted: gone
    await execute(rt, "UPDATE cloud_traffic_sources SET enabled = true WHERE id = :id", id=sid)
    assert (await poll(rt, sid))["ok"]
    assert f"flowlog:{sid}" in await consumers()
    r = await admin.delete(f"/api/cloud/traffic/sources/{sid}")
    assert r.status_code == 204, r.text
    assert f"flowlog:{sid}" not in await consumers()
    # the feature OFF drops every flow-log consumer
    sid2 = await insert_source(rt, name="qa-second")
    assert (await poll(rt, sid2))["ok"]
    assert f"flowlog:{sid2}" in await consumers()
    await feats(admin, cloud_traffic=False)
    assert not [c for c in await consumers() if c.startswith("flowlog:")]


async def test_hourly_detected_right_after_midnight_utc(
    rt: Runtime, admin: httpx.AsyncClient, fl_env: Any
) -> None:
    """Right after midnight UTC today's day partition is still empty and the newest objects sit
    in yesterday's: the hourly layout is still detected (CI 12bde4be failed at 00:12 UTC)."""
    from datetime import UTC, datetime

    real = datetime.now(UTC)
    midnight = (real + timedelta(days=1)).replace(hour=0, minute=5, second=0, microsecond=0)
    offset = int((midnight - real).total_seconds())
    mock = fl_env["mock"]
    rt.clock.set_offset(offset)
    mock.state.config["clock_offset_s"] = offset  # the AWS stub's clock moves with ours (SigV4)
    try:
        t = rt.clock.now() - timedelta(minutes=20)  # 23:45 of the previous UTC day
        assert t.date() != rt.clock.now().date()
        ts = int(t.timestamp())
        vpc, sub = "vpc-0a1b2c3d4e5f67890", "subnet-0123456789abcdef0"
        lines = [
            build.v5(vpc, sub, A, "10.0.1.10", "10.0.2.20", 51000, 443, 1500, ts, ts + 60, "egress")
        ]
        put(
            mock,
            build.key("central/", ACCT, REGION, FL, t, hive=True, hourly=True),
            build.obj(lines, build.CUSTOM_V5),
        )
        sid = await insert_source(rt)
        out = await poll(rt, sid)
        assert out["ok"], out
        src = await source(rt, sid)
        assert src["detected"]["layout"] == "hive"
        assert src["detected"]["hourly"] is True
    finally:
        rt.clock.set_offset(0)
        mock.state.config["clock_offset_s"] = 0
