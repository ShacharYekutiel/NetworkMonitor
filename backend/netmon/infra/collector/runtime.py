"""[infra-F0] Collector runtime (architecture § IT.3.2–3.3): schedules the queries of the
bindings (and of detached sensors), builds **one job per (device, source) per due time** with
every due query of that device and source in it, runs the jobs through the collector
interface (`sessions.SessionPool.run_job`: job in, result out — no database access there) with
bounded concurrency, and hands the results to the bounded result queue of `writer.py`.

- Scheduling is per (binding, query): a binding sensor's interval is the interval of the query
  it reads (the shortest of the sensors on that query when the user changed one). The network
  poller never runs binding sensors (poller/scheduler.py `UNSCHEDULED_TYPES`), and nothing here
  touches network sensors: stretching and back-pressure apply to binding sensors only.
- The collector reads each binding's snapshot (`template_bindings.resolved`), never the
  template registry. A paused binding or a disabled device is not collected. [1.11 stage D] The
  area toggles are removed: a link paused by the upgrade because its area was OFF reads
  `unknown` "{HELD_MESSAGE}" (netmon.infra.holds) until an admin resumes it.
- Back-pressure: a job holds its concurrency slot until its result is enqueued; a full queue
  makes it wait, so the next jobs start later — visible as lag (`lag_s` stats), never a lost
  result.
- Stretching (data-model § Lag … back-pressure): while the load state is `degraded` /
  `overloaded` (`rt.infra_load`, task F0-09), the queries of templates of priority class
  `inventory`, `capacity` or `certificate` run at ×2 / ×4 their interval.
- `no_credentials` never triggers back-off (it is not an authentication failure).
- First-collection spread (IT-X27, data-model § Lag measurement): a (device, source) job's
  first collection after a start, a plan reload that adds units, a bind or a resume is due at
  `now + f × min(I, infra_first_collection_spread_s)`, `f` in [0, 1) derived from the
  (device, source) (deterministic: a restart does not reshuffle into a burst), `I` the
  shortest interval of the job's units — within one interval. A user's bind / resume starts at
  once while fewer than `infra_first_collection_burst` first collections have started within
  the window; "sync now" / "retry now" are never spread.

Settings (`SETTINGS`): every limit has a stated reason and an adaptive default; they are read
from the settings table when registered there, else the defaults below apply."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import hashlib
import heapq
import logging
import time
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import text as sa_text

from netmon.infra import collectors
from netmon.infra.bindings import resolve
from netmon.infra.bindings.service import (
    PAUSED_MESSAGE,
    STATUS_QUERY,
)
from netmon.infra.collector.cache import ResultCache, SingleFlight
from netmon.infra.collector.cluster import ClusterPlan
from netmon.infra.collector.interface import (
    CollectJob,
    CollectResult,
    DeviceRef,
    ExecCtx,
    QueryResult,
    ResolvedQuery,
    with_ctx_timeout,
)
from netmon.infra.collector.sessions import SessionPool, utc_iso
from netmon.infra.collector.writer import ResultWriter, Target, WriteItem, apply_batch
from netmon.infra.kinds import synthetic
from netmon.services.features import COLLECTOR_FEATURES
from netmon.templates.schema2 import QUERY_TIMEOUT_DEFAULT_S

log = logging.getLogger("netmon.infra.collector")

STRETCH_CLASSES = ("inventory", "capacity", "certificate")
STRETCH_FACTOR = {"degraded": 2, "overloaded": 4}
JOB_DEADLINE_MAX_S = 600.0  # a job never runs longer than this (sum of its query timeouts)
IDLE_SESSION_S = 300.0  # an unused open session is closed after this
LAG_SAMPLES = 2000
NOT_PRESENT_PROBE_DELAY_S = 60.0  # a not_present answer re-detects the version this soon
RELOAD_S = 60.0  # the plan is re-read this often (and at once on a binding change)


def _privilege_key(device_id: int, source: str) -> Any:
    """[infra-S2] the key of the privilege force / due maps: the device id for vSphere (S1's
    key, unchanged), `(device id, source)` for another source."""
    return device_id if source == "vsphere" else (device_id, source)


def internal_failure(gk: tuple[int, str], exc: BaseException) -> CollectResult:
    """[infra-S1] QA D2: an unexpected error that escaped a collection, as a failed result
    (`query` / `internal`). The text names the error type only (an exception text may carry
    what a library put there; the log line has the details)."""
    from netmon.infra.collector.interface import CollectError

    ts = utc_iso()
    return CollectResult(
        CollectJob.new_id(),
        gk[1],
        gk[0],
        ts,
        ts,
        "failed",
        error=CollectError(
            "query", "internal", f"collection failed: internal error ({type(exc).__name__})"
        ),
    )


@dataclass(frozen=True)
class SettingDef:
    default: Callable[[Any], int | bool]  # rt -> default (adapts to the host / DB mode)
    reason: str


# the settings the collector reads (IT-X6: all registered in services/settings.py, which holds
# their defaults — adaptive ones computed there — ranges and reasons)
COLLECTOR_KEYS = (
    "infra_collect_concurrency",
    "infra_sessions_per_target",
    "infra_result_queue_max",
    "infra_write_batch_max",
    "infra_response_max_bytes",
    "infra_query_max_rows",
    "infra_version_probe_interval_s",
    "infra_unknown_on_collection_failure",
    "infra_first_collection_spread_s",
    "infra_first_collection_burst",
)


def _registered_default(key: str) -> Callable[[Any], int | bool]:
    def default(rt: Any) -> int | bool:
        from netmon.services import settings as settings_svc

        return settings_svc.defaults()[key]  # type: ignore[no-any-return]

    return default


def _settings() -> dict[str, SettingDef]:
    from netmon.services import settings as settings_svc

    return {
        k: SettingDef(_registered_default(k), settings_svc.INFRA_REASONS[k]) for k in COLLECTOR_KEYS
    }


SETTINGS: dict[str, SettingDef] = _settings()
# [infra-S1] settings `infra_<key>` passed to the vSphere collector as ExecCtx fields
PRIVILEGE_CHECK_DEADLINE_S = 120.0  # [infra-S1] S1-09 login + check + logout
# [infra-S2] / [infra-S3] ExecCtx field -> its setting (the vendor REST and WinRM limits and the
# WinRM protections), read with the other collector settings
SOURCE_CTX_KEYS = {
    "rest_page_size": "infra_rest_page_size",
    "rest_server_timeout_s": "infra_rest_server_timeout_s",
    "rest_cursor_lookback_s": "infra_rest_cursor_lookback_s",
    "winrm_max_envelope_bytes": "infra_winrm_max_envelope_bytes",
    "winrm_max_elements": "infra_winrm_max_elements",
    "eventlog_lookback_s": "infra_eventlog_lookback_s",
    "winrm_perf_timeout_s": "infra_winrm_perf_timeout_s",  # [win-preview]
    "winrm_https_only": "infra_winrm_https_only",
    "winrm_ntlm_allowed": "infra_ntlm_allowed",
    # [1.11 stage E] the server and hardware collectors
    "ssh_connect_timeout_s": "infra_ssh_connect_timeout_s",
    "ssh_command_timeout_s": "infra_ssh_command_timeout_s",
    "redfish_timeout_s": "infra_redfish_timeout_s",
    "redfish_max_members": "infra_redfish_max_members",
    "ipmi_timeout_s": "infra_ipmi_timeout_s",
    "ipmi_retries": "infra_ipmi_retries",
    "ipmi_max_processes": "infra_ipmi_max_processes",
    "ipmi_backend": "infra_ipmi_backend",  # [1.11] ipmitool or the built-in pyghmi client
}
# [infra-S5] S5-08 the SQL Server session limits (architecture § IT.10.11), read with them
SQL_CTX_KEYS = {
    "sql_statement_timeout_s": "infra_sql_statement_timeout_s",
    "sql_lock_timeout_ms": "infra_sql_lock_timeout_ms",
    "sql_browser_timeout_ms": "infra_sql_browser_timeout_ms",
    "sql_privilege_db_batch": "infra_sql_privilege_db_batch",
    "sql_privilege_skip_dbs": "infra_sql_privilege_skip_dbs",  # owner item 40
}

# [infra-S6] the LDAP / probe limits (architecture § IT.11.13), read with them
EXCH_CTX_KEYS = {
    "ldap_page_size": "infra_ldap_page_size",
    "ldap_timeout_s": "infra_ldap_timeout_s",
    "probe_timeout_s": "infra_probe_timeout_s",
    "psrp_operation_timeout_s": "infra_psrp_operation_timeout_s",  # option B (B7's session)
    "psrp_max_objects": "infra_psrp_max_objects",
    "exchange_psrp_https_only": "infra_exchange_psrp_https_only",
}
# [infra-S6] S6-09 the text of a cmdlet-fed sensor while option B is off (api.md `Sensor`);
# [1.11 stage D] option B runs only where the risk is accepted on the device's PowerShell
# collection sensor (netmon.infra.exchange.acceptance)
CMDLETS_OFF_MESSAGE = "Management cmdlets are off"
PSRP_SOURCE = "psrp"

VSPHERE_CTX_KEYS = (
    "vsphere_update_interval_s",
    "vsphere_resync_interval_s",
    "vsphere_inventory_max_objects",
    "vsphere_perf_batch",
    "vsphere_poweroff_lookback_s",
    "vsphere_tags_interval_s",
)


SOON_QUEUE_KEY = "infra_soon_queue_max"


def _soon_queue_default() -> int:
    from netmon.services import settings as settings_svc

    return int(settings_svc.defaults()[SOON_QUEUE_KEY])


async def read_settings(rt: Any) -> dict[str, Any]:
    out: dict[str, Any] = {k: d.default(rt) for k, d in SETTINGS.items()}
    try:
        from netmon.services import settings as settings_svc

        async with rt.sessionmaker() as session:
            for key in SETTINGS:
                out[key] = await settings_svc.get(session, key)
    except Exception:  # noqa: BLE001 - the defaults apply
        log.warning("Cannot read the collector settings; the defaults apply")
    return out


# ------------------------------------------------------------------ plan
@dataclass
class Unit:
    """One scheduled query: of a binding (`binding_id` > 0) or of a detached sensor."""

    key: tuple[Any, ...]
    device_id: int
    source: str
    binding_id: int
    query: ResolvedQuery
    interval_s: int
    priority_class: str
    targets: list[Target]
    version_text: str | None = None
    each_node: bool = False  # [infra-S4] run in every member node's job (IT.9.1)
    each_member: bool = False  # [infra-S7] run on every member device's host (IT.12.7)


@dataclass
class Plan:
    units: dict[tuple[Any, ...], Unit] = field(default_factory=dict)
    devices: dict[int, DeviceRef] = field(default_factory=dict)
    status_sensors: dict[tuple[int, str], int] = field(default_factory=dict)
    feature_off: dict[int, str] = field(default_factory=dict)  # binding -> feature
    probes: set[int] = field(default_factory=set)  # bindings whose template has a version probe
    # [infra-S4] S4-05 cluster device id -> its binding's collection through the member nodes
    clusters: dict[int, ClusterPlan] = field(default_factory=dict)
    # [infra-S1] via-binding id -> its host device: its units run in the vCenter's job, so the
    # host's own collection-status sensor is fed from that job (ESXi finding 2)
    via_devices: dict[int, int] = field(default_factory=dict)


def spread_fraction(device_id: int, source: str) -> float:
    """[IT-X27] A (device, source)'s place in the first-collection window, in [0, 1): uniform
    over jobs, the same after every restart."""
    h = hashlib.sha256(f"{device_id}:{source}".encode()).digest()
    return int.from_bytes(h[:8], "big") / 2**64


def first_offset(device_id: int, source: str, interval_s: float, spread_s: float) -> float:
    """[IT-X27] Seconds from now to a job's first collection: `f × min(I, spread)`."""
    window = max(0.0, min(float(interval_s), float(spread_s)))
    return spread_fraction(device_id, source) * window


FACTS_INTERVAL_S = 3600  # [infra-S4] S4-04 a facts-only query (lead's brief)


def _interval(sensors: list[Any], default: int) -> int:
    vals = [int(s.interval_s) for s in sensors if s.interval_s]
    return max(10, min(vals) if vals else int(default))


async def _cmdlets_bindings(session: Any, rt: Any) -> set[int]:
    """[infra-S6] S6-09 the bindings whose option B may run (the privilege block is the shared
    gate of `_collect`). [1.11 stage D] The two toggles and the organisation opt-in are
    replaced by the risk acceptance on the device's PowerShell collection sensor: the bindings
    of a device whose `psrp` collection sensor has an accepted `mgmt_cmdlets` risk."""
    from netmon.infra.exchange import acceptance

    return await acceptance.accepted_bindings(session)


def plan_binding(
    b: Any, sensors: list[Any], device: DeviceRef, object_ref: str | None = None
) -> list[Unit]:
    """The units of one active binding: each query that feeds a sensor (template sensor,
    rollup or instance sensor), with its variant resolved; a query no variant applies to is
    not run (its sensors read "not supported on <version>").

    [infra-S1] A via-binding (a host device's `vmware_esxi_host` through its vCenter) is
    planned on the vCenter's device (`device`): its queries join the vCenter's job and session,
    each restricted to the host (`object_ref` in the query's fields)."""
    snap = b.resolved
    pclass = str(snap["template"].get("priority_class") or "availability")
    by_query: dict[str, list[tuple[Any, Target]]] = {}
    for s in sensors:
        cfg = s.config or {}
        if cfg.get("rollup"):
            r = next((x for x in snap.get("rollups") or [] if x["id"] == cfg["rollup"]), None)
            sd = resolve.set_of(snap, r["set"]) if r else None
            if r is None or sd is None:
                continue
            t = Target(s.id, "rollup", sd["query"], b.id, r, sd)
        elif cfg.get("set"):
            sd = resolve.set_of(snap, cfg["set"])
            if sd is None:
                continue
            t = Target(s.id, "instance", sd["query"], b.id, None, sd, cfg.get("instance"))
        elif cfg.get("sensor"):
            d = next((x for x in snap.get("sensors") or [] if x["id"] == cfg["sensor"]), None)
            if d is None:
                continue
            t = Target(s.id, "sensor", d["query"], b.id, d)
        else:
            continue
        by_query.setdefault(str(t.query_id), []).append((s, t))
    # a set's query runs even with no sensor on it yet (before the first sync, and for
    # attributes-only sets): the unit has no targets, its result feeds the set sync (F0-05)
    for sd in snap.get("instance_sets") or []:
        by_query.setdefault(str(sd["query"]), [])
    from netmon.infra.sets import foreach  # [infra-S7] sets over for_each queries: the copies

    foreach.plan_targets(snap, by_query)
    # [infra-S4] S4-04 a query named in the template's `facts` runs even when no sensor or set
    # reads it (its result only sets the binding's `detected_facts`), every FACTS_INTERVAL_S
    facts_only = set()
    for f in snap.get("facts") or []:
        qid = str(f.get("query"))
        if qid not in by_query:
            by_query[qid] = []
            facts_only.add(qid)
    units = []
    for qid, items in by_query.items():
        q = resolve.query_of(snap, qid)
        if q is None:
            continue
        variant = (b.variant_choice or {}).get(qid) if q.get("variants") else None
        eff = resolve.effective(q, variant)
        if eff is None:
            continue
        fields = dict(eff["fields"] or {})
        if object_ref is not None:
            fields["object_ref"] = object_ref
        rq = ResolvedQuery(
            binding_id=b.id,
            query_id=qid,
            kind=eff["kind"],
            fields=fields,
            variant=variant if q.get("variants") else None,
            timeout_s=float(q.get("timeout_s") or QUERY_TIMEOUT_DEFAULT_S),
        )
        units.append(
            Unit(
                key=("b", b.id, qid),
                device_id=device.id,
                source=str(eff["source"]),
                binding_id=b.id,
                query=rq,
                interval_s=FACTS_INTERVAL_S
                if qid in facts_only
                else _interval([s for s, _ in items], q["interval_s"]),
                priority_class=pclass,
                targets=[t for _, t in items],
                version_text=b.detected_version,
                each_node=bool(q.get("each_node")),
                each_member=bool(q.get("each_member")),  # [infra-S7]
            )
        )
    return units


class _ScopedRunner:
    """[infra-S1] A preview runner whose queries are restricted to one object (a via-binding's
    host through its vCenter)."""

    def __init__(self, inner: Any, object_ref: str) -> None:
        self.inner = inner
        self.object_ref = object_ref

    async def run(self, q: ResolvedQuery, timeout_s: float) -> Any:
        scoped = dataclasses.replace(q, fields={**q.fields, "object_ref": self.object_ref})
        return await self.inner.run(scoped, timeout_s)

    async def close(self) -> None:
        await self.inner.close()


def _probe_done(task: asyncio.Task[Any]) -> None:
    """[infra-S1] QA D1: a version-probe task's failure is logged, never left unretrieved."""
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        log.warning("version probe failed: %s", type(exc).__name__, exc_info=exc)


async def _removed_via_hosts(session: Any, via: list[Any]) -> set[int]:
    """[infra-S1] Via-bindings whose host object is removed in vCenter (`deleted_at` set) —
    one statement."""
    if not via:
        return set()
    from sqlalchemy import text

    rows = await session.execute(
        text(
            "SELECT b.id FROM template_bindings b JOIN infra_objects o "
            "ON o.binding_id = b.via_binding_id AND o.ref = b.object_ref "
            "WHERE b.id = ANY(:ids) AND o.deleted_at IS NOT NULL"
        ),
        {"ids": [b.id for b in via]},
    )
    return {int(r[0]) for r in rows}


def plan_detached(s: Any, device: DeviceRef) -> Unit | None:
    ds = (s.config or {}).get("detached_snapshot") or {}
    q = ds.get("query") or {}
    if not q.get("kind") or not q.get("supported", True):
        return None
    qid = f"detached.{s.id}"
    if ds.get("rollup"):
        t = Target(s.id, "rollup", qid, 0, ds["rollup"], ds.get("set"))
    elif ds.get("instance") is not None and ds.get("set"):
        t = Target(s.id, "instance", qid, 0, None, ds["set"], ds["instance"])
    elif ds.get("sensor"):
        t = Target(s.id, "sensor", qid, 0, ds["sensor"])
    else:
        return None
    rq = ResolvedQuery(
        binding_id=0,
        query_id=qid,
        kind=str(q["kind"]),
        fields=dict(q.get("fields") or {}),
        variant=q.get("variant"),
        timeout_s=float(q.get("timeout_s") or QUERY_TIMEOUT_DEFAULT_S),
    )
    return Unit(
        key=("d", s.id),
        device_id=device.id,
        source=str(ds.get("source") or q.get("source")),
        binding_id=0,
        query=rq,
        interval_s=_interval([s], int(q.get("interval_s") or s.interval_s or 60)),
        priority_class="availability",
        targets=[t],
    )


# ------------------------------------------------------------------ the component
class InfraCollector:
    """Runtime component (features manager): runs while at least one infra area is ON."""

    # [1.11 stage D] no area toggle any more; [1.11 stage E] the collector switches re-plan
    features: tuple[str, ...] = ("server_collectors", *COLLECTOR_FEATURES)

    def __init__(self, rt: Any, clock: Callable[[], float] = time.monotonic) -> None:
        self.rt = rt
        self.clock = clock
        # [F0-09] only real time is a measurement of this server's load: a collector driven
        # by a test clock does not feed `rt.infra_load`
        self.report_load = clock is time.monotonic
        self.settings: dict[str, Any] = {k: d.default(rt) for k, d in SETTINGS.items()}
        self.vsphere_ctx: dict[str, Any] = {}  # [infra-S1] ExecCtx vSphere limits (settings)
        self.source_ctx: dict[str, Any] = {}  # [infra-S2] / [infra-S3] REST and WinRM fields
        self.pool = SessionPool(int(self.settings["infra_sessions_per_target"]))
        self.cache = ResultCache(clock)
        self.flight = SingleFlight()
        self.writer = self._make_writer()
        self.plan = Plan()
        self._due: dict[tuple[Any, ...], float] = {}
        self._heap: list[tuple[float, tuple[Any, ...]]] = []
        self._last: dict[int, dict[str, dict[str, Any]]] = {}
        self._sem = asyncio.Semaphore(int(self.settings["infra_collect_concurrency"]))
        self._tasks: set[asyncio.Task[Any]] = set()
        self._task: asyncio.Task[None] | None = None
        self._wake = asyncio.Event()
        self._probe_due: dict[int, float] = {}  # binding -> next version probe
        # [infra-S6] S6-09 member server -> monotonic time until which it is not asked to serve
        # the cmdlets (infra_exchange_psrp_server_retry_s; display copy in server_failures)
        self._psrp_retry: dict[int, float] = {}
        self._first_probe: set[int] = set()  # [infra-S1] new via-bindings: probe at once
        self._first_probed: set[int] = set()
        self._first_run: dict[int, str] = {}  # [infra-S6] Binding.first_run
        # binding -> `first` of the `run_binding_soon` requests that came while an area is ON
        # but the collector is not running yet (starting): run once it is up (`_drain_soon`);
        # one entry per binding, at most `infra_soon_queue_max` (`_queue_soon`)
        self._soon_pending: dict[int, bool] = {}
        self.soon_queue_max = _soon_queue_default()
        self._support_next: Any = None  # [infra-S1] S1-17 next daily support pass (wall clock)
        # [infra-S1] S1-09: next check-only job of a blocked vCenter; forced checks
        self._privilege_due: dict[Any, float] = {}  # [infra-S2] keyed by `_privilege_key`
        self._privilege_force: set[Any] = set()
        # [IT-X27] (device, source) whose next run is its first collection -> already counted
        # in the burst window (a user's bind started at once); start times of first collections
        self._first: dict[tuple[int, str], bool] = {}
        self._first_starts: deque[float] = deque()
        # [IT-X28] jobs popped as due and waiting for a concurrency slot: token -> (sensor
        # ids, due time) — counted as late runs by the load monitor while they wait
        self._slot_wait: dict[int, tuple[list[int], float]] = {}
        self._slot_seq = 0
        # [F0-08] resolved credentials per (device, source), until the next plan reload or a
        # credential change: (handle or None, credential ref or None)
        self._creds: dict[tuple[int, str], Any] = {}
        # the credential each (device, source)'s latest job was built with (a plan reload
        # clears `_creds` while a job runs; single-flight: one job per (device, source))
        self._job_creds: dict[tuple[int, str], Any] = {}
        # [infra-S4] S4-05 (cluster binding, node) -> clock time before which the node is not
        # tried again after it failed to serve (`infra_cluster_node_retry_s`)
        self._node_retry: dict[tuple[int, int], float] = {}
        self.lag_s: deque[float] = deque(maxlen=LAG_SAMPLES)
        self.jobs_run = 0
        self.queries_run = 0
        self.running = False

    # ---------------------------------------------------------------- settings / writer
    def _make_writer(self) -> ResultWriter:
        async def process(batch: list[WriteItem]) -> int:
            return await apply_batch(
                self.rt,
                batch,
                unknown_on_failure=bool(self.settings["infra_unknown_on_collection_failure"]),
            )

        async def failed(count: int, error: str) -> None:
            from netmon.services import events as events_svc

            await events_svc.write_system_event(
                self.rt,
                f"{count} infrastructure collection results could not be written to the "
                f"database after 3 retries ({error})"[:4000],
            )

        return ResultWriter(
            process,
            queue_max=int(self.settings["infra_result_queue_max"]),
            batch_max=int(self.settings["infra_write_batch_max"]),
            on_failure=failed,
            on_final=self._final_flush,
        )

    async def _final_flush(self) -> None:
        """IT-X24: the writer's final stop (from `end()` only) closes the open attribute
        episodes (IT-X15)."""
        from netmon.infra.sets import executor as sets_exec

        await sets_exec.flush_episodes(self.rt)

    @staticmethod
    def _sql_threads(n: int) -> None:
        """[infra-S5] The SQL driver's thread pool follows `infra_collect_concurrency` (no ceiling
        of its own); a change applies at once."""
        try:
            from netmon.infra.sql import client as sql_client
        except ImportError:  # the SQL collector is not in this installation
            return
        sql_client.set_threads(n)

    async def load_settings(self) -> None:
        new = await read_settings(self.rt)
        try:
            from netmon.services import settings as settings_svc

            async with self.rt.sessionmaker() as session:
                self.soon_queue_max = int(await settings_svc.get(session, SOON_QUEUE_KEY))
        except Exception:  # noqa: BLE001 - the value in force stays
            log.warning("Cannot read %s; the previous value stays", SOON_QUEUE_KEY)
        old, self.settings = self.settings, new
        if new["infra_sessions_per_target"] != old["infra_sessions_per_target"]:
            await self.pool.close()
            self.pool = SessionPool(int(new["infra_sessions_per_target"]))
        if new["infra_collect_concurrency"] != old["infra_collect_concurrency"]:
            self._sem = asyncio.Semaphore(int(new["infra_collect_concurrency"]))
        self._sql_threads(int(new["infra_collect_concurrency"]))  # [infra-S5]
        self.writer.batch_max = max(1, int(new["infra_write_batch_max"]))
        await self._vsphere_threads()
        await self._source_ctx()  # [infra-S2] / [infra-S3]
        await self.kerberos_conf()  # [infra-S3] S3-07
        # a new queue size needs an empty queue: until then the old size stays and the change
        # is applied at a later reload (every RELOAD_S)
        if (
            max(1, int(new["infra_result_queue_max"])) != self.writer.stats.queue_max
            and self.writer.depth == 0
        ):
            running = self.writer._task is not None  # noqa: SLF001
            await self.writer.stop()
            self.writer = self._make_writer()
            if running:
                self.writer.start()

    async def _vsphere_threads(self) -> None:
        """[infra-S1] The vSphere thread pool follows `infra_collect_threads_vsphere`
        (automatic when unset; running calls finish on the old pool); the vSphere limits go
        to the collector through `ExecCtx`."""
        from netmon.infra.vsphere.session import THREADS
        from netmon.services import settings as settings_svc

        try:
            async with self.rt.sessionmaker() as session:
                n = await settings_svc.get(session, "infra_collect_threads_vsphere")
                vs = {k: await settings_svc.get(session, f"infra_{k}") for k in VSPHERE_CTX_KEYS}
        except Exception:  # noqa: BLE001 - the pool keeps its size
            log.warning(
                "Cannot read infra_collect_threads_vsphere; the vSphere pool keeps its size"
            )
            return
        THREADS.resize(n)
        self.vsphere_ctx = {k: v for k, v in vs.items() if v is not None}

    async def kerberos_conf(self) -> None:
        """[infra-S3] S3-07 The shared krb5.conf follows the WinRM Kerberos realms (none while
        `infra_servers` is OFF: then SSO's file exactly). A failure keeps the file as it is."""
        from netmon import kerberos_conf

        try:
            await kerberos_conf.refresh(self.rt)
        except Exception:  # noqa: BLE001 - the previous file stays in force
            log.warning("Cannot rewrite krb5.conf for the WinRM realms; the previous one stays")

    async def _source_ctx(self) -> None:
        """[infra-S2] / [infra-S3] The vendor REST and WinRM limits and protections for
        `ExecCtx` (`SOURCE_CTX_KEYS`), and the WinRM auth thread count
        (`infra_collect_threads_winrm`, automatic when unset). A failed read keeps the values in
        force."""
        from netmon.services import settings as settings_svc

        try:
            async with self.rt.sessionmaker() as session:
                vals = {
                    f: await settings_svc.get(session, key)
                    for f, key in (SOURCE_CTX_KEYS | SQL_CTX_KEYS | EXCH_CTX_KEYS).items()  # S5, S6
                }
                threads = await settings_svc.get(session, "infra_collect_threads_winrm")
        except Exception:  # noqa: BLE001 - the previous values stay in force
            log.warning("Cannot read the REST / WinRM collector settings; the previous ones stay")
            return
        self.source_ctx = {f: v for f, v in vals.items() if v is not None}
        try:
            from netmon.infra.winrm import auth as winrm_auth

            winrm_auth.set_threads(int(threads))
        except ImportError:  # the WinRM collector is not in this installation
            pass

    async def settings_changed(self) -> None:
        """IT-X6: `PUT /api/settings` changed an infra setting: apply it now (no restart)."""
        try:
            await self.load_settings()
        except Exception:  # noqa: BLE001 - the previous values stay in force
            log.exception("Applying the changed collector settings failed")

    def exec_ctx(self) -> ExecCtx:
        return ExecCtx(
            response_max_bytes=int(self.settings["infra_response_max_bytes"]),
            query_max_rows=int(self.settings["infra_query_max_rows"]),
            load_harness=synthetic.harness_enabled(),
            **self.vsphere_ctx,
            **self.source_ctx,
        )

    # ---------------------------------------------------------------- lifecycle
    def _any_on(self) -> bool:
        """[1.11 stage D] no area toggle any more: the collector always runs (what it collects
        is decided by the links: a paused link, held or not, collects nothing)."""
        return True

    async def start(self, snapshot: Mapping[str, bool] | None = None) -> None:
        if self._any_on():
            await self.begin()

    async def feature_changed(self, name: str, on: bool) -> None:
        if self._any_on():  # [1.11 stage D] always (no area toggle reaches here any more)
            await self.begin()
        else:
            # QA D1: the last area went OFF — once the collector has stopped (its writer has
            # flushed the results still queued), the plan reload marks every binding's sensors
            # unknown "Feature off: <feature>" (and the collection-status sensors), so no stale
            # "up" / "warning" (or an open alert) stays behind
            await self.end()
            await self.kerberos_conf()  # [infra-S3] S3-07: the WinRM realms leave the file
            try:
                await self.reload()
            except Exception:  # noqa: BLE001 - stopping never fails
                log.exception("Marking the sensors of switched-off bindings failed")

    async def begin(self) -> None:
        await self.load_settings()
        await self.reload()
        self._support_next = None  # [infra-S1] S1-17: a support pass at start-up
        self.writer.start()
        if self._task is None or self._task.done():
            self.running = True
            self._task = asyncio.create_task(self._loop(), name="netmon-infra-collector")
        self._drain_soon()
        self._wake.set()

    async def end(self) -> None:
        self.running = False
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task
            self._task = None
        await self.idle()
        await self.writer.stop(final=True)  # IT-X24: the one final stop
        await self.pool.close()
        if self._soon_pending:  # an area OFF / shutdown: nothing waits for the next start
            log.info(
                "Dropped the immediate collection of %d binding(s) asked while the collector "
                "was starting (stopped): %s",
                len(self._soon_pending),
                sorted(self._soon_pending),
            )
            self._soon_pending.clear()

    async def stop(self) -> None:
        await self.end()

    async def idle(self) -> None:
        while pending := [t for t in self._tasks if not t.done()]:
            await asyncio.gather(*pending, return_exceptions=True)

    # ---------------------------------------------------------------- plan
    async def reload(self) -> None:
        """Re-read the bindings, their sensors and the detached sensors; keep the due times
        of units that still exist (a reload never makes everything run at once)."""
        from sqlalchemy import select

        from netmon.links.schema2 import link_pending

        await link_pending(self.rt)  # [1.11] dual-write: new binding sensors get their link

        from netmon.models import Device, Sensor
        from netmon.models.infra import TemplateBinding

        plan = Plan()
        feature_off_sensors: list[tuple[int, str]] = []
        # (device, source) -> collected by an active binding / why not (paused)
        active_sources: set[tuple[int, str]] = set()
        # IT-X23: (device, source) -> the ids of its bindings (paused ones included), for the
        # status sensor's reason when nothing there is collected
        source_bindings: dict[tuple[int, str], set[int]] = {}
        from netmon.infra import holds

        async with self.rt.sessionmaker() as session:
            held = await holds.held_bindings(session)  # [1.11 stage D]
            devices = {
                d.id: d
                for d in (
                    await session.execute(
                        select(Device).where(
                            Device.id.in_(select(TemplateBinding.device_id).distinct())
                            | Device.id.in_(
                                select(Sensor.device_id).where(
                                    Sensor.config["detached_snapshot"].isnot(None)
                                )
                            )
                        )
                    )
                ).scalars()
            }
            for d in devices.values():
                plan.devices[d.id] = DeviceRef(d.id, d.name, d.host, d.infra_kind)
            bindings = (await session.execute(select(TemplateBinding))).scalars().all()
            infra_sensors = (
                (
                    await session.execute(
                        select(Sensor).where(
                            Sensor.config["binding_id"].isnot(None)
                            | Sensor.config["detached_snapshot"].isnot(None)
                            | (Sensor.config["query"].astext == STATUS_QUERY)
                        )
                    )
                )
                .scalars()
                .all()
            )
            by_binding: dict[int, list[Any]] = {}
            for s in infra_sensors:
                cfg = s.config or {}
                if cfg.get("query") == STATUS_QUERY and cfg.get("binding_id") is None:
                    plan.status_sensors[(s.device_id, str(cfg.get("source")))] = s.id
                elif isinstance(cfg.get("binding_id"), int):
                    by_binding.setdefault(cfg["binding_id"], []).append(s)
                elif cfg.get("detached_snapshot") and s.enabled:
                    dev = plan.devices.get(s.device_id)
                    d = devices.get(s.device_id)
                    if dev is not None and d is not None and d.enabled:
                        u = plan_detached(s, dev)
                        if u is not None:
                            plan.units[u.key] = u
                            active_sources.add((u.device_id, u.source))
            by_id = {b.id: b for b in bindings}
            cmdlets_on = await _cmdlets_bindings(session, self.rt)  # [infra-S6] S6-09
            probe_now: list[int] = []  # [infra-S1] new via-bindings: no version detected yet
            # [infra-S1] via-bindings whose host no longer exists in vCenter (owner decision 2:
            # nothing paused or deleted; the sensors read unknown with the reason)
            gone = await _removed_via_hosts(session, [b for b in bindings if b.via_binding_id])
            for b in bindings:
                d = devices.get(b.device_id)
                if d is None or not d.enabled:
                    continue
                for src in resolve.sources(b.resolved):
                    source_bindings.setdefault((b.device_id, src), set()).add(b.id)
                if b.state != "active":  # IT-X8: paused -> its sensors read unknown
                    msg = holds.HELD_MESSAGE if b.id in held else PAUSED_MESSAGE
                    feature_off_sensors += [
                        (s.id, msg) for s in by_binding.get(b.id, []) if s.enabled
                    ]
                    continue
                coll = collectors.collector_of(b.resolved)
                if not collectors.on(self.rt, coll):
                    # [1.11 stage E] its collector switch is OFF: no job; its sensors (and the
                    # collection-status sensor of a source nothing else collects) read unknown
                    msg = collectors.off_message(str(coll))
                    feature_off_sensors += [
                        (s.id, msg) for s in by_binding.get(b.id, []) if s.enabled
                    ]
                    continue
                if b.resolved["template"].get("version_probe"):
                    plan.probes.add(b.id)
                active_sources.update((b.device_id, src) for src in resolve.sources(b.resolved))
                live = [s for s in by_binding.get(b.id, []) if s.enabled]
                if b.via_binding_id is not None:  # [infra-S1] through its vCenter
                    parent = by_id.get(b.via_binding_id)
                    vc = devices.get(parent.device_id) if parent is not None else None
                    if parent is None or vc is None or not vc.enabled:
                        continue
                    if b.id in gone:
                        from netmon.infra import texts

                        msg = texts.HOST_REMOVED["en"]
                        feature_off_sensors += [(s.id, msg) for s in live]
                        for src in resolve.sources(b.resolved):
                            hs = plan.status_sensors.get((b.device_id, src))
                            if hs is not None:
                                feature_off_sensors.append((hs, msg))
                        continue
                    plan.via_devices[b.id] = b.device_id
                    if b.detected_at is None and b.id in plan.probes:
                        probe_now.append(b.id)  # its variants are chosen by the first probe
                    units = plan_binding(b, live, plan.devices[vc.id], b.object_ref)
                else:
                    units = plan_binding(b, live, plan.devices[b.device_id])
                if any(u.source == PSRP_SOURCE for u in units) and b.id not in cmdlets_on:
                    # [infra-S6] option B off (a toggle or the opt-in): no PSRP job at all;
                    # its sensors read unknown "Management cmdlets are off"
                    off = {t.sensor_id for u in units if u.source == PSRP_SOURCE for t in u.targets}
                    feature_off_sensors += [(sid, CMDLETS_OFF_MESSAGE) for sid in sorted(off)]
                    units = [u for u in units if u.source != PSRP_SOURCE]
                for u in units:
                    plan.units[u.key] = u
                if b.resolved.get("members") and units:  # [infra-S4] a cluster binding
                    plan.clusters[b.device_id] = ClusterPlan(b.id, b.device_id)
            if plan.clusters:
                await self._plan_clusters(session, plan)
                feature_off_sensors += self._drop_memberless_clusters(plan, by_binding)
        # IT-X23 (data-model § Collection status sensor): the collection-status sensor of a
        # (device, source) where nothing is collected (no active binding, no detached sensor)
        # reads unknown instead of keeping its last outcome: "Template binding paused" ([1.11
        # stage D] the hold's text when every binding of the source is held by the upgrade).
        # While something is collected it reports those collections only (a paused binding's
        # queries are not run, so they are never "failed")
        for (dev_id, src), sid in plan.status_sensors.items():
            if (dev_id, src) in active_sources or (dev_id, src) not in source_bindings:
                continue
            d = devices.get(dev_id)
            if d is None or not d.enabled:
                continue
            ids = source_bindings[(dev_id, src)]
            reason = holds.HELD_MESSAGE if ids and ids <= held else PAUSED_MESSAGE
            feature_off_sensors.append((sid, reason))
        self.install_plan(plan)
        # no unit before the first probe chose its variants: probe once, at the next pass
        self._first_probe = {b for b in self._first_probe if b in plan.probes}
        self._first_probe.update(b for b in probe_now if b not in self._first_probed)
        if feature_off_sensors:
            await self._mark_feature_off(feature_off_sensors)
        self._wake.set()

    async def _psrp_servers(self, org_device_id: int) -> list[dict[str, Any]]:
        """[infra-S6] S6-09 (NL-1) the organisation's member servers (`member_of`, source
        `ldap`) in its server order, enabled devices only, without those inside their retry
        pause: `[{device_id, name, host}]`."""
        from netmon.infra import credentials as cr

        now = self.clock()
        async with self.rt.sessionmaker() as session:
            rows = await cr.psrp_members(session, org_device_id)
            enabled = {
                int(r.id)
                for r in (
                    await session.execute(
                        sa_text("SELECT id FROM devices WHERE id = ANY(:d) AND enabled"),
                        {"d": [int(m.id) for m in rows]},
                    )
                ).all()
            }
        return [
            {"device_id": int(m.id), "name": m.name, "host": m.host}
            for m in rows
            if int(m.id) in enabled and self._psrp_retry.get(int(m.id), 0.0) <= now
        ]

    async def _psrp_failures(self, org_device_id: int, facts: Mapping[str, Any]) -> None:
        """[infra-S6] S6-09 `facts["psrp"]["server_failures"]` of a job: each failed server
        waits `infra_exchange_psrp_server_retry_s` (in memory); the list is stored for display
        (`ExchangeCmdlets.server_failures`, codes only: NL-3)."""
        import json

        from netmon.services import settings as settings_svc

        fails = [f for f in facts.get("server_failures") or [] if isinstance(f, Mapping)]
        if "server_failures" not in facts:
            return
        async with self.rt.sessionmaker() as session:
            retry = float(await settings_svc.get(session, "infra_exchange_psrp_server_retry_s"))
            now = self.clock()
            shown: dict[str, Any] = {}
            for f in fails:
                try:
                    did = int(f["device_id"])
                except (KeyError, TypeError, ValueError):
                    continue
                self._psrp_retry[did] = now + retry
                shown[str(did)] = {"reason": str(f.get("reason") or "unreachable")[:64],
                                   "at": f.get("at")}  # fmt: skip
            await session.execute(
                sa_text(
                    "UPDATE infra_exchange_orgs o SET server_failures = CAST(:f AS jsonb) "
                    "FROM template_bindings b WHERE b.id = o.binding_id AND b.device_id = :d"
                ),
                {"f": json.dumps(shown), "d": org_device_id},
            )
            await session.commit()

    async def _plan_clusters(self, session: Any, plan: Plan) -> None:
        """[infra-S4] S4-05 the member nodes of each cluster binding, in collection order: the
        binding's `node_order`, then the other `member_of` (source `winrm`) node devices; only
        enabled devices. Two statements for every cluster together."""
        from sqlalchemy import select, text

        from netmon.infra.collector.cluster import collection_order
        from netmon.models import Device

        by_binding = {c.binding_id: c for c in plan.clusters.values()}
        rows = await session.execute(
            text(
                "SELECT b.id, cs.node_order, r.from_device_id AS node FROM template_bindings b "
                "LEFT JOIN infra_cluster_sources cs ON cs.binding_id = b.id "
                "LEFT JOIN infra_relations r ON r.binding_id = b.id AND r.kind = 'member_of' "
                "AND r.source = 'winrm' AND r.to_device_id = b.device_id "
                "WHERE b.id = ANY(:ids)"
            ),
            {"ids": sorted(by_binding)},
        )
        order: dict[int, list[int]] = {}
        members: dict[int, set[int]] = {}
        for r in rows:
            raw = r.node_order
            if isinstance(raw, str):
                import json

                raw = json.loads(raw)
            order[r.id] = [int(x) for x in raw or [] if isinstance(x, int)]
            members.setdefault(r.id, set()).update(order[r.id])
            if r.node is not None:
                members[r.id].add(int(r.node))
        ids = sorted({d for m in members.values() for d in m})
        nodes = (
            {
                d.id: d
                for d in (await session.execute(select(Device).where(Device.id.in_(ids)))).scalars()
            }
            if ids
            else {}
        )
        for bid, cl in by_binding.items():
            usable = [d for d in members.get(bid, set()) if d in nodes and nodes[d].enabled]
            usable = [d for d in usable if d != cl.device_id]  # never the cluster device itself
            names = {d: nodes[d].name for d in usable}
            cl.nodes = collection_order(order.get(bid, []), usable, names)
            cl.names = names
            for d in usable:
                n = nodes[d]
                plan.devices.setdefault(d, DeviceRef(n.id, n.name, n.host, n.infra_kind))

    @staticmethod
    def _drop_memberless_clusters(
        plan: Plan, by_binding: Mapping[int, list[Any]]
    ) -> list[tuple[int, str]]:
        """[infra-S4] A cluster binding with no member node to collect through (none linked yet,
        or every one disabled) is not collected: its units leave the plan and its sensors read
        unknown "no data yet" (`cluster.NO_MEMBERS_MESSAGE`) — never a failed collection, which
        would put them down. Returns (sensor id, message) for `_mark_feature_off`."""
        from netmon.infra.collector.cluster import NO_MEMBERS_MESSAGE

        out: list[tuple[int, str]] = []
        for dev_id, cp in list(plan.clusters.items()):
            if cp.nodes:
                continue
            del plan.clusters[dev_id]
            for key in [k for k, u in plan.units.items() if u.binding_id == cp.binding_id]:
                del plan.units[key]
            out += [
                (s.id, NO_MEMBERS_MESSAGE) for s in by_binding.get(cp.binding_id, []) if s.enabled
            ]
            sid = plan.status_sensors.get((dev_id, "winrm"))
            if sid is not None and not any(
                u.device_id == dev_id and u.source == "winrm" for u in plan.units.values()
            ):
                out.append((sid, NO_MEMBERS_MESSAGE))
        return out

    def install_plan(self, plan: Plan) -> None:
        """Take a new plan: units that existed keep their due time (a reload never makes
        everything run at once); new units are due at their job's first-collection time
        (IT-X27). No database access (tests drive it with a hand-built plan)."""
        self.plan = plan
        self._creds.clear()  # [F0-08] re-resolved at the next job
        now = self.clock()
        due = {key: self._due[key] for key in plan.units if key in self._due}
        # [IT-X27] units with no due time yet: their job's first collection, spread
        spread = self._spread_s()
        fresh: dict[tuple[int, str], list[tuple[Any, ...]]] = {}
        shortest: dict[tuple[int, str], int] = {}
        for key, u in plan.units.items():
            gk = (u.device_id, u.source)
            shortest[gk] = min(shortest.get(gk, u.interval_s), u.interval_s)
            if key not in due:
                fresh.setdefault(gk, []).append(key)
        self._first = {gk: v for gk, v in self._first.items() if gk in shortest}
        self._job_creds = {gk: h for gk, h in self._job_creds.items() if gk in shortest}
        for gk, keys in fresh.items():
            when = now + first_offset(gk[0], gk[1], shortest[gk], spread)
            for key in keys:
                due[key] = when
            self._first.setdefault(gk, False)
        interval = float(self.settings.get("infra_version_probe_interval_s") or 86_400)
        probes = {}
        for bid in {u.binding_id for u in plan.units.values() if u.binding_id}:
            if bid in plan.probes:
                probes[bid] = self._probe_due.get(bid, now + interval)
        self._probe_due = probes
        self._due = due
        self._heap = [(t, k) for k, t in due.items()]
        heapq.heapify(self._heap)

    async def _mark_feature_off(self, items: list[tuple[int, str]]) -> None:
        """(sensor id, message): set `unknown` with that message (feature off, binding
        paused); an individually paused sensor is left alone."""
        from sqlalchemy import select

        from netmon.models import Device, Sensor
        from netmon.services import events as events_svc
        from netmon.services.sensors import set_sensor_status

        evs = []
        async with self.rt.sessionmaker() as session:
            ids = [i for i, _ in items]
            feats = dict(items)
            # [infra-S1] QA D1: the sources' locks before the sensors (a binding delete waits)
            from sqlalchemy import text as sql_text

            from netmon.infra.inventory import locks

            bids = (
                await session.execute(
                    sql_text(
                        "SELECT DISTINCT (config->>'binding_id')::int FROM sensors "
                        "WHERE id = ANY(:i) AND config->>'binding_id' IS NOT NULL"
                    ),
                    {"i": ids},
                )
            ).scalars()
            await locks.lock_binding_roots(session, list(bids), sensor_ids=ids)  # root first
            rows = (
                await session.execute(
                    select(Sensor, Device)
                    .join(Device, Device.id == Sensor.device_id)
                    .where(Sensor.id.in_(ids))
                )
            ).all()
            for s, d in rows:
                msg = feats[s.id]
                if s.status == "paused":
                    continue
                if s.status == "unknown" and s.status_message == msg:
                    continue
                if s.status == "unknown":
                    s.status_message = msg
                    continue
                ev = await set_sensor_status(session, s, d, "unknown", msg)
                if ev is not None:
                    evs.append(ev)
            await session.commit()
        events_svc.published(self.rt, evs)

    # ---------------------------------------------------------------- scheduling
    def _stretch(self, u: Unit) -> int:
        load = getattr(self.rt, "infra_load", None)
        state = getattr(load, "state", "ok") if load is not None else "ok"
        if u.priority_class in STRETCH_CLASSES:
            return STRETCH_FACTOR.get(state, 1)
        return 1

    def stretched(self) -> dict[int, int]:
        """[F0-09] sensor id -> the interval it is collected at now, for every binding sensor
        whose query is stretched (`Sensor.stretched_interval_s`); empty while the load is ok."""
        out: dict[int, int] = {}
        for u in self.plan.units.values():
            factor = self._stretch(u)
            if factor > 1:
                for t in u.targets:
                    out[t.sensor_id] = u.interval_s * factor
        return out

    def load_changed(self) -> None:
        """[F0-09] The load eased: a stretched query does not wait out its long interval; it
        is due at most one (now shorter) interval from now."""
        now = self.clock()
        for key, u in self.plan.units.items():
            if u.priority_class not in STRETCH_CLASSES:
                continue
            nxt = now + u.interval_s * self._stretch(u)
            if self._due.get(key, now) > nxt:
                self._due[key] = nxt
                heapq.heappush(self._heap, (nxt, key))
        self._wake.set()

    def due_groups(
        self, now: float | None = None
    ) -> list[tuple[tuple[int, str], list[Unit], float]]:
        """Pop the due units, grouped by (device, source): one job each. A group whose job is
        still running keeps its units due (they join the next job)."""
        now = self.clock() if now is None else now
        groups: dict[tuple[int, str], list[Unit]] = {}
        first_due: dict[tuple[int, str], float] = {}
        keep = []
        while self._heap and self._heap[0][0] <= now:
            when, key = heapq.heappop(self._heap)
            if self._due.get(key) != when:
                continue  # superseded
            u = self.plan.units.get(key)
            if u is None:
                continue
            gk = (u.device_id, u.source)
            if self.flight.busy(gk):
                keep.append((when, key))
                continue
            if gk not in groups and gk in self._first:  # [IT-X27] its first collection
                if not self._first.pop(gk):
                    self._first_starts.append(now)
            groups.setdefault(gk, []).append(u)
            first_due[gk] = min(first_due.get(gk, when), when)
            nxt = when + u.interval_s * self._stretch(u)
            if nxt <= now:
                nxt = now + u.interval_s * self._stretch(u)
            self._due[key] = nxt
            heapq.heappush(self._heap, (nxt, key))
        for item in keep:
            heapq.heappush(self._heap, item)
        return [(gk, units, first_due[gk]) for gk, units in groups.items()]

    def _spread_s(self) -> float:
        return max(0.0, float(self.settings.get("infra_first_collection_spread_s", 60) or 0))

    def burst_allows(self, now: float) -> bool:
        """[IT-X27] May a user's bind / resume start its first collection at once? Yes while
        fewer than `infra_first_collection_burst` first collections started within the last
        `infra_first_collection_spread_s` (always with a spread of 0)."""
        spread = self._spread_s()
        if spread <= 0:
            return True
        while self._first_starts and self._first_starts[0] < now - spread:
            self._first_starts.popleft()
        return len(self._first_starts) < int(self.settings.get("infra_first_collection_burst", 10))

    def probe_and_run_soon(self, binding_ids: list[int]) -> None:
        """[infra-S6] QA8 DEFECT_CONFIRM_BIND (`svc.first_run`): bindings a confirm created with
        defaults get what a bind gives — the version probe at once (not the daily pass; their
        variants are chosen by it), then their first collection (`run_binding_soon`); at most
        `infra_first_run_concurrency` at a time, the others `first_run_state` "waiting"."""
        if not self.running or not binding_ids:
            return
        for bid in binding_ids:  # visible as soon as the confirm answers
            self._first_run.setdefault(bid, "waiting")
        task = asyncio.create_task(self._probe_then_soon(list(binding_ids)))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def first_run_state(self, binding_id: int) -> str | None:
        """api.md `Binding.first_run`: "waiting" while the binding's first run is queued behind
        `infra_first_run_concurrency`, "running" from its version probe until its first
        collection is asked; None otherwise."""
        return self._first_run.get(binding_id)

    async def _probe_then_soon(self, binding_ids: list[int]) -> None:
        from netmon.services import settings as settings_svc

        ids = list(dict.fromkeys(binding_ids))
        try:
            async with self.rt.sessionmaker() as session:
                cap = int(await settings_svc.get(session, "infra_first_run_concurrency"))
            await self.reload()  # the new bindings in the plan (their probes in `plan.probes`)
            sem = asyncio.Semaphore(max(1, cap))

            async def one(bid: int) -> None:
                async with sem:
                    self._first_run[bid] = "running"
                    try:
                        if bid in self.plan.probes and bid not in self._first_probed:
                            self._first_probed.add(bid)
                            self._first_probe.discard(bid)
                            try:
                                await self.probe_binding(bid)
                            except Exception:  # noqa: BLE001 - the daily pass retries
                                log.warning("The first version probe of binding %s failed", bid)
                        await self._soon(bid, True)
                    finally:
                        self._first_run.pop(bid, None)

            await asyncio.gather(*(one(b) for b in ids))
        finally:
            for bid in ids:  # never left "waiting" (a stop or a failed reload)
                self._first_run.pop(bid, None)

    def run_binding_soon(self, binding_id: int, first: bool = True) -> None:
        """The binding's collection soon (api.md `run_soon`). `first` (a bind / resume): at once
        unless a burst of first collections is under way, then within its spread window
        (IT-X27); `first=False` ("sync now"): at once, never spread. While the collector is
        starting, the request waits for it (`_queue_soon`)."""
        if not self.running:
            self._queue_soon(binding_id, first)
            return
        task = asyncio.create_task(self._soon(binding_id, first))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _queue_soon(self, binding_id: int, first: bool) -> None:
        """A `run_binding_soon` while the collector is not running. With an area ON it is
        starting (`FeatureManager.apply` shows the toggle ON before `begin` has finished): the
        request waits for `begin` (`_drain_soon`), else a bind in that window — after the start's
        reload read the bindings — would wait for the next plan reload (RELOAD_S) and its spread.
        Every area OFF: nothing will start, nothing is kept (logged). One entry per binding (a
        repeat keeps one; "sync now" `first=False` is never spread, so it wins). Bounded by
        `infra_soon_queue_max`; a request beyond it is logged, and the drain's plan reload still
        puts its binding in the plan (first collection spread within its interval, IT-X27)."""
        if not self._any_on():
            log.info(
                "Binding %s: immediate collection not kept, every infrastructure area is OFF",
                binding_id,
            )
            return
        if binding_id in self._soon_pending:
            self._soon_pending[binding_id] = self._soon_pending[binding_id] and first
            return
        if len(self._soon_pending) >= max(1, int(self.soon_queue_max)):
            log.warning(
                "Binding %s: immediate collection not kept while the collector starts (%s = %s "
                "reached); its first collection follows the start's spread",
                binding_id,
                SOON_QUEUE_KEY,
                self.soon_queue_max,
            )
            return
        self._soon_pending[binding_id] = first

    def _drain_soon(self) -> None:
        """`begin`: the requests queued while the collector was starting, after one plan reload
        (the bindings committed meanwhile), as `run_binding_soon` (the burst and the spread
        apply; the jobs run through the loop's concurrency slots)."""
        if not self.running or not self._soon_pending:
            return
        pending, self._soon_pending = self._soon_pending, {}
        task = asyncio.create_task(self._soon_many(pending))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _soon_many(self, pending: Mapping[int, bool]) -> None:
        try:
            await self.reload()
        except Exception:  # noqa: BLE001 - the loop's periodic reload picks them up
            log.exception("Re-reading the plan for the bindings bound during the start failed")
            return
        for binding_id, first in pending.items():  # a deleted binding has no unit: nothing
            self._schedule_soon(binding_id, first)

    async def _soon(self, binding_id: int, first: bool = True) -> None:
        await self.reload()
        self._schedule_soon(binding_id, first)

    def _schedule_soon(self, binding_id: int, first: bool) -> None:
        now = self.clock()
        gks = {
            (u.device_id, u.source) for u in self.plan.units.values() if u.binding_id == binding_id
        }
        if first:
            # a job already counted (another binding of the same device and source) or a burst
            # in progress keeps the spread due time the reload gave it
            gks = {gk for gk in gks if self._first.get(gk) is not True}
            allowed = set()
            for gk in sorted(gks):
                if not self.burst_allows(now):
                    break
                self._first_starts.append(now)
                self._first[gk] = True
                allowed.add(gk)
            gks = allowed
        for key, u in self.plan.units.items():
            if u.binding_id == binding_id and (u.device_id, u.source) in gks:
                self._due[key] = now
                heapq.heappush(self._heap, (now, key))
        self._wake.set()

    async def run_due(self, now: float | None = None) -> int:
        """Start the jobs of every due group (bounded by `infra_collect_concurrency`) and wait
        for them; returns the number of jobs (tests drive the collector with this)."""
        groups = self.due_groups(now)
        tasks = [asyncio.create_task(self._run_group(gk, units, due)) for gk, units, due in groups]
        if tasks:
            await asyncio.gather(*tasks)
        return len(tasks)

    def binding_changed(self, binding_id: int) -> None:
        """A binding was changed or removed: forget its cached results and statuses and
        re-read the plan."""
        self.forget_binding(binding_id)
        if not self.running:
            return
        task = asyncio.create_task(self.reload())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _loop(self) -> None:
        last_reload = self.clock()
        while self.running:
            self._wake.clear()
            try:
                if self.clock() - last_reload >= RELOAD_S:
                    last_reload = self.clock()
                    await self.load_settings()
                    await self.reload()
                for gk, units, due in self.due_groups():
                    task = asyncio.create_task(self._run_group(gk, units, due))
                    self._tasks.add(task)
                    task.add_done_callback(self._tasks.discard)
                self._start_probes()
                self._start_support_pass()  # [infra-S1] S1-17
                await self.pool.close_idle(IDLE_SESSION_S)
            except Exception:  # noqa: BLE001 - the loop never dies
                log.exception("Infrastructure collector loop failed")
            timeout = 30.0
            if self._heap:
                timeout = max(0.05, min(timeout, self._heap[0][0] - self.clock()))
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), timeout)

    # ---------------------------------------------------------------- [infra-S1] support pass
    def _start_support_pass(self) -> asyncio.Task[Any] | None:
        now = self.rt.clock.now()
        if self._support_next is not None and now < self._support_next:
            return None
        self._support_next = now + timedelta(days=366)  # set properly once the pass has run
        task = asyncio.create_task(self.support_pass())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def support_pass(self) -> int:
        """S1-17: recompute every binding's `version_status` from its snapshot and today's date
        (no remote call); schedule the next pass at 00:05 local. Returns the changes."""
        from netmon.infra.bindings import service as svc
        from netmon.infra.bindings import version as ver
        from netmon.services import events as events_svc
        from netmon.services import settings as settings_svc

        now = self.rt.clock.now()
        try:
            async with self.rt.sessionmaker() as session:
                events = await svc.support_pass(session, self.rt, now)
                tz = await settings_svc.get(session, "timezone")
                await session.commit()
        except Exception:  # noqa: BLE001 - retried at the next pass
            log.exception("The daily support pass failed")
            self._support_next = now + timedelta(hours=1)
            return 0
        self._support_next = ver.next_support_pass(tz, now)
        if events:
            events_svc.published(self.rt, events)
            await self.reload()
        return len(events)

    # ---------------------------------------------------------------- version probes
    def _start_probes(self, now: float | None = None) -> list[asyncio.Task[Any]]:
        """Daily (`infra_version_probe_interval_s`) re-detection of each binding's product
        version, and soon after a query reported `not_present` (data-model § Version
        detection)."""
        now = self.clock() if now is None else now
        interval = float(self.settings.get("infra_version_probe_interval_s") or 86_400)
        tasks = []
        first, self._first_probe = self._first_probe, set()
        self._first_probed |= first
        for bid, due in [*list(self._probe_due.items()), *((b, now) for b in sorted(first))]:
            if due > now:
                continue
            self._probe_due[bid] = now + interval
            task = asyncio.create_task(self.probe_binding(bid))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
            task.add_done_callback(_probe_done)  # [infra-S1] QA D1: never "never retrieved"
            tasks.append(task)
        return tasks

    async def probe_binding(self, binding_id: int) -> bool:
        """Run the version probe of one binding and store it (one `infra_binding_version`
        event when the version changed). Returns whether the version changed."""
        from netmon.infra.bindings import preview as pv
        from netmon.infra.bindings import service as svc
        from netmon.models import Device
        from netmon.models.infra import TemplateBinding
        from netmon.services import events as events_svc

        async with self.rt.sessionmaker() as session:
            b = await session.get(TemplateBinding, binding_id)
            if b is None or b.state != "active":
                return False
            d = await session.get(Device, b.device_id)
            object_ref = None
            if b.via_binding_id is not None:  # [infra-S1] through the vCenter's device
                parent = await session.get(TemplateBinding, b.via_binding_id)
                d = await session.get(Device, parent.device_id) if parent is not None else None
                object_ref = b.object_ref
            elif (b.resolved or {}).get("members"):  # [infra-S4] through a member node, never
                node = self.cluster_probe_node(binding_id)  # the cluster device's own host
                d = await session.get(Device, node) if node is not None else None
            if d is None:
                return False
            snap = b.resolved
            from netmon.infra import credentials as cr

            # QA D2: the version probe authenticates like the collection (handle, back-off)
            handles, blocked = await cr.runner_credentials(session, d, resolve.sources(snap))
            facts = await cr.runner_facts(session, d, resolve.sources(snap))  # [1.11 stage E]
            runner = pv.Runner(
                DeviceRef(d.id, d.name, d.host, d.infra_kind),
                self.exec_ctx(),
                credentials=handles,
                open_credential=self.open_credential,
                blocked=blocked,
                facts=facts,
            )
            await session.rollback()
            deadline = asyncio.get_running_loop().time() + pv.PREVIEW_DEADLINE_S
            if object_ref is not None:
                runner = _ScopedRunner(runner, object_ref)
            try:
                probe = await pv.probe_version(snap, runner, deadline, binding_id)
            finally:
                await runner.close()
            # [infra-S1] QA D1: the source lock before the binding row is updated (a via-binding
            # row's update re-checks its vCenter key); a binding deleted meanwhile just stops
            from netmon.infra.inventory import locks

            if not await locks.lock_binding_root(session, binding_id, updates_self=True):
                await session.rollback()
                return False
            b = await session.get(TemplateBinding, binding_id, populate_existing=True)
            if b is None:
                return False
            events = await svc.probe_and_store(session, self.rt, b, probe)
            await session.commit()
        events_svc.published(self.rt, events)
        if events:
            self.rt.config_changed("binding", binding_id, "updated")
            await self.reload()
        return bool(events)

    # ---------------------------------------------------------------- one job
    def credentials_changed(self) -> None:
        """[F0-08] A credential, an assignment or a back-off changed: resolve again."""
        self._creds.clear()
        if self.running:  # [infra-S3] S3-07: a winrm realm / KDC may have changed
            task = asyncio.create_task(self.kerberos_conf())
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    def run_device_soon(self, device_id: int, source: str) -> None:
        """[F0-08] "Retry now": the (device, source)'s queries are due at once."""
        if not self.running:
            return
        now = self.clock()
        for key, u in self.plan.units.items():
            if u.device_id == device_id and u.source == source:
                self._due[key] = now
                heapq.heappush(self._heap, (now, key))
        self._wake.set()

    async def resolve_credential(self, gk: tuple[int, str]) -> Any:
        """[F0-08] The ONE place a job's credential is decided (`credentials.resolve_device`):
        a `CredentialHandle` (never a secret) or None. A later remote collector receives the
        per-job secret for this handle instead of the key."""
        from netmon.infra import credentials as cr

        if gk in self._creds:
            return self._creds[gk]
        kind = cr.SOURCE_KIND.get(gk[1])
        handle = None
        if kind is not None:
            from netmon.models import Device

            async with self.rt.sessionmaker() as session:
                d = await session.get(Device, gk[0])
                if d is not None:
                    handle = (await cr.resolve_device(session, d, kind)).handle
        self._creds[gk] = handle
        return handle

    async def open_credential(self, handle: Any) -> Any:
        """The secret of `handle` for a session (in this process; never logged)."""
        from netmon.infra import credentials as cr

        async with self.rt.sessionmaker() as session:
            return await cr.open_handle(session, handle)

    async def _blocked(self, gk: tuple[int, str], handle: Any) -> CollectResult | None:
        """[F0-08] While the pair or its credential is paused (authentication back-off), no
        collection is attempted: a failed result says why (not counted as a new failure)."""
        from datetime import UTC, datetime

        from netmon.infra import backoff
        from netmon.infra import credentials as cr
        from netmon.infra.bindings.service import SOURCE_LABELS
        from netmon.infra.collector.interface import CollectError

        if handle is None:
            return None
        now = datetime.now(UTC)
        async with self.rt.sessionmaker() as session:
            s = await backoff.settings(session)
            block = await backoff.blocked(session, gk[0], gk[1], handle.ref, now, s.enabled)
        if block is None:
            return None
        msg = cr.paused_message(SOURCE_LABELS.get(gk[1], gk[1]), block.until, now)
        ts = utc_iso()
        return CollectResult(
            CollectJob.new_id(),
            gk[1],
            gk[0],
            ts,
            ts,
            "failed",
            error=CollectError("auth", "auth_failed", msg),
        )

    def force_privilege_check(self, device_id: int, source: str = "vsphere") -> None:
        """[infra-S1] S1-09: the next job of the device's source (vSphere; [infra-S2]
        `storage_api`) checks the privileges first (an admin's "check now", an acceptance or its
        withdrawal) and runs at once."""
        key = _privilege_key(device_id, source)
        self._privilege_force.add(key)
        self._privilege_due.pop(key, None)
        self.run_device_soon(device_id, source)

    async def _vsphere_gate(self, gk: tuple[int, str]) -> tuple[dict[str, Any], Any]:
        """[infra-S1] S1-09, kept by name ([infra-S2] S2-07: `_privilege_gate` keyed by source)."""
        return await self._privilege_gate(gk)

    async def _privilege_gate(self, gk: tuple[int, str]) -> tuple[dict[str, Any], Any]:
        """[infra-S1] S1-09 (architecture § IT.6.6 "Privilege state"): what the job needs to
        apply the block — the accepted digest, the protection switch, the check interval and
        batch — and, for a **blocked** source, either a check-only job (login, check, logout;
        at the check interval or when forced) or, between checks, the blocked result without
        any remote call. One statement plus three settings reads."""
        from sqlalchemy import text

        from netmon.infra.collector.interface import CollectError
        from netmon.infra.privileges import state as pstate
        from netmon.services import settings as settings_svc

        src = pstate.SOURCES[gk[1]]
        via = "AND b.via_binding_id IS NULL " if src.via else ""
        sql = (
            "SELECT s.risk_accepted_digest, s.privileges_excess, s.privilege_state, "
            "s.privileges_digest, cs.state, cs.error FROM template_bindings b "
            f"JOIN {src.table} s ON s.binding_id = b.id "
            "LEFT JOIN infra_collection_state cs ON cs.device_id = b.device_id "
            "AND cs.source = :src "
            f"WHERE b.device_id = :d {via}ORDER BY b.id LIMIT 1"
        )
        if src.key_column == "device_id":  # [infra-S3] S3-08: one row per server
            sql = (
                "SELECT s.risk_accepted_digest, s.privileges_excess, s.privilege_state, "
                f"s.privileges_digest, cs.state, cs.error FROM {src.table} s "
                "LEFT JOIN infra_collection_state cs ON cs.device_id = s.device_id "
                "AND cs.source = :src WHERE s.device_id = :d"
            )
        by_target: dict[str, str | None] | None = None
        async with self.rt.sessionmaker() as session:
            row = (await session.execute(text(sql), {"d": gk[0], "src": src.source})).first()
            if src.source == "db":  # [infra-S5] S5-04 each instance binding's acceptance
                from netmon.infra.sql.session import binding_key_str

                by_target = {
                    binding_key_str(r.params or {}): r.risk_accepted_digest
                    for r in (
                        await session.execute(
                            text(
                                "SELECT b.params, s.risk_accepted_digest FROM template_bindings b "
                                f"JOIN {src.table} s ON s.binding_id = b.id "
                                "WHERE b.device_id = :d ORDER BY b.id"
                            ),
                            {"d": gk[0]},
                        )
                    ).all()
                }
            block = bool(await settings_svc.get(session, src.protection_key))
            interval = float(await settings_svc.get(session, src.interval_key))
            batch = (
                int(await settings_svc.get(session, "infra_vsphere_privilege_batch"))
                if src.source == "vsphere"
                else 0
            )
        key = _privilege_key(gk[0], gk[1])
        force = key in self._privilege_force
        self._privilege_force.discard(key)
        facts: dict[str, Any] = {
            "accepted_digest": row.risk_accepted_digest if row is not None else None,
            "block": block,
            "force": force,
            "interval_s": interval,
            "batch": batch,
        }
        if by_target is not None:
            facts["by_target"] = by_target
        if row is None or row.state != "blocked":
            return facts, None
        # [1.11 stage D] DEFECT_STALE_BLOCK: the collection state is written by the writer,
        # after the job; a check that found the account read only (the link's "Check now", or
        # the forced check-only job whose `ok` is still queued) is in the source row at once.
        # A `blocked` state the stored report no longer supports is stale: the job runs, with a
        # fresh check in its session first (a pooled session may still hold the report of the
        # blocked account), which blocks it again if the rights are beyond read (nothing weaker)
        stored = {
            "state": row.privilege_state,
            "digest": row.privileges_digest,
            "excess": row.privileges_excess or [],
        }
        if not pstate.blocking(stored, row.risk_accepted_digest, block):
            return {**facts, "force": True}, None
        now = self.clock()
        if force or now >= self._privilege_due.get(key, 0.0):
            self._privilege_due[key] = now + interval
            return {**facts, "force": True, "check_only": True}, None
        ts = utc_iso()
        msg = row.error or pstate.blocked_message(src, {"excess": row.privileges_excess or []})
        return facts, CollectResult(
            CollectJob.new_id(),
            gk[1],
            gk[0],
            ts,
            ts,
            "failed",
            error=CollectError("privileges", "excess_privileges", msg),
        )

    def build_job(
        self, gk: tuple[int, str], units: list[Unit], credential: Any = None
    ) -> CollectJob:
        device = self.plan.devices[gk[0]]
        # [win-preview] a perf_counter query's timeout is at least infra_winrm_perf_timeout_s
        ctx = self.exec_ctx()
        queries = [with_ctx_timeout(u.query, ctx) for u in units]
        deadline = min(JOB_DEADLINE_MAX_S, sum(q.timeout_s for q in queries) + 5.0)
        return CollectJob(
            job_id=CollectJob.new_id(),
            source=gk[1],
            device=device,
            binding_ids=sorted({u.binding_id for u in units if u.binding_id}),
            queries=queries,
            credential=credential,  # F0-08: the resolver's handle (never a secret)
            deadline_s=deadline,
            previous_facts=None,
        )

    def waiting(self) -> list[tuple[list[int], float]]:
        """[IT-X28] Runs that are due and have not started, as (sensor ids, age in seconds):
        units past their due time (e.g. kept due while their (device, source) job still runs)
        and jobs waiting for a concurrency slot. Observation only; empty while stopped or
        driven by a test clock (`report_load`)."""
        if not self.running or not self.report_load:
            return []
        now = self.clock()
        out: list[tuple[list[int], float]] = []
        for key, due in self._due.items():
            if due < now:
                u = self.plan.units.get(key)
                if u is not None:
                    out.append(([t.sensor_id for t in u.targets], now - due))
        out += [(ids, now - due) for ids, due in self._slot_wait.values() if due < now]
        return out

    async def _run_group(self, gk: tuple[int, str], units: list[Unit], due: float) -> None:
        self._slot_seq += 1
        token = self._slot_seq
        self._slot_wait[token] = ([t.sensor_id for u in units for t in u.targets], due)
        sem = self._sem  # a settings change may replace it meanwhile
        try:
            await sem.acquire()
        finally:
            self._slot_wait.pop(token, None)
        try:
            started = self.clock()
            self.lag_s.append(max(0.0, started - due))
            load = getattr(self.rt, "infra_load", None)
            if load is not None and self.report_load:  # [F0-09] one run per sensor served
                load.observe_many([t.sensor_id for u in units for t in u.targets], started - due)
            try:
                result = await self.flight.run(gk, lambda: self._collect(gk, units))
            except Exception as exc:  # noqa: BLE001 - a job never kills the collector
                log.exception("Collection of device %s source %s failed", gk[0], gk[1])
                # [infra-S1] QA D2: still a failed collection (state, staleness, the
                # collection-status sensor), never a silent `ok`
                result = internal_failure(gk, exc)
            await self._enqueue(gk, units, result)
        finally:
            sem.release()

    async def _collect(self, gk: tuple[int, str], units: list[Unit]) -> CollectResult:
        if gk[1] == "http" and any(u.each_member for u in units):  # [infra-S7] S7-06
            return await self._collect_each_member(gk, units)
        cluster = self.plan.clusters.get(gk[0])
        if cluster is not None and gk[1] == "winrm":  # [infra-S4] through the member nodes
            return await self._collect_cluster(gk, units, cluster)
        cached: list[QueryResult] = []
        to_run: list[Unit] = []
        for u in units:
            hit = self.cache.get((gk[0], gk[1], u.binding_id, u.query.query_id))
            if hit is not None:
                cached.append(hit)
            else:
                to_run.append(u)
        if not to_run:
            ts = utc_iso()
            return CollectResult(CollectJob.new_id(), gk[1], gk[0], ts, ts, "ok", results=cached)
        # QA D5: the cache generation of each binding when the job starts ("sync now" drops
        # the binding's results meanwhile: this job's rows are then not put back)
        gens = {u.binding_id: self.cache.generation(u.binding_id) for u in to_run}
        handle = await self.resolve_credential(gk)
        self._job_creds[gk] = handle
        blocked = await self._blocked(gk, handle)
        if blocked is not None:
            return blocked
        facts = None
        # [infra-S1] S1-09 / [infra-S2] S2-07 / [infra-S3] S3-08 (per device) gate
        from netmon.infra.privileges import state as pstate

        if gk[1] in pstate.SOURCES:  # every source with a privilege state (the registry)
            facts, short = await self._privilege_gate(gk)
            if short is not None:
                return short
            if facts.get("check_only"):
                to_run = []
        job = self.build_job(gk, to_run, handle)
        job = await self._with_cursors(job)  # [infra-S2] S2-06 stored query cursors
        if facts is not None:
            job = dataclasses.replace(
                job,
                previous_facts={"privileges": facts},
                deadline_s=max(job.deadline_s, PRIVILEGE_CHECK_DEADLINE_S),
            )
        if gk[1] == "ssh":  # [1.11 stage E] the device's pinned SSH host key (config backup's)
            from netmon.infra import credentials as cr

            async with self.rt.sessionmaker() as session:
                pinned = await cr.ssh_host_key(session, gk[0])
            job = dataclasses.replace(
                job, previous_facts={**(job.previous_facts or {}), "ssh_host_key": pinned}
            )
        if gk[1] == PSRP_SOURCE:  # [infra-S6] S6-09 the member servers (NL-1), in order
            servers = await self._psrp_servers(gk[0])
            job = dataclasses.replace(
                job, previous_facts={**(job.previous_facts or {}), "psrp": {"servers": servers}}
            )
        # the job crosses the interface as plain data (as it will to a remote collector)
        job = CollectJob.from_dict(dataclasses.asdict(job))
        result = await self.pool.run_job(job, self.exec_ctx(), self.open_credential)
        result = CollectResult.from_dict(dataclasses.asdict(result))
        if gk[1] == PSRP_SOURCE:  # [infra-S6] S6-09 the retry clock and its display copy
            await self._psrp_failures(gk[0], (result.facts or {}).get("psrp") or {})
        if gk[1] == "ssh":  # [1.11 stage E] first use: pin; a different key: mark it changed
            from netmon.infra import sshkeys

            await sshkeys.apply_fact(self.rt, gk[0], (result.facts or {}).get("ssh_host_key"))
        self.jobs_run += 1
        self.queries_run += len(job.queries)
        by_key = {(u.binding_id, u.query.query_id): u for u in to_run}
        for r in result.results:
            u = by_key.get((r.binding_id, r.query_id))
            if u is None:
                continue
            self.cache.put(
                (gk[0], gk[1], u.binding_id, r.query_id), r, u.interval_s, gens.get(u.binding_id)
            )
            if u.binding_id and r.status == "not_present" and u.binding_id in self._probe_due:
                # "class / column / path not found": the product may have changed version
                self._probe_due[u.binding_id] = min(
                    self._probe_due[u.binding_id], self.clock() + NOT_PRESENT_PROBE_DELAY_S
                )
            if u.binding_id:
                self._last.setdefault(u.binding_id, {})[r.query_id] = {
                    "status": r.status,
                    "message": r.message,
                }
        if cached:
            result = dataclasses.replace(result, results=[*result.results, *cached])
            if result.outcome == "failed" and (
                result.error is None or result.error.step == "query"
            ):
                # every query that ran failed, but cached ones answered: the job is partial, not
                # failed with the failing query's message (owner's ONTAP 9.12.1P5 round,
                # finding 7: the Cluster sensor showed EMS's 400)
                result = dataclasses.replace(result, outcome="partial", error=None)
        return result

    # ---------------------------------------------------------------- [infra-S7] each_member
    async def _collect_each_member(self, gk: tuple[int, str], units: list[Unit]) -> CollectResult:
        """[infra-S7] S7-06 a farm device's `http` pass with `each_member` queries (architecture
        § IT.12.7): the other queries as always (the farm device's own host, its credential
        rules); each `each_member` query once per member device, on the member's host, without
        a credential (`infra.sharepoint.checks`), merged into one result per query."""
        from netmon.infra.sharepoint import checks

        started = utc_iso()
        ordinary = [u for u in units if not u.each_member]
        base = await self._collect(gk, ordinary) if ordinary else None
        merged = await checks.run_pass(self, gk, [u for u in units if u.each_member])
        for r in merged:
            self._last.setdefault(r.binding_id, {})[r.query_id] = {
                "status": r.status,
                "message": r.message,
            }
        if base is None:
            return CollectResult(
                CollectJob.new_id(), gk[1], gk[0], started, utc_iso(), "ok", results=merged
            )
        return dataclasses.replace(base, results=[*base.results, *merged])

    # ---------------------------------------------------------------- [infra-S4] clusters
    async def _nodes_state(self, nodes: list[int]) -> tuple[dict[int, str], float]:
        """(node -> why its privilege state keeps it from serving, the retry time): a node
        whose (device, `winrm`) collection is `blocked`, or whose account has unaccepted excess
        rights while the protection is ON. One statement plus two settings reads."""
        from sqlalchemy import text

        from netmon.services import settings as settings_svc

        out: dict[int, str] = {}
        async with self.rt.sessionmaker() as session:
            retry = float(await settings_svc.get(session, "infra_cluster_node_retry_s"))
            protect = bool(await settings_svc.get(session, "infra_winrm_block_excess_privileges"))
            if not nodes:
                return out, retry
            rows = await session.execute(
                text(
                    "SELECT d.id, cs.state, cs.error, h.privilege_state, "
                    "h.risk_accepted_digest IS NOT DISTINCT FROM h.privileges_digest AS accepted "
                    "FROM devices d "
                    "LEFT JOIN infra_collection_state cs ON cs.device_id = d.id "
                    "AND cs.source = 'winrm' "
                    "LEFT JOIN infra_winrm_hosts h ON h.device_id = d.id "
                    "WHERE d.id = ANY(:ids)"
                ),
                {"ids": nodes},
            )
            for r in rows:
                if r.state == "blocked":
                    out[r.id] = r.error or "blocked: the account has excess rights"
                elif protect and r.privilege_state == "excess" and not r.accepted:
                    out[r.id] = "blocked: the account has excess rights"
        return out, retry

    async def _node_job(
        self, node: int, units: list[Unit], handle: Any, deadline_s: float | None = None
    ) -> CollectResult:
        """One job on a member node's own device, session and credential; `each_node` queries
        read the node's own stored cursors (`<query id>@<node>`)."""
        from netmon.infra.collector.cluster import node_cursor_id

        job = self.build_job((node, "winrm"), units, handle)
        if deadline_s is not None:
            job = dataclasses.replace(job, deadline_s=max(1.0, min(job.deadline_s, deadline_s)))
        each = {u.query.query_id for u in units if u.each_node}
        job = await self._with_cursors(
            job,
            cursor_id=lambda q: node_cursor_id(q.query_id, node) if q.query_id in each else None,
        )
        job = CollectJob.from_dict(dataclasses.asdict(job))
        try:
            result = await self.pool.run_job(job, self.exec_ctx(), self.open_credential)
        except Exception as exc:  # noqa: BLE001 - one node never fails the pass
            log.exception("Cluster collection through node %s failed", node)
            result = internal_failure((node, "winrm"), exc)
        self.jobs_run += 1
        self.queries_run += len(job.queries)
        return CollectResult.from_dict(dataclasses.asdict(result))

    async def _collect_cluster(
        self, gk: tuple[int, str], units: list[Unit], cluster: ClusterPlan
    ) -> CollectResult:
        """[infra-S4] S4-05 one pass of a cluster binding (architecture § IT.9.1; the merge
        rules are `collector.cluster`): the ordinary queries in the first usable node's job
        (moving on at once on a connect / TLS / auth / timeout failure), the `each_node`
        queries in every usable node's job. No job is ever built on the cluster device."""
        from netmon.infra.collector import cluster as cl
        from netmon.services.serialize import iso

        started = utc_iso()
        ordinary = [u for u in units if not u.each_node]
        each = [u for u in units if u.each_node]
        blocked, retry_s = await self._nodes_state(cluster.nodes)
        now = self.clock()
        reasons: list[tuple[int, str]] = []
        usable: list[int] = []
        handles: dict[int, Any] = {}
        uncredentialed: set[int] = set()  # nodes with no usable credential in this pass
        for node in cluster.nodes:
            ngk = (node, "winrm")
            # resolved afresh at job time (owner finding, RC day): never an earlier answer
            self._creds.pop(ngk, None)
            handle = await self.resolve_credential(ngk)
            handles[node] = handle
            if handle is None:
                uncredentialed.add(node)
            why = cl.node_problem(
                node,
                retry_until=self._node_retry.get((cluster.binding_id, node)),
                now=now,
                blocked=blocked.get(node),
                has_credential=handle is not None,
            )
            if why is None:
                paused = await self._blocked(ngk, handle)
                if paused is not None:
                    why = cl.reason_of(paused)
            if why is None:
                usable.append(node)
            else:
                reasons.append((node, why))
        node_results: dict[int, CollectResult] = {}
        failed_now: dict[int, CollectResult] = {}
        serving: CollectResult | None = None
        serving_node: int | None = None
        # the pass keeps the one job's deadline: a move to the next node spends what is left
        budget_end = self.clock() + min(
            JOB_DEADLINE_MAX_S, sum(u.query.timeout_s for u in units) + 5.0
        )

        def failed(node: int, res: CollectResult) -> None:
            failed_now[node] = res
            if cl.lacks_credential(res):
                # configuration, not a node failure: asked again at the next pass (no retry
                # time), so a credential saved meanwhile is used at once
                uncredentialed.add(node)
            else:
                self._node_retry[(cluster.binding_id, node)] = self.clock() + retry_s
            reasons.append((node, cl.reason_of(res)))

        if ordinary:
            for node in usable:
                remaining = budget_end - self.clock()
                if remaining <= 0:
                    reasons.append((node, "not tried: the collection's deadline was reached"))
                    continue
                res = await self._node_job(node, ordinary + each, handles[node], remaining)
                if cl.moves_on(res):
                    failed(node, res)
                    continue
                node_results[node] = res
                serving, serving_node = res, node
                self._node_retry.pop((cluster.binding_id, node), None)
                break
        if each:
            rest = [n for n in usable if n not in node_results and n not in failed_now]
            outs = await asyncio.gather(*(self._node_job(n, each, handles[n]) for n in rest))
            for node, res in zip(rest, outs, strict=True):
                if cl.moves_on(res):
                    failed(node, res)
                else:
                    node_results[node] = res
                    self._node_retry.pop((cluster.binding_id, node), None)
        finished = utc_iso()
        if serving is None and not ordinary and node_results:
            # only `each_node` queries were due: the pass is ok when a node answered
            serving = CollectResult(CollectJob.new_id(), "winrm", gk[0], started, finished, "ok")
        result = cl.merge(
            cluster,
            serving,
            serving_node,
            node_results,
            [u.query.query_id for u in each],
            started=started,
            finished=finished,
            reasons=reasons,
            no_credentials=bool(reasons) and {n for n, _ in reasons} <= uncredentialed,
        )
        self._job_creds[gk] = handles.get(serving_node) if serving_node is not None else None
        for r in cl.strip_cursor_ids(result.results):
            self._last.setdefault(cluster.binding_id, {})[r.query_id] = {
                "status": r.status,
                "message": r.message,
            }
        failures = {
            str(node): {
                "at": iso(datetime.now(UTC)),
                "step": res.error.step if res.error else "connect",
                "class": res.error.cls if res.error else "error",
            }
            for node, res in failed_now.items()
        }
        await self._store_cluster_pass(cluster, serving_node, failures)
        return result

    async def _store_cluster_pass(
        self, cluster: ClusterPlan, serving_node: int | None, failures: dict[str, Any]
    ) -> None:
        """`infra_cluster_sources`: the node that served (kept when none did), the failures
        of this pass merged into the stored ones (a node that answered is cleared)."""
        import json

        from sqlalchemy import text

        answered = [
            str(n) for n in cluster.nodes if (cluster.binding_id, n) not in self._node_retry
        ]
        async with self.rt.sessionmaker() as session:
            await session.execute(
                text(
                    "INSERT INTO infra_cluster_sources AS s (binding_id, collection_device_id, "
                    "node_failures, last_update_at) VALUES (:b, :d, CAST(:f AS jsonb), now()) "
                    "ON CONFLICT (binding_id) DO UPDATE SET "
                    "collection_device_id = COALESCE(EXCLUDED.collection_device_id, "
                    "s.collection_device_id), "
                    "node_failures = (s.node_failures - CAST(:ok AS text[])) || "
                    "EXCLUDED.node_failures, last_update_at = now()"
                ),
                {
                    "b": cluster.binding_id,
                    "d": serving_node,
                    "f": json.dumps(failures),
                    "ok": answered,
                },
            )
            await session.commit()

    def cluster_probe_node(self, binding_id: int) -> int | None:
        """[infra-S4] the node a cluster binding's version probe runs through: the first node
        of the order not inside its retry time (None: no node)."""
        for cluster in self.plan.clusters.values():
            if cluster.binding_id != binding_id:
                continue
            now = self.clock()
            for node in cluster.nodes:
                until = self._node_retry.get((binding_id, node))
                if until is None or now >= until:
                    return node
            return cluster.nodes[0] if cluster.nodes else None
        return None

    async def _with_cursors(
        self, job: CollectJob, cursor_id: Callable[[Any], str | None] | None = None
    ) -> CollectJob:
        """[infra-S2] S2-06: the stored cursor (`infra_query_cursors`) of each query that keeps
        one (a `cursor` field, e.g. `rest_get` EMS) into `ResolvedQuery.cursor`; one SELECT, and
        none for a job without such a query. No stored cursor → None (the kind reads from its
        look-back)."""
        keyed = [q for q in job.queries if q.binding_id and q.fields.get("cursor")]
        if not keyed:
            return job
        from sqlalchemy import text as sql_text

        async with self.rt.sessionmaker() as session:
            rows = await session.execute(
                sql_text(
                    "SELECT binding_id, query_id, cursor FROM infra_query_cursors "
                    "WHERE binding_id = ANY(:b)"
                ),
                {"b": sorted({q.binding_id for q in keyed})},
            )
            stored = {(int(r.binding_id), str(r.query_id)): r.cursor for r in rows}

        def stored_id(q: Any) -> str:  # [infra-S4] an each_node query's per-node cursor
            own = cursor_id(q) if cursor_id is not None else None
            return own or q.query_id

        queries = [
            dataclasses.replace(q, cursor=stored.get((q.binding_id, stored_id(q))))
            if q in keyed
            else q
            for q in job.queries
        ]
        return dataclasses.replace(job, queries=queries)

    async def _enqueue(self, gk: tuple[int, str], units: list[Unit], result: CollectResult) -> None:
        targets = [t for u in units for t in u.targets]
        sid = self.plan.status_sensors.get(gk)
        if sid is not None:
            targets.append(Target(sid, "status", None))
        # [infra-S1] the hosts collected in this job through their vCenter (via-bindings): each
        # host's own collection-status sensor reports this job, restricted to its binding
        seen: set[int] = set()
        for u in units:
            host = self.plan.via_devices.get(u.binding_id)
            if host is None or host == gk[0] or u.binding_id in seen:
                continue
            seen.add(u.binding_id)
            hsid = self.plan.status_sensors.get((host, gk[1]))
            if hsid is not None and hsid != sid:
                targets.append(Target(hsid, "status", None, u.binding_id))
        version_text = next((u.version_text for u in units if u.version_text), None)
        # the credential of the (device, source)'s latest job (a reload may have cleared
        # `_creds` while it ran); a result served from the cache alone ran no job and keeps
        # the credential its rows were collected with
        handle = self._job_creds[gk] if gk in self._job_creds else self._creds.get(gk)
        ref = handle.ref if handle is not None else None
        cluster = self.plan.clusters.get(gk[0]) if gk[1] == "winrm" else None
        await self.writer.put(
            WriteItem(
                result,
                targets,
                ref,
                version_text,
                cluster_binding=cluster.binding_id if cluster is not None else None,
            )
        )

    # ---------------------------------------------------------------- reads
    def query_status(self, binding_id: int) -> dict[str, dict[str, Any]]:
        return dict(self._last.get(binding_id) or {})

    def forget_binding(self, binding_id: int) -> None:
        self._last.pop(binding_id, None)
        self.cache.drop_binding(binding_id)

    def metrics(self) -> dict[str, Any]:
        lags = sorted(self.lag_s)

        def pct(p: float) -> float:
            if not lags:
                return 0.0
            return round(lags[min(len(lags) - 1, int(p * (len(lags) - 1) + 0.5))], 3)

        s = self.writer.stats
        return {
            "units": len(self.plan.units),
            "jobs_run": self.jobs_run,
            "queries_run": self.queries_run,
            "lag_p50_s": pct(0.5),
            "lag_p95_s": pct(0.95),
            "lag_max_s": round(lags[-1], 3) if lags else 0.0,
            "result_queue": self.writer.depth,
            "result_queue_max": s.queue_max,
            "result_queue_depth_max": s.depth_max,
            "results_written": s.results_written,
            "rows_written": s.rows_written,
            "write_failures": s.write_failures,
            "producer_waits": s.producer_waits,
            "producer_wait_s": round(s.producer_wait_s, 3),
            "cache_hits": self.cache.hits,
        }
