"""[infra-S1] `VsphereSession` — one SOAP session per vCenter (architecture § IT.6.3).

- **Connect:** `util.egress.checked_addresses(host, port)` resolves and checks the configured
  name; the SOAP connection goes to the first allowed address (the next on a connect error)
  with `tls.NameBoundContext` (SNI and hostname check on the configured name, the pin checked
  after the handshake, before the first request). No credential leaves before that.
- **Login** with the credential's `username` / `password`; `vim.fault.InvalidLogin` → the job
  fails `auth` / `auth_failed` (counts for the F0 back-off). A call answered
  `NotAuthenticated` → one silent re-login, the call retried once. **Logout** on close.
- **Threads:** every pyVmomi call runs in the vSphere thread pool (`THREADS`,
  `infra_collect_threads_vsphere`, resizable; running calls finish on the old pool) under the
  session's locks: an asyncio lock orders the calls and a thread lock makes sure two calls of
  one session never overlap, even when a caller gave up waiting (pyVmomi's stub is not shared
  between concurrent calls). Each call has its timeout as the socket timeout.
- **A closed keep-alive connection** (a vCenter restart, a load balancer's idle timeout): a
  call that went out on a connection reused from pyVmomi's pool and failed because the server
  had reset or closed it (`STALE_ERRORS`) is retried once at once on a fresh connection (the
  login on the connection the discovery kept alive too). Never retried: a call on a fresh
  connection, a refused connection, an authentication or a TLS failure.

No fork, no process pool (Windows Proactor loop compatible). Collector code: no database,
no runtime; pyVmomi only through `client`."""

from __future__ import annotations

import asyncio
import http.client
import logging
import os
import ssl
import threading
import time
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any, TypeVar

import httpx

from netmon.infra.collector.interface import CollectFailure, DeviceRef, ExecCtx, InventoryDelta
from netmon.infra.vsphere import alarms, client, mirror, perf, poweroff, tags, tls
from netmon.util import egress

T = TypeVar("T")

log = logging.getLogger("netmon.infra.vsphere")

# a request on a reused keep-alive connection that the server (or a load balancer) has reset or
# closed (`http.client.RemoteDisconnected` is a `ConnectionResetError`); the TLS EOFs are the
# same on an established TLS connection (no handshake on a reused one). Not here: refused,
# timeouts, other TLS errors, vSphere faults
STALE_ERRORS: tuple[type[BaseException], ...] = (
    BrokenPipeError,
    ConnectionResetError,
    ConnectionAbortedError,
    ssl.SSLEOFError,
    ssl.SSLZeroReturnError,
)
# `Login` creates a server-side session: retried only when the request cannot have reached the
# server (a write on a reset connection), never after it may have been processed (a reset or a
# close while reading the answer would log in twice and leak a session until it expires)
LOGIN_STALE_ERRORS: tuple[type[BaseException], ...] = (BrokenPipeError,)

DEFAULT_PORT = 443
CONNECT_TIMEOUT_S = 30.0  # connect + version discovery + login, per attempt
LOGOUT_TIMEOUT_S = 10.0
MAX_ADDRESSES = egress.MAX_ADDRESSES
THREAD_PREFIX = "netmon-vsphere"


def _default_threads() -> int:
    return min(8, max(2, os.cpu_count() or 2))  # the setting's automatic value


class ThreadPool:
    """The vSphere thread pool (design § 2.4). `resize(n)` swaps in a new executor; calls
    already running finish on the old one, which is then shut down."""

    def __init__(self, workers: int | None = None) -> None:
        self.workers = max(1, int(workers or _default_threads()))
        self._executor: ThreadPoolExecutor | None = None
        self._lock = threading.Lock()

    def executor(self) -> ThreadPoolExecutor:
        with self._lock:
            if self._executor is None:
                self._executor = ThreadPoolExecutor(
                    max_workers=self.workers, thread_name_prefix=THREAD_PREFIX
                )
            return self._executor

    def resize(self, workers: int | None) -> bool:
        n = max(1, int(workers or _default_threads()))
        with self._lock:
            if n == self.workers:
                return False
            old, self._executor = self._executor, None
            self.workers = n
        if old is not None:
            old.shutdown(wait=False)  # running calls finish; nothing new is queued there
        return True

    def shutdown(self) -> None:
        with self._lock:
            old, self._executor = self._executor, None
        if old is not None:
            old.shutdown(wait=False)


THREADS = ThreadPool()


def _failure(exc: BaseException, pv: Any | None = None) -> CollectFailure:
    """A connect / login error as the job's step and class (data-model error classes)."""
    if isinstance(exc, CollectFailure):
        return exc
    if isinstance(exc, tls.PinMismatch):
        return CollectFailure(tls.PIN_MISMATCH, step="tls", cls="tls")
    if isinstance(exc, egress.EgressBlocked):
        return CollectFailure(str(exc), step="connect", cls="refused")
    if isinstance(exc, httpx.ConnectTimeout | TimeoutError):
        return CollectFailure("connect timed out", step="connect", cls="timeout")
    if isinstance(exc, httpx.ConnectError):
        return CollectFailure(str(exc), step="resolve", cls="refused")
    if pv is not None and client.is_fault(pv, exc, "InvalidLogin"):
        return CollectFailure("vSphere authentication failed", step="auth", cls="auth_failed")
    if pv is not None and client.is_fault(pv, exc, "NoPermission"):
        # authenticated, then refused (no permission on the root folder): `access_denied`, the
        # existing class for "authenticated, not authorised"; never counts for the back-off
        from netmon.infra import texts

        return CollectFailure(texts.VSPHERE_NO_PERMISSION["en"], step="auth", cls="access_denied")
    if isinstance(exc, ssl.SSLCertVerificationError):
        return CollectFailure(
            f"certificate verify failed: {exc.verify_message}", step="tls", cls="tls"
        )
    if isinstance(exc, ssl.SSLError):
        return CollectFailure(f"TLS failed: {exc}", step="tls", cls="tls")
    if isinstance(exc, ConnectionRefusedError):
        return CollectFailure("connection refused", step="connect", cls="refused")
    if isinstance(exc, STALE_ERRORS):  # still failing after the one retry on a fresh connection
        # `refused`: the closest class (data-model § error_class has none for a reset / closed
        # connection); the text tells it from a refusal
        return CollectFailure(
            f"the connection was closed by the server ({type(exc).__name__})",
            step="connect",
            cls="refused",
        )
    if isinstance(exc, OSError):
        return CollectFailure(f"{type(exc).__name__}: {exc}", step="connect", cls="refused")
    msg = getattr(exc, "msg", None) or str(exc) or type(exc).__name__
    return CollectFailure(f"{type(exc).__name__}: {msg}", step="connect", cls="protocol")


def transport_error(exc: BaseException) -> bool:
    """[infra-S1] QA D2: an error of the connection itself (socket, TLS, HTTP framing: pyVmomi's
    SOAP transport is `http.client`), as opposed to a vSphere fault: the session is unusable."""
    return isinstance(exc, OSError | http.client.HTTPException)


def lost_failure(exc: BaseException) -> CollectFailure:
    """A transport error during a call on an open session, as a job failure. The text names the
    error type and the OS's short reason only (never the request, the account or a token)."""
    if isinstance(exc, TimeoutError):
        return CollectFailure("vCenter did not answer in time", step="query", cls="timeout")
    if isinstance(exc, ssl.SSLError):
        return CollectFailure(
            f"connection to vCenter lost: TLS error ({type(exc).__name__})", step="tls", cls="tls"
        )
    reason = getattr(exc, "strerror", None)
    detail = f"{type(exc).__name__}: {reason}" if reason else type(exc).__name__
    return CollectFailure(f"connection to vCenter lost ({detail})", step="connect", cls="refused")


class VsphereSession:
    """`SourceSession` of the `vsphere` source (one per vCenter / standalone ESXi)."""

    def __init__(self, threads: ThreadPool | None = None) -> None:
        self.threads = threads or THREADS
        self.device: DeviceRef | None = None
        self.address: str | None = None  # the checked address connected to
        self.port = DEFAULT_PORT
        self.about: dict[str, str | None] | None = None
        self.certificate_sha256: str | None = None
        self.auth_failed = False
        self.calls = 0  # remote calls made through `call` (tests / statement counters)
        self.relogins = 0
        self.stale_retries = 0  # calls retried once on a fresh connection (STALE_ERRORS)
        self._si: Any = None
        self._content: Any = None
        self._pv: Any = None
        self._user = ""
        self._password = ""
        self._alock = asyncio.Lock()
        self._tlock = threading.Lock()
        # [S1-03] the inventory mirror and its waiter (one per vCenter session)
        self.mirror = mirror.Mirror()
        self.waiter = mirror.Waiter()
        self.extra_paths: dict[str, set[str]] = {}
        self.last_update: float | None = None
        self.inventory_error: CollectFailure | None = None
        self._pending: InventoryDelta | None = None
        self._plock = threading.Lock()  # the pending delta (written by the pool thread)
        self._secret: dict[str, Any] = {}
        self.last_tags: float | None = None
        # [S1-04] performance counters (resolved once), the job's values, alarm definitions
        self.counters: dict[str, perf.Counter] | None = None
        self.perf_values: dict[str, perf.Values] = {}  # interval kind -> values of this job
        self.perf_since: dict[tuple[str, str], Any] = {}  # (interval, ref) -> newest sample
        self.perf_last: dict[str, float] = {}  # interval -> monotonic time of the last query
        self.perf_calls = 0
        self.perf_error: str | None = None
        self.alarm_defs: dict[str, dict[str, Any]] = {}

    @property
    def content(self) -> Any:
        return self._content

    @property
    def is_open(self) -> bool:
        return self._content is not None

    async def _run(self, fn: Callable[..., T], *args: Any) -> T:
        loop = asyncio.get_running_loop()

        def locked() -> T:
            with self._tlock:  # never two calls of one session at once
                return fn(*args)

        return await loop.run_in_executor(self.threads.executor(), locked)

    # ---------------------------------------------------------------- open / close
    async def open(self, device: DeviceRef, secret: Mapping[str, Any] | None) -> None:
        self._pv = client.import_pyvmomi()
        s = dict(secret or {})
        if not s.get("username"):
            raise CollectFailure("No vSphere credentials", step="auth", cls="no_credentials")
        self.device = device
        self.port = int(s.get("port") or DEFAULT_PORT)
        self._user, self._password = str(s["username"]), str(s.get("password") or "")
        self._secret = s  # the tagging REST client uses the same credential and TLS
        self.auth_failed = False
        try:
            addrs = await egress.checked_addresses(
                device.host, self.port, timeout=CONNECT_TIMEOUT_S
            )
        except Exception as exc:  # noqa: BLE001 - blocked / unresolvable: refused before connect
            raise _failure(exc) from None
        ctx = tls.context_for(s, device.host)
        last: CollectFailure | None = None
        for addr in addrs[:MAX_ADDRESSES]:
            try:
                si, content = await asyncio.wait_for(
                    self._run(client.connect, addr, self.port, ctx, CONNECT_TIMEOUT_S),
                    CONNECT_TIMEOUT_S * 2,
                )
            except Exception as exc:  # noqa: BLE001 - classified below
                self.certificate_sha256 = ctx.last_sha256
                last = _failure(exc, self._pv)
                if last.step == "connect" and last.error_class in ("refused", "timeout"):
                    continue  # the next checked address
                raise last from None
            self.certificate_sha256 = ctx.last_sha256
            self.address = addr
            self._si, self._content = si, content
            break
        else:
            raise last or CollectFailure(f"could not connect to {device.host}", cls="refused")
        try:
            # on the connection the discovery's `RetrieveContent` kept alive
            await self._run(
                self._fresh_on_stale, client.login, self._content, self._user, self._password
            )
            self.about = await self._run(self._fresh_on_stale, client.about, self._content)
        except Exception as exc:  # noqa: BLE001
            f = _failure(exc, self._pv)
            if f.error_class == "auth_failed":
                self.auth_failed = True
            await self._drop()
            raise f from None

    async def _drop(self) -> None:
        si = self._si
        self._si = self._content = None
        if si is not None:
            try:
                await self._run(client.drop_connections, si)
            except Exception:  # noqa: BLE001, S110 - closing never fails
                pass

    async def close(self) -> None:
        """Logout (vCenter session limits), then drop the connections. Never raises."""
        content = self._content
        if content is not None:
            try:
                async with self._alock:
                    await asyncio.wait_for(
                        self._run(self._timed, client.logout, LOGOUT_TIMEOUT_S, content),
                        LOGOUT_TIMEOUT_S * 2,
                    )
            except Exception:  # noqa: BLE001, S110 - a failed logout expires on the server
                pass
        await self._drop()

    # ---------------------------------------------------------------- calls
    def _timed(self, fn: Callable[..., T], timeout: float, *args: Any) -> T:
        client.set_timeout(self._si, timeout)
        return self._fresh_on_stale(fn, *args)

    def _fresh_on_stale(self, fn: Callable[..., T], *args: Any) -> T:
        """Run `fn(*args)` (in the pool thread, under the session's thread lock); when it went
        out on a reused pooled connection and the server had reset or closed it, once more on
        a fresh connection (pyVmomi drops its pool on a socket error; dropped here as well)."""
        reused = client.idle_connections(self._si) > 0
        try:
            return fn(*args)
        except STALE_ERRORS as exc:
            if not reused or (fn is client.login and not isinstance(exc, LOGIN_STALE_ERRORS)):
                raise
            self.stale_retries += 1
            log.info(
                "vSphere %s: a kept-alive connection was closed by the server (%s in %s); "
                "retrying once on a fresh connection",
                self.device.host if self.device else "?",
                type(exc).__name__,
                getattr(fn, "__name__", "call"),
            )
            client.drop_connections(self._si)
            return fn(*args)

    async def call(self, fn: Callable[..., T], *args: Any, timeout: float = 30.0) -> T:
        """Run `fn(content, *args)` (a pyVmomi call) in the pool under the session's locks,
        with `timeout` as the socket timeout; one silent re-login on `NotAuthenticated`."""
        if self._content is None:
            raise CollectFailure("vSphere session not open", step="connect", cls="internal")
        async with self._alock:
            self.calls += 1
            try:
                return await self._run(self._timed, fn, timeout, self._content, *args)
            except Exception as exc:
                if transport_error(exc):  # QA D2: the connection is gone; reconnect next job
                    await self._drop()
                    raise lost_failure(exc) from None
                if not client.is_fault(self._pv, exc, "NotAuthenticated"):
                    raise
            self.relogins += 1
            try:
                await self._run(
                    self._timed, client.login, timeout, self._content, self._user, self._password
                )
            except Exception as exc:  # noqa: BLE001
                f = _failure(exc, self._pv)
                if f.error_class == "auth_failed":
                    self.auth_failed = True
                if transport_error(exc):
                    await self._drop()
                raise f from None
            self.calls += 1
            try:
                return await self._run(self._timed, fn, timeout, self._content, *args)
            except Exception as exc:
                if transport_error(exc):
                    await self._drop()
                    raise lost_failure(exc) from None
                raise

    @property
    def broken(self) -> bool:
        """[infra-S1] QA D2: the session was dropped after a transport error (not reusable)."""
        return self._content is None

    # ---------------------------------------------------------------- [S1-03] inventory
    def add_paths(self, extra: Mapping[str, Any]) -> bool:
        """Property paths of an `objects` query (by managed-object type); True when the union
        grew (the filter is rebuilt: a full read)."""
        grew = False
        for wsdl, paths in extra.items():
            have = self.extra_paths.setdefault(wsdl, set())
            for p in paths:
                if p not in have:
                    have.add(p)
                    grew = True
        return grew

    def refused(self, wsdl: str, paths: Any) -> list[str]:
        """Paths of a query the server refused (`InvalidProperty`)."""
        return [p for p in paths if (wsdl, p) in self.waiter.refused]

    async def refresh_inventory(self, ctx: ExecCtx, timeout: float = 60.0) -> None:
        """Bring the mirror up to date when `infra_vsphere_update_interval_s` has passed (or
        the path union grew, or a full re-read is due). No remote call otherwise."""
        now = time.monotonic()
        grown = self.mirror_paths != self.waiter.paths
        due = (
            grown
            or self.last_update is None
            or now - self.last_update >= ctx.vsphere_update_interval_s
        )
        if not due:
            if self.inventory_error is not None:
                raise self.inventory_error
            return
        full = (
            not self.waiter.built
            or grown
            or now - self.waiter.last_full >= ctx.vsphere_resync_interval_s
        )
        paths = self.mirror_paths
        limit = int(ctx.vsphere_inventory_max_objects)
        self.last_update = now

        lookback = float(ctx.vsphere_poweroff_lookback_s)
        relogins = self.relogins

        def work(content: Any) -> None:
            relogged = self.relogins != relogins
            if relogged:  # the collector belonged to the old session: read again in full
                self.waiter.pc = self.waiter.view = None
            d = mirror.refresh(
                content, self._pv, self.waiter, self.mirror, paths, full or relogged, limit
            )
            if d is not None and relogged:
                d = mirror.mark_partial(d, "re-login during the inventory read")
            if d is not None and not d.full and self.mirror.powered_off:
                # [S1-04] explain each on -> off change (tasks / events of the window)
                refs = list(self.mirror.powered_off)
                try:
                    ev = poweroff_evidence(content, self._pv, refs, lookback)
                except Exception:  # noqa: BLE001 - unexplained = "source unknown"
                    ev = {}
                d = replace(
                    d,
                    poweroff={
                        r: poweroff.classify(ev.get(r, []), self.mirror.guest_state_before(r))
                        for r in refs
                    },
                )
            if d is not None:
                with self._plock:
                    self._pending = mirror.merge(self._pending, d)

        try:
            await self.call(work, timeout=timeout)
        except mirror.InventoryTooLarge as exc:
            self.inventory_error = exc
            raise
        self.inventory_error = None
        await self._refresh_tags(ctx, now)

    async def _refresh_tags(self, ctx: ExecCtx, now: float) -> None:
        """[S1-04] VM tags every `infra_vsphere_tags_interval_s` (REST); a failure only says
        `tags_available: false`."""
        if self.last_tags is not None and now - self.last_tags < ctx.vsphere_tags_interval_s:
            return
        self.last_tags = now
        try:
            found = await tags.read(self.device.host if self.device else "", self._secret)
        except tags.TagsUnavailable:
            d = InventoryDelta(full=False, counts=self.mirror.counts(), tags_available=False)
        else:

            def apply(_content: Any) -> InventoryDelta:
                return self.mirror.set_tags(found)

            async with self._alock:
                d = await self._run(apply, self._content)
        with self._plock:
            self._pending = mirror.merge(self._pending, d)

    # ---------------------------------------------------------------- [S1-04] per job
    async def prepare_job(self, queries: list[Any], ctx: ExecCtx) -> None:
        """Before a job's queries: the inventory update when due, then one `QueryPerf` per
        interval kind for every entity of every `perf` query of the job (≤
        `infra_vsphere_perf_batch` entities per call). Errors are kept for the queries."""
        self.perf_values = {}
        self.perf_error = None
        timeout = max((float(q.timeout_s) for q in queries), default=30.0)
        for q in queries:
            if q.kind == "vsphere":
                self.add_paths(mirror.query_paths(q.fields))
        try:
            await self.refresh_inventory(ctx, timeout=timeout)
        except CollectFailure:
            if self.broken:  # QA D2: the connection is gone: the whole job fails with it
                raise
            return  # every query reports the inventory error
        wanted = perf.plan(queries, self._refs_of)
        if not wanted.wants:
            return
        try:
            if self.counters is None:
                self.counters = await self.call(
                    lambda c: perf.counter_map(c.perfManager.perfCounter), timeout=timeout
                )
            types = {r: o.wsdl for r, o in self.mirror.objects.items()}
            for interval, by_ref in wanted.wants.items():
                since = {
                    r: self.perf_since[(interval, r)]
                    for r in by_ref
                    if (interval, r) in self.perf_since
                }
                last = self.perf_last.get(interval)
                elapsed = None if last is None else time.monotonic() - last
                values, newest, calls = await self.call(
                    perf.query,
                    self._pv,
                    self.counters,
                    interval,
                    by_ref,
                    int(ctx.vsphere_perf_batch),
                    since,
                    elapsed,
                    types,
                    timeout=timeout,
                )
                self.perf_calls += calls
                self.perf_last[interval] = time.monotonic()
                for r, t in newest.items():
                    self.perf_since[(interval, r)] = t
                self.perf_values[interval] = values
        except CollectFailure as exc:
            self.perf_error = str(exc)
        except Exception as exc:  # noqa: BLE001 - reported by the perf queries
            self.perf_error = f"QueryPerf failed: {type(exc).__name__}: {exc}"[:300]

    def _refs_of(self, wsdl: str) -> list[str]:
        return sorted(r for r, o in self.mirror.objects.items() if o.wsdl == wsdl)

    async def alarm_definitions(self, refs: list[str], timeout: float) -> dict[str, Any]:
        """Alarm definitions, cached per alarm moref (one call for those not cached)."""
        if refs:
            got = await self.call(alarms.fetch_definitions, self._pv, refs, timeout=timeout)
            self.alarm_defs.update(got)
        return self.alarm_defs

    @property
    def mirror_paths(self) -> dict[str, tuple[str, ...]]:
        return mirror.path_union(self.extra_paths)

    def take_inventory(self) -> InventoryDelta | None:
        """The delta(s) not yet handed to the writer (attached to the job's result)."""
        with self._plock:
            d, self._pending = self._pending, None
        return d


TASK_PAGE = 1000
TASK_PAGES_MAX = 10


def poweroff_evidence(
    content: Any, pv: Any, refs: list[str], lookback_s: float
) -> dict[str, list[poweroff.Evidence]]:
    """Tasks and events of the powered-off VMs within the lookback window (pool thread): one
    `QueryEvents` for the window (power event types only) and one task collector for the
    window, filtered locally to the VMs."""
    vim = pv.vim
    want = set(refs)
    begin = datetime.now(UTC) - timedelta(seconds=lookback_s)
    out: dict[str, list[poweroff.Evidence]] = {r: [] for r in refs}
    flt = vim.event.EventFilterSpec(
        eventTypeId=list(poweroff.EVENT_TYPES),
        time=vim.event.EventFilterSpec.ByTime(beginTime=begin),
    )
    for e in content.eventManager.QueryEvents(flt) or []:
        vm = getattr(getattr(e, "vm", None), "vm", None)
        ref = getattr(vm, "_moId", None)
        if ref in want:
            out[ref].append(
                poweroff.Evidence("event", e._wsdlName, e.userName, e.createdTime)  # noqa: SLF001
            )
    col = content.taskManager.CreateCollectorForTasks(
        vim.TaskFilterSpec(time=vim.TaskFilterSpec.ByTime(timeType="startedTime", beginTime=begin))
    )
    try:
        for _ in range(TASK_PAGES_MAX):
            page = col.ReadNextTasks(TASK_PAGE) or []
            for t in page:
                ref = getattr(t.entity, "_moId", None)
                if ref in want:
                    out[ref].append(
                        poweroff.Evidence(
                            "task",
                            str(t.descriptionId or ""),
                            getattr(t.reason, "userName", None),
                            t.startTime,
                        )
                    )
            if len(page) < TASK_PAGE:
                break
    finally:
        try:
            col.DestroyCollector()
        except Exception:  # noqa: BLE001, S110
            pass
    return out
