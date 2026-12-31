"""[1.11 stage I] Migration 0055 (`PLACEHOLDER = "CLOUD-LAYER"`), on TimescaleDB and plain
PostgreSQL: up / down / up with realistic 1.10 AWS data — every renamed table, the two address
tables, `flow_exporters` with cloud minute rows, the flow-record store as a hypertable (with a
compressed chunk) or day partitions, a transit-gateway state sensor, the toggles and the cloud
settings — dumped before the upgrade and after the downgrade and compared byte for byte (rows,
columns, constraints, indexes, partitions, sequences); the data-carrying moves (address rows,
sensor config, setting keys) checked on the way up, with one row per batch; secrets stay the
same ciphertext and still open under their AAD; the downgrade refusal while 1.11-only rows
exist, and the forced downgrade."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

import asyncpg
import pytest

from netmon.services import crypto
from tests import test_links_migration as _lm
from tests.conftest import _plain, requires_db, revision_of
from tests.test_links_migration import MODES, _migrate, _to_before

pytestmark = requires_db

ndb = _lm.db

KEY = "0" * 64  # a test secret key (never a real one)
SCOPE = "aws.conn.0123456789abcdef"
FAKE_SECRET = "test-value-not-a-real-secret"

TABLES_110 = {
    "aws_connections": "id",
    "aws_accounts": "id",
    "aws_resources": "id",
    "aws_resource_changes": "id",
    "aws_ip_index": "ip, eni_id",
    "aws_flowlog_sources": "id",
    "aws_flowlog_objects": "source_id, key",
    "aws_flowlog_cwl_tail": "source_id, event_hash",
    "aws_flow_interfaces": "cloud_key, eni_id",
    "aws_flow_addresses": "cloud_key, ip",
    "aws_flow_records": "id",
    "flow_exporters": "id",
    "flow_if_1m": "exporter_id, if_index, direction, time",
    "sensors": "id",
    "sensor_channels": "id",
    "settings": "key",
}
RENAMED = {
    "aws_connections": "cloud_connections",
    "aws_accounts": "cloud_accounts",
    "aws_resources": "cloud_resources",
    "aws_resource_changes": "cloud_resource_changes",
    "aws_flowlog_sources": "cloud_traffic_sources",
    "aws_flowlog_objects": "cloud_traffic_objects",
    "aws_flowlog_cwl_tail": "cloud_traffic_tail",
    "aws_flow_interfaces": "cloud_traffic_interfaces",
    "aws_flow_records": "cloud_traffic_records",
}
T0 = datetime(2026, 12, 20, 10, 0, tzinfo=UTC)


async def _schema(c: asyncpg.Connection, table: str) -> dict[str, Any]:
    return {
        "columns": [
            tuple(r)
            for r in await c.fetch(
                "SELECT attname, format_type(atttypid, atttypmod), attnotnull, "
                "pg_get_expr(d.adbin, d.adrelid) FROM pg_attribute a "
                "LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum "
                "WHERE a.attrelid = $1::regclass AND a.attnum > 0 AND NOT a.attisdropped "
                "ORDER BY a.attnum",
                table,
            )
        ],
        "constraints": sorted(
            tuple(r)
            for r in await c.fetch(
                "SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint "
                "WHERE conrelid = $1::regclass",
                table,
            )
        ),
        "indexes": sorted(
            tuple(r)
            for r in await c.fetch(
                "SELECT indexname, indexdef FROM pg_indexes WHERE schemaname = 'public' "
                "AND tablename = $1",
                table,
            )
        ),
    }


async def _dump(c: asyncpg.Connection) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for table, order in TABLES_110.items():
        out[f"{table}.rows"] = [
            r[0]
            for r in await c.fetch(f"SELECT t::text FROM {table} t ORDER BY {order}")  # noqa: S608
        ]
        out[f"{table}.schema"] = await _schema(c, table)
    parts = [
        str(r[0])
        for r in await c.fetch(
            "SELECT c.relname FROM pg_inherits i JOIN pg_class c ON c.oid = i.inhrelid "
            "JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'public' "
            "AND i.inhparent = 'aws_flow_records'::regclass ORDER BY 1"
        )
    ]
    out["partitions"] = parts
    for p in parts:
        out[f"{p}.schema"] = await _schema(c, p)
    out["sequences"] = sorted(
        tuple(r)
        for r in await c.fetch(
            "SELECT sequencename, last_value FROM pg_sequences WHERE schemaname = 'public' "
            "AND (sequencename LIKE 'aws%' OR sequencename LIKE 'cloud%' "
            "OR sequencename LIKE 'flow_exporters%')"
        )
    )
    out["relations"] = sorted(
        str(r[0])
        for r in await c.fetch(
            "SELECT relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = 'public' AND (relname LIKE 'aws%' OR relname LIKE 'cloud%' "
            "OR relname LIKE 'flow_records%')"
        )
    )
    return out


def _diff(a: Any, b: Any) -> Any:
    if isinstance(a, dict) and isinstance(b, dict):
        return {k: _diff(a.get(k), b.get(k)) for k in set(a) | set(b) if a.get(k) != b.get(k)}
    if isinstance(a, list) and isinstance(b, list):
        return {
            "after_only": [x for x in a if x not in b],
            "before_only": [x for x in b if x not in a],
        }
    return (a, b)


def _module(placeholder: str) -> Any:
    from alembic.script import ScriptDirectory

    from netmon.db.migrate import _alembic_config

    for rev in ScriptDirectory.from_config(_alembic_config()).walk_revisions():
        if getattr(rev.module, "PLACEHOLDER", None) == placeholder:
            return rev.module
    raise LookupError(placeholder)


async def _store(c: asyncpg.Connection, mode: str) -> None:
    """The 1.10 record store as the run-time bootstrap leaves it (`rawstore._convert`)."""
    if mode == "timescale":
        await c.execute(
            "SELECT create_hypertable('aws_flow_records', 'start_ts', chunk_time_interval => "
            "INTERVAL '60 minutes', create_default_indexes => FALSE)"
        )
        return
    # re-created partitioned as the 1.10 bootstrap does, from 0048's own frozen DDL
    m48 = _module("AWS-RAW")
    await c.execute("DROP TABLE aws_flow_records")
    table = m48.CREATE[1].rstrip().rstrip(")").rstrip() + ") PARTITION BY RANGE (start_ts)"
    await c.execute(table)
    for stmt in m48.CREATE[2:]:
        if "INDEX" in stmt and "aws_flow_records " in stmt + " ":
            await c.execute(stmt)
    for day in (T0.date(), (T0 + timedelta(days=1)).date()):
        lo = datetime(day.year, day.month, day.day, tzinfo=UTC)
        await c.execute(
            f"CREATE TABLE aws_flow_records_p{day:%Y%m%d} PARTITION OF aws_flow_records FOR "
            f"VALUES FROM ('{lo.isoformat()}') TO ('{(lo + timedelta(days=1)).isoformat()}')"
        )


async def _seed(c: asyncpg.Connection, mode: str) -> dict[str, Any]:
    gid = await c.fetchval("INSERT INTO groups (name) VALUES ('Cloud seed') RETURNING id")
    dev = await c.fetchval(
        "INSERT INTO devices (group_id, name, host) VALUES ($1, 'aws-acct', '192.0.2.10') "
        "RETURNING id",
        gid,
    )
    sealed = crypto.encrypt(KEY, FAKE_SECRET, f"{SCOPE}.secret_access_key".encode())
    conn_settings = {
        "access_key_id": "AKIAEXAMPLEEXAMPLE00",
        "secret_access_key_enc": sealed,
        "ra_session_seconds": 3600,
    }
    c1 = await c.fetchval(
        "INSERT INTO aws_connections (name, is_default, auth_mode, region, settings, aad_scope, "
        "endpoint_overrides) VALUES ('Default', true, 'access_key', 'eu-west-1', $1::jsonb, $2, "
        '\'[{"service": "sts", "region": "eu-west-1", "url": "https://sts.example"}]\''
        "::jsonb) RETURNING id",
        json.dumps(conn_settings),
        SCOPE,
    )
    await c.execute(
        "INSERT INTO aws_connections (name, auth_mode, region, aad_scope, proxy_mode, proxy_url) "
        "VALUES ('Second', 'default_chain', 'us-east-1', 'aws.conn.fedcba9876543210', 'custom', "
        "'http://proxy.example:3128')"
    )
    for acct, name in (("111122223333", "Prod"), ("444455556666", "Dev")):
        await c.execute(
            "INSERT INTO aws_accounts (account_id, name, connection_id, access, regions, "
            "device_id, status) VALUES ($1, $2, $3, $5::jsonb, '{eu-west-1,us-east-1}', $4, "
            '\'{"regions": {"eu-west-1": {"errors": {}}}}\')',
            acct,
            name,
            c1,
            dev if acct == "111122223333" else None,
            json.dumps(
                {
                    "mode": "assume_role",
                    "role_arn": f"arn:aws:iam::{acct}:role/r",
                    "external_id": "x",
                }
            ),  # fmt: skip
        )
    res = [
        ("vpc", "vpc-0a1", None, "vpc-0a1", "main", ["10.0.0.0/16"], "available"),
        ("subnet", "subnet-0b1", "vpc-0a1", "vpc-0a1", "app-a", ["10.0.1.0/24"], "available"),
        ("eni", "eni-0c1", "subnet-0b1", "vpc-0a1", None, [], "in-use"),
        ("instance", "i-0d1", "subnet-0b1", "vpc-0a1", "web-1", [], "running"),
        ("nat", "nat-0e1", "subnet-0b1", "vpc-0a1", "nat-a", [], "available"),
        ("tgw", "tgw-0f1", None, None, "core", [], "available"),
        ("tgw_attachment", "tgw-attach-0a1", "tgw-0f1", "vpc-0a1", "att", [], "available"),
    ]
    for t, rid, parent, vpc, name, cidrs, state in res:
        await c.execute(
            "INSERT INTO aws_resources (account_id, region, type, resource_id, parent_id, vpc_id, "
            "name, cidrs, state, data, first_seen, last_seen) VALUES ('111122223333', "
            "'eu-west-1', $1, $2, $3, $4, $5, $6::cidr[], $7, $8::jsonb, $9, $9)",
            t, rid, parent, vpc, name, cidrs, state,
            json.dumps({"tags": {"Name": name}, "private_ips": ["10.0.1.15"]}), T0,
        )  # fmt: skip
    await c.execute(
        "INSERT INTO aws_resources (account_id, region, type, resource_id, state, deleted_at, "
        "missed) VALUES ('444455556666', 'us-east-1', 'instance', 'i-dead', 'terminated', $1, 3)",
        T0,
    )
    for i, kind in enumerate(("created", "updated", "deleted")):
        await c.execute(
            "INSERT INTO aws_resource_changes (time, refresh_id, account_id, region, type, "
            "resource_id, vpc_id, name, kind, change) VALUES ($1, $2, '111122223333', "
            "'eu-west-1', 'instance', 'i-0d1', 'vpc-0a1', 'web-1', $3, $4::jsonb)",
            T0 + timedelta(minutes=i),
            i + 1,
            kind,
            json.dumps({"state": ["pending", "running"]} if kind == "updated" else {}),
        )
    await c.execute("SELECT nextval('aws_refresh_id_seq')")
    for ip, eni, kind in (
        ("10.0.1.15", "eni-0c1", "private"),
        ("10.0.1.16", "eni-0c1", "secondary"),
        ("203.0.113.7", "eni-0c1", "public"),
        ("2001:db8::15", "eni-0c1", "ipv6"),
        ("10.0.1.15", "eni-0c2", "private"),  # the same address on another ENI
    ):
        await c.execute(
            "INSERT INTO aws_ip_index (ip, eni_id, account_id, region, vpc_id, subnet_id, name, "
            "kind) VALUES ($1::inet, $2, '111122223333', 'eu-west-1', 'vpc-0a1', 'subnet-0b1', "
            "'web-1', $3)",
            ip,
            eni,
            kind,
        )
    s3 = await c.fetchval(
        "INSERT INTO aws_flowlog_sources (name, enabled, destination, connection_id, region, "
        "bucket, bucket_owner, prefix, log_accounts, log_regions, raw_store, health, stats, "
        "cursor) VALUES ('s3-logs', true, 's3', $1, 'eu-west-1', 'logs-bucket', '111122223333', "
        "'AWSLogs/', '{111122223333}', '{eu-west-1}', true, 'ok', '{\"raw\": {\"stored\": 3}}', "
        '\'{"after": "k1"}\') RETURNING id',
        c1,
    )
    cwl = await c.fetchval(
        "INSERT INTO aws_flowlog_sources (name, destination, connection_id, region, log_group) "
        "VALUES ('cwl-logs', 'cwl', $1, 'us-east-1', '/vpc/flow') RETURNING id",
        c1,
    )
    for k in ("k1", "k2"):
        await c.execute(
            "INSERT INTO aws_flowlog_objects (source_id, key, etag, size, key_time, state, "
            "records, processed_at) VALUES ($1, $2, $4, 1024, $3, 'done', 10, $3)",
            s3,
            f"AWSLogs/{k}.log.gz",
            T0,
            f"e{k}",
        )
    await c.execute(
        "INSERT INTO aws_flowlog_objects (source_id, key, etag, size, key_time, state, reason, "
        "attempts, retry_at, processed_at) VALUES ($1, 'AWSLogs/bad.gz', 'eb', 9, $2, 'failed', "
        "'gzip_error', 2, $2, $2)",
        s3,
        T0,
    )
    await c.execute(
        "INSERT INTO aws_flowlog_cwl_tail (source_id, event_hash, ingestion_ms) VALUES "
        "($1, -42, 1766224800000), ($1, 7, 1766224800123)",
        cwl,
    )
    ck = "111122223333:eu-west-1:vpc-0a1"
    await c.execute(
        "INSERT INTO aws_flow_interfaces (cloud_key, eni_id, if_index, vpc_id, subnet_id, "
        "instance_id, account_id, region, resolved_by, first_seen, last_seen) VALUES "
        "($1, 'eni-0c1', 1, 'vpc-0a1', 'subnet-0b1', 'i-0d1', '111122223333', 'eu-west-1', "
        "'lookup', $2, $2), ($1, 'eni-0c9', 2, 'vpc-0a1', NULL, NULL, NULL, NULL, NULL, $2, $2)",
        ck,
        T0,
    )
    for ip, eni, origin in (
        ("10.0.1.15", "eni-0c1", "lookup"),
        ("10.0.1.99", "eni-0c9", "record"),
        ("10.0.1.98", "eni-0c9", "learned"),
    ):
        await c.execute(
            "INSERT INTO aws_flow_addresses (cloud_key, ip, eni_id, origin, last_seen) VALUES "
            "($1, $2::inet, $3, $4, $5)",
            ck,
            ip,
            eni,
            origin,
            T0,
        )
    exp: dict[str, int] = {}
    exp["device"] = await c.fetchval(
        "INSERT INTO flow_exporters (address, state, protocols, first_seen, last_seen) VALUES "
        "('192.0.2.1', 'accepted', '{netflow9}', $1, $1) RETURNING id",
        T0,
    )
    exp["vpc"] = await c.fetchval(
        "INSERT INTO flow_exporters (kind, ext_key, cloud_key, action, account_id, region, vpc_id, "
        "source_id, state, protocols, first_seen, last_seen) VALUES ('aws_vpc', $1::text || "
        "':accept', $1, 'accept', '111122223333', 'eu-west-1', 'vpc-0a1', $2, 'accepted', "
        "'{vpc_flow_log}', "
        "$3, $3) RETURNING id",
        ck,
        s3,
        T0,
    )
    exp["unresolved"] = await c.fetchval(
        "INSERT INTO flow_exporters (kind, ext_key, cloud_key, action, source_id, state, "
        "protocols, first_seen, last_seen) VALUES ('aws_unresolved', 'unresolved:reject', "
        "'unresolved', 'reject', $1, 'accepted', '{vpc_flow_log}', $2, $2) RETURNING id",
        s3,
        T0,
    )
    for e in exp.values():
        await c.execute(
            "INSERT INTO flow_if_1m (time, exporter_id, if_index, direction, bytes, packets, "
            "flows) VALUES ($1, $2, 1, 'in', 1000, 10, 2)",
            T0,
            e,
        )
    await _store(c, mode)
    for i in range(6):
        t = T0 + timedelta(hours=i * 5)  # two days of records (two partitions on plain PG)
        await c.execute(
            "INSERT INTO aws_flow_records (start_ts, end_ts, source_id, exporter_id, if_index, "
            "src_ip, dst_ip, src_port, dst_port, protocol, packets, bytes, action, direction, "
            "counted, tcp_flags) VALUES ($1::timestamptz, $1::timestamptz + interval '1 minute', "
            "$2, $3, 1, '10.0.1.15', '203.0.113.9', 44321, 443, 6, 5, 900, 1, 2, true, 2)",
            t,
            s3,
            exp["vpc"],
        )
    if mode == "timescale":  # one compressed chunk: the rename must not touch it
        await c.execute("ALTER TABLE aws_flow_records SET (timescaledb.compress)")
        await c.execute(
            "SELECT compress_chunk(ch) FROM (SELECT show_chunks('aws_flow_records') AS ch "
            "ORDER BY 1 LIMIT 1) x"
        )
    sid = await c.fetchval(
        "INSERT INTO sensors (device_id, name, type, config, interval_s) VALUES ($1, "
        "'TGW attachment', 'aws_tgw_attachment', $2::jsonb, 300) RETURNING id",
        dev,
        json.dumps(
            {"account_id": "111122223333", "attachment_id": "tgw-attach-0a1", "region": "eu-west-1"}
        ),
    )
    await c.execute(
        "INSERT INTO sensors (device_id, name, type, config, interval_s) VALUES ($1, "
        "'TGW no region', 'aws_tgw_attachment', $2::jsonb, 300)",
        dev,
        json.dumps({"account_id": "111122223333", "attachment_id": "tgw-attach-0a2"}),
    )
    await c.execute(
        "INSERT INTO sensor_channels (sensor_id, key, unit, down_min, last_value, status) "
        "VALUES ($1, 'available', '', 1, 1, 'up')",
        sid,
    )
    for key, value in (
        ("feature_aws_inventory_enabled", True),
        ("feature_aws_flow_logs_enabled", True),
        ("aws_inventory_interval_min", 30),
        ("aws_change_retention_days", 90),
        ("aws_deleted_keep_days", 14),
        ("aws_inventory_tag_keys", ["Env", "Team"]),
        ("aws_flowlogs_poll_s", 120),
        ("aws_flowlogs_raw_retention_hours", 48),
        ("aws_flowlogs_cidr_blocks", ["10.0.0.0/8"]),
        ("aws_flowlogs_require_test", False),
        ("aws_http_timeout_s", 20),  # an AWS-only setting: keeps its name
        ("assistant", {"connection_id": c1, "access": {"mode": "direct"}}),
    ):
        await c.execute(
            "INSERT INTO settings (key, value, updated_at) VALUES ($1, $2::jsonb, $3) "
            "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
            key,
            json.dumps(value),
            T0,
        )
    return {"s3": s3, "exp": exp, "sensor": sid, "conn": c1}


@pytest.mark.parametrize("ndb", MODES, indirect=True)
async def test_up_down_up_with_aws_data(
    ndb: tuple[str, Any, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    url, engine, mode = ndb
    await _to_before(engine, mode)
    rev, before = revision_of("CLOUD-LAYER")
    c = await asyncpg.connect(_plain(url))
    try:
        await _migrate(engine, "upgrade", before)
        ids = await _seed(c, mode)
        dump = await _dump(c)
        monkeypatch.setenv("NETMON_MIGRATION_BATCH_SIZE", "1")  # one row per batch
        await _migrate(engine, "upgrade", rev)

        rels = {
            str(r[0])
            for r in await c.fetch(
                "SELECT relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = 'public' AND relname LIKE 'aws%'"
            )
        }
        assert rels == set(), "no AWS-named table, index or sequence is left"
        for old, new in RENAMED.items():
            assert await c.fetchval(f"SELECT count(*) FROM {new}") == len(  # noqa: S608
                dump[f"{old}.rows"]
            ), new
        # secrets: the same ciphertext, still opened with the same AAD
        st = json.loads(await c.fetchval("SELECT settings FROM cloud_connections WHERE id = $1",
                                         ids["conn"]))  # fmt: skip
        assert st["secret_access_key_enc"] in dump["aws_connections.rows"][0]
        aad = f"{SCOPE}.secret_access_key".encode()
        assert crypto.decrypt(KEY, st["secret_access_key_enc"], aad) == FAKE_SECRET
        assert {r[0] for r in await c.fetch("SELECT DISTINCT provider FROM cloud_accounts")} == {
            "aws"
        }
        res = await c.fetchrow(
            "SELECT network, location, account_id FROM cloud_resources WHERE resource_id = 'i-0d1'"
        )
        assert tuple(res) == ("vpc-0a1", "eu-west-1", "111122223333")
        with pytest.raises(asyncpg.CheckViolationError):  # the 12-digit check, AWS only
            await c.execute(
                "INSERT INTO cloud_accounts (id, account_id, name, regions) VALUES "
                "(999, '12345', 'bad', '{eu-west-1}')"  # an explicit id: no nextval
            )
        # one address index: 5 inventory rows + 3 flow-log rows
        addr = await c.fetch(
            "SELECT origin, ip::text, interface_id, traffic_key, kind FROM cloud_addresses "
            "ORDER BY origin, ip, interface_id"
        )
        assert len(addr) == 8
        assert sum(1 for a in addr if a["origin"] == "inventory") == 5
        assert {a["origin"] for a in addr} == {"inventory", "lookup", "record", "learned"}
        # flow exporters: the generic cloud kind
        kinds = dict(await c.fetch("SELECT kind, provider FROM flow_exporters ORDER BY id"))
        assert kinds == {"device": None, "cloud_network": "aws", "cloud_unresolved": "aws"}
        assert (
            await c.fetchval("SELECT vpc_id FROM flow_exporters WHERE id = $1", ids["exp"]["vpc"])
            == "vpc-0a1"
        )
        # one cloud resource-state sensor
        cfgs = [
            (r[0], json.loads(r[1]))
            for r in await c.fetch("SELECT type, config FROM sensors ORDER BY id")
        ]
        assert cfgs[0] == (
            "cloud_resource_state",
            {
                "provider": "aws",
                "resource_type": "tgw_attachment",
                "account_id": "111122223333",
                "resource_id": "tgw-attach-0a1",
                "location": "eu-west-1",
            },
        )
        assert "location" not in cfgs[1][1]
        # toggles and settings: same values, same updated_at, new keys
        rows = {r["key"]: (json.loads(r["value"]), r["updated_at"])
                for r in await c.fetch("SELECT key, value, updated_at FROM settings")}  # fmt: skip
        assert rows["feature_cloud_inventory_enabled"] == (True, T0)
        assert rows["feature_cloud_traffic_enabled"] == (True, T0)
        assert rows["cloud_inventory_interval_min"] == (30, T0)
        assert rows["cloud_traffic_cidr_blocks"] == (["10.0.0.0/8"], T0)
        assert rows["cloud_deleted_keep_days"] == (14, T0)
        assert rows["aws_http_timeout_s"] == (20, T0)
        assert not any(k.startswith(("aws_inventory", "aws_flowlogs", "feature_aws")) for k in rows)
        # the record store: renamed in place, still a hypertable / still partitioned, writable
        if mode == "timescale":
            assert (
                await c.fetchval(
                    "SELECT count(*) FROM timescaledb_information.hypertables WHERE "
                    "hypertable_name = "
                    "'cloud_traffic_records'"
                )
                == 1
            )
        else:
            parts = [
                str(r[0])
                for r in await c.fetch(
                    "SELECT c.relname FROM pg_inherits i JOIN pg_class c ON c.oid = i.inhrelid "
                    "JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'public' "
                    "AND i.inhparent = 'cloud_traffic_records'::regclass ORDER BY 1"
                )
            ]
            assert parts == [p.replace("aws_flow_records", "cloud_traffic_records")
                             for p in dump["partitions"]]  # fmt: skip
        await c.execute(
            "INSERT INTO cloud_traffic_records (start_ts, end_ts, source_id, exporter_id, action, "
            "direction, counted, src_ip, dst_ip) VALUES ($1, $1, $2, $3, 1, 1, true, '10.0.0.1', "
            "'10.0.0.2')",
            T0 + timedelta(hours=1),
            ids["s3"],
            ids["exp"]["vpc"],
        )
        await c.execute(
            "DELETE FROM cloud_traffic_records WHERE start_ts = $1 AND src_ip = '10.0.0.1'",
            T0 + timedelta(hours=1),
        )
        await c.execute("SELECT setval('cloud_traffic_records_id_seq', 6)")  # as before
        assert await c.fetchval("SELECT count(*) FROM cloud_devices") == 0
        assert await c.fetchval("SELECT count(*) FROM flow_records") == 0

        await _migrate(engine, "downgrade", before)
        after = await _dump(c)
        for k in dump:
            assert after[k] == dump[k], (k, _diff(after[k], dump[k]))
        assert after == dump

        await _migrate(engine, "upgrade", rev)  # and up again
        assert await c.fetchval("SELECT count(*) FROM cloud_addresses") == 8
    finally:
        await c.close()


@pytest.mark.parametrize("ndb", MODES, indirect=True)
async def test_downgrade_refused_with_cloud_devices_and_flow_records(
    ndb: tuple[str, Any, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    url, engine, mode = ndb
    await _to_before(engine, mode)
    rev, before = revision_of("CLOUD-LAYER")
    c = await asyncpg.connect(_plain(url))
    try:
        await _migrate(engine, "upgrade", rev)
        gid = await c.fetchval("INSERT INTO groups (name) VALUES ('g') RETURNING id")
        dev = await c.fetchval(
            "INSERT INTO devices (group_id, name, host) VALUES ($1, 'web-1', '10.0.1.15') "
            "RETURNING id",
            gid,
        )
        await c.execute(
            "INSERT INTO cloud_devices (account_id, location, type, resource_id, device_id, link) "
            "VALUES ('111122223333', 'eu-west-1', 'instance', 'i-0d1', $1, 'created')",
            dev,
        )
        await c.execute(
            "INSERT INTO flow_records (time, exporter_id, src_ip, dst_ip) VALUES (now(), 1, "
            "'10.0.0.1', '10.0.0.2')"
        )
        monkeypatch.delenv("NETMON_FORCE_DOWNGRADE", raising=False)
        with pytest.raises(RuntimeError, match="0055 downgrade refused"):
            await _migrate(engine, "downgrade", before)
        assert await c.fetchval("SELECT count(*) FROM cloud_devices") == 1
        monkeypatch.setenv("NETMON_FORCE_DOWNGRADE", "1")
        await _migrate(engine, "downgrade", before)
        assert await c.fetchval("SELECT to_regclass('cloud_devices')") is None
        assert await c.fetchval("SELECT to_regclass('aws_connections')") is not None
        # the device made for the cloud resource stays an ordinary device
        assert await c.fetchval("SELECT name FROM devices WHERE id = $1", dev) == "web-1"
    finally:
        await c.close()


def test_frozen_settings_list_is_the_110_code() -> None:
    """The migration's frozen 1.10 key list renames exactly the code's cloud settings."""
    from netmon.services import settings as svc

    m = _module("CLOUD-LAYER")
    new = {n for _, n in m.SETTINGS}
    code = {k for k in svc.DEFAULTS if k.startswith(("cloud_inventory", "cloud_traffic"))}
    code |= {k for k in svc.DEFAULTS if k in ("cloud_change_retention_days",
                                                  "cloud_deleted_keep_days")}  # fmt: skip
    code -= {"cloud_inventory_devices_enabled"}  # [1.11 stage I] new, not renamed
    # [1.11 exposure rollup] new keys, not renamed
    code -= {"cloud_traffic_exposure_reject_rollup", "cloud_traffic_exposure_rollup_min_ports"}
    assert new == code
