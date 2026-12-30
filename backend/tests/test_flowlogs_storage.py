"""[1.10.0] part 2: phase-3 storage changes — `write_flushes` in the caller's transaction (a
rollback leaves nothing), sorted rows, and the dirty-hour refresh of the hourly objects
(continuous aggregates or fallback tables, whichever mode the suite runs in)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

from netmon.flows import storage
from netmon.flows.aggregate import Flush
from netmon.runtime import Runtime
from tests.conftest import requires_db
from tests.flowlogs_helpers import ACCT, FL, REGION, build, insert_source, poll, put, scalar, source

pytestmark = requires_db


async def _exporter(rt: Runtime) -> int:
    async with rt.sessionmaker() as s:
        from sqlalchemy import text

        eid = (
            await s.execute(
                text(
                    "INSERT INTO flow_exporters (provider, kind, ext_key, cloud_key, action, "
                    "state, "
                    "protocols, first_seen, last_seen) VALUES ('aws', 'cloud_unresolved', "
                    "'awsfl:0:accept', "
                    "'awsfl:0', 'accept', 'accepted', ARRAY['vpc_flow_log'], now(), now()) "
                    "RETURNING id"
                )
            )
        ).scalar_one()
        await s.commit()
    return int(eid)


def _flush(minute: int) -> Flush:
    return Flush(
        "x",
        minute,
        if_rows=[(2, "out", 5, 1, 1), (1, "in", 7, 1, 1)],
        app_rows=[(6, 443, 12, 2, 2)],
        records=2,
        bytes=12,
        packets=2,
    )


async def test_write_flushes_in_caller_transaction(rt: Runtime, admin: httpx.AsyncClient) -> None:
    eid = await _exporter(rt)
    m = int(datetime.now(UTC).timestamp()) // 60 * 60
    async with rt.sessionmaker() as s:
        n = await storage.write_flushes(s, [(eid, _flush(m))])
        assert n == 3
        await s.rollback()
    assert await scalar(rt, "SELECT count(*) FROM flow_if_1m WHERE exporter_id = :e", e=eid) == 0
    async with rt.sessionmaker() as s:
        await storage.write_flushes(s, [(eid, _flush(m)), (eid, _flush(m))])
        await s.commit()
    assert (
        await scalar(rt, "SELECT sum(bytes) FROM flow_app_1m WHERE exporter_id = :e", e=eid) == 24
    )
    rows = storage.flush_rows([(eid, _flush(m))])["flow_if_1m"]
    assert [r[2] for r in rows] == [1, 2]  # sorted by key


async def test_dirty_hours_refresh(rt: Runtime, admin: httpx.AsyncClient, fl_env: Any) -> None:
    mock = fl_env["mock"]
    t = rt.clock.now() - timedelta(hours=10)
    ts = int(t.timestamp())
    lines = [
        build.v2("eni-0aaaaaaaaaaaaaaaa", "10.0.1.10", "10.0.2.20", 1, 443, 6, 1, 4321, ts, ts)
    ]
    put(mock, build.key("central/", ACCT, REGION, FL, t), build.obj(lines))
    sid = await insert_source(rt, lookback_h=12)
    assert (await poll(rt, sid))["ok"]
    hour = datetime.fromtimestamp(ts - ts % 3600, UTC)
    assert hour in (await source(rt, sid))["dirty_hours"]
    mode = rt.flows_rollup
    before = await scalar(
        rt, "SELECT coalesce(sum(bytes), 0) FROM flow_app_1h WHERE time = :h", h=hour
    )
    if mode == "table":
        assert before == 0  # the fallback 3-hour rollup never reaches 10 h back
    n = await rt.flowlogs.refresh_dirty(rt.clock.now())
    assert n == 1
    after = await scalar(
        rt, "SELECT coalesce(sum(bytes), 0) FROM flow_app_1h WHERE time = :h", h=hour
    )
    assert after == 4321
    assert (await source(rt, sid))["dirty_hours"] == []
    await _clear_hourly(rt, hour)


async def _clear_hourly(rt: Runtime, hour: datetime) -> None:
    """The hourly objects are not truncated between tests and exporter ids restart: remove the
    hour this test materialised (fallback tables: delete; continuous aggregates: refresh the
    hour after its minute rows are gone)."""
    import asyncpg

    from tests.conftest import _plain

    conn = await asyncpg.connect(_plain(rt.settings.database_url))
    try:
        for t in ("flow_if_1m", "flow_app_1m", "flow_host_1m", "flow_conv_1m"):
            await conn.execute(
                f"DELETE FROM {t} WHERE time >= $1 AND time < $2",
                hour,  # noqa: S608
                hour + timedelta(hours=1),
            )
        for name in ("flow_if_1h", "flow_app_1h", "flow_host_1h"):
            if rt.flows_rollup == "table":
                await conn.execute(f"DELETE FROM {name} WHERE time = $1", hour)  # noqa: S608
            else:
                await conn.execute(
                    f"CALL refresh_continuous_aggregate('{name}', "
                    "$1::timestamptz, $2::timestamptz)",
                    hour,
                    hour + timedelta(hours=1),
                )
    finally:
        await conn.close()
