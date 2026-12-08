"""[infra-F0] F0-05 database side of instance sets, called by the collector's batch writer
(`collector/writer.py` `apply_batch`) inside its transaction — collection code never writes
instance rows itself, and the writer's back-pressure / retry / `write_failures` apply.

Per batch (all statements are per batch or per synced set, never per row):
- one SELECT of the bindings, one of their sets, one of the instances of the sets fed by the
  batch's `ok` results;
- the attribute refresh of every such set (`attrs.refresh_plan`) → **one** `UPDATE … FROM
  unnest(…)` for the whole batch (arrays, so the statement has the same five parameters for 5
  or 5 000 rows); `infra_attr_change` events;
- for each set whose sync is due (`last_sync_at` NULL — bind / "sync now" — or older than
  `sync_interval_s`, or no instance stored yet while the answer has instances):
  `sync.plan_sync`, then one `INSERT … SELECT FROM unnest(…)` of the new
  rows, the instance sensors (ORM bulk insert, batched by SQLAlchemy), one UPDATE linking them,
  one UPDATE of the missing rows, the set row, ≤ 1 `infra_sync` event, ≤ 1 audit row (actor
  `system`, `infra_set.sync`).

On a graceful stop (`flush_episodes`, from `ResultWriter.stop(final=True)`, IT-X24) the
closing events of open `track: event` collapse episodes that suppressed a change (IT-X15).

It returns what the writer needs for the targets of the same batch: per result item, the
instances of each set (rows for rollups: the classified rows with `key`, `label`, the
attributes and, filled in by the writer, `channel.<key>`), and the missing instances' status
(`missing_policy`)."""

from __future__ import annotations

import asyncio
import json
import logging
import weakref
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import select, text

from netmon.infra.sets import sync as sync_plan
from netmon.infra.sets.attrs import (
    AttrTracker,
    RowUpdate,
    StoredInstance,
    attributes_of,
    refresh_plan,
)
from netmon.infra.sets.plan import Classified, classify

log = logging.getLogger("netmon.infra.sets")

SETTING_DEFAULTS = {  # data-model § [infra-F0] Settings keys (registered by IT-X6)
    "infra_set_max_instances": 500,
    "infra_instance_event_threshold": 5,
}
FRAME_DEBOUNCE_S = 5.0  # api.md: `infra.instances` "debounced ≥ 5 s per binding"
PAUSED_FLAG = "infra_missing_paused"  # sensor.state: paused by `pause_after_days`

_TRACKERS: weakref.WeakKeyDictionary[Any, AttrTracker] = weakref.WeakKeyDictionary()
_NOTIFIERS: weakref.WeakKeyDictionary[Any, Notifier] = weakref.WeakKeyDictionary()
# QA D5: binding id -> (when "sync now" was asked, the binding's created_at); a forced sync
# only consumes a result whose job started after the request (a job in flight at the request
# may hold rows from before it). Read only while the set's `last_sync_at` is NULL; an entry of
# an earlier binding with the same id (created_at differs) is ignored.
_FORCED: weakref.WeakKeyDictionary[Any, dict[int, tuple[datetime, Any]]] = (
    weakref.WeakKeyDictionary()
)


def force_sync(rt: Any, binding_id: int, at: datetime, created_at: Any) -> None:
    """ "Sync now" (`POST /api/bindings/{id}/sync`) at `at`."""
    forced = _FORCED.get(rt)
    if forced is None:
        forced = _FORCED[rt] = {}
    forced[binding_id] = (at, created_at)


def _started(result: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(str(result.started_at).replace("Z", "+00:00"))
    except ValueError:
        return None


def tracker_for(rt: Any) -> AttrTracker:
    t = _TRACKERS.get(rt)
    if t is None:
        t = _TRACKERS[rt] = AttrTracker()
    return t


async def setting(session: Any, key: str) -> int:
    """A registered [infra-F0] limit (IT-X6) read through the settings service; the
    documented default if the key is unknown to it."""
    from netmon.services import settings as settings_svc

    try:
        return int(await settings_svc.get(session, key))
    except KeyError:
        return SETTING_DEFAULTS[key]


def effective_rules(row: Any, spec: Mapping[str, Any]) -> tuple[Any, Any]:
    """(auto_add rule lists, exclude rules): the user's (set row) or else the template's."""
    adds = row.rules if row.rules is not None else spec.get("auto_add")
    excl = row.exclude if row.exclude is not None else spec.get("exclude")
    return adds, excl


# ------------------------------------------------------------------ the `infra.instances` frame
class Notifier:
    """`infra.instances` frames, at most one per binding per 5 s (changes in between are summed
    and sent when the 5 s are over)."""

    def __init__(self, hub: Any) -> None:
        self.hub = hub
        self.last: dict[int, float] = {}
        self.pending: dict[tuple[int, str], dict[str, int]] = {}
        self.timers: dict[int, asyncio.TimerHandle] = {}

    def add(self, binding_id: int, set_key: str, added: int, removed: int, changed: int) -> None:
        if not (added or removed or changed):
            return
        p = self.pending.setdefault((binding_id, set_key), {"added": 0, "removed": 0, "changed": 0})
        p["added"] += added
        p["removed"] += removed
        p["changed"] += changed
        loop = asyncio.get_running_loop()
        wait = self.last.get(binding_id, -1e18) + FRAME_DEBOUNCE_S - loop.time()
        if wait <= 0:
            self.flush(binding_id)
        elif binding_id not in self.timers:
            self.timers[binding_id] = loop.call_later(wait, self.flush, binding_id)

    def flush(self, binding_id: int) -> None:
        self.timers.pop(binding_id, None)
        self.last[binding_id] = asyncio.get_running_loop().time()
        for key in [k for k in self.pending if k[0] == binding_id]:
            counts = self.pending.pop(key)
            self.hub.broadcast(
                "infra.instances", {"binding_id": binding_id, "set_key": key[1], **counts}
            )


def notifier_for(rt: Any) -> Notifier:
    n = _NOTIFIERS.get(rt)
    if n is None:
        n = _NOTIFIERS[rt] = Notifier(rt.hub)
    return n


# ------------------------------------------------------------------ outcome for the writer
@dataclass
class SetView:
    """One set as fed by one result item."""

    set_id: int
    rows: list[dict[str, Any]]  # the instances (classified), for rollups
    missing: dict[str, tuple[str, str]]  # instance key -> (status, message)


@dataclass
class Outcome:
    items: dict[int, dict[tuple[int, str], SetView]] = field(default_factory=dict)  # id(item)
    events: list[Any] = field(default_factory=list)  # to publish after commit
    frames: list[tuple[int, str, int, int, int]] = field(default_factory=list)
    replan: set[int] = field(default_factory=set)  # bindings whose sensors changed

    def for_item(self, item: Any) -> dict[tuple[int, str], SetView]:
        return self.items.get(id(item), {})


def _attrs(st: Mapping[str, StoredInstance], spec: Mapping[str, Any], c: Classified) -> dict:
    """The attributes the instance sensors and rollups read: the values observed now. [infra-S3]
    S3-Q1 ruling (lead 2026-12-04): a `track: event` attribute's confirmation delays only its
    stored value / history and the change event (`attrs.refresh_plan`), never the status — a
    stopped service is down at the first collection after it; flapping is the sensors'
    down-after-N-checks settings. (`st` is kept for the call sites; unused.)"""
    del st
    return attributes_of(spec, c.row)


def rollup_row(c: Classified, attributes: Mapping[str, Any]) -> dict[str, Any]:
    return {**c.row, **attributes, "key": c.key, "label": c.label}


# ------------------------------------------------------------------ SQL
_UPDATE_ROWS = """
UPDATE infra_instances AS i
SET label = v.label, attributes = CAST(v.attrs AS jsonb), present = true, missing_since = NULL,
    last_seen = v.last_seen
FROM unnest(CAST(:ids AS bigint[]), CAST(:labels AS text[]), CAST(:attrs AS text[]),
            CAST(:seen AS timestamptz[])) AS v(id, label, attrs, last_seen)
WHERE i.id = v.id
"""
_INSERT_ROWS = """
INSERT INTO infra_instances (set_id, key, label, attributes, present, first_seen, last_seen)
SELECT :set_id, v.key, v.label, CAST(v.attrs AS jsonb), true, :now, :now
FROM unnest(CAST(:keys AS text[]), CAST(:labels AS text[]), CAST(:attrs AS text[]))
     AS v(key, label, attrs)
ON CONFLICT (set_id, key) DO NOTHING
RETURNING id, key
"""
_LINK_SENSORS = """
UPDATE infra_instances AS i SET sensor_id = v.sensor_id
FROM unnest(CAST(:ids AS bigint[]), CAST(:sids AS integer[])) AS v(id, sensor_id)
WHERE i.id = v.id
"""
_MARK_MISSING = """
UPDATE infra_instances SET present = false, missing_since = :now
WHERE id = ANY(CAST(:ids AS bigint[])) AND present
"""
# [infra-S2] `purge_missing`: rows without a sensor, missing past the retention (one statement)
_PURGE = """
DELETE FROM infra_instances WHERE id = ANY(CAST(:ids AS bigint[])) AND sensor_id IS NULL
AND NOT present
"""


def _dumps(d: Mapping[str, Any]) -> str:
    return json.dumps(d, ensure_ascii=False, separators=(",", ":"))


def _stored(r: Any) -> StoredInstance:
    return StoredInstance(
        id=r.id,
        key=r.key,
        label=r.label,
        attributes=dict(r.attributes or {}),
        present=r.present,
        last_seen=r.last_seen,
        missing_since=r.missing_since,
        monitor=r.monitor,
        sensor_id=r.sensor_id,
        first_seen=r.first_seen,
    )


# ------------------------------------------------------------------ instance sensors
def build_instance_sensor(
    binding: Any,
    snap: Mapping[str, Any],
    spec: Mapping[str, Any],
    key: str,
    label: str,
    lang: str,
    device_enabled: bool,
) -> Any:
    """An instance sensor (data-model § Sensor types: `config.set` + `config.instance`)."""
    from netmon.infra.bindings import resolve
    from netmon.infra.bindings.service import _channels
    from netmon.models import Sensor

    q = resolve.query_of(snap, spec["query"]) or {}
    source = str(q.get("source") or snap["template"]["requires"]["source"])
    return Sensor(
        device_id=binding.device_id,
        name=sync_plan.sensor_name(spec, label, lang),
        type=resolve.sensor_type_for(source),
        config={
            "binding_id": binding.id,
            "query": spec["query"],
            "sensor": None,
            "set": spec["id"],
            "instance": key,
            "rollup": None,
        },
        interval_s=int(q.get("interval_s") or 300),
        enabled=True,
        status="unknown" if device_enabled else "paused",
        status_message="",
        state={},
        sort_order=0,
        channels=_channels((spec.get("sensor") or {}).get("channels") or []),
        origin=f"template:{snap['template']['id']}",
    )


async def _languages(session: Any, user_ids: set[int]) -> dict[int, str]:
    from netmon.models import User

    if not user_ids:
        return {}
    rows = await session.execute(select(User.id, User.language).where(User.id.in_(user_ids)))
    return {uid: (lang if lang in ("en", "he") else "en") for uid, lang in rows}


# ------------------------------------------------------------------ the batch
async def process(
    session: Any, rt: Any, batch: list[Any], *, devices: Mapping[int, Any]
) -> Outcome:
    """Attribute refresh and due syncs for the sets fed by `batch` (see the module docstring)."""
    from netmon.infra.collector.writer import _checked_at
    from netmon.models.infra import InfraInstance, InfraInstanceSet, TemplateBinding

    out = Outcome()
    fed: list[tuple[Any, Any]] = [
        (item, qr)
        for item in batch
        for qr in item.result.results
        if qr.binding_id > 0 and qr.status == "ok"
    ]
    if not fed:
        return out
    bids = sorted({qr.binding_id for _, qr in fed})
    bindings = {
        b.id: b
        for b in (
            await session.execute(select(TemplateBinding).where(TemplateBinding.id.in_(bids)))
        ).scalars()
    }
    set_rows = list(
        (
            await session.execute(
                select(InfraInstanceSet)
                .where(InfraInstanceSet.binding_id.in_(bids))
                .order_by(InfraInstanceSet.id)
                .with_for_update()
            )
        ).scalars()
    )
    by_query: dict[tuple[int, str], list[tuple[Any, dict[str, Any]]]] = {}
    for sr in set_rows:
        b = bindings.get(sr.binding_id)
        if b is None:
            continue
        spec = next(
            (s for s in b.resolved.get("instance_sets") or [] if s["id"] == sr.set_key), None
        )
        if spec is not None:
            by_query.setdefault((b.id, spec["query"]), []).append((sr, spec))
    used = {sr.id for (item, qr) in fed for sr, _ in by_query.get((qr.binding_id, qr.query_id), [])}
    if not used:
        return out
    stored: dict[int, dict[str, StoredInstance]] = {sid: {} for sid in used}
    for r in (
        await session.execute(select(InfraInstance).where(InfraInstance.set_id.in_(used)))
    ).scalars():
        stored[r.set_id][r.key] = _stored(r)
    tracker = tracker_for(rt)
    # [win-preview] a `label_alt` label is in the binding creator's language (as its sensor names)
    label_langs = (
        await _languages(session, {b.created_by for b in bindings.values() if b.created_by})
        if any(spec.get("label_alt") for v in by_query.values() for _sr, spec in v)
        else {}
    )
    updates: dict[int, RowUpdate] = {}
    attr_events: list[tuple[Any, Any]] = []  # (AttrEvent, binding)
    renames: list[tuple[Any, Mapping[str, Any], RowUpdate]] = []
    reappeared: list[int] = []
    due_syncs: list[tuple[Any, dict[str, Any], Any, datetime]] = []
    synced: set[int] = set()
    for item, qr in fed:
        now = _checked_at(item.result)
        views = out.items.setdefault(id(item), {})
        for sr, spec in by_query.get((qr.binding_id, qr.query_id), []):
            b = bindings[sr.binding_id]
            adds, excl = effective_rules(sr, spec)
            lang = label_langs.get(b.created_by or 0, "en")
            _, kept = classify(spec, list(qr.rows), exclude=excl, auto_add=adds, lang=lang)
            st = stored[sr.id]
            ups, evs = refresh_plan(sr.id, spec, st, kept, now, sr.sync_interval_s, tracker)
            changed = 0
            for u in ups:
                updates[u.id] = u
                if u.old_label != u.label and u.sensor_id is not None:
                    renames.append((b, spec, u))
                if u.reappeared and u.sensor_id is not None:
                    reappeared.append(u.sensor_id)
                changed += int(u.changed)
            attr_events += [(e, b) for e in evs]
            last = sr.last_sync_at
            # a set with no instance stored syncs as soon as an answer has instances: an
            # empty first sync (no row yet, or a query that answered nothing) never holds the
            # first instances and their sensors back for `sync_interval_s` (owner: Exchange
            # server, "Volume C:" a sync later than the bind). Also heals such a set stored
            # before this rule, at its next collection (no migration).
            due = (
                last is None
                or (now - last).total_seconds() >= sr.sync_interval_s
                or (not st and bool(kept))
            )
            forced = _FORCED.get(rt) or {}
            entry = forced.get(sr.binding_id) if last is None else None
            if entry is not None and entry[1] == b.created_at:
                started = _started(item.result)
                if started is None or started < entry[0]:
                    due = False  # collected (at least partly) before "sync now": wait
            if due and sr.id not in synced:
                synced.add(sr.id)
                due_syncs.append((sr, spec, qr, now))
            elif changed:
                out.frames.append((b.id, sr.set_key, 0, 0, changed))
            views[(b.id, sr.set_key)] = SetView(
                sr.id,
                [rollup_row(c, _attrs(st, spec, c)) for c in kept],
                {},
            )
    if updates:
        ups = list(updates.values())
        await session.execute(
            text(_UPDATE_ROWS),
            {
                "ids": [u.id for u in ups],
                "labels": [u.label for u in ups],
                "attrs": [_dumps(u.attributes) for u in ups],
                "seen": [u.last_seen for u in ups],
            },
        )
    await _renames(session, renames)
    await _resume(session, rt, reappeared, devices, out)
    for ev, b in attr_events:
        dev = devices.get(b.device_id)
        out.events.append(
            await _add_event(session, "infra_attr_change", ev.message(), dev, ev.sensor_id)
        )
    if due_syncs:
        await _syncs(session, rt, due_syncs, bindings, stored, devices, out)
    # the missing instances' status for the writer (after the syncs marked them)
    for item, qr in fed:
        for sr, _spec in by_query.get((qr.binding_id, qr.query_id), []):
            view = out.items[id(item)].get((sr.binding_id, sr.set_key))
            if view is None:
                continue
            status = sync_plan.missing_status(sr.missing_policy)
            view.missing = {k: status for k, s in stored[sr.id].items() if not s.present}
    return out


async def _add_event(session: Any, kind: str, message: str, dev: Any, sensor_id: int | None) -> Any:
    from netmon.services import events as events_svc

    return await events_svc.add_event(
        session,
        kind,
        message[:4000],
        device_id=dev.id if dev is not None else None,
        device_name=dev.name if dev is not None else None,
        group_id=dev.group_id if dev is not None else None,
        sensor_id=sensor_id,
    )


async def _renames(session: Any, renames: list[tuple[Any, Mapping[str, Any], RowUpdate]]) -> None:
    """Rule 5: rename an instance sensor whose name is still the template's name for the old
    label (in either language: the user did not rename it)."""
    from netmon.models import Sensor

    if not renames:
        return
    sensors = {
        s.id: s
        for s in (
            await session.execute(
                select(Sensor).where(Sensor.id.in_([u.sensor_id for _, _, u in renames]))
            )
        ).scalars()
    }
    for _b, spec, u in renames:
        s = sensors.get(u.sensor_id)
        if s is None:
            continue
        for lang in ("en", "he"):
            if s.name == sync_plan.sensor_name(spec, u.old_label, lang):
                s.name = sync_plan.sensor_name(spec, u.label, lang)
                break


async def _resume(session: Any, rt: Any, sensor_ids: list[int], devices: Any, out: Outcome) -> None:
    """An instance that is back resumes the sensor `pause_after_days` paused (only that one: a
    sensor the user paused stays paused)."""
    from netmon.models import Device, Sensor
    from netmon.services.sensors import set_sensor_status

    if not sensor_ids:
        return
    rows = (await session.execute(select(Sensor).where(Sensor.id.in_(sensor_ids)))).scalars()
    for s in rows:
        if not (s.state or {}).get(PAUSED_FLAG):
            continue
        state = dict(s.state)
        state.pop(PAUSED_FLAG, None)
        s.state = state
        s.enabled = True
        dev = devices.get(s.device_id) or await session.get(Device, s.device_id)
        ev = await set_sensor_status(session, s, dev, "unknown", "Instance present again")
        if ev is not None:
            out.events.append(ev)
        cfg = s.config or {}
        if isinstance(cfg.get("binding_id"), int):
            out.replan.add(cfg["binding_id"])


async def _syncs(
    session: Any,
    rt: Any,
    due: list[tuple[Any, dict[str, Any], Any, datetime]],
    bindings: Mapping[int, Any],
    stored: dict[int, dict[str, StoredInstance]],
    devices: Mapping[int, Any],
    out: Outcome,
) -> None:
    from netmon.models import Device, Sensor
    from netmon.services import audit
    from netmon.services.sensors import set_sensor_status

    max_setting = await setting(session, "infra_set_max_instances")
    threshold = await setting(session, "infra_instance_event_threshold")
    creators = {bindings[sr.binding_id].created_by for sr, _, _, _ in due}
    langs = await _languages(session, {u for u in creators if u})
    sensor_ids = [
        s.sensor_id
        for sr, _, _, _ in due
        for s in stored[sr.id].values()
        if s.sensor_id and not s.present
    ]
    paused_sensors: dict[int, Any] = {}
    if sensor_ids:
        for s in (await session.execute(select(Sensor).where(Sensor.id.in_(sensor_ids)))).scalars():
            paused_sensors[s.id] = s
    ctx = audit.AuditCtx.system(rt)
    for sr, spec, qr, now in due:
        b = bindings[sr.binding_id]
        dev = devices.get(b.device_id) or await session.get(Device, b.device_id)
        st = stored[sr.id]
        adds, excl = effective_rules(sr, spec)
        prev = sr.last_sync_result or {}
        # [infra-S5] a `max` that follows a setting (owner item 20) is read at each sync
        from netmon.infra.collector import bounds as cb

        follows = cb.max_setting(spec)
        if follows is not None:
            want = await setting(session, follows)
            limit = cb.set_max(spec, {follows: want}, int(max_setting))[0]
            if sr.max_instances != limit:
                sr.max_instances = limit  # the set's API shows the value in force
        policy = sync_plan.SyncPolicy(
            has_sensor=spec.get("sensor") is not None,
            auto_add_on=sr.auto_add != "off",
            auto_add=adds,
            exclude=excl,
            max_instances=max(1, min(int(sr.max_instances), int(max_setting))),
            limit_setting=follows,
            missing_policy=sr.missing_policy,
            missing_days=int(sr.missing_days),
            event_threshold=int(threshold),
            was_capped=int(prev.get("capped") or 0) if sr.capped else 0,
            purge_after_days=(  # [infra-S2] S2-03 purge_missing (B1)
                int(await setting(session, "infra_inventory_removed_retention_days"))
                if spec.get("purge_missing")
                else None
            ),
        )
        plan = sync_plan.plan_sync(
            spec,
            st,
            list(qr.rows),
            policy,
            now,
            truncated=bool(qr.truncated),
            sensor_paused={sid: not s.enabled for sid, s in paused_sensors.items()},
            lang=langs.get(b.created_by or 0, "en"),  # [win-preview] `label_alt`
        )
        result = plan.result()
        if follows is not None and plan.capped:  # [infra-S5] the cap that bites names its setting
            result = {**result, "limit_setting": follows}
        if plan.whole_set_gone:
            if sr.last_sync_result != result:
                sr.last_sync_result = result
            continue  # retried at the next collection: last_sync_at stays
        lang = langs.get(b.created_by or 0, "en")
        new_ids: dict[str, int] = {}
        if plan.insert:
            rows = await session.execute(
                text(_INSERT_ROWS),
                {
                    "set_id": sr.id,
                    "now": now,
                    "keys": [n.key for n in plan.insert],
                    "labels": [n.label for n in plan.insert],
                    "attrs": [_dumps(n.attributes) for n in plan.insert],
                },
            )
            new_ids = {k: i for i, k in rows}
            for n in plan.insert:
                if n.key in new_ids:
                    st[n.key] = StoredInstance(
                        new_ids[n.key], n.key, n.label, n.attributes, True, now, first_seen=now
                    )
        by_id = {s.id: s for s in st.values()}
        to_monitor = [st[n.key] for n in plan.insert if n.sensor and n.key in st]
        to_monitor += [by_id[i] for i in plan.sensors_for if i in by_id]
        if to_monitor:
            sensors = [
                build_instance_sensor(b, b.resolved, spec, s.key, s.label, lang, dev.enabled)
                for s in to_monitor
            ]
            session.add_all(sensors)
            await session.flush()
            for s, sensor in zip(to_monitor, sensors, strict=True):
                s.sensor_id = sensor.id
            await session.execute(
                text(_LINK_SENSORS),
                {"ids": [s.id for s in to_monitor], "sids": [s.sensor_id for s in to_monitor]},
            )
            out.replan.add(b.id)
        if plan.missing:
            await session.execute(text(_MARK_MISSING), {"ids": plan.missing, "now": now})
            for s in st.values():
                if s.id in plan.missing:
                    s.present, s.missing_since = False, now
        if plan.purge:  # [infra-S2] S2-03 purge_missing (B1)
            await session.execute(text(_PURGE), {"ids": plan.purge})
            for k in [k for k, s in st.items() if s.id in plan.purge]:
                del st[k]
        for iid in plan.pause:
            inst = by_id.get(iid)
            sensor = paused_sensors.get(inst.sensor_id) if inst and inst.sensor_id else None
            if sensor is None or not sensor.enabled:
                continue
            sensor.enabled = False
            sensor.state = {**(sensor.state or {}), PAUSED_FLAG: True}
            ev = await set_sensor_status(
                session,
                sensor,
                dev,
                "paused",
                f"{sync_plan.MISSING_MESSAGE} for {sr.missing_days} days: paused",
            )
            if ev is not None:
                out.events.append(ev)
            out.replan.add(b.id)
        sr.last_sync_at = now
        sr.last_sync_result = result
        sr.capped = plan.capped > 0
        set_name = _name(spec)
        msg = sync_plan.sync_message(plan, policy, dev.name, set_name)
        if msg:
            out.events.append(await _add_event(session, "infra_sync", msg, dev, None))
        if plan.changed():
            await audit.record(
                session,
                ctx,
                "infra_set.sync",
                audit.entity("infra_set", sr.id, f"{set_name} on {dev.name}", device_id=dev.id),
                {
                    "set_id": [None, sr.id],
                    "added": [None, plan.added],
                    "sensors_added": [None, plan.sensors_added],
                    "removed": [None, len(plan.missing)],
                    "paused": [None, len(plan.pause)],
                    "capped": [None, plan.capped],
                    **({"purged": [None, len(plan.purge)]} if plan.purge else {}),
                },
                time=now,
            )
        out.frames.append((b.id, sr.set_key, plan.added, len(plan.missing), 0))


def _name(spec: Mapping[str, Any]) -> str:
    name = spec.get("name") or {}
    if isinstance(name, Mapping):
        return str(name.get("en") or name.get("he") or spec["id"])
    return str(name or spec["id"])


def after_commit(rt: Any, out: Outcome) -> None:
    """Frames and the collector's re-plan (new / paused / resumed instance sensors), after the
    writer committed."""
    n = notifier_for(rt)
    for bid, key, added, removed, changed in out.frames:
        n.add(bid, key, added, removed, changed)
    coll = getattr(rt, "infra_collector", None)
    if out.replan and coll is not None and getattr(coll, "running", False):
        task = asyncio.create_task(coll.reload())
        tasks = getattr(coll, "_tasks", None)
        if isinstance(tasks, set):
            tasks.add(task)
            task.add_done_callback(tasks.discard)


# ------------------------------------------------------------------ graceful stop (IT-X15)
_EPISODE_DEVICES = """
SELECT i.id, s.device_id FROM infra_instances i JOIN infra_instance_sets s ON s.id = i.set_id
WHERE i.id = ANY(:ids)
"""


async def flush_episodes(rt: Any) -> int:
    """Write the closing `infra_attr_change` event of every open collapse episode that
    suppressed a change (data-model § `infra_instances` "Correction (`track: event` across a
    restart)"). One transaction; returns the number of events written."""
    from netmon.models import Device
    from netmon.services import events as events_svc

    tracker = _TRACKERS.get(rt)
    closing = tracker.flush() if tracker is not None else []
    if not closing:
        return 0
    written = []
    async with rt.sessionmaker() as session:
        ids = sorted({e.instance_id for e in closing})
        dev_of = {
            r.id: r.device_id for r in await session.execute(text(_EPISODE_DEVICES), {"ids": ids})
        }
        devices = {
            d.id: d
            for d in (
                await session.execute(select(Device).where(Device.id.in_(set(dev_of.values()))))
            ).scalars()
        }
        for ev in closing:  # an instance removed meanwhile: the event without its device
            dev = devices.get(dev_of.get(ev.instance_id, -1))
            written.append(
                await _add_event(session, "infra_attr_change", ev.message(), dev, ev.sensor_id)
            )
        await session.commit()
    events_svc.published(rt, written)
    return len(written)
