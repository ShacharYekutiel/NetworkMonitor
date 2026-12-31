"""[1.11] Links of device templates (YAML schema 1).

A device template applied to a device has one link row (`template_bindings`, `schema = 1`,
instance key ''). The sensors it creates carry `link_id` + `item_key` (their identity) and, as
in 1.10, `origin = template:<id>` (dual-write). Their channels follow the template prototype's
thresholds unless the template derived a device-specific bound (`expect_from_probe`).

- `attach`: link the sensors a template just created (apply, keep-in-sync, the automatic sensor
  of a port marked important) in the caller's transaction.
- `prototype_bounds`: the thresholds the template gives a sensor (per channel key).
- `refresh_followed`: after a template reload, the channels that follow their template get the
  template's current thresholds (nothing else changes; an override is never touched).

Nothing here reads a monitored system."""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from sqlalchemy import select, text

from netmon.links import keys, thresholds
from netmon.links.guard import ALL_SCHEMAS

if TYPE_CHECKING:
    from netmon.models import Sensor
    from netmon.runtime import Runtime

log = logging.getLogger("netmon.links")


def template_digest(template: dict[str, Any]) -> str:
    text_ = json.dumps(template, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text_.encode("utf-8")).hexdigest()


def _meta(template: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(template["id"]),
        "version": int(template.get("version") or 1),
        "source": "user" if template.get("source") == "user" else "builtin",
    }


async def ensure_link(
    session: Any, device_id: int, template: dict[str, Any], parent_link_id: int | None = None
) -> int | None:
    """The schema-1 link of (device, template), created when missing. None when the id is
    taken by a schema-2 binding on the device (never taken over). [1.11 H7] `parent_link_id`:
    a link created here is a child link of that link (the template is included by its
    template); an existing link keeps its parent (a link of its own stays one)."""
    meta = _meta(template)
    new_id = (
        await session.execute(
            text(
                "INSERT INTO template_bindings (device_id, template_id, template_version, "
                "template_source, instance_key, params, resolved, resolved_digest, schema, "
                "state, parent_link_id) VALUES (:d, :t, :v, :src, '', '{}'::jsonb, "
                "CAST(:r AS jsonb), :dg, 1, 'active', :p) "
                "ON CONFLICT (device_id, template_id, instance_key) DO NOTHING RETURNING id"
            ),
            {
                "d": device_id,
                "t": meta["id"],
                "v": meta["version"],
                "src": meta["source"],
                "r": json.dumps({"schema": 1, "template": meta}),
                "dg": template_digest(template),
                "p": parent_link_id,
            },
        )
    ).scalar()
    if new_id is not None:
        return int(new_id)
    row = (
        await session.execute(
            text(
                "SELECT id, schema FROM template_bindings WHERE device_id = :d "
                "AND template_id = :t AND instance_key = ''"
            ),
            {"d": device_id, "t": meta["id"]},
        )
    ).first()
    if row is None or int(row.schema) != 1:
        return None
    return int(row.id)


def entry_for(
    template: dict[str, Any], type_: str, config: dict[str, Any]
) -> dict[str, Any] | None:
    """The template entry a sensor of (type, config) comes from (None: not found)."""
    from netmon.poller.sensor_types import validate_config
    from netmon.templates.apply import identity

    own = identity(type_, config or {})
    best: dict[str, Any] | None = None
    best_len = -1
    oid = str((config or {}).get("oid") or "").strip(".")
    for e in template.get("entries") or []:
        kind = e.get("kind")
        if kind == "sensor" and e.get("type") == type_:
            try:
                cfg = validate_config(type_, dict(e.get("config") or {}))
            except Exception:  # noqa: BLE001 - a bad entry is simply no match
                continue
            if own is not None and identity(type_, cfg) == own:
                return e
        elif kind == "snmp_interfaces" and type_ == "snmp_interface":
            if best is None or best.get("kind") != "snmp_table":
                best, best_len = e, max(best_len, 0)
        elif kind == "snmp_table" and type_ == "snmp_custom":
            walk = str(e.get("walk_oid") or "").strip(".")
            if walk and oid.startswith(walk + ".") and len(walk) > best_len:
                best, best_len = e, len(walk)
    return best


def prototype_bounds(
    template: dict[str, Any], type_: str, config: dict[str, Any]
) -> dict[str, thresholds.Bounds] | None:
    """channel key -> the bounds the template gives a sensor of (type, config); None when the
    sensor's entry is not in the template (any more)."""
    from netmon.poller.sensor_types import validate_channel_overrides
    from netmon.services.sensors import build_channels

    entry = entry_for(template, type_, config)
    if entry is None:
        return None
    try:
        overrides = validate_channel_overrides(type_, entry.get("channels") or [])
        rows = build_channels(type_, overrides, config)
    except Exception:  # noqa: BLE001 - an entry the current code rejects: no prototype
        return None
    return {c.key: thresholds.bounds_of(c) for c in rows}


async def attach(
    session: Any, device_id: int, template: dict[str, Any] | None, sensors: Iterable[Sensor]
) -> int | None:
    """Link `sensors` (new, of `template`, on `device_id`) to the device's link of the template;
    returns the link id (None: nothing linked). A sensor without identity, or whose item the
    link already has, stays standalone (`origin` alone, as in 1.10)."""
    sensors = list(sensors)
    if template is None or not sensors:
        return None
    link_id = await ensure_link(session, device_id, template)
    if link_id is None:
        return None
    taken = {
        str(k)
        for k in (
            await session.execute(
                text("SELECT item_key FROM sensors WHERE link_id = :l"), {"l": link_id}
            )
        ).scalars()
    }
    for s in sensors:
        key = keys.schema1_item_key(s.type, s.config or {})
        if key is None or key in taken:
            continue
        taken.add(key)
        s.link_id = link_id
        s.item_key = key
        s.overrides = {}
        proto = prototype_bounds(template, s.type, s.config or {}) or {}
        for ch in s.channels:
            ch.follow = thresholds.follows_at_creation(thresholds.bounds_of(ch), proto.get(ch.key))
    return link_id


async def refresh_followed(rt: Runtime) -> int:
    """After a template reload: the schema-1 channels that follow their template take its
    current thresholds; returns the number of channels changed. Pages of the setting
    `operations_sensor_batch_size` sensors."""
    from netmon.models import Sensor, SensorChannel
    from netmon.models.infra import TemplateBinding
    from netmon.services import settings as settings_svc
    from netmon.templates import registry

    by_id = registry.current().by_id
    changed = 0
    last = 0
    async with rt.sessionmaker() as session:
        try:
            page = int(await settings_svc.get(session, "operations_sensor_batch_size"))
        except Exception:  # noqa: BLE001
            page = 1000
    page = max(1, page)
    while True:
        updates: list[dict[str, Any]] = []
        async with rt.sessionmaker() as session:
            rows = (
                await session.execute(
                    select(Sensor, TemplateBinding.template_id)
                    .join(TemplateBinding, TemplateBinding.id == Sensor.link_id)
                    .where(
                        TemplateBinding.schema == 1,
                        Sensor.id > last,
                        Sensor.id.in_(
                            select(SensorChannel.sensor_id).where(SensorChannel.follow.is_(True))
                        ),
                    )
                    .order_by(Sensor.id)
                    .limit(page)
                    .execution_options(**ALL_SCHEMAS)
                )
            ).all()
            if not rows:
                return changed
            for s, tid in rows:
                template = by_id.get(str(tid))
                proto = (
                    prototype_bounds(template, s.type, s.config or {})
                    if template is not None
                    else None
                )
                if not proto:
                    continue  # template gone or entry removed: the values stay as they are
                for ch in s.channels:
                    want = proto.get(ch.key)
                    have = thresholds.bounds_of(ch)
                    if not ch.follow or want is None or thresholds.same(have, want):
                        continue
                    updates.append({"c": ch.id, "s": s.id, **thresholds.upgraded(have, True, want)})
            last = int(rows[-1][0].id)
        if updates:
            # lock order of the poller's result writer: the sensor rows first, then channels
            async with rt.sessionmaker() as session:
                await session.execute(
                    text("SELECT id FROM sensors WHERE id = ANY(:ids) ORDER BY id FOR UPDATE"),
                    {"ids": sorted({u["s"] for u in updates})},
                )
                await session.execute(
                    text(
                        "UPDATE sensor_channels SET warning_min = :warning_min, "
                        "warning_max = :warning_max, down_min = :down_min, down_max = :down_max "
                        "WHERE id = :c AND follow"
                    ),
                    updates,
                )
                await session.commit()
            changed += len(updates)
            for sid in sorted({u["s"] for u in updates}):  # as PATCH /api/sensors/{id} does
                if getattr(rt, "scheduler", None):
                    await rt.scheduler.upsert(sid)
                rt.config_changed("sensor", sid, "updated")
