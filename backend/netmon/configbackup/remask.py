"""[1.8.1] Re-mask stored configuration versions with the current masking rules.

Versions stored before a masking change (1.8.1: context-aware rules; FortiGate SNMP
communities and private keys, SONiC / NVUE keys, more per-line rules) still hold what the
earlier rules left in clear. `config_versions.mask_rev` (migration 0029) records the masking
revision a row was written with; every row with `masked = true` and `mask_rev <
masking.MASK_REV` is rewritten here through `normalize.remask` (the driver of the row):
content, sha256, size_bytes and lines change; id, device, collected_at, trigger, driver,
added / removed, initial, is_latest (so order, numbering and retention) stay.

Why a background task and not an Alembic data migration: a history can hold many versions of
up to 8 MiB each; a migration runs before the server starts, in one transaction, and a large
history would delay the start-up or hit a timeout. This task runs after start-up (whatever the
`config_backup` feature says: stored versions exist either way), one row per transaction, in
id order, in a worker thread for the masking. It is idempotent (re-masking masked text returns
it unchanged) and resumable (`mask_rev` is the progress marker; an interrupted run continues
with the rows still below the revision at the next start).

The first backup after the upgrade compares against the latest version: the runner re-masks
that row first when this task has not reached it yet (`ensure_latest`), so an unchanged
device does not produce a "configuration changed" version or alert.

Not re-masked (left as they are, counted): versions stored with masking turned off
(`masked = false`: the administrator chose to keep secrets) and versions of a driver this
release does not know (no rules to apply; retried at every start).

When rows changed, one system event and one audit record (`config.remask`) give the counts
(versions, devices; never content)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import text

from netmon.configbackup import drivers, masking, normalize

log = logging.getLogger("netmon.configbackup.remask")

BATCH = 200  # ids per scan; each row is its own transaction
PAUSE_S = 0.0  # yield between rows


@dataclass
class RemaskResult:
    checked: int = 0  # rows brought to the current revision
    changed: int = 0  # ... whose content changed
    devices: set[int] = field(default_factory=set)  # devices with a changed row
    unknown_driver: int = 0  # left: driver not known
    partial: int = 0  # changed rows whose masking had to fail closed somewhere
    done: bool = False  # no row below the revision left (except unknown drivers)


def remask_row(content: str, driver_id: str) -> normalize.NormalizedConfig | None:
    drv = drivers.get(driver_id)
    if drv is None:
        return None
    return normalize.remask(content, drv)


async def _update(session: Any, row_id: int, norm: normalize.NormalizedConfig) -> bool:
    res = await session.execute(
        text(
            "UPDATE config_versions SET content = :c, sha256 = :sha, size_bytes = :size, "
            "lines = :lines, mask_rev = :rev WHERE id = :id AND mask_rev < :rev"
        ),
        {
            "c": norm.text,
            "sha": norm.sha256,
            "size": norm.size_bytes,
            "lines": norm.lines,
            "rev": masking.MASK_REV,
            "id": row_id,
        },
    )
    return bool(res.rowcount)


async def remask_one(rt: Any, row_id: int, result: RemaskResult | None = None) -> dict | None:
    """Re-mask one row (locked for the update). Returns the row's new {sha256, content} or None
    when it was not re-masked (gone, already current, unmasked, unknown driver)."""
    async with rt.sessionmaker() as session:
        row = (
            (
                await session.execute(
                    text(
                        "SELECT id, device_id, driver, content, sha256, masked, mask_rev "
                        "FROM config_versions WHERE id = :id FOR UPDATE"
                    ),
                    {"id": row_id},
                )
            )
            .mappings()
            .first()
        )
        if row is None or not row["masked"] or int(row["mask_rev"]) >= masking.MASK_REV:
            return None
        norm = await asyncio.to_thread(remask_row, str(row["content"]), str(row["driver"]))
        if norm is None:
            if result is not None:
                result.unknown_driver += 1
            return None
        await _update(session, row_id, norm)
        await session.commit()
    if result is not None:
        result.checked += 1
        if norm.text != row["content"]:
            result.changed += 1
            result.devices.add(int(row["device_id"]))
            if norm.notes:
                result.partial += 1
    return {"sha256": norm.sha256, "content": norm.text}


async def run(rt: Any, *, batch: int = BATCH, report: bool = True) -> RemaskResult:
    """Bring every masked row below the current revision to it. Safe to run concurrently with
    the runner and with itself (conditional updates, row locks)."""
    result = RemaskResult()
    after = 0
    while True:
        async with rt.sessionmaker() as session:
            ids = [
                int(r[0])
                for r in (
                    await session.execute(
                        text(
                            "SELECT id FROM config_versions WHERE masked AND mask_rev < :rev "
                            "AND id > :after ORDER BY id LIMIT :n"
                        ),
                        {"rev": masking.MASK_REV, "after": after, "n": batch},
                    )
                ).all()
            ]
        if not ids:
            break
        for row_id in ids:
            await remask_one(rt, row_id, result)
            after = row_id
            await asyncio.sleep(PAUSE_S)
    result.done = True
    if report and result.changed:
        await _report(rt, result)
    if result.unknown_driver:
        log.warning(
            "Config backup re-masking: %d stored version(s) of an unknown driver left as they are",
            result.unknown_driver,
        )
    return result


def message(result: RemaskResult) -> str:
    msg = (
        f"Stored configuration backups were re-masked with the current secret masking: "
        f"{result.changed} version(s) of {len(result.devices)} device(s) changed"
    )
    if result.unknown_driver:
        msg += f"; {result.unknown_driver} version(s) of an unknown driver were left as they are"
    return (
        msg + ". Backups exported or downloaded before this may hold these secrets in clear text."
    )


async def _report(rt: Any, result: RemaskResult) -> None:
    from netmon.services import audit
    from netmon.services import events as events_svc

    log.info(
        "Config backup re-masking: %d of %d version(s) changed (%d device(s), %d partial)",
        result.changed,
        result.checked,
        len(result.devices),
        result.partial,
    )
    await events_svc.write_system_event(rt, message(result))
    with contextlib.suppress(Exception):
        await audit.record_now(
            rt,
            audit.AuditCtx.system(rt),
            "config.remask",
            audit.entity("config_backup", None, "all"),
            {
                "versions": [None, result.changed],
                "devices": [None, len(result.devices)],
                "checked": [None, result.checked],
                "unknown_driver": [None, result.unknown_driver],
                "mask_rev": [None, masking.MASK_REV],
            },
        )
    engine = getattr(rt, "engine", None)
    if engine is not None:
        # make the space of the old row versions reusable soon (it is not scrubbed: see the
        # release notes about database backups taken before the upgrade)
        with contextlib.suppress(Exception):
            async with engine.connect() as conn:
                conn = await conn.execution_options(isolation_level="AUTOCOMMIT")
                await conn.execute(text("VACUUM config_versions"))


async def ensure_latest(rt: Any, latest: dict[str, Any]) -> dict[str, Any]:
    """The runner's latest-version row (`id, sha256, content, masked, mask_rev`): re-masked
    first when it is below the current revision, so the comparison with a new backup uses the
    current rules on both sides."""
    if latest.get("masked") and int(latest.get("mask_rev") or 0) < masking.MASK_REV:
        new = await remask_one(rt, int(latest["id"]))
        if new is not None:
            return {**latest, **new, "mask_rev": masking.MASK_REV}
    return latest
