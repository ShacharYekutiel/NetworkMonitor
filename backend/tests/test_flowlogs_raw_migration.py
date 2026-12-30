"""[1.10.0 search] Migration `0048_aws_flow_records` (found by `PLACEHOLDER = "AWS-RAW"`, never by
number): an UPGRADE WITH EXISTING FLOW-LOG DATA (a source, its register, cloud exporters,
interfaces and 1-minute aggregates) in both database modes — every existing row unchanged,
`raw_store = false`, an empty plain `aws_flow_records`; a server started on the upgraded database
converts the store and answers the flow-log views with the same numbers; idempotent re-run;
downgrade refused while a source stores records or the store holds a row, forced with
NETMON_FORCE_DOWNGRADE=1 (the other flow-log data intact); up / down / up; the lineage marker."""

from __future__ import annotations

import json
import secrets
from datetime import timedelta
from typing import Any

import asyncpg
import httpx
import pytest

from netmon.runtime import Runtime
from tests.conftest import (
    ADMIN,
    TEST_DATABASE_URL,
    _plain,
    db_url_for,
    ingest_ports,
    make_settings,
    migration_head,
    requires_db,
    revision_of,
)

pytestmark = requires_db
CK = "aws:123456789010:eu-west-1:vpc-0a1b2c3d4e5f67890"
SK = "raw-migration-secret-key-000000000000000"


def _alembic(action: str, rev: str) -> Any:
    from alembic import command

    from netmon.db.migrate import _alembic_config

    def run(sync_conn: Any) -> None:
        cfg = _alembic_config()
        cfg.attributes["connection"] = sync_conn
        getattr(command, action)(cfg, rev)

    return run


def _lineage(head: str) -> set[str]:
    from alembic.script import ScriptDirectory

    from netmon.db.migrate import _alembic_config

    return {
        r.revision
        for r in ScriptDirectory.from_config(_alembic_config()).walk_revisions("base", head)
    }


async def _seed(c: asyncpg.Connection) -> None:
    sid = await c.fetchval(
        "INSERT INTO aws_flowlog_sources (name, destination, region, bucket, bucket_owner, "
        "stats) VALUES ('central-logs', 's3', 'eu-west-1', 'example-flow-logs', '111122223333', "
        "$1::jsonb) RETURNING id",
        json.dumps({"cloud_keys": [CK], "counters": {"records": 3}}),
    )
    await c.execute(
        "INSERT INTO aws_flowlog_objects (source_id, key, etag, size, key_time, state, records, "
        "attempts, processed_at) VALUES ($1, 'central/AWSLogs/x.log.gz', 'e1', 10, now(), "
        "'done', 3, 1, now())",
        sid,
    )
    ids = {}
    for act in ("accept", "reject"):
        ids[act] = await c.fetchval(
            "INSERT INTO flow_exporters (address, kind, ext_key, cloud_key, action, account_id, "
            "region, vpc_id, state, protocols, sampling_seen, first_seen, last_seen, "
            "records_total) VALUES (NULL, 'aws_vpc', $1, $2, $3, '123456789010', 'eu-west-1', "
            "'vpc-0a1b2c3d4e5f67890', 'accepted', ARRAY['vpc_flow_log'], 1, now(), now(), 3) "
            "RETURNING id",
            f"{CK}:{act}",
            CK,
            act,
        )
    await c.execute(
        "INSERT INTO aws_flow_interfaces (cloud_key, eni_id, if_index, vpc_id, account_id, "
        "region, first_seen, last_seen) VALUES ($1, 'eni-0aaaaaaaaaaaaaaaa', 1, "
        "'vpc-0a1b2c3d4e5f67890', '123456789010', 'eu-west-1', now(), now())",
        CK,
    )
    t = await c.fetchval("SELECT date_trunc('minute', now()) - interval '10 minutes'")
    await c.execute(
        "INSERT INTO flow_app_1m VALUES ($1, $2, 6, 443, 1000, 10, 1)", t, ids["accept"]
    )
    await c.execute("INSERT INTO flow_app_1m VALUES ($1, $2, 6, 22, 60, 1, 1)", t, ids["reject"])
    await c.execute(
        "INSERT INTO flow_if_1m VALUES ($1, $2, 1, 'out', 1000, 10, 1)", t, ids["accept"]
    )
    await c.execute(
        "INSERT INTO flow_host_1m VALUES ($1, $2, '10.0.1.10', 'src', false, 1000, 10, 1)",
        t,
        ids["accept"],
    )


SNAP_TABLES = (
    "aws_flowlog_objects",
    "flow_exporters",
    "aws_flow_interfaces",
    "flow_app_1m",
    "flow_if_1m",
    "flow_host_1m",
)


async def _snapshot(c: asyncpg.Connection) -> dict[str, Any]:
    out = {}
    for t in SNAP_TABLES:
        out[t] = sorted(
            r[0]
            for r in await c.fetch(f"SELECT row_to_json(x)::text FROM {t} x")  # noqa: S608
        )
    out["sources"] = sorted(
        r[0]
        for r in await c.fetch(
            "SELECT (to_jsonb(x) - 'raw_store' - 'updated_at')::text FROM aws_flowlog_sources x"
        )
    )
    return out


async def _upgrade(engine: Any, rev: str) -> None:
    async with engine.connect() as ac:
        await ac.run_sync(_alembic("upgrade", rev))
        await ac.commit()


async def _downgrade(engine: Any, rev: str) -> None:
    async with engine.connect() as ac:
        await ac.run_sync(_alembic("downgrade", rev))
        await ac.commit()


async def _serve(url: str, tmp: Any) -> dict[str, Any]:
    """A server started on the upgraded database: what an admin and the views see."""
    from netmon.app import create_app

    settings = make_settings(url, tmp, **ingest_ports())
    srv = Runtime(settings)
    await srv.start(run_poller=False, maintenance=False)
    try:
        app = create_app(settings, runtime=srv, manage_runtime=False)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as c:
            r = await c.post("/api/setup", json=ADMIN)
            assert r.status_code == 201, r.text
            r = await c.put("/api/settings", json={"feature_cloud_traffic_enabled": True})
            assert r.status_code == 200, r.text
            until = srv.clock.now().replace(second=0, microsecond=0) + timedelta(minutes=1)
            rng = {"since": (until - timedelta(hours=1)).isoformat(), "until": until.isoformat()}
            apps = await c.get(
                "/api/flows/top/applications", params={"scope": "cloud", "action": "all", **rng}
            )
            assert apps.status_code == 200, apps.text
            srcs_ = await c.get("/api/cloud/traffic/sources")
            assert srcs_.status_code == 200, srcs_.text
            st = await c.get("/api/flows/search/records/status", params={"source": "cloud"})
            assert st.status_code == 200, st.text
            return {
                "mode": srv.flow_records_mode,
                "apps": apps.json(),
                "sources": srcs_.json()["items"],
                "status": st.json(),
            }
    finally:
        await srv.stop()


@pytest.mark.parametrize("mode", ["timescale", "fallback"])
async def test_upgrade_with_flow_log_data_and_downgrade(
    mode: str, rt: Runtime, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    from netmon.db import timescale
    from netmon.db.engine import make_engine
    from netmon.db.migrate import _alembic_config, lineage_mismatch

    assert TEST_DATABASE_URL
    if mode == "timescale" and rt.settings.netmon_disable_timescale:
        pytest.skip("suite runs in forced fallback mode")
    rev, before = revision_of("AWS-RAW")
    assert rev in _lineage(migration_head())
    assert before in _lineage(migration_head())  # its parent is in this tree's chain
    name = f"netmon_test_rawm_{secrets.token_hex(3)}"
    adm = await asyncpg.connect(_plain(TEST_DATABASE_URL))
    await adm.execute(f'CREATE DATABASE "{name}"')
    url = db_url_for(name)
    engine = make_engine(url.replace("postgresql://", "postgresql+asyncpg://"))
    monkeypatch.delenv("NETMON_FORCE_DOWNGRADE", raising=False)
    if mode == "fallback":
        monkeypatch.setenv("NETMON_DISABLE_TIMESCALE", "1")
    try:
        await _upgrade(engine, before)
        enabled = await timescale.bootstrap(engine, 90, disabled=(mode == "fallback"))
        if mode == "timescale" and not enabled:
            pytest.skip("TimescaleDB not available")
        c = await asyncpg.connect(url)
        try:
            await _seed(c)
            snap = await _snapshot(c)
        finally:
            await c.close()
        await _upgrade(engine, rev)
        c = await asyncpg.connect(url)
        try:
            assert await _snapshot(c) == snap
            assert await c.fetchval("SELECT bool_and(NOT raw_store) FROM aws_flowlog_sources")
            assert (
                await c.fetchval(
                    "SELECT relkind::text FROM pg_class WHERE relname = 'aws_flow_records'"
                )
                == "r"
            )
            assert await c.fetchval("SELECT count(*) FROM aws_flow_records") == 0
            # idempotent: the upgrade statements run again without error
            await c.execute("UPDATE alembic_version SET version_num = $1", before)
        finally:
            await c.close()
        await _upgrade(engine, rev)
        async with engine.connect() as ac:
            assert await ac.run_sync(lambda sc: lineage_mismatch(sc, _alembic_config())) is None
        await _upgrade(engine, "head")
        # a server on the upgraded database: the store converted, the views unchanged
        seen = await _serve(url, tmp_path)
        assert seen["mode"] == ("hypertable" if mode == "timescale" else "partitioned")
        assert seen["status"]["mode"] == seen["mode"]
        assert sorted((i["port"], i["bytes"]) for i in seen["apps"]["items"]) == [
            (22, 60),
            (443, 1000),
        ]
        (src,) = seen["sources"]
        assert src["raw_store"] is False and src["raw"]["stored_total"] == 0
        assert src["stats"]["counters"]["records"] == 3
        # [1.11 stage I] back to this migration itself (0055 renames the tables in place; its
        # downgrade restores the 1.10 names, byte for byte)
        await _downgrade(engine, rev)
        c = await asyncpg.connect(url)
        try:
            after = await _snapshot(c)
            for t in ("aws_flowlog_objects", "aws_flow_interfaces", "flow_app_1m", "flow_if_1m"):
                assert after[t] == snap[t], t
            assert sorted(
                (r["port"], r["bytes"])
                for r in await c.fetch("SELECT port, bytes FROM flow_app_1m")
            ) == [(22, 60), (443, 1000)]
            # downgrade refused: a source stores records
            await c.execute("UPDATE aws_flowlog_sources SET raw_store = true")
        finally:
            await c.close()
        await _downgrade(engine, rev)  # to this migration itself (the head may be later)
        with pytest.raises(RuntimeError, match=f"{rev} downgrade refused: 1 flow-log sources"):
            await _downgrade(engine, before)
        c = await asyncpg.connect(url)
        try:
            await c.execute("UPDATE aws_flowlog_sources SET raw_store = false")
            exp = await c.fetchval("SELECT min(id) FROM flow_exporters")
            if mode == "fallback":  # the ingest path creates the day's partition first
                await c.execute(
                    "CREATE TABLE aws_flow_records_ptest PARTITION OF aws_flow_records "
                    "FOR VALUES FROM (now() - interval '1 day') TO (now() + interval '1 day')"
                )
            await c.execute(
                "INSERT INTO aws_flow_records (start_ts, end_ts, source_id, exporter_id, src_ip, "
                "dst_ip, action, direction, counted) VALUES (now(), now(), 1, $1, '10.0.0.1', "
                "'10.0.0.2', 1, 2, true)",
                exp,
            )
        finally:
            await c.close()
        with pytest.raises(RuntimeError, match="record store is not empty"):
            await _downgrade(engine, before)
        monkeypatch.setenv("NETMON_FORCE_DOWNGRADE", "1")
        await _downgrade(engine, before)
        c = await asyncpg.connect(url)
        try:
            assert await c.fetchval("SELECT to_regclass('aws_flow_records')") is None
            assert await c.fetchval("SELECT to_regclass('aws_flow_records_id_seq')") is None
            assert not await c.fetchval(
                "SELECT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_name = "
                "'aws_flowlog_sources' AND column_name = 'raw_store')"
            )
            assert (
                await c.fetchval(
                    "SELECT count(*) FROM pg_class WHERE relname LIKE 'aws_flow_records_p%'"
                )
                == 0
            )
            assert sorted(
                (r["port"], r["bytes"])
                for r in await c.fetch("SELECT port, bytes FROM flow_app_1m")
            ) == [(22, 60), (443, 1000)]
            assert await c.fetchval("SELECT count(*) FROM aws_flowlog_objects") == 1
        finally:
            await c.close()
        # up again: a plain empty table; nothing to keep → an unforced downgrade passes
        monkeypatch.delenv("NETMON_FORCE_DOWNGRADE", raising=False)
        await _upgrade(engine, rev)
        await _downgrade(engine, before)
        await _upgrade(engine, rev)
        c = await asyncpg.connect(url)
        try:
            assert await c.fetchval("SELECT version_num FROM alembic_version") == rev
            assert await c.fetchval("SELECT to_regclass('aws_flow_records')") is not None
        finally:
            await c.close()
    finally:
        await engine.dispose()
        await adm.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        await adm.close()
