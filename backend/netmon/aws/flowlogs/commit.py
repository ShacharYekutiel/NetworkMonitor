"""[1.10.0] part 2: the batch transaction of the flow-log readers (architecture § 15.2.7).

Exactly once: the aggregates (phase-3 `storage.write_flushes`, in the caller's transaction), the
progress marker (S3: the register rows of the batch's objects; CloudWatch Logs: tail rows and
the cursor), exporter counters, source stats and dirty hours are written in ONE transaction, with
the source row locked `FOR UPDATE`. Before the commit nothing is visible; a crash or an error
leaves no aggregate and no marker.

Dimension rows (cloud exporters, interfaces, addresses) carry no counts: they are upserted in
small transactions BEFORE the batch (`prepare`), so creating them twice changes no number."""

from __future__ import annotations

import json
import logging
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import text

from netmon.aws.flowlogs import normalize as nz
from netmon.aws.flowlogs import sources as srcs
from netmon.aws.flowlogs.parse import RawRecord
from netmon.flows import storage
from netmon.flows.aggregate import Flush, MinuteAggregator

log = logging.getLogger("netmon.aws.flowlogs")


class Conflict(Exception):
    """The progress marker was written by someone else (a second writer of the source)."""

    def __init__(self, keys: set[str] | None = None) -> None:
        super().__init__("conflict")
        self.keys = keys or set()


class SourceGone(Exception):
    """The source was deleted while a batch was in flight."""


@dataclass
class Prepared:
    flushes: list[tuple[int, Flush]] = field(default_factory=list)
    counters: Counter[str] = field(default_factory=Counter)
    exporter_records: dict[int, int] = field(default_factory=dict)
    hours: set[datetime] = field(default_factory=set)
    newest_end: int | None = None
    interfaces_seen: set[tuple[str, str]] = field(default_factory=set)
    cloud_keys: set[str] = field(default_factory=set)  # where this batch's records went
    # [1.10.0 search] the record store: what the batch transaction writes (None: source OFF)
    raw: Any = None  # rawstore.RawBatch
    raw_outcome: Any = None  # rawstore.Outcome of the committed transaction


# ---------------------------------------------------------------- dimensions
async def iface_maps(rt: Any, enis: set[str]) -> tuple[dict[str, str], dict[str, str]]:
    """ENI → VPC / subnet from `cloud_traffic_interfaces` (filled from records or the lookup)."""
    if not enis:
        return {}, {}
    async with rt.sessionmaker() as s:
        rows = await s.execute(
            text(
                "SELECT eni_id, vpc_id, subnet_id FROM cloud_traffic_interfaces "
                "WHERE eni_id = ANY(:e) ORDER BY last_seen"
            ),
            {"e": sorted(enis)},
        )
        vpc, subnet = {}, {}
        for r in rows:
            if r.vpc_id:
                vpc[r.eni_id] = r.vpc_id
            if r.subnet_id:
                subnet[r.eni_id] = r.subnet_id
    return vpc, subnet


async def ensure_exporters(
    rt: Any, cks: dict[str, nz.CloudKey], source_id: int, max_vpcs: int, now: datetime
) -> tuple[set[str], dict[str, int]]:
    """Cloud exporter pairs of the batch's cloud keys (at most `max_vpcs` `cloud_network` keys).
    Returns (allowed cloud keys, {ext_key: exporter id})."""
    unresolved = nz.unresolved_key(source_id)
    want = dict(cks)
    want.setdefault(unresolved, nz.CloudKey(unresolved, None, None, None))
    async with rt.sessionmaker() as s:
        existing = {
            r[0]
            for r in await s.execute(
                text("SELECT DISTINCT cloud_key FROM flow_exporters WHERE cloud_key = ANY(:k)"),
                {"k": sorted(want)},
            )
        }
        n_vpc = int(
            (
                await s.execute(
                    text(
                        "SELECT count(DISTINCT cloud_key) FROM flow_exporters "
                        "WHERE kind = 'cloud_network'"
                    )
                )
            ).scalar_one()
        )
        allowed = set(existing)
        for key in sorted(want):
            ck = want[key]
            if key in existing:
                continue
            if ck.vpc is not None:
                if n_vpc >= max_vpcs:
                    continue
                n_vpc += 1
            allowed.add(key)
            for action in ("accept", "reject"):
                await s.execute(
                    text(
                        "INSERT INTO flow_exporters (address, kind, provider, ext_key, "
                        "cloud_key, action, account_id, region, vpc_id, source_id, state, "
                        "protocols, sampling_seen, first_seen, last_seen) VALUES (NULL, :kind, "
                        "'aws', :ext, :ck, :act, :acct, :region, :vpc, :src, 'accepted', "
                        "ARRAY['vpc_flow_log'], 1, :now, :now) "
                        "ON CONFLICT (ext_key) WHERE ext_key IS NOT NULL DO NOTHING"
                    ),
                    {
                        "kind": "cloud_network" if ck.vpc else "cloud_unresolved",
                        "ext": f"{key}:{action}",
                        "ck": key,
                        "act": action,
                        "acct": ck.account if ck.vpc else None,
                        "region": ck.region if ck.vpc else None,
                        "vpc": ck.vpc,
                        "src": None if ck.vpc else source_id,
                        "now": now,
                    },
                )
        await s.commit()
        ids = {
            str(r.ext_key): int(r.id)
            for r in await s.execute(
                text("SELECT id, ext_key FROM flow_exporters WHERE cloud_key = ANY(:k)"),
                {"k": sorted(allowed)},
            )
        }
    return allowed, ids


async def ensure_interfaces(
    rt: Any,
    need: dict[tuple[str, str], dict[str, Any]],
    max_enis: int,
    now: datetime,
) -> tuple[dict[tuple[str, str], int], int]:
    """`if_index` per (cloud key, ENI): existing rows, new ones as `max + 1` under a lock of
    the accept exporter row of the cloud key (never reused). Returns (map, ENIs over the cap)."""
    out: dict[tuple[str, str], int] = {}
    over = 0
    by_ck: dict[str, dict[str, dict[str, Any]]] = {}
    for (ck, eni), info in need.items():
        by_ck.setdefault(ck, {})[eni] = info
    async with rt.sessionmaker() as s:
        for ck in sorted(by_ck):
            enis = by_ck[ck]
            await s.execute(
                text("SELECT id FROM flow_exporters WHERE ext_key = :e FOR UPDATE"),
                {"e": f"{ck}:accept"},
            )
            rows = {
                r.eni_id: int(r.if_index)
                for r in await s.execute(
                    text(
                        "SELECT eni_id, if_index FROM cloud_traffic_interfaces WHERE cloud_key = "
                        ":ck"
                    ),
                    {"ck": ck},
                )
            }
            top = max(rows.values(), default=0)
            count = len(rows)
            for eni in sorted(enis):
                info = enis[eni]
                if eni in rows:
                    out[(ck, eni)] = rows[eni]
                    await s.execute(
                        text(
                            "UPDATE cloud_traffic_interfaces SET last_seen = GREATEST(last_seen, "
                            ":now), "
                            "vpc_id = coalesce(:vpc, vpc_id), subnet_id = "
                            "coalesce(:sub, subnet_id), "
                            "instance_id = coalesce(:inst, instance_id), "
                            "resolved_by = coalesce(resolved_by, :how) "
                            "WHERE cloud_key = :ck AND eni_id = :eni"
                        ),
                        {
                            "now": now,
                            "vpc": info.get("vpc"),
                            "sub": info.get("subnet"),
                            "inst": info.get("instance"),
                            "how": info.get("resolved_by"),
                            "ck": ck,
                            "eni": eni,
                        },
                    )
                    continue
                if count >= max_enis:
                    over += 1
                    continue
                top += 1
                count += 1
                await s.execute(
                    text(
                        "INSERT INTO cloud_traffic_interfaces (cloud_key, eni_id, if_index, "
                        "vpc_id, "
                        "subnet_id, instance_id, account_id, region, resolved_by, first_seen, "
                        "last_seen) VALUES (:ck, :eni, :idx, :vpc, :sub, :inst, :acct, :region, "
                        ":how, :now, :now)"
                    ),
                    {
                        "ck": ck,
                        "eni": eni,
                        "idx": top,
                        "vpc": info.get("vpc"),
                        "sub": info.get("subnet"),
                        "inst": info.get("instance"),
                        "acct": info.get("account"),
                        "region": info.get("region"),
                        "how": info.get("resolved_by"),
                        "now": now,
                    },
                )
                out[(ck, eni)] = top
        await s.commit()
    return out, over


async def ensure_addresses(
    rt: Any,
    learned: dict[tuple[str, str], set[str]],
    cks: set[str],
    max_per_eni: int,
    now: datetime,
) -> dict[str, dict[str, str]]:
    """Upsert learned addresses (a reused address points at the ENI that used it last; at most
    `max_per_eni` per ENI, oldest dropped) and return `{cloud key: {ip: eni}}`."""
    async with rt.sessionmaker() as s:
        for (ck, eni), ips in sorted(learned.items()):
            for ip in sorted(ips):
                await s.execute(
                    text(
                        "INSERT INTO cloud_addresses (traffic_key, ip, interface_id, origin, "
                        "last_seen) VALUES (:ck, CAST(:ip AS inet), :eni, 'learned', :now) "
                        "ON CONFLICT (traffic_key, ip) WHERE origin <> 'inventory' DO UPDATE SET "
                        "interface_id = EXCLUDED.interface_id, last_seen = EXCLUDED.last_seen, "
                        "origin = CASE WHEN cloud_addresses.origin = 'lookup' AND "
                        "cloud_addresses.interface_id = EXCLUDED.interface_id THEN 'lookup' "
                        "ELSE 'learned' END"
                    ),
                    {"ck": ck, "ip": ip, "eni": eni, "now": now},
                )
            await s.execute(
                text(
                    "DELETE FROM cloud_addresses WHERE origin <> 'inventory' AND traffic_key = "
                    ":ck AND interface_id = :eni AND ip NOT IN (SELECT ip FROM cloud_addresses "
                    "WHERE origin <> 'inventory' AND traffic_key = :ck AND interface_id = :eni "
                    "ORDER BY last_seen DESC, ip LIMIT :n)"
                ),
                {"ck": ck, "eni": eni, "n": max_per_eni},
            )
        out: dict[str, dict[str, str]] = {}
        if cks:
            for r in await s.execute(
                text(
                    "SELECT traffic_key AS cloud_key, host(ip) AS ip, interface_id AS eni_id "
                    "FROM cloud_addresses WHERE origin <> 'inventory' AND traffic_key = ANY(:k)"
                ),
                {"k": sorted(cks)},
            ):
                out.setdefault(r.cloud_key, {})[r.ip] = r.eni_id
        await s.commit()
    return out


# ---------------------------------------------------------------- batch → flushes
async def prepare(
    rt: Any,
    src: dict[str, Any],
    records: list[RawRecord],
    *,
    cfg: dict[str, Any],
    default_account: str | None,
    flow_logs: dict[str, nz.FlowLogInfo],
    single: nz.FlowLogInfo | None,
    now: datetime,
    status_records: list[RawRecord] | None = None,
) -> Prepared:
    """Records of one batch → the `(exporter id, Flush)` rows of the phase-3 tables (dimension
    rows upserted on the way). Pure aggregation except for the dimension upserts.

    [1.10.0 search] With the source's `raw_store` ON (read at poll start) the batch also carries
    its record-store rows (`Prepared.raw`): the records and the NODATA / SKIPDATA
    `status_records` (never aggregated). With it OFF nothing below differs from before."""
    from netmon.aws.flowlogs import settings as fls
    from netmon.flows.services import ServiceMap

    p = Prepared()
    raw_on = bool(src.get("raw_store"))
    status_records = list(status_records or []) if raw_on else []
    if not records and not status_records:
        return p
    enis = {r.eni for r in records if r.eni}
    if status_records:
        enis |= {r.eni for r in status_records if r.eni}
    iface_vpc, iface_subnet = await iface_maps(rt, enis)
    items = nz.classify(
        records,
        source_id=src["id"],
        default_account=default_account,
        default_region=src["region"],
        flow_logs=flow_logs,
        iface_vpc=iface_vpc,
        iface_subnet=iface_subnet,
        single=single,
    )
    cks = {it.ck.cloud_key: it.ck for it in items}
    allowed, ids = await ensure_exporters(
        rt, cks, src["id"], fls.num(cfg, "cloud_traffic_max_vpcs"), now
    )
    p.counters["vpc_limit"] += nz.remap_unresolved(items, allowed, src["id"])
    p.cloud_keys = {it.ck.cloud_key for it in items}
    need: dict[tuple[str, str], dict[str, Any]] = {}
    for it in items:
        r = it.rec
        if not r.eni:
            continue
        key = (it.ck.cloud_key, r.eni)
        info = need.setdefault(key, {})
        info.setdefault("vpc", it.ck.vpc)
        info.setdefault("account", it.ck.account)
        info.setdefault("region", it.ck.region)
        info.setdefault("resolved_by", it.resolved_by)
        if it.subnet:
            info["subnet"] = it.subnet
        if r.instance:
            info["instance"] = r.instance
    ifx, over = await ensure_interfaces(
        rt, need, fls.num(cfg, "cloud_traffic_max_enis_per_vpc"), now
    )
    p.counters["eni_limit"] += over
    p.interfaces_seen = set(ifx)
    learned = nz.learn_addresses(nz.eni_pairs(items))
    addrs = await ensure_addresses(
        rt,
        learned,
        {it.ck.cloud_key for it in items},
        fls.num(cfg, "cloud_traffic_max_addresses_per_eni"),
        now,
    )
    minute_h = int(cfg.get("flow_minute_retention_hours", 48))
    raw_h = int(cfg.get("flow_raw_retention_hours", 24))
    now_ts = int(now.timestamp())
    min_minute = now_ts - (minute_h - 1) * 3600
    res = nz.to_flow_records(
        items, if_index=ifx, addresses=addrs, min_minute=min_minute, want_counted=raw_on
    )
    p.counters.update(res.counters)
    p.newest_end = res.newest_end
    agg = MinuteAggregator(
        top_apps=int(cfg.get("flow_top_apps", 100)),
        top_hosts=int(cfg.get("flow_top_hosts", 200)),
        top_conversations=int(cfg.get("flow_top_conversations", 500)),
        services=ServiceMap(overrides=cfg.get("flow_app_overrides") or []),
        max_keys=fls.num(cfg, "cloud_traffic_max_keys_per_batch"),
    )
    for ext, minutes in res.records.items():
        for minute, recs in minutes.items():
            agg.add(ext, minute, recs)
    p.counters["aggregation_overflow"] += agg.overflow
    conv_cut = now_ts - raw_h * 3600
    for f in agg.flush():
        eid = ids.get(f.exporter)
        if eid is None:  # cannot happen: every allowed key has its pair
            continue
        if f.minute < conv_cut and f.conv_rows:
            p.counters["conv_too_old"] += f.records
            f.conv_rows = []
        p.flushes.append((eid, f))
        p.exporter_records[eid] = p.exporter_records.get(eid, 0) + f.records
        p.hours.add(datetime.fromtimestamp(f.minute - f.minute % 3600, UTC))
    if raw_on:
        p.raw = await _raw_batch(
            rt,
            src,
            items,
            res.counted_ids,
            status_records,
            ids,
            ifx,
            addrs,
            cfg=cfg,
            default_account=default_account,
            flow_logs=flow_logs,
            single=single,
            iface_vpc=iface_vpc,
            iface_subnet=iface_subnet,
            now=now,
        )
    return p


async def _raw_batch(
    rt: Any,
    src: dict[str, Any],
    items: list[nz.Item],
    counted_ids: set[int],
    status_records: list[RawRecord],
    ids: dict[str, int],
    ifx: dict[tuple[str, str], int],
    addrs: dict[str, dict[str, str]],
    *,
    cfg: dict[str, Any],
    default_account: str | None,
    flow_logs: dict[str, nz.FlowLogInfo],
    single: nz.FlowLogInfo | None,
    iface_vpc: dict[str, str],
    iface_subnet: dict[str, str],
    now: datetime,
) -> Any:
    """[1.10.0 search] The batch's record-store rows. Status records create no dimension row:
    their exporter is their VPC's when it exists (else the source's unresolved exporter, which
    `ensure_exporters` always creates), their `if_index` the ENI's existing interface row."""
    from netmon.aws.flowlogs import rawstore

    st_items = nz.classify(
        status_records,
        source_id=src["id"],
        default_account=default_account,
        default_region=src["region"],
        flow_logs=flow_logs,
        iface_vpc=iface_vpc,
        iface_subnet=iface_subnet,
        single=single,
    )
    unresolved = nz.unresolved_key(src["id"])
    ex_ids = dict(ids)
    ifx_all = dict(ifx)
    if st_items:
        want = sorted(
            ({f"{it.ck.cloud_key}:accept" for it in st_items} | {f"{unresolved}:accept"})
            - set(ex_ids)
        )
        enis = sorted({it.rec.eni for it in st_items if it.rec.eni})
        cks = sorted({it.ck.cloud_key for it in st_items} | {unresolved})
        async with rt.sessionmaker() as s:
            if want:
                for r in await s.execute(
                    text("SELECT id, ext_key FROM flow_exporters WHERE ext_key = ANY(:k)"),
                    {"k": want},
                ):
                    ex_ids[str(r.ext_key)] = int(r.id)
            if enis:
                for r in await s.execute(
                    text(
                        "SELECT cloud_key, eni_id, if_index FROM cloud_traffic_interfaces WHERE "
                        "cloud_key = ANY(:c) AND eni_id = ANY(:e)"
                    ),
                    {"c": cks, "e": enis},
                ):
                    ifx_all.setdefault((str(r.cloud_key), str(r.eni_id)), int(r.if_index))
    batch = rawstore.RawBatch(
        source_id=src["id"],
        items=items + st_items,
        counted_ids=counted_ids,
        exporter_ids=ex_ids,
        unresolved_id=ex_ids.get(f"{unresolved}:accept", 0),
        if_index=ifx_all,
        addresses=addrs,
        cfg=cfg,
    )
    cutoff = now - timedelta(hours=rawstore.retention_h(cfg))
    await rawstore.ensure_partitions(rt, batch.days(cutoff))
    return batch


# ---------------------------------------------------------------- commits
async def _lock_source(s: Any, source_id: int) -> dict[str, Any]:
    row = await srcs.get_row(s, source_id, lock=True)
    if row is None:
        raise SourceGone()
    return row


async def _write_common(
    s: Any,
    row: dict[str, Any],
    prep: Prepared,
    delta: dict[str, int],
    now: datetime,
    extra_stats: dict[str, Any] | None = None,
) -> None:
    if prep.raw is not None:  # [1.10.0 search] raw rows: same transaction, own savepoint
        from netmon.aws.flowlogs import rawstore

        prep.raw_outcome = await rawstore.write(s, row, prep.raw, prep.raw.cfg, now)
        if prep.raw_outcome.raw is not None:
            extra_stats = {**(extra_stats or {}), "raw": prep.raw_outcome.raw}
    await storage.write_flushes(s, prep.flushes)
    for eid, n in sorted(prep.exporter_records.items()):
        await s.execute(
            text(
                "UPDATE flow_exporters SET records_total = records_total + :n, "
                "last_seen = GREATEST(last_seen, :now) WHERE id = :id"
            ),
            {"n": n, "now": now, "id": eid},
        )
    stats = srcs.merge_stats(row.get("stats") or {}, delta, now)
    if prep.cloud_keys:  # the source filter of the Flows views (`source_id`)
        stats["cloud_keys"] = sorted(set(stats.get("cloud_keys") or []) | prep.cloud_keys)[:100_000]
    if extra_stats:
        stats.update(extra_stats)
    hours = sorted(set(row.get("dirty_hours") or []) | prep.hours)
    await s.execute(
        text(
            "UPDATE cloud_traffic_sources SET stats = CAST(:st AS jsonb), "
            "dirty_hours = CAST(:dh AS timestamptz[]) WHERE id = :id"
        ),
        {"st": json.dumps(stats, default=str), "dh": hours, "id": row["id"]},
    )


async def commit_s3(
    rt: Any,
    source_id: int,
    prep: Prepared,
    objects: list[dict[str, Any]],
    delta: dict[str, int],
    now: datetime,
    *,
    fail_after_write: Any = None,
) -> None:
    """One transaction: aggregates + register rows + counters. A register row that already
    exists (a concurrent writer) → rollback and `Conflict(keys)`.

    `objects`: `{key, etag, size, key_time, state, reason, records, attempts, retry_at,
    prev_attempts}` — `prev_attempts` set when a `failed` row is being retried."""
    async with rt.sessionmaker() as s:
        row = await _lock_source(s, source_id)
        conflict: set[str] = set()
        for o in sorted(objects, key=lambda x: x["key"]):
            params = {
                "sid": source_id,
                "key": o["key"],
                "etag": o["etag"][:80],
                "size": o["size"],
                "kt": o["key_time"],
                "st": o["state"],
                "rs": o.get("reason"),
                "rec": o.get("records", 0),
                "att": o.get("attempts", 0),
                "ra": o.get("retry_at"),
                "now": now,
            }
            if o.get("prev_attempts") is not None:
                res = await s.execute(
                    text(
                        "UPDATE cloud_traffic_objects SET etag = :etag, size = :size, state = :st, "
                        "reason = :rs, records = :rec, attempts = :att, retry_at = :ra, "
                        "processed_at = :now WHERE source_id = :sid AND key = :key AND "
                        "state = 'failed' AND attempts = :pa RETURNING key"
                    ),
                    {**params, "pa": o["prev_attempts"]},
                )
            else:
                res = await s.execute(
                    text(
                        "INSERT INTO cloud_traffic_objects (source_id, key, etag, size, key_time, "
                        "state, reason, records, attempts, retry_at, processed_at) VALUES "
                        "(:sid, :key, :etag, :size, :kt, :st, :rs, :rec, :att, :ra, :now) "
                        "ON CONFLICT (source_id, key) DO NOTHING RETURNING key"
                    ),
                    params,
                )
            if res.first() is None:
                conflict.add(o["key"])
        if conflict:
            await s.rollback()
            raise Conflict(conflict)
        await _write_common(s, row, prep, delta, now)
        if fail_after_write is not None:  # tests: a crash between the writes and the commit
            await fail_after_write()
        await s.commit()


async def commit_cwl(
    rt: Any,
    source_id: int,
    prep: Prepared,
    expect: dict[str, Any],
    new_cursor: dict[str, Any],
    tail_rows: list[tuple[int, int]],
    delta: dict[str, int],
    now: datetime,
    *,
    final: bool,
    tail_ms: int,
    tail_max: int,
    fail_after_write: Any = None,
) -> int:
    """One slice: aggregates + tail rows + the new cursor (`scan_from`; after the last slice
    `c_prev = c_cur`, `c_cur = null` and the tail pruned). The stored cursor must still be
    `expect` (else `Conflict`). Returns the tail rows dropped by the cap (`tail_overflow`)."""
    from netmon.aws.flowlogs import cursor as cur

    async with rt.sessionmaker() as s:
        row = await _lock_source(s, source_id)
        stored = row.get("cursor") or {}
        keys = ("log_group", "stream_prefix", "c_prev", "c_cur", "scan_from")
        if any(stored.get(k) != expect.get(k) for k in keys):
            await s.rollback()
            raise Conflict()
        if tail_rows:
            await s.execute(
                text(
                    "INSERT INTO cloud_traffic_tail (source_id, event_hash, ingestion_ms) "
                    "SELECT :sid, h, i FROM unnest(CAST(:h AS bigint[]), CAST(:i AS bigint[])) "
                    "AS t(h, i) ON CONFLICT (source_id, event_hash) DO NOTHING"
                ),
                {"sid": source_id, "h": [h for h, _ in tail_rows], "i": [i for _, i in tail_rows]},
            )
        dropped = 0
        if final:
            await s.execute(
                text(
                    "DELETE FROM cloud_traffic_tail WHERE source_id = :sid AND ingestion_ms <= :c"
                ),
                {"sid": source_id, "c": cur.prune_below(new_cursor, tail_ms)},
            )
        n = int(
            (
                await s.execute(
                    text("SELECT count(*) FROM cloud_traffic_tail WHERE source_id = :sid"),
                    {"sid": source_id},
                )
            ).scalar_one()
        )
        if n > tail_max:
            res = await s.execute(
                text(
                    "DELETE FROM cloud_traffic_tail WHERE source_id = :sid AND event_hash IN "
                    "(SELECT event_hash FROM cloud_traffic_tail WHERE source_id = :sid "
                    "ORDER BY ingestion_ms, event_hash LIMIT :n)"
                ),
                {"sid": source_id, "n": n - tail_max},
            )
            dropped = res.rowcount or 0
        if dropped:
            delta = {**delta, "tail_overflow": delta.get("tail_overflow", 0) + dropped}
        await s.execute(
            text("UPDATE cloud_traffic_sources SET cursor = CAST(:c AS jsonb) WHERE id = :id"),
            {"c": json.dumps(new_cursor), "id": source_id},
        )
        await _write_common(s, row, prep, delta, now)
        if fail_after_write is not None:
            await fail_after_write()
        await s.commit()
    return dropped


async def set_cursor(
    rt: Any, source_id: int, expect: dict[str, Any] | None, new: dict[str, Any]
) -> None:
    """Persist a cursor change that carries no data (a new poll's `c_cur` / `scan_from`)."""
    async with rt.sessionmaker() as s:
        row = await _lock_source(s, source_id)
        if expect is not None and (row.get("cursor") or {}) != expect:
            await s.rollback()
            raise Conflict()
        await s.execute(
            text("UPDATE cloud_traffic_sources SET cursor = CAST(:c AS jsonb) WHERE id = :id"),
            {"c": json.dumps(new), "id": source_id},
        )
        await s.commit()


async def finish_poll(
    rt: Any,
    source_id: int,
    delta: dict[str, int],
    now: datetime,
    *,
    gauges: dict[str, Any],
    health: str,
    reasons: list[str],
    cursor: dict[str, Any] | None = None,
    detected: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """The end of a poll: counters without data, gauges, health (and the S3 listing state).
    Returns the row before the change (None: source gone)."""
    async with rt.sessionmaker() as s:
        row = await srcs.get_row(s, source_id, lock=True)
        if row is None:
            return None
        stats = srcs.merge_stats(row.get("stats") or {}, delta, now)
        stats.update({k: v for k, v in gauges.items()})
        sets = ["stats = CAST(:st AS jsonb)", "health = :h", "health_reasons = CAST(:r AS text[])"]
        params: dict[str, Any] = {
            "st": json.dumps(stats, default=str),
            "h": health,
            "r": reasons,
            "id": source_id,
        }
        if cursor is not None:
            sets.append("cursor = CAST(:c AS jsonb)")
            params["c"] = json.dumps(cursor, default=str)
        if detected is not None:
            sets.append("detected = CAST(:d AS jsonb)")
            params["d"] = json.dumps(detected, default=str)
        await s.execute(
            text(f"UPDATE cloud_traffic_sources SET {', '.join(sets)} WHERE id = :id"),  # noqa: S608
            params,
        )
        await s.commit()
    return row


def utc(ts: int) -> datetime:
    return datetime.fromtimestamp(ts, UTC)


def hours_before(now: datetime, h: int) -> datetime:
    return now.replace(minute=0, second=0, microsecond=0) - timedelta(hours=h)
