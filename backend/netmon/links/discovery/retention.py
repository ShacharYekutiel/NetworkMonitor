"""[1.11 stage C, D3/H3] Optional removal of gone objects after `keep_days` (per rule, opt-in).

`keep_days = 0` (the default) keeps a gone object and its paused sensor forever, exactly as
before. `keep_days = N` (1 .. the setting `discovery_keep_days_max`) is an explicit per-rule
opt-in, for every kind: an object that is gone (`present = false`) since more than N days is
removed by a sync of its rule, with its sensor (the one sensor-delete path, `sensor.delete`
audited with reason `discovery_keep_days`; the sensor's history is not deleted: it ages out
with the normal history retention).

What is removed (`removable`):

- the object is gone and was confirmed gone by this sync (SNMP rules: the walk read its table /
  interface table in full and it is not there; a failed or partial read removes nothing);
- `missing_since` is more than N days before the sync's time (a lower N takes effect at the next
  sync, never at the PATCH);
- the object does not carry the user's explicit "never" choice (`monitor` `ignored` for SNMP
  rules, `off` for instance sets): that record is kept;
- the rule is ON (`auto_add <> 'off'`): a rule turned OFF removes nothing;
- instance sets: the link is active ([1.11 stage D]: the area toggles are removed, so "the area
  is OFF" of 1.10 is now a paused link, e.g. one the upgrade held with `area_switch_removed`;
  a paused link removes nothing).

Only our own sensor of the object is deleted: SNMP rules the link's sensor (its `link_id`, or
the template's `origin` for a table row), instance sets the instance sensor. A removed object
that comes back later is a new object (its rule's auto-add decides, as for any new one).

One `infra_sync` event per sync that removed something (en / he: `infra.event_texts`), never
one per object, and one audit row of the rule's sync. Nothing here reads or writes a device.

Instance sets: the collector's set sync (1.10, unchanged) keeps marking instances gone; the
removal is the keep-in-sync runner's (`tick_sets`), in its own transaction, so the collector's
batch writer and the 1.10 behaviour of a set without `keep_days` are untouched."""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select, text

log = logging.getLogger("netmon.discovery")

SETTING = "discovery_keep_days_max"
REASON = "discovery_keep_days"
# the user's explicit "never" choice: never removed by `keep_days`
KEPT_CHOICES = ("ignored", "off")


def now() -> datetime:
    """The clock of the discovery syncs (tests replace it)."""
    return datetime.now(UTC)


def cutoff(at: datetime, keep_days: int) -> datetime:
    return at - timedelta(days=int(keep_days))


def removable(o: Any, keep_days: int, at: datetime) -> bool:
    """Pure: the object is gone for more than `keep_days` at `at` and holds no "never" choice.
    (Whether this sync confirmed it gone is the caller's.)"""
    if int(keep_days or 0) <= 0 or getattr(o, "present", True):
        return False
    since = getattr(o, "missing_since", None)
    if since is None or getattr(o, "monitor", None) in KEPT_CHOICES:
        return False
    return since <= cutoff(at, keep_days)


DUE_COUNT_SQL = """
SELECT o.rule_id, count(*) FROM discovered_objects o
JOIN discovery_rules r ON r.id = o.rule_id
WHERE o.rule_id = ANY(:ids) AND r.keep_days > 0 AND r.auto_add <> 'off' AND NOT o.present
  AND o.missing_since IS NOT NULL
  AND o.missing_since <= CAST(:now AS timestamptz) - make_interval(days => r.keep_days)
  AND o.monitor NOT IN ('ignored', 'off')
GROUP BY o.rule_id
"""


async def due_counts(
    session: Any, rule_ids: list[int], at: datetime | None = None
) -> dict[int, int]:
    """Per rule: the gone objects its next sync removes when they are still gone then."""
    if not rule_ids:
        return {}
    rows = await session.execute(text(DUE_COUNT_SQL), {"ids": rule_ids, "now": at or now()})
    return {int(r[0]): int(r[1]) for r in rows}


CANDIDATES_SQL = """
SELECT o.sensor_id FROM discovered_objects o JOIN discovery_rules r ON r.id = o.rule_id
WHERE o.rule_id = :r AND r.keep_days > 0 AND NOT o.present AND o.sensor_id IS NOT NULL
  AND o.missing_since <= CAST(:now AS timestamptz) - make_interval(days => r.keep_days)
  AND o.monitor NOT IN ('ignored', 'off')
"""


async def candidate_sensors(session: Any, rule_id: int | None, at: datetime) -> list[int]:
    """The sensors a sync of the rule may delete (locked with the device roots, before any
    sensor row: the lock order of `services.sensors.lock_device_roots`)."""
    if rule_id is None:
        return []
    rows = await session.execute(text(CANDIDATES_SQL), {"r": int(rule_id), "now": at})
    return sorted({int(r[0]) for r in rows})


async def lock_sensors(session: Any, ids: Iterable[int]) -> None:
    """The sensors to delete, FOR UPDATE in ascending id order (one statement)."""
    ids = sorted({int(i) for i in ids})
    if ids:
        await session.execute(
            text("SELECT id FROM sensors WHERE id = ANY(:i) ORDER BY id FOR UPDATE"), {"i": ids}
        )


async def delete_sensors(session: Any, rt: Any, sensors: list[Any]) -> list[int]:
    """The one sensor-delete path (`sensor.delete` audited, actor `system`, reason
    `discovery_keep_days`); the caller commits, then `after_commit`. Returns their devices."""
    if not sensors:
        return []
    from netmon.api.sensors import delete_rows
    from netmon.services import audit

    return await delete_rows(session, audit.AuditCtx.system(rt), sensors, reason=REASON)


async def after_commit(rt: Any, device_ids: list[int], sensor_ids: list[int]) -> None:
    """After the commit: incidents, scheduler, WebSocket. The measurements are kept (history
    retention removes them as any other)."""
    if not sensor_ids:
        return
    if rt.alerts is not None:
        await rt.alerts.members_changed(device_ids)
    if rt.scheduler:
        for i in sensor_ids:
            rt.scheduler.remove(i)
    for i in sensor_ids:
        rt.config_changed("sensor", i, "deleted")


def message(kind: str, name: str, device: str, count: int, days: int, sensors: int) -> str:
    """The one `infra_sync` event text of a removal (stored English, read back as en / he)."""
    from netmon.infra import event_texts

    key = {"snmp_table": "removed_table", "snmp_interfaces": "removed_interfaces"}.get(
        kind, "removed_set"
    )
    values = {"device": device, "count": count, "days": days, "sensors": sensors}
    values["set" if key == "removed_set" else "template"] = name
    return event_texts.render("infra_sync", key, **values)["en"][:4000]


# ------------------------------------------------------------------ instance sets
SETS_DUE_SQL = """
SELECT DISTINCT r.id FROM discovery_rules r
JOIN template_bindings b ON b.id = r.link_id AND b.schema = 2
JOIN devices d ON d.id = b.device_id
JOIN infra_instances i ON i.set_id = r.legacy_set_id
WHERE r.kind = 'instance_set' AND r.keep_days > 0 AND r.auto_add <> 'off' AND d.enabled
  AND b.state = 'active'
  AND NOT i.present AND i.monitor <> 'off'
  AND i.missing_since <= CAST(:now AS timestamptz) - make_interval(days => r.keep_days)
ORDER BY r.id LIMIT 50
"""
_SET_ROWS = """
SELECT i.id, i.key, i.label, i.sensor_id FROM infra_instances i
WHERE i.set_id = :s AND NOT i.present AND i.monitor <> 'off'
  AND i.missing_since <= CAST(:cut AS timestamptz)
ORDER BY i.id FOR UPDATE
"""


async def tick_sets(rt: Any) -> int:
    """The instance-set rules with `keep_days` whose gone instances are due: removed, one rule
    at a time (its own transaction). A rule whose link is paused is skipped ([1.11 stage D]:
    no area toggle any more; a link held by the upgrade is paused)."""
    at = now()
    async with rt.sessionmaker() as session:
        ids = [int(r[0]) for r in await session.execute(text(SETS_DUE_SQL), {"now": at})]
    done = 0
    for rule_id in ids:
        try:
            done += int(bool(await remove_set_gone(rt, rule_id, at)))
        except Exception as exc:  # noqa: BLE001 - one rule never stops the others
            log.warning("removal of gone instances (rule %s) failed: %s", rule_id,
                        type(exc).__name__)  # fmt: skip
    return done


async def remove_set_gone(rt: Any, rule_id: int, at: datetime) -> dict[str, Any] | None:
    """Remove the due gone instances of one instance-set rule: their sensors (deleted) and their
    1.10 rows (`infra_instances`, the mirror's trigger removes the objects)."""
    from netmon.links import device_links as dl
    from netmon.models import Device, Sensor
    from netmon.models.links import DiscoveryRule
    from netmon.services import audit
    from netmon.services import events as events_svc
    from netmon.services.sensors import lock_device_roots

    events: list[Any] = []
    async with rt.sessionmaker() as session:
        rule = await session.get(DiscoveryRule, rule_id)
        if rule is None or rule.kind != "instance_set" or rule.legacy_set_id is None:
            return None
        link = await dl.get_link(session, int(rule.link_id))
        if link is None or not dl.visible(rt, link) or link.state != "active":
            return None
        device_id = int(link.device_id)
        candidates = await candidate_sensors(session, rule_id, at)
        await lock_device_roots(session, [device_id], dependents_of=candidates)
        set_row = (
            await session.execute(
                text("SELECT id FROM infra_instance_sets WHERE id = :s FOR UPDATE"),
                {"s": int(rule.legacy_set_id)},
            )
        ).first()
        rule = await session.get(DiscoveryRule, rule_id, populate_existing=True)
        link = await dl.get_link(session, int(link.id))  # re-read after the locks
        if (
            set_row is None
            or rule is None
            or rule.auto_add == "off"
            or rule.keep_days <= 0
            or link is None
            or link.state != "active"
        ):
            await session.rollback()
            return None
        keep = int(rule.keep_days)
        rows = list(
            await session.execute(
                text(_SET_ROWS), {"s": int(rule.legacy_set_id), "cut": cutoff(at, keep)}
            )
        )
        # only rows whose sensor was locked with the roots (or that have none)
        rows = [r for r in rows if r.sensor_id is None or int(r.sensor_id) in candidates]
        sensor_ids = [int(r.sensor_id) for r in rows if r.sensor_id is not None]
        await lock_sensors(session, sensor_ids)
        sensors = [
            s
            for s in (
                await session.execute(select(Sensor).where(Sensor.id.in_(sensor_ids or [0])))
            ).scalars()
            if int(s.device_id) == device_id
        ]
        mine = {int(s.id) for s in sensors}
        rows = [r for r in rows if r.sensor_id is None or int(r.sensor_id) in mine]
        if not rows:
            await session.rollback()
            return None
        await delete_sensors(session, rt, sensors)
        await session.flush()
        await session.execute(
            text("DELETE FROM infra_instances WHERE id = ANY(:i)"), {"i": [int(r.id) for r in rows]}
        )
        device = await session.get(Device, device_id)
        set_name = _set_name(link, str(rule.item_key))
        dev_name = device.name if device is not None else str(device_id)
        events.append(
            await events_svc.add_event(
                session,
                "infra_sync",
                message("instance_set", set_name, dev_name, len(rows), keep, len(sensors)),
                device_id=device_id,
                device_name=dev_name,
                group_id=device.group_id if device is not None else None,
            )
        )
        removed = [f"{r.label} (#{r.sensor_id})" if r.sensor_id else str(r.label) for r in rows]
        await audit.record(
            session,
            audit.AuditCtx.system(rt),
            "discovery_rule.sync",
            audit.entity(
                "discovery_rule", rule_id, f"{set_name} on {dev_name}", device_id=device_id
            ),  # fmt: skip
            {
                "kind": [None, "instance_set"],
                "removed": [None, removed],
                "keep_days": [None, keep],
            },  # fmt: skip
        )
        await session.commit()
        deleted = [int(s.id) for s in sensors]
    await after_commit(rt, [device_id], deleted)
    if deleted:
        rt.config_changed("device", device_id, "updated")
        coll = getattr(rt, "infra_collector", None)
        if coll is not None and getattr(coll, "running", False):
            rt.spawn(coll.reload())
    events_svc.published(rt, events)
    return {"rule_id": rule_id, "removed": len(rows), "sensors_deleted": deleted}


def _set_name(link: Any, set_key: str) -> str:
    spec: Mapping[str, Any] | None = next(
        (s for s in (link.resolved or {}).get("instance_sets") or [] if s.get("id") == set_key),
        None,
    )
    name = (spec or {}).get("name")
    if isinstance(name, Mapping):
        return str(name.get("en") or name.get("he") or set_key)
    return str(name or set_key)
