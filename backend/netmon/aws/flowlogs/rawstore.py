"""[1.10.0 search] The flow-log record store `cloud_traffic_records` (1.10 `aws_flow_records`;
architecture § 15.2.22–15.2.24, data-model "[search] cloud_traffic_records").

Modes, decided at every start by `bootstrap` (right after the flows storage bootstrap, whatever
the features) and reported as `rt.flow_records_mode`:
- `hypertable` (TimescaleDB): compression and retention policies from the settings;
- `partitioned` (plain PostgreSQL): daily UTC range partitions `cloud_traffic_records_pYYYYMMDD`,
  created ahead / on demand, a partition dropped once its upper bound is older than the retention;
- `table`: a non-empty plain table that could not be converted (batched DELETE retention).
The migration creates a plain empty table; it is converted only while empty.

Ingest (`write`) runs inside the batch transaction of `commit.py` under a savepoint: a database
error rolls back only the raw rows (counted `errors_total`, health reason `raw_store_error`);
the aggregates and the progress marker commit as usual."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from netmon.aws.flowlogs import normalize as nz
from netmon.aws.flowlogs import rawrows
from netmon.aws.flowlogs import settings as fls

if TYPE_CHECKING:
    from netmon.runtime import Runtime

log = logging.getLogger("netmon.aws.flowlogs.rawstore")

TABLE = "cloud_traffic_records"
PARTITION_PREFIX = "cloud_traffic_records_p"
COPY_CHUNK = 10_000
DELETE_BATCH = 10_000
LOCK_TIMEOUT = "5s"
ROW_BYTES_PLAIN = 340  # heap ≈ 136 B + six B-tree entries ≈ 190–220 B (data-model "Row size")
ROW_BYTES_COMPRESSED = 25  # TimescaleDB compressed, typical 8–15× on flow data
ROW_BYTES_OPTIONAL_FLAGS = 2  # each of tcp_flags / flow_direction
ROW_BYTES_PKT_ADDRESSES = 16  # pkt-srcaddr + pkt-dstaddr (heap only)
ROW_BYTES_IPV6 = 56  # ≈ 24 B heap + ≈ 32 B index per IPv6 row
ERROR_WINDOW = timedelta(hours=1)

# Frozen DDL of the plain-PostgreSQL re-creation (same columns, CHECKs and indexes as the
# migration `0048_cloud_traffic_records`; a test compares both).
COLUMNS_DDL = """
    id bigint NOT NULL DEFAULT nextval('cloud_traffic_records_id_seq'),
    start_ts timestamptz NOT NULL,
    end_ts timestamptz NOT NULL,
    source_id integer NOT NULL,
    exporter_id integer NOT NULL,
    if_index integer NOT NULL DEFAULT 0,
    src_ip inet NULL,
    dst_ip inet NULL,
    src_port integer NOT NULL DEFAULT 0
        CONSTRAINT cloud_traffic_records_src_port_check CHECK (src_port BETWEEN 0 AND 65535),
    dst_port integer NOT NULL DEFAULT 0
        CONSTRAINT cloud_traffic_records_dst_port_check CHECK (dst_port BETWEEN 0 AND 65535),
    protocol smallint NOT NULL DEFAULT 0
        CONSTRAINT cloud_traffic_records_protocol_check CHECK (protocol BETWEEN 0 AND 255),
    packets bigint NOT NULL DEFAULT 0,
    bytes bigint NOT NULL DEFAULT 0,
    action smallint NOT NULL,
    direction smallint NOT NULL,
    counted boolean NOT NULL,
    log_status smallint NOT NULL DEFAULT 0,
    tcp_flags smallint NULL,
    flow_direction smallint NULL,
    pkt_src_ip inet NULL,
    pkt_dst_ip inet NULL,
    CONSTRAINT cloud_traffic_records_status_check
        CHECK ((log_status = 0) = (src_ip IS NOT NULL AND dst_ip IS NOT NULL))
"""
INDEXES = (
    ("ix_cloud_traffic_records_time", "start_ts DESC, id DESC"),
    ("ix_cloud_traffic_records_eni", "exporter_id, if_index, start_ts"),
    ("ix_cloud_traffic_records_src_ip", "src_ip, start_ts"),
    ("ix_cloud_traffic_records_dst_ip", "dst_ip, start_ts"),
    ("ix_cloud_traffic_records_src_port", "src_port, start_ts"),
    ("ix_cloud_traffic_records_dst_port", "dst_port, start_ts"),
)


def _short(exc: BaseException) -> str:
    return str(exc).splitlines()[0][:300] if str(exc) else type(exc).__name__


def pg_code(exc: BaseException) -> str:
    """The PostgreSQL error code (SQLSTATE) of a database error, else the class name: the only
    detail a raw-write failure logs (never the statement, never a value)."""
    for e in (exc, getattr(exc, "orig", None), getattr(exc, "__cause__", None)):
        code = getattr(e, "sqlstate", None) or getattr(e, "pgcode", None)
        if code:
            return str(code)
    return type(exc).__name__


def retention_h(cfg: dict[str, Any]) -> int:
    return fls.num(cfg, "cloud_traffic_raw_retention_hours")


# ================================================================ status of the store
@dataclass
class StoreState:
    mode: str | None = None  # hypertable | partitioned | table | None (bootstrap did not run)
    compression: bool | None = None  # TimescaleDB compression configured (None outside it)
    retention_policy: bool = False  # Timescale retention policy in place
    usage: dict[str, Any] = field(default_factory=dict)
    usage_at: float | None = None  # time.monotonic() of the last measurement
    warned_table: bool = False
    partition_retries: int = 0


def state_of(rt: Any) -> StoreState:
    st = getattr(rt, "flow_records", None)
    if not isinstance(st, StoreState):
        st = StoreState()
        rt.flow_records = st
    return st


# ================================================================ bootstrap
async def _relkind(conn: AsyncConnection, name: str) -> str | None:
    row = (
        await conn.execute(
            text(
                "SELECT c.relkind::text FROM pg_class c JOIN pg_namespace n ON "
                "n.oid = c.relnamespace WHERE c.relname = :n AND n.nspname = current_schema()"
            ),
            {"n": name},
        )
    ).first()
    return str(row[0]) if row is not None else None


async def _is_hypertable(conn: AsyncConnection) -> bool:
    try:
        async with conn.begin_nested():
            row = (
                await conn.execute(
                    text(
                        "SELECT 1 FROM timescaledb_information.hypertables WHERE "
                        "hypertable_name = :n AND hypertable_schema = current_schema()"
                    ),
                    {"n": TABLE},
                )
            ).first()
        return row is not None
    except Exception:  # noqa: BLE001 - no TimescaleDB
        return False


async def _compression_enabled(conn: AsyncConnection) -> bool:
    try:
        async with conn.begin_nested():
            row = (
                await conn.execute(
                    text(
                        "SELECT compression_enabled FROM timescaledb_information.hypertables "
                        "WHERE hypertable_name = :n AND hypertable_schema = current_schema()"
                    ),
                    {"n": TABLE},
                )
            ).first()
        return bool(row and row[0])
    except Exception:  # noqa: BLE001
        return False


async def create_partitioned(conn: AsyncConnection) -> None:
    """The plain table → `PARTITION BY RANGE (start_ts)` (the caller holds the lock and has
    checked it is empty)."""
    await conn.execute(text(f"DROP TABLE IF EXISTS {TABLE}"))
    await conn.execute(text("CREATE SEQUENCE IF NOT EXISTS cloud_traffic_records_id_seq AS bigint"))
    await conn.execute(text(f"CREATE TABLE {TABLE} ({COLUMNS_DDL}) PARTITION BY RANGE (start_ts)"))
    for name, cols in INDEXES:
        await conn.execute(text(f"CREATE INDEX IF NOT EXISTS {name} ON {TABLE} ({cols})"))


async def bootstrap(engine: AsyncEngine, timescale: bool, cfg: dict[str, Any]) -> StoreState:
    """Decide (and, for an empty plain table, convert to) the mode. Idempotent; an existing
    hypertable or partitioned parent is kept as it is (switching NETMON_DISABLE_TIMESCALE later
    never rewrites stored records)."""
    st = StoreState()
    async with engine.connect() as conn:
        kind = await _relkind(conn, TABLE)
        if kind is None:
            log.warning("The flow-log record store is missing (migration 0048 not applied)")
            return st
        if kind == "p":
            st.mode = "partitioned"
        elif await _is_hypertable(conn):
            st.mode = "hypertable"
        else:
            st.mode = await _convert(conn, timescale, cfg)
        await conn.commit()
    if st.mode == "hypertable":
        st.compression, st.retention_policy = await apply_policies(engine, cfg)
    log.info(
        "Flow-log record store: %s (compression: %s, retention policy: %s)",
        st.mode,
        st.compression,
        st.retention_policy,
    )
    return st


async def _convert(conn: AsyncConnection, timescale: bool, cfg: dict[str, Any]) -> str:
    """A plain table: converted only while empty, checked under an ACCESS EXCLUSIVE lock in the
    converting transaction; else it stays a plain table (`table` mode, WARNING)."""
    try:
        async with conn.begin_nested():
            await conn.execute(text(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'"))
            await conn.execute(text(f"LOCK TABLE {TABLE} IN ACCESS EXCLUSIVE MODE"))
            empty = not (
                await conn.execute(text(f"SELECT EXISTS (SELECT 1 FROM {TABLE})"))  # noqa: S608
            ).scalar()
            if not empty:
                raise _NotEmpty()
            if timescale:
                minutes = fls.num(cfg, "cloud_traffic_raw_chunk_minutes")
                await conn.execute(
                    text(
                        f"SELECT create_hypertable('{TABLE}', 'start_ts', chunk_time_interval => "
                        f"INTERVAL '{minutes} minutes', create_default_indexes => FALSE)"
                    )
                )
                return "hypertable"
            await create_partitioned(conn)
            return "partitioned"
    except _NotEmpty:
        log.warning(
            "The flow-log record store holds rows in a plain table and is not converted; "
            "retention deletes old rows in batches (mode 'table')"
        )
        return "table"
    except Exception as exc:  # noqa: BLE001
        if timescale:  # e.g. an Apache-only build refusing something: plain partitions instead
            log.warning(
                "Record store hypertable unavailable (%s); using day partitions", _short(exc)
            )
            return await _convert(conn, False, cfg)
        raise


class _NotEmpty(Exception):
    pass


async def _try(conn: AsyncConnection, sql: str) -> bool:
    try:
        async with conn.begin_nested():
            await conn.execute(text(sql))
        return True
    except Exception as exc:  # noqa: BLE001
        log.debug("Record store policy statement failed: %s", _short(exc))
        return False


async def apply_policies(engine: AsyncEngine, cfg: dict[str, Any]) -> tuple[bool, bool]:
    """(compression, retention policy) of the hypertable from the settings; every policy is
    re-applied (removed first). Compression unavailable (Apache-only build) → False."""
    ret_h = retention_h(cfg)
    comp_h = fls.num(cfg, "cloud_traffic_raw_compress_after_hours")
    chunk_m = fls.num(cfg, "cloud_traffic_raw_chunk_minutes")
    async with engine.connect() as conn:
        await _try(conn, f"SELECT set_chunk_time_interval('{TABLE}', INTERVAL '{chunk_m} minutes')")
        compression = await _compression_enabled(conn)
        if not compression:
            compression = await _try(
                conn,
                f"ALTER TABLE {TABLE} SET (timescaledb.compress, "
                "timescaledb.compress_segmentby = 'exporter_id, if_index', "
                "timescaledb.compress_orderby = 'start_ts DESC, id DESC')",
            )
        if compression:
            await _try(conn, f"SELECT remove_compression_policy('{TABLE}', if_exists => TRUE)")
            ok = await _try(
                conn, f"SELECT add_compression_policy('{TABLE}', INTERVAL '{comp_h} hours')"
            )
            if not ok:  # builds where only the columnstore name exists
                await _try(conn, f"SELECT remove_columnstore_policy('{TABLE}', if_exists => TRUE)")
                ok = await _try(
                    conn,
                    f"CALL add_columnstore_policy('{TABLE}', after => INTERVAL '{comp_h} hours')",
                )
            if not ok:
                log.warning("Cannot set the compression policy of the flow-log record store")
        await _try(conn, f"SELECT remove_retention_policy('{TABLE}', if_exists => TRUE)")
        retention = await _try(
            conn, f"SELECT add_retention_policy('{TABLE}', INTERVAL '{ret_h} hours')"
        )
        if not retention:
            log.warning(
                "Cannot set the retention policy of the flow-log record store; the hourly "
                "retention loop drops old chunks"
            )
        await conn.commit()
    return compression, retention


async def run_bootstrap(rt: Runtime) -> None:
    """At every start, right after the flows storage bootstrap (whatever the features)."""
    st = state_of(rt)
    try:
        async with rt.sessionmaker() as s:
            cfg = await fls.load(s)
        assert rt.engine is not None
        new = await bootstrap(rt.engine, bool(rt.timescale_enabled), cfg)
    except Exception:  # noqa: BLE001 - the server always starts
        log.exception("Flow-log record store bootstrap failed")
        new = StoreState()
    st.mode, st.compression, st.retention_policy = new.mode, new.compression, new.retention_policy
    rt.flow_records_mode = st.mode
    await refresh_usage(rt)


async def settings_changed(rt: Any, cfg: dict[str, Any]) -> None:
    """A `cloud_traffic_raw_*` key changed: the Timescale policies are re-applied at once."""
    st = state_of(rt)
    if st.mode != "hypertable" or getattr(rt, "engine", None) is None:
        return
    try:
        st.compression, st.retention_policy = await apply_policies(rt.engine, cfg)
    except Exception:  # noqa: BLE001
        log.exception("Re-applying the record store policies failed")


# ================================================================ partitions / retention
def partition_name(day: date) -> str:
    return f"{PARTITION_PREFIX}{day:%Y%m%d}"


def partition_day(name: str) -> date | None:
    if not name.startswith(PARTITION_PREFIX):
        return None
    try:
        return datetime.strptime(name[len(PARTITION_PREFIX) :], "%Y%m%d").date()
    except ValueError:
        return None


async def _existing_partitions(rt: Any) -> set[str]:
    async with rt.sessionmaker() as s:
        rows = await s.execute(
            text(
                "SELECT c.relname FROM pg_inherits i JOIN pg_class c ON c.oid = i.inhrelid "
                "JOIN pg_class p ON p.oid = i.inhparent WHERE p.relname = :t"
            ),
            {"t": TABLE},
        )
        return {str(r[0]) for r in rows}


async def ensure_partitions(rt: Any, days: Iterable[date]) -> int:
    """Plain PostgreSQL: the day partitions of `days`, each in its own short transaction with a
    lock timeout (DDL carries no count; creating twice is a no-op). Returns how many were
    created; a lock timeout is counted (`raw_partition_retry`) and retried at the next call."""
    st = state_of(rt)
    if st.mode != "partitioned":
        return 0
    want = sorted(set(days))
    if not want:
        return 0
    have = await _existing_partitions(rt)
    made = 0
    for day in want:
        name = partition_name(day)
        if name in have:
            continue
        lo = datetime(day.year, day.month, day.day, tzinfo=UTC)
        hi = lo + timedelta(days=1)
        try:
            async with rt.sessionmaker() as s:
                await s.execute(text(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'"))
                await s.execute(
                    text(
                        f"CREATE TABLE IF NOT EXISTS {name} PARTITION OF {TABLE} FOR VALUES "
                        f"FROM ('{lo.isoformat()}') TO ('{hi.isoformat()}')"
                    )
                )
                await s.commit()
            made += 1
        except Exception as exc:  # noqa: BLE001
            st.partition_retries += 1
            log.warning(
                "Creating the record store partition %s failed (%s); retried later",
                name,
                pg_code(exc),
            )
    return made


async def drop_old_partitions(rt: Any, cutoff: datetime) -> int:
    """Partitions whose upper bound is older than `cutoff` are detached and dropped."""
    dropped = 0
    for name in sorted(await _existing_partitions(rt)):
        day = partition_day(name)
        if day is None:
            continue
        upper = datetime(day.year, day.month, day.day, tzinfo=UTC) + timedelta(days=1)
        if upper >= cutoff:
            continue
        try:
            async with rt.sessionmaker() as s:
                await s.execute(text(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'"))
                await s.execute(text(f"ALTER TABLE {TABLE} DETACH PARTITION {name}"))
                await s.execute(text(f"DROP TABLE {name}"))
                await s.commit()
            dropped += 1
        except Exception as exc:  # noqa: BLE001
            state_of(rt).partition_retries += 1
            log.warning("Dropping the record store partition %s failed (%s)", name, pg_code(exc))
    return dropped


async def _delete_older(rt: Any, cutoff: datetime) -> int:
    total = 0
    while True:
        async with rt.sessionmaker() as s:
            res = await s.execute(
                text(
                    f"DELETE FROM {TABLE} WHERE ctid IN (SELECT ctid FROM {TABLE} "  # noqa: S608
                    "WHERE start_ts < :c LIMIT :n)"
                ),
                {"c": cutoff, "n": DELETE_BATCH},
            )
            await s.commit()
        n = res.rowcount or 0
        total += n
        if n < DELETE_BATCH:
            return total
        await asyncio.sleep(0)


async def run_retention(
    rt: Any, cfg: dict[str, Any], *, feature_on: bool, now: datetime | None = None
) -> dict[str, int]:
    """Hourly (the retention loop of `flows.storage.run_retention`, whatever the features):
    partitions ahead while `cloud_traffic` is ON; old records removed in every mode even while
    it is OFF (records never outlive their retention)."""
    st = state_of(rt)
    out = {"flow_records": 0, "flow_record_partitions": 0}
    if st.mode is None:
        return out
    now = now or rt.clock.now()
    cutoff = now - timedelta(hours=retention_h(cfg))
    try:
        if st.mode == "partitioned":
            if feature_on:
                today = now.astimezone(UTC).date()
                ahead = fls.num(cfg, "cloud_traffic_raw_partitions_ahead_days")
                await ensure_partitions(rt, [today + timedelta(days=i) for i in range(ahead + 1)])
            out["flow_record_partitions"] = await drop_old_partitions(rt, cutoff)
        elif st.mode == "hypertable":
            if not st.retention_policy:
                async with rt.sessionmaker() as s:
                    await s.execute(
                        text(
                            f"SELECT drop_chunks('{TABLE}', older_than => CAST(:c AS timestamptz))"
                        ),
                        {"c": cutoff},
                    )
                    await s.commit()
        else:
            if not st.warned_table:
                st.warned_table = True
                log.warning(
                    "The flow-log record store is a plain table (it held rows before it could "
                    "be converted): old records are deleted in batches"
                )
            out["flow_records"] = await _delete_older(rt, cutoff)
    except Exception as exc:  # noqa: BLE001
        log.warning("Record store retention failed: %s", pg_code(exc))
    if not feature_on:  # the collector's maintenance refreshes it while ON
        await refresh_usage(rt)
    return out


# ================================================================ usage
async def usage(rt: Any) -> dict[str, Any]:
    """Global size / age of the store (`FlowRecordsStatus` numbers)."""
    st = state_of(rt)
    out: dict[str, Any] = {
        "table_bytes": None,
        "uncompressed_bytes": None,
        "oldest_record_at": None,
        "rows_estimate": None,
    }
    if st.mode is None:
        return out
    async with rt.sessionmaker() as s:
        if st.mode == "hypertable":
            out["table_bytes"] = await _scalar(s, f"SELECT hypertable_size('{TABLE}')")
            row = await _first(
                s,
                "SELECT sum(before_compression_total_bytes), sum(after_compression_total_bytes) "
                f"FROM hypertable_compression_stats('{TABLE}')",
            )
            if row is not None and row[0] is not None and out["table_bytes"] is not None:
                out["uncompressed_bytes"] = int(out["table_bytes"]) - int(row[1] or 0) + int(row[0])
            out["rows_estimate"] = await _scalar(s, f"SELECT approximate_row_count('{TABLE}')")
        elif st.mode == "partitioned":
            row = await _first(
                s,
                "SELECT coalesce(sum(pg_total_relation_size(i.inhrelid)), 0), "
                "coalesce(sum(greatest(c.reltuples, 0)), 0) FROM pg_inherits i JOIN pg_class c "
                "ON c.oid = i.inhrelid WHERE i.inhparent = CAST(:t AS regclass)",
                {"t": TABLE},
            )
            if row is not None:
                out["table_bytes"], out["rows_estimate"] = int(row[0]), int(row[1])
        else:
            row = await _first(
                s,
                "SELECT pg_total_relation_size(CAST(:t AS regclass)), greatest(reltuples, 0) "
                "FROM pg_class WHERE oid = CAST(:t AS regclass)",
                {"t": TABLE},
            )
            if row is not None:
                out["table_bytes"], out["rows_estimate"] = int(row[0]), int(row[1])
        oldest = await _scalar(s, f"SELECT min(start_ts) FROM {TABLE}")  # noqa: S608
        out["oldest_record_at"] = oldest
    for k in ("table_bytes", "uncompressed_bytes", "rows_estimate"):
        if out[k] is not None:
            out[k] = int(out[k])
    return out


async def _scalar(s: Any, sql: str, params: dict[str, Any] | None = None) -> Any:
    try:
        async with s.begin_nested():
            return (await s.execute(text(sql), params or {})).scalar()
    except Exception as exc:  # noqa: BLE001
        log.debug("Record store usage query failed: %s", _short(exc))
        return None


async def _first(s: Any, sql: str, params: dict[str, Any] | None = None) -> Any:
    try:
        async with s.begin_nested():
            return (await s.execute(text(sql), params or {})).first()
    except Exception as exc:  # noqa: BLE001
        log.debug("Record store usage query failed: %s", _short(exc))
        return None


async def refresh_usage(rt: Any) -> dict[str, Any]:
    st = state_of(rt)
    try:
        st.usage = await usage(rt)
        st.usage_at = time.monotonic()
    except Exception as exc:  # noqa: BLE001
        log.warning("Measuring the flow-log record store failed: %s", pg_code(exc))
    return st.usage


USAGE_STALE_S = 60.0  # internal pacing: after a batch that stored rows, re-measure when older


async def refresh_usage_after_write(rt: Any, stored: int) -> bool:
    """A batch stored rows and the numbers are older than `USAGE_STALE_S` (or were never
    measured): re-measure now, so the first stored records show their size and the oldest
    record without waiting for the 5-minute maintenance. Returns whether it measured."""
    if stored <= 0:
        return False
    st = state_of(rt)
    if st.usage_at is not None and time.monotonic() - st.usage_at < USAGE_STALE_S:
        return False
    await refresh_usage(rt)
    return True


def measured_row_bytes(u: dict[str, Any]) -> int | None:
    rows, size = u.get("rows_estimate"), u.get("table_bytes")
    if not rows or not size:
        return None
    return int(size) // int(rows)


# ================================================================ per-source counters
RAW_ZERO: dict[str, Any] = {
    "day": None,
    "stored_today": 0,
    "dropped_today": 0,
    "stored_total": 0,
    "dropped_total": 0,
    "too_old_total": 0,
    "errors_total": 0,
    "first_stored_at": None,
    "last_stored_at": None,
    "last_error_at": None,
    "days": {},
}


def raw_stats(stats: dict[str, Any] | None) -> dict[str, Any]:
    raw = (stats or {}).get("raw") or {}
    out = {**RAW_ZERO, **(raw if isinstance(raw, dict) else {})}
    out["days"] = dict(out.get("days") or {})
    return out


def roll_day(raw: dict[str, Any], today: str) -> dict[str, Any]:
    """A new UTC day resets `stored_today` / `dropped_today`."""
    if raw.get("day") != today:
        raw = {**raw, "day": today, "stored_today": 0, "dropped_today": 0}
    return raw


def _iso(d: datetime) -> str:
    from netmon.services.serialize import iso

    return iso(d)  # type: ignore[no-any-return]


def parse_time(v: Any) -> datetime | None:
    if not v:
        return None
    try:
        return datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except ValueError:
        return None


def usage_out(
    stats: dict[str, Any] | None,
    cfg: dict[str, Any],
    now: datetime,
    *,
    approx_bytes: int | None = None,
) -> dict[str, Any]:
    """`FlowLogRawUsage` of one source (today's counters are 0 on a new UTC day)."""
    raw = roll_day(raw_stats(stats), now.astimezone(UTC).date().isoformat())
    budget = fls.num(cfg, "cloud_traffic_raw_max_records_day")
    return {
        "day": raw["day"],
        "stored_today": int(raw["stored_today"]),
        "dropped_today": int(raw["dropped_today"]),
        "stored_total": int(raw["stored_total"]),
        "dropped_total": int(raw["dropped_total"]),
        "too_old_total": int(raw["too_old_total"]),
        "errors_total": int(raw["errors_total"]),
        "first_stored_at": raw["first_stored_at"],
        "last_stored_at": raw["last_stored_at"],
        "approx_bytes": approx_bytes,
        "budget": budget,
        "over_budget": int(raw["dropped_today"]) > 0,
    }


def rows_in_retention(stats: dict[str, Any] | None, cfg: dict[str, Any], now: datetime) -> int:
    raw = raw_stats(stats)
    first = (now - timedelta(hours=retention_h(cfg))).astimezone(UTC).date().isoformat()
    return sum(int(n) for d, n in raw["days"].items() if str(d) >= first)


def approx_bytes(
    rows: list[dict[str, Any]], table_bytes: int | None, cfg: dict[str, Any], now: datetime
) -> dict[int, int | None]:
    """A source's share of the table: `table_bytes × its rows in the retention / Σ`."""
    per = {int(r["id"]): rows_in_retention(r.get("stats"), cfg, now) for r in rows}
    total = sum(per.values())
    if table_bytes is None:
        return dict.fromkeys(per)
    return {sid: (int(table_bytes) * n // total if total else 0) for sid, n in per.items()}


def health_reasons(stats: dict[str, Any] | None, now: datetime) -> list[str]:
    """`limit:cloud_traffic_raw_max_records_day` while records were dropped today (UTC),
    `raw_store_error` while a raw write failed in the last hour."""
    raw = raw_stats(stats)
    out = []
    if raw.get("day") == now.astimezone(UTC).date().isoformat() and int(raw["dropped_today"]):
        out.append("limit:cloud_traffic_raw_max_records_day")
    t = parse_time(raw.get("last_error_at"))
    if t is not None and now - t <= ERROR_WINDOW:
        out.append("raw_store_error")
    return out


# ================================================================ ingest
@dataclass
class RawBatch:
    """What a batch transaction needs to write its raw rows (built by `commit.prepare`)."""

    source_id: int
    items: list[nz.Item]
    counted_ids: set[int]
    exporter_ids: dict[str, int]
    unresolved_id: int
    if_index: dict[tuple[str, str], int]
    addresses: dict[str, dict[str, str]]
    cfg: dict[str, Any] = field(default_factory=dict)

    def rows(self) -> Iterator[tuple[Any, ...]]:
        return rawrows.rows(
            self.items,
            source_id=self.source_id,
            exporter_ids=self.exporter_ids,
            unresolved_id=self.unresolved_id,
            if_index=self.if_index,
            addresses=self.addresses,
            counted_ids=self.counted_ids,
        )

    def days(self, cutoff: datetime) -> set[date]:
        lo = int(cutoff.timestamp())
        return {
            datetime.fromtimestamp(it.rec.start, UTC).date()
            for it in self.items
            if it.rec.start >= lo
        }


@dataclass
class Outcome:
    stored: int = 0
    dropped: int = 0
    too_old: int = 0
    errors: int = 0
    error_code: str | None = None
    raw: dict[str, Any] | None = None  # the new `stats.raw` (None: nothing to write)


async def _copy(session: Any, rows: Iterator[tuple[Any, ...]]) -> int:
    """COPY on the session's asyncpg connection (same transaction), in chunks."""
    conn = await session.connection()
    raw = await conn.get_raw_connection()
    apg = raw.driver_connection
    n = 0
    chunk: list[tuple[Any, ...]] = []
    for r in rows:
        chunk.append(r)
        if len(chunk) >= COPY_CHUNK:
            await apg.copy_records_to_table(TABLE, records=chunk, columns=list(rawrows.COLUMNS))
            n += len(chunk)
            chunk = []
    if chunk:
        await apg.copy_records_to_table(TABLE, records=chunk, columns=list(rawrows.COLUMNS))
        n += len(chunk)
    return n


async def write(
    session: Any,
    source_row: dict[str, Any],
    batch: RawBatch | None,
    cfg: dict[str, Any],
    now: datetime,
) -> Outcome:
    """The batch's raw rows, inside the caller's transaction (the source row is locked). Re-reads
    `raw_store` from the locked row (turned OFF mid-poll → nothing stored); applies the daily
    budget and the retention cutoff; a database error rolls back to the savepoint only."""
    out = Outcome()
    if batch is None or not batch.items or not source_row.get("raw_store"):
        return out
    today = now.astimezone(UTC).date().isoformat()
    raw = roll_day(raw_stats(source_row.get("stats")), today)
    budget = fls.num(cfg, "cloud_traffic_raw_max_records_day")
    allowed = budget - int(raw["stored_today"]) if budget > 0 else None
    cutoff = int((now - timedelta(hours=retention_h(cfg))).timestamp())

    def selected() -> Iterator[tuple[Any, ...]]:
        for it, row in zip(batch.items, batch.rows(), strict=True):
            if it.rec.start < cutoff:
                out.too_old += 1
                continue
            if allowed is not None and out.stored >= allowed:
                out.dropped += 1
                continue
            out.stored += 1
            yield row

    gen = selected()
    try:
        async with session.begin_nested():
            await _copy(session, gen)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - any database error: the summaries go on
        for _ in gen:  # count what this batch would have stored
            pass
        out.errors, out.stored = out.stored, 0
        out.error_code = pg_code(exc)
    raw["stored_today"] = int(raw["stored_today"]) + out.stored
    raw["dropped_today"] = int(raw["dropped_today"]) + out.dropped
    raw["stored_total"] = int(raw["stored_total"]) + out.stored
    raw["dropped_total"] = int(raw["dropped_total"]) + out.dropped
    raw["too_old_total"] = int(raw["too_old_total"]) + out.too_old
    raw["errors_total"] = int(raw["errors_total"]) + out.errors
    if out.stored:
        raw["first_stored_at"] = raw["first_stored_at"] or _iso(now)
        raw["last_stored_at"] = _iso(now)
        days = dict(raw["days"])
        days[today] = int(days.get(today, 0)) + out.stored
        keep = (now - timedelta(hours=retention_h(cfg) + 24)).astimezone(UTC).date().isoformat()
        raw["days"] = {d: n for d, n in sorted(days.items()) if d >= keep}
    if out.errors:
        raw["last_error_at"] = _iso(now)
    out.raw = raw
    return out


# ================================================================ volume estimate (pure)
def row_bytes(fields: Iterable[str] | None, ipv6_share: float = 0.0) -> dict[str, int]:
    """Bytes per stored record: plain PostgreSQL (heap + six indexes) and TimescaleDB
    compressed. Optional columns present in the format add to the plain size."""
    f = set(fields or [])
    plain = ROW_BYTES_PLAIN
    plain += ROW_BYTES_OPTIONAL_FLAGS * sum(1 for k in ("tcp-flags", "flow-direction") if k in f)
    if "pkt-srcaddr" in f or "pkt-dstaddr" in f:
        plain += ROW_BYTES_PKT_ADDRESSES
    plain += round(ROW_BYTES_IPV6 * max(0.0, min(1.0, ipv6_share)))
    return {"plain": plain, "timescale": ROW_BYTES_COMPRESSED}


def storage_bytes(
    records_per_day: int, rb: dict[str, int], retention: int, compress_after: int
) -> dict[str, int]:
    """Space at the retention: plain (and `plain_max`, one more day before the oldest day
    partition drops); TimescaleDB with the newest `compress_after` hours uncompressed."""
    plain = records_per_day * rb["plain"] * retention // 24
    plain_max = records_per_day * rb["plain"] * (retention + 24) // 24
    hot = min(compress_after, retention)
    ts = records_per_day * ((retention - hot) * rb["timescale"] + hot * rb["plain"]) // 24
    return {"plain": plain, "plain_max": plain_max, "timescale": ts}


def estimate(
    *,
    records_per_day: int,
    basis: str,
    fields: Iterable[str] | None,
    cfg: dict[str, Any],
    mode: str | None,
    partial: bool = False,
    lower_bound: bool = False,
    measured: dict[str, Any] | None = None,
    ipv6_share: float = 0.0,
) -> dict[str, Any]:
    """`FlowLogVolumeEstimate` (api.md)."""
    rb = row_bytes(fields, ipv6_share)
    ret = retention_h(cfg)
    budget = fls.num(cfg, "cloud_traffic_raw_max_records_day")
    return {
        "records_per_day": int(records_per_day),
        "basis": basis,
        "approximate": True,
        "partial": bool(partial),
        "lower_bound": bool(lower_bound),
        "measured": measured or {},
        "row_bytes": rb,
        "retention_h": ret,
        "storage_bytes": storage_bytes(
            int(records_per_day), rb, ret, fls.num(cfg, "cloud_traffic_raw_compress_after_hours")
        ),
        "mode": mode,
        "budget": budget,
        "over_budget_per_day": max(0, int(records_per_day) - budget) if budget > 0 else 0,
    }


def s3_records_per_object(sample_records: int, object_size: int, consumed: int) -> int:
    """Records of a whole object from the records of its first `consumed` compressed bytes."""
    if consumed <= 0 or object_size <= consumed:
        return int(sample_records)
    return int(sample_records * object_size // consumed)
