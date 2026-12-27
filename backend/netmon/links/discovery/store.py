"""[1.11 stage C] The records of discovery rules and their objects.

- `rule_of_link` / `sync_rule`: the rule of a link (by kind), the ש5 rule of (device, template).
- `ensure_sync_rule`: the `snmp_table` rule of a (device, template) kept in sync, created on the
  device's link of the template the first time it is needed (the link too, as an apply does),
  seeded from the 1.10 row (`known`, `ignored`, on/off, last result).
- `lists`: the two lists the keep-in-sync needs, read from the rule's objects: `known` (every key
  a sync has seen or created: never re-added) and `ignored` (never added).
- `reconcile`: write the objects so that they carry exactly those two lists, with what the last
  sync saw (present, gone since, the sensor, the label).

An object's `attributes.known` marks a `known` key; `monitor = 'ignored'` an ignored one; the
objects of a rule are exactly the keys of both lists. Nothing here reads a monitored system."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, select, text

from netmon.links import keys
from netmon.models.links import DiscoveredObject, DiscoveryRule

KIND_TABLE = "snmp_table"
KIND_INTERFACES = "snmp_interfaces"
KIND_SET = "instance_set"
SNMP_KINDS = (KIND_TABLE, KIND_INTERFACES)
# the item key of the one rule of each SNMP kind on a schema-1 link
ITEM_KEY = {KIND_TABLE: "snmp_table", KIND_INTERFACES: "snmp_interfaces"}
LEGACY_SYNC = "template_sync"


def key_text(key: Iterable[Any]) -> str:
    return keys.schema1_key_text(list(key))


def key_tuple(text_: str) -> tuple[Any, ...]:
    v = json.loads(text_)
    return tuple(v) if isinstance(v, list) else (v,)


async def rule_of_link(session: Any, link_id: int, kind: str) -> DiscoveryRule | None:
    return (
        await session.execute(
            select(DiscoveryRule).where(
                DiscoveryRule.link_id == link_id, DiscoveryRule.item_key == ITEM_KEY[kind]
            )
        )
    ).scalar_one_or_none()


async def link_of(session: Any, device_id: int, template_id: str) -> int | None:
    """The schema-1 link of (device, template), or None."""
    v = (
        await session.execute(
            text(
                "SELECT id FROM template_bindings WHERE device_id = :d AND template_id = :t "
                "AND instance_key = '' AND schema = 1"
            ),
            {"d": device_id, "t": template_id},
        )
    ).scalar()
    return None if v is None else int(v)


async def sync_rule(
    session: Any, device_id: int, template_id: str, *, lock: bool = False
) -> DiscoveryRule | None:
    link_id = await link_of(session, device_id, template_id)
    if link_id is None:
        return None
    stmt = select(DiscoveryRule).where(
        DiscoveryRule.link_id == link_id, DiscoveryRule.item_key == ITEM_KEY[KIND_TABLE]
    )
    if lock:
        stmt = stmt.with_for_update()
    return (await session.execute(stmt)).scalar_one_or_none()


async def ensure_sync_rule(
    session: Any, device_id: int, template: Mapping[str, Any] | None, legacy: Any
) -> DiscoveryRule | None:
    """The rule of (device, template) for the keep-in-sync, created (with the device's link of
    the template, as an apply creates it) and seeded from the 1.10 row `legacy` when missing.
    None when the template is unknown or its id is taken by a service-template binding on the
    device (the 1.10 row alone is then the record, exactly as in 1.10)."""
    if template is None:
        return None
    from netmon.links.schema1 import ensure_link

    link_id = await ensure_link(session, device_id, dict(template))
    if link_id is None:
        return None
    stmt = (
        select(DiscoveryRule)
        .where(DiscoveryRule.link_id == link_id, DiscoveryRule.item_key == ITEM_KEY[KIND_TABLE])
        .with_for_update()
    )
    rule = (await session.execute(stmt)).scalar_one_or_none()
    if rule is not None:
        return rule
    rule = DiscoveryRule(
        link_id=link_id,
        item_key=ITEM_KEY[KIND_TABLE],
        kind=KIND_TABLE,
        auto_add="rules" if legacy is not None and legacy.enabled else "off",
        keep_days=0,
        missing_policy="pause",
        last_sync_at=getattr(legacy, "last_sync_at", None),
        last_result=getattr(legacy, "last_result", None),
        legacy_source=LEGACY_SYNC,
    )
    session.add(rule)
    await session.flush()
    if legacy is not None:
        from netmon.services.template_sync import KEYS_MARK, key_of

        # [1.10.0] the row-keys mark of the 1.10 row is no object (it stays on the 1.10 row)
        known = {key_of(k) for k in legacy.known or []} - {KEYS_MARK}
        ignored = {key_of(k) for k in legacy.ignored or []} - {KEYS_MARK}
        seen = legacy.last_sync_at or legacy.created_at or datetime.now(UTC)
        await reconcile(session, rule.id, known, ignored, seen)
    return rule


async def lists(session: Any, rule_id: int) -> tuple[set[tuple[Any, ...]], set[tuple[Any, ...]]]:
    """(known, ignored) of a keep-in-sync rule, from its objects (never the 1.10 row-keys mark)."""
    from netmon.services.template_sync import KEYS_MARK

    known: set[tuple[Any, ...]] = set()
    ignored: set[tuple[Any, ...]] = set()
    rows = await session.execute(
        select(DiscoveredObject.key, DiscoveredObject.attributes, DiscoveredObject.monitor).where(
            DiscoveredObject.rule_id == rule_id
        )
    )
    for key, attrs, monitor in rows:
        k = key_tuple(key)
        if (attrs or {}).get("known"):
            known.add(k)
        if monitor == "ignored":
            ignored.add(k)
    known.discard(KEYS_MARK)
    ignored.discard(KEYS_MARK)
    return known, ignored


async def rename_keys(
    session: Any, rule_id: int, renamed: Mapping[tuple[Any, ...], tuple[Any, ...]]
) -> None:
    """[1.10.0 in 1.11] The objects of index keys of an earlier version take the rows' label
    keys (once, with the 1.10 `known` / `ignored`), keeping what they carry (first seen, gone
    since, sensor, choice). An object whose new key is already an object is merged into it."""
    if not renamed:
        return
    stored = {
        o.key: o
        for o in (
            await session.execute(
                select(DiscoveredObject).where(DiscoveredObject.rule_id == rule_id)
            )
        ).scalars()
    }
    for old, new in sorted(renamed.items(), key=repr):
        o = stored.pop(key_text(old), None)
        if o is None:
            continue
        t = key_text(new)
        if t in stored:  # two index keys of one row (or already renamed): one object
            await session.delete(o)
            continue
        if o.label == key_text(old)[:256]:
            o.label = t[:256]
        o.key = t
        stored[t] = o
    await session.flush()


async def reconcile(
    session: Any,
    rule_id: int,
    known: set[tuple[Any, ...]],
    ignored: set[tuple[Any, ...]],
    now: datetime,
    *,
    found: Callable[[tuple[Any, ...]], bool | None] | None = None,
    labels: Mapping[tuple[Any, ...], str] | None = None,
    sensors: Mapping[tuple[Any, ...], Any] | None = None,
) -> None:
    """Make the rule's objects carry exactly `known` and `ignored`. `found(key)`: what the sync
    read now: True present, False gone, None not read in full (the object keeps its state);
    None when nothing was read (an admin's change of the lists). `labels`: names of the rows
    found now. `sensors`: the device's sensors by key (a sensor paused as gone,
    `template_sync_missing`, makes its object gone)."""
    from netmon.services.template_sync import KEYS_MARK, MISSING_FLAG

    stored = {
        o.key: o
        for o in (
            await session.execute(
                select(DiscoveredObject).where(DiscoveredObject.rule_id == rule_id)
            )
        ).scalars()
    }
    want = {key_text(k): k for k in known | ignored if k != KEYS_MARK}
    gone = [k for k in stored if k not in want]
    if gone:
        await session.execute(
            delete(DiscoveredObject).where(
                DiscoveredObject.rule_id == rule_id, DiscoveredObject.key.in_(gone)
            )
        )
    for t, k in sorted(want.items()):
        o = stored.get(t)
        s = (sensors or {}).get(k)
        if o is None:
            o = DiscoveredObject(
                rule_id=rule_id,
                key=t,
                label=t[:256],
                attributes={},
                present=True,
                first_seen=now,
                last_seen=now,
                monitor="auto",
            )
            session.add(o)
        attrs = dict(o.attributes or {})
        if k in known:
            attrs["known"] = True
        else:
            attrs.pop("known", None)
        o.attributes = attrs
        o.monitor = "ignored" if k in ignored else ("auto" if o.monitor == "ignored" else o.monitor)
        if s is not None:
            o.sensor_id = s.id
            o.label = str(s.name)[:256]
        if k in (labels or {}):
            o.label = str((labels or {})[k])[:256]
        if found is not None:
            state = found(k)
            if s is not None and (s.state or {}).get(MISSING_FLAG):
                state = False
            if state is True:
                o.present, o.missing_since, o.last_seen = True, None, now
            elif state is False and o.present:
                o.present, o.missing_since = False, now
    await session.flush()


async def counts(session: Any, rule_ids: list[int]) -> dict[int, dict[str, int]]:
    """Per rule: objects, present, gone, monitored (with an enabled sensor), ignored, and
    `due_for_removal` (gone past the rule's `keep_days`: its next sync removes them)."""
    from netmon.links.discovery import retention

    zero = {"objects": 0, "present": 0, "gone": 0, "monitored": 0, "ignored": 0,
            "due_for_removal": 0}  # fmt: skip
    out = {i: dict(zero) for i in rule_ids}
    if not rule_ids:
        return out
    rows = await session.execute(
        text(
            "SELECT o.rule_id, count(*), count(*) FILTER (WHERE o.present), "
            "count(*) FILTER (WHERE NOT o.present), "
            "count(*) FILTER (WHERE s.id IS NOT NULL AND s.enabled), "
            "count(*) FILTER (WHERE o.monitor IN ('ignored', 'off')) "
            "FROM discovered_objects o LEFT JOIN sensors s ON s.id = o.sensor_id "
            "WHERE o.rule_id = ANY(:ids) GROUP BY o.rule_id"
        ),
        {"ids": rule_ids},
    )
    for rid, n, present, gone, monitored, ignored in rows:
        out[int(rid)] = {"objects": int(n), "present": int(present), "gone": int(gone),
                         "monitored": int(monitored), "ignored": int(ignored),
                         "due_for_removal": 0}  # fmt: skip
    for rid, n in (await retention.due_counts(session, rule_ids)).items():
        out[rid]["due_for_removal"] = n
    return out
