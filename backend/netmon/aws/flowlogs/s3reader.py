"""[1.10.0] part 2: one S3 poll (architecture § 15.2.5): partitions → listing → register diff →
streamed read (gunzip in a worker thread) → batch commit.

The register decides what is new (never the listing strategy); an object enters a batch only
when it was read completely; the batch's register rows are committed with its aggregates."""

from __future__ import annotations

import asyncio
import logging
import zlib
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import text

from netmon.aws.errors import AssistantError
from netmon.aws.flowlogs import commit as cm
from netmon.aws.flowlogs import fields as flf
from netmon.aws.flowlogs import layout as lay
from netmon.aws.flowlogs import normalize as nz
from netmon.aws.flowlogs import settings as fls
from netmon.aws.flowlogs.parse import (
    PARSE_ERRORS,
    Parser,
    RawRecord,
    parse_header,
)
from netmon.aws.flowlogs.s3api import S3Api, S3Object
from netmon.services.serialize import iso

log = logging.getLogger("netmon.aws.flowlogs")

CHUNK = 1024 * 1024
RETRY_BASE = timedelta(minutes=5)
NO_RETRY = ("too_large", "format_unusable", "unsupported_format")
MAX_LOGGED_LINE_ERRORS = 3


# ---------------------------------------------------------------- object decoding
class ObjectTooLarge(Exception):
    pass


class ObjectDecoder:
    """Streamed gunzip + line parser of one object (runs in a worker thread, chunk by chunk;
    never the whole object in memory, the decompressed output capped)."""

    def __init__(
        self,
        max_out: int,
        *,
        gzip: bool = True,
        source_id: int = 0,
        key: str = "",
        keep_status: bool = False,
    ) -> None:
        self.max_out = max_out
        self.gzip = gzip
        self.z = zlib.decompressobj(47) if gzip else None
        self.out_bytes = 0
        self.buf = b""
        self.header: list[str] | None = None
        self.parser: Parser | None = None
        self.records: list[RawRecord] = []
        self.status_records: list[RawRecord] = []  # [1.10.0 search] NODATA / SKIPDATA lines
        self.keep_status = keep_status
        self.counts: Counter[str] = Counter()
        self.lines = 0
        self.unusable = False
        self.source_id = source_id
        self.key = key
        self.logged = 0
        self.fed = False

    def feed(self, chunk: bytes) -> None:
        if not self.gzip:
            self._text(chunk)
            return
        data = chunk
        while data:
            assert self.z is not None
            self.fed = True
            out = self.z.decompress(data, CHUNK)
            self._text(out)
            data = self.z.unconsumed_tail
            if self.z.eof:
                rest = self.z.unused_data
                self.z = zlib.decompressobj(47)  # a further gzip member
                self.fed = False
                data = rest + data
                if not rest and not data:
                    break

    def _text(self, out: bytes) -> None:
        if not out:
            return
        self.out_bytes += len(out)
        if self.out_bytes > self.max_out:
            raise ObjectTooLarge()
        self.buf += out
        if b"\n" not in self.buf:
            return
        *lines, self.buf = self.buf.split(b"\n")
        for ln in lines:
            self._line(ln)

    def _line(self, raw: bytes) -> None:
        line = raw.decode("utf-8", "replace").strip()
        if not line:
            return
        if self.header is None:
            self.header = parse_header(line)
            if flf.unusable(self.header):
                self.unusable = True
            self.parser = Parser(self.header, keep_status=self.keep_status)
            return
        if self.unusable:
            return
        self.lines += 1
        assert self.parser is not None
        r = self.parser.parse(line)
        if isinstance(r, str):
            self.counts[r] += 1
            if r == PARSE_ERRORS and self.logged < MAX_LOGGED_LINE_ERRORS:
                self.logged += 1
                log.warning(
                    "Flow-log source %s: unparseable line %d in %s",
                    self.source_id,
                    self.lines + 1,
                    self.key,
                )
            return
        if r.status is not None:  # counted exactly as before; kept for the record store only
            self.counts[r.status] += 1
            self.status_records.append(r)
            return
        self.records.append(r)

    def finish(self) -> None:
        if self.gzip and self.z is not None:
            try:
                tail = self.z.flush()
            except zlib.error:
                tail = b""
            self._text(tail)
            if self.fed and not self.z.eof:
                raise zlib.error("truncated gzip stream")
        if self.buf:
            self._line(self.buf)
            self.buf = b""


@dataclass
class ReadResult:
    obj: S3Object
    info: lay.KeyInfo
    records: list[RawRecord] = field(default_factory=list)
    status_records: list[RawRecord] = field(default_factory=list)
    counts: Counter[str] = field(default_factory=Counter)
    header: list[str] | None = None
    error: str | None = None  # flowlog_object_reason of a failed read
    error_code: str | None = None
    prev_attempts: int | None = None


async def read_object(
    api: S3Api,
    obj: S3Object,
    info: lay.KeyInfo,
    *,
    max_out: int,
    source_id: int,
    keep_status: bool = False,
) -> ReadResult:
    res = ReadResult(obj, info)
    dec = ObjectDecoder(max_out, source_id=source_id, key=obj.key, keep_status=keep_status)
    try:
        resp = await api.get_object(obj.key)
    except AssistantError as err:
        res.error, res.error_code = "aws_error", err.code
        return res
    try:
        async for chunk in resp.aiter_raw(CHUNK):
            await asyncio.to_thread(dec.feed, chunk)
        await asyncio.to_thread(dec.finish)
    except ObjectTooLarge:
        res.error = "too_large"
        return res
    except zlib.error:
        res.error = "gzip_error"
        return res
    except Exception as exc:  # noqa: BLE001 - network error mid-body, idle timeout
        res.error, res.error_code = "read_error", type(exc).__name__
        return res
    finally:
        await resp.aclose()
    if dec.header is None:
        res.error = "read_error"  # an empty object: AWS always writes the header line
        return res
    res.header = dec.header
    if dec.unusable:
        res.error = "format_unusable"
        return res
    for r in (*dec.records, *dec.status_records):
        r.account = r.account or info.account
        r.region = r.region or info.region
        r.flow_log = info.flow_log_id
    res.records = dec.records
    res.status_records = dec.status_records
    res.counts = dec.counts
    return res


# ---------------------------------------------------------------- poll
@dataclass
class PollState:
    counters: Counter[str] = field(default_factory=Counter)  # not yet committed (finish_poll)
    committed: Counter[str] = field(default_factory=Counter)  # committed with a batch
    errors: list[str] = field(default_factory=list)
    newest_object: datetime | None = None
    newest_end: int | None = None
    objects: int = 0
    records: int = 0
    pages: int = 0
    deferred: bool = False
    detected: dict[str, Any] = field(default_factory=dict)
    cursor: dict[str, Any] = field(default_factory=dict)


async def _register(rt: Any, source_id: int, keys: list[str]) -> dict[str, dict[str, Any]]:
    if not keys:
        return {}
    async with rt.sessionmaker() as s:
        rows = await s.execute(
            text(
                "SELECT key, etag, state, reason, attempts, retry_at, key_time FROM "
                "cloud_traffic_objects WHERE source_id = :sid AND key = ANY(:k)"
            ),
            {"sid": source_id, "k": keys},
        )
        return {r.key: dict(r._mapping) for r in rows}


async def _newest_per_flow_log(rt: Any, source_id: int, partition: str) -> dict[str, datetime]:
    async with rt.sessionmaker() as s:
        rows = await s.execute(
            text(
                "SELECT key, key_time FROM cloud_traffic_objects WHERE source_id = :sid AND "
                "key LIKE :p ESCAPE '\\'"
            ),
            {
                "sid": source_id,
                "p": partition.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%",
            },
        )
        out: dict[str, datetime] = {}
        for r in rows:
            f = lay.parse_file_name(r.key[len(partition) :])
            if f is None:
                continue
            fl = f[2]
            if fl not in out or r.key_time > out[fl]:
                out[fl] = r.key_time
        return out


class S3Poll:
    def __init__(
        self, svc: Any, src: dict[str, Any], api: S3Api, cfg: dict[str, Any], now: datetime
    ) -> None:
        self.svc = svc
        self.rt = svc.rt
        self.src = src
        self.api = api
        self.cfg = cfg
        self.now = now
        self.st = PollState()
        self.st.cursor = dict(src.get("cursor") or {})
        self.st.detected = dict(src.get("detected") or {})
        self.max_pages = fls.num(cfg, "cloud_traffic_max_list_pages")

    # ------------------------------------------------------------ discovery
    async def _page(self, prefix: str, **kw: Any) -> Any:
        if self.st.pages >= self.max_pages:
            self.st.deferred = True
            return None
        self.st.pages += 1
        return await self.api.list_page(prefix, **kw)

    async def discover(
        self, force: bool
    ) -> tuple[str | None, list[str], list[tuple[str, str]], bool | None]:
        """(layout, accounts, [(account, region)], hourly) — from the source / `detected`,
        re-listed at the first poll and every `cloud_traffic_discovery_min`."""
        src, det = self.src, self.st.detected
        prefix = src.get("prefix") or ""
        layout = src["layout"] if src["layout"] != "auto" else det.get("layout")
        accounts = list(src.get("log_accounts") or []) or list(det.get("accounts") or [])
        pairs = [tuple(p) for p in det.get("pairs") or []]
        hourly = src.get("hourly") if src.get("hourly") is not None else det.get("hourly")
        if force or not layout or not accounts or not pairs:
            page = await self._page(prefix + lay.AWSLOGS, delimiter="/")
            if page is None:
                return layout, accounts, [p for p in pairs if len(p) == 2], hourly  # type: ignore[misc]
            found_layout, found = lay.accounts_from_prefixes(prefix, page.prefixes)
            layout = layout if src["layout"] != "auto" else (found_layout or layout)
            if not src.get("log_accounts"):
                accounts = found
            hive = layout == "hive"
            pairs = []
            for a in accounts:
                if src.get("log_regions"):
                    pairs += [(a, r) for r in src["log_regions"]]
                    continue
                base = lay.account_prefix(prefix, a, hive)
                pg = await self._page(base, delimiter="/")
                if pg is None:
                    break
                pairs += [(a, r) for r in lay.regions_from_prefixes(base, pg.prefixes, hive)]
            if src.get("hourly") is None and pairs and layout:
                a, r = pairs[0]
                # today's UTC day partition first, then yesterday's: right after midnight UTC
                # today's is still empty while the newest objects sit in yesterday's
                for back in (0, 1):
                    t = self.now - timedelta(days=back)
                    day = lay.partition_prefix(prefix, a, r, t, hive=hive, hourly=False)
                    pg = await self._page(day, delimiter="/")
                    if pg is None:
                        break
                    h = lay.hourly_from_listing(day, pg.prefixes, [o.key for o in pg.objects])
                    if h is not None:
                        hourly = h
                        break
            det.update(
                layout=layout,
                accounts=accounts,
                pairs=[list(p) for p in pairs],
                regions=sorted({r for _, r in pairs}),
                hourly=hourly,
                at=iso(self.now),
            )
            self.st.cursor["discovered_at"] = iso(self.now)
        if src.get("log_regions"):
            pairs = [p for p in pairs if p[1] in src["log_regions"]] or [
                (a, r) for a in accounts for r in src["log_regions"]
            ]
        return layout, accounts, pairs, hourly  # type: ignore[return-value]

    def _discovery_due(self) -> bool:
        at = self.st.cursor.get("discovered_at")
        if not at or self.src["id"] not in self.svc.discovered:
            return True
        try:
            t = datetime.fromisoformat(str(at).replace("Z", "+00:00"))
        except ValueError:
            return True
        return self.now - t >= timedelta(minutes=fls.num(self.cfg, "cloud_traffic_discovery_min"))

    # ------------------------------------------------------------ listing
    async def list_partition(
        self, part: str, full: bool, account: str, region: str
    ) -> list[S3Object]:
        out: list[S3Object] = []
        if full:
            token = None
            pages = 0
            while True:
                page = await self._page(part, token=token)
                if page is None:
                    break
                pages += 1
                out += page.objects
                if not page.truncated or not page.token:
                    break
                token = page.token
            parts = self.st.cursor.setdefault("partitions", {})
            parts[part] = {"full_pages": pages, "listed_at": iso(self.now)}
            return out
        for fl, newest in sorted(
            (await _newest_per_flow_log(self.rt, self.src["id"], part)).items()
        ):
            want = lay.flow_log_key_prefix(part, account, region, fl)
            start = lay.synthetic_start_after(part, account, region, fl, newest)
            token = None
            while True:
                page = await self._page(
                    part, start_after=start if token is None else None, token=token
                )
                if page is None:
                    break
                mine = [o for o in page.objects if o.key.startswith(want)]
                out += mine
                if len(mine) < len(page.objects) or not page.truncated or not page.token:
                    break
                token = page.token
        return out

    # ------------------------------------------------------------ run
    async def run(self) -> PollState:
        src, st = self.src, self.st
        prefix = src.get("prefix") or ""
        force = self._discovery_due()
        layout, _accounts, pairs, hourly = await self.discover(force)
        if force:
            self.svc.discovered.add(src["id"])
        if not layout or not pairs:
            st.counters["deferred_pages"] += int(st.deferred)
            return st
        hive = layout == "hive"
        lookback = int(src["lookback_h"])
        parts: list[tuple[str, str, str]] = []
        for a, r in pairs:
            for t in lay.partition_times(self.now, lookback, bool(hourly)):
                parts.append(
                    (
                        t.isoformat(),
                        lay.partition_prefix(prefix, a, r, t, hive=hive, hourly=bool(hourly)),
                        f"{a}|{r}",
                    )
                )
        parts.sort()
        cap = fls.num(self.cfg, "cloud_traffic_max_partitions")
        if len(parts) > cap:
            st.counters["deferred_partitions"] += len(parts) - cap
            await self.svc.limit_hit(
                src,
                "cloud_traffic_max_partitions",
                cap,
                f"listed only the newest {cap} of {len(parts)} partitions",
            )
            parts = parts[-cap:]
        threshold = fls.num(self.cfg, "cloud_traffic_full_list_pages")
        known = self.st.cursor.get("partitions") or {}
        listed: list[tuple[S3Object, lay.KeyInfo]] = []
        seen_parts = set()
        for _, part, ar in parts:
            seen_parts.add(part)
            a, r = ar.split("|")
            prev = known.get(part)
            fresh = (src["id"], part) not in self.svc.partitions_seen
            full = force or fresh or prev is None or int(prev.get("full_pages") or 0) <= threshold
            objs = await self.list_partition(part, full, a, r)
            if full:
                self.svc.partitions_seen.add((src["id"], part))
            for o in objs:
                info = lay.parse_key(o.key, prefix)
                if info is None:
                    if (src["id"], o.key) not in self.svc.foreign_seen:
                        self.svc.foreign_seen.add((src["id"], o.key))
                        st.counters["foreign_keys"] += 1
                    continue
                listed.append((o, info))
            if st.deferred:
                break
        self.st.cursor["partitions"] = {
            p: v for p, v in (self.st.cursor.get("partitions") or {}).items() if p in seen_parts
        }
        if st.deferred:
            st.counters["deferred_pages"] += 1
            await self.svc.limit_hit(
                src,
                "cloud_traffic_max_list_pages",
                self.max_pages,
                "reached the list pages per poll; the rest is listed next poll",
            )
        await self.process(listed)
        return st

    async def process(self, listed: list[tuple[S3Object, lay.KeyInfo]]) -> None:
        src, st, cfg = self.src, self.st, self.cfg
        sid = src["id"]
        reg = await _register(self.rt, sid, [o.key for o, _ in listed])
        retry_max = fls.num(cfg, "cloud_traffic_retry_failed")
        lookback_cut = self.now - timedelta(hours=int(src["lookback_h"]))
        max_obj = fls.num(cfg, "cloud_traffic_max_object_mb") * 1024 * 1024
        accts, fls_ids = set(src.get("log_accounts") or []), set(src.get("flow_log_ids") or [])
        todo: list[tuple[S3Object, lay.KeyInfo, int | None]] = []
        marks: list[dict[str, Any]] = []
        for o, info in listed:
            if accts and info.account not in accts:
                continue
            if fls_ids and info.flow_log_id not in fls_ids:
                continue
            if st.newest_object is None or info.key_time > st.newest_object:
                st.newest_object = info.key_time
            r = reg.get(o.key)
            prev = None
            if r is not None:
                if r["state"] == "done" and r["etag"] != o.etag[:80]:
                    if (sid, o.key, o.etag) not in self.svc.changed_seen:
                        self.svc.changed_seen.add((sid, o.key, o.etag))
                        st.counters["changed_after_read"] += 1
                    continue
                if r["state"] != "failed" or r["reason"] in NO_RETRY:
                    continue
                if int(r["attempts"]) >= retry_max or (r["retry_at"] and r["retry_at"] > self.now):
                    continue
                prev = int(r["attempts"])
            base = {
                "key": o.key,
                "etag": o.etag,
                "size": o.size,
                "key_time": info.key_time,
                "records": 0,
                "retry_at": None,
                "prev_attempts": prev,
            }
            if info.key_time < lookback_cut and prev is None:
                st.counters["skipped_old"] += 1
                marks.append({**base, "state": "skipped", "reason": "too_old", "attempts": 0})
                continue
            if info.parquet:
                st.counters["unsupported_format"] += 1
                marks.append(
                    {**base, "state": "skipped", "reason": "unsupported_format", "attempts": 0}
                )
                continue
            if o.size > max_obj:
                st.counters["too_large"] += 1
                st.counters["failed_objects"] += 1
                marks.append(
                    {**base, "state": "failed", "reason": "too_large", "attempts": (prev or 0) + 1}
                )
                await self.svc.limit_hit(
                    src,
                    "cloud_traffic_max_object_mb",
                    fls.num(cfg, "cloud_traffic_max_object_mb"),
                    f"object {o.key} is larger than the limit",
                )
                continue
            todo.append((o, info, prev))
        if st.counters["skipped_old"]:
            await self.svc.limit_hit(
                src,
                "lookback_h",
                int(src["lookback_h"]),
                f"skipped {st.counters['skipped_old']} objects older than its lookback "
                f"({src['lookback_h']} h); raise the lookback or cloud_traffic_max_records_s",
            )
        if marks:
            await self._commit([], marks)
        todo.sort(key=lambda x: (x[1].key_time, x[0].key))
        await self.read_all(todo)

    async def read_all(self, todo: list[tuple[S3Object, lay.KeyInfo, int | None]]) -> None:
        src, st, cfg = self.src, self.st, self.cfg
        batch_records = fls.num(cfg, "cloud_traffic_batch_records")
        batch_objects = fls.num(cfg, "cloud_traffic_batch_objects")
        max_out = fls.num(cfg, "cloud_traffic_max_decompressed_mb") * 1024 * 1024
        per_source = asyncio.Semaphore(
            max(1, fls.num(cfg, "cloud_traffic_max_concurrent_reads") // 2)
        )
        budget = int(src["max_records_per_poll"])
        keep_status = bool(src.get("raw_store"))  # [1.10.0 search] read at poll start

        async def one(o: S3Object, info: lay.KeyInfo, prev: int | None) -> ReadResult:
            async with per_source, self.svc.read_slots():
                r = await read_object(
                    self.api,
                    o,
                    info,
                    max_out=max_out,
                    source_id=src["id"],
                    keep_status=keep_status,
                )
                r.prev_attempts = prev
                return r

        batch: list[ReadResult] = []
        n_batch = 0
        i = 0
        width = max(1, fls.num(cfg, "cloud_traffic_max_concurrent_reads"))
        while i < len(todo):
            if st.records >= budget:
                st.counters["deferred_polls"] += 1
                break
            group = todo[i : i + width]
            i += len(group)
            for res in await asyncio.gather(*(one(*t) for t in group)):
                if res.error is None:
                    await self.svc.take_records(len(res.records))
                batch.append(res)
                n_batch += len(res.records)
                st.records += len(res.records)
                if n_batch >= batch_records or len(batch) >= batch_objects:
                    await self._commit_reads(batch)
                    batch, n_batch = [], 0
        if batch:
            await self._commit_reads(batch)

    async def _commit_reads(self, batch: list[ReadResult]) -> None:
        st, src, cfg = self.st, self.src, self.cfg
        marks, records, status_records = [], [], []
        delta: Counter[str] = Counter()
        retry_max = fls.num(cfg, "cloud_traffic_retry_failed")
        for r in batch:
            base = {
                "key": r.obj.key,
                "etag": r.obj.etag,
                "size": r.obj.size,
                "key_time": r.info.key_time,
                "prev_attempts": r.prev_attempts,
            }
            if r.error is not None:
                attempts = (r.prev_attempts or 0) + 1
                no_retry = r.error in NO_RETRY or attempts >= retry_max
                delta["failed_objects"] += 1
                if r.error == "too_large":
                    delta["too_large"] += 1
                    await self.svc.limit_hit(
                        src,
                        "cloud_traffic_max_decompressed_mb",
                        fls.num(cfg, "cloud_traffic_max_decompressed_mb"),
                        f"object {r.obj.key} decompresses beyond the limit",
                    )
                if r.error != "too_large":  # too_large: its limit:<setting> reason says why
                    # why the object was not read: the AWS error code (aws_kms_denied, …) or
                    # the register reason (gzip_error, read_error, format_unusable) — shown
                    # as the health reason failed_objects:<code> (§ 15.2.11)
                    st.errors.append(
                        r.error_code if r.error == "aws_error" and r.error_code else r.error
                    )
                marks.append(
                    {
                        **base,
                        "state": "failed",
                        "reason": r.error,
                        "records": 0,
                        "attempts": attempts,
                        "retry_at": None if no_retry else self.now + RETRY_BASE * attempts,
                    }
                )
                continue
            mismatch = self.svc.format_mismatch(src, r.info.flow_log_id, r.header)
            if mismatch:
                st.detected["format_mismatch"] = True
            if r.header:
                st.detected["fields"] = r.header
                st.detected["field_source"] = "header"
            delta.update(r.counts)
            delta["objects"] += 1
            delta["records"] += len(r.records)
            delta["bytes"] += sum(x.nbytes for x in r.records)
            records += r.records
            status_records += r.status_records
            marks.append(
                {
                    **base,
                    "state": "done",
                    "reason": None,
                    "records": len(r.records),
                    "attempts": (r.prev_attempts or 0) + 1,
                    "retry_at": None,
                }
            )
        flow_logs = self.svc.flow_log_infos(src, st.detected)
        prep = await cm.prepare(
            self.rt,
            src,
            records,
            cfg=cfg,
            default_account=src.get("bucket_owner"),
            flow_logs=flow_logs,
            single=None,
            now=self.now,
            status_records=status_records,
        )
        delta.update(prep.counters)
        await self.svc.report_prep(self.src, prep.counters)
        if prep.newest_end and (st.newest_end is None or prep.newest_end > st.newest_end):
            st.newest_end = prep.newest_end
        try:
            await cm.commit_s3(
                self.rt,
                src["id"],
                prep,
                marks,
                dict(delta),
                self.now,
                fail_after_write=self.svc.fail_after_write,
            )
        except cm.Conflict as c:
            # a concurrent writer registered some of these objects: retry without them
            keep = [r for r in batch if r.obj.key not in c.keys]
            log.warning(
                "Flow-log source %s: %d objects registered concurrently; retrying the "
                "batch without them",
                src["id"],
                len(c.keys),
            )
            if keep and len(keep) < len(batch):
                await self._commit_reads(keep)
            return
        st.objects += delta["objects"]
        st.committed.update(delta)
        await self.svc.report_raw(src, prep.raw_outcome)

    async def _commit(self, prep_records: list[RawRecord], marks: list[dict[str, Any]]) -> None:
        """Register rows without aggregates (`skipped`, `failed` before reading)."""
        try:
            await cm.commit_s3(self.rt, self.src["id"], cm.Prepared(), marks, {}, self.now)
        except cm.Conflict as c:
            rest = [m for m in marks if m["key"] not in c.keys]
            if rest and len(rest) < len(marks):
                await self._commit(prep_records, rest)


def flow_log_infos(detected: dict[str, Any]) -> dict[str, nz.FlowLogInfo]:
    return {
        f["id"]: nz.FlowLogInfo(f["id"], f.get("resource_id") or "", f.get("level") or "other")
        for f in detected.get("flow_logs") or []
        if isinstance(f, dict) and f.get("id")
    }
