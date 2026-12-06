"""[infra-S1] Lock order of a vSphere source (QA defect D1); the infra lock order, root first.

**The order (normative; architecture § IT.3.14).** Locks follow the foreign keys from the root
to the leaves, never the reverse:

1. `groups` (FOR KEY SHARE, ascending ids);
2. `devices` (FOR KEY SHARE, ascending ids) — `services.sensors.lock_device_roots` /
   `lock_roots` (the network line's "root first");
3. `template_bindings`: the binding **root** (a via-binding's `via_binding_id`, else the binding;
   every template) — `lock_batch` / `lock_binding_roots` / `lock_binding_root` / `share_sources` /
   `share_binding`, or `lock_for_delete` (FOR UPDATE; a delete that removes devices takes them
   FOR UPDATE in step 2, `lock_devices_for_delete`);
4. the leaves: `sensors`, the `infra_*` rows, alert rows, and only then the rows with a foreign
   key to a device or group (events, device incidents).

One set per level, each in ascending id order, never interleaved. These helpers take steps 1-3
themselves (`lock_devices_first`); a caller takes nothing before them.

Why: every leaf cascades from its device (`ON DELETE CASCADE`) and an INSERT of an event takes
FOR KEY SHARE on the event's device and group. A transaction that locks a leaf (a sensor, an
`infra_*` row) and then writes an event takes leaf → device; `DELETE FROM devices` takes device
→ (cascade) template_bindings → leaves. Root first, both wait in the same order: no 40P01.

The foreign keys (migrations 0026–0041; models/infra*.py) that fix the order:
- `devices.group_id` → groups (CASCADE); `sensors.device_id` → devices (CASCADE);
- `template_bindings.device_id` → devices (CASCADE); `template_bindings.via_binding_id` →
  template_bindings (the root);
- → devices (CASCADE): `infra_collection_state`, `infra_instance_sets`, `infra_relations`
  (`from_device_id`, `to_device_id`), `infra_objects.source_device_id`, `infra_winrm_hosts`;
- → template_bindings (CASCADE): `infra_instance_sets`, `infra_query_cursors`,
  `infra_relations`, `infra_objects`, `infra_inventory_conditions`, `infra_promotion_rules`,
  `infra_vsphere_sources`, `infra_storage_sources`, `infra_sql_sources`,
  `infra_cluster_sources`, `infra_exchange_orgs`, `infra_sharepoint_farms`;
- → infra_instance_sets (CASCADE): `infra_instances`; → infra_objects (CASCADE):
  `infra_relations.to_object_id`;
- SET NULL (an UPDATE of the child on delete, the same cascade order): `infra_objects.device_id`,
  `infra_instances.sensor_id`, `infra_inventory_conditions.sensor_id`,
  `infra_cluster_sources.collection_device_id`, `infra_sharepoint_farms.seed_device_id`,
  `infra_vsphere_sources.hosts_group_id`, `infra_promotion_rules.group_id`;
- `infra_vendor_event_fields.event_id` → events (CASCADE).
So a binding is below its device, never above it: binding → device is the inverted order.

The vSphere part (QA D1):

The binding row of a vCenter or standalone ESXi binding is locked **first** by every
transaction that writes its inventory, or that deletes it:
- `FOR KEY SHARE` for the collector's batch (`share_sources`, before its sensor locks) and for
  the host additions (`share_binding`).
- `FOR UPDATE` for the binding delete (`lock_for_delete`).

The delete waits for a batch in progress. A batch that starts after the delete has committed
finds the binding gone: it writes no inventory, and the deleted devices' sensors are no longer
there to write. Two writers never block each other, because `KEY SHARE` locks are shared."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable
from typing import Any

from sqlalchemy import text

VSPHERE_TEMPLATES = ("vmware_vcenter", "vmware_esxi_host")


async def _devices_of(
    session: Any, binding_ids: Iterable[int], sensor_ids: Iterable[int]
) -> set[int]:
    """The devices of these bindings (and of their roots) and of these sensors: one read."""
    b, sids = sorted({int(x) for x in binding_ids}), sorted({int(x) for x in sensor_ids})
    if not b and not sids:
        return set()
    rows = await session.execute(
        text(
            "SELECT device_id FROM template_bindings WHERE id = ANY(:b) UNION "
            "SELECT r.device_id FROM template_bindings x JOIN template_bindings r "
            "ON r.id = x.via_binding_id WHERE x.id = ANY(:b) UNION "
            "SELECT device_id FROM sensors WHERE id = ANY(:s)"
        ),
        {"b": b, "s": sids},
    )
    return {int(r[0]) for r in rows if r[0] is not None}


async def share_groups(session: Any, group_ids: Iterable[int]) -> set[int]:
    """Step 1 alone: FOR KEY SHARE on these groups (ascending ids), for a transaction that
    creates devices in them (a deleted group would otherwise fail the device INSERT on its
    foreign key). The caller takes no lock below step 1 before it (a caller that locks a
    binding first passes these groups to `share_binding(group_ids=…)`, which takes them in its
    own step 1; this call then only re-reads them). Returns the groups that exist."""
    ids = sorted({int(g) for g in group_ids})
    if not ids:
        return set()
    rows = await session.execute(
        text("SELECT id FROM groups WHERE id = ANY(:g) ORDER BY id FOR KEY SHARE"), {"g": ids}
    )
    return {int(r[0]) for r in rows}


async def lock_devices_first(
    session: Any,
    *,
    binding_ids: Iterable[int] = (),
    device_ids: Iterable[int] = (),
    sensor_ids: Iterable[int] = (),
    group_ids: Iterable[int] = (),
) -> set[int]:
    """Steps 1-2 of the order: FOR KEY SHARE on the groups, then the devices (ascending ids) of
    these bindings (their roots included), devices and sensors — `services.sensors.
    lock_device_roots`, before any binding or leaf lock. `group_ids`: more groups for step 1
    (the groups the transaction creates devices in), taken in the same ascending statement.
    Returns the devices that still exist."""
    from netmon.services.sensors import lock_device_roots

    ids = {int(d) for d in device_ids} | await _devices_of(session, binding_ids, sensor_ids)
    return await lock_device_roots(session, ids, group_ids)


async def lock_devices_for_delete(
    session: Any, keep: Iterable[int], delete: Iterable[int]
) -> set[int]:
    """Steps 1-2 for a delete that removes devices itself (an unbind with `devices=delete`):
    the groups FOR KEY SHARE, then **all** the operation's devices in one ascending pass — FOR
    UPDATE for those it deletes, FOR KEY SHARE for the rest (no upgrade within one call; a later
    round of `lock_unbind` may take FOR UPDATE on a device it holds FOR KEY SHARE — an upgrade
    of a device row, still inside the device step, so within the order)."""
    gone = {int(d) for d in delete}
    ids = sorted(gone | {int(d) for d in keep})
    if not ids:
        return set()
    groups = (
        await session.execute(
            text("SELECT DISTINCT group_id FROM devices WHERE id = ANY(:d)"), {"d": ids}
        )
    ).scalars()
    gids = sorted({int(g) for g in groups if g is not None})
    if gids:
        await session.execute(
            text("SELECT id FROM groups WHERE id = ANY(:g) ORDER BY id FOR KEY SHARE"),
            {"g": gids},
        )
    locked: set[int] = set()
    run: list[int] = []
    for i, d in enumerate(ids):  # runs of one mode, each statement in id order
        run.append(d)
        nxt = ids[i + 1] if i + 1 < len(ids) else None
        if nxt is None or (nxt in gone) != (d in gone):
            mode = "FOR UPDATE" if d in gone else "FOR KEY SHARE"
            rows = await session.execute(
                text(f"SELECT id FROM devices WHERE id = ANY(:d) ORDER BY id {mode}"), {"d": run}
            )
            locked |= {int(r[0]) for r in rows}
            run = []
    return locked


async def share_sources(session: Any, device_ids: Iterable[int]) -> set[int]:
    """`FOR KEY SHARE` on the vSphere source bindings of these devices, in id order (their
    devices first). Returns the ids of the bindings that still exist."""
    ids = sorted(set(device_ids))
    if not ids:
        return set()
    await lock_devices_first(session, device_ids=ids)
    rows = await session.execute(
        text(
            "SELECT id FROM template_bindings WHERE device_id = ANY(:d) AND via_binding_id IS NULL "
            "AND template_id = ANY(:t) ORDER BY id FOR KEY SHARE"
        ),
        {"d": ids, "t": list(VSPHERE_TEMPLATES)},
    )
    return {int(r[0]) for r in rows}


async def share_binding(session: Any, binding_id: int, group_ids: Iterable[int] = ()) -> bool:
    """`FOR KEY SHARE` on one source binding (its device and group first); False when it is
    gone. `group_ids`: the groups the caller will create devices in, locked in step 1 with the
    device's group (never after the binding: a group delete holds the group and waits for the
    device's group below it, the caller would hold that one and wait for the group — 40P01)."""
    await lock_devices_first(session, binding_ids=[binding_id], group_ids=group_ids)
    r = await session.execute(
        text("SELECT id FROM template_bindings WHERE id = :b FOR KEY SHARE"), {"b": binding_id}
    )
    return r.first() is not None


async def lock_batch(
    session: Any,
    *,
    device_ids: Iterable[int],
    sensor_ids: Iterable[int],
    binding_ids: Iterable[int],
    vsphere_device_ids: Iterable[int] = (),
    inventory_device_ids: Iterable[int] = (),
) -> set[int]:
    """A collector batch, before its sensor locks: the groups and devices (of its results, its
    sensors and its bindings), then FOR KEY SHARE on **every** binding it writes for (whatever
    the template), their roots and the vSphere source bindings of its vSphere results — one
    ascending statement. A binding delete (FOR UPDATE, `lock_for_delete`) waits for the batch,
    or the batch waits for it and finds the binding gone. `inventory_device_ids`: the vSphere
    sources whose inventory the batch writes — the devices linked to their objects (host
    devices, promoted VMs) are locked in the device step too (the inventory writes rows that
    reference them: relations, objects, maintenance). Returns the bindings locked."""
    b = sorted({int(x) for x in binding_ids})
    vs = sorted({int(x) for x in vsphere_device_ids})
    inv = sorted({int(x) for x in inventory_device_ids})
    linked: set[int] = set()
    if inv:
        rows = await session.execute(
            text(
                "SELECT DISTINCT o.device_id FROM infra_objects o JOIN template_bindings s "
                "ON s.id = o.binding_id WHERE s.device_id = ANY(:d) AND s.via_binding_id IS NULL "
                "AND s.template_id = ANY(:t) AND o.device_id IS NOT NULL"
            ),
            {"d": inv, "t": list(VSPHERE_TEMPLATES)},
        )
        linked = {int(r[0]) for r in rows}
    await lock_devices_first(
        session, binding_ids=b, device_ids=[*device_ids, *vs, *linked], sensor_ids=sensor_ids
    )
    if not b and not vs:
        return set()
    rows = await session.execute(
        text(
            "SELECT id FROM template_bindings WHERE id = ANY(:b) OR id IN (SELECT via_binding_id "
            "FROM template_bindings WHERE id = ANY(:b)) OR (device_id = ANY(:d) AND "
            "via_binding_id IS NULL AND template_id = ANY(:t)) ORDER BY id FOR KEY SHARE"
        ),
        {"b": b, "d": vs, "t": list(VSPHERE_TEMPLATES)},
    )
    return {int(r[0]) for r in rows}


async def lock_for_delete(
    session: Any, binding_id: int, delete_device_ids: Iterable[int] = ()
) -> bool:
    """The binding delete, before it touches anything else: its devices (the binding's, its
    via-bindings', FOR KEY SHARE; the devices the unbind deletes, FOR UPDATE — one ascending
    pass, `lock_devices_for_delete`), then `FOR UPDATE` on the binding. False when it is
    gone."""
    rows = await session.execute(
        text("SELECT device_id FROM template_bindings WHERE id = :b OR via_binding_id = :b"),
        {"b": binding_id},
    )
    gone = {int(d) for d in delete_device_ids}
    keep = {int(r[0]) for r in rows} - gone
    await lock_devices_for_delete(session, keep, gone)
    r = await session.execute(
        text("SELECT id FROM template_bindings WHERE id = :b FOR UPDATE"), {"b": binding_id}
    )
    return r.first() is not None


# the bounds of the unbind's lock loop are settings (services.settings INFRA_LIMITS):
# `infra_unbind_max_rounds` (device-locking rounds per attempt), `infra_unbind_max_restarts`
# (whole-attempt restarts before 409 unbind_plan_changed), `infra_unbind_backoff_ms` (wait
# before restart 1, doubled for each next one)
UNBIND_SETTINGS = (
    "infra_unbind_max_rounds",
    "infra_unbind_max_restarts",
    "infra_unbind_backoff_ms",
)


def unbind_backoff_s(backoff_ms: int, restart: int) -> float:
    """The wait before restart `restart` (1, 2, ...): the base, doubled per restart."""
    return max(0, int(backoff_ms)) * (2 ** max(0, restart - 1)) / 1000.0


class UnbindRestart(Exception):  # noqa: N818 - a control-flow signal, not an error
    """The unbind's plan moved (a device after the binding lock, or more device rounds than
    `infra_unbind_max_rounds`): every lock was released (rollback); the caller restarts the
    whole attempt from scratch (`api.bindings.delete_binding`), at most
    `infra_unbind_max_restarts` times."""


UNBIND_PLAN_CHANGED_L10N = {
    "en": "The devices of this source changed while it was being removed. Try again.",
    "he": "ההתקנים של מקור זה השתנו בזמן ההסרה. נסו שוב.",
}


def unbind_plan_changed(binding_id: int) -> Exception:
    """`409 unbind_plan_changed`: the unbind's device plan kept changing through every restart
    (`lock_unbind`, `infra_unbind_max_restarts`)."""
    from netmon.api.errors import ApiError

    msg = UNBIND_PLAN_CHANGED_L10N
    return ApiError(409, "unbind_plan_changed", msg["en"],
                    [{"binding_id": binding_id, "message_l10n": dict(msg)}])  # fmt: skip


async def lock_unbind(
    session: Any,
    binding_id: int,
    plan: Callable[[], Awaitable[Any]],
    deletes_devices: bool,
    max_rounds: int = 3,
) -> Any:
    """The delete of a binding whose unbind plan names devices (a vCenter / ESXi source, a
    cluster): a bounded loop, root first, never the old order. Each round reads the plan
    (`plan()`: an object with `created` device ids) and locks the devices not yet locked —
    the groups, then those devices ascending: FOR UPDATE for those a `devices=delete` unbind
    removes, FOR KEY SHARE for the binding's and its via-bindings' devices. Once a read names
    no new device, the binding row is locked FOR UPDATE and the plan read once more; it is
    returned when nothing new appeared. A later round locks devices while holding earlier
    device locks — still devices before the binding and the leaves, so within the order: the
    rows a concurrent writer waits for are only ever devices we hold, and it holds no binding
    or leaf lock we need before its own device step. More than `max_rounds` device rounds (the
    plan keeps growing), or a device appearing after the binding lock (e.g. a promotion that
    held the binding's KEY SHARE commits a new device while we wait for the binding; a device
    may not be locked after the binding): rollback (every lock released) and `UnbindRestart` —
    the caller restarts the whole attempt, bounded, and answers `409 unbind_plan_changed` only
    when the restarts run out. None when the binding is gone."""
    locked: set[int] = set()  # every device locked (either mode)
    locked_gone: set[int] = set()  # the subset locked FOR UPDATE
    rounds = 0
    while True:
        p = await plan()
        rows = await session.execute(
            text("SELECT device_id FROM template_bindings WHERE id = :b OR via_binding_id = :b"),
            {"b": binding_id},
        )
        gone = {int(d) for d in (p.created if deletes_devices else [])}
        keep = {int(r[0]) for r in rows} - gone
        new_gone, new_keep = gone - locked_gone, keep - locked
        if new_gone or new_keep:
            if rounds >= max_rounds:
                await session.rollback()
                raise UnbindRestart(binding_id)
            rounds += 1
            await lock_devices_for_delete(session, new_keep, new_gone)
            locked |= new_keep | new_gone
            locked_gone |= new_gone
            continue
        r = await session.execute(
            text("SELECT id FROM template_bindings WHERE id = :b FOR UPDATE"),
            {"b": binding_id},
        )
        if r.first() is None:
            return None
        p = await plan()
        if {int(d) for d in (p.created if deletes_devices else [])} <= locked_gone:
            return p
        await session.rollback()  # a device after the binding lock would invert the order
        raise UnbindRestart(binding_id)


# ------------------------------------------------------------------ any binding: its root
# QA D1 (second path), extended to every template: every infra write for a binding takes, after
# its devices, the lock of the binding's **root** (a via-binding's `via_binding_id`, else the
# binding itself) before any other write:
# - `FOR KEY SHARE` when it writes rows of the binding (sensors, infra_* rows, a via-binding row);
# - `FOR NO KEY UPDATE` when it updates the root row itself (probe / support pass / upgrade /
#   params): an UPDATE that does not change a key column takes exactly this lock, so taking it
#   first never upgrades a lock while the delete waits.
# Updating a via-binding row re-checks its `via_binding_id` foreign key (`FOR KEY SHARE` on
# the root), which is why that root lock must come first (the probe deadlock of QA's i15).
_ROOTS = (
    "SELECT DISTINCT r.id FROM template_bindings b JOIN template_bindings r "
    "ON r.id = COALESCE(b.via_binding_id, b.id) WHERE b.id = ANY(:ids)"
)
MODES = {"key_share": "FOR KEY SHARE", "no_key_update": "FOR NO KEY UPDATE"}


async def roots_of(session: Any, binding_ids: Iterable[int]) -> list[int]:
    ids = sorted({int(b) for b in binding_ids})
    if not ids:
        return []
    rows = await session.execute(text(_ROOTS), {"ids": ids})
    return sorted(int(r[0]) for r in rows)


async def lock_binding_roots(
    session: Any,
    binding_ids: Iterable[int],
    mode: str = "key_share",
    *,
    sensor_ids: Iterable[int] = (),
) -> set[int]:
    """Lock the roots of `binding_ids` (their devices and groups first, with the devices of
    `sensor_ids` the caller then locks, in one pass; then the roots in id order), whatever the
    template. Returns the roots still present."""
    ids = sorted({int(b) for b in binding_ids})
    sids = sorted({int(s) for s in sensor_ids})
    if not ids and not sids:
        return set()
    await lock_devices_first(session, binding_ids=ids, sensor_ids=sids)
    roots = await roots_of(session, ids)
    if not roots:
        return set()
    rows = await session.execute(
        text(f"SELECT id FROM template_bindings WHERE id = ANY(:r) ORDER BY id {MODES[mode]}"),
        {"r": roots},
    )
    return {int(r[0]) for r in rows}


async def lock_binding_root(session: Any, binding_id: int, *, updates_self: bool = False) -> bool:
    """Lock the root of one binding (its devices and groups first) before writing for it.
    `updates_self`: the caller updates this binding's own row (a root then takes `FOR NO KEY
    UPDATE`). False when the binding (or its root) is gone — the caller stops."""
    roots = await roots_of(session, [binding_id])
    if not roots:  # gone
        return False
    mode = "no_key_update" if updates_self and roots == [binding_id] else "key_share"
    if not await lock_binding_roots(session, [binding_id], mode):
        return False
    r = await session.execute(
        text("SELECT 1 FROM template_bindings WHERE id = :b"), {"b": binding_id}
    )
    return r.first() is not None
