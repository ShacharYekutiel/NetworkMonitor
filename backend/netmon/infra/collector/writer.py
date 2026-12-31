"""[infra-F0] Result writer (architecture § IT.3.3; data-model § Lag measurement, visible
degradation, back-pressure).

Collector results reach the database through **one bounded queue** (`infra_result_queue_max`)
and a batch writer (one transaction per ≤ `infra_write_batch_max` results or 1 s):
- a full queue makes the producer **wait** (`put` blocks): the collector's next jobs start
  later, which is visible as lag — results are never discarded;
- a batch that fails is retried 3 times (1 s, 5 s, 30 s); then its results are counted in
  `write_failures` and a `system` event says so — never silently ignored.

A result becomes, per binding sensor it feeds (`Target`): channel values computed from the
query's rows with the snapshot's channel definitions (`from`, `value_map`, `compute`), the
existing threshold evaluation (`poller.types`), measurements in the same table and form the
poller writes, the sensor / channel status, `status_change` events handed to the existing
alert-engine entry (`events.published`: rules, grouping, maintenance, debounce, severity apply
unchanged), and `sensor.update` frames. The collection-status sensor of (device, source) gets
`ok` / `duration_ms`; `infra_collection_state` the (device, source) state. The network poller's
own write path is unchanged.

The value computations at the top are pure."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import logging
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from netmon.infra import sensor_texts
from netmon.infra.collector.interface import WHY_SUFFIX, CollectResult, QueryResult
from netmon.infra.sets.rules import rule_matches
from netmon.poller.types import ChannelEval, EvaluatedResult, breach_message, channel_status, worst
from netmon.services import status_codes

log = logging.getLogger("netmon.infra.writer")

RETRY_DELAYS_S: tuple[float, ...] = (1.0, 5.0, 30.0)  # contract: "retried 3 times (1 s, 5 s, 30 s)"
FLUSH_INTERVAL_S = 1.0  # contract: "one transaction per ≤ 500 results or 1 s"
STATUS_VALUES = ("up", "warning", "down", "unknown")
LIST_LABELS = 10  # rollup message: "up to 10 matching labels"


# ------------------------------------------------------------------ pure value computation
def num(v: Any) -> float | None:
    if v is None:
        return None
    if isinstance(v, bool):
        return 1.0 if v else 0.0
    if isinstance(v, int | float):
        return float(v)
    try:
        return float(str(v).strip())
    except ValueError:
        return None


def map_value(cell: Any, mapping: Mapping[str, Any], default: Any) -> Any:
    """A value-map lookup: exact text, then case-insensitive; else `default`."""
    if cell is None:
        return default
    key = "true" if cell is True else "false" if cell is False else str(cell)
    if key in mapping:
        return mapping[key]
    low = key.lower()
    for k, v in mapping.items():
        if k.lower() == low:
            return v
    return default


def _matching(rows: list[Mapping[str, Any]], where: list[Mapping[str, Any]] | None) -> list:
    if not where:
        return list(rows)
    return [r for r in rows if all(rule_matches(w, r) for w in where)]


def parse_time(value: Any, fmt: str) -> float | None:
    """`age_s` input → epoch seconds (iso | wmi_datetime | epoch)."""
    if value is None:
        return None
    text = str(value).strip()
    try:
        if fmt == "epoch":
            return float(text)
        if fmt == "wmi_datetime":  # yyyymmddHHMMSS.ffffff+UUU (minutes from UTC)
            base = datetime.strptime(text[:14], "%Y%m%d%H%M%S").replace(tzinfo=UTC)
            offset = int(text[21:25]) if len(text) >= 25 else 0
            return base.timestamp() - offset * 60
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return dt.timestamp()
    except (ValueError, IndexError):
        return None


@dataclass
class ChannelValue:
    key: str
    value: float | None
    status: str | None = None  # a status forced by a value map (else from the thresholds)
    why: str | None = None  # the message text of a forced status ("red — <alarm names>")


def compute_channel(
    ch: Mapping[str, Any],
    rows: list[Mapping[str, Any]],
    state: dict[str, Any],
    now: float,
    *,
    sensor_state: dict[str, Any] | None = None,
    forecast_settings: Any = None,
) -> ChannelValue:
    """One channel from the rows (a scalar query's first row; for `count` / `count_where` /
    `sum` / `min` / `max` every row). `state` keeps what `rate` / `delta` need between runs;
    [infra-S1] `sensor_state` (the sensor's whole state dict, persisted by the caller) keeps
    the `forecast_days` rings (`netmon.infra.sets.forecast`)."""
    row = rows[0] if rows else {}
    key = ch["key"]
    if ch.get("from") is not None:
        cell = row.get(ch["from"])
        if ch.get("value_map"):
            mapped = map_value(cell, ch["value_map"], ch.get("value_map_default"))
            if isinstance(mapped, str) and mapped in STATUS_VALUES:
                why = row.get(f"{ch['from']}{WHY_SUFFIX}")
                text = f"{cell} — {why}" if why and cell is not None else None
                return ChannelValue(key, num(cell), mapped, text)
            return ChannelValue(key, num(mapped))
        return ChannelValue(key, num(cell))
    c = ch.get("compute") or {}
    op = c.get("op")
    if op == "pct_used":
        total = num(row.get(c["total"]))
        if not total:
            return ChannelValue(key, None)
        if c.get("free") is not None:
            free = num(row.get(c["free"]))
            used = None if free is None else total - free
        else:
            used = num(row.get(c["used"]))
        return ChannelValue(key, None if used is None else round(used / total * 100.0, 4))
    if op == "forecast_days":  # [infra-S1] S1-15
        from netmon.infra.sets import forecast as fc

        total = num(row.get(c["total"]))
        if c.get("free") is not None:
            free = num(row.get(c["free"]))
            used = None if free is None or total is None else total - free
        else:
            used = num(row.get(c["used"]))
        f = fc.evaluate(
            key,
            total,
            used,
            sensor_state if sensor_state is not None else state,
            now,
            forecast_settings or fc.Settings(),
        )
        return ChannelValue(key, f.days)
    if op == "pct":
        part, total = num(row.get(c["part"])), num(row.get(c["total"]))
        if part is None or not total:
            return ChannelValue(key, None)
        return ChannelValue(key, round(part / total * 100.0, 4))
    if op in ("rate", "delta"):
        v = num(row.get(c["field"]))
        prev = state.get(key)
        state[key] = None if v is None else [v, now]
        if v is None or not prev:
            return ChannelValue(key, None)
        pv, pt = prev
        if v < pv:  # counter reset / wrap: no value this time
            return ChannelValue(key, None)
        if op == "delta":
            return ChannelValue(key, v - pv)
        dt = now - pt
        return ChannelValue(key, None if dt <= 0 else round((v - pv) / dt, 6))
    if op == "age_s":
        ts = parse_time(row.get(c["field"]), c.get("format", "iso"))
        return ChannelValue(key, None if ts is None else round(now - ts, 3))
    if op in ("count", "count_where"):
        return ChannelValue(key, float(len(_matching(rows, c.get("where")))))
    if op in ("sum", "min", "max"):
        field_name = c["field"]
        if field_name.startswith("channel.") and not any(field_name in r for r in rows):
            return ChannelValue(key, None)  # no instance sensor value (F0-05 fills `channel.*`)
        vals = [
            x
            for x in (num(r.get(field_name)) for r in _matching(rows, c.get("where")))
            if x is not None
        ]
        if not vals:
            return ChannelValue(key, 0.0 if op == "sum" else None)
        return ChannelValue(key, {"sum": sum, "min": min, "max": max}[op](vals))
    if op == "first":
        return ChannelValue(key, num(row.get(c["field"])))
    if op == "value_map":
        mapped = map_value(row.get(c["field"]), c.get("map") or {}, c.get("default"))
        if isinstance(mapped, str) and mapped in STATUS_VALUES:
            return ChannelValue(key, num(row.get(c["field"])), mapped)
        return ChannelValue(key, num(mapped))
    return ChannelValue(key, None)


# [infra-S3] S3-Q1 channels whose value over no rows is defined (count / count_where / sum: 0): an
# empty result is data, not a missing row. Every other channel reads a value from a row (min / max
# of nothing have none: those stay "no rows", the more useful text).
AGGREGATE_OPS = frozenset({"count", "count_where", "sum"})


def aggregates_only(channels: list[Mapping[str, Any]]) -> bool:
    """Whether every channel aggregates the rows (none reads a value from one row)."""
    return bool(channels) and all(
        c.get("from") is None and (c.get("compute") or {}).get("op") in AGGREGATE_OPS
        for c in channels
    )


def _has_forecast(t: Any) -> bool:
    """[infra-S1] S1-15 whether a target has a `forecast_days` channel."""
    d = ((t.set_def or {}).get("sensor") or {}) if t.kind == "instance" else (t.definition or {})
    return any(
        (c.get("compute") or {}).get("op") == "forecast_days" for c in d.get("channels") or []
    )


def _thresholds(row: Any, dyn: Mapping[str, float | None] | None = None) -> dict[str, float | None]:
    """The row's thresholds; [infra-S5] a bound the row leaves NULL takes the setting-bound
    value resolved for this evaluation (`dyn`; the row's own number — an override — wins)."""
    t = {
        "warning_min": row.warning_min,
        "warning_max": row.warning_max,
        "down_min": row.down_min,
        "down_max": row.down_max,
    }
    for b, v in (dyn or {}).items():
        if t.get(b) is None:
            t[b] = v
    return t


def _target_defs(t: Any) -> list[Mapping[str, Any]]:
    d = ((t.set_def or {}).get("sensor") or {}) if t.kind == "instance" else (t.definition or {})
    return list(d.get("channels") or [])


def _target_has_refs(t: Any) -> bool:
    """[infra-S5] whether a target's channels have a setting-bound threshold."""
    from netmon.infra.collector import bounds

    return bounds.uses_settings(_target_defs(t))


def evaluate_values(
    values: list[ChannelValue],
    channel_rows: list[Any],
    duration_ms: float,
    checked_at: datetime,
    *,
    message: str = "",
    dynamic: Mapping[str, Mapping[str, float | None]] | None = None,
    crossed: Mapping[str, str] | None = None,
) -> EvaluatedResult:
    """The existing threshold evaluation over the stored channel rows (thresholds the user may
    have edited), plus statuses forced by value maps. No channel with a status → `unknown`.
    [infra-S5] `dynamic`: channel key → setting-bound bounds resolved for this evaluation."""
    by_key = {v.key: v for v in values}
    chans: list[ChannelEval] = []
    for row in channel_rows:
        t = _thresholds(row, (dynamic or {}).get(row.key))
        cv = by_key.get(row.key)
        value = cv.value if cv else None
        st = cv.status if cv is not None and cv.status else channel_status(value, t)
        if crossed and st in ("warning", "down") and row.key in crossed:
            st = crossed[row.key]  # [infra-S5] `status_from`: the setting decides the status
            if st == "off":  # [infra-S6] items 26 / 27: shown only, never a warning / down
                st = "up"
        chans.append(ChannelEval(row.key, row.unit, value, st, t))
    statuses = [c.status for c in chans if c.status != "unknown"]
    if not statuses:
        return EvaluatedResult(
            True, "unknown", message or "No data", duration_ms, checked_at, chans
        )
    status = worst(statuses)
    msg = message
    if status in ("down", "warning"):
        parts = []
        for c in chans:
            if c.status != status:
                continue
            if by_key.get(c.key) is not None and by_key[c.key].status:
                parts.append(f"{c.key}: {by_key[c.key].why or status}")
            elif c.value is not None:
                parts.append(breach_message(c.key, c.value, c.thresholds, c.status))
        if parts:
            msg = ", ".join(parts) + (f" ({message})" if message else "")
    return EvaluatedResult(True, status, msg, duration_ms, checked_at, chans)


def _with_entity(row: Mapping[str, Any], field: str) -> str:
    """A rollup label, with the object it is on when the row names one (vCenter alarms:
    "Host storage connectivity (esx1)"; the same alarm on 8 hosts is 8 distinct labels)."""
    label = str(row.get(field) or "")
    entity = row.get("entity_name")
    return f"{label} ({entity})" if label and entity else label


def rollup_message(r: Mapping[str, Any], rows: list[Mapping[str, Any]], label_field: str) -> str:
    """ "Stopped: Spooler, W3SVC, +3 more" — the labels of the rows its first `where` matches."""
    lf = r.get("list_field")
    if not lf:
        return ""
    for ch in r.get("channels") or []:
        where = (ch.get("compute") or {}).get("where")
        if not where:
            continue
        labels = [
            _with_entity(x, label_field if lf == "label" else lf) for x in _matching(rows, where)
        ]
        labels = [x for x in labels if x]
        if not labels:
            return ""
        more = len(labels) - LIST_LABELS
        name = ch.get("name") or {}
        title = name.get("en") if isinstance(name, Mapping) else None
        text = ", ".join(labels[:LIST_LABELS]) + (f", +{more} more" if more > 0 else "")
        return f"{title or r['id']}: {text}"
    return ""


# ------------------------------------------------------------------ what a result feeds
@dataclass(frozen=True)
class Target:
    """One sensor a query result feeds. `kind`: "sensor" (template sensor), "rollup",
    "instance" (one row of a set), "status" (the collection-status sensor, fed by the whole
    result). `definition`: the snapshot's sensor / rollup (or the set's) definition."""

    sensor_id: int
    kind: str
    query_id: str | None
    binding_id: int = 0
    definition: Mapping[str, Any] | None = None
    set_def: Mapping[str, Any] | None = None
    instance: str | None = None


@dataclass
class WriteItem:
    result: CollectResult
    targets: list[Target]
    credential_ref: str | None = None
    version_text: str | None = None  # for "not supported on <version>"
    enqueued_at: float = 0.0
    cluster_binding: int | None = None  # [infra-S4] S4-06 a cluster pass of this binding


@dataclass
class WriterStats:
    queue_max: int = 0  # the setting
    depth_max: int = 0
    results_written: int = 0
    rows_written: int = 0
    batches: int = 0
    write_failures: int = 0
    producer_waits: int = 0  # puts that had to wait: back-pressure
    producer_wait_s: float = 0.0
    batch_latency_ms: list[float] = field(default_factory=list)  # last 200 batches


# ------------------------------------------------------------------ the writer
Process = Callable[[list[WriteItem]], Awaitable[int]]


class ResultWriter:
    """Bounded queue + batch writer. `process` writes one batch in one transaction and
    returns the measurement rows written (the database part, `apply_batch`, injected so the
    queue logic is testable alone)."""

    def __init__(
        self,
        process: Process,
        *,
        queue_max: int,
        batch_max: int,
        on_failure: Callable[[int, str], Awaitable[None]] | None = None,
        on_final: Callable[[], Awaitable[Any]] | None = None,
        retry_delays: tuple[float, ...] = RETRY_DELAYS_S,
        flush_interval_s: float = FLUSH_INTERVAL_S,
    ) -> None:
        self.queue: asyncio.Queue[WriteItem] = asyncio.Queue(maxsize=max(1, queue_max))
        self.process = process
        self.batch_max = max(1, batch_max)
        self.on_failure = on_failure
        self.on_final = on_final  # IT-X24: run by `stop(final=True)` only
        self.retry_delays = retry_delays
        self.flush_interval_s = flush_interval_s
        self.stats = WriterStats(queue_max=max(1, queue_max))
        self._task: asyncio.Task[None] | None = None
        self._busy = 0

    # ---------------------------------------------------------------- producer side
    async def put(self, item: WriteItem) -> None:
        """Enqueue; waits while the queue is full (back-pressure), never drops."""
        item.enqueued_at = time.monotonic()
        if self.queue.full():
            self.stats.producer_waits += 1
            t0 = time.monotonic()
            await self.queue.put(item)
            self.stats.producer_wait_s += time.monotonic() - t0
        else:
            self.queue.put_nowait(item)
        self.stats.depth_max = max(self.stats.depth_max, self.queue.qsize())

    @property
    def depth(self) -> int:
        return self.queue.qsize()

    # ---------------------------------------------------------------- consumer side
    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._loop(), name="netmon-infra-writer")

    async def stop(self, final: bool = False) -> None:
        """Write what is queued, then stop. [IT-X24] `final=True` (only the collector's
        `end()`: feature OFF or shutdown) then runs `on_final` — the closing events of the open
        `track: event` collapse episodes (IT-X15); any other stop (a queue-size change
        replacing the writer, tests) writes none."""
        await self.flush()
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task
            self._task = None
        if final and self.on_final is not None:
            try:
                await self.on_final()
            except Exception:  # noqa: BLE001 - a stop never fails; lost = the unclean-stop case
                log.exception("Writing the closing events of attribute episodes failed")

    async def _take_batch(self) -> list[WriteItem]:
        first = await self.queue.get()
        batch = [first]
        deadline = time.monotonic() + self.flush_interval_s
        while len(batch) < self.batch_max:
            try:
                batch.append(self.queue.get_nowait())
                continue
            except asyncio.QueueEmpty:
                pass
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                batch.append(await asyncio.wait_for(self.queue.get(), remaining))
            except TimeoutError:
                break
        return batch

    async def _loop(self) -> None:
        while True:
            batch = await self._take_batch()
            self._busy += 1
            try:
                await self.write_batch(batch)
            finally:
                self._busy -= 1
                for _ in batch:
                    self.queue.task_done()

    async def write_batch(self, batch: list[WriteItem]) -> bool:
        """One transaction, retried; after the last retry the results are counted in
        `write_failures` and reported. Returns whether it was written."""
        attempts = (0.0, *self.retry_delays)
        last = ""
        for i, delay in enumerate(attempts):
            if delay:
                await asyncio.sleep(delay)
            t0 = time.perf_counter()
            try:
                rows = await self.process(batch)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - retried, then counted and reported
                last = f"{type(exc).__name__}: {exc}"[:300]
                log.warning(
                    "Writing %d collector results failed (attempt %d): %s", len(batch), i + 1, last
                )
                continue
            lat = (time.perf_counter() - t0) * 1000.0
            s = self.stats
            s.batches += 1
            s.results_written += len(batch)
            s.rows_written += rows
            s.batch_latency_ms.append(lat)
            del s.batch_latency_ms[:-200]
            return True
        self.stats.write_failures += len(batch)
        log.error("%d collector results could not be written: %s", len(batch), last)
        if self.on_failure is not None:
            try:
                await self.on_failure(len(batch), last)
            except Exception:  # noqa: BLE001
                log.exception("Reporting a write failure failed")
        return False

    async def flush(self) -> None:
        """Tests / shutdown: write everything queued now (in batches) and wait for the
        consumer's batch in progress."""
        while not self.queue.empty():
            batch = []
            while not self.queue.empty() and len(batch) < self.batch_max:
                batch.append(self.queue.get_nowait())
            try:
                await self.write_batch(batch)
            finally:
                for _ in batch:
                    self.queue.task_done()
        await self.queue.join()  # a batch the consumer took is written (or counted) too


def query_result(
    result: CollectResult, binding_id: int, query_id: str | None
) -> QueryResult | None:
    if query_id is None:
        return None
    for r in result.results:
        if r.query_id == query_id and r.binding_id == binding_id:
            return r
    return None


# ------------------------------------------------------------------ database side
def _reason(key: str) -> str:
    return sensor_texts.REASONS[key].en


# the en texts of `infra.sensor_texts` (their he: `Sensor.status_message_l10n`, finding 8)
QUERY_PROBLEM = {k: _reason(k) for k in ("denied", "not_present", "timeout", "error")}


def _checked_at(result: CollectResult) -> datetime:
    try:
        return datetime.fromisoformat(result.finished_at.replace("Z", "+00:00"))
    except ValueError:
        return datetime.now(UTC)


def _duration_ms(result: CollectResult) -> float:
    try:
        a = datetime.fromisoformat(result.started_at.replace("Z", "+00:00"))
        b = datetime.fromisoformat(result.finished_at.replace("Z", "+00:00"))
        return max((b - a).total_seconds() * 1000.0, 0.0)
    except ValueError:
        return 0.0


def _no_data(message: str, at: datetime, channel_rows: list[Any]) -> EvaluatedResult:
    chans = [ChannelEval(r.key, r.unit, None, "unknown", _thresholds(r)) for r in channel_rows]
    return EvaluatedResult(False, "unknown", message, 0.0, at, chans)


def _down(
    message: str, at: datetime, channel_rows: list[Any], status: str = "down"
) -> EvaluatedResult:
    chans = [ChannelEval(r.key, r.unit, None, "unknown", _thresholds(r)) for r in channel_rows]
    return EvaluatedResult(False, status, message, 0.0, at, chans)


def set_rows_with_channels(
    rows: list[Mapping[str, Any]], values: Mapping[str, Mapping[str, float | None]] | None
) -> list[dict[str, Any]]:
    """[F0-05] A set's instance rows with their sensors' latest channel values as
    `channel.<key>` (rollups over `channel.*` fields)."""
    vals = values or {}
    return [
        {**r, **{f"channel.{k}": v for k, v in (vals.get(str(r.get("key"))) or {}).items()}}
        for r in rows
    ]


def evaluate_target(
    t: Target,
    item: WriteItem,
    channel_rows: list[Any],
    state: dict[str, Any],
    *,
    unknown_on_failure: bool = True,
    set_view: Any = None,
    channel_values: Mapping[str, Mapping[str, float | None]] | None = None,
    sensor_state: dict[str, Any] | None = None,
    forecast_settings: Any = None,
    bound_values: tuple[Mapping[str, Any], Mapping[str, Any]] | None = None,
) -> EvaluatedResult:
    """The status, message and channel values of one target for one collection result.
    [infra-S5] `bound_values`: (the binding's params, the settings) for setting-bound channel
    thresholds (read once per batch by the caller).
    [F0-05] `set_view` (`netmon.infra.sets.executor.SetView`): the set's instances in this
    result (rows for instance sensors and rollups) and its missing instances (their sensors
    follow `missing_policy`); `channel_values`: instance key → channel → value of the set's
    instance sensors evaluated in this batch (rollups over `channel.*`)."""
    res = item.result
    at = _checked_at(res)
    now = at.timestamp()
    duration = _duration_ms(res)
    failed = res.outcome == "failed"
    err = res.error.message if res.error is not None else "collection failed"
    if t.kind == "status":
        values = [
            ChannelValue("ok", 0.0 if failed else 1.0),
            ChannelValue("duration_ms", round(duration, 1)),
        ]
        ev = evaluate_values(values, channel_rows, duration, at)
        if failed:
            ev.status, ev.message = "down", err
        elif res.outcome == "partial":
            bad = [
                r.query_id
                for r in res.results
                if r.status not in ("ok", "unsupported_version")
                # a via-host's status sensor (binding_id set): only its own binding's queries
                and (not t.binding_id or r.binding_id == t.binding_id)
            ]
            if bad:
                ev.message = "Some queries failed: " + ", ".join(bad[:10])
        priv = (res.facts or {}).get("privileges") if not failed else None
        if isinstance(priv, Mapping) and priv.get("state") == "unknown":
            # [infra-S1] S1-09: warning only — the status stays up with the text appended
            from netmon.infra.vsphere.privileges import UNKNOWN_TEXT

            ev.message = f"{ev.message}; {UNKNOWN_TEXT}" if ev.message else UNKNOWN_TEXT
        return ev
    q = query_result(res, t.binding_id, t.query_id)
    if failed and (q is None or q.status != "ok"):
        # the job failed (before this target's query answered, or with it): "No data" as before;
        # a query that did answer is evaluated on its own result — one failing query never puts
        # an unrelated sensor in error (owner's ONTAP 9.12.1P5 round, finding 7)
        msg = f"No data: collection failed ({err})"
        return (
            _no_data(msg, at, channel_rows) if unknown_on_failure else _down(err, at, channel_rows)
        )
    if q is None:
        return _no_data("No data: the query did not run", at, channel_rows)
    if q.status == "unsupported_version":
        ver = item.version_text or "this version"
        return _no_data(q.message or f"not supported on {ver}", at, channel_rows)
    if q.status != "ok":
        detail = f" ({q.message})" if q.message else ""
        return _down(f"{QUERY_PROBLEM.get(q.status, 'Query failed')}{detail}", at, channel_rows)
    rows = list(q.rows)
    d = t.definition or {}
    if t.kind == "instance":
        sd = t.set_def or {}
        if set_view is not None:
            rows = [r for r in set_view.rows if r.get("key") == t.instance]
        else:
            rows = [r for r in rows if str(r.get(sd.get("key"))) == str(t.instance)]
        if not rows:
            missing = set_view.missing.get(str(t.instance)) if set_view is not None else None
            if missing is not None:
                return _down(missing[1], at, channel_rows, missing[0])
            return _no_data(
                "No data: the instance was not in the last collection", at, channel_rows
            )
        defs = (sd.get("sensor") or {}).get("channels") or []
    else:
        defs = d.get("channels") or []
        if not rows and t.kind == "sensor" and not aggregates_only(defs):
            # [infra-S3] S3-Q1: a sensor that reads a value from a row has none; one whose
            # channels all aggregate the rows (count / sum …) is evaluated: 0 errors is data
            return _no_data("No data: the query returned no rows", at, channel_rows)
        if t.kind == "rollup" and set_view is not None:
            # [F0-05] a rollup is computed over the set's instances (the classified rows:
            # duplicates, rows without key and excluded rows are not instances), with the
            # instance sensors' channel values as `channel.<key>`
            rows = set_rows_with_channels(set_view.rows, channel_values)
    values = [
        compute_channel(
            c, rows, state, now, sensor_state=sensor_state, forecast_settings=forecast_settings
        )
        for c in defs
    ]
    message = ""
    if t.kind == "rollup":
        sd = t.set_def or {}
        lf = "label" if set_view is not None else (sd.get("label") or "label")
        message = rollup_message(d, rows, lf)
    dynamic = None
    crossed: dict[str, str] = {}
    if bound_values is not None:
        from netmon.infra.collector import bounds

        dynamic = bounds.dynamic_bounds(defs, bound_values[0], bound_values[1])
        for i, c in enumerate(defs):
            if t.kind == "instance":
                if bounds.skipped(c, rows, bound_values[1]):  # no value, no status, no alert
                    values[i] = ChannelValue(str(c["key"]), None)
            else:
                kept = bounds.kept_rows(c, rows, bound_values[1])
                if kept is not None and len(kept) != len(rows):  # the listed rows left out
                    values[i] = compute_channel(
                        c, kept, state, now, sensor_state=sensor_state,
                        forecast_settings=forecast_settings,
                    )  # fmt: skip
            st = bounds.status_from(c, bound_values[1])
            if st is not None:
                crossed[str(c["key"])] = st
    ev = evaluate_values(
        values, channel_rows, float(q.duration_ms), at, message=message, dynamic=dynamic,
        crossed=crossed or None,
    )  # fmt: skip
    return ev


async def apply_batch(rt: Any, batch: list[WriteItem], *, unknown_on_failure: bool = True) -> int:
    """Write one batch in one transaction (see the module docstring). Returns the number of
    measurement rows written."""
    from sqlalchemy import insert, select

    from netmon.infra.sets import executor as sets_exec
    from netmon.models import Device, Sensor, TemplateBinding
    from netmon.poller.processor import _measurements
    from netmon.services import dependencies
    from netmon.services import events as events_svc
    from netmon.services.sensors import effective_paused
    from netmon.services.serialize import iso

    sensor_ids = sorted({t.sensor_id for it in batch for t in it.targets})
    device_ids = sorted({it.result.device_id for it in batch})
    updates: list[dict[str, Any]] = []
    events: list[Any] = []
    noise_pairs: list[tuple[Any, Any]] = []
    confirmed: list[Any] = []
    state_frames: list[dict[str, Any]] = []
    rows: list[dict[str, Any]] = []
    noise = getattr(rt, "event_noise", None)
    async with rt.sessionmaker() as session:
        # lock order root first (infra.inventory.locks): groups -> devices -> every binding of
        # the batch (+ roots, + the vSphere sources) -> the sensors below; a device or binding
        # delete waits at the root instead of deadlocking at a sensor (40P01)
        from netmon.infra.inventory import locks

        await locks.lock_batch(
            session,
            device_ids=device_ids,
            sensor_ids=sensor_ids,
            binding_ids={
                int(b)
                for it in batch
                for b in [
                    *(t.binding_id for t in it.targets),
                    *(q.binding_id for q in it.result.results or []),
                ]
                if b is not None
            },
            vsphere_device_ids=[
                it.result.device_id for it in batch if it.result.source == "vsphere"
            ],
            inventory_device_ids=[
                it.result.device_id for it in batch if it.result.inventory is not None
            ],
        )
        sensors = {
            s.id: s
            for s in (
                await session.execute(
                    select(Sensor)
                    .where(Sensor.id.in_(sensor_ids))
                    .order_by(Sensor.id)
                    .with_for_update()
                )
            ).scalars()
        }
        devices = {
            d.id: d
            for d in (
                await session.execute(select(Device).where(Device.id.in_(device_ids)))
            ).scalars()
        }
        # [infra-S7] sets over for_each queries: one union result per set (before the join / sync)
        from netmon.infra.sets import foreach as sets_foreach

        await sets_foreach.add_unions(session, batch)
        # [infra-S6] the organisation join (IT.11.8): `exchange_org` rows gain their derived
        # fields before the set sync and the evaluation (nothing read twice)
        from netmon.infra.exchange import join as exchange_join

        await exchange_join.enrich(session, batch, sets_exec.tracker_for(rt))
        # [F0-05] instance sets fed by this batch: attribute refresh, due syncs (same transaction)
        sets_out = await sets_exec.process(session, rt, batch, devices=devices)
        events.extend(sets_out.events)
        parents: dict[int, Any] = {}
        # [F0-08] member statuses of a failed collection follow per-device alert grouping
        grouped = await _grouping_effective(session, batch, devices)
        # [infra-S1] the vSphere inventory step (S1-08): settings read once per batch
        inv_outcomes: list[Any] = []
        marks_changed: list[int] = []  # [infra-S1] S1-09 devices whose warning mark changed
        inv_values: dict[str, Any] | None = None
        fc_settings: Any = None  # [infra-S1] S1-15 forecast settings, read once per batch
        # [infra-S2] S2-06 stored cursors (one upsert per batch) and the vendor-event
        # declarations (one SELECT, only while infra_storage is ON and a result has rows)
        # [infra-S3] S3-09: Windows event logs too (`winrm`, while infra_servers is ON)
        from netmon.infra import vendor_events as st_events
        from netmon.infra.servers import servers_on
        from netmon.infra.storage import storage_on

        gated = {"storage_api": storage_on(rt), "winrm": servers_on(rt)}
        ev_on = {src for src, on in gated.items() if on}
        advanced = await st_events.store_cursors(  # OFF: a gated source's cursor never advances
            session,
            [
                q
                for it in batch
                if gated.get(it.result.source, True)
                for q in it.result.results or []
            ],
        )
        decls: dict[tuple[int, str], Any] = {}
        ev_max = 0
        ev_batch = [it for it in batch if it.result.source in ev_on]
        if any(q.rows for it in ev_batch for q in it.result.results or []):
            decls = await st_events.declarations(
                session, [q.binding_id for it in ev_batch for q in it.result.results or []]
            )
            if decls:
                from netmon.services import settings as settings_svc

                ev_max = int(await settings_svc.get(session, "infra_vendor_events_max_per_poll"))
        # [infra-S5] setting-bound thresholds: the settings and the bindings' params once per
        # batch, and only when a target of the batch has such a bound
        bound_params: dict[int, Any] | None = None
        bound_settings: dict[str, Any] | None = None
        if any(_target_has_refs(t) for it in batch for t in it.targets):
            from netmon.services import settings as settings_svc

            if inv_values is None:
                inv_values = await settings_svc.get_all(session)
            bound_settings = inv_values
            bids = sorted({t.binding_id for it in batch for t in it.targets if t.binding_id})
            bound_params = {
                int(r.id): dict(r.params or {})
                for r in await session.execute(
                    select(TemplateBinding.id, TemplateBinding.params).where(
                        TemplateBinding.id.in_(bids)
                    )
                )
            }
        bo_settings = None
        if any(it.result.outcome == "failed" for it in batch):
            from netmon.infra import backoff

            bo_settings = await backoff.settings(session)
        for item in batch:
            res = item.result
            dev = devices.get(res.device_id)
            if dev is None:
                continue
            at = _checked_at(res)
            if res.inventory is not None:  # [infra-S1] S1-08 (may fail the result: flood guard)
                from netmon.infra.inventory import sources as inv_sources
                from netmon.infra.inventory import writer as inv_writer

                if inv_sources.vsphere_on(rt):
                    if inv_values is None:
                        from netmon.services import settings as settings_svc

                        inv_values = await settings_svc.get_all(session)
                    item, inv_out = await inv_writer.apply_item(session, rt, item, dev, inv_values)
                    if inv_out is not None:
                        inv_outcomes.append(inv_out)
                    res = item.result
            # [F0-08] the collection state (and the authentication back-off) first: a paused
            # credential gives the collection-status sensor its "paused" message
            frame, item = await _collection_state(session, rt, item, dev, bo_settings)
            res = item.result
            if res.source == "vsphere":  # [infra-S1] host devices collecting through a vCenter
                from netmon.infra.inventory import sources as inv_sources
                from netmon.infra.inventory import writer as inv_writer

                await inv_writer.mirror_via_state(session, dev.id, res.source)
                if await inv_sources.apply_result(session, rt, dev, res):  # S1-09
                    marks_changed.append(dev.id)
            elif res.source == "storage_api":  # [infra-S2] S2-07 the storage privilege state
                from netmon.infra.storage import sources as st_sources

                if await st_sources.apply_result(session, rt, dev, res):
                    marks_changed.append(dev.id)
            elif res.source == "winrm":  # [infra-S3] S3-08 the server's privilege state
                from netmon.infra.servers import hosts as server_hosts

                if await server_hosts.apply_result(session, rt, dev, res):
                    marks_changed.append(dev.id)
            elif res.source == "db":  # [infra-S5] S5-08 instance facts, privileges, AG offers
                from netmon.infra.sql import store as sql_store

                if await sql_store.apply_result(session, rt, dev, res):
                    marks_changed.append(dev.id)
            elif res.source in ("ldap", "psrp"):  # [infra-S6] member notices, cmdlet privileges
                from netmon.infra.exchange import store as exchange_store

                mark, ex_events = await exchange_store.apply_result(session, rt, dev, res)
                events.extend(ex_events)
                if mark:
                    marks_changed.append(dev.id)
            if res.source == "winrm":  # [infra-S7] S7-07 farm member notices, builds seen
                from netmon.infra.sharepoint import store as sharepoint_store

                events.extend(await sharepoint_store.apply_result(session, rt, dev, res))
            if frame is not None:
                state_frames.append(frame)
            item_unknown = unknown_on_failure and not grouped.get(dev.id, False)
            in_maint = rt.maintenance is not None and rt.maintenance.in_maintenance(dev.id)
            views = sets_out.for_item(item)
            inst_values: dict[tuple[int, str], dict[str, dict[str, float | None]]] = {}
            # instance sensors before rollups: a rollup over `channel.*` reads their new values
            for t in sorted(item.targets, key=lambda x: x.kind == "rollup"):
                s = sensors.get(t.sensor_id)
                if s is None or effective_paused(s, dev):
                    continue  # deleted or paused meanwhile: nothing to write for it
                state = dict(s.state or {})
                rate_state = dict(state.get("infra_rate") or {})
                vk = (t.binding_id, str((t.set_def or {}).get("id")))
                if fc_settings is None and _has_forecast(t):  # [infra-S1] S1-15, once a batch
                    from netmon.infra.sets import forecast as fc
                    from netmon.services import settings as settings_svc

                    fc_settings = fc.Settings.of(
                        inv_values
                        if inv_values is not None
                        else await settings_svc.get_all(session)
                    )
                ev = evaluate_target(
                    t,
                    item,
                    list(s.channels),
                    rate_state,
                    unknown_on_failure=item_unknown,
                    set_view=views.get(vk) if t.kind in ("instance", "rollup") else None,
                    channel_values=inst_values.get(vk),
                    sensor_state=state,
                    forecast_settings=fc_settings,
                    bound_values=(
                        (bound_params.get(t.binding_id) or {}, bound_settings)
                        if bound_params is not None and bound_settings is not None
                        else None
                    ),
                )
                if t.kind == "instance":
                    if ev.ok:
                        inst_values.setdefault(vk, {})[str(t.instance)] = {
                            c.key: c.value for c in ev.channels
                        }
                    if ev.status == "down" and s.last_check_at is None:
                        # design § 3.4 rule 2: a new instance sensor gets one interval of grace
                        # before `down` counts for alerting
                        ev.status = "unknown"
                        ev.message = (
                            f"New instance, confirming at the next collection: {ev.message}"
                        )
                if rate_state != (state.get("infra_rate") or {}):
                    state["infra_rate"] = rate_state
                if bound_params is not None and bound_settings is not None:
                    # [infra-S5] the effective setting-bound thresholds and their source, as
                    # evaluated now (shown by the API with the channels)
                    from netmon.infra.collector import bounds as cb

                    eff = cb.effective(
                        _target_defs(t),
                        {c.key: c for c in s.channels},
                        bound_params.get(t.binding_id) or {},
                        bound_settings,
                    )
                    if eff and state.get("infra_bounds") != eff:
                        state["infra_bounds"] = eff
                if state != (s.state or {}):  # rate state, [infra-S1] forecast rings
                    s.state = state
                if ev.status == "down":
                    if dev.id not in parents:
                        parents[dev.id] = await dependencies.parent_state(session, dev)
                    ps = parents[dev.id]
                    if ps is not None and ps.down:
                        ev.status = "unreachable"
                        ev.message = dependencies.unreachable_message(ps.name, ev.message)
                for c in ev.channels:
                    if c.value is not None and ev.ok:
                        rows.append(
                            {"time": at, "sensor_id": s.id, "channel": c.key, "value": c.value}
                        )
                by_key = {c.key: c for c in s.channels}
                for c in ev.channels:
                    row = by_key.get(c.key)
                    if row is not None:
                        row.last_value = c.value
                        row.status = c.status
                old = s.status
                s.status = ev.status
                s.status_message = (ev.message or "")[:4000]
                s.last_check_at = at
                event = None
                if old != ev.status:
                    s.last_status_change_at = at
                    event = await events_svc.add_status_change(
                        session,
                        sensor=s,
                        device=dev,
                        old_status=old,
                        new_status=ev.status,
                        message=s.status_message,
                        time=at,
                        in_maintenance=in_maint,
                    )
                    if noise is not None:
                        noise_pairs.append((event, await noise.on_change(session, s, event, at)))
                    else:
                        events.append(event)
                elif noise is not None:
                    confirmed.extend(await noise.on_same(session, s, at))
                updates.append(
                    {
                        "id": s.id,
                        "device_id": s.device_id,
                        "status": s.status,
                        "status_message": s.status_message,
                        **status_codes.field(
                            "status_message_code", status_codes.sensor_code(s)
                        ),  # [1.11 F]
                        # finding 8: en / he of the message (as GET /api/sensors)
                        "status_message_l10n": sensor_texts.status_message_l10n(s.status_message),
                        "last_check_at": iso(at),
                        "status_changed": event is not None,
                        "acknowledged": s.ack_at is not None,
                        "channels": [
                            {"key": c.key, "value": c.value, "status": c.status}
                            for c in ev.channels
                        ],
                    }
                )
        if decls:  # [infra-S2] S2-06 vendor events (published with the batch's events)
            for item in ev_batch:
                dev = devices.get(item.result.device_id)
                if dev is not None and item.result.outcome != "failed":
                    events.extend(
                        await st_events.write_events(
                            session,
                            item,
                            dev,
                            sensors,
                            decls,
                            advanced,
                            ev_max,
                            _checked_at(item.result),
                        )
                    )
        # [infra-S4] S4-04 binding facts declared by the template (`facts`), same transaction
        await apply_facts(session, batch)
        if rows:
            await session.execute(insert(_measurements()), rows)
        await session.commit()
    for u in updates:
        rt.hub.broadcast("sensor.update", u)
    for shown in confirmed:
        from netmon.services.serialize import event_out

        rt.hub.broadcast("event.created", event_out(shown))
    if events:
        events_svc.published(rt, events)
    for event, decision in noise_pairs:
        events_svc.published(rt, [event], broadcast=decision is None or decision.visible)
        if decision is not None and noise is not None:
            noise.publish(event, decision)
    for frame in state_frames:
        rt.hub.broadcast("infra.collection", frame)
    sets_exec.after_commit(rt, sets_out)
    for did in marks_changed:  # [infra-S1] the tree reloads: the mark is not in live frames
        rt.config_changed("device", did, "updated")
    if getattr(rt, "_infra_sql_pending", None):  # [infra-S5] S5-09 AG events / frames
        from netmon.infra.sql import ag as sql_ag

        sql_ag.flush_events(rt)
    if getattr(rt, "_infra_sharepoint_frames", None):  # [infra-S7] farm frames
        from netmon.infra.sharepoint import store as sharepoint_store

        sharepoint_store.flush_frames(rt)
    if getattr(rt, "_infra_exchange_frames", None):  # [infra-S6] organisation frames
        from netmon.infra.exchange import store as exchange_store

        exchange_store.flush_frames(rt)
    if inv_outcomes:  # [infra-S1]
        from netmon.infra.inventory import writer as inv_writer

        inv_writer.after_commit(rt, inv_outcomes)
    clusters = [it.cluster_binding for it in batch if it.cluster_binding]
    if clusters:  # [infra-S4] S4-06 the bind-time node choice, new / evicted node notices
        from netmon.infra.servers import cluster as cluster_nodes
        from netmon.infra.servers import servers_on

        if servers_on(rt):
            cluster_nodes.after_write(rt, clusters)
    return len(rows)


async def apply_facts(session: Any, batch: list[WriteItem]) -> int:
    """[infra-S4] S4-04: once per (binding, collection) whose snapshot declares `facts`, the
    binding's `detected_facts` from this collection's results (`bindings.facts.facts_from`: only
    an `ok`, not truncated result sets a fact — an error or a timeout never flips it); written
    only when it changes. One SELECT per batch, and only when the batch has an `ok` result.
    Returns the number of bindings updated."""
    import json

    from sqlalchemy import text

    from netmon.infra.bindings.facts import facts_from

    per: list[tuple[int, dict[str, QueryResult]]] = []
    for item in batch:
        by_binding: dict[int, dict[str, QueryResult]] = {}
        for q in item.result.results or []:
            by_binding.setdefault(q.binding_id, {})[q.query_id] = q
        per.extend(by_binding.items())
    if not any(q.status == "ok" for _bid, rs in per for q in rs.values()):
        return 0
    ids = sorted({bid for bid, _rs in per if bid > 0})
    rows = await session.execute(
        text(
            "SELECT id, resolved->'facts' AS facts, detected_facts FROM template_bindings "
            "WHERE id = ANY(:ids) AND resolved ? 'facts'"
        ),
        {"ids": ids},
    )
    known: dict[int, list[Any]] = {}
    for r in rows:
        declared = json.loads(r.facts) if isinstance(r.facts, str) else r.facts
        prev = (
            json.loads(r.detected_facts) if isinstance(r.detected_facts, str) else r.detected_facts
        )
        known[r.id] = [declared, prev]
    changed: dict[int, dict[str, Any]] = {}
    for bid, results in per:
        if bid not in known:
            continue
        new = facts_from(known[bid][0], results, known[bid][1])
        if new is not None:
            known[bid][1] = new
            changed[bid] = new
    for bid in sorted(changed):  # binding id order (lock order)
        await session.execute(
            text(
                "UPDATE template_bindings SET detected_facts = CAST(:new AS jsonb) WHERE id = :id"
            ),
            {"new": json.dumps(changed[bid]), "id": bid},
        )
    return len(changed)


_UPSERT_STATE = """
INSERT INTO infra_collection_state AS s (device_id, source, state, last_success_at,
    last_attempt_at, error_step, error_class, error, auth_failures, credential_ref)
VALUES (:device_id, :source, :state, :last_success_at, :at, :error_step, :error_class, :error,
    :auth_inc, :credential_ref)
ON CONFLICT (device_id, source) DO UPDATE SET
    state = CASE WHEN s.state IN ('backoff', 'disabled') AND EXCLUDED.state = 'failed'
                 THEN s.state ELSE EXCLUDED.state END,
    last_success_at = COALESCE(EXCLUDED.last_success_at, s.last_success_at),
    last_attempt_at = EXCLUDED.last_attempt_at,
    error_step = EXCLUDED.error_step,
    error_class = EXCLUDED.error_class,
    error = EXCLUDED.error,
    auth_failures = CASE WHEN :auth_inc > 0 THEN LEAST(s.auth_failures + 1, 32767)
                         WHEN EXCLUDED.state = 'ok' THEN 0
                         ELSE s.auth_failures END,
    credential_ref = EXCLUDED.credential_ref
RETURNING (SELECT state FROM infra_collection_state
           WHERE device_id = :device_id AND source = :source) AS old_state,
    s.state, s.last_success_at, s.last_attempt_at, s.error_step, s.error_class, s.error,
    s.backoff_until, s.credential_ref
"""


async def _grouping_effective(
    session: Any, batch: list[WriteItem], devices: Mapping[int, Any]
) -> dict[int, bool]:
    """[F0-08] device id -> per-device alert grouping in effect, for the devices of the failed
    collections of `batch` (data-model § Collection status sensor: with grouping the members
    read `down` with the cause and go out as one grouped message; without it `unknown`
    when `infra_unknown_on_collection_failure` is ON)."""
    ids = {it.result.device_id for it in batch if it.result.outcome == "failed"}
    ids &= set(devices)
    if not ids:
        return {}
    from netmon.services import alert_grouping
    from netmon.services import settings as settings_svc

    glob = alert_grouping.glob_of(await settings_svc.get_all(session))
    eff = await alert_grouping.effective(session, ids, glob)
    return {did: e.effective for did, e in eff.items()}


async def _collection_state(
    session: Any, rt: Any, item: WriteItem, dev: Any, bo_settings: Any = None
) -> tuple[dict | None, WriteItem]:
    """Upsert `infra_collection_state` of (device, source). Only authentication failures count
    towards back-off (`no_credentials` and timeouts never do). [F0-08] The back-off state
    machine (`infra.backoff`) runs here; while the pair or its credential is paused the
    result's message becomes "… authentication failed — paused 1 h to avoid locking the
    account" (returned in the item). A change of state writes an `infra_collection` event;
    returns (the `infra.collection` frame on a change else None, the item)."""
    from sqlalchemy import text

    from netmon.services import events as events_svc

    res = item.result
    at = _checked_at(res)
    failed = res.outcome == "failed"
    err = res.error
    params = {
        "device_id": dev.id,
        "source": res.source,
        # [infra-S1] S1-09: an account with excess privileges, not accepted: `blocked`
        "state": (
            "blocked"
            if failed and err is not None and err.cls == "excess_privileges"
            else ("failed" if failed else "ok")
        ),
        "last_success_at": None if failed else at,
        "at": at,
        "error_step": err.step if failed and err else None,
        "error_class": err.cls if failed and err else None,
        "error": (err.message[:300] if failed and err else None),
        "auth_inc": 1 if res.auth_failed and (err is None or err.cls != "no_credentials") else 0,
        "credential_ref": item.credential_ref,
    }
    row = dict((await session.execute(text(_UPSERT_STATE), params)).mappings().one())
    everywhere = False
    if failed and bo_settings is not None:
        from netmon.infra import backoff
        from netmon.infra import credentials as cr
        from netmon.infra.bindings.service import SOURCE_LABELS

        until = await backoff.after_result(
            session,
            rt,
            device_id=dev.id,
            source=res.source,
            ref=item.credential_ref,
            outcome=res.outcome,
            error_class=params["error_class"],
            attempted_auth_failure=bool(params["auth_inc"]),
            now=at,
            s=bo_settings,
        )
        paused = await backoff.blocked(
            session, dev.id, res.source, item.credential_ref, at, bo_settings.enabled
        )
        everywhere = paused is not None and paused.everywhere
        if paused is not None or until is not None:
            label = SOURCE_LABELS.get(res.source, res.source)
            when = paused.until if paused is not None else until
            msg = cr.paused_message(label, when, at)
            if paused is not None and paused.everywhere:
                msg += " (this credential is paused on every device)"
            if res.error is not None:
                res = dataclasses.replace(res, error=dataclasses.replace(res.error, message=msg))
                item = dataclasses.replace(item, result=res)
            await session.execute(
                text(
                    "UPDATE infra_collection_state SET state = 'backoff', error = :e "
                    "WHERE device_id = :d AND source = :s"
                ),
                {"e": msg[:300], "d": dev.id, "s": res.source},
            )
            row["state"], row["error"], row["backoff_until"] = "backoff", msg[:300], when
    old = row["old_state"]
    if old == row["state"]:
        return None, item
    from netmon.infra import event_texts  # en / he templates (`Event.message_l10n`)
    from netmon.infra.bindings.service import SOURCE_LABELS

    label = SOURCE_LABELS.get(res.source, res.source)

    def text_of(key: str, **v: Any) -> str:
        return event_texts.render("infra_collection", key, source=label, device=dev.name, **v)["en"]

    if row["state"] == "failed" and old in (None, "ok"):
        msg = text_of("failed", error=params["error"] or "failed")
    elif row["state"] == "ok" and old is not None:
        msg = text_of("ok_again")
    elif row["state"] == "backoff":  # credentials.paused_message (+ everywhere), then the device
        msg = f"{row['error']} ({dev.name})"
    elif row["state"] == "blocked":  # [infra-S1] S1-09
        msg = text_of("blocked", error=params["error"] or "")
    else:
        msg = ""
    if msg:
        await events_svc.add_event(
            session,
            "infra_collection",
            msg[:4000],
            device_id=dev.id,
            device_name=dev.name,
            group_id=dev.group_id,
        )
    from netmon.infra import credentials as cr
    from netmon.infra import texts

    labels = {}
    if row["credential_ref"]:
        labels = await cr.credential_labels(session, {row["credential_ref"]})
    frame = texts.state_out(
        {**row, "device_id": dev.id, "source": res.source},
        labels,
        now=at,
        everywhere=everywhere,
    )
    return frame, item
