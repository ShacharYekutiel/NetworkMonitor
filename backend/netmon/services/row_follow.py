"""[1.11 NET-259] A template table sensor finds its row by name when it is polled.

1.10 made "Apply template" and the keep-in-sync follow table rows (Wi-Fi SSID tables and the
like) by their stored label (`services.template_sync.follow_rows`). With the sync OFF and no new
apply, the poller kept reading the stored index: after a row was inserted or deleted on the
device a sensor showed another row's numbers until the next apply or sync. Now:

- **Drift check, every poll, no extra round trip** (`guard_for`, `drifted`): an `snmp_custom`
  sensor of a device template (`origin = template:<id>`) whose oid is a row of one of the
  template's `snmp_table` entries with a label column, and whose stored label (`config.label`)
  is a real label (not empty, not the row index), also GETs the label column(s) at its index in
  the same request as its value. The label read there is compared with the stored one in either
  language (`template_sync.gone_by_label` / `_same_row`: the " #n" / " · unit" forms of a
  shared label and a label column added or dropped since are the same row).
- A **different label** at the index: the row moved, or is gone. That poll stores no number
  (the value read is another row's): status `unknown`, the message says why, nothing of its
  channels or counter baseline is kept (`CheckResult.row_drift`). The **row of the index gone**
  (value and label not answered): the result is today's ("OID not found"), and the table is
  looked at too. No label at the index (or none stored): today's behaviour, nothing else.
- **Re-walk** (`RowFollower`): a drift asks for one read-only walk of that table column (the
  template's entries on it, `templates.apply.plan_table_rows`, the plan the sync and the apply
  use), at most once per `template_row_follow_s` seconds per (device, template, column), at
  most `template_row_follow_concurrency` tables at a time. The one shared rule
  (`template_sync.follow_rows`, no `known`: as the apply) decides, and the apply's write path
  (`templates.apply._write_rows`: rows locked and checked again, `template_sync.repoint`,
  `pause_gone`, the item keys of the template link through `_release_items` / `_move_items` /
  `_restore_items`, the keep-in-sync rule's objects) writes it in one transaction under the
  device's roots: a sensor whose row moved is re-pointed (and polled again at once), one whose
  label is gone is paused as the sync pauses it (no number; never deleted), one paused so whose
  label is back is resumed. One `infra_sync` event and one audit entry (actor `system`) per walk
  that changed something.
- Unchanged: a walk that fails, times out, is cut at the row ceiling or is partial changes
  nothing (`plan.present` / `names` / `labels_any` only hold columns read in full); a missing or
  shared label keeps the index (`follow_rows`); a sensor changed meanwhile -> nothing written
  (the apply's 409), the next drift tries again.
- `template_row_follow_s = 0`: off (the 1.10 behaviour: the stored index until the next apply
  or sync). A protection of the numbers shown, so ON by default (docs/design-1.11.md §4).
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Any

log = logging.getLogger("netmon.row_follow")

INTERVAL_KEY = "template_row_follow_s"
CONCURRENCY_KEY = "template_row_follow_concurrency"


@dataclass(frozen=True)
class RowGuard:
    """What a poll needs to tell its row moved (`guard_for`)."""

    template_id: str
    column: str  # the entry's walked column
    suffix: str  # the row index the sensor reads now
    label: str  # the stored label
    label_oids: tuple[str, ...]  # the label column(s) at the index, as the entry reads them
    entry: dict[str, Any] = field(default_factory=dict, compare=False, hash=False)
    every: int = 0  # `template_row_follow_s` when the context was built (for the message)


def _entries(template_id: str) -> list[dict[str, Any]]:
    from netmon.templates import registry

    tpl = registry.current().by_id.get(template_id)
    if tpl is None:
        return []
    return [e for e in tpl.get("entries") or [] if e.get("kind") == "snmp_table"]


def guard_for(sensor: Any) -> RowGuard | None:
    """The drift check of a template table sensor, None for any other sensor (and for an entry
    whose labels cannot tell: no label column, `rename_from`)."""
    if sensor.type != "snmp_custom" or not str(sensor.origin or "").startswith("template:"):
        return None
    cfg = sensor.config or {}
    from netmon.services import template_sync as tsync

    template_id = str(sensor.origin)[len("template:") :]
    entries = [e for e in _entries(template_id) if e.get("label_oid") and not e.get("rename_from")]
    at = tsync.row_of(str(cfg.get("oid") or ""), [str(e["walk_oid"]).strip(".") for e in entries])
    if at is None:
        return None
    column, suffix = at
    lab = tsync._label_of(sensor, column, suffix)
    if lab is None:
        return None
    label, pct_col = lab
    for e in entries:
        if str(e["walk_oid"]).strip(".") != column:
            continue
        if (str(e.get("percent_of_column") or "").strip(".") or None) != pct_col:
            continue
        oids = [f"{str(e['label_oid']).strip('.')}.{suffix}"]
        if e.get("label2_oid"):
            oids.append(f"{str(e['label2_oid']).strip('.')}.{suffix}")
        entry = {k: e.get(k) for k in ("label_format", "label_oid", "label2_oid")}
        return RowGuard(template_id, column, suffix, label, tuple(oids), entry)
    return None


def _same(stored: str, text: str) -> bool:
    from netmon.services import template_sync as tsync

    return not tsync.gone_by_label(stored, [text]) or tsync._same_row(stored, text)


def drifted(guard: RowGuard, vals: dict[str, tuple[Any, str]]) -> str | None:
    """ "moved" when the label at the index is another row's, "gone" when the index answers
    neither its value nor its label (its row is gone or moved), None otherwise (its row, or no
    label to tell: today's behaviour). `vals`: the poll's GET (oid -> (value, type))."""
    from netmon.poller.snmp_client import MISSING_TYPES
    from netmon.templates.apply import _row_text

    def present(oid: str) -> Any:
        v, t = vals.get(oid, (None, "NoSuchObject"))
        return None if v is None or t in MISSING_TYPES or t == "Null" else v

    labels = {guard.suffix: present(guard.label_oids[0])}
    labels2 = {guard.suffix: present(guard.label_oids[1])} if len(guard.label_oids) > 1 else {}
    labels = {k: v for k, v in labels.items() if v is not None}
    labels2 = {k: v for k, v in labels2.items() if v is not None}
    texts = {_row_text(guard.entry, lang, labels, labels2, guard.suffix) for lang in ("en", "he")}
    texts.discard("")
    if not texts:
        value_oid = f"{guard.column}.{guard.suffix}"
        return "gone" if present(value_oid) is None and not labels2 else None
    return None if any(_same(guard.label, t) for t in texts) else "moved"


def moved_message(guard: RowGuard) -> str:
    return (
        f"{guard.label}: the device has another row at index {guard.suffix} now; no value is "
        f"shown until the row is found by its name (its table is read again at most every "
        f"{guard.every} s)"
    )[:200]


async def interval(session: Any) -> int:
    from netmon.services import settings as settings_svc

    return int(await settings_svc.get(session, INTERVAL_KEY))


class RowFollower:
    """Runtime component (`rt.row_follow`): the walks the polls ask for (`request`), deduplicated
    and spaced per (device, template, column), bounded in number."""

    features: tuple[str, ...] = ()

    def __init__(self, rt: Any) -> None:
        self.rt = rt
        self._last: dict[tuple[int, str, str], float] = {}
        self._running: set[tuple[int, str]] = set()
        self._tasks: set[asyncio.Task[Any]] = set()
        self._sem: asyncio.Semaphore | None = None
        self._sem_n = 0

    async def start(self, snapshot: dict[str, bool]) -> None:
        return None

    async def feature_changed(self, name: str, on: bool) -> None:
        return None

    async def stop(self) -> None:
        for t in list(self._tasks):
            t.cancel()
        for t in list(self._tasks):
            try:
                await t
            except (asyncio.CancelledError, Exception):  # noqa: BLE001, S110
                pass
        self._tasks.clear()

    async def idle(self) -> None:
        """Wait for the walks asked for so far (tests)."""
        while self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)

    async def request(self, device_id: int, template_id: str, column: str) -> bool:
        """Ask for a walk of `column` (a poll saw its row move). False when one ran for it less
        than `template_row_follow_s` ago or one is running for the (device, template)."""
        from netmon.services import settings as settings_svc

        async with self.rt.sessionmaker() as session:
            every = int(await settings_svc.get(session, INTERVAL_KEY))
            n = int(await settings_svc.get(session, CONCURRENCY_KEY))
        if every <= 0:
            return False
        key = (device_id, template_id, column)
        now = time.monotonic()
        if (device_id, template_id) in self._running or now - self._last.get(key, -1e18) < every:
            return False
        if self._sem is None or self._sem_n != n:
            self._sem, self._sem_n = asyncio.Semaphore(max(1, n)), n
        self._last[key] = now
        self._running.add((device_id, template_id))
        task = asyncio.create_task(self._run(device_id, template_id, column, self._sem))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return True

    async def _run(self, device_id: int, template_id: str, column: str, sem: Any) -> None:
        try:
            async with sem:
                await follow(self.rt, device_id, template_id, {column})
        except Exception as exc:  # noqa: BLE001 - one table never stops the others
            log.warning("row follow of template %s on device %s failed: %s", template_id,
                        device_id, type(exc).__name__)  # fmt: skip
        finally:
            self._running.discard((device_id, template_id))


async def follow(rt: Any, device_id: int, template_id: str, columns: set[str]) -> dict[str, Any]:
    """One read-only walk of the template's `columns` and what the shared rule decides, written
    by the apply's write path (module docstring). -> {"repointed", "paused", "resumed"} (lists of
    {sensor_id, name, ...}; empty: nothing changed)."""
    from sqlalchemy import select

    from netmon.api.errors import ApiError
    from netmon.models import Device, Sensor
    from netmon.services import audit
    from netmon.services import events as events_svc
    from netmon.services import template_sync as tsync
    from netmon.services.sensors import lock_device_roots
    from netmon.templates import apply, registry

    out: dict[str, Any] = {"repointed": [], "paused": [], "resumed": []}
    template = registry.current().by_id.get(template_id)
    if template is None:
        return out
    entries = [
        e
        for e in template.get("entries") or []
        if e.get("kind") == "snmp_table" and str(e["walk_oid"]).strip(".") in columns
    ]
    if not entries:
        return out
    plan = await apply.plan_table_rows(rt, device_id, {**template, "entries": entries})
    if not plan.present:
        return out  # failed, partial or cut: nothing is decided (nothing changes)
    mine = tsync.origin(template_id)
    async with apply.device_lock(device_id):  # no move while an apply / mark writes
        async with rt.sessionmaker() as session:
            device = await session.get(Device, device_id)
            if device is None:
                return out
            sensors = list(
                (await session.execute(select(Sensor).where(Sensor.device_id == device_id)))
                .scalars()
                .all()
            )
            rows = [apply._RowSensor.of(s) for s in sensors]
            ours = [
                r
                for r in rows
                if r.origin == mine
                and r.type == "snmp_custom"
                and tsync.row_of(str(r.config.get("oid") or ""), plan.present) is not None
            ]
            if not ours:
                return out
            f = tsync.follow_rows(plan, rows, ours)
            ctx = apply._Ctx(device.host, {}, "en", set(), 0.0)
            ctx.template_id = template_id
            for x in ours:
                oid = str(x.config.get("oid") or "")
                if x.id in f.moves:
                    m_oid, m_pct = f.moves[x.id]
                    ctx.row_moves[x.id] = (oid, m_oid, m_pct)
                if x.id in f.gone:
                    if x.enabled and not x.missing:
                        ctx.row_pause[x.id] = oid
                    if x.link_id is not None and not str(x.item_key or "").startswith(
                        '["snmp_custom_gone",'
                    ):
                        ctx.row_release[x.id] = oid
                elif x.id in f.named and x.missing and x.id not in f.stuck:
                    ctx.row_back[x.id] = oid
            if not (ctx.row_moves or ctx.row_pause or ctx.row_back or ctx.row_release):
                return out
            await lock_device_roots(session, [device_id])
            try:
                _removed, moved, paused, resumed = await apply._write_rows(
                    session, ctx, device_id, set(), bool(device.enabled)
                )
            except ApiError:
                await session.rollback()
                log.info("row follow of template %s on device %s: sensors changed meanwhile, "
                         "nothing written", template_id, device_id)  # fmt: skip
                return out
            names = {s.id: s.name for s in sensors}
            out["repointed"] = moved
            out["paused"] = [{"sensor_id": i, "name": names.get(i, "")} for i in paused]
            out["resumed"] = [{"sensor_id": i, "name": names.get(i, "")} for i in resumed]
            events: list[Any] = []
            if moved or paused or resumed:
                parts = []
                if moved:
                    more = ", ..." if len(moved) > 10 else ""
                    shown = ", ".join(m["name"] for m in moved[:10]) + more
                    parts.append(f"{len(moved)} followed their renumbered row ({shown})")
                if paused:
                    parts.append(f"{len(paused)} no longer present (paused)")
                if resumed:
                    parts.append(f"{len(resumed)} present again")
                tname = tsync._name(template, template_id)
                events.append(
                    await events_svc.add_event(
                        session,
                        "infra_sync",
                        (
                            f"Template {tname} on {device.name}, found by name when polled: "
                            + ", ".join(parts)
                        )[:4000],  # fmt: skip
                        device_id=device.id,
                        device_name=device.name,
                        group_id=device.group_id,
                    )
                )
                await audit.record(
                    session,
                    audit.AuditCtx.system(rt),
                    "device.template_sync",
                    audit.entity("device", device.id, device.name, device_id=device.id),
                    {
                        "template_id": [None, template_id],
                        "found_when_polled": [None, True],
                        "repointed": [
                            None,
                            [
                                f"{m['name']} (#{m['sensor_id']}): {m['from_oid']} -> {m['to_oid']}"
                                for m in moved
                            ],
                        ],
                        "paused": [None, list(paused)],
                        "resumed": [None, list(resumed)],
                    },  # fmt: skip
                )
            await session.commit()
    if rt.scheduler is not None:
        for m in moved:
            await rt.scheduler.upsert(m["sensor_id"])
        for i in resumed:
            await rt.scheduler.upsert(i)
        for i in paused:
            rt.scheduler.remove(i)
        if moved:
            rt.scheduler.run_soon([m["sensor_id"] for m in moved], jitter_s=0)
    if moved or paused or resumed:
        rt.config_changed("device", device_id, "updated")
    if events:
        events_svc.published(rt, events)
    return out
