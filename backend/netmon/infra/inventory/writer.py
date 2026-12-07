"""[infra-S1] S1-08 inventory writer (architecture § IT.6.6; data-model § `infra_objects`,
§ `infra_relations`, § Host maintenance mode). Runs inside the F0 batch writer (`apply_batch`):
same transaction, same queue, same retry and `write_failures` accounting.

Per collection result that carries an `InventoryDelta` (the vCenter's or standalone ESXi
binding's job):

1. **Objects** — the stored rows the delta concerns are read in one statement (a full delta:
   every row of the binding), the new state is computed here, and only rows whose `name`,
   `parent_ref`, `uuid`, `attributes` or `deleted_at` changed (or whose `last_seen` is older
   than `infra_vsphere_resync_interval_s`) are written in **one** `INSERT … ON CONFLICT` from a
   JSON record set, whatever the number of objects.
   - `removed` / absent from a full delta → `deleted_at = now` (once); back again (same `ref`)
     → `deleted_at = NULL`.
   - **Flood guard:** a full delta with **zero** objects of a type of which rows are stored is
     a **collection failure** (`error_step: inventory`), and nothing of that delta is written.
   - **uuid re-registration:** a new `ref` with the `uuid` of a stored row that is gone (or
     goes in this delta) takes over that row's device link (the promoted device follows the
     re-registered VM).
   - Keys the writer itself keeps in `attributes` (`maintenance_window_id`) survive a full
     re-read; a row's attributes stay ≤ 8 KiB (`_truncated: true` when cut).
2. **Relations** (`sync_relations`, also called by host confirmation and promotion): only
   between objects that are devices — `runs_on` (VM device → host device), `member_of` (host
   device → the vCenter device and its cluster object), `uses_storage` (VM / host device →
   datastore objects). Recomputed only when the delta touched placement (adds, removals,
   `host_ref` / `cluster_ref` / `datastore_refs`). A changed `runs_on` asks the poller to
   re-check the VM device's sensors (one `run_soon` per batch), invalidates the dependency
   cascade's index and re-evaluates maintenance coverage.
3. **Events** — `infra_object_change` through `changes.ChangeTracker` (debounce / collapse).
4. **Follow windows** (`follow.sync_host`) for host devices whose maintenance changed, and at
   most every horizon / 4 for host devices in maintenance (extension).
5. `infra_vsphere_sources.inventory_counts` / `last_update_at`; hourly purge of removed rows
   past `infra_inventory_removed_retention_days` (never a row with a device).
6. **Via-bindings:** the vCenter's collection state is mirrored to the host devices whose
   bindings collect through it (`template_bindings.via_binding_id`).
7. After the commit: `infra.inventory` frames (≥ `FRAME_DEBOUNCE_S` apart per binding, only to
   sockets subscribed to `bindings:<id>`), `run_soon`, events published, maintenance reload.

Nothing runs while `infra_virtualization` is OFF.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import text

from netmon.infra.collector.interface import CollectError, InventoryDelta
from netmon.infra.inventory import follow
from netmon.infra.inventory.changes import TRACKED, Change, ChangeTracker, ObjectRef

log = logging.getLogger("netmon.infra.inventory")

ATTR_MAX_BYTES = 8192
INTERNAL_KEYS = (follow.MEMORY_KEY, "device_origin")  # kept across a full re-read
PLACEMENT_KEYS = ("host_ref", "cluster_ref", "datastore_refs")
FRAME_DEBOUNCE_S = 5.0
PURGE_EVERY_S = 3600.0
VSPHERE_TEMPLATES = ("vmware_vcenter", "vmware_esxi_host")


# ------------------------------------------------------------------ state (per runtime)
@dataclass
class _Frame:
    added: int = 0
    changed: int = 0
    removed: int = 0
    conditions_changed: int = 0

    def any(self) -> bool:
        return bool(self.added or self.changed or self.removed or self.conditions_changed)


@dataclass
class InventoryState:
    tracker: ChangeTracker = field(default_factory=ChangeTracker)
    frames: dict[int, _Frame] = field(default_factory=dict)
    frame_sent: dict[int, float] = field(default_factory=dict)
    frame_timers: dict[int, Any] = field(default_factory=dict)
    purged: dict[int, float] = field(default_factory=dict)
    follow_checked: dict[int, float] = field(default_factory=dict)


def state_of(rt: Any) -> InventoryState:
    st = getattr(rt, "infra_inventory_state", None)
    if st is None:
        st = InventoryState()
        rt.infra_inventory_state = st
    return st


@dataclass
class Outcome:
    """What one result's inventory step leaves for after the commit."""

    binding_id: int
    frame: _Frame = field(default_factory=_Frame)
    run_soon: list[int] = field(default_factory=list)
    events: list[Any] = field(default_factory=list)
    runs_on_changed: bool = False
    maintenance_changed: bool = False
    new_hosts: bool = False  # [S1-10] new host objects: the automatic host addition
    rule_candidates: list[int] = field(default_factory=list)  # [S1-13] VMs for the rules
    sensor_updates: list[dict[str, Any]] = field(default_factory=list)  # [S1-11] condition sensors


# ------------------------------------------------------------------ pure helpers
def cap_attributes(attrs: dict[str, Any]) -> dict[str, Any]:
    """≤ 8 KiB per row: long strings cut first, then the largest values dropped."""

    def size(d: Mapping[str, Any]) -> int:
        return len(json.dumps(d, separators=(",", ":"), default=str).encode())

    if size(attrs) <= ATTR_MAX_BYTES:
        return attrs
    out = {k: (v[:64] if isinstance(v, str) else v) for k, v in attrs.items()}
    out["_truncated"] = True
    while size(out) > ATTR_MAX_BYTES:
        keys = [k for k in out if k not in ("_truncated", *INTERNAL_KEYS)]
        if not keys:
            break
        big = max(keys, key=lambda k: len(json.dumps(out[k], default=str)))
        del out[big]
    return out


def _as_list(v: Any) -> list[str]:
    if isinstance(v, list):
        return [str(x) for x in v if x is not None]
    if isinstance(v, str) and v:
        return [x for x in v.split(",") if x]
    return []


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat() if dt is not None else None


@dataclass
class _Row:
    """A stored `infra_objects` row (or a new one) as the writer computes it."""

    id: int | None
    ref: str
    type: str
    name: str
    parent_ref: str | None
    uuid: str | None
    attributes: dict[str, Any]
    device_id: int | None
    deleted_at: datetime | None
    last_seen: datetime | None
    dirty: bool = False
    is_new: bool = False
    prev: dict[str, Any] = field(default_factory=dict)  # tracked values as stored


# ------------------------------------------------------------------ the step
async def binding_of(session: Any, device_id: int) -> int | None:
    """The vCenter (or standalone ESXi) binding of a device: the one whose collector reports the
    inventory."""
    return (
        await session.execute(
            text(
                "SELECT id FROM template_bindings WHERE device_id = :d AND via_binding_id IS NULL "
                "AND template_id = ANY(:t) ORDER BY id LIMIT 1"
            ),
            {"d": device_id, "t": list(VSPHERE_TEMPLATES)},
        )
    ).scalar_one_or_none()


async def apply_item(
    session: Any, rt: Any, item: Any, dev: Any, values: Mapping[str, Any]
) -> tuple[Any, Outcome | None]:
    """The inventory step of one write item (the F0 writer's `WriteItem`). Returns the item —
    with a failed result when the flood guard refused the delta — and the after-commit work."""
    res = item.result
    delta: InventoryDelta | None = res.inventory
    if delta is None:
        return item, None
    bid = await binding_of(session, dev.id)
    if bid is None:
        return item, None
    at = _checked_at(res)
    out = Outcome(bid)
    rows = await _load(session, bid, delta)
    failure = _apply_delta(rows, delta, at, out)
    if failure is not None:
        err = CollectError(step="inventory", cls="protocol", message=failure)
        res = dataclasses.replace(res, outcome="failed", error=err, inventory=None)
        return dataclasses.replace(item, result=res), None
    resync = timedelta(seconds=int(values.get("infra_vsphere_resync_interval_s", 86_400)))
    writes = [
        r
        for r in rows.values()
        if r.dirty or r.is_new or r.last_seen is None or at - r.last_seen >= resync
    ]
    transfers = _reregistrations(rows, delta)
    st = state_of(rt)
    changes = _changes(rows, delta, bid, dev.id)
    out.new_hosts = any(r.is_new and r.type == "host" for r in writes)
    if writes:
        await _write(session, bid, dev.id, writes, at, transfers)
        await _ids_of_new(session, bid, rows, writes)
    for c in changes:
        st.tracker.observe(c, at.timestamp())
    out.rule_candidates = [  # [S1-13] new VMs, or VMs whose folder / tags / name / power changed
        int(r.id)
        for r in writes
        if r.type == "vm"
        and r.id is not None
        and r.deleted_at is None
        and (
            r.is_new
            or r.prev.get("rule:name") != r.name
            or any(r.prev.get(f"rule:{k}") != r.attributes.get(k) for k in ("folder_path", "tags"))
            or r.prev.get("power") != r.attributes.get("power")
        )
    ]
    placement = (
        delta.full
        or bool(delta.added or delta.removed or transfers)
        or any(set(c.attrs) & set(PLACEMENT_KEYS) for c in delta.changed)
    )
    if placement:
        changed_vms = await sync_relations(session, bid, dev.id)
        if changed_vms:
            out.runs_on_changed = True
            out.run_soon = await _sensor_ids(session, changed_vms)
    out.maintenance_changed = await _follow(session, rt, st, bid, rows, delta, at, values)
    await _counts(session, bid, delta)
    # [S1-11] the inventory conditions and their sensors (B1)
    from netmon.infra.inventory import conditions as inv_conditions

    prev = {r.ref: r.prev for r in rows.values() if not r.is_new}
    await inv_conditions.step(session, rt, bid, dev, delta, prev, at, values, out)
    await _purge(session, st, bid, at, values)
    debounce = float(values.get("infra_object_change_debounce_s", 60))
    due = st.tracker.due(at.timestamp(), debounce) + st.tracker.settled(at.timestamp(), bid)
    for c in due:
        out.events.append(await _event(session, c, dev, at))
    return item, out


def _checked_at(res: Any) -> datetime:
    from netmon.infra.collector.writer import _checked_at as checked

    return checked(res)


async def _load(session: Any, bid: int, delta: InventoryDelta) -> dict[str, _Row]:
    cols = (
        "SELECT id, ref, type, name, parent_ref, uuid, attributes, device_id, deleted_at, "
        "last_seen FROM infra_objects WHERE binding_id = :b"
    )
    if delta.full:
        result = await session.execute(text(cols), {"b": bid})
    else:
        refs = sorted(
            {o.ref for o in delta.added} | {c.ref for c in delta.changed} | set(delta.removed)
        )
        uuids = sorted({o.uuid for o in delta.added if o.uuid})
        if not refs:
            return {}
        result = await session.execute(
            text(cols + " AND (ref = ANY(:r) OR (uuid IS NOT NULL AND uuid = ANY(:u)))"),
            {"b": bid, "r": refs, "u": uuids},
        )
    out: dict[str, _Row] = {}
    for r in result:
        out[r.ref] = _Row(
            int(r.id),
            r.ref,
            r.type,
            r.name,
            r.parent_ref,
            r.uuid,
            dict(r.attributes or {}),
            r.device_id,
            r.deleted_at,
            r.last_seen,
        )
        out[r.ref].prev = {f: out[r.ref].attributes.get(f) for f in TRACKED}
        # [S1-13] what the promotion rules match on
        out[r.ref].prev.update(
            {f"rule:{k}": out[r.ref].attributes.get(k) for k in ("folder_path", "tags")}
        )
        out[r.ref].prev["rule:name"] = r.name
    return out


def _apply_delta(
    rows: dict[str, _Row], delta: InventoryDelta, at: datetime, out: Outcome
) -> str | None:
    """Mutates `rows` to the new state; returns a failure text when the flood guard refuses."""
    if delta.full:
        live: dict[str, int] = {}
        for r in rows.values():
            if r.deleted_at is None:
                live[r.type] = live.get(r.type, 0) + 1
        seen: dict[str, int] = {}
        for o in delta.added:
            seen[o.type] = seen.get(o.type, 0) + 1
        empty = sorted(t for t, n in live.items() if n and not seen.get(t))
        if empty:
            t = empty[0]
            return (
                f"The inventory re-read returned no {t} objects while {live[t]} are stored; "
                "treated as a collection failure, nothing was removed"
            )[:300]
    for o in delta.added:
        r = rows.get(o.ref)
        attrs = dict(o.attributes)
        if r is None:
            rows[o.ref] = _Row(
                None, o.ref, o.type, o.name, o.parent_ref, o.uuid, cap_attributes(attrs),
                None, None, None, is_new=True,
            )  # fmt: skip
            out.frame.added += 1
            continue
        for k in INTERNAL_KEYS:
            if k in r.attributes and k not in attrs:
                attrs[k] = r.attributes[k]
        new_attrs = cap_attributes(attrs)
        changed = (r.name, r.parent_ref, r.uuid, r.attributes, r.type) != (
            o.name,
            o.parent_ref,
            o.uuid,
            new_attrs,
            o.type,
        )
        if r.deleted_at is not None:
            r.deleted_at = None  # reappeared (same ref)
            changed = True
            out.frame.added += 1
        elif changed:
            out.frame.changed += 1
        if changed:
            r.name, r.parent_ref, r.uuid, r.type = o.name, o.parent_ref, o.uuid, o.type
            r.attributes = new_attrs
            r.dirty = True
    for c in delta.changed:
        r = rows.get(c.ref)
        if r is None:
            continue  # an increment for an object not stored: the next full read fixes it
        new_attrs = cap_attributes({**r.attributes, **c.attrs})
        name = c.name if c.name is not None else r.name
        parent = c.parent_ref if c.parent_ref is not None else r.parent_ref
        if (new_attrs, name, parent) != (r.attributes, r.name, r.parent_ref):
            r.attributes, r.name, r.parent_ref = new_attrs, name, parent
            r.dirty = True
            out.frame.changed += 1
    gone = set(delta.removed)
    if delta.full:
        present = {o.ref for o in delta.added}
        gone |= {ref for ref in rows if ref not in present}
    for ref in gone:
        r = rows.get(ref)
        if r is not None and r.deleted_at is None and r.id is not None:
            r.deleted_at = at
            r.dirty = True
            out.frame.removed += 1
    return None


def _reregistrations(rows: dict[str, _Row], delta: InventoryDelta) -> list[tuple[str, str]]:
    """(old ref, new ref): a new object with the uuid of a gone row that has a device."""
    out: list[tuple[str, str]] = []
    by_uuid = {
        r.uuid: r
        for r in rows.values()
        if r.uuid and r.device_id is not None and r.deleted_at is not None and not r.is_new
    }
    for o in delta.added:
        r = rows.get(o.ref)
        old = by_uuid.get(o.uuid) if o.uuid else None
        if r is not None and r.is_new and old is not None and old.ref != o.ref:
            out.append((old.ref, o.ref))
            r.device_id, old.device_id = old.device_id, None
            old.dirty = True
    return out


def _changes(rows: dict[str, _Row], delta: InventoryDelta, bid: int, vc_id: int) -> list[Change]:
    """Tracked field changes of stored objects that are still present (a new object, a removed
    one or a reappearing one writes no change event)."""
    out: list[Change] = []
    names = {r.ref: r.name for r in rows.values()}
    for r in rows.values():
        if r.is_new or not r.dirty or r.deleted_at is not None or not r.prev:
            continue
        for f in TRACKED:
            old, new = r.prev.get(f), r.attributes.get(f)
            if old == new or f not in r.attributes:
                continue
            detail = ""
            if f == "power" and new == "off":
                po = delta.poweroff.get(r.ref)
                if po is not None and po.source == "user":
                    detail = f"powered off by {po.user}" if po.user else "powered off by a user"
                elif po is not None and po.source == "guest":
                    detail = "shut down from the guest"
                else:
                    detail = "power-off source unknown"
            if f == "host_ref" and isinstance(new, str):
                detail = names.get(new, new)
            obj = ObjectRef(r.id or 0, bid, r.ref, r.type, r.name, vc_id, r.device_id)
            out.append(Change(obj, f, old, new, detail))
    return out


async def _write(
    session: Any,
    bid: int,
    vc_id: int,
    writes: list[_Row],
    at: datetime,
    transfers: list[tuple[str, str]],
) -> None:
    payload = [
        {
            "ref": r.ref,
            "type": r.type,
            "name": r.name[:256],
            "parent_ref": r.parent_ref,
            "uuid": r.uuid,
            "attributes": r.attributes,
            "deleted_at": _iso(r.deleted_at),
        }
        for r in writes
    ]
    if transfers:  # the old rows give up their device first (one device ↔ one object)
        await session.execute(
            text(
                "UPDATE infra_objects SET device_id = NULL, updated_at = now() "
                "WHERE binding_id = :b AND ref = ANY(:r)"
            ),
            {"b": bid, "r": [old for old, _ in transfers]},
        )
    await session.execute(
        text(
            """
            INSERT INTO infra_objects AS o (binding_id, source_device_id, type, ref, uuid, name,
                parent_ref, attributes, first_seen, last_seen, deleted_at)
            SELECT :b, :v, x.type, x.ref, x.uuid, x.name, x.parent_ref,
                   COALESCE(x.attributes, '{}'::jsonb), :at, :at, x.deleted_at
            FROM jsonb_to_recordset(CAST(:rows AS jsonb)) AS x(ref text, type text, name text,
                parent_ref text, uuid text, attributes jsonb, deleted_at timestamptz)
            ON CONFLICT (binding_id, ref) DO UPDATE SET
                type = EXCLUDED.type, name = EXCLUDED.name, parent_ref = EXCLUDED.parent_ref,
                uuid = EXCLUDED.uuid, attributes = EXCLUDED.attributes,
                deleted_at = EXCLUDED.deleted_at, last_seen = EXCLUDED.last_seen,
                updated_at = now()
            """
        ),
        {"b": bid, "v": vc_id, "at": at, "rows": json.dumps(payload, default=str)},
    )
    if transfers:
        await session.execute(
            text(
                "UPDATE infra_objects n SET device_id = x.dev, updated_at = now() "
                "FROM jsonb_to_recordset(CAST(:t AS jsonb)) AS x(ref text, dev int) "
                "WHERE n.binding_id = :b AND n.ref = x.ref"
            ),
            {
                "b": bid,
                "t": json.dumps(
                    [{"ref": new, "dev": _device_of(writes, new)} for _, new in transfers]
                ),
            },
        )


def _device_of(rows: Iterable[_Row], ref: str) -> int | None:
    return next((r.device_id for r in rows if r.ref == ref), None)


async def _ids_of_new(session: Any, bid: int, rows: dict[str, _Row], writes: list[_Row]) -> None:
    new = [r.ref for r in writes if r.id is None]
    if not new:
        return
    for r in await session.execute(
        text("SELECT id, ref FROM infra_objects WHERE binding_id = :b AND ref = ANY(:r)"),
        {"b": bid, "r": new},
    ):
        rows[r.ref].id = int(r.id)


# ------------------------------------------------------------------ relations
async def sync_relations(session: Any, bid: int, vc_device_id: int) -> set[int]:
    """Make the binding's `vsphere` relations match its objects (devices only). Returns the VM
    devices whose `runs_on` changed. Three statements, plus one per kind of change made."""
    objs = list(
        await session.execute(
            text(
                "SELECT id, ref, type, device_id, deleted_at, attributes->>'host_ref' AS h, "
                "attributes->>'cluster_ref' AS c, attributes->'datastore_refs' AS ds "
                "FROM infra_objects WHERE binding_id = :b "
                "AND (device_id IS NOT NULL OR type IN ('host', 'cluster', 'datastore'))"
            ),
            {"b": bid},
        )
    )
    by_ref = {o.ref: o for o in objs if o.deleted_at is None}
    want: set[tuple[int, str, int | None, int | None]] = set()
    for o in objs:
        if o.device_id is None or o.deleted_at is not None:
            continue
        if o.type == "vm":
            host = by_ref.get(o.h) if o.h else None
            if host is not None and host.device_id is not None and host.device_id != o.device_id:
                want.add((o.device_id, "runs_on", host.device_id, host.id))
        if o.type == "host" and o.device_id != vc_device_id:
            cl = by_ref.get(o.c) if o.c else None
            want.add((o.device_id, "member_of", vc_device_id, cl.id if cl is not None else None))
        if o.type in ("vm", "host"):
            for ref in _as_list(json.loads(o.ds) if isinstance(o.ds, str) else o.ds):
                d = by_ref.get(ref)
                if d is not None and d.type == "datastore":
                    want.add((o.device_id, "uses_storage", None, d.id))
    have = {
        (r.from_device_id, r.kind, r.to_device_id, r.to_object_id): int(r.id)
        for r in await session.execute(
            text(
                "SELECT id, from_device_id, kind, to_device_id, to_object_id FROM infra_relations "
                "WHERE binding_id = :b AND source = 'vsphere'"
            ),
            {"b": bid},
        )
    }
    drop = [rid for key, rid in have.items() if key not in want]
    add = [key for key in want if key not in have]
    changed = {k[0] for k in have if k not in want and k[1] == "runs_on"}
    changed |= {k[0] for k in add if k[1] == "runs_on"}
    if drop:
        await session.execute(text("DELETE FROM infra_relations WHERE id = ANY(:i)"), {"i": drop})
    if add:
        await session.execute(
            text(
                "INSERT INTO infra_relations (from_device_id, kind, to_device_id, to_object_id, "
                "source, binding_id) SELECT x.f, x.k, x.td, x.tobj, 'vsphere', :b "
                "FROM jsonb_to_recordset(CAST(:rows AS jsonb)) AS x(f int, k text, td int, "
                "tobj bigint) ON CONFLICT DO NOTHING"
            ),
            {
                "b": bid,
                "rows": json.dumps(
                    [{"f": f, "k": k, "td": td, "tobj": to} for f, k, td, to in add]
                ),
            },
        )
    return changed


async def _sensor_ids(session: Any, device_ids: set[int]) -> list[int]:
    return [
        int(r.id)
        for r in await session.execute(
            text("SELECT id FROM sensors WHERE device_id = ANY(:d) AND enabled ORDER BY id"),
            {"d": sorted(device_ids)},
        )
    ]


# ------------------------------------------------------------------ follow / counts / purge
async def _follow(
    session: Any,
    rt: Any,
    st: InventoryState,
    bid: int,
    rows: dict[str, _Row],
    delta: InventoryDelta,
    at: datetime,
    values: Mapping[str, Any],
) -> bool:
    horizon = int(values.get("infra_maintenance_follow_horizon_s", 3600))
    on = bool(values.get("infra_maintenance_follows_host", True))
    flipped = {c.ref for c in delta.changed if "maintenance" in c.attrs}
    flipped |= {o.ref for o in delta.added if o.type == "host"}
    due = at.timestamp() - st.follow_checked.get(bid, 0.0) >= horizon / 4
    hosts = [
        r
        for r in rows.values()
        if r.type == "host" and r.device_id is not None and (r.ref in flipped or due)
    ]
    if due:
        st.follow_checked[bid] = at.timestamp()
        known = {r.ref for r in hosts}
        for r in await session.execute(
            text(
                "SELECT id, ref, name, device_id, attributes FROM infra_objects "
                "WHERE binding_id = :b AND type = 'host' AND device_id IS NOT NULL "
                "AND (attributes->>'maintenance' = 'true' OR attributes ? :k)"
            ),
            {"b": bid, "k": follow.MEMORY_KEY},
        ):
            if r.ref not in known:
                hosts.append(
                    _Row(
                        int(r.id),
                        r.ref,
                        "host",
                        r.name,
                        None,
                        None,
                        dict(r.attributes or {}),
                        r.device_id,
                        None,
                        None,
                    )  # fmt: skip
                )
    changed = False
    for r in hosts:
        mem = r.attributes.get(follow.MEMORY_KEY)
        facts = follow.HostFacts(
            object_id=int(r.id or 0),
            device_id=r.device_id if r.deleted_at is None else None,
            name=r.name,
            in_maintenance=r.attributes.get("maintenance") is True and r.deleted_at is None,
            entered_at=at,
            remembered=int(mem) if isinstance(mem, int) else None,
        )
        changed |= await follow.sync_host(session, facts, at, horizon, on)
    return changed


async def _counts(session: Any, bid: int, delta: InventoryDelta) -> None:
    await session.execute(
        text(
            """
            INSERT INTO infra_vsphere_sources AS s (binding_id, inventory_counts, last_update_at)
            VALUES (:b, CAST(:c AS jsonb) || COALESCE((
                SELECT jsonb_object_agg('removed_' || k, n) FROM (
                    SELECT CASE WHEN type = 'vm' AND attributes @> '{"template": true}'
                                THEN 'template' ELSE type END AS k, count(*) AS n
                    FROM infra_objects
                    WHERE binding_id = :b AND deleted_at IS NOT NULL GROUP BY 1) x),
                '{}'::jsonb), now())
            ON CONFLICT (binding_id) DO UPDATE SET inventory_counts = EXCLUDED.inventory_counts,
                last_update_at = EXCLUDED.last_update_at
            """
        ),
        {"b": bid, "c": json.dumps(delta.counts)},
    )


async def _purge(
    session: Any, st: InventoryState, bid: int, at: datetime, values: Mapping[str, Any]
) -> None:
    if at.timestamp() - st.purged.get(bid, 0.0) < PURGE_EVERY_S:
        return
    st.purged[bid] = at.timestamp()
    days = int(values.get("infra_inventory_removed_retention_days", 30))
    await purge_removed(session, bid, at - timedelta(days=days))


async def purge_removed(session: Any, bid: int, before: datetime) -> int:
    """Removed objects past the retention, never a row that still has a device (D17)."""
    res = await session.execute(
        text(
            "DELETE FROM infra_objects WHERE binding_id = :b AND deleted_at IS NOT NULL "
            "AND deleted_at < :t AND device_id IS NULL"
        ),
        {"b": bid, "t": before},
    )
    return int(res.rowcount or 0)


async def mirror_via_state(session: Any, vc_device_id: int, source: str) -> None:
    """[S1-08] The host devices collecting through this vCenter show its collection state."""
    await session.execute(
        text(
            """
            INSERT INTO infra_collection_state AS s (device_id, source, state, last_success_at,
                last_attempt_at, error_step, error_class, error, auth_failures, credential_ref)
            SELECT DISTINCT v.device_id, c.source, c.state, c.last_success_at, c.last_attempt_at,
                c.error_step, c.error_class, c.error, 0, c.credential_ref
            FROM infra_collection_state c
            JOIN template_bindings b ON b.device_id = c.device_id AND b.via_binding_id IS NULL
            JOIN template_bindings v ON v.via_binding_id = b.id AND v.device_id <> c.device_id
            WHERE c.device_id = :d AND c.source = :s
            ON CONFLICT (device_id, source) DO UPDATE SET state = EXCLUDED.state,
                last_success_at = EXCLUDED.last_success_at,
                last_attempt_at = EXCLUDED.last_attempt_at, error_step = EXCLUDED.error_step,
                error_class = EXCLUDED.error_class, error = EXCLUDED.error,
                credential_ref = EXCLUDED.credential_ref
            """
        ),
        {"d": vc_device_id, "s": source},
    )


# ------------------------------------------------------------------ events / after commit
async def _event(session: Any, c: Change, dev: Any, at: datetime) -> Any:
    from netmon.services import events as events_svc

    return await events_svc.add_event(
        session,
        "infra_object_change",
        c.message(),
        time=at,
        device_id=dev.id,
        device_name=dev.name,
        group_id=dev.group_id,
    )


def after_commit(rt: Any, outcomes: list[Outcome]) -> None:
    from netmon.services import events as events_svc

    st = state_of(rt)
    for o in outcomes:  # [S1-11] condition sensors (B1)
        for u in o.sensor_updates:
            rt.hub.broadcast("sensor.update", u)
    from netmon.infra.inventory import vsphere_bind  # [S1-14] a bind-time host choice (B1)

    vsphere_bind.after_inventory(rt, [o.binding_id for o in outcomes])
    events = [e for o in outcomes for e in o.events]
    if events:
        events_svc.published(rt, events)
    run_soon = sorted({s for o in outcomes for s in o.run_soon})
    if run_soon and getattr(rt, "scheduler", None) is not None:
        rt.scheduler.run_soon(run_soon)
    if any(o.runs_on_changed for o in outcomes):
        cascade = getattr(rt, "cascade", None)
        if cascade is not None:
            cascade.invalidate()
    maint = getattr(rt, "maintenance", None)
    if maint is not None:
        if any(o.maintenance_changed for o in outcomes):
            rt.spawn(maint.reload())
        elif any(o.runs_on_changed for o in outcomes):
            maint.request()
    for o in outcomes:
        if o.new_hosts:  # [S1-10] queued: runs in its own transactions, never in this batch
            from netmon.infra.inventory import hosts

            rt.spawn(hosts.auto_add(rt, o.binding_id))
        if o.rule_candidates:  # [S1-13] queued: the rules run in their own transactions
            from netmon.infra.inventory import rules

            rt.spawn(rules.evaluate(rt, o.binding_id, o.rule_candidates))
    for o in outcomes:
        f = st.frames.setdefault(o.binding_id, _Frame())
        f.added += o.frame.added
        f.changed += o.frame.changed
        f.removed += o.frame.removed
        f.conditions_changed += o.frame.conditions_changed
        _frame_soon(rt, st, o.binding_id)


def _frame_soon(rt: Any, st: InventoryState, bid: int) -> None:
    f = st.frames.get(bid)
    if f is None or not f.any() or bid in st.frame_timers:
        return
    wait = FRAME_DEBOUNCE_S - (time.monotonic() - st.frame_sent.get(bid, float("-inf")))
    if wait <= 0:
        _send_frame(rt, st, bid)
        return
    loop = asyncio.get_running_loop()
    st.frame_timers[bid] = loop.call_later(wait, _timer_fired, rt, st, bid)


def _timer_fired(rt: Any, st: InventoryState, bid: int) -> None:
    st.frame_timers.pop(bid, None)
    _send_frame(rt, st, bid)


def _send_frame(rt: Any, st: InventoryState, bid: int) -> None:
    f = st.frames.pop(bid, None)
    if f is None or not f.any():
        return
    st.frame_sent[bid] = time.monotonic()
    rt.hub.broadcast_topic(
        f"bindings:{bid}",
        "infra.inventory",
        {"binding_id": bid, **dataclasses.asdict(f)},
    )
