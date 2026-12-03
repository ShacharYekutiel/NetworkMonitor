"""[infra-S1] Lock order of a vSphere source (QA defect D1).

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
