"""[ops] `rt.operations`: one row per long user action (architecture § 18.2).

Write path (data-model § [ops] "What the service writes when"):

- `start`: one INSERT in its own session and transaction, then `operation.update` and a summary.
- `Handle.progress` / `fail_item` / `set_result` / `set_target`: memory only, O(1). The flush
  loop writes every dirty operation in ONE ``UPDATE … FROM unnest(…)`` and the new failure
  details in ONE INSERT every `operations_flush_interval_s`; it sends at most one progress
  frame per operation per `operations_frame_interval_ms` (the latest values; the last change
  always within one interval) and at most one summary per user per interval (one indexed
  query per user).
- `running()`, a cancel request and `finish` are written at once and their frames sent at once.
- `finish` is idempotent and never raises; 3 attempts, then kept in memory and retried by
  every flush (a crash before it lands leaves the row unfinished → `interrupted` at the next
  start).

Timestamps written by the service have millisecond precision so that a `finished_before`
value a browser sends back (JavaScript dates hold milliseconds) matches the row exactly.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import json
import logging
import time
import uuid
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal

from sqlalchemy import text

from netmon.api.errors import ApiError
from netmon.operations import registry, sanitize
from netmon.operations.files import ExportStore
from netmon.operations.registry import ACTIVE, ERROR_CODES, TERMINAL, Kind

if TYPE_CHECKING:
    from netmon.runtime import Runtime

log = logging.getLogger("netmon.operations")

Terminal = Literal["succeeded", "partial", "failed", "cancelled", "interrupted"]

# code defaults of the settings the service reads (netmon.schemas.operations.SETTINGS_DEFAULTS)
FLUSH_INTERVAL_S = 2.0
FRAME_INTERVAL_S = 0.5
FAILURE_DETAILS_MAX = 1000
RESULT_DETAILS_MAX = 10_000
RETENTION_DAYS = 30
EXPORTS_RETENTION_HOURS = 72
EXPORTS_CONCURRENCY = 2
PURGE_BATCH = 5000
_WARN_EVERY_S = 60.0
_FINISH_ATTEMPTS = 3
FINISH_RETRY_DELAY_S = 0.5  # a failed finish write waits 0.5 s, then 1 s, before the next attempt
STOP_WRITE_TIMEOUT_S = 10.0  # one batched write at shutdown (systemd stops after 90 s)
ACTIVE_MAX_PER_USER = 20  # operations_active_max_per_user (0 = off)
LIMIT_LOCK_CLASS = 727031  # pg_advisory_xact_lock(class, user id): one start per user at a time
ROLE_TTL_S = 1.0  # owners' roles used by frames are re-read at most this often (one query)


@dataclass(frozen=True)
class Target:
    type: str
    id: int | None
    name: str | None


@dataclass(frozen=True)
class ResultRef:
    type: str
    id: int | None = None
    key: str | None = None


@dataclass(frozen=True)
class FileSpec:
    """An export kind's file: the download name, its media type and the stored extension."""

    name: str
    media_type: str
    ext: str


def now_ms() -> datetime:
    t = datetime.now(UTC)
    return t.replace(microsecond=t.microsecond - t.microsecond % 1000)


def iso_ms(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    dt = dt.astimezone(UTC)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def _target_tuple(t: Target | None) -> tuple[str | None, int | None, str | None]:
    if t is None:
        return None, None, None
    return t.type, t.id, sanitize.name(t.name)


def _result_tuple(r: ResultRef | None) -> tuple[str | None, int | None, str | None]:
    if r is None:
        return None, None, None
    key = r.key[: sanitize.MAX_RESULT_KEY] if r.key is not None else None
    return r.type, r.id, key


class Handle:
    """One live operation of this process. `id` None = detached (every method a no-op)."""

    def __init__(
        self,
        svc: OperationsService | None = None,
        id: int | None = None,  # noqa: A002 - the contract's attribute name
        *,
        user_id: int = 0,
        kind: Kind | None = None,
        role: str | None = None,
        origin: str = "user",
        params: dict[str, Any] | None = None,
        has_input: bool = False,
        target: Target | None = None,
        state: str = "running",
        total: int | None = None,
        result: ResultRef | None = None,
        file: FileSpec | None = None,
        file_rel: str | None = None,
        request_id: str | None = None,
        created_at: datetime | None = None,
        started_at: datetime | None = None,
    ) -> None:
        self._svc = svc
        self.id = id
        self.user_id = user_id
        self.kind = kind
        self.role = role
        self.origin = origin
        self.params = params or {}
        self.has_input = has_input
        self.target = target
        self.state = state
        self.done = 0
        self.total = total
        self.counters: dict[str, int] = {}
        self.failures_total = 0
        self.failures_stored = 0
        self._pending: list[tuple[Any, ...]] = []  # failure rows not yet written
        self.results_total = 0
        self.results_stored = 0
        self._pending_results: list[tuple[Any, ...]] = []  # result rows not yet written
        self.warnings: list[dict[str, Any]] = []  # [ops] x [infra-S7] stored ones (sanitized)
        self.warnings_total = 0
        self._warned_outcomes: set[str] = set()
        self.error_code: str | None = None
        self.error: str | None = None
        self.result = result
        self.file = file
        self.file_rel = file_rel
        self.file_state = "building" if file is not None else None
        self.file_size: int | None = None
        self.file_expires_at: datetime | None = None
        self._file_ready = False
        self.request_id = request_id
        self.cancel_requested_at: datetime | None = None
        self.created_at = created_at or now_ms()
        self.started_at = started_at
        self.updated_at = self.created_at
        self.finished_at: datetime | None = None
        self.result_available = True
        self._cancel_fns: list[Callable[[], Awaitable[None] | None]] = []
        self._cancel_blocked = False
        self._finished = id is None
        self.gone = False  # the row was deleted (its owner deleted): every method is a no-op
        self.last_frame = 0.0
        self.extra: dict[str, Any] = {}

    # ------------------------------------------------------------------ status
    def __repr__(self) -> str:
        k = self.kind.name if self.kind else None
        return f"<Handle {self.id} {k} {self.state}>"

    @property
    def detached(self) -> bool:
        return self.id is None

    @property
    def finished(self) -> bool:
        return self._finished

    @property
    def cancel_requested(self) -> bool:
        """The owner asked to cancel, or the server is stopping (a background kind stops
        between batches either way; `finish("cancelled")` while stopping without a request is
        stored as `interrupted` / `shutdown`)."""
        if self.id is None:
            return False
        svc = self._svc
        return (
            self.cancel_requested_at is not None
            or self.gone
            or bool(svc is not None and svc.stopping)
        )

    def can_cancel(self) -> bool:
        """The kind can be cancelled and this handle can act on a request right now."""
        if self.id is None or self._finished or self._cancel_blocked or self.kind is None:
            return False
        if not self.kind.cancel:
            return False
        return bool(self._cancel_fns) or self.kind.api

    # ------------------------------------------------------------------ sync, O(1)
    def running(self) -> None:
        """queued → running: written and sent at once."""
        if self.id is None or self._finished or self.state != "queued":
            return
        self.state = "running"
        self.started_at = self.updated_at = now_ms()
        assert self._svc is not None
        self._svc._state_changed(self)

    def progress(
        self,
        done: int | None = None,
        total: int | None = None,
        *,
        add: int = 0,
        counters: Mapping[str, int] | None = None,
        inc: Mapping[str, int] | None = None,
    ) -> None:
        if self.id is None or self._finished:
            return
        if done is not None:
            self.done = max(0, int(done))
        if add:
            self.done += int(add)
        if total is not None:
            self.total = max(0, int(total))
        if counters is not None:
            self.counters = sanitize.counters(self._counter_keys(), counters)
        if inc:
            keys = self._counter_keys()
            c = self.counters
            for k, v in inc.items():
                if k in keys:
                    c[k] = max(0, c.get(k, 0) + int(v))
        assert self._svc is not None
        self._svc._touch(self)

    def warn(self, items: Iterable[Mapping[str, Any]]) -> None:
        """[ops] x [infra-S7] Non-blocking notices of this operation (`{code, message, params}`,
        `sanitize.WARNING_PARAMS`): every known one counts in `warnings_total`, the first
        `sanitize.MAX_WARNINGS` are stored. Written with the next flush / the finish; never a
        secret (ids and names only)."""
        if self.id is None or self._finished:
            return
        for item in items:
            w = sanitize.warning(item)
            if w is None:
                continue
            self.warnings_total += 1
            if len(self.warnings) < sanitize.MAX_WARNINGS:
                self.warnings.append(w)
        assert self._svc is not None
        self._svc._touch(self)

    def fail_item(
        self,
        *,
        name: str,
        code: str,
        message: str | None = None,
        item_type: str | None = None,
        item_id: int | None = None,
    ) -> None:
        if self.id is None or self._finished:
            return
        assert self._svc is not None
        self.failures_total += 1
        if self.failures_stored < self._svc.failure_details_max:
            self.failures_stored += 1
            self._pending.append(
                (
                    self.id,
                    self.failures_stored,
                    sanitize.name(item_type, 64) if item_type else None,
                    int(item_id) if item_id is not None else None,
                    sanitize.name(name) or "?",
                    sanitize.code(code),
                    sanitize.message_text(message),
                )
            )
        self._svc._touch(self)

    def add_result(
        self,
        *,
        outcome: str,
        name: str,
        item_type: str | None = None,
        item_id: int | None = None,
        code: str | None = None,
        message: str | None = None,
        detail: Mapping[str, Any] | None = None,
    ) -> None:
        """A per-item result (api.md § Item results): memory only, O(1); written by the flush.
        Only the kind's outcomes and `detail` keys are kept; the first
        `operations_result_details_max` are stored, `results_total` counts every one."""
        if self.id is None or self._finished or self.kind is None:
            return
        if outcome not in self.kind.result_outcomes:
            if outcome not in self._warned_outcomes:
                self._warned_outcomes.add(outcome)
                log.warning(
                    "operation %s: result outcome %r is not one of %s (dropped)",
                    self.id,
                    outcome,
                    self.kind.name,
                )
            return
        assert self._svc is not None
        self.results_total += 1
        if self.results_stored < self._svc.result_details_max:
            self.results_stored += 1
            self._pending_results.append(
                (
                    self.id,
                    self.results_stored,
                    outcome,
                    sanitize.name(item_type, 64) if item_type else None,
                    int(item_id) if item_id is not None else None,
                    sanitize.name(name) or "?",
                    sanitize.code(code) if code is not None else None,
                    sanitize.message_text(message),
                    json.dumps(sanitize.detail(self.kind.result_detail_keys, detail)),
                )
            )
        self._svc._touch(self)

    def set_result(self, result: ResultRef) -> None:
        if self.id is None or self._finished:
            return
        self.result = result
        assert self._svc is not None
        self._svc._touch(self)

    def set_target(self, target: Target) -> None:
        if self.id is None or self._finished:
            return
        self.target = target
        assert self._svc is not None
        self._svc._touch(self)

    def on_cancel(self, fn: Callable[[], Awaitable[None] | None]) -> None:
        if self.id is None or self._finished:
            return
        self._cancel_fns.append(fn)

    def block_cancel(self) -> None:
        """From now on a cancel answers `409 not_cancellable` (tree.move: the commit started)."""
        if self.id is None or self._finished:
            return
        self._cancel_blocked = True
        assert self._svc is not None
        self._svc._touch(self)

    def file_ready(self, size: int) -> None:
        """Export kinds: the file is complete (renamed); `finish` marks it `ready`."""
        if self.id is None or self._finished:
            return
        self._file_ready = True
        self.file_size = int(size)

    def outcome(self) -> Terminal:
        """succeeded / partial / failed from the failure count (data-model § State machine)."""
        if self.failures_total == 0:
            return "succeeded"
        good = self.done - self.failures_total
        return "partial" if good > 0 else "failed"

    # ------------------------------------------------------------------ async
    async def finish(
        self,
        state: Terminal,
        *,
        error_code: str | None = None,
        error: str | None = None,
        counters: Mapping[str, int] | None = None,
        result: ResultRef | None = None,
    ) -> None:
        if self.id is None:
            return
        if self._finished:
            if not self.gone:
                log.warning("operation %s finished twice (ignored)", self.id)
            return
        assert self._svc is not None
        try:
            await self._svc._finish(self, state, error_code, error, counters, result)
        except Exception:  # noqa: BLE001 - never raises into the subsystem
            log.exception("Finishing operation %s failed", self.id)

    async def discard(self) -> None:
        """The subsystem refused to start: the row is deleted, `operation.removed` sent."""
        if self.id is None or self._finished:
            return
        assert self._svc is not None
        try:
            await self._svc._discard(self)
        except Exception:  # noqa: BLE001
            log.exception("Discarding operation %s failed", self.id)

    # ------------------------------------------------------------------ helpers
    def _counter_keys(self) -> tuple[str, ...]:
        return self.kind.counters if self.kind is not None else ()

    def row(self) -> dict[str, Any]:
        """The values of this operation as `operations` columns (frames and API overlay)."""
        tt, tid, tn = _target_tuple(self.target)
        rt_, rid, rk = _result_tuple(self.result)
        return {
            "id": self.id,
            "user_id": self.user_id,
            "kind": self.kind.name if self.kind else None,
            "origin": self.origin,
            "params": self.params,
            "has_input": self.has_input,
            "target_type": tt,
            "target_id": tid,
            "target_name": tn,
            "state": self.state,
            "progress_done": self.done,
            "progress_total": self.total,
            "counters": dict(self.counters),
            "failures_total": self.failures_total,
            "failures_stored": self.failures_stored,
            "results_total": self.results_total,
            "results_stored": self.results_stored,
            "warnings": list(self.warnings),
            "warnings_total": self.warnings_total,
            "error_code": self.error_code,
            "error": self.error,
            "result_type": rt_,
            "result_id": rid,
            "result_key": rk,
            "file_name": self.file.name if self.file else None,
            "file_media_type": self.file.media_type if self.file else None,
            "file_size": self.file_size,
            "file_state": self.file_state,
            "file_expires_at": self.file_expires_at,
            "cancel_requested_at": self.cancel_requested_at,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "updated_at": self.updated_at,
            "finished_at": self.finished_at,
            "seen_at": None,
            "dismissed_at": None,
        }


def detached() -> Handle:
    return Handle(None, None)


# ---------------------------------------------------------------------------- API shape
def feature_ok(rt: Any, kind: Kind) -> bool:
    if not kind.features:
        return True
    features = getattr(rt, "features", None)
    return features is not None and any(features.enabled(n) for n in kind.features)


def operation_out(
    row: Mapping[str, Any],
    *,
    rt: Any,
    role: str | None,
    auth_kind: str | None = "session",
    live: Handle | None = None,
    available: bool | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """api.md `Operation` from a row (DB columns or `Handle.row()`), for a caller with `role`.
    `available`: the result still exists (None = not checked: true)."""
    kind = registry.get(row["kind"]) or Kind(row["kind"], None)
    state = row["state"]
    active = state in ACTIVE
    ok = registry.allowed(kind, role, auth_kind)
    result = None
    if row.get("result_type"):
        if not ok:
            avail, reason = False, "forbidden"
        elif available is False:
            avail, reason = False, "gone"
        else:
            avail, reason = True, None
        result = {
            "type": row["result_type"],
            "id": row.get("result_id"),
            "key": row.get("result_key"),
            "available": avail,
            "reason": reason,
        }
    file = None
    fs = row.get("file_state")
    if fs is not None:
        exp = row.get("file_expires_at")
        if fs == "ready" and exp is not None and exp <= (now or datetime.now(UTC)):
            fs = "expired"
        file = {
            "name": row.get("file_name"),
            "media_type": row.get("file_media_type"),
            "size": row.get("file_size") if fs == "ready" else None,
            "state": fs,
            "expires_at": iso_ms(exp) if fs in ("ready", "expired") else None,
        }
    cancellable = bool(active and ok and kind.cancel and live is not None and live.can_cancel())
    rerun = bool(
        not active
        and kind.rerun
        and ok
        and row.get("has_input")
        and feature_ok(rt, kind)
        and registry.rerun_of(kind) is not None
    )
    params = row.get("params") or {}
    counters = row.get("counters") or {}
    return {
        "id": row["id"],
        "kind": row["kind"],
        "origin": row.get("origin") or "user",
        "params": params,
        "target": (
            {"type": row["target_type"], "id": row.get("target_id"), "name": row["target_name"]}
            if row.get("target_type")
            else None
        ),
        "state": state,
        "progress": {
            "done": int(row.get("progress_done") or 0),
            "total": row.get("progress_total"),
            "unit": kind.unit,
        },
        "counters": {k: int(v) for k, v in counters.items()},
        "failures_total": int(row.get("failures_total") or 0),
        "failures_stored": int(row.get("failures_stored") or 0),
        "results_total": int(row.get("results_total") or 0),
        "results_stored": int(row.get("results_stored") or 0),
        "warnings": list(row.get("warnings") or []),  # [ops] x [infra-S7]
        "warnings_total": int(row.get("warnings_total") or 0),
        "error_code": row.get("error_code"),
        "error": row.get("error"),
        "result": result,
        "file": file,
        "cancellable": cancellable,
        "cancel_requested": row.get("cancel_requested_at") is not None,
        "rerun": rerun,
        "created_at": iso_ms(row.get("created_at")),
        "started_at": iso_ms(row.get("started_at")),
        "updated_at": iso_ms(row.get("updated_at")),
        "finished_at": iso_ms(row.get("finished_at")),
        "seen": (not active) and row.get("seen_at") is not None,
        "dismissed": row.get("dismissed_at") is not None,
    }


# result type -> (table, id column) for `result.available`; types not listed always exist
_RESULT_TABLES: dict[str, str] = {
    "discovery_scan": "discovery_scans",
    "device": "devices",
    "group": "groups",
    "report_run": "report_runs",
    "syslog_filter": "syslog_filters",
    "template_walk": "assistant_snmp_walks",
    "incident": "assistant_incidents",
    "alert_rule": "alert_rules",
}


async def result_availability(
    session: Any, refs: list[tuple[str, int | None, str | None]]
) -> dict[tuple[str, int | None, str | None], bool]:
    """One query per result type (never per row): which results still exist."""
    out: dict[tuple[str, int | None, str | None], bool] = {}
    by_type: dict[str, list[tuple[str, int | None, str | None]]] = {}
    for ref in refs:
        by_type.setdefault(ref[0], []).append(ref)
    for typ, items in by_type.items():
        table = _RESULT_TABLES.get(typ)
        if typ == "digest":
            keys = sorted({f"digest:{k}" for _, _, k in items if k})
            found: set[Any] = set()
            if keys:
                found = {
                    r[0][len("digest:") :]
                    for r in await session.execute(
                        text(
                            "SELECT key FROM assistant_artifacts "
                            "WHERE kind = 'digest' AND key = ANY(:k)"
                        ),
                        {"k": keys},
                    )
                }
            for ref in items:
                out[ref] = ref[2] in found
            continue
        if table is None:
            for ref in items:
                out[ref] = True
            continue
        ids = sorted({i for _, i, _ in items if i is not None})
        found = set()
        if ids:
            found = {
                r[0]
                for r in await session.execute(
                    text(f"SELECT id FROM {table} WHERE id = ANY(:ids)"),  # noqa: S608 - fixed names
                    {"ids": ids},
                )
            }
        for ref in items:
            out[ref] = ref[1] is None or ref[1] in found
    return out


# ---------------------------------------------------------------------------- SQL
_SUMMARY_SQL = text(
    """
    SELECT a.running, a.queued, b.unseen, b.unseen_failed, b.unseen_partial
    FROM (SELECT count(*) FILTER (WHERE state = 'running') AS running,
                 count(*) FILTER (WHERE state = 'queued') AS queued
          FROM operations WHERE user_id = :u AND finished_at IS NULL) a,
         (SELECT count(*) AS unseen,
                 count(*) FILTER (WHERE state IN ('failed', 'interrupted')) AS unseen_failed,
                 count(*) FILTER (WHERE state = 'partial') AS unseen_partial
          FROM operations WHERE user_id = :u AND finished_at IS NOT NULL
            AND seen_at IS NULL AND dismissed_at IS NULL) b
    """
)

_INSERT_SQL = text(
    """
    INSERT INTO operations (id, user_id, kind, origin, request_id, params, input,
        target_type, target_id, target_name, state, progress_total, result_type, result_id,
        result_key, file_name, file_path, file_media_type, file_state, created_at, started_at,
        updated_at)
    OVERRIDING SYSTEM VALUE
    SELECT n.id, CAST(:uid AS integer), CAST(:kind AS text), CAST(:origin AS text),
        CAST(:rid AS uuid), CAST(:params AS jsonb), CAST(:input AS jsonb), CAST(:tt AS text),
        CAST(:tid AS bigint), CAST(:tn AS text), CAST(:state AS text), CAST(:total AS bigint),
        CAST(:rt AS text), CAST(:rsid AS bigint), CAST(:rk AS text), CAST(:fname AS text),
        CASE WHEN CAST(:fext AS text) IS NULL THEN NULL
             ELSE n.id::text || '.' || CAST(:fext AS text) END,
        CAST(:fmt AS text), CAST(:fstate AS text), CAST(:now AS timestamptz),
        CAST(:started AS timestamptz), CAST(:now AS timestamptz)
    FROM (SELECT nextval(pg_get_serial_sequence('operations', 'id')) AS id) n
    RETURNING id, file_path, (SELECT role FROM users WHERE id = CAST(:uid AS integer)) AS role
    """
)

_FLUSH_SET = """
        progress_done = v.done, progress_total = v.total, counters = v.counters::jsonb,
        failures_total = v.ft, failures_stored = v.fs, state = v.state,
        started_at = v.started, target_type = v.tt, target_id = v.tid, target_name = v.tn,
        result_type = v.rt, result_id = v.rsid, result_key = v.rk, updated_at = v.upd,
        results_total = v.rtot, results_stored = v.rst, warnings = v.warn::jsonb,
        warnings_total = v.wtot"""
_FLUSH_FROM = """
    FROM unnest(CAST(:ids AS bigint[]), CAST(:done AS bigint[]), CAST(:total AS bigint[]),
                CAST(:counters AS text[]), CAST(:ft AS bigint[]), CAST(:fs AS integer[]),
                CAST(:state AS text[]), CAST(:started AS timestamptz[]), CAST(:tt AS text[]),
                CAST(:tid AS bigint[]), CAST(:tn AS text[]), CAST(:rt AS text[]),
                CAST(:rsid AS bigint[]), CAST(:rk AS text[]), CAST(:upd AS timestamptz[]),
                CAST(:rtot AS bigint[]), CAST(:rst AS integer[]), CAST(:warn AS text[]),
                CAST(:wtot AS integer[]))
         AS v(id, done, total, counters, ft, fs, state, started, tt, tid, tn, rt, rsid, rk, upd,
              rtot, rst, warn, wtot)
    WHERE o.id = v.id AND o.finished_at IS NULL
    RETURNING o.id
"""
_FLUSH_SQL = text("UPDATE operations AS o SET" + _FLUSH_SET + _FLUSH_FROM)
# graceful stop: every remaining operation in one statement (interrupted / shutdown)
_STOP_SQL = text(
    "UPDATE operations AS o SET"
    + _FLUSH_SET
    + """, error_code = 'shutdown', error = NULL, finished_at = v.upd,
        file_state = CASE WHEN o.file_state = 'building' THEN NULL ELSE o.file_state END,
        file_size = CASE WHEN o.file_state = 'building' THEN NULL ELSE o.file_size END"""
    + _FLUSH_FROM
)

_FAILURES_SQL = text(
    """
    INSERT INTO operation_failures (operation_id, seq, item_type, item_id, item_name, code,
        message)
    SELECT v.op, v.seq, v.it, v.iid, v.nm, v.cd, v.msg
    FROM unnest(CAST(:op AS bigint[]), CAST(:seq AS integer[]),
        CAST(:it AS text[]), CAST(:iid AS bigint[]), CAST(:nm AS text[]), CAST(:cd AS text[]),
        CAST(:msg AS text[])) AS v(op, seq, it, iid, nm, cd, msg)
    WHERE EXISTS (SELECT 1 FROM operations o WHERE o.id = v.op)
    ON CONFLICT DO NOTHING
    """
)

_RESULTS_SQL = text(
    """
    INSERT INTO operation_results (operation_id, seq, outcome, item_type, item_id, item_name,
        code, message, detail)
    SELECT op, seq, oc, it, iid, nm, cd, msg, CAST(dt AS jsonb)
    FROM unnest(CAST(:op AS bigint[]), CAST(:seq AS integer[]), CAST(:oc AS text[]),
        CAST(:it AS text[]), CAST(:iid AS bigint[]), CAST(:nm AS text[]), CAST(:cd AS text[]),
        CAST(:msg AS text[]), CAST(:dt AS text[])) AS v(op, seq, oc, it, iid, nm, cd, msg, dt)
    WHERE EXISTS (SELECT 1 FROM operations o WHERE o.id = v.op)
    ON CONFLICT DO NOTHING
    """
)

_FINISH_SQL = text(
    """
    UPDATE operations SET state = :state, error_code = :ec, error = :err,
        progress_done = :done, progress_total = :total, counters = CAST(:counters AS jsonb),
        failures_total = :ft, failures_stored = :fs,
        results_total = :rtot, results_stored = :rst,
        warnings = CAST(:warn AS jsonb), warnings_total = :wtot,
        target_type = :tt, target_id = :tid, target_name = :tn,
        result_type = :rt, result_id = :rsid, result_key = :rk,
        started_at = COALESCE(started_at, :started), finished_at = :fin, updated_at = :fin,
        file_state = :fst, file_size = :fsz, file_expires_at = :fexp
    WHERE id = :id AND finished_at IS NULL
    RETURNING id
    """
)


def _result_params(rows: list[tuple[Any, ...]]) -> dict[str, list[Any]]:
    cols = list(zip(*rows, strict=True))
    keys = ("op", "seq", "oc", "it", "iid", "nm", "cd", "msg", "dt")
    return {k: list(c) for k, c in zip(keys, cols, strict=True)}


def _failure_params(rows: list[tuple[Any, ...]]) -> dict[str, list[Any]]:
    cols = list(zip(*rows, strict=True))
    return {
        "op": list(cols[0]),
        "seq": list(cols[1]),
        "it": list(cols[2]),
        "iid": list(cols[3]),
        "nm": list(cols[4]),
        "cd": list(cols[5]),
        "msg": list(cols[6]),
    }


class TooManyOperations(ApiError):
    """`409 too_many_operations`: the user already has `operations_active_max_per_user` queued
    or running operations they started (scheduled runs are not counted)."""

    def __init__(self, limit: int, active: int) -> None:
        super().__init__(
            409,
            "too_many_operations",
            f"You already have {active} operations queued or running (at most {limit}); "
            "wait for one to finish or cancel one",
            [{"max": limit, "active": active}],
        )


class StartError(Exception):
    """`start(strict=True)` could not write the operation row."""


# ---------------------------------------------------------------------------- service
class OperationsService:
    def __init__(self, rt: Runtime) -> None:
        self.rt = rt
        self.stopping = False
        self.flush_interval_s = FLUSH_INTERVAL_S
        self.frame_interval_s = FRAME_INTERVAL_S
        self.failure_details_max = FAILURE_DETAILS_MAX
        self.result_details_max = RESULT_DETAILS_MAX
        self.active_max_per_user = ACTIVE_MAX_PER_USER
        self.retention_days = RETENTION_DAYS
        self.exports_retention_hours = EXPORTS_RETENTION_HOURS
        self.exports_concurrency = EXPORTS_CONCURRENCY
        self.store = ExportStore(rt.settings.data_dir)
        self._live: dict[int, Handle] = {}
        self._dirty: set[Handle] = set()  # values to write
        self._frames: set[Handle] = set()  # values to send (throttled)
        self._summary_due: set[int] = set()
        self._last_summary: dict[int, float] = {}
        self._unfinished: list[Handle] = []  # finishes whose write failed (retried by flush)
        self._urgent = False
        self._next_flush = 0.0
        self._wake = asyncio.Event()
        self._lock = asyncio.Lock()
        # held by a loop pass while it sends the throttled frames / summaries, and by `idle`
        self._send_lock = asyncio.Lock()
        self._task: asyncio.Task[None] | None = None
        self._closing = False
        self._last_warn = 0.0
        self._runs: dict[int, asyncio.Future[Any]] = {}
        self._exp_running = 0
        self._exp_cond = asyncio.Condition()
        # diagnostics (tests, performance measurements)
        self.stats = {"flushes": 0, "updates": 0, "frames": 0, "summaries": 0, "role_reads": 0}
        # the owners' CURRENT roles for the permission-dependent fields of frames (`cancellable`,
        # `rerun`, `result.available`): a demoted admin's panel must not offer Cancel again
        self._roles: dict[int, str] = {}
        # monotonic time of the last role read; -inf = stale (never read, or `role_changed`).
        # Not 0.0: `time.monotonic()` has an arbitrary epoch (time since boot on Linux), so
        # `now - 0.0` may be smaller than `ROLE_TTL_S` and a demotion would be missed.
        self._roles_at = float("-inf")

    # ------------------------------------------------------------------ settings
    def configure(self, values: Mapping[str, Any]) -> None:
        def num(key: str, default: float) -> float:
            v = values.get(key)
            return float(v) if isinstance(v, int | float) and not isinstance(v, bool) else default

        self.flush_interval_s = num("operations_flush_interval_s", FLUSH_INTERVAL_S)
        self.frame_interval_s = num("operations_frame_interval_ms", FRAME_INTERVAL_S * 1000) / 1000
        self.failure_details_max = int(num("operations_failure_details_max", FAILURE_DETAILS_MAX))
        self.result_details_max = int(num("operations_result_details_max", RESULT_DETAILS_MAX))
        self.retention_days = int(num("operations_retention_days", RETENTION_DAYS))
        self.active_max_per_user = int(num("operations_active_max_per_user", ACTIVE_MAX_PER_USER))
        self.exports_retention_hours = int(num("exports_retention_hours", EXPORTS_RETENTION_HOURS))
        old = self.exports_concurrency
        self.exports_concurrency = max(1, int(num("exports_concurrency", EXPORTS_CONCURRENCY)))
        self.store.configure(
            int(num("exports_max_total_mb", self.store.max_total_mb)),
            int(num("exports_min_free_mb", self.store.min_free_mb)),
        )
        if self.exports_concurrency > old:
            self.rt.spawn(self._notify_exports())
        self._wake.set()

    # ------------------------------------------------------------------ start
    async def start(
        self,
        *,
        user_id: int,
        kind: str,
        params: Mapping[str, Any] | None = None,
        target: Target | None = None,
        total: int | None = None,
        queued: bool = False,
        origin: Literal["user", "schedule"] = "user",
        request_id: str | None = None,
        input: Mapping[str, Any] | None = None,  # noqa: A002 - the contract's name
        result: ResultRef | None = None,
        strict: bool = False,
        file: FileSpec | None = None,
    ) -> Handle:
        k = registry.get(kind)
        if k is None:
            raise ValueError(f"unknown operation kind {kind!r}")
        clean = sanitize.params(k.params, params)
        state = "queued" if queued else "running"
        now = now_ms()
        tt, tid, tn = _target_tuple(target)
        rtype, rid, rkey = _result_tuple(result)
        fname = sanitize.name(file.name, sanitize.MAX_FILE_NAME) if file else None
        origin = origin if origin in ("user", "schedule") else "user"
        limit = self.active_max_per_user if origin == "user" else 0
        try:
            async with self.rt.sessionmaker() as session:
                if limit > 0:  # serialized per user: two starts cannot both pass at limit - 1
                    await session.execute(
                        text("SELECT pg_advisory_xact_lock(:c, :u)"),
                        {"c": LIMIT_LOCK_CLASS, "u": int(user_id)},
                    )
                    active = int(
                        (
                            await session.execute(
                                text(
                                    "SELECT count(*) FROM operations WHERE user_id = :u "
                                    "AND finished_at IS NULL AND origin = 'user'"
                                ),
                                {"u": int(user_id)},
                            )
                        ).scalar()
                        or 0
                    )
                    if active >= limit:
                        raise TooManyOperations(limit, active)
                row = (
                    await session.execute(
                        _INSERT_SQL,
                        {
                            "uid": int(user_id),
                            "kind": kind,
                            "origin": origin,
                            "rid": str(uuid.UUID(str(request_id))) if request_id else None,
                            "params": json.dumps(clean),
                            "input": json.dumps(dict(input)) if input is not None else None,
                            "tt": tt,
                            "tid": tid,
                            "tn": tn,
                            "state": state,
                            "total": int(total) if total is not None else None,
                            "rt": rtype,
                            "rsid": rid,
                            "rk": rkey,
                            "fname": fname,
                            "fext": file.ext if file else None,
                            "fmt": file.media_type if file else None,
                            "fstate": "building" if file else None,
                            "now": now,
                            "started": None if queued else now,
                        },
                    )
                ).one()
                await session.commit()
        except TooManyOperations:
            raise  # refused before anything starts, whatever `strict` says
        except Exception as exc:
            if strict:
                raise
            log.warning(
                "Cannot record the operation %s (%s); the work runs without it",
                kind,
                type(exc).__name__,
            )
            return detached()
        h = Handle(
            self,
            int(row.id),
            user_id=int(user_id),
            kind=k,
            role=row.role,
            origin=origin,
            params=clean,
            has_input=input is not None,
            target=target,
            state=state,
            total=int(total) if total is not None else None,
            result=result,
            file=file,
            file_rel=row.file_path,
            request_id=request_id,
            created_at=now,
            started_at=None if queued else now,
        )
        self._live[h.id] = h  # type: ignore[index]
        self._send_now(h)
        self._schedule_summary(h.user_id)
        return h

    async def check_active_limit(self, user_id: int) -> None:
        """A pre-check for routes that write something (an audit row) before `start`: raise
        `TooManyOperations` now. `start` checks again under the per-user lock (race-safe)."""
        limit = self.active_max_per_user
        if limit <= 0:
            return
        async with self.rt.sessionmaker() as session:
            active = int(
                (
                    await session.execute(
                        text(
                            "SELECT count(*) FROM operations WHERE user_id = :u "
                            "AND finished_at IS NULL AND origin = 'user'"
                        ),
                        {"u": int(user_id)},
                    )
                ).scalar()
                or 0
            )
        if active >= limit:
            raise TooManyOperations(limit, active)

    def get(self, op_id: int) -> Handle | None:
        return self._live.get(op_id)

    def find(self, kind: str, result: ResultRef) -> list[Handle]:
        return [
            h
            for h in self._live.values()
            if h.kind is not None
            and h.kind.name == kind
            and h.result is not None
            and (h.result.type, h.result.id, h.result.key) == (result.type, result.id, result.key)
        ]

    def live_handles(self) -> list[Handle]:
        return list(self._live.values())

    # ------------------------------------------------------------------ background kinds
    async def run(
        self,
        handle: Handle,
        coro_fn: Callable[[Handle], Awaitable[None]],
        *,
        slot: Literal["exports"] | None = None,
    ) -> None:
        if handle.id is None:
            return
        task = self.rt.spawn(self._run(handle, coro_fn, slot))
        self._runs[handle.id] = task
        task.add_done_callback(lambda _t, i=handle.id: self._runs.pop(i, None))

    async def _run(
        self,
        h: Handle,
        coro_fn: Callable[[Handle], Awaitable[None]],
        slot: str | None,
    ) -> None:
        took = False
        try:
            if slot == "exports":
                async with self._exp_cond:
                    await self._exp_cond.wait_for(
                        lambda: h.cancel_requested or self._exp_running < self.exports_concurrency
                    )
                    if h.cancel_requested:
                        await h.finish("cancelled")
                        return
                    self._exp_running += 1
                    took = True
            h.running()
            await coro_fn(h)
            if not h.finished:
                if h.cancel_requested:
                    await h.finish("cancelled")
                else:
                    await h.finish(h.outcome())
        except asyncio.CancelledError:
            if not h.finished:
                await h.finish("interrupted", error_code="shutdown")
            raise
        except Exception as exc:  # noqa: BLE001
            log.exception("Operation %s (%s) failed", h.id, h.kind.name if h.kind else "?")
            if not h.finished:
                await h.finish("failed", error_code="internal", error=sanitize.exception_text(exc))
        finally:
            if took:
                async with self._exp_cond:
                    self._exp_running -= 1
                    self._exp_cond.notify_all()

    async def _notify_exports(self) -> None:
        async with self._exp_cond:
            self._exp_cond.notify_all()

    # ------------------------------------------------------------------ cancel
    async def request_cancel(self, h: Handle) -> None:
        """`POST /api/operations/{id}/cancel`: written and sent at once, then the subsystem's
        cancel functions are called (errors logged). The state changes when it finishes."""
        if h.id is None or h.finished or h.cancel_requested_at is not None:
            return
        h.cancel_requested_at = now_ms()
        try:
            async with self.rt.sessionmaker() as session:
                await session.execute(
                    text(
                        "UPDATE operations SET cancel_requested_at = :t "
                        "WHERE id = :i AND finished_at IS NULL"
                    ),
                    {"t": h.cancel_requested_at, "i": h.id},
                )
                await session.commit()
        except Exception as exc:  # noqa: BLE001 - the cancel itself still happens
            log.warning("Cannot record the cancel request of operation %s: %s", h.id, exc)
        self._send_now(h)
        for fn in list(h._cancel_fns):  # noqa: SLF001
            try:
                res = fn()
                if inspect.isawaitable(res):
                    await res
            except Exception:  # noqa: BLE001
                log.exception("Cancelling operation %s failed", h.id)
        await self._notify_exports()

    # ------------------------------------------------------------------ internals
    def _touch(self, h: Handle) -> None:
        """O(1): mark the values dirty for the next flush and the next frame."""
        self._dirty.add(h)
        if h not in self._frames:
            self._frames.add(h)
            if not self._wake.is_set():
                self._wake.set()

    def _state_changed(self, h: Handle) -> None:
        self._dirty.add(h)
        self._urgent = True
        self._send_now(h)
        self._schedule_summary(h.user_id)
        self._wake.set()

    def _schedule_summary(self, user_id: int) -> None:
        self._summary_due.add(user_id)
        self._wake.set()

    def _frame(self, h: Handle) -> dict[str, Any]:
        op = operation_out(
            h.row(),
            rt=self.rt,
            role=self._roles.get(h.user_id, h.role),
            live=None if h.finished else h,
            available=h.result_available,
        )
        return {"id": h.id, "operation": op}

    async def _refresh_roles(
        self, now: float, force: bool = False, extra: int | None = None
    ) -> None:
        """Re-read the roles of the owners of live operations: one query for all of them, at
        most every `ROLE_TTL_S` while frames are waiting (never one per frame)."""
        if not self._live and extra is None:
            self._roles.clear()
            return
        if not force and (not self._frames or now - self._roles_at < ROLE_TTL_S):
            return
        self._roles_at = now
        uids = sorted({h.user_id for h in self._live.values()} | ({extra} if extra else set()))
        try:
            async with self.rt.sessionmaker() as session:
                rows = await session.execute(
                    text("SELECT id, role FROM users WHERE id = ANY(:u)"), {"u": uids}
                )
                self._roles = {int(r[0]): str(r[1]) for r in rows}
            self.stats["role_reads"] += 1
        except Exception as exc:  # noqa: BLE001 - the cached roles stay
            self._warn("role refresh", exc)

    def role_changed(self, user_id: int | None = None) -> None:
        """A user's role (or a user) changed: the next frame tick re-reads the roles."""
        self._roles_at = float("-inf")  # stale whatever the monotonic clock reads (see __init__)
        self._wake.set()

    def _send_now(self, h: Handle) -> None:
        self._frames.discard(h)
        h.last_frame = time.monotonic()
        self.stats["frames"] += 1
        self.rt.hub.send_to_user(h.user_id, "operation.update", self._frame(h))

    def _send_due_frames(self, now: float) -> float | None:
        """Send the frames that are due; returns the delay until the next one (or None)."""
        nxt: float | None = None
        iv = self.frame_interval_s
        for h in list(self._frames):
            due = h.last_frame + iv
            if h.finished:
                self._frames.discard(h)
            elif due <= now:
                self._send_now(h)
            else:
                nxt = due if nxt is None else min(nxt, due)
        return None if nxt is None else max(0.0, nxt - now)

    async def _send_due_summaries(self, now: float, force: bool = False) -> float | None:
        nxt: float | None = None
        iv = self.frame_interval_s
        for uid in list(self._summary_due):
            due = self._last_summary.get(uid, 0.0) + iv
            if due > now and not force:
                nxt = due if nxt is None else min(nxt, due)
                continue
            self._summary_due.discard(uid)
            self._last_summary[uid] = now
            try:
                summary = await self.summary(uid)
            except Exception as exc:  # noqa: BLE001
                self._warn("summary", exc)
                continue
            self.stats["summaries"] += 1
            self.rt.hub.send_to_user(
                uid, "operations.summary", {"user_id": uid, "summary": summary}
            )
        if len(self._last_summary) > 10_000:  # forget idle users (bounded memory)
            cutoff = now - 60
            self._last_summary = {u: t for u, t in self._last_summary.items() if t > cutoff}
        return None if nxt is None else max(0.0, nxt - now)

    async def summary(self, user_id: int, session: Any = None) -> dict[str, int]:
        if session is not None:
            r = (await session.execute(_SUMMARY_SQL, {"u": user_id})).one()
        else:
            async with self.rt.sessionmaker() as s:
                r = (await s.execute(_SUMMARY_SQL, {"u": user_id})).one()
        return {
            "running": int(r.running),
            "queued": int(r.queued),
            "unseen": int(r.unseen),
            "unseen_failed": int(r.unseen_failed),
            "unseen_partial": int(r.unseen_partial),
        }

    async def idle(self) -> None:
        """Tests (between two tests, after `rt.drain()`): the frames and summaries still
        waiting for their interval go out now and the dirty values are written, so nothing
        scheduled before this call is sent after it returns. Waits for a loop pass that is
        sending (it holds `_send_lock` across its summary queries). The next test reuses user
        and operation ids (TRUNCATE ... RESTART IDENTITY): a late summary of an earlier test's
        user would reach that test's frame listeners as another user's frame."""
        async with self._send_lock:
            for h in list(self._frames):
                if h.finished:
                    self._frames.discard(h)
                else:
                    self._send_now(h)
            await self._send_due_summaries(time.monotonic(), force=True)
        await self.flush()

    def schedule_summary(self, user_id: int) -> None:
        """seen / dismiss (API): a summary frame within one interval."""
        self._schedule_summary(user_id)

    def _warn(self, what: str, exc: BaseException) -> None:
        now = time.monotonic()
        if now - self._last_warn >= _WARN_EVERY_S:
            self._last_warn = now
            log.warning("Operations %s failed (retried): %s: %s", what, type(exc).__name__, exc)

    # ------------------------------------------------------------------ flush
    async def flush(self) -> None:
        """Write every dirty operation now (one UPDATE) and their new failures (one INSERT)."""
        async with self._lock:
            await self._flush_locked()

    async def _flush_locked(self) -> None:
        batch = [h for h in self._dirty if not h.finished]
        self._dirty.clear()
        retry = self._unfinished
        self._unfinished = []
        if not batch and not retry:
            return
        fails: list[tuple[Any, ...]] = []
        taken: list[tuple[Handle, int]] = []
        results: list[tuple[Any, ...]] = []
        taken_r: list[tuple[Handle, int]] = []
        for h in batch:
            n = len(h._pending)  # noqa: SLF001
            if n:
                fails.extend(h._pending[:n])  # noqa: SLF001
                taken.append((h, n))
            n = len(h._pending_results)  # noqa: SLF001
            if n:
                results.extend(h._pending_results[:n])  # noqa: SLF001
                taken_r.append((h, n))
        # the finishes whose write failed earlier: each in its own transaction, so one bad
        # row can never block the batch (or the other retries)
        for h in retry:
            try:
                async with self.rt.sessionmaker() as session:
                    found = await self._write_finish(session, h)
                    await session.commit()
            except Exception as exc:  # noqa: BLE001 - kept, retried next interval
                self._warn("finish", exc)
                self._unfinished.append(h)
                continue
            h._pending.clear()  # noqa: SLF001
            h._pending_results.clear()  # noqa: SLF001
            if not found:
                log.info("operation %s: its row is gone; the late finish is dropped", h.id)
        if not batch:
            return
        try:
            async with self.rt.sessionmaker() as session:
                if fails:  # rows of operations deleted meanwhile are skipped (no FK error)
                    await session.execute(_FAILURES_SQL, _failure_params(fails))
                if results:
                    await session.execute(_RESULTS_SQL, _result_params(results))
                written = {
                    r[0] for r in await session.execute(_FLUSH_SQL, self._flush_params(batch))
                }
                self.stats["updates"] += 1
                await session.commit()
        except Exception as exc:  # noqa: BLE001 - values kept, retried next interval
            self._warn("flush", exc)
            for h in batch:
                if not h.finished:
                    self._dirty.add(h)
            return
        self.stats["flushes"] += 1
        for h, n in taken:
            del h._pending[:n]  # noqa: SLF001
        for h, n in taken_r:
            del h._pending_results[:n]  # noqa: SLF001
        gone = [h for h in batch if h.id not in written and not h.finished]
        if gone:
            await self._mark_gone(gone)

    async def _mark_gone(self, handles: list[Handle]) -> None:
        """Rows deleted under live handles (the owner was deleted; their rows cascade): the
        handles stop (background kinds see `cancel_requested`), later calls are no-ops."""
        ids = [h.id for h in handles]
        async with self.rt.sessionmaker() as session:
            still = {
                r[0]
                for r in await session.execute(
                    text("SELECT id FROM operations WHERE id = ANY(:i)"), {"i": ids}
                )
            }
        for h in handles:
            if h.id in still or h.finished:
                continue  # finished meanwhile (its own write): not gone
            log.info("operation %s: its row was deleted; the operation record stops", h.id)
            h.gone = True
            h._finished = True  # noqa: SLF001
            h._pending.clear()  # noqa: SLF001
            h._pending_results.clear()  # noqa: SLF001
            h._cancel_fns.clear()  # noqa: SLF001
            self._live.pop(h.id, None)  # type: ignore[arg-type]
            self._dirty.discard(h)
            self._frames.discard(h)
        await self._notify_exports()

    def user_deleted(self, user_id: int) -> None:
        """The user was deleted (rows cascaded): their live handles stop at once."""
        for h in list(self._live.values()):
            if h.user_id == user_id:
                h.gone = True
                h._finished = True  # noqa: SLF001
                h._pending.clear()  # noqa: SLF001
                h._pending_results.clear()  # noqa: SLF001
                h._cancel_fns.clear()  # noqa: SLF001
                self._live.pop(h.id, None)  # type: ignore[arg-type]
                self._dirty.discard(h)
                self._frames.discard(h)
        self._roles.pop(user_id, None)
        self.rt.spawn(self._notify_exports())

    @staticmethod
    def _flush_params(batch: list[Handle]) -> dict[str, list[Any]]:
        cols: dict[str, list[Any]] = {
            k: []
            for k in (
                "ids",
                "done",
                "total",
                "counters",
                "ft",
                "fs",
                "state",
                "started",
                "tt",
                "tid",
                "tn",
                "rt",
                "rsid",
                "rk",
                "upd",
                "rtot",
                "rst",
                "warn",
                "wtot",
            )
        }
        now = now_ms()
        for h in batch:
            tt, tid, tn = _target_tuple(h.target)
            rt_, rid, rk = _result_tuple(h.result)
            h.updated_at = now
            cols["ids"].append(h.id)
            cols["done"].append(h.done)
            cols["total"].append(h.total)
            cols["counters"].append(json.dumps(h.counters))
            cols["ft"].append(h.failures_total)
            cols["fs"].append(h.failures_stored)
            cols["state"].append(h.state)
            cols["started"].append(h.started_at)
            cols["tt"].append(tt)
            cols["tid"].append(tid)
            cols["tn"].append(tn)
            cols["rt"].append(rt_)
            cols["rsid"].append(rid)
            cols["rk"].append(rk)
            cols["upd"].append(now)
            cols["rtot"].append(h.results_total)
            cols["rst"].append(h.results_stored)
            cols["warn"].append(json.dumps(h.warnings))
            cols["wtot"].append(h.warnings_total)
        return cols

    async def _write_finish(self, session: Any, h: Handle) -> bool:
        """The final values of `h` (+ pending failures / results). False: the row is gone."""
        if h._pending:  # noqa: SLF001
            await session.execute(_FAILURES_SQL, _failure_params(h._pending))  # noqa: SLF001
        if h._pending_results:  # noqa: SLF001
            await session.execute(_RESULTS_SQL, _result_params(h._pending_results))  # noqa: SLF001
        tt, tid, tn = _target_tuple(h.target)
        rt_, rid, rk = _result_tuple(h.result)
        res = await session.execute(
            _FINISH_SQL,
            {
                "id": h.id,
                "state": h.state,
                "ec": h.error_code,
                "err": h.error,
                "done": h.done,
                "total": h.total,
                "counters": json.dumps(h.counters),
                "ft": h.failures_total,
                "fs": h.failures_stored,
                "rtot": h.results_total,
                "rst": h.results_stored,
                "warn": json.dumps(h.warnings),
                "wtot": h.warnings_total,
                "tt": tt,
                "tid": tid,
                "tn": tn,
                "rt": rt_,
                "rsid": rid,
                "rk": rk,
                "started": h.started_at,
                "fin": h.finished_at,
                "fst": h.file_state,
                "fsz": h.file_size,
                "fexp": h.file_expires_at,
            },
        )
        return res.first() is not None

    # ------------------------------------------------------------------ finish
    async def _finish(
        self,
        h: Handle,
        state: str,
        error_code: str | None,
        error: str | None,
        counters: Mapping[str, int] | None,
        result: ResultRef | None,
    ) -> None:
        self._prepare_finish(h, state, error_code, error, counters, result)
        if h.result is not None and h.result.type in _RESULT_TABLES | {"digest": ""}:
            try:
                async with self.rt.sessionmaker() as session:
                    ref = _result_tuple(h.result)
                    h.result_available = (await result_availability(session, [ref]))[ref]
            except Exception:  # noqa: BLE001 - the frame says "available" then
                h.result_available = True
        written = False
        for attempt in range(_FINISH_ATTEMPTS):
            try:
                async with self._lock:  # per attempt: never held across the sleeps
                    async with self.rt.sessionmaker() as session:
                        found = await self._write_finish(session, h)
                        await session.commit()
                h._pending.clear()  # noqa: SLF001
                h._pending_results.clear()  # noqa: SLF001
                written = True
                if not found:
                    log.info("operation %s: its row is gone; the finish is dropped", h.id)
                    h.gone = True
                    return
                break
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                self._warn("finish", exc)
                if self.stopping or attempt == _FINISH_ATTEMPTS - 1:
                    break  # stopping: no waiting; the flush (or the next start) retries
                await asyncio.sleep(FINISH_RETRY_DELAY_S * (attempt + 1))
        if not written:
            self._unfinished.append(h)
        await self._announce_finish(h)

    def _prepare_finish(
        self,
        h: Handle,
        state: str,
        error_code: str | None,
        error: str | None,
        counters: Mapping[str, int] | None,
        result: ResultRef | None,
    ) -> None:
        """The in-memory part of a finish: final values, the handle leaves the live set."""
        if state not in TERMINAL:
            log.warning("operation %s: unknown final state %r stored as failed", h.id, state)
            state, error_code = "failed", error_code or "internal"
        if self.stopping and state in ("cancelled", "failed") and h.cancel_requested_at is None:
            state, error_code, error = "interrupted", "shutdown", None
        if error_code is not None and error_code not in ERROR_CODES:
            log.warning("operation %s: unknown error code %r stored as internal", h.id, error_code)
            error_code = "internal"
        if counters is not None:
            h.counters = sanitize.counters(h._counter_keys(), counters)  # noqa: SLF001
        if result is not None:
            h.result = result
        h.state = state
        h.error_code = error_code
        h.error = sanitize.error_text(error)
        fin = now_ms()
        h.finished_at = h.updated_at = fin
        if h.file_state == "building":
            if h._file_ready and state in ("succeeded", "partial"):  # noqa: SLF001
                h.file_state = "ready"
                h.file_expires_at = fin + timedelta(hours=self.exports_retention_hours)
            else:
                h.file_state = None
                h.file_size = None
        h._finished = True  # noqa: SLF001
        h._cancel_fns.clear()  # noqa: SLF001
        self._live.pop(h.id, None)  # type: ignore[arg-type]
        self._dirty.discard(h)
        self._frames.discard(h)

    async def _announce_finish(self, h: Handle) -> None:
        now = time.monotonic()
        # at most one role query per interval — and always when the owner's role is not cached:
        # between `_prepare_finish` (the handle leaves `_live`) and here the loop may have
        # emptied the cache (no live operation left), and the final frame must not fall back to
        # the role the operation started with (a demoted owner would read `gone`, not `forbidden`)
        if h.user_id not in self._roles or now - self._roles_at >= ROLE_TTL_S:
            await self._refresh_roles(now, force=True, extra=h.user_id)
        log.info(
            "operation %s %s %s%s",
            h.id,
            h.kind.name if h.kind else "?",
            h.state,
            f" ({h.error_code})" if h.error_code else "",
        )
        self._send_now(h)
        self._schedule_summary(h.user_id)

    async def _discard(self, h: Handle) -> None:
        h._finished = True  # noqa: SLF001
        self._live.pop(h.id, None)  # type: ignore[arg-type]
        self._dirty.discard(h)
        self._frames.discard(h)
        async with self._lock:
            async with self.rt.sessionmaker() as session:
                await session.execute(text("DELETE FROM operations WHERE id = :i"), {"i": h.id})
                await session.commit()
        self.rt.hub.send_to_user(
            h.user_id, "operation.removed", {"ids": [h.id], "finished_before": None}
        )
        self._schedule_summary(h.user_id)

    # ------------------------------------------------------------------ loop
    async def _loop(self) -> None:
        """Never dies on an error: one failed iteration is logged (at most once a minute) and
        the next one runs after a short pause."""
        while not self._closing:
            try:
                await self._iteration()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                self._warn("loop", exc)
                self.stats["loop_errors"] = self.stats.get("loop_errors", 0) + 1
                await asyncio.sleep(min(1.0, self.frame_interval_s))

    async def _iteration(self) -> None:
        now = time.monotonic()
        await self._refresh_roles(now)
        async with self._send_lock:  # `idle` waits for these sends
            frames_wait = self._send_due_frames(now)
            summaries_wait = await self._send_due_summaries(now)
        waits = [
            w
            for w in (
                frames_wait,
                summaries_wait,
                (max(0.0, self._next_flush - now) if (self._dirty or self._unfinished) else None),
            )
            if w is not None
        ]
        if self._closing:
            return
        timeout = min(waits) if waits else None
        try:
            if timeout is None or timeout > 0:
                await asyncio.wait_for(self._wake.wait(), timeout)
        except TimeoutError:
            pass
        self._wake.clear()
        now = time.monotonic()
        if self._urgent or ((self._dirty or self._unfinished) and now >= self._next_flush):
            self._urgent = False
            try:
                await self.flush()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                self._warn("flush", exc)
            self._next_flush = time.monotonic() + self.flush_interval_s

    def _start_loop(self) -> None:
        if self._task is None or self._task.done():
            self._closing = False
            self._next_flush = time.monotonic() + self.flush_interval_s
            self._task = asyncio.create_task(self._loop(), name="netmon-operations")

    # ------------------------------------------------------------------ lifecycle
    async def start_sweep(self) -> None:
        """Startup: every unfinished row → interrupted / restart, `.part` and orphan export
        files deleted, the exports directory created; then the flush loop starts."""
        n = 0
        try:
            n = await self._sweep_rows()
        except Exception:  # noqa: BLE001 - the server always starts (e.g. not migrated)
            log.exception("Marking interrupted operations failed")
        if n:
            log.warning("Marked %d interrupted operation(s)", n)
        try:
            await asyncio.to_thread(self.store.ensure)
            keep = await self._kept_files()
            await asyncio.to_thread(self.store.sweep, keep, parts=True)
        except Exception:  # noqa: BLE001 - exports only; the server always starts
            log.exception("Preparing the exports directory failed")
        self._start_loop()

    async def _sweep_rows(self) -> int:
        async with self.rt.sessionmaker() as session:
            n = (
                await session.execute(
                    text(
                        "UPDATE operations SET state = 'interrupted', error_code = 'restart', "
                        "finished_at = date_trunc('milliseconds', now()), "
                        "updated_at = date_trunc('milliseconds', now()), "
                        "file_state = CASE WHEN file_state = 'building' THEN NULL "
                        "ELSE file_state END WHERE finished_at IS NULL"
                    )
                )
            ).rowcount or 0
            await session.commit()
        return int(n)

    async def _kept_files(self) -> set[str]:
        async with self.rt.sessionmaker() as session:
            return {
                r[0]
                for r in await session.execute(
                    text(
                        "SELECT file_path FROM operations WHERE file_path IS NOT NULL "
                        "AND file_state IN ('ready', 'building')"
                    )
                )
            }

    async def stop(self, grace_s: float = 5.0) -> None:
        """Shutdown: background kinds stop (a bulk kind between batches, an export deletes its
        `.part`), every operation still unfinished is written `interrupted` / `shutdown`,
        frames sent, then the loop ends after a last flush."""
        self.stopping = True
        await self._notify_exports()
        runs = [t for t in self._runs.values() if not t.done()]
        if runs:
            _done, pending = await asyncio.wait(runs, timeout=grace_s)
            for t in pending:
                t.cancel()
            for t in pending:
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await t
        await self._stop_all()
        with contextlib.suppress(Exception):
            await asyncio.wait_for(self.flush(), STOP_WRITE_TIMEOUT_S)
        self._closing = True
        self._wake.set()
        if self._task is not None:
            try:
                await asyncio.wait_for(self._task, 5)
            except (TimeoutError, asyncio.CancelledError, Exception):  # noqa: BLE001
                self._task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await self._task
            self._task = None
        # pending summaries are moot: the sockets close next

    async def _stop_all(self) -> None:
        """Every operation still live → interrupted / shutdown in ONE statement (one attempt,
        bounded by `STOP_WRITE_TIMEOUT_S`), then their frames. A row not written is turned
        `interrupted` / `restart` by the next start's sweep."""
        handles = [h for h in self._live.values() if not h.finished]
        if not handles:
            return
        for h in handles:
            self._prepare_finish(h, "interrupted", "shutdown", None, None, None)
        fails = [r for h in handles for r in h._pending]  # noqa: SLF001
        results = [r for h in handles for r in h._pending_results]  # noqa: SLF001
        params = self._flush_params(handles)
        params["upd"] = [h.finished_at for h in handles]

        async def write() -> None:
            async with self.rt.sessionmaker() as session:
                if fails:
                    await session.execute(_FAILURES_SQL, _failure_params(fails))
                if results:
                    await session.execute(_RESULTS_SQL, _result_params(results))
                await session.execute(_STOP_SQL, params)
                await session.commit()

        try:
            await asyncio.wait_for(write(), STOP_WRITE_TIMEOUT_S)
        except Exception as exc:  # noqa: BLE001 - the next start's sweep marks them
            log.warning(
                "Cannot record %d interrupted operation(s) at shutdown (%s); the next start "
                "marks them",
                len(handles),
                type(exc).__name__,
            )
        for h in handles:
            h._pending.clear()  # noqa: SLF001
            h._pending_results.clear()  # noqa: SLF001
            with contextlib.suppress(Exception):
                self._send_now(h)
        log.info("%d operation(s) interrupted by the shutdown", len(handles))

    # ------------------------------------------------------------------ retention
    async def purge(self) -> dict[str, int]:
        """Hourly (services/retention.py): finished rows older than
        `operations_retention_days` (batches of 5 000; failures cascade; their files removed),
        expired export files (`file_state` → expired) and orphan files."""
        deleted = expired = orphans = 0
        while True:
            async with self.rt.sessionmaker() as session:
                rows = (
                    await session.execute(
                        text(
                            "DELETE FROM operations WHERE id IN (SELECT id FROM operations "
                            "WHERE finished_at IS NOT NULL "
                            "AND finished_at < now() - make_interval(days => :d) LIMIT :n) "
                            "RETURNING file_path"
                        ),
                        {"d": int(self.retention_days), "n": PURGE_BATCH},
                    )
                ).all()
                await session.commit()
            deleted += len(rows)
            for r in rows:
                if r.file_path:
                    await asyncio.to_thread(self.store.delete, r.file_path)
            if len(rows) < PURGE_BATCH:
                break
            await asyncio.sleep(0)
        async with self.rt.sessionmaker() as session:
            rows = (
                await session.execute(
                    text(
                        "UPDATE operations SET file_state = 'expired' WHERE file_state = 'ready' "
                        "AND file_expires_at < now() RETURNING file_path"
                    )
                )
            ).all()
            await session.commit()
        expired = len(rows)
        for r in rows:
            if r.file_path:
                await asyncio.to_thread(self.store.delete, r.file_path)
        removed = 0
        try:
            removed = await self._mark_missing_files()
        except Exception as exc:  # noqa: BLE001
            log.warning("Checking the export files failed: %s", exc)
        try:
            started = time.time()  # a .part created after this is never an orphan
            keep = await self._kept_files()
            keep |= {h.file_rel for h in self._live.values() if h.file_rel}
            orphans = await asyncio.to_thread(
                self.store.sweep, keep, parts=False, newer_than=started
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("Export orphan cleanup failed: %s", exc)
        return {
            "deleted": deleted,
            "files_expired": expired,
            "files_orphaned": orphans,
            "files_removed": removed,
        }

    async def _mark_missing_files(self) -> int:
        """`ready` rows whose file is not on disk any more (a restored database, a file deleted
        by hand) → `file_state = 'removed'`: no Download is offered for them."""
        async with self.rt.sessionmaker() as session:
            rows = (
                await session.execute(
                    text("SELECT id, file_path FROM operations WHERE file_state = 'ready'")
                )
            ).all()

        def missing() -> list[int]:
            out = []
            for r in rows:
                try:
                    if not self.store.path(r.file_path).is_file():
                        out.append(int(r.id))
                except (ValueError, TypeError):
                    out.append(int(r.id))
            return out

        ids = await asyncio.to_thread(missing)
        if ids:
            await self.mark_removed(ids)
        return len(ids)

    async def mark_removed(self, ids: list[int]) -> list[int]:
        """`file_state` ready → removed for `ids`; returns the ids changed."""
        async with self.rt.sessionmaker() as session:
            done = [
                r[0]
                for r in await session.execute(
                    text(
                        "UPDATE operations SET file_state = 'removed' "
                        "WHERE id = ANY(:i) AND file_state = 'ready' RETURNING id"
                    ),
                    {"i": ids},
                )
            ]
            await session.commit()
        return done
