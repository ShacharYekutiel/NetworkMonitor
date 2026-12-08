"""[infra-S1] S1-11 the inventory-condition step (data-model § Inventory conditions).

Called by the inventory writer (`writer.apply_item`, S1-08) inside the update batch's
transaction, after the objects are written:

1. `ensure` — the binding's `infra_inventory_conditions` rows (one per condition, shipped
   defaults) and, per enabled condition, its sensor on the vCenter device (type `vsphere`,
   `config {"binding_id", "query": "inventory.condition", "condition"}`, channels `down_count` /
   `warning_count`). Normally created with the binding (S1-14); created here for a binding that
   has none (bound before S1-11).
2. Evaluate the VMs (`vsphere.conditions.evaluate`): those this delta touched; every VM after a
   full re-read, a params / switch change (`mark_dirty`), a host maintenance-mode change, or
   hourly (`snapshot_age` moves with time).
3. Store the changed `infra_objects.conditions` (one statement) and feed each object state change
   to the change tracker (`infra_object_change` events, debounced like the other fields).
4. Write the condition sensors (values, status, "<n> VMs: …" text) on the F0 status path:
   `status_change` events (alert rules, grouping, maintenance, acknowledge apply), measurements,
   and a `sensor.update` frame after the commit (`Outcome.sensor_updates`).

State kept in memory per runtime (`CondState`): after a restart the first batch evaluates every
VM (nothing is lost; the stored states are the reference)."""

from __future__ import annotations

import json
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import text

from netmon.infra.collector.interface import InventoryDelta
from netmon.infra.inventory.changes import Change, ObjectRef
from netmon.infra.vsphere import conditions as cd

QUERY = "inventory.condition"
FULL_EVERY_S = 3600.0
WRITE_EVERY_S = (
    60.0  # unchanged sensors are re-written (last check, measurements) at most this often
)
SENSOR_INTERVAL_S = 60
OFF_MESSAGE = "Condition turned off"
CHANNELS = (("down_count", "down_max"), ("warning_count", "warning_max"))


@dataclass
class CondState:
    dirty: set[int] = field(default_factory=set)  # every VM at the next batch
    full_at: dict[int, float] = field(default_factory=dict)  # binding -> last every-VM pass
    written_at: dict[int, float] = field(default_factory=dict)  # binding -> last sensor write


def state_of(rt: Any) -> CondState:
    st = getattr(rt, "infra_condition_state", None)
    if st is None:
        st = CondState()
        rt.infra_condition_state = st
    return st


def mark_dirty(rt: Any, binding_id: int) -> None:
    """Params or a switch changed: every object is re-evaluated at the next update batch."""
    state_of(rt).dirty.add(binding_id)


@dataclass
class Def:
    condition: str
    enabled: bool
    params: dict[str, Any]
    sensor_id: int | None


# ------------------------------------------------------------------ rows + sensors
def new_sensor(
    binding_id: int,
    device_id: int,
    condition: str,
    template_id: str,
    lang: str,
    device_enabled: bool,
) -> Any:
    from netmon.models import Sensor, SensorChannel

    name = cd.NAMES[condition].get(lang) or cd.NAMES[condition]["en"]
    return Sensor(
        device_id=device_id,
        name=name[:128],
        type="vsphere",
        config={"binding_id": binding_id, "query": QUERY, "condition": condition},
        interval_s=SENSOR_INTERVAL_S,
        enabled=True,
        status="unknown" if device_enabled else "paused",
        status_message="",
        state={},
        sort_order=0,
        channels=[
            SensorChannel(key=k, unit="count", status="unknown", last_value=None, **{b: 0.0})
            for k, b in CHANNELS
        ],
        origin=f"template:{template_id}",
    )


async def load(session: Any, binding_id: int) -> dict[str, Def]:
    rows = await session.execute(
        text(
            "SELECT condition, enabled, params, sensor_id FROM infra_inventory_conditions "
            "WHERE binding_id = :b"
        ),
        {"b": binding_id},
    )
    return {
        r.condition: Def(r.condition, bool(r.enabled), dict(r.params or {}), r.sensor_id)
        for r in rows
    }


async def ensure(
    session: Any,
    binding_id: int,
    device: Any,
    template_id: str,
    *,
    enabled: Mapping[str, bool] | None = None,
    lang: str = "en",
) -> dict[str, Def]:
    """The binding's condition rows, the missing ones created with the shipped defaults (or
    `enabled` overrides — the bind dialog's switches) and a sensor per enabled condition."""
    defs = await load(session, binding_id)
    for c in cd.CONDITIONS:
        if c in defs:
            continue
        on = bool((enabled or {}).get(c, cd.DEFAULT_ENABLED[c]))
        made = (
            await session.execute(
                text(
                    "INSERT INTO infra_inventory_conditions (binding_id, condition, enabled, "
                    "params) VALUES (:b, :c, :e, CAST(:p AS jsonb)) "
                    "ON CONFLICT DO NOTHING RETURNING condition"
                ),
                {"b": binding_id, "c": c, "e": on, "p": json.dumps(cd.defaults(c))},
            )
        ).scalar_one_or_none()
        if made is None:  # created meanwhile by another transaction
            continue
        sid = None
        if on:
            sid = await create_sensor(session, binding_id, device, c, template_id, lang)
        defs[c] = Def(c, on, cd.defaults(c), sid)
    return defs


async def create_sensor(
    session: Any, binding_id: int, device: Any, condition: str, template_id: str, lang: str
) -> int:
    s = new_sensor(binding_id, device.id, condition, template_id, lang, bool(device.enabled))
    session.add(s)
    await session.flush()
    await session.execute(
        text(
            "UPDATE infra_inventory_conditions SET sensor_id = :s, updated_at = now() "
            "WHERE binding_id = :b AND condition = :c"
        ),
        {"s": s.id, "b": binding_id, "c": condition},
    )
    return int(s.id)


async def object_counts(session: Any, binding_id: int) -> dict[str, dict[str, int]]:
    """Present VMs per (condition, state) — `ConditionInfo.objects`."""
    out = {c: {"down": 0, "warning": 0} for c in cd.CONDITIONS}
    rows = await session.execute(
        text(
            "SELECT e.key AS c, e.value->>'state' AS s, count(*) AS n FROM infra_objects o, "
            "jsonb_each(o.conditions) e WHERE o.binding_id = :b AND o.type = 'vm' "
            "AND o.deleted_at IS NULL GROUP BY 1, 2"
        ),
        {"b": binding_id},
    )
    for r in rows:
        if r.c in out and r.s in ("down", "warning"):
            out[r.c][r.s] = int(r.n)
    return out


def info_out(d: Def, objects: Mapping[str, int]) -> dict[str, Any]:
    """api.md `ConditionInfo`."""
    return {
        "condition": d.condition,
        "name": dict(cd.NAMES[d.condition]),
        "enabled": d.enabled,
        "params": {**cd.defaults(d.condition), **d.params},
        "param_defs": cd.param_defs(d.condition),
        "sensor_id": d.sensor_id,
        "objects": {"down": int(objects.get("down", 0)), "warning": int(objects.get("warning", 0))},
    }


# ------------------------------------------------------------------ the step
async def step(
    session: Any,
    rt: Any,
    bid: int,
    dev: Any,
    delta: InventoryDelta,
    prev: Mapping[str, Mapping[str, Any]],
    at: datetime,
    values: Mapping[str, Any],
    out: Any,
) -> None:
    """`prev` = the tracked values of the loaded rows as stored before this delta (ref →
    {"power": …}); `out` = the writer's `Outcome`."""
    st = state_of(rt)
    tid = (
        await session.execute(
            text("SELECT template_id FROM template_bindings WHERE id = :b"), {"b": bid}
        )
    ).scalar_one()
    defs = await ensure(
        session, bid, dev, str(tid), lang=str(values.get("default_language") or "en")
    )
    now = at.timestamp()
    host_flip = any("maintenance" in c.attrs for c in delta.changed) or any(
        o.type == "host" for o in delta.added
    )
    every = (
        delta.full
        or bid in st.dirty
        or host_flip
        or now - st.full_at.get(bid, float("-inf")) >= FULL_EVERY_S
    )
    if every:
        st.dirty.discard(bid)
        st.full_at[bid] = now
        touched = None
    else:
        touched = sorted({o.ref for o in delta.added} | {c.ref for c in delta.changed})
        touched += list(delta.removed)
    changed = 0
    if touched is None or touched:
        changed = await _evaluate(session, rt, bid, dev, defs, delta, prev, touched, at)
    out.frame.conditions_changed += changed
    mono = time.monotonic()
    if changed or every or mono - st.written_at.get(bid, float("-inf")) >= WRITE_EVERY_S:
        st.written_at[bid] = mono
        await write_sensors(session, rt, bid, dev, defs, at, out)


async def _evaluate(
    session: Any,
    rt: Any,
    bid: int,
    dev: Any,
    defs: Mapping[str, Def],
    delta: InventoryDelta,
    prev: Mapping[str, Mapping[str, Any]],
    touched: list[str] | None,
    at: datetime,
) -> int:
    from netmon.infra.inventory.writer import state_of as inv_state

    sql = (
        "SELECT id, ref, name, attributes, conditions, device_id, deleted_at FROM infra_objects "
        "WHERE binding_id = :b AND type = 'vm' AND (deleted_at IS NULL OR conditions <> '{}')"
    )
    args: dict[str, Any] = {"b": bid}
    if touched is not None:
        sql += " AND ref = ANY(:r)"
        args["r"] = touched
    vms = (await session.execute(text(sql), args)).all()
    if not vms:
        return 0
    hosts = {
        r.ref: (r.maint, r.device_id)
        for r in await session.execute(
            text(
                "SELECT ref, device_id, attributes->>'maintenance' = 'true' AS maint "
                "FROM infra_objects WHERE binding_id = :b AND type = 'host' "
                "AND deleted_at IS NULL"
            ),
            {"b": bid},
        )
    }
    maint = getattr(rt, "maintenance", None)

    def window(device_id: int | None) -> bool:
        return device_id is not None and maint is not None and maint.in_maintenance(device_id)

    enabled = {c: d.enabled for c, d in defs.items()}
    params = {c: d.params for c, d in defs.items()}
    tracker = inv_state(rt).tracker
    updates: list[dict[str, Any]] = []
    for v in vms:
        a = dict(v.attributes or {})
        h_maint, h_dev = hosts.get(str(a.get("host_ref") or ""), (False, None))
        p = prev.get(v.ref) or {}
        facts = cd.Facts(
            host_in_maintenance=bool(h_maint),
            in_window=window(v.device_id) or window(h_dev),
            poweroff=delta.poweroff.get(v.ref),
            powered_off_now=p.get("power") == "on" and a.get("power") == "off",
            removed=v.deleted_at is not None,
        )
        old = {k: dict(x or {}) for k, x in (v.conditions or {}).items()}
        new = cd.evaluate(a, old, enabled, params, facts, at)
        if new == old:
            continue
        updates.append({"id": int(v.id), "c": new})
        if v.deleted_at is not None:
            continue  # the removal writes its own event
        obj = ObjectRef(int(v.id), bid, v.ref, "vm", v.name, dev.id, v.device_id)
        for c in sorted(set(old) | set(new)):
            o_state, n_state = (old.get(c) or {}).get("state"), (new.get(c) or {}).get("state")
            if o_state != n_state:
                detail = str((new.get(c) or {}).get("detail") or "")
                tracker.observe(
                    Change(obj, f"condition:{c}", o_state, n_state, detail), at.timestamp()
                )
    if updates:
        await session.execute(
            text(
                "UPDATE infra_objects o SET conditions = v.c FROM "
                "jsonb_to_recordset(CAST(:j AS jsonb)) AS v(id integer, c jsonb) WHERE o.id = v.id"
            ),
            {"j": json.dumps(updates)},
        )
    return len(updates)


async def _flagged(session: Any, bid: int) -> dict[str, list[tuple[str, str]]]:
    out: dict[str, list[tuple[str, str]]] = {c: [] for c in cd.CONDITIONS}
    rows = await session.execute(
        text(
            "SELECT o.name, e.key AS c, e.value->>'state' AS s FROM infra_objects o, "
            "jsonb_each(o.conditions) e WHERE o.binding_id = :b AND o.type = 'vm' "
            "AND o.deleted_at IS NULL"
        ),
        {"b": bid},
    )
    for r in rows:
        if r.c in out and r.s in cd.STATE_RANK:
            out[r.c].append((str(r.name), str(r.s)))
    return out


async def write_sensors(
    session: Any, rt: Any, bid: int, dev: Any, defs: Mapping[str, Def], at: datetime, out: Any
) -> None:
    """The enabled conditions' sensors from the stored object states (F0 writer status path)."""
    from sqlalchemy import insert, select

    from netmon.models import Sensor
    from netmon.poller.processor import _measurements
    from netmon.poller.types import channel_status, worst
    from netmon.services import events as events_svc
    from netmon.services.serialize import iso

    ids = [d.sensor_id for d in defs.values() if d.enabled and d.sensor_id is not None]
    if not ids or not dev.enabled:
        return
    flagged = await _flagged(session, bid)
    sensors = (await session.execute(select(Sensor).where(Sensor.id.in_(ids)))).scalars().all()
    maint = getattr(rt, "maintenance", None)
    in_maint = maint is not None and maint.in_maintenance(dev.id)
    rows: list[dict[str, Any]] = []
    for s in sensors:
        c = str((s.config or {}).get("condition"))
        if not s.enabled or c not in flagged:
            continue
        objs = flagged[c]
        values = {
            "down_count": float(sum(1 for _n, x in objs if x == "down")),
            "warning_count": float(sum(1 for _n, x in objs if x == "warning")),
        }
        statuses = []
        for ch in s.channels:
            if ch.key not in values:
                continue
            ch.last_value = values[ch.key]
            ch.status = channel_status(
                ch.last_value,
                {
                    "down_max": ch.down_max,
                    "down_min": ch.down_min,
                    "warning_max": ch.warning_max,
                    "warning_min": ch.warning_min,
                },
            )
            statuses.append(ch.status)
            rows.append({"time": at, "sensor_id": s.id, "channel": ch.key, "value": ch.last_value})
        status = worst(statuses, "up")
        message = cd.sensor_text(objs)[:4000]
        old = s.status
        s.status = status
        s.status_message = message
        s.last_check_at = at
        changed = old != status
        if changed:
            s.last_status_change_at = at
            out.events.append(
                await events_svc.add_status_change(
                    session,
                    sensor=s,
                    device=dev,
                    old_status=old,
                    new_status=status,
                    message=message,
                    time=at,
                    in_maintenance=in_maint,
                )
            )
        out.sensor_updates.append(
            {
                "id": s.id,
                "device_id": s.device_id,
                "status": status,
                "status_message": message,
                "last_check_at": iso(at),
                "status_changed": changed,
                "acknowledged": s.ack_at is not None,
                "channels": [
                    {"key": ch.key, "value": ch.last_value, "status": ch.status}
                    for ch in s.channels
                ],
            }
        )
    if rows:
        await session.execute(insert(_measurements()), rows)


# ------------------------------------------------------------------ switches (PUT route)
async def switch_off(session: Any, bid: int, condition: str, sensor_id: int | None) -> list[Any]:
    """Pause the condition's sensor ("Condition turned off") and clear the objects' state for
    it — no change events (and no recovery notification: a paused sensor sends none)."""
    from netmon.models import Device, Sensor
    from netmon.services.sensors import set_sensor_status

    await session.execute(
        text(
            "UPDATE infra_objects SET conditions = conditions - CAST(:c AS text) "
            "WHERE binding_id = :b AND conditions ? CAST(:c AS text)"
        ),
        {"b": bid, "c": condition},
    )
    evs: list[Any] = []
    s = await session.get(Sensor, sensor_id) if sensor_id is not None else None
    if s is not None:
        s.enabled = False
        d = await session.get(Device, s.device_id)
        ev = await set_sensor_status(session, s, d, "paused", OFF_MESSAGE)
        s.status_message = OFF_MESSAGE
        if ev is not None:
            evs.append(ev)
    return evs


async def switch_on(session: Any, sensor_id: int | None) -> list[Any]:
    """Resume the condition's sensor (`unknown` until the next update batch writes it)."""
    from netmon.models import Device, Sensor
    from netmon.services.sensors import set_sensor_status

    s = await session.get(Sensor, sensor_id) if sensor_id is not None else None
    if s is None:
        return []
    s.enabled = True
    d = await session.get(Device, s.device_id)
    ev = await set_sensor_status(session, s, d, "unknown" if d.enabled else "paused", "")
    return [ev] if ev is not None else []
