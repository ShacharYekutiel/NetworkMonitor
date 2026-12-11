"""Maintenance: measurement retention (fallback mode) and event retention."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from sqlalchemy import text

from netmon.db import timescale
from netmon.services import settings as settings_svc
from netmon.services.events import delete_old_events

if TYPE_CHECKING:
    from netmon.runtime import Runtime

log = logging.getLogger("netmon.retention")
BATCH = 50000


async def delete_old_measurements(rt: Runtime, days: int, batch: int = BATCH) -> int:
    total = 0
    while True:
        async with rt.sessionmaker() as session:
            res = await session.execute(
                text(
                    """
                    -- (tableoid, ctid): ctid alone is not unique across hypertable chunks
                    DELETE FROM measurements
                    WHERE time < now() - make_interval(days => :d)
                      AND (tableoid, ctid) IN (
                        SELECT tableoid, ctid FROM measurements
                        WHERE time < now() - make_interval(days => :d) LIMIT :n)
                    """
                ),
                {"d": int(days), "n": batch},
            )
            await session.commit()
        n = res.rowcount or 0
        total += n
        if n < batch:
            return total
        await asyncio.sleep(0)


async def run_once(rt: Runtime) -> dict[str, int]:
    async with rt.sessionmaker() as session:
        cfg = await settings_svc.get_all(session)
    removed_m = 0
    if not rt.timescale_enabled:
        removed_m = await delete_old_measurements(rt, cfg["retention_days"])
    elif not rt.retention_policy_ok:
        # Timescale without the retention-policy API (Apache-only build): prune manually
        try:
            assert rt.engine is not None
            await timescale.drop_old_chunks(rt.engine, cfg["retention_days"])
        except Exception as exc:  # noqa: BLE001
            log.warning("drop_chunks failed (%s); deleting old rows instead", exc)
        # rows in chunks that straddle the cutoff (and everything when drop_chunks failed)
        removed_m = await delete_old_measurements(rt, cfg["retention_days"])
    async with rt.sessionmaker() as session:
        removed_e = await delete_old_events(session, cfg["event_retention_days"])
        # [grouping] closed device incidents (their members cascade) after the same period
        removed_i = (
            await session.execute(
                text(
                    "DELETE FROM device_incidents WHERE closed_at IS NOT NULL "
                    "AND closed_at < now() - make_interval(days => :d)"
                ),
                {"d": int(cfg["event_retention_days"])},
            )
        ).rowcount or 0
        # [backup-report] ended backup runs after the same period (rows keep no reference)
        await session.execute(
            text(
                "DELETE FROM config_backup_runs WHERE ended_at IS NOT NULL "
                "AND ended_at < now() - make_interval(days => :d)"
            ),
            {"d": int(cfg["event_retention_days"])},
        )
        # [existing] the record of "existing problems" actions after the same period
        await session.execute(
            text(
                "DELETE FROM alert_rule_existing_actions "
                "WHERE created_at < now() - make_interval(days => :d)"
            ),
            {"d": int(cfg["event_retention_days"])},
        )
        await session.commit()
    if removed_m or removed_e:
        log.info("Retention removed %d measurements and %d events", removed_m, removed_e)
    out = {"measurements": removed_m, "events": removed_e, "device_incidents": removed_i}
    out.update(await _run_2b3_auth(rt))
    out.update(await _run_2b3_ingest(rt, cfg))
    out.update(await _run_3_config_newdev(rt))
    # [notif-log] the notification send log (`notification_log_retention_days`, 1-365)
    try:
        from netmon.services import notification_log

        out["notification_log"] = await notification_log.purge_old(
            rt, int(cfg.get("notification_log_retention_days") or 30)
        )
    except Exception:  # noqa: BLE001
        log.exception("Notification log retention failed")
    # [3] flow rollup (fallback mode) and retention, whether or not `flows` is ON
    from netmon.flows import settings as flow_settings
    from netmon.flows import storage as flow_storage

    out.update(await flow_storage.run_retention(rt, flow_settings.values_of(cfg)))
    # [1.10.0 search] the flow-log record store: partitions ahead while `aws_flow_logs` is ON,
    # old records removed whatever the features (records never outlive their retention)
    try:
        from netmon.aws.flowlogs import rawstore
        from netmon.aws.flowlogs import settings as flowlog_settings

        flowlogs = getattr(rt, "flowlogs", None)
        out.update(
            await rawstore.run_retention(
                rt,
                {**flowlog_settings.values_of(cfg), **flow_settings.values_of(cfg)},
                feature_on=bool(getattr(flowlogs, "on", False)),
            )
        )
    except Exception:  # noqa: BLE001
        log.exception("Flow-log record store retention failed")
    # [3b] assistant conversations (`assistant_retention_days`), whether or not it is ON
    try:
        from netmon.assistant import agent as assistant_agent

        out["assistant_conversations"] = await assistant_agent.purge_expired(rt)
    except Exception:  # noqa: BLE001
        log.exception("Assistant conversation retention failed")
    # [ops] finished operations (`operations_retention_days`), expired / orphan export files
    if getattr(rt, "operations", None) is not None:
        try:
            purged = await rt.operations.purge()
            out["operations"] = purged["deleted"]
            out["operation_files_expired"] = purged["files_expired"]
            out["operation_files_orphaned"] = purged["files_orphaned"]
            out["operation_files_removed"] = purged["files_removed"]
        except Exception:  # noqa: BLE001
            log.exception("Operations retention failed")
    # [3b] assistant usage counters: kept 730 days (data-model `assistant_usage`)
    if getattr(rt, "assistant", None) is not None:
        try:
            out["assistant_usage"] = await rt.assistant.usage.purge(730)
        except Exception:  # noqa: BLE001
            log.exception("Assistant usage retention failed")
    return out


async def delete_old_ingest(rt: Runtime, table: str, days: int, batch: int = BATCH) -> int:
    """[2b-3] traps / syslog_messages older than `days` (fallback mode or no Timescale policy),
    in batches; runs whether or not the feature is on."""
    total = 0
    while True:
        async with rt.sessionmaker() as session:
            res = await session.execute(
                text(
                    f"DELETE FROM {table} WHERE (id, time) IN (SELECT id, time FROM {table} "  # noqa: S608
                    "WHERE time < now() - make_interval(days => :d) LIMIT :n)"
                ),
                {"d": int(days), "n": batch},
            )
            await session.commit()
        n = res.rowcount or 0
        total += n
        if n < batch:
            return total
        await asyncio.sleep(0)


async def _run_2b3_ingest(rt: Runtime, cfg: dict) -> dict[str, int]:
    out = {"traps": 0, "syslog": 0}
    # [1.8.1] dropped unknown senders: kept as long as the longer of the two message retentions
    # (a plain table in both modes, so also when Timescale policies drop the message chunks)
    try:
        from netmon.ingest.dropped import delete_old as delete_old_dropped

        days = max(int(cfg["trap_retention_days"]), int(cfg["syslog_retention_days"]))
        out["dropped_senders"] = await delete_old_dropped(rt, days)
    except Exception as exc:  # noqa: BLE001
        log.warning("Dropped-sender retention failed: %s", exc)
    if rt.timescale_enabled and getattr(rt, "ingest_retention_policy_ok", False):
        return out  # Timescale retention policies drop old chunks
    try:
        out["traps"] = await delete_old_ingest(rt, "traps", int(cfg["trap_retention_days"]))
        out["syslog"] = await delete_old_ingest(
            rt, "syslog_messages", int(cfg["syslog_retention_days"])
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("Trap/syslog retention failed: %s", exc)
    if out["traps"] or out["syslog"]:
        log.info("Retention removed %d traps and %d syslog messages", out["traps"], out["syslog"])
    return out


async def _run_2b3_auth(rt: Runtime) -> dict[str, int]:
    """[2b-3] Audit retention (runs whether or not the audit log is on) and the cleanup of
    API tokens expired/revoked more than 30 days ago.

    The retention period is read on its own, not from the full settings dict (which also
    holds the SMTP password), so nothing derived from secrets reaches the log line below."""
    from netmon.auth import tokens
    from netmon.services import audit

    out = {"audit": 0, "api_tokens": 0}
    try:
        async with rt.sessionmaker() as session:
            days = int(await settings_svc.get(session, "audit_retention_days") or 365)
        out["audit"] = await audit.purge_old(rt, days)
    except Exception as exc:  # noqa: BLE001
        log.warning("Audit retention failed: %s", exc)
    try:
        async with rt.sessionmaker() as session:
            out["api_tokens"] = await tokens.cleanup(session, rt.clock.now())
            await session.commit()
    except Exception as exc:  # noqa: BLE001
        log.warning("API token cleanup failed: %s", exc)
    if out["audit"] or out["api_tokens"]:
        # no counts in this line: CodeQL treats values derived from the token/auth cleanup
        # as sensitive (clear-text logging); the counts are returned to the caller
        log.info("Retention removed old audit entries and expired API tokens")
    return out


async def _run_3_config_newdev(rt: Runtime) -> dict[str, int]:
    """[3] config versions (also while the feature is OFF) and the known-MAC register."""
    from netmon.configbackup.runner import run_retention
    from netmon.newdev.service import run_forget

    out = {"config_versions": 0, "known_macs": 0}
    try:
        out["config_versions"] = await run_retention(rt)
    except Exception as exc:  # noqa: BLE001
        log.warning("Config version retention failed: %s", exc)
    try:
        out["known_macs"] = await run_forget(rt)
    except Exception as exc:  # noqa: BLE001
        log.warning("Known-MAC cleanup failed: %s", exc)
    return out


async def delete_sensor_measurements(rt: Runtime, sensor_ids: list[int]) -> None:
    if not sensor_ids:
        return
    try:
        async with rt.sessionmaker() as session:
            await session.execute(
                text("DELETE FROM measurements WHERE sensor_id = ANY(:ids)"), {"ids": sensor_ids}
            )
            await session.commit()
    except Exception as exc:  # noqa: BLE001
        log.warning("Cannot delete measurements of removed sensors: %s", exc)


async def loop(rt: Runtime, interval_s: float = 3600.0) -> None:
    await asyncio.sleep(60)
    while True:
        try:
            await run_once(rt)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception("Retention run failed")
        await asyncio.sleep(interval_s)
