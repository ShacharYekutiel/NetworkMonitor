"""[1.10.0] part 2: `rt.flowlogs`, the VPC Flow Logs collector (architecture § 15.2.2 / § 15.2.11).

A feature component for `cloud_traffic`: while ON, one poll task per enabled source at a time
(never overlapping), a global record budget (token bucket, burst 2×) and read semaphore, and a
maintenance pass every 5 minutes (register / tail / interface retention, dirty-hour refresh).
While OFF nothing runs and no AWS request is made; a poll in flight is cancelled at its next
await point (an uncommitted batch is simply discarded)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections import deque
from collections.abc import AsyncIterator
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from sqlalchemy import text

from netmon.aws import connections as conns
from netmon.aws import transport as tp
from netmon.aws.errors import AssistantError, make
from netmon.aws.flowlogs import commit as cm
from netmon.aws.flowlogs import fields as flf
from netmon.aws.flowlogs import normalize as nz
from netmon.aws.flowlogs import settings as fls
from netmon.aws.flowlogs import sources as srcs
from netmon.aws.flowlogs.client import AwsCaller
from netmon.services.serialize import iso

if TYPE_CHECKING:
    from netmon.runtime import Runtime

log = logging.getLogger("netmon.aws.flowlogs")

TICK_S = 5.0
MAINTENANCE_S = 300.0
MAX_BACKOFF_S = 1800.0
RATE_WINDOW_S = 300.0
REGISTER_KEEP_H = 48
MAX_FAILED_CODES = 8  # distinct failed_objects:<code> health reasons kept per source
CAGG_POLICY_H = 6
FALLBACK_ROLLUP_H = 3


class FlowLogCollector:
    features = ("cloud_traffic",)

    def __init__(self, rt: Runtime) -> None:
        self.rt = rt
        self.on = False
        self.cfg: dict[str, Any] = fls.values_of({})
        self._loop_task: asyncio.Task[Any] | None = None
        self.running: dict[int, asyncio.Task[Any]] = {}
        self.due: dict[int, float] = {}
        self.fails: dict[int, int] = {}
        self.reported: set[tuple[Any, ...]] = set()
        self.discovered: set[int] = set()
        self.partitions_seen: set[tuple[int, str]] = set()
        self.foreign_seen: set[tuple[int, str]] = set()
        self.changed_seen: set[tuple[int, str, str]] = set()
        self.limits_hit: dict[int, set[str]] = {}
        self.http: dict[tuple[Any, ...], Any] = {}
        self._slots = asyncio.Semaphore(fls.num(self.cfg, "cloud_traffic_max_concurrent_reads"))
        self._tokens = 0.0
        self._stamp = time.monotonic()
        self.window: deque[tuple[float, int]] = deque(maxlen=512)
        self.last_maintenance = 0.0
        self.fail_after_write: Any = None  # tests: crash between the writes and the commit
        self.autopoll = True  # tests: False = only `poll_source` calls poll (no scheduler polls)

    # ------------------------------------------------------------ component
    async def start(self, snapshot: dict[str, bool]) -> None:
        if snapshot.get("cloud_traffic"):
            await self._start()

    async def feature_changed(self, name: str, on: bool) -> None:
        if on and not self.on:
            await self._start()
        elif not on and self.on:
            await self._stop()

    async def stop(self) -> None:
        await self._stop()

    async def _start(self) -> None:
        await self.reload()
        self.on = True
        self._loop_task = asyncio.ensure_future(self._loop())

    async def _stop(self) -> None:
        self.on = False
        tasks = [t for t in (self._loop_task, *self.running.values()) if t is not None]
        for t in tasks:
            t.cancel()
        for t in tasks:
            with contextlib.suppress(BaseException):
                await t
        self._loop_task = None
        self.running.clear()
        aws = getattr(self.rt, "aws", None)
        if aws is not None:  # feature OFF: no flow-log consumer stays listed on a connection
            aws.forget_consumers("flowlog:")
        for http in list(self.http.values()):
            with contextlib.suppress(Exception):
                await http.aclose()
        self.http.clear()

    def reset_state(self) -> None:
        """Tests: forget the per-process memory."""
        for s in (
            self.discovered,
            self.partitions_seen,
            self.foreign_seen,
            self.changed_seen,
            self.reported,
        ):
            s.clear()
        self.due.clear()
        self.fails.clear()
        self.limits_hit.clear()
        self.window.clear()

    async def reload(self) -> None:
        try:
            async with self.rt.sessionmaker() as s:
                self.configure(await fls.load(s))
        except Exception:  # noqa: BLE001
            log.exception("Loading the flow-log settings failed")

    def configure(self, values: dict[str, Any]) -> None:
        old = fls.num(self.cfg, "cloud_traffic_max_concurrent_reads")
        self.cfg = {**self.cfg, **values}
        new = fls.num(self.cfg, "cloud_traffic_max_concurrent_reads")
        if new != old:
            self._slots = asyncio.Semaphore(new)

    # ------------------------------------------------------------ budget / slots
    @contextlib.asynccontextmanager
    async def read_slots(self) -> AsyncIterator[None]:
        async with self._slots:
            yield

    async def take_records(self, n: int) -> None:
        """The global records-per-second budget: the reader waits (the data stays in AWS)."""
        rate = float(fls.num(self.cfg, "cloud_traffic_max_records_s"))
        burst = 2 * rate
        now = time.monotonic()
        self._tokens = min(burst, self._tokens + (now - self._stamp) * rate)
        self._stamp = now
        self._tokens -= n
        self.window.append((now, n))
        if self._tokens < 0:
            await asyncio.sleep(-self._tokens / rate)

    def records_per_s(self) -> float:
        now = time.monotonic()
        n = sum(c for t, c in self.window if now - t <= RATE_WINDOW_S)
        return round(n / RATE_WINDOW_S, 1)

    async def sleep(self, s: float) -> None:
        await asyncio.sleep(s)

    # ------------------------------------------------------------ visible limits
    async def limit_hit(self, src: dict[str, Any], key: str, value: Any, what: str) -> None:
        """WARNING log every time; one `system` event per process per (setting, value, source)."""
        from netmon.services import events as events_svc

        msg = f"Flow-log source '{src['name']}' {what}. Raise {key} ({value})."
        log.warning("%s", msg)
        self.limits_hit.setdefault(src["id"], set()).add(key)
        mark = (key, value, src["id"])
        if mark in self.reported:
            return
        self.reported.add(mark)
        await events_svc.write_system_event(self.rt, msg)

    async def report_prep(self, src: dict[str, Any], counters: Any) -> None:
        """Limits reached while normalising a batch (VPCs, ENIs per VPC, aggregation keys)."""
        for counter, key, what in (
            ("vpc_limit", "cloud_traffic_max_vpcs", "sent {n} records to its unresolved exporter "
             "(too many VPCs)"),
            ("eni_limit", "cloud_traffic_max_enis_per_vpc", "stored {n} ENIs without an interface "
             "(too many ENIs in a VPC)"),
            ("aggregation_overflow", "cloud_traffic_max_keys_per_batch", "merged {n} records into "
             "\"other\" rows (too many aggregation keys)"),
        ):  # fmt: skip
            n = int(counters.get(counter, 0))
            if n:
                await self.limit_hit(src, key, fls.num(self.cfg, key), what.format(n=n))

    async def report_raw(self, src: dict[str, Any], outcome: Any) -> None:
        """[1.10.0 search] A committed batch's record-store outcome: records over the daily
        budget and failed raw writes are never silent (WARNING; one `system` event per process,
        source and budget value / per process and source for errors)."""
        from netmon.services import events as events_svc

        if outcome is None:
            return
        from netmon.aws.flowlogs import rawstore

        # the first stored records show their size / oldest record at once (internal pacing)
        await rawstore.refresh_usage_after_write(self.rt, outcome.stored)
        if outcome.dropped:
            budget = fls.num(self.cfg, "cloud_traffic_raw_max_records_day")
            dropped_today = int((outcome.raw or {}).get("dropped_today") or outcome.dropped)
            msg = (
                f"Flow-log source '{src['name']}' reached its daily record budget ({budget}): "
                f"{dropped_today} records were not stored for search today; the summaries are "
                "complete. Raise cloud_traffic_raw_max_records_day or set 0 for no limit."
            )
            log.warning("%s", msg)
            mark = ("cloud_traffic_raw_max_records_day", budget, src["id"])
            if mark not in self.reported:
                self.reported.add(mark)
                await events_svc.write_system_event(self.rt, msg)
        if outcome.errors:
            msg = (
                f"Flow-log source '{src['name']}': {outcome.errors} records could not be stored "
                f"for search (database error {outcome.error_code}); the summaries are complete."
            )
            log.warning("%s", msg)
            mark = ("raw_store_error", src["id"])
            if mark not in self.reported:
                self.reported.add(mark)
                await events_svc.write_system_event(self.rt, msg)

    # ------------------------------------------------------------ detected helpers
    def flow_log_infos(
        self, src: dict[str, Any], detected: dict[str, Any]
    ) -> dict[str, nz.FlowLogInfo]:
        from netmon.aws.flowlogs.s3reader import flow_log_infos

        return flow_log_infos(detected)

    def single_flow_log(self, detected: dict[str, Any]) -> nz.FlowLogInfo | None:
        infos = list(self.flow_log_infos({}, detected).values())
        return infos[0] if len(infos) == 1 else None

    def format_mismatch(self, src: dict[str, Any], fl_id: str, header: list[str] | None) -> bool:
        for f in (src.get("detected") or {}).get("flow_logs") or []:
            if f.get("id") == fl_id and f.get("log_format") and header:
                return flf.parse_log_format(f["log_format"]) != header
        return False

    # ------------------------------------------------------------ loop
    async def _loop(self) -> None:
        while self.on:
            try:
                await self._tick()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("Flow-log scheduler pass failed")
            await asyncio.sleep(TICK_S)

    async def _tick(self) -> None:
        now = time.monotonic()
        async with self.rt.sessionmaker() as s:
            rows = await s.execute(
                text("SELECT id FROM cloud_traffic_sources WHERE enabled ORDER BY id")
            )
            ids = [int(r[0]) for r in rows]
        poll_s = fls.num(self.cfg, "cloud_traffic_poll_s")
        for sid in ids if self.autopoll else []:
            if self.due.get(sid, 0.0) > now:
                continue
            if sid in self.running:
                if not self.running[sid].done():
                    continue
            fails = self.fails.get(sid, 0)
            wait = poll_s if not fails else min(MAX_BACKOFF_S, 60.0 * 2 ** (fails - 1))
            self.due[sid] = now + max(wait, poll_s if not fails else wait)
            self.running[sid] = asyncio.ensure_future(self.poll_source(sid))
        if now - self.last_maintenance >= MAINTENANCE_S:
            self.last_maintenance = now
            await self.maintenance()

    def poll_now(self, source_id: int, enabled: bool) -> dict[str, Any]:
        if not enabled:
            return {"queued": False, "reason": "disabled"}
        t = self.running.get(source_id)
        if t is not None and not t.done():
            return {"queued": False, "reason": "running"}
        self.due[source_id] = 0.0
        return {"queued": True}

    def forget(self, source_id: int) -> None:
        """A source deleted or its location changed: per-process memory dropped."""
        t = self.running.pop(source_id, None)
        if t is not None:
            t.cancel()
        self.discovered.discard(source_id)
        self.partitions_seen = {p for p in self.partitions_seen if p[0] != source_id}
        self.due.pop(source_id, None)
        self.fails.pop(source_id, None)
        # its credential chain leaves rt.aws: no stale "flowlog:<id>" in the connection's chains
        aws = getattr(self.rt, "aws", None)
        if aws is not None:
            aws.forget_consumers(f"flowlog:{source_id}")

    # ------------------------------------------------------------ one poll
    def _http(self, view: dict[str, Any]) -> Any:
        key = (view.get("_id"), conns.connection_hash(view, self.rt.secret_key))
        http = self.http.get(key)
        if http is None:
            http = self.http[key] = tp.make_client(view, operations=tp.FLOWLOG_OPERATIONS)
        return http

    async def caller_for(self, src: dict[str, Any]) -> tuple[AwsCaller, dict[str, Any]]:
        async with self.rt.sessionmaker() as s:
            row = await conns.resolve(s, src.get("connection_id"))
        view = conns.view(row) if row is not None else None
        if view is None or not conns.configured(view):
            raise make("aws_connection_unconfigured")
        provider = self.rt.aws.chain(f"flowlog:{src['id']}", view, src.get("access") or {})
        caller = AwsCaller(
            self._http(view),
            provider,
            view,
            max_page_bytes=fls.num(self.cfg, "cloud_traffic_max_page_mb") * 1024 * 1024,
            now=self.rt.clock.now,
        )
        return caller, view

    async def describe(
        self, src: dict[str, Any], caller: AwsCaller, view: dict[str, Any], detected: dict[str, Any]
    ) -> None:
        """Optional `DescribeFlowLogs` (formats, resources): never fails a poll."""
        from netmon.aws.flowlogs.ec2api import Ec2Api, level_of

        api = Ec2Api(caller, region=src["region"], overrides=view.get("endpoint_overrides"))
        flt = (
            {"log-destination-type": "s3"}
            if src["destination"] == "s3"
            else {"log-group-name": srcs.log_group_parts(src["log_group"])[2]}
        )
        try:
            fl, _ = await api.describe(
                flt, max_pages=fls.num(self.cfg, "cloud_traffic_max_list_pages")
            )
        except AssistantError as err:
            detected["describe"] = "denied" if err.code == "aws_ec2_access_denied" else "error"
            detected.pop("describe_fields", None)
            return
        if src["destination"] == "s3":
            want = f"arn:aws:s3:::{src['bucket']}"
            fl = [f for f in fl if f.destination.rstrip("/").startswith(want)]
        detected["describe"] = "ok"
        detected["flow_logs"] = [
            {
                "id": f.flow_log_id,
                "resource_id": f.resource_id,
                "level": level_of(f.resource_id),
                "log_format": f.log_format,
                "destination": f.destination or f.log_group,
            }
            for f in fl[:500]
        ]
        formats = {f.log_format for f in fl if f.log_format}
        if src["destination"] == "cwl" and len(formats) == 1:
            detected["describe_fields"] = flf.parse_log_format(next(iter(formats)))
        else:
            detected.pop("describe_fields", None)
        detected["at"] = iso(self.rt.clock.now())

    async def poll_source(self, source_id: int) -> dict[str, Any] | None:
        """One poll (also called by tests directly). Returns a summary."""
        from netmon.aws.flowlogs.cwlreader import CwlPoll
        from netmon.aws.flowlogs.logsapi import LogsApi
        from netmon.aws.flowlogs.s3api import S3Api
        from netmon.aws.flowlogs.s3reader import S3Poll

        async with self.rt.sessionmaker() as s:
            src = await srcs.get_row(s, source_id)
            cfg = await fls.load(s)
        if src is None or not src["enabled"]:
            return None
        self.configure(cfg)
        cfg = self.cfg
        now = self.rt.clock.now()
        t0 = time.monotonic()
        st: Any = None
        err_code: str | None = None
        detected = dict(src.get("detected") or {})
        self.limits_hit.pop(source_id, None)
        try:
            caller, view = await self.caller_for(src)
            if source_id not in self.discovered or not detected.get("describe"):
                await self.describe(src, caller, view, detected)
            src = {**src, "detected": detected}
            if src["destination"] == "s3":
                api = S3Api(
                    caller,
                    bucket=src["bucket"],
                    region=src["region"],
                    owner=src["bucket_owner"],
                    overrides=view.get("endpoint_overrides"),
                )
                poll = S3Poll(self, src, api, cfg, now)
                poll.st.detected = detected
                st = await poll.run()
            else:
                lapi = LogsApi(
                    caller,
                    region=src["region"],
                    log_group=src["log_group"],
                    stream_prefix=src.get("stream_prefix"),
                    overrides=view.get("endpoint_overrides"),
                )
                cpoll = CwlPoll(self, src, lapi, cfg, now)
                cpoll.st.detected = detected
                st = await cpoll.run()
                self.discovered.add(source_id)
        except AssistantError as err:
            err_code = err.code
        except cm.SourceGone:
            return None
        except cm.Conflict:
            err_code = "conflict"
            log.warning("Flow-log source %s: its progress was written by another writer", source_id)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            from sqlalchemy.exc import DBAPIError

            err_code = "db_error" if isinstance(exc, DBAPIError) else "internal_error"
            log.exception("Flow-log source %s: poll failed", source_id)
        return await self._finish(src, st, err_code, now, t0, detected)

    async def _finish(
        self,
        src: dict[str, Any],
        st: Any,
        err_code: str | None,
        now: datetime,
        t0: float,
        detected: dict[str, Any],
    ) -> dict[str, Any] | None:
        sid = src["id"]
        delta: dict[str, int] = dict(st.counters) if st is not None else {}
        committed = dict(st.committed) if st is not None else {}
        if err_code == "db_error":
            delta["db_error"] = delta.get("db_error", 0) + 1
        if err_code == "aws_throttled":  # S3 / EC2 throttling ends the poll; nothing moved
            delta["throttled"] = delta.get("throttled", 0) + 1
        stats = src.get("stats") or {}
        ok = err_code is None
        self.fails[sid] = 0 if ok else self.fails.get(sid, 0) + 1
        newest_end = getattr(st, "newest_end", None) if st is not None else None
        gauges: dict[str, Any] = {
            "last_poll": {
                "at": iso(now),
                "ms": int((time.monotonic() - t0) * 1000),
                "objects": int(committed.get("objects", 0)),
                "events": int(committed.get("events", 0)),
                "records": int(committed.get("records", 0)),
                "ok": ok,
            },
        }
        if ok:
            gauges["last_ok"] = iso(now)
        else:
            gauges["last_error"] = {"code": err_code, "at": iso(now)}
        if newest_end is not None:
            gauges["newest_record_end"] = newest_end
        newest_rec = newest_end or stats.get("newest_record_end")
        if newest_rec:
            gauges["lag_s"] = max(0, int(now.timestamp()) - int(newest_rec))
        newest_obj = getattr(st, "newest_object", None) if st is not None else None
        if newest_obj is not None:
            gauges["newest_object_at"] = iso(newest_obj)
        if committed.get("records") or committed.get("objects") or committed.get("events"):
            gauges["last_data_at"] = iso(now)
        delays = sorted(getattr(st, "delays", []) or []) if st is not None else []
        if delays:
            gauges["delay_p99_s"] = round(
                delays[min(len(delays) - 1, int(len(delays) * 0.99))] / 1000, 1
            )
            gauges["delay_max_s"] = round(delays[-1] / 1000, 1)
        if ok and src["destination"] == "s3":
            gauges["failed_codes"] = await self.failed_codes(
                sid, list(getattr(st, "errors", []) or []), list(stats.get("failed_codes") or [])
            )
        lines = sum(committed.get(k, 0) for k in ("records", "parse_errors", "nodata", "skipdata"))
        raw = await self._raw_stats(sid)  # [1.10.0 search] written by this poll's commits
        health, reasons = self.health(
            src,
            {**stats, **gauges, **({"raw": raw} if raw else {})},
            committed,
            delta,
            err_code,
            lines,
            detected,
            now,
        )
        cursor = (
            getattr(st, "cursor", None) if src["destination"] == "s3" and st is not None else None
        )
        before = await cm.finish_poll(
            self.rt,
            sid,
            delta,
            now,
            gauges=gauges,
            health=health,
            reasons=reasons,
            cursor=cursor,
            detected={**detected, "at": detected.get("at") or iso(now)},
        )
        if before is not None:
            await self._transition(src, before.get("health"), health, reasons, err_code)
        return {
            "ok": ok,
            "error_code": err_code,
            "health": health,
            "reasons": reasons,
            "committed": committed,
            "counters": delta,
        }

    async def _raw_stats(self, sid: int) -> dict[str, Any] | None:
        async with self.rt.sessionmaker() as s:
            v = (
                await s.execute(
                    text("SELECT stats -> 'raw' FROM cloud_traffic_sources WHERE id = :id"),
                    {"id": sid},
                )
            ).scalar()
        if isinstance(v, str):
            import json

            v = json.loads(v)
        return v if isinstance(v, dict) else None

    async def failed_codes(self, sid: int, new: list[str], prev: list[str]) -> list[str]:
        """Why objects of the source are not read (§ 15.2.11 `failed_objects:<code>`): the
        codes of this poll's failed reads, then the earlier ones, while the register still holds
        a `failed` object (other than `too_large`, which has its limit reason); none once every
        failed object was read (a retry succeeded) or left the register."""
        async with self.rt.sessionmaker() as s:
            n = (
                await s.execute(
                    text(
                        "SELECT count(*) FROM cloud_traffic_objects WHERE source_id = :id "
                        "AND state = 'failed' AND reason <> 'too_large'"
                    ),
                    {"id": sid},
                )
            ).scalar()
        if not n:
            return []
        return list(dict.fromkeys([*new, *prev]))[:MAX_FAILED_CODES]

    def health(
        self,
        src: dict[str, Any],
        stats: dict[str, Any],
        committed: dict[str, int],
        delta: dict[str, int],
        err_code: str | None,
        lines: int,
        detected: dict[str, Any],
        now: datetime,
    ) -> tuple[str, list[str]]:
        if not src.get("enabled"):
            return "disabled", []
        if err_code is not None:
            return "error", [err_code]
        reasons: list[str] = []
        lag = stats.get("lag_s")
        recent_old = int(delta.get("skipped_old", 0))
        if (lag is not None and lag > int(src["lookback_h"]) * 3600 / 2) or recent_old:
            reasons.append("falling_behind")
        dmax = stats.get("delay_max_s")
        if (
            dmax is not None
            and src["destination"] == "cwl"
            and dmax > 0.8 * int(src["cwl_overlap_s"])
        ) or committed.get("tail_overflow"):
            reasons.append("late_risk")
        if lines and committed.get("parse_errors", 0) > 0.01 * lines:
            reasons.append("parse_errors")
        if committed.get("skipdata"):
            reasons.append("skipdata")
        poll_s = fls.num(self.cfg, "cloud_traffic_poll_s")
        last_data = stats.get("last_data_at") or stats.get("since")
        if last_data:
            try:
                t = datetime.fromisoformat(str(last_data).replace("Z", "+00:00"))
                if now - t > timedelta(seconds=max(3 * poll_s, 1800)):
                    reasons.append("stale")
            except ValueError:
                pass
        reasons += [f"failed_objects:{c}" for c in stats.get("failed_codes") or []]
        reasons += [f"limit:{k}" for k in sorted(self.limits_hit.get(src["id"], set()))]
        from netmon.aws.flowlogs import rawstore  # [1.10.0 search]

        reasons += [r for r in rawstore.health_reasons(stats, now) if r not in reasons]
        health = "warning" if reasons else "ok"
        if detected.get("describe") == "denied":
            reasons.append("describe_denied")  # informational: does not make a warning
        return health, reasons

    async def _transition(
        self, src: dict[str, Any], old: str | None, new: str, reasons: list[str], code: str | None
    ) -> None:
        from netmon.services import events as events_svc

        if old == new:
            return
        from netmon.cloud import texts  # [1.11 cloud fixes] E: en / he read back at read time

        if new == "error":
            msg = texts.render("flow_source_error", name=src["name"], code=code)["en"]
        elif new == "warning":
            what = ", ".join(r for r in reasons if r != "describe_denied")
            msg = texts.render("flow_source_warning", name=src["name"], reasons=what)["en"]
        elif new == "ok" and old in ("warning", "error"):
            msg = texts.render("flow_source_ok", name=src["name"])["en"]
        else:
            return
        log.warning("%s", msg) if new != "ok" else log.info("%s", msg)
        await events_svc.write_system_event(self.rt, msg)

    # ------------------------------------------------------------ maintenance
    async def maintenance(self) -> None:
        """Register retention, dirty-hour refresh, interface / address retention."""
        from netmon.flows import storage

        now = self.rt.clock.now()
        try:
            async with self.rt.sessionmaker() as s:
                rows = (
                    await s.execute(
                        text("SELECT id, lookback_h, dirty_hours FROM cloud_traffic_sources")
                    )
                ).all()
                for r in rows:
                    cut = now - timedelta(hours=int(r.lookback_h) + REGISTER_KEEP_H)
                    while True:
                        res = await s.execute(
                            text(
                                "DELETE FROM cloud_traffic_objects WHERE source_id = :sid AND key "
                                "IN "
                                "(SELECT key FROM cloud_traffic_objects WHERE source_id = :sid AND "
                                "key_time < :c LIMIT 10000)"
                            ),
                            {"sid": r.id, "c": cut},
                        )
                        await s.commit()
                        if (res.rowcount or 0) < 10000:
                            break
                old = now - self.dimension_keep()
                await s.execute(
                    text("DELETE FROM cloud_traffic_interfaces WHERE last_seen < :c"), {"c": old}
                )
                await s.execute(
                    text(
                        "DELETE FROM cloud_addresses WHERE origin <> 'inventory' AND last_seen < :c"
                    ),
                    {"c": old},
                )
                await s.commit()
            await self.refresh_dirty(now)
            await self.retire_exporters(now)
            await self.fill_from_lookup(now)
            from netmon.aws.flowlogs import rawstore  # [1.10.0 search]

            await rawstore.refresh_usage(self.rt)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception("Flow-log maintenance failed")
        del storage

    def dimension_keep(self) -> timedelta:
        """[1.10.0 search] Dimension rows (cloud exporters, interfaces, addresses) are kept
        while a stored record may still reference them: `max(flow_rollup_retention_days + 1 d,
        cloud_traffic_raw_retention_hours + 24 h)` (architecture § 15.2.22)."""
        from netmon.aws.flowlogs import rawstore

        rollup_d = int(self.cfg.get("flow_rollup_retention_days", 30))
        return max(
            timedelta(days=rollup_d + 1), timedelta(hours=rawstore.retention_h(self.cfg) + 24)
        )

    async def retire_exporters(self, now: datetime) -> int:
        """Cloud exporters unseen for `flow_rollup_retention_days + 1` days, with no source and
        no row left in the 1-minute (and fallback hourly) tables, are deleted (architecture
        § 15.2.9 "Retention"). "No source": an unresolved exporter whose source is gone, or a
        VPC exporter no source's records went to (`stats.cloud_keys`). Device exporters are
        never touched (`kind <> 'device'` on every statement)."""
        from netmon.aws.flowlogs import rawstore
        from netmon.flows import storage

        cut = now - self.dimension_keep()
        tables = list(storage.MINUTE_TABLES)
        if getattr(self.rt, "flows_rollup", None) == "table":
            tables += list(storage.HOURLY)
        no_rows = " AND ".join(
            f"NOT EXISTS (SELECT 1 FROM {t} x WHERE x.exporter_id = e.id)" for t in tables
        )
        params: dict[str, Any] = {"c": cut}
        if rawstore.state_of(self.rt).mode is not None:  # a record inside the retention
            no_rows += (
                " AND NOT EXISTS (SELECT 1 FROM cloud_traffic_records r WHERE r.exporter_id = e.id "
                "AND r.start_ts >= :raw_cut)"
            )
            params["raw_cut"] = now - timedelta(hours=rawstore.retention_h(self.cfg))
        async with self.rt.sessionmaker() as s:
            keys: set[str] = set()
            for r in await srcs.list_rows(s):
                keys |= set((r.get("stats") or {}).get("cloud_keys") or [])
            res = await s.execute(
                text(
                    "DELETE FROM flow_exporters e WHERE e.kind <> 'device' AND e.last_seen < :c "
                    "AND ((e.kind = 'cloud_unresolved' AND (e.source_id IS NULL OR NOT EXISTS "
                    "(SELECT 1 FROM cloud_traffic_sources s WHERE s.id = e.source_id))) OR "
                    "(e.kind = 'cloud_network' AND NOT (e.cloud_key = ANY(:keys)))) AND "  # noqa: S608
                    + no_rows
                    + " RETURNING e.id"
                ),
                {**params, "keys": sorted(keys)},
            )
            n = len(res.all())
            await s.commit()
        if n:
            log.info("Removed %d cloud flow exporters without data or source", n)
        return n

    async def fill_from_lookup(self, now: datetime, batch: int = 500) -> int:
        """When the inventory lookup is available: fill VPC / subnet / account / region of the
        ENIs seen without them and the ENIs' addresses (origin `lookup`), in batches of 500,
        each time-boxed like a view (`cloud_traffic_lookup_timeout_ms`). Off the ingest path:
        later batches resolve these ENIs' VPC through the interface rows."""
        from netmon.aws.flowlogs import names as nm

        names = nm.names_for(self.rt, self.cfg)
        if not names.available:
            return 0
        filled = 0
        async with self.rt.sessionmaker() as s:
            rows = (
                await s.execute(
                    text(
                        "SELECT cloud_key, eni_id, vpc_id, subnet_id FROM cloud_traffic_interfaces "
                        "WHERE vpc_id IS NULL OR subnet_id IS NULL OR NOT EXISTS (SELECT 1 FROM "
                        "cloud_addresses a WHERE a.origin <> 'inventory' AND a.traffic_key = "
                        "cloud_traffic_interfaces.cloud_key AND a.interface_id = "
                        "cloud_traffic_interfaces.eni_id) ORDER BY last_seen DESC "
                        "LIMIT 50000"
                    )
                )
            ).all()
        for i in range(0, len(rows), batch):
            part = rows[i : i + batch]
            refs = await names.resolve_enis([r.eni_id for r in part])
            if not refs:
                continue
            async with self.rt.sessionmaker() as s:
                for r in part:
                    ref = refs.get(r.eni_id)
                    if ref is None:
                        continue
                    await s.execute(
                        text(
                            "UPDATE cloud_traffic_interfaces SET vpc_id = coalesce(vpc_id, :vpc), "
                            "subnet_id = coalesce(subnet_id, :sub), account_id = "
                            "coalesce(account_id, :acct), region = coalesce(region, :region), "
                            "resolved_by = coalesce(resolved_by, 'lookup') WHERE cloud_key = :ck "
                            "AND eni_id = :eni"
                        ),
                        {
                            "vpc": getattr(ref, "vpc_id", None),
                            "sub": getattr(ref, "subnet_id", None),
                            "acct": getattr(ref, "account_id", None),
                            "region": getattr(ref, "region", None),
                            "ck": r.cloud_key,
                            "eni": r.eni_id,
                        },
                    )
                    ip = getattr(ref, "ip", None)
                    if ip:
                        await s.execute(
                            text(
                                "INSERT INTO cloud_addresses (traffic_key, ip, interface_id, "
                                "origin, last_seen) VALUES (:ck, CAST(:ip AS inet), :eni, "
                                "'lookup', :now) ON CONFLICT (traffic_key, ip) WHERE origin <> "
                                "'inventory' DO UPDATE SET interface_id = EXCLUDED.interface_id, "
                                "origin = 'lookup', last_seen = EXCLUDED.last_seen"
                            ),
                            {"ck": r.cloud_key, "ip": ip, "eni": r.eni_id, "now": now},
                        )
                    filled += 1
                await s.commit()
        return filled

    async def refresh_dirty(self, now: datetime) -> int:
        """Recompute the hourly flow objects of the hours batches wrote in the past; the hours
        the continuous-aggregate policy (or the fallback 3-hour rollup) still covers are left to
        it. Crash-safe: dirty hours were committed with the data."""
        from netmon.flows import storage

        mode = getattr(self.rt, "flows_rollup", None)
        if mode is None:
            return 0
        horizon = cm.hours_before(now, CAGG_POLICY_H if mode == "cagg" else FALLBACK_ROLLUP_H)
        async with self.rt.sessionmaker() as s:
            rows = (
                await s.execute(
                    text(
                        "SELECT id, dirty_hours FROM cloud_traffic_sources WHERE "
                        "cardinality(dirty_hours) > 0"
                    )
                )
            ).all()
        hours = sorted({h for r in rows for h in (r.dirty_hours or []) if h < horizon})
        if hours:
            if mode == "cagg":
                await storage.refresh_hours(self.rt, hours)
            else:
                await storage.rollup_hours(self.rt, hours)
        async with self.rt.sessionmaker() as s:
            for r in rows:
                await s.execute(
                    text(
                        "UPDATE cloud_traffic_sources SET dirty_hours = ARRAY(SELECT h FROM "
                        "unnest(dirty_hours) AS h WHERE NOT (h = ANY(CAST(:done "
                        "AS timestamptz[]))) "
                        "AND h >= :hz) WHERE id = :id"
                    ),
                    {"done": hours, "hz": cm.hours_before(now, 48), "id": r.id},
                )
            await s.commit()
        return len(hours)

    # ------------------------------------------------------------ status
    async def status(
        self, session: Any, since: datetime | None, until: datetime | None
    ) -> dict[str, Any]:
        from netmon.aws.flowlogs import query as flq

        rows = await srcs.list_rows(session)
        out = []
        for r in rows:
            st = srcs.stats_out(r.get("stats") or {})
            out.append(
                {
                    "id": r["id"],
                    "name": r["name"],
                    "destination": r["destination"],
                    "enabled": bool(r["enabled"]),
                    "health": r["health"],
                    "health_reasons": list(r.get("health_reasons") or []),
                    "lag_s": st["lag_s"],
                    "last_poll": (st["last_poll"] or {}).get("at"),
                    "last_ok": st["last_ok"],
                    "newest_object_at": st["newest_object_at"],
                    "records_last_poll": (st["last_poll"] or {}).get("records"),
                    "last_error": st["last_error"],
                    "raw_store": bool(r.get("raw_store")),  # [1.10.0 search]
                }
            )
        return {
            "records_per_s": self.records_per_s(),
            "budget_per_s": fls.num(self.cfg, "cloud_traffic_max_records_s"),
            "sources": out,
            "degraded": flq.degraded(rows, since, until),
        }
