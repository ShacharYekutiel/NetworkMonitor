"""[tree-move] Moving devices and groups between groups (`POST /api/tree/move`).

`plan_move()` is pure: it checks a request against the inventory and returns what moves, or
raises `ApiError` before anything is changed (all-or-nothing). The endpoint then applies the plan
the same way the single edits do (`PATCH /api/devices/{id}` with `group_id`, `PATCH
/api/groups/{id}` with `parent_id`): nothing is copied or rewritten on the moved items. What a
device inherits from its groups (SNMP / SSH credentials, dependency `inherit`, group maintenance
windows, home-map scope) is always resolved from the current ancestors, so after a move it
follows the new location; settings set on the item itself stay as they are.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any

from netmon.api.errors import ApiError
from netmon.services.status import Inventory


@dataclass
class MovePlan:
    target_group_id: int | None
    # (id, old group / parent) of what actually changes place
    devices: list[tuple[int, int]] = field(default_factory=list)
    groups: list[tuple[int, int | None]] = field(default_factory=list)
    # already in the target, or carried along by a moved ancestor group
    skipped_devices: list[int] = field(default_factory=list)
    skipped_groups: list[int] = field(default_factory=list)
    # [infra-S7] NL-V 5: set by apply_move, `vhost_credential_not_sent` per affected device
    warnings: list[dict[str, Any]] = field(default_factory=list)


def _unknown(loc: str, ids: list[tuple[int, int]], what: str) -> list[dict[str, Any]]:
    return [{"loc": ["body", loc, i], "msg": f"{what} {x} does not exist"} for i, x in ids]


def plan_move(
    inv: Inventory, device_ids: list[int], group_ids: list[int], target_group_id: int | None
) -> MovePlan:
    """Validate a move; raises ApiError (422 / 400 group_cycle / 409 conflict) on any problem."""
    dids = list(dict.fromkeys(device_ids))
    gids = list(dict.fromkeys(group_ids))
    if not dids and not gids:
        raise ApiError(
            422,
            "validation_error",
            "nothing to move",
            [{"loc": ["body"], "msg": "give at least one device_id or group_id"}],
        )
    details: list[dict[str, Any]] = []
    if target_group_id is not None and target_group_id not in inv.groups:
        details.append({"loc": ["body", "target_group_id"], "msg": "target group does not exist"})
    details += _unknown(
        "device_ids", [(i, x) for i, x in enumerate(device_ids) if x not in inv.devices], "device"
    )
    details += _unknown(
        "group_ids", [(i, x) for i, x in enumerate(group_ids) if x not in inv.groups], "group"
    )
    if details:
        raise ApiError(422, "validation_error", details[0]["msg"], details)
    if target_group_id is None and dids:
        raise ApiError(
            422,
            "validation_error",
            "a device must belong to a group; only groups can move to the top level",
            [{"loc": ["body", "target_group_id"], "msg": "devices need a target group"}],
        )

    # a group cannot go into itself or one of its own descendants
    chain = set(inv.ancestors(target_group_id)) if target_group_id is not None else set()
    cyclic = [g for g in gids if g in chain]
    if cyclic:
        raise ApiError(
            400,
            "group_cycle",
            "A group cannot be moved into itself or one of its own subgroups",
            [{"group_id": g} for g in cyclic],
        )

    plan = MovePlan(target_group_id)
    moved = set(gids)

    def carried(group_id: int | None, *, strict: bool) -> bool:
        """Inside a group that is moved too (it moves along with that group)."""
        if group_id is None:
            return False
        chain = inv.ancestors(group_id)
        return any(a in moved for a in (chain[1:] if strict else chain))

    for g in gids:
        if carried(g, strict=True):
            plan.skipped_groups.append(g)
        elif inv.groups[g]["parent_id"] == target_group_id:
            plan.skipped_groups.append(g)
        else:
            plan.groups.append((g, inv.groups[g]["parent_id"]))
    for d in dids:
        old = int(inv.devices[d]["group_id"])
        if carried(old, strict=False) or old == target_group_id:
            plan.skipped_devices.append(d)
        else:
            plan.devices.append((d, old))

    # group names are unique among siblings (case-insensitive), as for create / rename
    staying = {
        str(inv.groups[c]["name"]).lower(): c
        for c in inv.children.get(target_group_id, [])
        if c not in {g for g, _ in plan.groups}
    }
    clashes: list[dict[str, Any]] = []
    for g, _ in plan.groups:
        key = str(inv.groups[g]["name"]).lower()
        if key in staying:
            clashes.append({"field": "name", "group_id": g})
        staying[key] = g
    if clashes:
        raise ApiError(
            409,
            "conflict",
            "The target group already has a subgroup with this name",
            clashes,
        )
    return plan


# ---------------------------------------------------------------------------------------------
# Preview: what the move changes for the devices it touches (POST /api/tree/move/preview)


def _moved_view(inv: Inventory, plan: MovePlan) -> Inventory:
    """A copy of the inventory with the plan applied (groups / devices dicts only)."""
    groups = dict(inv.groups)
    devices = dict(inv.devices)
    for gid, _old in plan.groups:
        groups[gid] = {**groups[gid], "parent_id": plan.target_group_id}
    for did, _old in plan.devices:
        devices[did] = {**devices[did], "group_id": plan.target_group_id}
    return replace(inv, groups=groups, devices=devices)


def affected_devices(inv: Inventory, plan: MovePlan) -> list[int]:
    """The moved devices and every device inside a moved group (their group chain changes)."""
    out = [d for d, _ in plan.devices]
    for gid, _old in plan.groups:
        for g in inv.descendants(gid):
            out.extend(sorted(inv.group_devices.get(g, [])))
    return list(dict.fromkeys(out))


def _cred_side(inv: Inventory, kind: str, did: int) -> dict[str, Any]:
    """[profiles] also the profile that decides (null for manual / default / none)."""
    res = inv.resolution(kind, device_id=did)
    gid = res.group_id
    prof = res.mode == "profile"
    return {
        "source": res.source,
        "group_id": gid,
        "group_name": str(inv.groups[gid]["name"]) if gid is not None else None,
        "profile_id": res.profile_id if prof else None,
        "profile_name": (res.profile.name if res.profile is not None else None) if prof else None,
    }


def _dep_side(inv: Inventory, did: int) -> dict[str, Any]:
    from netmon.services.dependencies import effective_parent

    eff = effective_parent(inv, did)
    if eff is None:
        none = dict.fromkeys(("group_id", "group_name", "device_id", "device_name"))
        return {"source": "none", **none}
    return {
        "source": eff.source,
        "group_id": eff.group_id,
        "group_name": str(inv.groups[eff.group_id]["name"]) if eff.group_id is not None else None,
        "device_id": eff.device_id,
        "device_name": str(inv.devices[eff.device_id]["name"]),
    }


def _snmp_sensor_count(inv: Inventory, did: int) -> int:
    from netmon.poller.sensor_types import SENSOR_TYPES

    n = 0
    for sid in inv.device_sensors.get(did, []):
        tdef = SENSOR_TYPES.get(str(inv.sensors[sid].get("type")))
        if tdef is not None and tdef.requires_snmp:
            n += 1
    return n


def preview_effects(inv: Inventory, plan: MovePlan) -> dict[str, Any]:
    """For every device whose group chain changes, the effective inherited settings before and
    after: SNMP credentials source (device / group / default), SSH credentials source (device /
    group / none) and the effective dependency. Only real changes are listed, grouped by
    (setting, before, after); a device with its own setting never changes for that setting."""
    after_inv = _moved_view(inv, plan)
    devices = affected_devices(inv, plan)
    effects: dict[tuple[Any, ...], dict[str, Any]] = {}

    def add(setting: str, before: dict[str, Any], after: dict[str, Any], did: int) -> None:
        if before == after:
            return
        key = (setting, tuple(sorted(before.items())), tuple(sorted(after.items())))
        eff = effects.setdefault(
            key, {"setting": setting, "before": before, "after": after, "devices": []}
        )
        item: dict[str, Any] = {"id": did, "name": str(inv.devices[did]["name"])}
        if setting == "snmp":
            item["snmp_sensors"] = _snmp_sensor_count(inv, did)
        eff["devices"].append(item)

    for did in devices:
        add(
            "snmp",
            _cred_side(inv, "snmp", did),
            _cred_side(after_inv, "snmp", did),
            did,
        )
        add(
            "ssh",
            _cred_side(inv, "ssh", did),
            _cred_side(after_inv, "ssh", did),
            did,
        )
        add("dependency", _dep_side(inv, did), _dep_side(after_inv, did), did)
    order = {"snmp": 0, "ssh": 1, "dependency": 2}
    return {
        "devices_affected": len(devices),
        "effects": sorted(effects.values(), key=lambda e: order[e["setting"]]),
    }


# ---------------------------------------------------------------------------------------------
# Applying a move ([ops]: shared by POST /api/tree/move and the `tree.move` operation kind)


class MoveConflict(Exception):
    """[ops] The plan recomputed under the lock is not the one that was checked."""


class MoveCancelled(Exception):
    """[ops] The owner cancelled before the commit started (rolled back, nothing moved)."""


def plan_key(plan: MovePlan) -> tuple[Any, ...]:
    return (plan.target_group_id, tuple(plan.devices), tuple(plan.groups))


CHUNK = 1000  # [ops] moved rows per UPDATE / audit executemany


async def lock_move_roots(
    session: Any, device_ids: list[int], group_ids: list[int], target_group_id: int | None
) -> None:
    """[1.9] The dependency-writer roots of a move, FOR KEY SHARE in ascending order
    (`sensors.lock_device_roots`: groups, then devices), before any row is written: the moved
    devices, the devices the moved devices / groups depend on (`dependency_device_id`, and the
    device of `dependency_sensor_id`), the moved groups and the target group.

    A move writes several rows in one transaction (the groups, then the devices, chunk by
    chunk). When it takes a device P and a row that depends on P, it wrote that dependent
    before P, and `DELETE /api/devices/{P}` (P FOR UPDATE, then `reset_dependents` / the
    ON DELETE SET NULL of P's sensors) waited for the dependent while the move waited for P
    (40P01). Holding P first, the delete waits before it touches any dependent."""
    from sqlalchemy import text

    from netmon.services.sensors import lock_device_roots

    dids = sorted({int(d) for d in device_ids})
    gids = sorted({int(g) for g in group_ids})
    parents: set[int] = set()
    for table, ids in (("devices", dids), ("groups", gids)):
        if not ids:
            continue
        rows = await session.execute(
            text(
                f"SELECT r.dependency_device_id, s.device_id FROM {table} r "  # noqa: S608
                "LEFT JOIN sensors s ON s.id = r.dependency_sensor_id WHERE r.id = ANY(:ids)"
            ),
            {"ids": ids},
        )
        for dep_device, sensor_device in rows:
            parents.update(x for x in (dep_device, sensor_device) if x is not None)
    roots_g = set(gids) | ({target_group_id} if target_group_id is not None else set())
    await lock_device_roots(session, set(dids) | parents, roots_g)


async def apply_move(
    rt: Any,
    session: Any,
    ctx: Any,
    device_ids: list[int],
    group_ids: list[int],
    target_group_id: int | None,
    *,
    expect: MovePlan | None = None,
    op: Any = None,
) -> MovePlan:
    """All or nothing, one transaction (advisory lock 727004: one move at a time, so a
    concurrent move cannot slip a cycle past the checks). Same effect as the single edits: one
    audit row per moved item. Raises ApiError like `plan_move`; with `expect` (the plan the
    operation checked at its start) a different plan raises MoveConflict; with `op` a cancel
    request before the commit raises MoveCancelled (the caller rolls back).

    [ops] The rows move in chunks of CHUNK: one `UPDATE … WHERE id = ANY(:ids)` and one audit
    executemany per chunk (no per-item SELECT while the lock is held). Progress is reported
    only after the commit: before it nothing is done (all or nothing)."""
    from sqlalchemy import text

    from netmon.api.common import commit_or_conflict
    from netmon.services import audit
    from netmon.services import dependencies as deps
    from netmon.services.status import load_inventory

    await session.execute(text("SELECT pg_advisory_xact_lock(727004)"))
    await lock_move_roots(session, device_ids, group_ids, target_group_id)
    inv = await load_inventory(session)
    plan = plan_move(inv, device_ids, group_ids, target_group_id)
    if expect is not None and plan_key(plan) != plan_key(expect):
        raise MoveConflict()
    target = plan.target_group_id

    def gname(gid: int | None) -> str | None:
        return None if gid is None else str(inv.groups[gid]["name"])

    def check_cancel() -> None:
        if op is not None and op.cancel_requested:
            raise MoveCancelled()

    for i in range(0, len(plan.groups), CHUNK):
        check_cancel()
        chunk = plan.groups[i : i + CHUNK]
        await session.execute(
            text("UPDATE groups SET parent_id = :t WHERE id = ANY(:ids)"),
            {"t": target, "ids": [g for g, _ in chunk]},
        )
        await audit.record_many(
            session,
            ctx,
            [
                (
                    "group.move",
                    audit.entity("group", gid, str(inv.groups[gid]["name"])),
                    {
                        "parent_id": [old_parent, target],
                        "parent": [gname(old_parent), gname(target)],
                    },
                )
                for gid, old_parent in chunk
            ],
        )
    for i in range(0, len(plan.devices), CHUNK):
        check_cancel()
        assert target is not None  # plan_move: devices always need a group
        chunk = plan.devices[i : i + CHUNK]
        await session.execute(
            text("UPDATE devices SET group_id = :t WHERE id = ANY(:ids)"),
            {"t": target, "ids": [d for d, _ in chunk]},
        )
        await audit.record_many(
            session,
            ctx,
            [
                (
                    "device.move",
                    audit.entity("device", did, str(inv.devices[did]["name"]), device_id=did),
                    {"group_id": [old_group, target], "group": [gname(old_group), gname(target)]},
                )
                for did, old_group in chunk
            ],
        )
    after = await load_inventory(session)
    for gid, _old in plan.groups:  # belt and braces: the stored tree has no loop
        if gid in after.ancestors(after.groups[gid]["parent_id"] or 0):
            raise ApiError(400, "group_cycle", "A group cannot be moved below itself")
    # a device that inherits its dependency now inherits from the new groups
    await deps.check_no_cycle(session)
    from netmon.infra.bindings import vhost_guard  # [infra-S7] NL-V 5: a warning, never a block

    plan.warnings = await vhost_guard.vhost_move_warnings(
        session, device_ids=[d for d, _ in plan.devices], group_ids=[g for g, _ in plan.groups]
    )
    check_cancel()
    if op is not None:
        op.block_cancel()  # the commit starts: 409 not_cancellable from now on
    await commit_or_conflict(session)
    if op is not None:  # done only now: the move committed
        op.progress(
            len(plan.devices) + len(plan.groups),
            counters={"moved_devices": len(plan.devices), "moved_groups": len(plan.groups)},
        )
    if rt.scheduler:
        for did, _old in plan.devices:
            await rt.scheduler.reload_device(did)
    if (plan.devices or plan.groups) and rt.event_noise is not None:
        await rt.event_noise.release()  # [if-noise] the sensors may inherit other overrides
    if (plan.devices or plan.groups) and rt.alerts is not None:
        await rt.alerts.grouping_changed(None)  # [grouping] a move can resolve to `off`
    for gid, _old in plan.groups:
        rt.config_changed("group", gid, "updated")
    for did, _old in plan.devices:
        rt.config_changed("device", did, "updated")
    return plan
