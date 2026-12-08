"""[infra-F0] Collector sessions: run one `CollectJob` and return its `CollectResult`
(architecture § IT.3.2). **Collector code**: job in, result out, both plain serialisable data;
no database, no runtime (tests/test_infra_import_rules.py) — so a job can later run in another
process or on a remote collector unchanged.

- One `SourceSession` per (device, source) is kept open between jobs (HTTP keep-alive) and
  reused while the device's host and the credential handle are unchanged; at most
  `sessions_per_target` (setting `infra_sessions_per_target`, default 1: protection of the
  target) are used at once for one (device, source).
- The queries of a job run one after another on that session, each bounded by its
  `timeout_s` and all by the job's `deadline_s`; a query never fails the job (its status says
  what happened).
- A kind whose source needs a credential, with none resolved, fails the collection with
  `error_step: auth`, `error_class: no_credentials` ("No <source> credentials"), which never
  counts for back-off (`auth_failed` stays false).
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from netmon.infra import kinds, texts
from netmon.infra.collector.interface import (
    CollectError,
    CollectFailure,
    CollectJob,
    CollectResult,
    CredentialHandle,
    ExecCtx,
    QueryResult,
    clip_message,
)
from netmon.infra.privileges import state as pstate

OpenCredential = Callable[[CredentialHandle], Awaitable[Mapping[str, Any] | None]]
# sources whose kinds may run without a credential (data-model `http_get`: "None when none
# resolves (the request is sent without authentication)"; `synthetic` has no target)
CREDENTIAL_OPTIONAL_SOURCES = frozenset({"http", "synthetic"})
STATUS_ERROR_CLASS = {
    "timeout": "timeout",
    "denied": "access_denied",
    "not_present": "not_present",
    "unsupported_version": "not_present",
    "error": "protocol",
}


def _not_installed(spec: Any) -> str:
    known = texts.NOT_INSTALLED_BY_SOURCE.get(spec.source)
    return known["en"] if known else f"Collector not installed: kind {spec.kind}"


async def _vsphere_privileges(
    sess: Any, job: CollectJob, ctx: ExecCtx, extra: dict[str, Any]
) -> tuple[str, list[QueryResult]] | None:
    """[infra-S1] S1-09: the account's privilege check on a vSphere session (first job of the
    session, every `vsphere_privilege_check_interval_s`, or forced by a check-only job). The
    report goes into `CollectResult.facts["privileges"]` (`checked`: whether it ran now). The
    job stops here — no query, the session is logged out — when the account is blocked
    (excess privileges, not accepted, protection ON: `job.previous_facts["privileges"]` =
    `{accepted_digest, block, force, interval_s, batch}`, filled by the runtime from the source
    row and the settings) or for a check-only job (no queries)."""
    from netmon.infra.vsphere import privileges

    want = dict((job.previous_facts or {}).get("privileges") or {})
    try:
        rep, ran = await privileges.maybe_check(
            sess,
            bool(want.get("force")) or not job.queries,
            float(want.get("interval_s") or privileges.DEFAULT_INTERVAL_S),
            int(want.get("batch") or privileges.DEFAULT_BATCH),
        )
    except CollectFailure as exc:
        extra["error"] = exc.collect_error()
        extra["auth_failed"] = exc.error_class == "auth_failed"
        return "failed", []
    except Exception as exc:  # noqa: BLE001 - the check failed: nothing is collected
        if getattr(sess, "privilege_report", None) is None:
            err = CollectError(
                "privileges", "protocol", clip_message(f"privilege check failed: {exc}") or ""
            )
            extra["error"] = err
            return "failed", []
        rep, ran = sess.privilege_report, False
    extra["facts"] = {"privileges": {**rep, "checked": ran}}
    if privileges.blocking(rep, want.get("accepted_digest"), bool(want.get("block", True))):
        extra["error"] = CollectError(
            "privileges", "excess_privileges", privileges.blocked_message(rep)
        )
        return "failed", []
    if not job.queries:
        return "ok", []
    return None


async def _storage_privileges(
    sess: Any, job: CollectJob, ctx: ExecCtx, extra: dict[str, Any]
) -> tuple[str, list[QueryResult]] | None:
    """[infra-S2] S2-07: the storage account's privilege check (S1-09's rule for `storage_api`,
    data-model § `infra_storage_sources`). Same contract as `_vsphere_privileges`: the report in
    `facts["privileges"]`; a blocked account or a check-only job stops the job here (only the
    privilege GETs were sent)."""
    from netmon.infra.privileges import check, state

    src = state.SOURCES[job.source]  # [infra-S3] S3-08: `winrm` too (keyed by device)
    want = dict((job.previous_facts or {}).get("privileges") or {})
    try:
        rep, ran = await check.maybe_check(
            sess,
            bool(want.get("force")) or not job.queries,
            float(want.get("interval_s") or check.DEFAULT_INTERVAL_S),
            check.checker_for(job.source),
        )
    except CollectFailure as exc:
        extra["error"] = exc.collect_error()
        extra["auth_failed"] = exc.error_class == "auth_failed"
        return "failed", []
    except Exception as exc:  # noqa: BLE001 - the check failed: nothing is collected
        if getattr(sess, "privilege_report", None) is None:
            extra["error"] = CollectError(
                "privileges",
                "protocol",
                clip_message(f"privilege check failed: {type(exc).__name__}") or "",
            )
            return "failed", []
        rep, ran = sess.privilege_report, False
    extra["facts"] = {"privileges": {**(rep or {}), "checked": ran}}
    if state.blocking(rep, want.get("accepted_digest"), bool(want.get("block", True))):
        extra["error"] = CollectError(
            "privileges", "excess_privileges", state.blocked_message(src, rep or {})
        )
        return "failed", []
    if not job.queries:
        return "ok", []
    return None


async def _sql_privileges(
    sess: Any, job: CollectJob, ctx: ExecCtx, extra: dict[str, Any]
) -> tuple[str, list[QueryResult]] | None:
    """[infra-S5] S5-04 the SQL Server check **per target** (instance, port) of the job: one
    device can hold several instances, each with its own grants. `facts["privileges"]` = the
    first target's report (as the other sources), `facts["privileges_by_target"]` = every
    target's (`netmon.infra.sql.session.key_str`). A blocked target's queries are not run
    (`sess.blocked`); only when every target is blocked does the job stop here, as the other
    sources. `previous_facts["privileges"]["by_target"]`: each target's accepted digest."""
    from netmon.infra.privileges import state
    from netmon.infra.sql import privileges as sql_privileges
    from netmon.infra.sql.session import key_str

    src = state.SOURCES[job.source]
    want = dict((job.previous_facts or {}).get("privileges") or {})
    accepted = dict(want.get("by_target") or {})
    from netmon.infra.sql.session import CREDENTIAL

    target_keys = getattr(sess, "target_keys", None)
    keys = target_keys(job.queries) if target_keys is not None else [CREDENTIAL]
    try:
        got = await sql_privileges.maybe_check_targets(
            sess,
            keys,
            bool(want.get("force")) or not job.queries,
            float(want.get("interval_s") or sql_privileges.DEFAULT_INTERVAL_S),
        )
    except Exception as exc:  # noqa: BLE001 - the check failed: nothing is collected
        extra["error"] = CollectError(
            "privileges",
            "protocol",
            clip_message(f"privilege check failed: {type(exc).__name__}") or "",
        )
        return "failed", []
    by_target = {key_str(k): {**(rep or {}), "checked": ran} for k, (rep, ran) in got.items()}
    first = by_target[key_str(keys[0])]
    extra["facts"] = {"privileges": first, "privileges_by_target": by_target}
    block = bool(want.get("block", True))
    blocked = {
        k
        for k, (rep, _ran) in got.items()
        if state.blocking(rep, accepted.get(key_str(k), want.get("accepted_digest")), block)
    }
    sess.blocked = blocked
    if blocked and len(blocked) == len(keys):
        rep = got[keys[0]][0]
        extra["error"] = CollectError(
            "privileges", "excess_privileges", state.blocked_message(src, rep or {})
        )
        return "failed", []
    if not job.queries:
        return "ok", []
    return None


def utc_iso(ts: float | None = None) -> str:
    dt = datetime.fromtimestamp(time.time() if ts is None else ts, UTC)
    return dt.isoformat().replace("+00:00", "Z")


@dataclass
class _Slot:
    sessions: list[Any] = field(default_factory=list)  # idle open sessions
    sem: asyncio.Semaphore | None = None
    host: str = ""
    cred: CredentialHandle | None = None
    last_used: float = 0.0
    opened: int = 0  # sessions opened (tests / metrics)


class SessionPool:
    def __init__(self, sessions_per_target: int = 1) -> None:
        self.sessions_per_target = max(1, int(sessions_per_target))
        self._slots: dict[tuple[int, str], _Slot] = {}

    def slot(self, device_id: int, source: str) -> _Slot:
        key = (device_id, source)
        s = self._slots.get(key)
        if s is None:
            s = self._slots[key] = _Slot(sem=asyncio.Semaphore(self.sessions_per_target))
        return s

    def opened(self, device_id: int, source: str) -> int:
        s = self._slots.get((device_id, source))
        return s.opened if s else 0

    async def _take(
        self,
        slot: _Slot,
        job: CollectJob,
        spec: Any,
        open_credential: OpenCredential | None,
        ctx: ExecCtx | None = None,
    ) -> Any:
        if slot.host != job.device.host or slot.cred != job.credential:
            await self._close_all(slot)  # target or credential changed: new sessions
            slot.host, slot.cred = job.device.host, job.credential
        if slot.sessions:
            return slot.sessions.pop()
        secret = None
        if job.credential is not None and open_credential is not None:
            secret = await open_credential(job.credential)
        sess = spec.session_factory()
        apply_ctx = getattr(sess, "apply_ctx", None)
        if apply_ctx is not None and ctx is not None:  # [infra-S3] WinRM: the real protections
            apply_ctx(ctx)
        await sess.open(job.device, secret)
        slot.opened += 1
        return sess

    async def _close_all(self, slot: _Slot) -> None:
        while slot.sessions:
            sess = slot.sessions.pop()
            try:
                await sess.close()
            except Exception:  # noqa: BLE001, S110 - closing never fails a job
                pass

    async def close_idle(self, max_idle_s: float, now: float | None = None) -> int:
        now = time.monotonic() if now is None else now
        closed = 0
        for slot in self._slots.values():
            if slot.sessions and now - slot.last_used >= max_idle_s:
                closed += len(slot.sessions)
                await self._close_all(slot)
        return closed

    async def close(self) -> None:
        for slot in self._slots.values():
            await self._close_all(slot)
        self._slots.clear()

    async def run_job(
        self,
        job: CollectJob,
        ctx: ExecCtx,
        open_credential: OpenCredential | None = None,
    ) -> CollectResult:
        started_wall = time.time()
        started = time.monotonic()
        deadline = started + max(job.deadline_s, 0.1)
        source = job.source
        specs = {q.query_id: kinds.get(q.kind) for q in job.queries}

        extra: dict[str, Any] = {}  # [infra-S1] the session's inventory delta
        own_facts: list[Callable[[str], dict[str, Any]]] = []  # [infra-S6] the session's facts

        def done(outcome: str, results: list[QueryResult], **kw: Any) -> CollectResult:
            kw = {**extra, **kw}
            finished = utc_iso()
            for take in own_facts:  # [infra-S6] e.g. psrp server failures, on every outcome
                mine = take(finished)
                if mine:
                    kw["facts"] = {**(kw.get("facts") or {}), **mine}
            return CollectResult(
                job_id=job.job_id,
                source=source,
                device_id=job.device.id,
                started_at=utc_iso(started_wall),
                finished_at=finished,
                outcome=outcome,  # type: ignore[arg-type]
                results=results,
                **kw,
            )

        # [infra-S1] a kind whose library is missing from this installation (architecture
        # § IT.6.1): "collector not installed", before anything else; never counts for back-off
        missing = next((s for s in specs.values() if s is not None and not s.is_installed()), None)
        if missing is not None:
            return done(
                "failed",
                [],
                error=CollectError("connect", "not_installed", _not_installed(missing)),
            )
        if job.credential is None and source not in CREDENTIAL_OPTIONAL_SOURCES:
            return done(
                "failed",
                [],
                error=CollectError("auth", "no_credentials", f"No {source} credentials"),
            )
        spec = next((s for s in specs.values() if s is not None), None)
        psrc = pstate.SOURCES.get(source)
        if spec is None and not job.queries and psrc is not None:
            # [infra-S1] S1-09 / [infra-S2] S2-07 / [infra-S3]: a check-only job (no queries) of
            # any source with a privilege state opens that source's session kind
            spec = kinds.get(psrc.session_kind)
        if spec is None:
            return done("failed", [], error=CollectError("query", "internal", "unknown kind"))
        slot = self.slot(job.device.id, source)
        assert slot.sem is not None
        results: list[QueryResult] = []
        auth_failed = False
        async with slot.sem:
            try:
                sess = await asyncio.wait_for(
                    self._take(slot, job, spec, open_credential, ctx),
                    max(deadline - time.monotonic(), 0.1),
                )
            except TimeoutError:
                return done(
                    "failed", [], error=CollectError("connect", "timeout", "connect timed out")
                )
            except CollectFailure as exc:  # [infra-S1] a stated step / class (not_installed, …)
                # a login refused at open (vSphere `InvalidLogin`) counts for the back-off
                return done(
                    "failed",
                    [],
                    error=exc.collect_error(),
                    auth_failed=exc.error_class == "auth_failed",
                )
            except Exception as exc:  # noqa: BLE001
                return done(
                    "failed",
                    [],
                    error=CollectError(
                        "connect", "refused", clip_message(f"{type(exc).__name__}: {exc}") or ""
                    ),
                )
            keep = True
            bind_job = getattr(sess, "bind_job", None)
            if bind_job is not None:  # [infra-S6] psrp: the job's member servers and size
                bind_job(job)
            take_facts = getattr(sess, "take_facts", None)
            if take_facts is not None:
                own_facts.append(take_facts)
            try:
                if psrc is not None and "privileges" in (job.previous_facts or {}):
                    # [infra-S1] S1-09 / [infra-S2] S2-07: the privilege check comes first (the
                    # runtime always asks for it; a job built elsewhere, e.g. a test, runs
                    # without it)
                    hook = (
                        _vsphere_privileges
                        if source == "vsphere"
                        else _sql_privileges
                        if source == "db"  # [infra-S5] per instance (target) of the device
                        else _storage_privileges
                    )
                    stop = await hook(sess, job, ctx, extra)
                    if stop is not None:
                        keep = False  # login, check, logout: nothing else is sent
                        return done(*stop)
                prep = getattr(sess, "prepare_job", None)
                if prep is not None:  # [infra-S1] e.g. one QueryPerf for the whole job
                    try:
                        await asyncio.wait_for(
                            prep(job.queries, ctx), max(deadline - time.monotonic(), 0.1)
                        )
                    except TimeoutError:
                        pass  # the queries report what is missing
                    except CollectFailure as exc:  # [infra-S1] QA D2: e.g. the connection lost
                        keep = False
                        return done(
                            "failed",
                            [],
                            error=exc.collect_error(),
                            auth_failed=exc.error_class == "auth_failed",
                        )
                    except Exception as exc:  # noqa: BLE001 - never an escaping job error
                        keep = False
                        return done(
                            "failed",
                            [],
                            error=CollectError(
                                "query",
                                "internal",
                                f"preparing the collection failed ({type(exc).__name__})",
                            ),
                        )
                for q in job.queries:
                    qspec = specs[q.query_id]
                    remaining = deadline - time.monotonic()
                    if qspec is None:
                        results.append(
                            QueryResult(q.query_id, q.binding_id, "error", message="unknown kind")
                        )
                        continue
                    if remaining <= 0:
                        results.append(
                            QueryResult(
                                q.query_id,
                                q.binding_id,
                                "timeout",
                                message="not run: the collection's deadline was reached",
                            )
                        )
                        continue
                    t0 = time.monotonic()
                    try:
                        res = await asyncio.wait_for(
                            qspec.execute(sess, q, ctx), min(q.timeout_s, remaining)
                        )
                    except TimeoutError:
                        res = QueryResult(
                            q.query_id,
                            q.binding_id,
                            "timeout",
                            message=f"timed out after {min(q.timeout_s, remaining):g} s",
                            duration_ms=int((time.monotonic() - t0) * 1000),
                        )
                    except Exception as exc:  # noqa: BLE001 - one query never fails the job
                        keep = False
                        res = QueryResult(
                            q.query_id,
                            q.binding_id,
                            "error",
                            message=clip_message(f"{type(exc).__name__}: {exc}"),
                            duration_ms=int((time.monotonic() - t0) * 1000),
                        )
                    results.append(res)
                    if getattr(sess, "auth_failed", False):
                        auth_failed = True
            finally:
                slot.last_used = time.monotonic()
                take = getattr(sess, "take_inventory", None)
                if take is not None:  # [infra-S1] InventoryDelta → CollectResult.inventory
                    extra["inventory"] = take()
                if keep and not auth_failed:
                    slot.sessions.append(sess)
                else:
                    try:
                        await sess.close()
                    except Exception:  # noqa: BLE001, S110
                        pass
        ok = [r for r in results if r.status == "ok"]
        if not job.queries and not auth_failed:  # [infra-S1] a check-only job
            return done("ok", results)
        if auth_failed:
            return done(
                "failed",
                results,
                auth_failed=True,
                error=CollectError("auth", "auth_failed", "authentication failed"),
            )
        if ok and len(ok) == len(results):
            return done("ok", results)
        if ok or any(r.status == "unsupported_version" for r in results):
            return done("partial", results)
        # every query failed because the server could not be reached at all (a pooled session
        # whose server went away): the job fails at that step (`connect` / refused |
        # unreachable), which a cluster pass moves on from (IT.9.1); the next job reconnects
        tf = getattr(sess, "transport_failure", None) if results else None
        if tf and all(r.status == "error" for r in results):
            step, tcls, tmsg = tf
            return done("failed", results, error=CollectError(step, tcls, clip_message(tmsg) or ""))
        first = next((r for r in results), None)
        cls = STATUS_ERROR_CLASS.get(first.status, "internal") if first else "internal"
        msg = (first.message if first else None) or "collection failed"
        return done("failed", results, error=CollectError("query", cls, clip_message(msg) or ""))
