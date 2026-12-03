"""DiscoveryScheduler: a 30 s loop that starts due scheduled profile scans."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from sqlalchemy import text

from netmon.discovery.runner import ScanRunningError
from netmon.discovery.targets import TargetError, TooManyHostsError, validate_targets
from netmon.operations.kinds import existing as ops_hooks
from netmon.services import secretbox
from netmon.services.serialize import now_utc

if TYPE_CHECKING:
    from netmon.runtime import Runtime

log = logging.getLogger("netmon.discovery.scheduler")

LOOP_INTERVAL_S = 30.0
BUSY_RETRY = timedelta(minutes=10)


class DiscoveryScheduler:
    def __init__(self, rt: Runtime) -> None:
        self.rt = rt
        self._task: asyncio.Task[None] | None = None

    def start(self) -> None:
        self._task = asyncio.create_task(self._loop(), name="netmon-discovery-scheduler")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except BaseException:  # noqa: BLE001
                pass
            self._task = None

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(LOOP_INTERVAL_S)
            try:
                await self.run_due()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("Discovery scheduler iteration failed")

    async def run_due(self, now: datetime | None = None) -> list[int]:
        """Start scans for enabled profiles whose next_run_at is due. Returns started scan ids."""
        now = now or now_utc()
        runner = self.rt.discovery
        async with self.rt.sessionmaker() as session:
            due = (
                await session.execute(
                    text(
                        "SELECT id, name, targets, group_id, options, schedule_every_hours, "
                        "last_run_at FROM discovery_profiles WHERE schedule_enabled "
                        "AND next_run_at IS NOT NULL AND next_run_at <= :now ORDER BY next_run_at"
                    ),
                    {"now": now},
                )
            ).all()
        started: list[int] = []
        for p in due:
            next_at = now + timedelta(hours=int(p.schedule_every_hours))
            if runner is None or runner.busy:
                log.info("Discovery profile %r is due but a scan is running; retry later", p.name)
                await self._set_next(p.id, now + BUSY_RETRY)
                continue
            op = await self._schedule_op(p)
            try:
                scan_id = await runner.start(
                    targets=list(p.targets),
                    group_id=p.group_id,
                    options=secretbox.open_profile_options(p.id, p.options),
                    trigger="scheduled",
                    profile_id=p.id,
                    profile_name=p.name,
                    created_by=None,
                    baseline=p.last_run_at is None,
                    op=op,
                )
            except ScanRunningError:
                await ops_hooks.discard(op)
                log.info("Discovery profile %r is due but a scan is running; retry later", p.name)
                next_at = now + BUSY_RETRY
            except (TargetError, TooManyHostsError) as exc:
                await ops_hooks.discard(op)
                log.warning("Discovery profile %r has invalid targets: %s", p.name, exc)
            except BaseException:
                await ops_hooks.discard(op)
                raise
            else:
                started.append(scan_id)
            await self._set_next(p.id, next_at)
        return started

    async def _schedule_op(self, p: Any) -> Any:
        """[ops-sched] The operation of a scheduled run, for the user who saved the schedule
        and asked to see scheduled runs (`operations.scheduled`); else None."""
        owner = await ops_hooks.schedule_owner(self.rt, "discovery_profiles", int(p.id))
        if owner is None:
            return None
        try:
            hosts: int | None = validate_targets(list(p.targets))
        except (TargetError, TooManyHostsError):
            hosts = None
        return await ops_hooks.start_op(
            self.rt,
            user_id=owner,
            kind="discovery.scan",
            params={"profile_name": p.name, "hosts": hosts},
            target=ops_hooks.target("discovery_profile", int(p.id), p.name),
            total=hosts,
            input={"profile_id": int(p.id)},
            origin="schedule",
        )

    async def _set_next(self, profile_id: int, when: datetime) -> None:
        async with self.rt.sessionmaker() as session:
            await session.execute(
                text(
                    "UPDATE discovery_profiles SET next_run_at = "
                    "CASE WHEN schedule_enabled THEN CAST(:t AS timestamptz) ELSE NULL END "
                    "WHERE id = :id"
                ),
                {"t": when, "id": profile_id},
            )
            await session.commit()
