"""Process-wide runtime: DB engine, poller, alert engine, WS hub, maintenance tasks."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import time
from datetime import datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from netmon import __version__
from netmon.alerts.engine import AlertEngine
from netmon.clock import Clock
from netmon.config import Settings
from netmon.db import timescale
from netmon.db.engine import make_engine, make_sessionmaker, wait_for_db
from netmon.db.migrate import check_lineage, run_migrations
from netmon.poller.scheduler import Scheduler
from netmon.realtime.hub import Hub
from netmon.secrets import load_or_create_secret
from netmon.services import events as events_svc
from netmon.services import retention
from netmon.services import settings as settings_svc
from netmon.services.serialize import now_utc
from netmon.services.status import load_inventory

log = logging.getLogger("netmon.runtime")

ADVISORY_LOCK_ID = 727001
OPERATIONS_STOP_TIMEOUT_S = 30.0  # [ops]
# [next] how often the deferred startup stale pass looks at the sensors the poller has not
# checked since the start (Runtime._stale_watch)
STALE_WATCH_EVERY_S = 30.0


def raise_nofile_limit(target: int = 65536) -> tuple[int, int] | None:
    """POSIX: raise the soft RLIMIT_NOFILE to the hard limit capped at `target`, best effort
    (discovery opens many sockets). Returns (old_soft, new_soft), or None when not applicable."""
    try:
        import resource
    except ImportError:  # Windows
        return None
    try:
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        want = target if hard == resource.RLIM_INFINITY else min(hard, target)
        if soft != resource.RLIM_INFINITY and soft < want:
            resource.setrlimit(resource.RLIMIT_NOFILE, (want, hard))
            log.info("Raised the open-file limit from %d to %d", soft, want)
            return soft, want
        return soft, soft
    except (ValueError, OSError) as exc:
        log.debug("Cannot raise the open-file limit: %s", exc)
        return None


class LockHeldError(RuntimeError):
    pass


class Runtime:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        from netmon.alerts import telegram

        telegram.configure(settings.netmon_telegram_api_base)
        self.version = __version__
        self.secret_key: str = ""
        self.engine: AsyncEngine | None = None
        self.sessionmaker: async_sessionmaker[AsyncSession] = None  # type: ignore[assignment]
        self.timescale_enabled = False
        self.retention_policy_ok = False
        self.hub = Hub()
        self.scheduler: Scheduler | None = None
        self.alerts: AlertEngine | None = None
        self.discovery: Any = None  # netmon.discovery.runner.ScanRunner
        self.discovery_scheduler: Any = None
        # [2b-1]
        self.clock = Clock()
        self.maintenance: Any = None  # netmon.services.maintenance.MaintenanceTracker
        self.topology: Any = None  # netmon.topology.refresh.TopologyRunner
        self.topology_scheduler: Any = None
        self.ports: Any = None  # [2b-2] netmon.ports.scheduler.PortInventory
        self.operations: Any = None  # [ops] netmon.operations.service.OperationsService
        # [2b-3] feature toggles, ingestion (traps/syslog), event sensors, flapping
        from netmon.services.features import FeatureManager

        self.features = FeatureManager(self)
        # [1.11 F] the flow-log source events read as codes only while their feature is ON
        from netmon.services import status_codes

        status_codes.set_features(self.features.enabled)
        self.ingest: Any = None  # netmon.ingest.pipeline.Ingest
        self.flows: Any = None  # [3] netmon.flows.service.FlowCollector
        self.flows_rollup: str | None = None  # [3] "cagg" | "table" | None
        # [1.10.0 search] the flow-log record store: "hypertable" | "partitioned" | "table" | None
        self.flow_records_mode: str | None = None
        self.flow_records: Any = None  # netmon.aws.flowlogs.rawstore.StoreState
        self.flows_policies_ok = False
        self.configbackup: Any = None  # [3] netmon.configbackup.runner.ConfigBackupRunner
        self.newdev: Any = None  # [3] netmon.newdev.service.NewDeviceDetector
        # [3] SSO / reports / chat ack / kiosk (netmon.auth.sso_component.register_components)
        self.kerberos: Any = None
        self.oidc: Any = None
        self.sso: Any = None
        self.reports: Any = None
        self.telegram_pollers: Any = None
        self.kiosk: Any = None
        self.assistant: Any = None  # [3b] netmon.assistant.service.AssistantService
        # [4] shared AWS credential chains + configure-first test ids (netmon.aws.credcache)
        from netmon.aws.credcache import AwsRuntime

        self.aws: Any = AwsRuntime(self)
        self.flowlogs: Any = None  # [1.10.0] part 2 (netmon.aws.flowlogs.service)
        self.cloud: Any = None  # [1.10] AWS inventory (netmon.cloud.inventory)
        self.template_sync: Any = None  # [idea-S5] netmon.services.template_sync
        self.row_follow: Any = None  # [1.11 NET-259] netmon.services.row_follow
        self.ai_features: Any = None  # [3b] netmon.assistant.features.component.AiFeatures
        self.infra_collector: Any = None  # [infra-F0] netmon.infra.collector.runtime
        self.infra_load: Any = None  # [infra-F0] F0-09 netmon.infra.load.LoadMonitor
        # [1.10.0] owner item 8: new-version check (netmon.services.update_check); its task
        # exists only while `update_check_enabled` is ON
        self.update_check: Any = None
        self.event_sensors: Any = None  # netmon.ingest.event_sensors.EventSensors
        self.flapping: Any = None  # netmon.ingest.flapping.FlapManager
        self.event_noise: Any = None  # [if-noise] netmon.services.event_noise.EventNoise
        self.trgm_enabled = False
        self.ingest_retention_policy_ok = False
        self.dependencies_enabled = True
        from netmon.services.dependencies import Cascade

        self.cascade = Cascade(self)
        self.semaphore = asyncio.Semaphore(max(1, settings.netmon_max_concurrent_checks))
        self.started_monotonic = time.monotonic()
        # a dedicated asyncpg connection outside the SQLAlchemy pool holds the session-level
        # advisory lock; the watchdog checks that same connection
        self._lock_conn: Any = None
        # [1.5.1] set by start(migrate=True): check_lock applies a newer TimescaleDB after
        # it re-acquired the lock on a restarted database
        self._update_extension_on_reconnect = False
        self._extension_check_pending = False
        self._has_users = False
        self._tasks: list[asyncio.Task[Any]] = []
        self._rollup_event = asyncio.Event()
        self._rollup_snapshot: dict[tuple[str, int], tuple[str, tuple[int, ...]]] | None = None
        self._bg: set[asyncio.Task[Any]] = set()
        # [1.4.1] cached security settings and the session ids revoked by a logout
        from netmon.services.security import DEFAULT_POLICY

        self.security = DEFAULT_POLICY
        self.setup_token: str | None = None  # [1.8.1] netmon.services.setup_token
        self.revoked_sessions: set[str] = set()
        # [premium] at most one `user_sessions` write per session and minute
        from netmon.services.sessions import TouchThrottle

        self.session_touch = TouchThrottle()
        self.started = False
        self.on_lock_lost: Any = self._on_lock_lost

    # ------------------------------------------------------------------ lifecycle
    async def start(
        self,
        *,
        run_poller: bool = True,
        take_lock: bool = True,
        migrate: bool = True,
        maintenance: bool = True,
    ) -> None:
        s = self.settings
        raise_nofile_limit()
        s.data_dir.mkdir(parents=True, exist_ok=True)
        self.secret_key = load_or_create_secret(s.data_dir)
        from netmon.configbackup import credentials as ssh_credentials

        ssh_credentials.configure(self.secret_key)  # [3]
        from netmon.services import secretbox

        self._secretbox_saved = secretbox.state()
        secretbox.configure(self.secret_key)  # [1.4.2] secrets at rest
        self.engine = make_engine(s.async_database_url)
        self.sessionmaker = make_sessionmaker(self.engine)
        # [severity] code that only has a session (EventWriter) reads the feature through it
        self.sessionmaker.configure(info={"rt": self})
        await wait_for_db(self.engine)
        if take_lock:
            await self._acquire_lock()
            self._tasks.append(asyncio.create_task(self._lock_watch_loop(), name="netmon-lock"))
        if migrate:
            # [infra, 1.8.1 merge] a database stamped by another numbering of the migrations is
            # refused before anything touches it (read-only check; the extension update below
            # and run_migrations would otherwise write to it first)
            await check_lineage(self.engine)
            # [1.5.0] a newer TimescaleDB in the DB image is applied to this database first
            # (needs a fresh session; we hold the single-instance lock here)
            await self._update_timescale_extension()
            # [1.5.1] ... and again whenever the lock watchdog finds the database restarted
            # (check_lock): a db image change recreates only the db container
            self._update_extension_on_reconnect = True
            await run_migrations(
                self.engine,
                secret_key=self.secret_key,
                data_dir=self.settings.data_dir,
                batch_size=self.settings.netmon_migration_batch_size,
            )
        await self._secrets_at_rest()
        from netmon.services import security as security_svc

        await security_svc.load(self)  # [1.4.1] egress filter, session lifetime, login cap
        await security_svc.load_revoked(self)
        async with self.sessionmaker() as session:  # [ws-burst] WebSocket outbox settings
            self.hub.configure(
                {k: await settings_svc.get(session, k) for k in settings_svc.REALTIME_KEYS}
            )
            # [1.10.0] ש7 poll robustness settings (cached: no settings read per check)
            from netmon.poller import guard as poll_guard

            poll_guard.configure(
                {k: await settings_svc.get(session, k) for k in settings_svc.POLL_KEYS}
            )
            # [1.10.0] former constants kept in the process (cert days, AWS timeouts)
            settings_svc.apply_limits_110(
                {k: await settings_svc.get(session, k) for k in settings_svc.LIMIT_110_KEYS}
            )
        await self._start_operations()  # [ops] before any subsystem can start work
        from netmon.services import sessions as sessions_svc

        await sessions_svc.prune_all(self)  # [premium] signed-in browsers registry
        async with self.sessionmaker() as session:
            retention_days = await settings_svc.get(session, "retention_days")
        ts = await timescale.bootstrap_status(
            self.engine, int(retention_days), disabled=s.netmon_disable_timescale
        )
        self.timescale_enabled = ts.enabled
        settings_svc.set_db_mode(ts.enabled)  # [infra-F0] IT-X6 adaptive setting defaults
        self.retention_policy_ok = ts.retention_policy
        # [2b-3] pg_trgm for the trap/syslog text search (failure -> sequential scans)
        from netmon.db.extensions import ensure_trgm

        self.trgm_enabled = await ensure_trgm(self.engine)
        async with self.sessionmaker() as session:
            trap_days = await settings_svc.get(session, "trap_retention_days")
            syslog_days = await settings_svc.get(session, "syslog_retention_days")
        self.ingest_retention_policy_ok = await timescale.bootstrap_ingest(
            self.engine, self.timescale_enabled, int(trap_days), int(syslog_days)
        )
        # [1.2.1] stored trap names follow the built-in OID name table (once per table version)
        self.spawn(self._backfill_trap_names())
        # [1.3] interface sensors on unimportant ports -> impact warning (once)
        self.spawn(self._backfill_impact())
        from netmon.topology.refresh import TopologyRunner

        self.topology = TopologyRunner(self)
        n = await self.topology.mark_interrupted()
        if n:
            log.warning("Marked %d interrupted topology refresh(es) as failed", n)
        if not run_poller:
            # nothing will check the sensors: an `up` older than 3 intervals is not current
            await self._mark_stale_sensors()
        # [next] with the poller running, the stale pass is deferred (_stale_watch, started
        # with the poller below): the first round of checks replaces every status within
        # moments, so marking `up` sensors `unknown` here only wrote an up -> unknown -> up
        # pair of status_change events per sensor on every restart after a downtime.
        # [2b-2] template library (built-in + ${NETMON_DATA_DIR}/templates), before discovery
        from netmon.templates import registry as template_registry

        try:
            await template_registry.reload(self, broadcast=False)
        except Exception:  # noqa: BLE001 - the server always starts
            log.exception("Loading the template library failed")
        # [dash-D1] the Overview dashboard follows the code constant (logs, never fails)
        await __import__("netmon.dashboards.store", fromlist=["x"]).sync_overview_at_start(self)
        # [2b-2] the OUI vendor table (~40k rows) is parsed once, off the event loop
        from netmon.ports import oui

        await asyncio.to_thread(oui.table)
        from netmon.ports.scheduler import PortInventory

        self.ports = PortInventory(self)
        self.alerts = AlertEngine(self)
        from netmon.discovery.runner import ScanRunner
        from netmon.discovery.scheduler import DiscoveryScheduler

        self.discovery = ScanRunner(self)
        n = await self.discovery.mark_interrupted()
        if n:
            log.warning("Marked %d interrupted discovery scan(s) as failed", n)
        if maintenance:
            self.discovery_scheduler = DiscoveryScheduler(self)
            self.discovery_scheduler.start()
        # [2b-1] the maintenance tracker evaluates once BEFORE the alert loop starts, so
        # overdue rows of devices in maintenance are not sent after a restart
        from netmon.services.maintenance import MaintenanceTracker

        self.maintenance = MaintenanceTracker(self)
        await self.maintenance.start()
        self.alerts.start()
        # [if-noise] sensor event debounce / flapping (before the poller writes events)
        from netmon.services.event_noise import EventNoise

        self.event_noise = EventNoise(self)
        try:
            await self.event_noise.start()
        except Exception:  # noqa: BLE001 - the server always starts
            log.exception("Starting the sensor event noise protection failed")
        # [2b-3] features: forwarders -> pipeline -> rules + expiry -> flapping -> receivers
        from netmon.ingest.pipeline import Ingest

        self.ingest = Ingest(self)
        # [3] flow collector: hourly objects bootstrapped whether or not `flows` is ON
        from netmon.flows.service import FlowCollector

        self.flows = FlowCollector(self)
        await self.flows.bootstrap()
        self.features.register(self.flows)
        # [1.10.0 search] the flow-log record store (right after the flows storage bootstrap,
        # whatever the features): converts the migration's empty table, applies the policies
        from netmon.aws.flowlogs import rawstore

        await rawstore.run_bootstrap(self)
        # [1.10.0] part 2: VPC Flow Logs collector (runs while `cloud_traffic` is ON)
        from netmon.aws.flowlogs.service import FlowLogCollector

        self.flowlogs = FlowLogCollector(self)
        self.features.register(self.flowlogs)
        # [1.10] AWS inventory collector (runs while `cloud_inventory` is ON)
        from netmon.cloud.inventory import InventoryCollector

        self.cloud = InventoryCollector(self)
        self.features.register(self.cloud)
        # [idea-S5] device templates kept in sync (no feature: a pair syncs once a user enables it)
        from netmon.services.template_sync import TemplateSyncRunner

        self.template_sync = TemplateSyncRunner(self)
        self.features.register(self.template_sync)
        # [1.11 NET-259] template table sensors find their row by name when polled
        from netmon.services.row_follow import RowFollower

        self.row_follow = RowFollower(self)
        self.features.register(self.row_follow)
        # [3] config backup runner, new-device detector
        from netmon.configbackup.runner import ConfigBackupRunner
        from netmon.newdev.service import NewDeviceDetector

        self.configbackup = ConfigBackupRunner(self)
        self.features.register(self.configbackup)
        self.newdev = NewDeviceDetector(self)
        self.features.register(self.newdev)
        # [3] SSO, report scheduler, Telegram update poller, kiosk hub
        from netmon.auth.sso_component import register_components

        register_components(self)
        # [3b] assistant connection layer (rt.assistant; netmon.assistant.service)
        from netmon.assistant.service import AssistantService

        self.assistant = AssistantService(self)
        self.features.register(self.assistant)
        from netmon.assistant import agent as assistant_agent

        assistant_agent.attach(self.assistant)  # [3b] runs, cancel on OFF, tool status
        # [3b] AI features: correlation, alert notes, digest, template walks, /ask (§ 14.8)
        from netmon.assistant.features.component import AiFeatures

        self.ai_features = AiFeatures(self)
        self.features.register(self.ai_features)
        # [infra-F0] F0-09 lag / load measurement (in memory; runs whatever the toggles)
        from netmon.infra.load import LoadMonitor

        self.infra_load = LoadMonitor(self)
        self.features.register(self.infra_load)
        if run_poller:  # [infra-F0] binding sensors' collector (runs while an infra area is ON)
            from netmon.infra.collector.runtime import InfraCollector

            self.infra_collector = InfraCollector(self)
            self.features.register(self.infra_collector)
        try:
            await assistant_agent.mark_interrupted(self)
        except Exception:  # noqa: BLE001
            log.exception("Marking interrupted assistant answers failed")
        from netmon.services import severity as severity_svc

        self.features.add_listener(  # [severity] resolve / clear the active problems
            lambda name, on: severity_svc.feature_changed(self, name, on)
        )
        try:
            await self.features.start()
        except Exception:  # noqa: BLE001 - the server always starts
            log.exception("Starting the 2b-3 features failed")
        if maintenance:
            from netmon.topology.scheduler import TopologyScheduler

            self.topology_scheduler = TopologyScheduler(self)
            await self.topology_scheduler.start()
            await self.ports.start()  # [2b-2] port inventory scheduler
        self._tasks.append(asyncio.create_task(self._rollup_loop(), name="netmon-rollup"))
        if maintenance:
            self._tasks.append(asyncio.create_task(retention.loop(self), name="netmon-retention"))
        if run_poller:
            self.scheduler = Scheduler(self)
            poller_since = now_utc()
            await self.scheduler.start()
            self._tasks.append(
                asyncio.create_task(self._stale_watch(poller_since), name="netmon-stale")
            )
        from netmon.services.update_check import UpdateChecker

        self.update_check = UpdateChecker(self)  # [1.10.0] owner item 8: nothing runs while OFF
        try:
            await self.update_check.start()
        except Exception:  # noqa: BLE001 - the server always starts
            log.exception("Starting the update check failed")
        await events_svc.write_system_event(self, "NetworkMonitor started")
        # [1.4.1] existing targets the egress filter now refuses: one WARNING (off the start path)
        self.spawn(self._report_blocked_targets())
        if s.netmon_test_mode:
            log.warning(
                "NETMON_TEST_MODE is on: PUT /api/test/clock can shift the maintenance/alerting "
                "clock. Never use this in production."
            )
            await events_svc.write_system_event(
                self, "Test mode is on (NETMON_TEST_MODE): the test clock API is enabled"
            )
        if not self.timescale_enabled:
            await events_svc.write_system_event(
                self, "TimescaleDB not available — using plain PostgreSQL"
            )
        self.started = True
        log.info("NetworkMonitor %s started (timescale=%s)", self.version, self.timescale_enabled)
        await self._announce_setup_token()

    async def _start_operations(self) -> None:
        """[ops] `rt.operations` (architecture § 18.3): settings, the startup sweep (unfinished
        operations → interrupted, export `.part` / orphan files deleted), the flush loop; and
        the startup sweeps of the two subsystem records that had none (report runs, digests
        left `running` by a restart)."""
        from netmon.operations.service import OperationsService

        self.operations = OperationsService(self)
        async with self.sessionmaker() as session:
            self.operations.configure(await settings_svc.get_all(session))
        await self.operations.start_sweep()
        try:
            async with self.sessionmaker() as session:
                runs = (
                    await session.execute(
                        text(
                            "UPDATE report_runs SET status = 'failed', finished_at = now(), "
                            "data = data || jsonb_build_object('error', "
                            "'Interrupted by restart') WHERE status = 'running'"
                        )
                    )
                ).rowcount or 0
                digests = (
                    await session.execute(
                        text(
                            "UPDATE assistant_artifacts SET status = 'failed' "
                            "WHERE kind = 'digest' AND status = 'running'"
                        )
                    )
                ).rowcount or 0
                await session.commit()
            if runs or digests:
                log.warning(
                    "Marked %d interrupted report run(s) and %d digest(s) as failed", runs, digests
                )
        except Exception:  # noqa: BLE001 - the server always starts
            log.exception("Marking interrupted report runs / digests failed")

    async def _announce_setup_token(self) -> None:
        """[1.8.1] While no user exists the setup needs the one-time setup token: create it
        and print it in the log (netmon.services.setup_token); after the setup: delete it."""
        from netmon.services import setup_token

        try:
            if await self.has_users():
                setup_token.finished(self)
            else:
                setup_token.current(self, announce=True)
        except Exception:  # noqa: BLE001 - never stops the start
            log.exception("Preparing the setup token failed")

    async def _report_blocked_targets(self) -> None:
        """[1.4.1] HTTP sensors / webhook / Teams channels that point at a target the SSRF egress
        filter refuses: a startup WARNING and a `system` event naming them."""
        from netmon.services import security as security_svc

        try:
            blocked = await security_svc.warn_blocked_targets(self)
            if blocked:
                await events_svc.write_system_event(
                    self,
                    f"{len(blocked)} monitoring / notification target(s) are blocked by the "
                    "egress filter (loopback / link-local / cloud metadata): "
                    + "; ".join(blocked)[:900],
                )
        except Exception:  # noqa: BLE001 - a report only
            log.exception("Checking the existing targets against the egress filter failed")

    async def stop(self) -> None:
        if self.operations is not None:  # [ops] a finish("cancelled" | "failed") without a
            self.operations.stopping = True  # cancel request is now interrupted / shutdown
        saved = getattr(self, "_secretbox_saved", None)
        if saved is not None:  # [1.4.2] a second runtime in one process (tests)
            from netmon.services import secretbox

            secretbox.restore(saved)
        # [2b-3] receivers first (sockets closed), pipeline flush <= 5 s, forwarders <= 2 s
        with contextlib.suppress(Exception):
            await self.features.stop()
        if self.ports is not None:
            with contextlib.suppress(Exception):
                await self.ports.stop()
        if self.topology_scheduler is not None:
            await self.topology_scheduler.stop()
            self.topology_scheduler = None
        if self.topology is not None:
            with contextlib.suppress(Exception):
                await self.topology.shutdown()
        if self.maintenance is not None:
            await self.maintenance.stop()
        if self.discovery_scheduler is not None:
            await self.discovery_scheduler.stop()
            self.discovery_scheduler = None
        if self.discovery is not None:
            with contextlib.suppress(Exception):
                await self.discovery.shutdown()
        if self.scheduler:
            await self.scheduler.stop()
        if self.alerts:
            await self.alerts.stop()
        if self.event_noise is not None:
            await self.event_noise.stop()
        if self.operations is not None:  # [ops] before the sockets close: last frames
            try:  # bounded: well under systemd's 90 s stop timeout even with the DB down
                await asyncio.wait_for(self.operations.stop(), OPERATIONS_STOP_TIMEOUT_S)
            except Exception as exc:  # noqa: BLE001 - the next start's sweep marks the rest
                log.warning("Stopping the operations service failed: %s", type(exc).__name__)
        if self.update_check is not None:  # [1.10.0] owner item 8
            with contextlib.suppress(Exception):
                await self.update_check.stop()
        with contextlib.suppress(Exception):
            await self.aws.aclose()  # [4] credential chains and their HTTP clients
        for t in self._tasks:
            t.cancel()
        for t in self._tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await t
        self._tasks.clear()
        for t in list(self._bg):
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await asyncio.wait_for(t, 5)
        await self.hub.close_all(1001)
        if self._lock_conn is not None:
            with contextlib.suppress(Exception):
                await self._lock_conn.execute("SELECT pg_advisory_unlock($1)", ADVISORY_LOCK_ID)
            with contextlib.suppress(Exception):
                await self._lock_conn.close()
            self._lock_conn = None
        if self.engine is not None:
            await self.engine.dispose()
        self.started = False

    async def _secrets_at_rest(self) -> None:
        """[1.4.2] Bring the stored secrets to the configured form: encrypted only ([1.8.1]
        default), or an encrypted copy next to the plaintext after `netmon secrets
        restore-plaintext` (1.4.1 reads only the plaintext). Re-synchronises copies that
        1.4.1 changed after a rollback. Idempotent and cheap (configuration rows only)."""
        from sqlalchemy import text

        from netmon.db.migrate import db_revision, revision_reaches
        from netmon.services import secretbox

        assert self.engine is not None
        if not revision_reaches(await db_revision(self.engine), "0012"):
            return  # not migrated (migrate=False) or migrated by a newer release
        async with self.engine.begin() as conn:
            removed = (
                await conn.execute(
                    text("SELECT value FROM settings WHERE key = :k"), {"k": secretbox.STATE_KEY}
                )
            ).scalar()
            # [1.8.1] encrypted only unless `netmon secrets restore-plaintext` asked for the
            # copies (row false); migration 0028 removed them and set the row true
            keep = removed is False
            secretbox.set_plaintext_copy(keep)
            key = self.secret_key
            counts = await conn.run_sync(lambda c: secretbox.transform_all(c, key, keep))
        if any(counts.values()):
            log.info("Stored secrets synchronised (plaintext copy: %s): %s", keep, counts)

    async def _lock_connect(self) -> Any:
        import asyncpg

        url = self.settings.async_database_url.replace("postgresql+asyncpg://", "postgresql://", 1)
        return await asyncio.wait_for(
            asyncpg.connect(url, server_settings={"application_name": "netmon-lock"}), 30
        )

    async def _acquire_lock(self) -> None:
        conn = await self._lock_connect()
        try:
            got = await conn.fetchval("SELECT pg_try_advisory_lock($1)", ADVISORY_LOCK_ID)
        except BaseException:
            with contextlib.suppress(Exception):
                await conn.close()
            raise
        if not got:
            await conn.close()
            raise LockHeldError(
                "Another NetworkMonitor instance is already running against this database"
            )
        self._lock_conn = conn

    def _on_lock_lost(self) -> None:
        """Another instance took over the database: stop hard (exit code 3)."""
        logging.shutdown()
        os._exit(3)

    async def check_lock(self) -> bool:
        """Verify we still hold the advisory lock (it is lost when PostgreSQL restarts);
        re-acquire it, or exit when another instance has taken it. [1.5.1] After a
        re-acquire, apply a newer TimescaleDB the restarted server may provide."""
        held = False
        reason = "no lock connection"
        if self._lock_conn is not None:
            try:
                held = bool(
                    await asyncio.wait_for(
                        self._lock_conn.fetchval(
                            "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' "
                            "AND database = (SELECT oid FROM pg_database "
                            "WHERE datname = current_database()) "
                            "AND classid = 0 AND objid = $1 AND objsubid = 1 "
                            "AND pid = pg_backend_pid() AND granted",
                            ADVISORY_LOCK_ID,
                        ),
                        10,
                    )
                )
                reason = "the lock is no longer held by this connection"
            except Exception as exc:  # noqa: BLE001
                held = False
                reason = f"the lock connection failed: {type(exc).__name__}: {exc}"
        if not held:
            log.error("Lost the single-instance advisory lock (%s); re-acquiring", reason)
            if self._lock_conn is not None:
                with contextlib.suppress(Exception):
                    await self._lock_conn.close()
                self._lock_conn = None
            try:
                await self._acquire_lock()
            except LockHeldError:
                self._lock_taken_over()
                return False
            except Exception as exc:  # noqa: BLE001
                log.error("Cannot re-acquire the advisory lock yet: %s", exc)
                return False
            log.warning("Advisory lock re-acquired")
            # [1.5.1] The lock is lost when PostgreSQL restarts, e.g. when `docker compose
            # up -d` recreated the db container on a newer TimescaleDB image while this
            # container kept running: apply the newer extension now, as start() does,
            # instead of depending on an app restart (deploy/README.md, "TimescaleDB").
            self._extension_check_pending = self._update_extension_on_reconnect
        if self._extension_check_pending:
            try:
                await self._update_timescale_extension()
            except LockHeldError:
                self._lock_taken_over()
                return False
            except Exception as exc:  # noqa: BLE001 - the next check tries again
                log.error("TimescaleDB extension check after the reconnect failed: %s", exc)
                return False
            self._extension_check_pending = False
        return True

    def _lock_taken_over(self) -> None:
        log.critical("Another NetworkMonitor instance now holds the database lock; shutting down")
        self.on_lock_lost()

    async def _update_timescale_extension(self) -> str | None:
        """`ALTER EXTENSION timescaledb UPDATE` when the server provides a newer TimescaleDB
        than this database has installed (timescale.update_extension); a no-op otherwise.
        Call it while holding the single-instance lock."""
        updated = await timescale.update_extension(
            self.engine, disabled=self.settings.netmon_disable_timescale
        )
        if updated and self._lock_conn is not None:
            # the server restarts every session that loaded the old library, the lock
            # connection included: take the lock again on a fresh session
            old_conn, self._lock_conn = self._lock_conn, None
            with contextlib.suppress(Exception):
                await old_conn.close()
            await self._acquire_lock()
        return updated

    async def _lock_watch_loop(self, interval_s: float = 30.0) -> None:
        while True:
            await asyncio.sleep(interval_s)
            try:
                await self.check_lock()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("Lock check failed")

    async def _mark_stale_sensors(self, since: datetime | None = None) -> int:
        """Set `up` sensors that have not been checked for 3 intervals to `unknown`.

        `since` (the moment the poller started; [next]): only sensors the poller has not
        checked since then, and only once the poller has had 3 of their intervals to do it.
        A sensor checked since the start already shows its real status, so a restart writes
        no up -> unknown -> up events. Returns the number of sensors marked."""
        from sqlalchemy import select

        from netmon.models import Device, Sensor
        from netmon.poller.sensor_types import PASSIVE_TYPES
        from netmon.services.sensors import set_sensor_status

        stale = text(
            "(sensors.last_check_at IS NULL OR sensors.last_check_at < "
            "now() - make_interval(secs => sensors.interval_s * 3))"
        )
        conds = [
            Sensor.enabled.is_(True),
            Device.enabled.is_(True),
            # down/warning keep their status so alerting stays consistent
            # (no repeated DOWN, and a later recovery still sends UP)
            Sensor.status == "up",
            Sensor.type.not_in(PASSIVE_TYPES),  # [2b-3]/[3] passive
            stale,
        ]
        if since is not None:
            conds.append(
                text(
                    "(sensors.last_check_at IS NULL OR sensors.last_check_at < :since) "
                    "AND :since < now() - make_interval(secs => sensors.interval_s * 3)"
                ).bindparams(since=since)
            )
        from netmon.services.sensors import lock_roots

        async with self.sessionmaker() as session:
            ids = list(
                (
                    await session.execute(
                        select(Sensor.id).join(Device, Device.id == Sensor.device_id).where(*conds)
                    )
                ).scalars()
            )
            # [next] group -> device -> sensor (no deadlock with a device / group delete)
            await lock_roots(session, ids)
            rows = (
                await session.execute(
                    select(Sensor, Device)
                    .join(Device, Device.id == Sensor.device_id)
                    .where(Sensor.id.in_(ids), *conds)
                    .order_by(Sensor.id)
                    .with_for_update(of=Sensor)
                )
            ).all()
            evs = []
            for sensor, device in rows:
                ev = await set_sensor_status(session, sensor, device, "unknown")
                if ev:
                    evs.append(ev)
            await session.commit()
        if evs:
            events_svc.published(self, evs)
        return len(rows)

    async def _unchecked_since(self, since: datetime) -> int:
        """[next] `up` polled sensors the poller has not checked since `since`."""
        from sqlalchemy import func, select

        from netmon.models import Device, Sensor
        from netmon.poller.sensor_types import PASSIVE_TYPES

        async with self.sessionmaker() as session:
            return int(
                (
                    await session.execute(
                        select(func.count())
                        .select_from(Sensor)
                        .join(Device, Device.id == Sensor.device_id)
                        .where(
                            Sensor.enabled.is_(True),
                            Device.enabled.is_(True),
                            Sensor.status == "up",
                            Sensor.type.not_in(PASSIVE_TYPES),
                            text(
                                "(sensors.last_check_at IS NULL OR sensors.last_check_at < :since)"
                            ).bindparams(since=since),
                        )
                    )
                ).scalar_one()
            )

    async def _stale_watch(self, since: datetime, every_s: float = STALE_WATCH_EVERY_S) -> None:
        """[next] The deferred startup stale pass: every `every_s` until each `up` sensor was
        either checked by the poller since `since` or marked `unknown` because the poller did
        not reach it within 3 of its intervals."""
        while True:
            await asyncio.sleep(every_s)
            try:
                await self._mark_stale_sensors(since)
                if await self._unchecked_since(since) == 0:
                    return
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - retried on the next pass
                log.exception("Marking stale sensors failed")

    # ------------------------------------------------------------------ helpers
    async def _backfill_trap_names(self) -> None:
        from netmon.ingest import collapse

        try:
            await collapse.backfill_names(self)
        except Exception as exc:  # noqa: BLE001 - names are cosmetic, never block startup
            log.warning("Cannot update the stored trap names: %s", exc)

    async def _backfill_impact(self) -> None:
        from netmon.services import impact

        try:
            await impact.backfill(self)
        except Exception as exc:  # noqa: BLE001 - never block startup; retried next start
            log.warning("Cannot set the impact of existing interface sensors: %s", exc)

    def spawn(self, coro: Any) -> asyncio.Future[Any]:
        task = asyncio.ensure_future(coro)
        self._bg.add(task)
        task.add_done_callback(self._bg.discard)
        return task

    async def drain(self) -> None:
        """Wait for background work (tests / shutdown)."""
        while pending := [t for t in self._bg if not t.done()]:
            await asyncio.gather(*pending, return_exceptions=True)
        if self.alerts is not None:
            await self.alerts.idle()

    async def has_users(self) -> bool:
        if self._has_users:
            return True
        async with self.sessionmaker() as session:
            n = (await session.execute(text("SELECT EXISTS (SELECT 1 FROM users)"))).scalar()
        self._has_users = bool(n)
        return self._has_users

    def mark_has_users(self) -> None:
        self._has_users = True

    def uptime_s(self) -> int:
        return int(time.monotonic() - self.started_monotonic)

    # ------------------------------------------------------------------ rollup
    def request_rollup(self) -> None:
        self._rollup_event.set()

    async def _rollup_loop(self) -> None:
        with contextlib.suppress(Exception):
            await self.publish_rollup_changes()
        while True:
            await self._rollup_event.wait()
            await asyncio.sleep(0.2)
            self._rollup_event.clear()
            try:
                await self.publish_rollup_changes()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("Rollup update failed")

    async def publish_rollup_changes(self) -> None:
        async with self.sessionmaker() as session:
            inv = await load_inventory(session)
        snap = inv.snapshot()
        prev = self._rollup_snapshot
        self._rollup_snapshot = snap
        if prev is None:
            return
        for (kind, id_), value in snap.items():
            if prev.get((kind, id_)) == value:
                continue
            counts = inv.device_counts[id_] if kind == "device" else inv.group_counts[id_]
            self.hub.broadcast(
                f"{kind}.status",
                {"id": id_, "status": value[0], "status_counts": dict(counts)},
            )

    def correlation_graph_changed(self) -> None:
        """[3b] § 14.8.2: drop the correlation dependency/topology graph cache (60 s TTL stays
        as the backstop)."""
        ai = self.ai_features
        corr = getattr(ai, "correlation", None) if ai is not None else None
        if corr is not None:
            corr.invalidate()

    def topology_changed(self, reason: str, refresh_id: int | None = None) -> None:
        """Topology links or layout changed: `topology.updated` + correlation graph refresh."""
        self.hub.broadcast("topology.updated", {"reason": reason, "refresh_id": refresh_id})
        if reason != "layout":
            self.correlation_graph_changed()

    def config_changed(self, entity: str, id_: int, action: str) -> None:
        self.hub.broadcast("config.changed", {"entity": entity, "id": id_, "action": action})
        if entity == "notification_channel" and self.telegram_pollers is not None:
            self.telegram_pollers.channels_changed()  # [3] chat_ack: pollers follow channels
        self.request_rollup()
        creds = ("device", "group", "connection_profile")  # [profiles] credentials may change
        if (
            entity in ("device", "group", "sensor", "event_rule", "connection_profile")
            and self.ingest is not None
        ):
            self.ingest.mark_sources_dirty()  # [2b-3] attribution / rule cache, trap v3 users
        if entity == "device" and self.flows is not None:
            self.flows.mark_sources_dirty()  # [3] exporter attribution
        if entity in creds and self.configbackup is not None:
            self.configbackup.mark_dirty()  # [3] config_backup sensors of new eligible devices
        if entity in creds and self.newdev is not None:
            self.newdev.mark_dirty()  # [3] new_mac sensors of new in-scope switches
        if entity in ("device", "group"):
            self.cascade.invalidate()  # dependencies may have changed
            self.correlation_graph_changed()  # [3b] § 14.8.2: dependency graph
            if self.maintenance is not None:
                self.maintenance.request()  # coverage may have changed (moves, new devices)
