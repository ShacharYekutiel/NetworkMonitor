"""[infra-S1] Lock order of a vSphere source (QA defect D1). `lock_binding_roots` /
`lock_binding_root` lock template_bindings roots; `services.sensors.lock_roots` /
`lock_device_roots` (the network line) lock groups and devices: two mechanisms, two names.

The binding row of a vCenter or standalone ESXi binding is locked **first** by every
transaction that writes its inventory, or that deletes it:
- `FOR KEY SHARE` for the collector's batch (`share_sources`, before its sensor locks) and for
  the host additions (`share_binding`).
- `FOR UPDATE` for the binding delete (`lock_for_delete`).

The delete waits for a batch in progress. A batch that starts after the delete has committed
finds the binding gone: it writes no inventory, and the deleted devices' sensors are no longer
there to write. Two writers never block each other, because `KEY SHARE` locks are shared."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from sqlalchemy import text

VSPHERE_TEMPLATES = ("vmware_vcenter", "vmware_esxi_host")


async def share_sources(session: Any, device_ids: Iterable[int]) -> set[int]:
    """`FOR KEY SHARE` on the vSphere source bindings of these devices, in id order. Returns
    the ids of the bindings that still exist."""
    ids = sorted(set(device_ids))
    if not ids:
        return set()
    rows = await session.execute(
        text(
            "SELECT id FROM template_bindings WHERE device_id = ANY(:d) AND via_binding_id IS NULL "
            "AND template_id = ANY(:t) ORDER BY id FOR KEY SHARE"
        ),
        {"d": ids, "t": list(VSPHERE_TEMPLATES)},
    )
    return {int(r[0]) for r in rows}


async def share_binding(session: Any, binding_id: int) -> bool:
    """`FOR KEY SHARE` on one source binding; False when it is gone."""
    r = await session.execute(
        text("SELECT id FROM template_bindings WHERE id = :b FOR KEY SHARE"), {"b": binding_id}
    )
    return r.first() is not None


async def lock_for_delete(session: Any, binding_id: int) -> None:
    """`FOR UPDATE` on the binding before the delete touches anything else."""
    await session.execute(
        text("SELECT id FROM template_bindings WHERE id = :b FOR UPDATE"), {"b": binding_id}
    )


# ------------------------------------------------------------------ any binding of a source
# QA D1 (second path): every infra write that can run while a vSphere binding is deleted takes
# the lock of the binding's **root** (the vCenter / standalone ESXi binding; a via-binding's
# `via_binding_id`) before any other write:
# - `FOR KEY SHARE` when it writes rows of the binding (sensors, infra_* rows, a via-binding row);
# - `FOR NO KEY UPDATE` when it updates the root row itself (probe / support pass / upgrade /
#   params): an UPDATE that does not change a key column takes exactly this lock, so taking it
#   first never upgrades a lock while the delete waits.
# Updating a via-binding row re-checks its `via_binding_id` foreign key (`FOR KEY SHARE` on
# the root), which is why that root lock must come first (the probe deadlock of QA's i15).
_ROOTS = (
    "SELECT DISTINCT r.id FROM template_bindings b JOIN template_bindings r "
    "ON r.id = COALESCE(b.via_binding_id, b.id) WHERE b.id = ANY(:ids) "
    "AND r.via_binding_id IS NULL AND r.template_id = ANY(:t)"
)
MODES = {"key_share": "FOR KEY SHARE", "no_key_update": "FOR NO KEY UPDATE"}


async def roots_of(session: Any, binding_ids: Iterable[int]) -> list[int]:
    ids = sorted({int(b) for b in binding_ids})
    if not ids:
        return []
    rows = await session.execute(text(_ROOTS), {"ids": ids, "t": list(VSPHERE_TEMPLATES)})
    return sorted(int(r[0]) for r in rows)


async def lock_binding_roots(
    session: Any, binding_ids: Iterable[int], mode: str = "key_share"
) -> set[int]:
    """Lock the vSphere roots of `binding_ids` (id order). Returns the roots still present.
    Bindings outside the vSphere family need no lock (the binding delete of those is not
    concurrent with an inventory) and are ignored."""
    roots = await roots_of(session, binding_ids)
    if not roots:
        return set()
    rows = await session.execute(
        text(f"SELECT id FROM template_bindings WHERE id = ANY(:r) ORDER BY id {MODES[mode]}"),
        {"r": roots},
    )
    return {int(r[0]) for r in rows}


async def lock_binding_root(session: Any, binding_id: int, *, updates_self: bool = False) -> bool:
    """Lock the root of one binding before writing for it. `updates_self`: the caller updates
    this binding's own row (a root then takes `FOR NO KEY UPDATE`). False when the binding (or
    its root) is gone — the caller stops."""
    roots = await roots_of(session, [binding_id])
    if not roots:  # not in the vSphere family, or gone
        r = await session.execute(
            text("SELECT 1 FROM template_bindings WHERE id = :b"), {"b": binding_id}
        )
        return r.first() is not None
    mode = "no_key_update" if updates_self and roots == [binding_id] else "key_share"
    if not await lock_binding_roots(session, roots, mode):
        return False
    r = await session.execute(
        text("SELECT 1 FROM template_bindings WHERE id = :b"), {"b": binding_id}
    )
    return r.first() is not None
