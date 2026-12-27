"""[1.11 stage C] Interface discovery: a device template's `snmp_interfaces` entries kept in sync
(kind `snmp_interfaces`, new in 1.11, OFF until an admin creates the rule and turns it on).

One sync reads the device's interface table (read-only: the SNMP walks of the 1.10 interface
enumeration, `services.snmp_enum.enumerate_interfaces`) and compares it with the rule's objects
(one per ifIndex, key = the sensor's item key `["snmp_interface",N]`) and the link's interface
sensors:

- **first sync** (the one that turns the rule on): a baseline. Every interface present now is
  recorded; nothing is added (the interfaces the user chose at apply stay the choice).
- **new**: an interface first seen by a later sync, chosen by one of the template's
  `snmp_interfaces` entries (type / name filters, `oper_up_only`), without a sensor of the same
  interface on the device and not ignored -> a sensor exactly as the template creates it,
  linked, marked "new" (`template_sync_new`). At most `template_sync_max_new` per sync and never
  more interface sensors on the link than the largest `max` of the entries (a required key); the
  rest are listed as capped and stay unrecorded, so a later sync adds them when there is room.
  An interface recorded once (seen by a sync, chosen or not) is never added by itself later; an
  admin adds one with the object's `monitor = on`.
- **gone**: a linked interface sensor whose ifIndex the walk no longer answers -> paused with
  "No longer present on the device" (`template_sync_missing`), never deleted; resumed when the
  interface is back (only a sensor this sync paused).
- **renumbered** (`moved`): a recorded interface whose name the port at its ifIndex no longer
  answers, and that the device now answers at another ifIndex, is the same interface: its
  object takes the new key and its linked sensor is re-pointed (our `config.if_index` and
  `item_key`; the counters start a new baseline), stays enabled (resumed if this sync's rule had
  paused it), and is neither gone nor new. The rule is the poller's
  (`services.if_identity.target_index`: the port at the ifIndex keeps the interface when its
  ifName or ifDescr is the name; else the one interface answering it by ifName, else by
  ifDescr), and only when the name is carried by exactly one of the rule's objects and the new
  ifIndex is free (no other object or sensor of the device keeps it). Anything else stays
  ifIndex identity (a name changed at the same ifIndex is the same interface). A sensor the
  poller already re-pointed (it found its port by name first) is not moved again: only its
  object takes the new key (not listed as `moved`, the counters are not reset).
- Flood protection: a walk that fails, times out or answers no interface is a failed sync
  (`last_result.error = "no_answer"`): nothing is added, paused or resumed.
- One `infra_sync` event per sync with at least `template_sync_event_min` changes; every
  automatic change is audited with actor `system` (`discovery_rule.sync`)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select

from netmon.links.discovery import store
from netmon.models import Device, Sensor
from netmon.models.links import DiscoveredObject, DiscoveryRule

log = logging.getLogger("netmon.discovery")

NO_ANSWER = "no_answer"
TIMEOUT_S = 60.0


def entries(template: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    return [e for e in (template or {}).get("entries") or [] if e.get("kind") == "snmp_interfaces"]


def if_key(if_index: int) -> tuple[Any, ...]:
    return ("snmp_interface", int(if_index))


def chosen_by(entries_: Iterable[Mapping[str, Any]], item: Mapping[str, Any]) -> Any:
    """The first entry that chooses the interface (type / name filters, `oper_up_only`)."""
    from netmon.templates.selection import entry_passes

    for e in entries_:
        if not entry_passes(dict(e), dict(item)):
            continue
        if e.get("oper_up_only") and item.get("oper_status") != "up":
            continue
        return e
    return None


def link_limit(entries_: Iterable[Mapping[str, Any]]) -> int | None:
    """Interface sensors one link may have: the largest `max` when every entry has one."""
    maxes = [int(e.get("max") or 0) for e in entries_]
    return max(maxes) if maxes and all(m > 0 for m in maxes) else None


@dataclass
class Diff:
    present: int = 0
    new: list[dict[str, Any]] = field(default_factory=list)  # interfaces to add (item + entry)
    capped: list[dict[str, Any]] = field(default_factory=list)
    missing: list[Any] = field(default_factory=list)  # sensors to pause
    back: list[Any] = field(default_factory=list)  # sensors to resume
    # renumbered interfaces: {"from": old ifIndex, "to": new, "key": stored key text,
    # "sensor": the link's sensor or None}
    moved: list[dict[str, Any]] = field(default_factory=list)
    seen: dict[tuple[Any, ...], dict[str, Any]] = field(default_factory=dict)

    def repointed(self) -> list[dict[str, Any]]:
        return [m for m in self.moved if m["sensor"] is not None]

    def changes(self) -> int:
        return len(self.new) + len(self.missing) + len(self.back) + len(self.repointed())

    def summary(self) -> dict[str, Any]:
        def it(x: Mapping[str, Any]) -> dict[str, Any]:
            return {"name": _name(x["item"]), "key": list(if_key(x["item"]["if_index"]))}

        return {
            "present": self.present,
            "new": [it(x) for x in self.new],
            "capped": [it(x) for x in self.capped],
            "missing": [{"sensor_id": s.id, "name": s.name} for s in self.missing],
            "back": [{"sensor_id": s.id, "name": s.name} for s in self.back],
            "moved": [_moved(m) for m in self.repointed()],
        }


def _moved(m: Mapping[str, Any]) -> dict[str, Any]:
    s = m["sensor"]
    return {"sensor_id": s.id, "name": s.name, "from": m["from"], "to": m["to"]}


def _name(item: Mapping[str, Any]) -> str:
    return str(item.get("name") or item.get("descr") or f"Interface {item['if_index']}")[:128]


def _index_of(key_text_: str) -> int | None:
    from netmon.links.discovery.store import key_tuple

    try:
        k = key_tuple(key_text_)
        return int(k[1]) if len(k) == 2 and k[0] == "snmp_interface" else None
    except (TypeError, ValueError, IndexError):
        return None


def _object_name(o: Any, index: int) -> str | None:
    label = str(getattr(o, "label", "") or "")
    return None if not label or label == f"Interface {index}" else label


def _sensor_index(s: Any) -> int | None:
    try:
        return int((s.config or {}).get("if_index"))
    except (TypeError, ValueError):
        return None


def renumbered(
    items: list[dict[str, Any]], stored: Mapping[str, Any], sensors: Iterable[Any], link_id: int
) -> list[dict[str, Any]]:
    """Pure. The recorded interfaces the device now answers at another ifIndex (see the module
    docstring): every move is unambiguous, and its new ifIndex is free once the moves are made
    (a swap of two ports is two moves). `sensor`: the link's sensor to re-point (None: none,
    or the poller already did, `followed`)."""
    from netmon.services import if_identity

    names = {
        int(it["if_index"]): (str(it.get("name") or ""), str(it.get("descr") or "")) for it in items
    }
    by_index = {int(it["if_index"]): it for it in items}
    objs: dict[str, list[tuple[str, int]]] = {}
    for t, o in stored.items():
        idx = _index_of(t)
        n = None if idx is None else _object_name(o, idx)
        if n is not None:
            objs.setdefault(n, []).append((t, idx))
    sensors = list(sensors)
    mine: dict[int, Any] = {}
    for s in sensors:
        if s.link_id == link_id and s.type == "snmp_interface":
            i = _sensor_index(s)
            if i is not None:
                mine.setdefault(i, s)
    cand: dict[int, dict[str, Any]] = {}  # by old ifIndex
    for n, found in objs.items():
        if len(found) != 1:
            continue  # ambiguous: ifIndex identity
        (t, old) = found[0]
        new = if_identity.target_index({"if_index": old, "if_name": n}, names)
        if new is None or new == old:
            continue
        s = mine.get(old)
        if s is not None and if_identity.stored_name(s.config) not in ("", n.strip()):
            s = None  # [1.11] another port's sensor came to this ifIndex (a swap re-pointed)
        followed = None
        if s is None:
            # the poller re-pointed the sensor already (same rule): only the object moves
            f = mine.get(new)
            if f is not None and if_identity.stored_name(f.config) == n.strip():
                followed = f.id
        cand[old] = {"from": old, "to": new, "key": t, "sensor": s, "followed": followed,
                     "item": by_index[new]}  # fmt: skip
    stored_idx = {i for i in (_index_of(t) for t in stored) if i is not None}
    sensor_idx: dict[int, set[int]] = {}
    for s in sensors:
        if s.type == "snmp_interface":
            i = _sensor_index(s)
            if i is not None:
                sensor_idx.setdefault(i, set()).add(s.id)
    while True:
        leaving = set(cand)
        moving_ids = {m["sensor"].id for m in cand.values() if m["sensor"] is not None} | {
            m["followed"] for m in cand.values() if m["followed"] is not None
        }
        bad = [
            old
            for old, m in cand.items()
            if (m["to"] in stored_idx and m["to"] not in leaving)
            or (sensor_idx.get(m["to"], set()) - moving_ids)
        ]
        if not bad:
            break
        for old in bad:
            cand.pop(old)
    return sorted(cand.values(), key=lambda m: m["from"])


def diff(
    items: list[dict[str, Any]],
    template: Mapping[str, Any],
    stored: Mapping[str, Any],
    device_sensors: Iterable[Any],
    link_id: int,
    *,
    first: bool,
    max_new: int,
) -> Diff:
    """Pure. `stored`: the rule's objects by key text; `device_sensors`: every sensor of the
    device (an interface it already monitors is never added twice)."""
    from netmon.links.discovery.store import key_text
    from netmon.services.template_sync import MISSING_FLAG
    from netmon.templates.apply import identity

    ents = entries(template)
    out = Diff(present=len(items))
    out.seen = {if_key(it["if_index"]): it for it in items}
    sensors = list(device_sensors)
    out.moved = renumbered(items, stored, sensors, link_id)
    moved_to = {m["sensor"].id: m["to"] for m in out.moved if m["sensor"] is not None}
    # the keys and sensors as they are once the renumbered interfaces have moved
    keys_now = (set(stored) - {m["key"] for m in out.moved}) | {
        key_text(if_key(m["to"])) for m in out.moved
    }
    have = {
        if_key(moved_to[s.id]) if s.id in moved_to else identity(s.type, s.config or {})
        for s in sensors
    }
    mine = [s for s in sensors if s.link_id == link_id and s.type == "snmp_interface"]
    limit = link_limit(ents)
    room = None if limit is None else max(0, limit - len(mine))
    if not first:
        for k, it in sorted(out.seen.items(), key=lambda kv: kv[0][1]):
            if key_text(k) in keys_now or k in have:
                continue
            entry = chosen_by(ents, it)
            if entry is None:
                continue
            x = {"item": it, "entry": entry}
            if (max_new and len(out.new) >= max_new) or (room is not None and room <= 0):
                out.capped.append(x)
                continue
            out.new.append(x)
            if room is not None:
                room -= 1
    for s in mine:
        try:
            k = if_key(moved_to.get(s.id) or int((s.config or {}).get("if_index")))
        except (TypeError, ValueError):
            continue
        flagged = bool((s.state or {}).get(MISSING_FLAG))
        if k in out.seen:
            if flagged:
                out.back.append(s)
        elif not flagged and s.enabled:
            out.missing.append(s)
    return out


async def read(rt: Any, device_id: int) -> list[dict[str, Any]] | None:
    """The device's interfaces (read-only), or None when the walk failed or answered nothing."""
    from netmon.poller.snmp_client import SnmpError
    from netmon.services.sensors import effective_credentials
    from netmon.services.snmp_enum import enumerate_interfaces

    async with rt.sessionmaker() as session:
        device = await session.get(Device, device_id)
        if device is None:
            return None
        creds = await effective_credentials(session, device)
        host = device.host
    if not creds:
        return None
    try:
        sem = getattr(rt, "semaphore", None)
        if sem is not None:
            async with sem:
                items = await asyncio.wait_for(enumerate_interfaces(host, creds), TIMEOUT_S)
        else:
            items = await asyncio.wait_for(enumerate_interfaces(host, creds), TIMEOUT_S)
    except (TimeoutError, SnmpError):
        return None
    except Exception as exc:  # noqa: BLE001 - any read failure is a failed sync
        log.warning("interface discovery read on device %s failed: %s", device_id,
                    type(exc).__name__)  # fmt: skip
        return None
    return [it for it in items or [] if isinstance(it.get("if_index"), int)] or None


async def _context(session: Any, rule_id: int) -> tuple[DiscoveryRule, Any, dict[str, Any] | None]:
    from sqlalchemy import text

    from netmon.templates import registry

    rule = await session.get(DiscoveryRule, rule_id)
    if rule is None or rule.kind != store.KIND_INTERFACES:
        from netmon.api.errors import not_found

        raise not_found("Discovery rule")
    link = (
        await session.execute(
            text("SELECT id, device_id, template_id FROM template_bindings WHERE id = :l"),
            {"l": rule.link_id},
        )
    ).first()
    template = registry.current().by_id.get(str(link.template_id)) if link else None
    return rule, link, template


async def _objects(session: Any, rule_id: int) -> dict[str, DiscoveredObject]:
    rows = await session.execute(
        select(DiscoveredObject).where(DiscoveredObject.rule_id == rule_id)
    )
    return {o.key: o for o in rows.scalars()}


async def preview(rt: Any, rule_id: int) -> dict[str, Any]:
    """What a sync would do now (nothing is written)."""
    from netmon.services.template_sync import _sensors, _setting

    async with rt.sessionmaker() as session:
        rule, link, template = await _context(session, rule_id)
        device_id = int(link.device_id)
        first = rule.last_sync_at is None or rule.auto_add != "rules"
    items = await read(rt, device_id)
    if items is None:
        return {"rule_id": rule_id, "first": first, "error": NO_ANSWER, "present": 0,
                "new": [], "capped": [], "missing": [], "back": [], "moved": [],
                "due_for_removal": 0}  # fmt: skip
    from netmon.links.discovery import retention

    async with rt.sessionmaker() as session:
        stored = await _objects(session, rule_id)
        d = diff(items, template or {}, stored,
                 await _sensors(session, device_id), int(link.id), first=first,
                 max_new=await _setting(session, "template_sync_max_new"))  # fmt: skip
    keep = int(rule.keep_days or 0)
    at, moving = retention.now(), {m["key"] for m in d.moved}
    due = sum(
        1
        for t, o in stored.items()
        if t not in moving and store.key_tuple(t) not in d.seen and retention.removable(o, keep, at)
    )
    return {"rule_id": rule_id, "first": first, **d.summary(), "due_for_removal": due}


def _new_sensor(device: Device, x: Mapping[str, Any], template_id: str, sort: int,
                interval: int) -> Sensor:  # fmt: skip
    from netmon.poller.sensor_types import validate_channel_overrides, validate_config
    from netmon.services.sensors import build_channels
    from netmon.services.template_sync import NEW_FLAG, origin

    it, entry = x["item"], x["entry"]
    cfg = validate_config("snmp_interface", {"if_index": it["if_index"], "if_name": _name(it)})
    overrides = validate_channel_overrides("snmp_interface", entry.get("channels") or [])
    return Sensor(
        device_id=device.id,
        impact="critical",
        name=_name(it),
        type="snmp_interface",
        config=cfg,
        interval_s=int(entry.get("interval_s") or interval),
        enabled=True,
        status="unknown" if device.enabled else "paused",
        status_message="",
        state={NEW_FLAG: True},
        sort_order=sort,
        channels=build_channels("snmp_interface", overrides, cfg),
        origin=origin(template_id),
    )


# the counters of an interface sensor (poller state): another ifIndex starts a new baseline
COUNTER_STATE = ("t", "hc", "in_octets", "out_octets", "in_errors", "out_errors")


async def _move(session: Any, d: Diff, stored: dict[str, Any]) -> None:
    """The renumbered interfaces: each object takes its new key and its sensor the new ifIndex
    (only our config: nothing is written to the device). Two steps through a temporary key, so
    a swap of two ports never meets the unique keys halfway."""
    from netmon.links import keys
    from netmon.poller.sensor_types import validate_config

    if not d.moved:
        return
    objs = {m["from"]: stored.pop(m["key"]) for m in d.moved}
    for m in d.moved:
        objs[m["from"]].key = f'["snmp_interface_moving",{m["from"]}]'
        if m["sensor"] is not None:
            m["sensor"].item_key = f'["snmp_interface_moving",{m["sensor"].id}]'
    await session.flush()
    for m in d.moved:
        t = store.key_text(if_key(m["to"]))
        objs[m["from"]].key = t
        stored[t] = objs[m["from"]]
        s = m["sensor"]
        if s is None:
            continue
        s.config = validate_config("snmp_interface", {**(s.config or {}), "if_index": m["to"]})
        s.item_key = keys.schema1_item_key(s.type, s.config)
        s.state = {k: v for k, v in (s.state or {}).items() if k not in COUNTER_STATE}
    await session.flush()


async def run(rt: Any, rule_id: int, *, first: bool = False) -> dict[str, Any]:
    """One sync of an interface rule (see the module docstring). The walk is read before the
    device lock; the compare-and-write runs under it (as the keep-in-sync)."""
    from netmon.templates.apply import device_lock

    async with rt.sessionmaker() as session:
        _rule, link, _t = await _context(session, rule_id)
        device_id = int(link.device_id)
    items = await read(rt, device_id)
    async with device_lock(device_id):
        return await _write(rt, rule_id, items, first=first)


async def _write(
    rt: Any, rule_id: int, items: list[dict[str, Any]] | None, *, first: bool
) -> dict[str, Any]:
    from netmon.links.discovery import retention
    from netmon.links.schema1 import attach
    from netmon.services import audit
    from netmon.services import events as events_svc
    from netmon.services.sensors import lock_device_roots
    from netmon.services.template_sync import (
        BACK_MESSAGE,
        MISSING_FLAG,
        MISSING_MESSAGE,
        _sensors,
        _setting,
    )
    from netmon.services.template_sync import _name as template_name

    now = retention.now()
    created: list[Sensor] = []
    paused: list[int] = []
    resumed: list[int] = []
    events: list[Any] = []
    deleted: list[Sensor] = []
    async with rt.sessionmaker() as session:
        rule, link, template = await _context(session, rule_id)
        device = await session.get(Device, int(link.device_id))
        if device is None:
            from netmon.api.errors import not_found

            raise not_found("Device")
        # [D3/H3] the sensors keep_days may delete: their dependents are locked with the roots
        candidates = set(await retention.candidate_sensors(session, rule_id, now))
        await lock_device_roots(session, [device.id], dependents_of=candidates)
        rule = await session.get(
            DiscoveryRule, rule_id, with_for_update=True, populate_existing=True
        )
        if items is None or template is None:
            rule.last_sync_at = now
            rule.last_result = {"at": now.isoformat(), "error": NO_ANSWER}
            await session.commit()
            return {"rule_id": rule_id, "error": NO_ANSWER, "added": [], "missing": [],
                    "back": [], "capped": [], "moved": [], "removed": []}  # fmt: skip
        stored = await _objects(session, rule_id)
        sensors = await _sensors(session, device.id)
        max_new = await _setting(session, "template_sync_max_new")
        d = diff(items, template, stored, sensors, int(link.id), first=first, max_new=max_new)
        # [D3/H3] gone past keep_days (this walk answered the whole table without them)
        keep = int(rule.keep_days or 0) if rule.auto_add == "rules" else 0
        moving = {m["key"] for m in d.moved}
        removed = [
            t
            for t, o in stored.items()
            if t not in moving
            and store.key_tuple(t) not in d.seen
            and retention.removable(o, keep, now)
            and (o.sensor_id is None or o.sensor_id in candidates)
        ]
        by_id = {s.id: s for s in sensors}
        deleted = [
            by_id[stored[t].sensor_id]
            for t in removed
            if stored[t].sensor_id in by_id
            and by_id[stored[t].sensor_id].link_id == int(link.id)
            and by_id[stored[t].sensor_id].type == "snmp_interface"
            # [1.11 x 1.10] only a sensor still at the object's ifIndex: one that followed its
            # port by name (poller re-point) is not the gone interface's
            and _sensor_index(by_id[stored[t].sensor_id]) == _index_of(t)
        ]
        gone_ids = {s.id for s in deleted}
        await retention.lock_sensors(session, gone_ids)
        removed_out = [
            {"key": list(store.key_tuple(t)), "name": stored[t].label,
             "sensor_id": stored[t].sensor_id if stored[t].sensor_id in gone_ids else None}
            for t in removed
        ]  # fmt: skip
        d.missing = [s for s in d.missing if s.id not in gone_ids]
        d.back = [s for s in d.back if s.id not in gone_ids]
        sensors = [s for s in sensors if s.id not in gone_ids]
        sort = max((s.sort_order for s in sensors), default=-1) + 1
        interval = await _setting(session, "default_interval_s")
        await _move(session, d, stored)
        for x in d.new:
            s = _new_sensor(device, x, str(link.template_id), sort, interval)
            sort += 1
            session.add(s)
            created.append(s)
        if created:
            await session.flush()
            await attach(session, device.id, template, created)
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
        await session.flush()
        # the objects: every interface seen now (present), those no longer answered (gone)
        by_if = {}
        for s in [*sensors, *created]:
            if s.type == "snmp_interface":
                try:
                    by_if.setdefault(if_key(int((s.config or {}).get("if_index"))), s)
                except (TypeError, ValueError):
                    continue
        capped_keys = {store.key_text(if_key(x["item"]["if_index"])) for x in d.capped}
        for k, it in d.seen.items():
            t = store.key_text(k)
            o = stored.get(t)
            if o is None:
                if t in capped_keys:
                    continue  # not recorded: a later sync (or a raised cap) adds it
                o = DiscoveredObject(rule_id=rule_id, key=t, first_seen=now, last_seen=now,
                                     monitor="auto", attributes={})  # fmt: skip
                session.add(o)
                stored[t] = o
            o.label = _name(it)
            o.attributes = {"descr": str(it.get("descr") or "")[:256],
                            "type": it.get("type")}  # fmt: skip
            o.present, o.missing_since, o.last_seen = True, None, now
            s = by_if.get(k)
            o.sensor_id = s.id if s is not None else o.sensor_id
        claimed = {o.sensor_id for t, o in stored.items() if store.key_tuple(t) in d.seen}
        for t, o in stored.items():
            if store.key_tuple(t) not in d.seen and o.present:
                o.present, o.missing_since = False, now
            if store.key_tuple(t) not in d.seen and o.sensor_id is not None:
                if o.sensor_id in claimed:  # [1.11 x 1.10] its sensor follows a present port
                    o.sensor_id = None
        for t in removed:  # [D3/H3] the object, and our sensor of it (history kept)
            await session.delete(stored.pop(t))
        await retention.delete_sensors(session, rt, deleted)
        rule.last_sync_at = now
        rule.capped = bool(d.capped)
        rule.last_result = {"at": now.isoformat(), "added": len(created), "missing": len(paused),
                            "back": len(resumed), "capped": len(d.capped), "present": d.present,
                            "moved": len(d.repointed()),
                            **({"removed": len(removed)} if keep else {}),
                            **({"baseline": True} if first else {})}  # fmt: skip
        await session.flush()
        changes = d.changes()
        event_min = await _setting(session, "template_sync_event_min")
        tname = template_name(template, str(link.template_id))
        if changes and changes >= event_min and not first:
            parts = []
            if d.repointed():
                parts.append(f"{len(d.repointed())} renumbered by the device (same sensor, "
                             "new ifIndex)")  # fmt: skip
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
                    f"Interfaces of template {tname} on {device.name}: {', '.join(parts)}"[:4000],
                    device_id=device.id,
                    device_name=device.name,
                    group_id=device.group_id,
                )
            )
        if removed:  # [D3/H3] one event per sync that removed something
            events.append(
                await events_svc.add_event(
                    session,
                    "infra_sync",
                    retention.message(
                        store.KIND_INTERFACES, tname, device.name, len(removed), keep, len(deleted)
                    ),  # fmt: skip
                    device_id=device.id,
                    device_name=device.name,
                    group_id=device.group_id,
                )
            )
        if changes or removed:
            repointed = [f"#{m['sensor'].id} ifIndex {m['from']} -> {m['to']}"
                         for m in d.repointed()]  # fmt: skip
            gone_out = (
                {"removed": [None, [f"{x['name']} (#{x['sensor_id']})" if x["sensor_id"]
                                    else str(x["name"]) for x in removed_out]]}
                if removed
                else {}
            )  # fmt: skip
            await audit.record(
                session,
                audit.AuditCtx.system(rt),
                "discovery_rule.sync",
                audit.entity(
                    "discovery_rule",
                    rule.id,
                    f"{tname} interfaces on {device.name}",
                    device_id=device.id,
                ),  # fmt: skip
                {
                    "kind": [None, store.KIND_INTERFACES],
                    "added": [None, [f"{s.name} (#{s.id})" for s in created]],
                    "paused": [None, paused],
                    "resumed": [None, resumed],
                    "capped": [None, len(d.capped)],
                    "repointed": [None, repointed],
                    **gone_out,
                },
            )
        summary = d.summary()
        await session.commit()
        result = {
            "rule_id": rule_id,
            "added": [{"sensor_id": s.id, "name": s.name} for s in created],
            "missing": [{"sensor_id": i} for i in paused],
            "back": [{"sensor_id": i} for i in resumed],
            "capped": summary["capped"],
            "moved": summary["moved"],
            "present": d.present,
            "removed": removed_out,
        }
    await retention.after_commit(rt, [device.id], [s.id for s in deleted])
    if rt.scheduler:
        for s in created:
            await rt.scheduler.upsert(s.id)
        for i in resumed:
            await rt.scheduler.upsert(i)
        for m in d.repointed():
            await rt.scheduler.upsert(m["sensor"].id)
        for i in paused:
            rt.scheduler.remove(i)
    if created or paused or resumed or d.repointed() or removed:
        rt.config_changed("device", device.id, "updated")
    if events:
        events_svc.published(rt, events)
    return result
