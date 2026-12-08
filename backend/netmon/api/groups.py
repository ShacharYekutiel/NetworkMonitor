"""Groups and the tree."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query, Response
from sqlalchemy import func, select, text

from netmon.api.common import apply_credentials, commit_or_conflict, flush_or_conflict
from netmon.api.deps import DB, RT, Admin, Audit, Page, Viewer
from netmon.api.errors import ApiError, conflict, not_found, validation_error
from netmon.models import Device, Group, Sensor
from netmon.poller.sensor_types import SENSOR_TYPES
from netmon.schemas import CopyFromProfileIn, GroupCreate, GroupPatch, TreeMoveIn
from netmon.services import alert_grouping, audit, conn_profiles, secretbox
from netmon.services import dependencies as deps
from netmon.services import noise_override as noise_ov
from netmon.services.retention import delete_sensor_measurements
from netmon.services.serialize import group_out, iso, page
from netmon.services.status import load_inventory
from netmon.services.tree_move import plan_move, preview_effects

router = APIRouter()


async def grouping_glob(session: Any) -> dict[str, Any]:
    """[grouping] the global level of the alert grouping resolution."""
    from netmon.services import alert_grouping
    from netmon.services import settings as settings_svc

    return alert_grouping.glob_of(await settings_svc.get_all(session))


GROUP_AUDIT_FIELDS = (
    "name",
    "parent_id",
    "description",
    "sort_order",
    "snmp_credentials",
    "dependency_mode",
    "dependency_device_id",
    "dependency_sensor_id",
    "ssh_credentials",  # [3] (encrypted fields are redacted by the audit)
    # [if-noise] event noise overrides
    "noise_debounce",
    "noise_flap",
    "noise_debounce_polls",
    "noise_debounce_min_s",
    # [grouping] alert grouping overrides
    "alert_grouping",
    "alert_grouping_min_sensors",
    "alert_grouping_window_s",
    "alert_grouping_join_max_age_h",
)


def _values(g: Group) -> dict:
    out = {k: getattr(g, k) for k in GROUP_AUDIT_FIELDS if hasattr(g, k)}
    if out.get("snmp_credentials") is not None:  # [1.4.2] plaintext for the (masked) audit
        out["snmp_credentials"] = secretbox.open_snmp(out["snmp_credentials"], "group", g.id)
    return out


async def _audit_values(session: DB, g: Group) -> dict:
    """[profiles] the audited fields plus `<kind>_mode` / `<kind>_profile`."""
    state = await conn_profiles.node_state(session, "group", g.id)
    return {**_values(g), **conn_profiles.audit_modes(g, state)}


def _entity(g: Group) -> audit.Entity:
    return audit.entity("group", g.id, g.name)


async def _check_unique(session: DB, parent_id: int | None, name: str, exclude: int | None) -> None:
    q = select(Group.id).where(
        func.coalesce(Group.parent_id, 0) == (parent_id or 0),
        func.lower(Group.name) == name.lower(),
    )
    if exclude is not None:
        q = q.where(Group.id != exclude)
    if (await session.execute(q)).first():
        raise conflict("name")


@router.get("/api/groups")
async def list_groups(
    _: Viewer, rt: RT, session: DB, pg: Page, parent_id: str | None = Query(default=None)
) -> dict:
    q = select(Group)
    if parent_id is not None:
        if parent_id == "root":
            q = q.where(Group.parent_id.is_(None))
        else:
            try:
                q = q.where(Group.parent_id == int(parent_id))
            except ValueError as exc:
                raise validation_error(
                    ["query", "parent_id"], "must be an integer or 'root'"
                ) from exc
    total = (await session.execute(select(func.count()).select_from(q.subquery()))).scalar_one()
    rows = (
        (
            await session.execute(
                q.order_by(Group.sort_order, Group.name).offset(pg.offset).limit(pg.page_size)
            )
        )
        .scalars()
        .all()
    )
    inv = await load_inventory(session)
    glob = noise_ov.glob_of(rt)
    gglob = await grouping_glob(session)
    return page([group_out(g, inv, glob, gglob) for g in rows], total, pg.page, pg.page_size)


@router.post("/api/groups", status_code=201)
async def create_group(body: GroupCreate, _: Admin, rt: RT, session: DB, ctx: Audit) -> dict:
    if body.parent_id is not None and await session.get(Group, body.parent_id) is None:
        raise validation_error(["body", "parent_id"], "parent group does not exist")
    await _check_unique(session, body.parent_id, body.name, None)
    dep = ("inherit", None, None)
    if body.dependency is not None:
        dep = await deps.validated_dependency(session, body.dependency, ["body", "dependency"])
    g = Group(
        name=body.name.strip(),
        parent_id=body.parent_id,
        description=body.description,
        snmp_credentials=None,  # [1.4.2] set after the flush: the row id is part of the AAD
        sort_order=body.sort_order,
        ssh_credentials=None,
    )
    deps.apply_dependency(g, dep)
    if body.event_noise is not None:  # [if-noise]
        noise_ov.apply(g, body.event_noise.changes())
    if body.alert_grouping is not None:  # [grouping]
        alert_grouping.apply(g, body.alert_grouping.changes())
    session.add(g)
    await deps.check_no_cycle(session)
    await flush_or_conflict(session)
    # [profiles] manual / profile / inherit per kind (api.md request-mode table)
    await apply_credentials(session, body, g, "group", rt.secret_key, create=True)
    await audit.record(
        session, ctx, "group.create", _entity(g), audit.created(await _audit_values(session, g))
    )
    await commit_or_conflict(session)
    await session.refresh(g)
    rt.config_changed("group", g.id, "created")
    return group_out(
        g, await load_inventory(session), noise_ov.glob_of(rt), await grouping_glob(session)
    )


@router.get("/api/groups/{group_id}")
async def get_group(group_id: int, _: Viewer, rt: RT, session: DB) -> dict:
    g = await session.get(Group, group_id)
    if g is None:
        raise not_found("Group")
    return group_out(
        g, await load_inventory(session), noise_ov.glob_of(rt), await grouping_glob(session)
    )


@router.patch("/api/groups/{group_id}")
async def patch_group(
    group_id: int, body: GroupPatch, _: Admin, rt: RT, session: DB, ctx: Audit
) -> dict:
    g = await session.get(Group, group_id)
    if g is None:
        raise not_found("Group")
    before = await _audit_values(session, g)
    fields = body.model_fields_set
    new_parent = body.parent_id if "parent_id" in fields else g.parent_id
    new_name = body.name.strip() if "name" in fields and body.name else g.name
    if "parent_id" in fields and new_parent is not None:
        if await session.get(Group, new_parent) is None:
            raise validation_error(["body", "parent_id"], "parent group does not exist")
        inv = await load_inventory(session)
        if group_id in inv.ancestors(new_parent):
            raise ApiError(400, "group_cycle", "A group cannot be moved below itself")
    if new_parent != g.parent_id or new_name.lower() != g.name.lower():
        await _check_unique(session, new_parent, new_name, g.id)
    g.parent_id = new_parent
    g.name = new_name
    warnings: list[dict] = []  # [infra-S7] NL-V 5 move warnings
    if new_parent != before.get("parent_id"):  # [infra-S7] NL-V 5: what devices inherit
        from netmon.infra.bindings import vhost_guard

        await session.flush()  # never refused: a warning (the credential is not sent)
        warnings = await vhost_guard.vhost_move_warnings(session, group_ids=[g.id])
    if "description" in fields and body.description is not None:
        g.description = body.description
    if "sort_order" in fields and body.sort_order is not None:
        g.sort_order = body.sort_order
    # [profiles] SNMP / SSH: manual, profile or inherit (api.md request-mode table)
    await apply_credentials(session, body, g, "group", rt.secret_key, create=False)
    check_cycle = "parent_id" in fields  # a move changes what devices inherit
    # [if-noise] overrides; a move changes what the sensors below inherit
    noise_changed = new_parent != before.get("parent_id")
    if "event_noise" in fields and body.event_noise is not None:
        noise_changed = noise_ov.apply(g, body.event_noise.changes()) or noise_changed
    grouping_changed = new_parent != before.get("parent_id")  # [grouping]
    if "alert_grouping" in fields and body.alert_grouping is not None:
        grouping_changed = (
            alert_grouping.apply(g, body.alert_grouping.changes()) or grouping_changed
        )
    if "dependency" in fields and body.dependency is not None:
        deps.apply_dependency(
            g, await deps.validated_dependency(session, body.dependency, ["body", "dependency"])
        )
        check_cycle = True
    if check_cycle:
        await deps.check_no_cycle(session)
    changes = audit.diff(before, await _audit_values(session, g))
    if changes:
        await audit.record(session, ctx, "group.update", _entity(g), changes)
    await commit_or_conflict(session)
    await session.refresh(g)
    if noise_changed and rt.event_noise is not None:
        await rt.event_noise.release()  # [if-noise] an override now OFF holds nothing back
    if grouping_changed and rt.alerts is not None:  # [grouping] devices below may be off now
        await rt.alerts.grouping_changed(None)
    rt.config_changed("group", g.id, "updated")
    out = group_out(
        g, await load_inventory(session), noise_ov.glob_of(rt), await grouping_glob(session)
    )
    return {**out, "warnings": warnings}


@router.delete("/api/groups/{group_id}", status_code=204)
async def delete_group(group_id: int, _: Admin, rt: RT, session: DB, ctx: Audit) -> Response:
    g = await session.get(Group, group_id)
    if g is None:
        raise not_found("Group")
    await audit.record(session, ctx, "group.delete", _entity(g), audit.deleted(_values(g)))
    # [1.8.1] root first: the subtree's groups FOR UPDATE (ascending ids; a new child or device
    # waits), as the poller's lock_roots expects (group -> device -> sensor)
    gids = list(
        (
            await session.execute(
                text(
                    "SELECT id FROM groups WHERE id IN (WITH RECURSIVE t(id) AS ("
                    "SELECT CAST(:g AS integer) UNION SELECT c.id FROM groups c "
                    "JOIN t ON c.parent_id = t.id) SELECT id FROM t) ORDER BY id FOR UPDATE"
                ),
                {"g": group_id},
            )
        ).scalars()
    )
    inv = await load_inventory(session)
    sensor_ids = [
        sid for sid, s in inv.sensors.items() if inv.devices[s["device_id"]]["group_id"] in gids
    ]
    # [1.8.1] The devices (and through them their sensors) go in a statement of their own,
    # before the groups. In ONE `DELETE FROM groups` an events row of a sensor is set to NULL
    # three times (group_id, device_id, sensor_id); in a database restored from a dump the
    # foreign keys' triggers fire in another order (events_device_id before the sensors
    # cascade), the device_id update then re-checks events.sensor_id after the sensor is gone
    # and before its own SET NULL: ForeignKeyViolation events_sensor_id_fkey (a 500).
    await session.execute(
        text(
            "DELETE FROM devices WHERE id IN (SELECT id FROM devices WHERE group_id = ANY(:g) "
            "ORDER BY id FOR UPDATE)"
        ),
        {"g": gids},
    )
    await session.delete(g)
    await session.commit()
    if rt.scheduler:
        rt.scheduler.remove_many(sensor_ids)
    rt.spawn(delete_sensor_measurements(rt, sensor_ids))
    rt.config_changed("group", group_id, "deleted")
    return Response(status_code=204)


@router.post("/api/groups/{group_id}/credentials/{kind}/copy-from-profile")
async def group_copy_from_profile(
    group_id: int, kind: str, body: CopyFromProfileIn, _: Admin, rt: RT, session: DB, ctx: Audit
) -> dict:
    """[profiles] The group becomes `manual` with a copy of the profile's data."""
    g = await session.get(Group, group_id)
    if g is None:
        raise not_found("Group")
    before = await _audit_values(session, g)
    await copy_from_profile(session, kind, body, g, "group", rt.secret_key)
    await audit.record(
        session,
        ctx,
        "group.update",
        _entity(g),
        audit.diff(before, await _audit_values(session, g)),
        reason="copy_from_profile",
    )
    await commit_or_conflict(session)
    await session.refresh(g)
    rt.config_changed("group", g.id, "updated")
    return group_out(g, await load_inventory(session))


async def copy_from_profile(
    session: DB, kind: str, body: CopyFromProfileIn, node: Any, node_type: str, secret_key: str
) -> None:
    """[profiles] Shared by groups and devices: the profile (`profile_id`, else the node's
    own current profile) copied into the node column (secrets re-encrypted for the node,
    dormant data overwritten); the reference is removed."""
    if kind not in conn_profiles.KINDS:
        raise not_found("Credential kind")
    state = await conn_profiles.node_state(session, node_type, node.id)
    current = state.get(kind, (None, None))[0]
    pid = body.profile_id if body.profile_id is not None else current
    if pid is None:
        raise validation_error(["body", "profile_id"], "the node is not in mode profile")
    profile = await conn_profiles.lock_profile_for_use(session, kind, pid, ["body", "profile_id"])
    try:
        value = conn_profiles.copy_value(kind, profile, node_type, node.id, secret_key)
    except ValueError:
        raise ApiError(
            422,
            "validation_error",
            "The profile's secrets cannot be decrypted; enter them in the profile again",
            [{"loc": ["body", "profile_id"], "msg": "credentials unreadable"}],
        ) from None
    setattr(node, conn_profiles.KINDS[kind].column, value)
    if current is not None:
        await conn_profiles.unassign(session, kind, node_type, node.id)


@router.get("/api/tree")
async def tree(_: Viewer, rt: RT, session: DB) -> dict:
    inv = await load_inventory(session)
    maint = rt.maintenance

    devices = {d.id: d for d in (await session.execute(select(Device))).scalars()}
    sensors = (await session.execute(select(Sensor))).scalars().all()
    by_device: dict[int, list[Sensor]] = {}
    for s in sensors:
        by_device.setdefault(s.device_id, []).append(s)
    # [grouping] held notifications of sensors in a problem, device incident badges
    from netmon.alerts import holds
    from netmon.services import device_incidents

    pend = await holds.pending_for(
        session, rt, [s.id for s in sensors if s.status in ("down", "warning")]
    )
    refs = await device_incidents.device_refs(session, devices)
    # [infra-S1] the vCenter privilege mark: one statement while the feature is ON, none OFF
    from netmon.infra.inventory.sources import tree_warnings

    infra_warn = await tree_warnings(session, rt)

    from netmon.services.serialize import _message_l10n

    def sensor_node(s: Sensor) -> dict:
        tdef = SENSOR_TYPES.get(s.type)
        primary = tdef.primary_channel if tdef else ""
        ch = next((c for c in s.channels if c.key == primary), None)
        return {
            "id": s.id,
            "name": s.name,
            "type": s.type,
            "enabled": s.enabled,
            "status": s.status,
            "status_message": s.status_message,
            **_message_l10n(s),  # finding 8: infra sensors only
            "primary_channel": primary,
            "primary_value": ch.last_value if ch else None,
            "primary_unit": ch.unit if ch else None,
            "last_check_at": iso(s.last_check_at),
            "acknowledged": s.ack_at is not None,
            "impact": s.impact,  # [1.3]
            "pending_notification": pend.get(s.id, (None, []))[0],  # [grouping]
        }

    def device_node(did: int) -> dict:
        d = devices[did]
        ss = sorted(by_device.get(did, []), key=lambda s: (s.sort_order, s.name.lower()))
        return {
            "id": d.id,
            "name": d.name,
            "host": d.host,
            "enabled": d.enabled,
            "status": inv.device_status[did],
            "status_counts": dict(inv.device_counts[did]),
            "in_maintenance": bool(maint is not None and maint.in_maintenance(did)),
            "parent_device_id": eff.device_id if (eff := deps.effective_parent(inv, did)) else None,
            "incident": refs.get(did),  # [grouping]
            "sensors": [sensor_node(s) for s in ss],
            # [infra-S1] present only when not empty
            **({"infra_warnings": infra_warn[did]} if did in infra_warn else {}),
        }

    def group_node(gid: int, depth: int = 0) -> dict:
        g = inv.groups[gid]
        kids = sorted(
            inv.children.get(gid, []),
            key=lambda c: (inv.groups[c]["sort_order"], inv.groups[c]["name"].lower()),
        )
        devs = sorted(
            inv.group_devices.get(gid, []),
            key=lambda x: (devices[x].sort_order, devices[x].name.lower()),
        )
        return {
            "id": gid,
            "name": g["name"],
            "parent_id": g["parent_id"],
            "status": inv.group_status[gid],
            "status_counts": dict(inv.group_counts[gid]),
            "children": [group_node(c, depth + 1) for c in kids] if depth < 64 else [],
            "devices": [device_node(x) for x in devs],
        }

    roots = sorted(
        inv.children.get(None, []),
        key=lambda c: (inv.groups[c]["sort_order"], inv.groups[c]["name"].lower()),
    )
    return {"groups": [group_node(r) for r in roots]}


def _plan_out(plan: Any) -> dict:
    return {
        "target_group_id": plan.target_group_id,
        "moved": {
            "device_ids": [d for d, _ in plan.devices],
            "group_ids": [g for g, _ in plan.groups],
        },
        "skipped": {"device_ids": plan.skipped_devices, "group_ids": plan.skipped_groups},
    }


@router.post("/api/tree/move/preview")
async def tree_move_preview(body: TreeMoveIn, _: Admin, session: DB) -> dict:
    """[tree-move] Dry run of POST /api/tree/move: the same checks and errors, nothing is
    changed; plus what the move changes for the devices it touches (services.tree_move)."""
    inv = await load_inventory(session)
    plan = plan_move(inv, body.device_ids, body.group_ids, body.target_group_id)
    return {**_plan_out(plan), **preview_effects(inv, plan)}


@router.post("/api/tree/move")
async def tree_move(body: TreeMoveIn, _: Admin, rt: RT, session: DB, ctx: Audit) -> dict:
    """[tree-move] Move devices and groups into one group (groups also to the top level), all
    or nothing. Same effect as the single edits (device `group_id`, group `parent_id`): one
    audit row per moved item, inherited settings follow the new place (services.tree_move)."""
    # one move at a time: a concurrent move cannot slip a cycle past the checks below
    await session.execute(text("SELECT pg_advisory_xact_lock(727004)"))
    inv = await load_inventory(session)
    plan = plan_move(inv, body.device_ids, body.group_ids, body.target_group_id)
    target = plan.target_group_id

    def gname(gid: int | None) -> str | None:
        return None if gid is None else str(inv.groups[gid]["name"])

    for gid, old_parent in plan.groups:
        g = await session.get(Group, gid)
        assert g is not None  # checked by plan_move under the lock
        g.parent_id = target
        await audit.record(
            session,
            ctx,
            "group.move",
            _entity(g),
            {"parent_id": [old_parent, target], "parent": [gname(old_parent), gname(target)]},
        )
    for did, old_group in plan.devices:
        d = await session.get(Device, did)
        assert d is not None
        assert target is not None  # plan_move: devices always need a group
        d.group_id = target
        await audit.record(
            session,
            ctx,
            "device.move",
            audit.entity("device", d.id, d.name, device_id=d.id),
            {"group_id": [old_group, target], "group": [gname(old_group), gname(target)]},
        )
    await session.flush()
    after = await load_inventory(session)
    for gid, _old in plan.groups:  # belt and braces: the stored tree has no loop
        if gid in after.ancestors(after.groups[gid]["parent_id"] or 0):
            raise ApiError(400, "group_cycle", "A group cannot be moved below itself")
    # a device that inherits its dependency now inherits from the new groups
    await deps.check_no_cycle(session)
    from netmon.infra.bindings import vhost_guard  # [infra-S7] NL-V 5: a warning, never a block

    warnings = await vhost_guard.vhost_move_warnings(
        session, device_ids=[d for d, _ in plan.devices], group_ids=[g for g, _ in plan.groups]
    )
    await commit_or_conflict(session)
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
    return {**_plan_out(plan), "warnings": warnings}
