"""[ops] `tree.move` (architecture § 18.6): POST /api/tree/move as an operation, without the
synchronous ceiling. All or nothing in one transaction, exactly as the endpoint
(`services.tree_move.apply_move`). The plan is recomputed under the lock; a different plan than
the checked one fails the operation with `conflict` and moves nothing. Cancel works until the
commit starts (rollback, nothing moved); then `409 not_cancellable`."""

from __future__ import annotations

from typing import Any

from netmon.api.errors import ApiError
from netmon.operations.kinds.existing import params_loc, result, target
from netmon.operations.registry import Plan, StartContext
from netmon.operations.warnings import from_move_warnings
from netmon.schemas import TreeMoveIn
from netmon.services.status import load_inventory
from netmon.services.tree_move import MoveCancelled, MoveConflict, apply_move, plan_move


class TreeMoveHandler:
    model = TreeMoveIn
    slot = None

    async def precheck(self, ctx: StartContext, data: TreeMoveIn) -> Plan:
        inv = await load_inventory(ctx.session)
        try:
            plan = plan_move(inv, data.device_ids, data.group_ids, data.target_group_id)
        except ApiError as exc:
            raise params_loc(exc) from None
        tgt = plan.target_group_id
        name = None if tgt is None else str(inv.groups[tgt]["name"])
        return Plan(
            params={
                "devices": len(set(data.device_ids)),
                "groups": len(set(data.group_ids)),
                "target_group_name": name,
            },
            target=target("group", tgt, name) if tgt is not None else None,
            total=len(plan.devices) + len(plan.groups),
            result=result("group", tgt) if tgt is not None else None,
            extra={"data": data, "plan": plan},
        )

    async def run(self, ctx: StartContext, handle: Any, plan: Plan) -> None:
        data: TreeMoveIn = plan.extra["data"]
        checked = plan.extra["plan"]
        skipped = len(checked.skipped_devices) + len(checked.skipped_groups) if checked else 0
        handle.progress(0, counters={"moved_devices": 0, "moved_groups": 0, "skipped": skipped})
        async with ctx.rt.sessionmaker() as session:
            try:
                moved = await apply_move(
                    ctx.rt,
                    session,
                    ctx.audit,
                    data.device_ids,
                    data.group_ids,
                    data.target_group_id,
                    expect=checked,
                    op=handle,
                )
            except MoveCancelled:
                await session.rollback()
                handle.progress(0, counters=_none(skipped))  # rolled back: nothing is done
                await handle.finish("cancelled", counters=_none(skipped))
                return
            except (MoveConflict, ApiError) as exc:
                await session.rollback()
                handle.progress(0, counters=_none(skipped))
                await handle.finish(
                    "failed",
                    error_code="conflict",
                    error=getattr(exc, "message", None)
                    or "The tree changed since the move was checked; nothing was moved",
                    counters=_none(skipped),
                )
                return
        # [infra-S7] NL-V 5: the move is done, never refused; the notice goes with the operation
        handle.warn(from_move_warnings(moved.warnings))
        await handle.finish(
            "succeeded",
            counters={
                "moved_devices": len(moved.devices),
                "moved_groups": len(moved.groups),
                "skipped": len(moved.skipped_devices) + len(moved.skipped_groups),
            },
        )


def _none(skipped: int) -> dict[str, int]:
    return {"moved_devices": 0, "moved_groups": 0, "skipped": skipped}


HANDLER = TreeMoveHandler()
