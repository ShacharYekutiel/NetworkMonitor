"""[idea-S5] Keep a device template in sync after it was applied.

A device template's `snmp_table` entries (disks, power supplies, fans, temperatures, ...) create one
sensor per row when the template is applied; a row that appears later was never monitored and a
row that disappeared stayed a sensor stuck in `down`. With "keep in sync" ON for a (device,
template), a periodic read-only plan (`templates.apply.plan_table_rows`: SNMP gets / walks only)
is compared with the device's sensors:

- **new**: a row present now, never seen by this sync, without a sensor and not ignored by the
  user -> a sensor is created exactly as the template would create it (`origin = template:<id>`)
  and marked "new" (`state.template_sync_new`) until the user acknowledges it. At most
  `template_sync_max_new` per sync (a setting; 0 = no limit); the rest are listed as capped.
- **missing**: a template sensor whose row is gone -> paused with the message "No longer present
  on the device" (`state.template_sync_missing`), never deleted; the user removes it or it comes
  back by itself when the row reappears (only a sensor this sync paused is resumed).
- A sensor the user deleted is never re-added (its key stays in `known`); a row the user excluded
  (`ignored`) is never added.
- Flood protection: a sensor is "gone" only when its table was walked in full and the walk did
  not answer its row at all. A row the walk answered but the template does not select now (value
  0 with `skip_zero`, dropped by `filters`, past `max`) is "present, not selected": never created
  by the sync, never paused. A table that fails, times out, is skipped by a `when`, is cut at the
  row ceiling or answers no rows at all is a collection failure, not "every row missing".
- One `infra_sync` event per sync when it changed at least `template_sync_event_min` sensors,
  never one event per sensor (the pause / resume write no status-change event of their own);
  every automatic change is audited with actor `system`.

With sync OFF (the default; no row) the device is exactly as before: nothing is read or written.

[1.11 stage C] The record is the (device, template)'s `snmp_table` discovery rule and its objects
(`netmon.links.discovery.store`): `known` and `ignored` are read from the objects; every write
also writes the 1.10 row of `device_template_sync` exactly as 1.10 did, in the same transaction
(the 1.10 endpoints read it, and a downgrade gets it back). A pair whose rule cannot exist (its
template is unknown, or its id is taken by a service-template binding on the device) keeps the
1.10 row alone, as in 1.10.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select, text

from netmon.models import Device, DeviceTemplateSync, Sensor

log = logging.getLogger("netmon.template_sync")

NEW_FLAG = "template_sync_new"
MISSING_FLAG = "template_sync_missing"
MISSING_MESSAGE = "No longer present on the device"
# [1.10.0] last_result.error of a sync in which no table of the template was read
NO_ANSWER = "no_answer"


def _name(template: dict[str, Any] | None, template_id: str) -> str:
    """The template's display name (events are stored in English, as every event), else its id."""
    name = (template or {}).get("name")
    if isinstance(name, dict):
        name = name.get("en")
    return str(name or template_id)


BACK_MESSAGE = "Present on the device again"
TICK_S = 60.0


def key_json(key: Sequence[Any]) -> list[Any]:
    return [x for x in key]


def key_of(value: Any) -> tuple[Any, ...]:
    return tuple(value) if isinstance(value, list | tuple) else (value,)


def origin(template_id: str) -> str:
    return f"template:{template_id}"


@dataclass
class Diff:
    present: int = 0
    new: list[Any] = field(default_factory=list)  # TableRow, to create
    capped: list[Any] = field(default_factory=list)  # TableRow past the cap
    missing: list[Sensor] = field(default_factory=list)  # to pause
    back: list[Sensor] = field(default_factory=list)  # paused by the sync, present again
    failed: list[str] = field(default_factory=list)  # columns not evaluated (or no rows)
    partial: list[str] = field(default_factory=list)  # columns read in part
    truncated: list[str] = field(default_factory=list)
    known_now: set[tuple[Any, ...]] = field(default_factory=set)

    def changes(self) -> int:
        return len(self.new) + len(self.missing) + len(self.back)

    def summary(self) -> dict[str, Any]:
        return {
            "present": self.present,
            "new": [{"name": r.name, "key": key_json(r.key)} for r in self.new],
            "capped": [{"name": r.name, "key": key_json(r.key)} for r in self.capped],
            "missing": [{"sensor_id": s.id, "name": s.name} for s in self.missing],
            "back": [{"sensor_id": s.id, "name": s.name} for s in self.back],
            "failed_entries": list(self.failed),
            "partial_entries": list(self.partial),
            "truncated_tables": list(self.truncated),
        }


def row_of(oid: str, columns: Iterable[str]) -> tuple[str, str] | None:
    """(column, row suffix) of a sensor's oid under the longest of `columns`, else None."""
    oid = oid.strip(".")
    best = max((c for c in columns if oid.startswith(c + ".")), key=len, default=None)
    return None if best is None else (best, oid[len(best) + 1 :])


def diff(
    plan: Any,
    sensors: Iterable[Sensor],
    template_id: str,
    known: set[tuple[Any, ...]],
    ignored: set[tuple[Any, ...]],
    max_new: int,
) -> Diff:
    """Pure: the plan (`TablePlan`) against the device's sensors."""
    from netmon.templates.apply import identity

    out = Diff(present=len(plan.rows), truncated=list(plan.truncated))
    out.failed = sorted(i for i, st in plan.entries.items() if st in ("failed", "empty"))
    out.partial = sorted(i for i, st in plan.entries.items() if st == "partial")
    by_key: dict[tuple[Any, ...], Sensor] = {}
    for s in sensors:
        k = identity(s.type, s.config or {})
        if k is not None:
            by_key.setdefault(k, s)
    for r in plan.rows:
        out.known_now.add(r.key)
        if r.key in by_key or r.key in known or r.key in ignored:
            continue
        if max_new and len(out.new) >= max_new:
            out.capped.append(r)
        else:
            out.new.append(r)
    mine = origin(template_id)
    for s in by_key.values():
        if s.origin != mine or s.type != "snmp_custom":
            continue
        at = row_of(str((s.config or {}).get("oid") or ""), plan.present)
        if at is None:
            continue  # its table was not read in full: never called missing, never resumed
        flagged = bool((s.state or {}).get(MISSING_FLAG))
        if at[1] in plan.present[at[0]]:  # the walk answered its row (selected or not)
            if flagged:
                out.back.append(s)
        elif not flagged and s.enabled:
            out.missing.append(s)
    return out


async def _plan(rt: Any, device_id: int, template_id: str) -> Any:
    from netmon.api.errors import ApiError
    from netmon.templates import registry
    from netmon.templates.apply import plan_table_rows

    template = registry.current().by_id.get(template_id)
    if template is None:
        raise ApiError(404, "not_found", "Template not found")
    if not any(e["kind"] == "snmp_table" for e in template["entries"]):
        raise ApiError(
            422,
            "nothing_to_sync",
            "This template has no table to keep in sync",
            [{"loc": ["path", "template_id"], "msg": "no snmp_table entry"}],
        )
    return template, await plan_table_rows(rt, device_id, template)


async def _sensors(session: Any, device_id: int) -> list[Sensor]:
    return list(
        (await session.execute(select(Sensor).where(Sensor.device_id == device_id))).scalars().all()
    )


async def _setting(session: Any, key: str) -> int:
    from netmon.services import settings as settings_svc

    return int(await settings_svc.get(session, key))


async def preview(
    rt: Any, device_id: int, template_id: str, *, removal: bool = False
) -> dict[str, Any]:
    """What the next sync would do now (nothing is written). [1.11 D3/H3] `removal` (the rule
    API's preview only; the 1.10 answer is unchanged): `due_for_removal`, the objects the sync
    would remove (`keep_days`)."""
    _template, plan = await _plan(rt, device_id, template_id)
    extra: dict[str, Any] = {}
    async with rt.sessionmaker() as session:
        row = await session.get(DeviceTemplateSync, (device_id, template_id))
        known, ignored = await _lists(session, device_id, template_id, row)
        max_new = await _setting(session, "template_sync_max_new")
        sensors = await _sensors(session, device_id)
        d = diff(plan, sensors, template_id, known, ignored, max_new)
        if removal:
            from netmon.links.discovery import retention, store

            rule = await store.sync_rule(session, device_id, template_id)
            keep = int(rule.keep_days or 0) if rule is not None else 0
            due: list[dict[str, Any]] = []
            if keep and not no_answer(plan):
                due, _ = await _removals(session, rule, plan, d, sensors, template_id, keep,
                                         retention.now(), {s.id for s in sensors})  # fmt: skip
            extra["due_for_removal"] = len(due)
    return {"device_id": device_id, "template_id": template_id, **d.summary(), **extra}


async def _lists(
    session: Any, device_id: int, template_id: str, row: Any, rule: Any = None
) -> tuple[set[tuple[Any, ...]], set[tuple[Any, ...]]]:
    """[1.11 stage C] (known, ignored): from the rule's objects, else from the 1.10 row."""
    from netmon.links.discovery import store

    if rule is None:
        rule = await store.sync_rule(session, device_id, template_id)
    if rule is not None:
        return await store.lists(session, rule.id)
    return {key_of(k) for k in (row.known if row else [])}, {
        key_of(k) for k in (row.ignored if row else [])
    }


async def _rule(session: Any, device_id: int, template_id: str, row: Any) -> Any:
    """[1.11 stage C] The pair's rule, created (and seeded from the 1.10 row) when missing."""
    from netmon.links.discovery import store
    from netmon.templates import registry

    return await store.ensure_sync_rule(
        session, device_id, registry.current().by_id.get(template_id), row
    )


def _found(plan: Any, known_now: set[tuple[Any, ...]]) -> Any:
    """[1.11 stage C] key -> True (selected now, or its row answered: present, not selected),
    False (its column was walked in full and no longer answers it), None (not read in full)."""

    def found(key: tuple[Any, ...]) -> bool | None:
        if key in known_now:
            return True
        if len(key) >= 2 and key[0] == "snmp_custom":
            at = row_of(str(key[1] or ""), plan.present)
            if at is not None:
                return at[1] in plan.present[at[0]]
        return None

    return found


def _new_sensor(device: Device, r: Any, template_id: str, sort: int, interval: int) -> Sensor:
    from netmon.services.sensors import build_channels

    return Sensor(
        device_id=device.id,
        impact="critical",
        name=r.name,
        type=r.type,
        config=r.config,
        interval_s=int(r.interval_s or interval),
        enabled=True,
        status="unknown" if device.enabled else "paused",
        status_message="",
        state={NEW_FLAG: True},
        sort_order=sort,
        channels=build_channels(r.type, r.overrides, r.config),
        origin=origin(template_id),
    )


async def run(rt: Any, device_id: int, template_id: str, *, first: bool = False) -> dict[str, Any]:
    """One sync of (device, template). `first`: the sync that turns it on (the preview the user
    accepted): it adds the rows shown there and records every row as known. Serialized with
    apply-template / discovery import on the device (`device_lock`) only for the
    compare-and-write: the SNMP plan (up to the walk budget) is read before the lock, and the
    sensors are re-read under it, so an apply or import never waits for a walk."""
    from netmon.templates.apply import device_lock

    template, plan = await _plan(rt, device_id, template_id)
    async with device_lock(device_id):
        return await _write(rt, device_id, template_id, plan, first=first, template=template)


def no_answer(plan: Any) -> bool:
    """[1.10.0] Not one table of the template was read (the device did not answer SNMP, every walk
    timed out or failed): the sync failed. It changes nothing (no sensor added, paused or resumed,
    `known` kept) and is recorded as a failure (`last_result.error`), never as "0 added, 0 gone"."""
    entries = getattr(plan, "entries", None) or {}
    return bool(entries) and all(st == "failed" for st in entries.values())


async def _write(
    rt: Any,
    device_id: int,
    template_id: str,
    plan: Any,
    *,
    first: bool,
    template: dict[str, Any] | None = None,
) -> dict[str, Any]:
    from netmon.links.discovery import retention
    from netmon.services import audit
    from netmon.services import events as events_svc

    now = retention.now()
    created: list[Sensor] = []
    paused: list[int] = []
    resumed: list[int] = []
    events: list[Any] = []
    deleted: list[Sensor] = []
    removed: list[dict[str, Any]] = []
    async with rt.sessionmaker() as session:
        from netmon.links.discovery import store as dstore
        from netmon.services.sensors import lock_device_roots

        device = await session.get(Device, device_id)
        if device is None:
            from netmon.api.errors import not_found

            raise not_found("Device")
        # [1.11 D3/H3] the sensors keep_days may delete: their dependents locked with the roots
        pre = await dstore.sync_rule(session, device_id, template_id)
        candidates = set(await retention.candidate_sensors(session, pre and pre.id, now))
        await lock_device_roots(session, [device_id], dependents_of=candidates)
        row = await session.get(DeviceTemplateSync, (device_id, template_id), with_for_update=True)
        if row is None:
            row = DeviceTemplateSync(device_id=device_id, template_id=template_id, known=[],
                                     ignored=[], enabled=False)  # fmt: skip
            session.add(row)
        rule = await _rule(session, device_id, template_id, row)
        if no_answer(plan):
            row.last_sync_at = now
            failed = sorted((plan.entries or {}).keys())
            row.last_result = {"at": now.isoformat(), "error": NO_ANSWER, "failed_entries": failed}
            if rule is not None:
                rule.last_sync_at, rule.last_result = row.last_sync_at, row.last_result
            await session.commit()
            return {"device_id": device_id, "template_id": template_id, "error": NO_ANSWER,
                    "added": [], "missing": [], "back": [], "capped": [],
                    "failed_entries": failed}  # fmt: skip
        known, ignored = await _lists(session, device_id, template_id, row, rule)
        max_new = await _setting(session, "template_sync_max_new")
        sensors = await _sensors(session, device_id)
        d = diff(plan, sensors, template_id, known, ignored, max_new)
        keep = int(rule.keep_days or 0) if rule is not None and row.enabled else 0
        if keep:  # [1.11 D3/H3] gone past keep_days, confirmed gone by this walk
            removed, deleted = await _removals(session, rule, plan, d, sensors, template_id,
                                               keep, now, candidates)  # fmt: skip
            gone_ids = {s.id for s in deleted}
            await retention.lock_sensors(session, gone_ids)
            d.missing = [s for s in d.missing if s.id not in gone_ids]
            d.back = [s for s in d.back if s.id not in gone_ids]
            sensors = [s for s in sensors if s.id not in gone_ids]
            known -= {tuple(x["key"]) for x in removed}
        sort = max((s.sort_order for s in sensors), default=-1) + 1
        interval = await _setting(session, "default_interval_s")
        for r in d.new:
            s = _new_sensor(device, r, template_id, sort, interval)
            sort += 1
            session.add(s)
            created.append(s)
        if created:  # [1.11] dual-write: the sensors belong to the device's link of the template
            from netmon.links.schema1 import attach as attach_link
            from netmon.templates import registry

            tpl = template or registry.current().by_id.get(template_id)
            await attach_link(session, device_id, tpl, created)
        for s in d.missing:
            s.enabled = False
            s.status = "paused"
            s.status_message = MISSING_MESSAGE
            s.state = {**(s.state or {}), MISSING_FLAG: now.isoformat()}
            paused.append(s.id)
        for s in d.back:
            state = dict(s.state or {})
            state.pop(MISSING_FLAG, None)
            s.state = state
            s.enabled = True
            s.status = "unknown" if device.enabled else "paused"
            s.status_message = BACK_MESSAGE
            resumed.append(s.id)
        # known: every row seen now and every sensor created (a sensor the user deletes later
        # is never re-added); capped rows stay unknown so a later sync (or a raised cap) adds them
        added_keys = {r.key for r in d.new}
        capped_keys = {r.key for r in d.capped}
        known |= (d.known_now - capped_keys) | added_keys
        row.known = [key_json(k) for k in sorted(known, key=repr)]
        row.last_sync_at = now
        summary = d.summary()
        row.last_result = {
            "at": now.isoformat(),
            "added": len(created),
            "missing": len(paused),
            "back": len(resumed),
            "capped": len(d.capped),
            "present": d.present,
            "failed_entries": summary["failed_entries"],
            "truncated_tables": summary["truncated_tables"],
            **({"removed": len(removed)} if keep else {}),  # [1.11 D3/H3]
        }
        await retention.delete_sensors(session, rt, deleted)
        await session.flush()
        if rule is not None:  # [1.11 stage C] the rule and its objects, beside the 1.10 row
            from netmon.links.discovery import store
            from netmon.templates.apply import identity

            by_key: dict[tuple[Any, ...], Sensor] = {}
            for s in [*sensors, *created]:
                if s.origin == origin(template_id) and (k := identity(s.type, s.config or {})):
                    by_key.setdefault(k, s)
            await store.reconcile(session, rule.id, known, ignored, now,
                                  found=_found(plan, d.known_now),
                                  labels={r.key: r.name for r in plan.rows},
                                  sensors=by_key)  # fmt: skip
            rule.auto_add = "rules" if row.enabled else "off"
            rule.last_sync_at, rule.last_result = row.last_sync_at, row.last_result
            rule.capped = bool(d.capped)
        if removed:  # [1.11 D3/H3] one event per sync that removed something
            events.append(
                await events_svc.add_event(
                    session,
                    "infra_sync",
                    retention.message(
                        "snmp_table",
                        _name(template, template_id),
                        device.name,
                        len(removed),
                        keep,
                        len(deleted),
                    ),  # fmt: skip
                    device_id=device.id,
                    device_name=device.name,
                    group_id=device.group_id,
                )
            )
        changes = d.changes()
        event_min = await _setting(session, "template_sync_event_min")
        if changes and changes >= event_min and not first:
            parts = []
            if created:
                parts.append(f"{len(created)} added")
            if paused:
                parts.append(f"{len(paused)} no longer present (paused)")
            if resumed:
                parts.append(f"{len(resumed)} present again")
            events.append(
                await events_svc.add_event(
                    session,
                    "infra_sync",
                    f"Template {_name(template, template_id)} on {device.name}: {', '.join(parts)}"[
                        :4000
                    ],
                    device_id=device.id,
                    device_name=device.name,
                    group_id=device.group_id,
                )
            )
        if changes or removed:
            ctx = audit.AuditCtx.system(rt)
            await audit.record(
                session,
                ctx,
                "device.template_sync",
                audit.entity("device", device.id, device.name, device_id=device.id),
                {
                    "template_id": [None, template_id],
                    "added": [None, [f"{s.name} (#{s.id})" for s in created]],
                    "paused": [None, paused],
                    "resumed": [None, resumed],
                    "capped": [None, len(d.capped)],
                    **(
                        {
                            "removed": [
                                None,
                                [
                                    f"{x['name']} (#{x['sensor_id']})"
                                    if x["sensor_id"]
                                    else x["name"]
                                    for x in removed
                                ],
                            ]
                        }
                        if removed
                        else {}
                    ),  # fmt: skip
                },
            )
        await session.commit()
        result = {
            "device_id": device_id,
            "template_id": template_id,
            "added": [{"sensor_id": s.id, "name": s.name} for s in created],
            "missing": [{"sensor_id": i} for i in paused],
            "back": [{"sensor_id": i} for i in resumed],
            "capped": summary["capped"],
            "failed_entries": summary["failed_entries"],
            **({"removed": removed} if keep else {}),  # [1.11 D3/H3]
        }
    await retention.after_commit(rt, [device_id], [s.id for s in deleted])
    if rt.scheduler:
        for s in created:
            await rt.scheduler.upsert(s.id)
        for i in resumed:
            await rt.scheduler.upsert(i)
        for i in paused:
            rt.scheduler.remove(i)
    if created or paused or resumed or removed:
        rt.config_changed("device", device_id, "updated")
    if events:
        events_svc.published(rt, events)
    return result


async def _removals(
    session: Any,
    rule: Any,
    plan: Any,
    d: Diff,
    sensors: list[Sensor],
    template_id: str,
    keep: int,
    now: datetime,
    candidates: set[int],
) -> tuple[list[dict[str, Any]], list[Sensor]]:
    """[1.11 D3/H3] The rule's objects this sync removes (gone past `keep_days` and confirmed
    gone by this walk: their column read in full without them), and our sensors of them (the
    template's, locked with the roots). Objects first: `[{key, name, sensor_id}]`."""
    from netmon.links.discovery import retention, store
    from netmon.models.links import DiscoveredObject

    found = _found(plan, d.known_now)
    by_id = {s.id: s for s in sensors}
    mine = origin(template_id)
    removed: list[dict[str, Any]] = []
    deleted: list[Sensor] = []
    rows = await session.execute(
        select(DiscoveredObject).where(DiscoveredObject.rule_id == rule.id)
    )
    for o in rows.scalars():
        k = store.key_tuple(o.key)
        if not retention.removable(o, keep, now) or found(k) is not False:
            continue
        s = by_id.get(o.sensor_id) if o.sensor_id is not None else None
        if s is not None and (s.id not in candidates or s.origin != mine):
            if s.id not in candidates:
                continue  # not locked with the roots: a later sync
            s = None  # not the template's sensor: kept
        removed.append({"key": list(k), "name": o.label, "sensor_id": s.id if s else None})
        if s is not None:
            deleted.append(s)
    return removed, deleted


async def set_enabled(
    rt: Any, device_id: int, template_id: str, enabled: bool, ignored: list[Any] | None
) -> None:
    async with rt.sessionmaker() as session:
        row = await session.get(DeviceTemplateSync, (device_id, template_id), with_for_update=True)
        if row is None:
            row = DeviceTemplateSync(device_id=device_id, template_id=template_id, known=[],
                                     ignored=[], enabled=enabled)  # fmt: skip
            session.add(row)
        row.enabled = enabled
        if ignored is not None:
            row.ignored = [key_json(key_of(k)) for k in ignored]
        rule = await _rule(session, device_id, template_id, row)
        if rule is not None:  # [1.11 stage C] the rule and its objects, beside the 1.10 row
            from netmon.links.discovery import store

            known, was_ignored = await store.lists(session, rule.id)
            now_ignored = {key_of(k) for k in row.ignored or []}
            if now_ignored != was_ignored:
                await store.reconcile(session, rule.id, known, now_ignored, datetime.now(UTC))
            rule.auto_add = "rules" if enabled else "off"
        await session.commit()


async def acknowledge(rt: Any, device_id: int, template_id: str) -> int:
    """Clear the "new" marks of the template's sensors on the device."""
    n = 0
    async with rt.sessionmaker() as session:
        for s in await _sensors(session, device_id):
            if s.origin == origin(template_id) and (s.state or {}).get(NEW_FLAG):
                state = dict(s.state)
                state.pop(NEW_FLAG, None)
                s.state = state
                n += 1
        await session.commit()
    if n:
        rt.config_changed("device", device_id, "updated")
    return n


async def applied_templates(session: Any, device_id: int) -> list[str]:
    """Templates the device's sensors came from (`origin = template:<id>`)."""
    rows = (
        await session.execute(
            text(
                "SELECT DISTINCT substr(origin, 10) FROM sensors WHERE device_id = :d "
                "AND origin LIKE 'template:%' ORDER BY 1"
            ),
            {"d": device_id},
        )
    ).scalars()
    return [str(r) for r in rows]


# [1.11 stage C] the pairs due: from their rule (on, last sync), and the 1.10 rows that have no
# rule (a pair whose rule cannot exist) as in 1.10; the same order and page as 1.10
DUE_SQL = """
SELECT device_id, template_id FROM (
    SELECT b.device_id, b.template_id, r.last_sync_at
    FROM discovery_rules r JOIN template_bindings b ON b.id = r.link_id AND b.schema = 1
    JOIN devices d ON d.id = b.device_id
    WHERE r.kind = 'snmp_table' AND r.legacy_source = 'template_sync' AND r.auto_add = 'rules'
      AND d.enabled AND (r.last_sync_at IS NULL OR r.last_sync_at <= :t)
    UNION ALL
    SELECT s.device_id, s.template_id, s.last_sync_at FROM device_template_sync s
    JOIN devices d ON d.id = s.device_id
    WHERE s.enabled AND d.enabled AND (s.last_sync_at IS NULL OR s.last_sync_at <= :t)
      AND NOT EXISTS (
          SELECT 1 FROM template_bindings b JOIN discovery_rules r ON r.link_id = b.id
          WHERE b.device_id = s.device_id AND b.template_id = s.template_id AND b.schema = 1
            AND b.instance_key = '' AND r.item_key = 'snmp_table')
) x ORDER BY last_sync_at NULLS FIRST, device_id, template_id LIMIT 50
"""


async def due(session: Any, now: datetime, interval_min: int) -> list[tuple[int, str]]:
    rows = (
        await session.execute(text(DUE_SQL), {"t": now - timedelta(minutes=interval_min)})
    ).all()
    return [(int(r[0]), str(r[1])) for r in rows]


class TemplateSyncRunner:
    """Runtime component: every TICK_S, the (device, template) pairs due by
    `template_sync_interval_min`, one at a time. No feature of its own (a pair syncs only once a
    user turned it on)."""

    features: tuple[str, ...] = ()

    def __init__(self, rt: Any) -> None:
        self.rt = rt
        self._task: Any = None

    async def start(self, snapshot: dict[str, bool]) -> None:
        import asyncio

        self._task = asyncio.create_task(self._loop())

    async def feature_changed(self, name: str, on: bool) -> None:
        return None

    async def stop(self) -> None:
        import asyncio
        import contextlib

        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task
            self._task = None

    async def tick(self) -> int:
        async with self.rt.sessionmaker() as session:
            interval = await _setting(session, "template_sync_interval_min")
            pairs = await due(session, datetime.now(UTC), interval)
        for device_id, template_id in pairs:
            try:
                await run(self.rt, device_id, template_id)
            except Exception as exc:  # noqa: BLE001 - one pair never stops the others
                log.warning("template sync %s on device %s failed: %s", template_id, device_id,
                            type(exc).__name__)  # fmt: skip
                async with self.rt.sessionmaker() as session:
                    row = await session.get(DeviceTemplateSync, (device_id, template_id))
                    if row is not None:
                        row.last_sync_at = datetime.now(UTC)
                        row.last_result = {"at": row.last_sync_at.isoformat(),
                                           "error": type(exc).__name__}  # fmt: skip
                    from netmon.links.discovery import store

                    rule = await store.sync_rule(session, device_id, template_id)
                    if rule is not None:  # [1.11 stage C] the rule beside the 1.10 row
                        at = datetime.now(UTC)
                        rule.last_sync_at = row.last_sync_at if row is not None else at
                        rule.last_result = (
                            row.last_result
                            if row is not None
                            else {"at": at.isoformat(), "error": type(exc).__name__}
                        )
                    await session.commit()
        # [1.11 stage C] then the interface discovery rules due (the same interval setting)
        from netmon.links.discovery import runner

        return len(pairs) + await runner.tick(self.rt, interval)

    async def _loop(self) -> None:
        import asyncio

        while True:
            await asyncio.sleep(TICK_S)
            try:
                await self.tick()
            except Exception:  # noqa: BLE001
                log.exception("template sync tick failed")
