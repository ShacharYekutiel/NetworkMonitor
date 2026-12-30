"""[infra-F0] F0-08 endpoints (api.md § [infra-F0] Endpoints): node credentials of the node-table
kinds (`http_api`) on groups and devices, the collection state of a device and "retry now";
the query-kind list (`GET /api/infra/kinds`, added with [infra-S1] S1-01).
Every route answers `409 feature_disabled` while every infra area toggle is OFF, except F0-09's
`GET /api/infra/load` (admin, available whatever the toggles)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Response
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select, text

from netmon.api.deps import DB, RT, Admin, Audit, Viewer
from netmon.api.errors import ApiError, not_found, validation_error
from netmon.infra import backoff
from netmon.infra import credentials as cr
from netmon.infra.bindings.service import require_infra
from netmon.models import Device, Group
from netmon.models.infra import NodeCredential
from netmon.services import audit
from netmon.services import conn_profiles as cp

router = APIRouter()


class NodeCredentialPut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    profile_id: int | None = None
    credentials: dict[str, Any] | None = None


class CopyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    profile_id: int | None = None


# ---------------------------------------------------------------- helpers
async def _node(session: Any, node_type: str, node_id: int) -> Any:
    obj = await session.get(Group if node_type == "group" else Device, node_id)
    if obj is None:
        raise not_found("Group" if node_type == "group" else "Device")
    return obj


def _kind(kind: str) -> cp.KindSpec:
    sp = cp.NODE_KINDS.get(kind)
    if sp is None:
        raise not_found("Credential kind")
    return sp


async def _row(session: Any, node_type: str, node_id: int, kind: str) -> NodeCredential | None:
    col = NodeCredential.group_id if node_type == "group" else NodeCredential.device_id
    return (
        await session.execute(
            select(NodeCredential).where(col == node_id, NodeCredential.kind == kind)
        )
    ).scalar_one_or_none()


async def _state(session: Any, node_type: str, node: Any, kind: str) -> dict[str, Any]:
    """api.md `NodeCredentialState`."""
    row = await _row(session, node_type, node.id, kind)
    own = (await cp.node_state(session, node_type, node.id)).get(kind, (None, None))
    pid, pname = own
    creds = {"row_id": row.id, "data": row.data} if row is not None else None
    mode = cp.node_mode(creds, pid)
    if node_type == "device":
        chain, profiles = await cp.db_chain(session, kind, node.group_id, (node.id, None))
    else:
        chain, profiles = await cp.db_chain(session, kind, node.id)
    effective = cp.origin(kind, chain, profiles)
    return {
        "kind": kind,
        "mode": mode,
        "profile_id": pid,
        "profile_name": pname if mode == "profile" else None,
        "has_saved_manual": cp.has_saved_manual(creds, pid),
        # manual data only (dormant data behind a profile never leaves)
        "credentials": cr.out(row.data, cr.node_owner(row.id))
        if row is not None and mode == "manual"
        else None,
        "effective": effective,
    }


async def _audit_state(session: Any, node_type: str, node: Any, kind: str) -> dict[str, Any]:
    row = await _row(session, node_type, node.id, kind)
    pid, pname = (await cp.node_state(session, node_type, node.id)).get(kind, (None, None))
    creds = {"row_id": row.id, "data": row.data} if row is not None else None
    mode = cp.node_mode(creds, pid)
    return {
        f"{kind}_mode": mode,
        f"{kind}_profile": pname if mode == "profile" else None,
        # plaintext for the diff; password / token are written as "***" (SECRET_NAMES)
        f"{kind}_credentials": cr.audit_view(row.data, cr.node_owner(row.id))
        if row is not None
        else None,
    }


def _entity(node_type: str, node: Any) -> audit.Entity:
    if node_type == "group":
        return audit.entity("group", node.id, node.name)
    return audit.entity("device", node.id, node.name, device_id=node.id)


async def _write_manual(
    session: Any, node_type: str, node: Any, kind: str, plain: dict[str, Any]
) -> bool:
    """Store `plain` as the node's manual row (sealed for the row). Returns True on a change."""
    row = await _row(session, node_type, node.id, kind)
    if row is None:
        row = NodeCredential(
            kind=kind,
            group_id=node.id if node_type == "group" else None,
            device_id=node.id if node_type == "device" else None,
            data=dict(cr.secretbox.strip_fields(plain, cr.HTTP_API_FIELDS)),
        )
        session.add(row)
        await session.flush()  # the id is part of the AAD
        row.data = cr.seal(plain, cr.node_owner(row.id))
        return True
    if cr.open_data(row.data, cr.node_owner(row.id))[0] == plain:
        return False
    row.data = cr.seal(plain, cr.node_owner(row.id))
    return True


async def _delete_row(session: Any, node_type: str, node: Any, kind: str) -> bool:
    row = await _row(session, node_type, node.id, kind)
    if row is None:
        return False
    await session.delete(row)
    return True


async def _after_change(
    session: Any, rt: Any, ctx: Any, node_type: str, node: Any, kind: str, before: dict
) -> dict[str, Any]:
    if kind == "http_api":  # [infra-S7] NL-V 5: never a credential beside a vhost check
        from netmon.infra.bindings import vhost_guard

        await session.flush()
        name = await vhost_guard.vhost_credential_conflict(  # the node, or its subtree
            session, **{"group_id" if node_type == "group" else "device_id": node.id}
        )
        if name is not None:
            raise validation_error(["body", "credentials"], vhost_guard.vhost_save_message(name))
    after = await _audit_state(session, node_type, node, kind)
    sk = cp.secret_keys(kind)  # [infra-S3] the kind's declared secret fields, whatever named
    changes = audit.diff(before, after, sk)
    if changes:
        await audit.record(
            session, ctx, f"{node_type}.update", _entity(node_type, node), changes, secret_keys=sk
        )
        row = await _row(session, node_type, node.id, kind)
        if row is not None:  # an edit of the manual data clears its back-off
            await backoff.clear_credential(session, f"node:{row.id}")
    out = await _state(session, node_type, node, kind)
    await session.commit()
    if changes:
        rt.hub.broadcast(
            "config.changed",
            {"entity": "node_credential", "id": node.id, "action": "updated"},
            admin_only=True,
        )
        coll = getattr(rt, "infra_collector", None)
        if coll is not None:
            coll.credentials_changed()
    return out


# ---------------------------------------------------------------- node credentials
async def _list(rt: Any, session: Any, node_type: str, node_id: int) -> dict[str, Any]:
    require_infra(rt)
    node = await _node(session, node_type, node_id)
    kinds = [k for k in cp.NODE_KINDS if cr.kind_listed(rt, k)]  # [1.11 stage E] ipmi: its switch
    return {"items": [await _state(session, node_type, node, k) for k in kinds]}


@router.get("/api/groups/{group_id}/node-credentials")
async def group_node_credentials(group_id: int, _: Admin, rt: RT, session: DB) -> dict[str, Any]:
    return await _list(rt, session, "group", group_id)


@router.get("/api/devices/{device_id}/node-credentials")
async def device_node_credentials(device_id: int, _: Admin, rt: RT, session: DB) -> dict[str, Any]:
    return await _list(rt, session, "device", device_id)


async def _put(
    rt: Any,
    session: Any,
    ctx: Any,
    node_type: str,
    node_id: int,
    kind: str,
    body: NodeCredentialPut,
) -> dict[str, Any]:
    require_infra(rt)
    _kind(kind)
    cr.require_kind(rt, kind)  # [infra-S2] the kind's own area (vsphere, storage_api)
    node = await _node(session, node_type, node_id)
    before = await _audit_state(session, node_type, node, kind)
    row = await _row(session, node_type, node.id, kind)
    current_pid = (await cp.node_state(session, node_type, node.id)).get(kind, (None, None))[0]
    creds = {"row_id": row.id, "data": row.data} if row is not None else None
    current = cp.node_mode(creds, current_pid)
    fields = {f"{kind}_{f}" for f in body.model_fields_set}  # the [profiles] mode table
    try:
        decision = cp.decide_mode(
            fields,
            kind,
            body.credentials,
            body.profile_id,
            current,
            False,
            cp.has_saved_manual(creds, current_pid),
        )
    except cp.ModeRequestError as exc:
        raise validation_error(["body", "credentials"], str(exc)) from None
    if decision in ("profile", "profile_clear"):
        assert body.profile_id is not None
        await cp.lock_profile_for_use(session, kind, body.profile_id, ["body", "profile_id"])
        if decision == "profile_clear":
            await _delete_row(session, node_type, node, kind)
        await cp.assign(session, kind, node_type, node.id, body.profile_id)
    elif decision == "manual":
        incoming = cp.validate_credentials(kind, body.credentials, ("body", "credentials"))
        base = (
            cr.open_data(row.data, cr.node_owner(row.id))[0]
            if row is not None and current == "manual"
            else None
        )
        plain = cr.prepare(incoming, base, ("body", "credentials"))
        await cr.check_policy(session, kind, plain)  # [infra-S5] ntlm_disabled (db)
        if current_pid is not None:
            await cp.unassign(session, kind, node_type, node.id)
        await _write_manual(session, node_type, node, kind, plain)
    elif decision == "manual_restore":
        await cp.unassign(session, kind, node_type, node.id)
    elif decision == "inherit":
        if current_pid is not None:
            await cp.unassign(session, kind, node_type, node.id)
        await _delete_row(session, node_type, node, kind)
    await session.flush()
    return await _after_change(session, rt, ctx, node_type, node, kind, before)


@router.put("/api/groups/{group_id}/node-credentials/{kind}")
async def put_group_node_credential(
    group_id: int, kind: str, body: NodeCredentialPut, _: Admin, rt: RT, session: DB, ctx: Audit
) -> dict[str, Any]:
    return await _put(rt, session, ctx, "group", group_id, kind, body)


@router.put("/api/devices/{device_id}/node-credentials/{kind}")
async def put_device_node_credential(
    device_id: int, kind: str, body: NodeCredentialPut, _: Admin, rt: RT, session: DB, ctx: Audit
) -> dict[str, Any]:
    return await _put(rt, session, ctx, "device", device_id, kind, body)


async def _copy(
    rt: Any, session: Any, ctx: Any, node_type: str, node_id: int, kind: str, body: CopyIn
) -> dict[str, Any]:
    require_infra(rt)
    _kind(kind)
    cr.require_kind(rt, kind)  # [infra-S2] the kind's own area (vsphere, storage_api)
    node = await _node(session, node_type, node_id)
    before = await _audit_state(session, node_type, node, kind)
    current = (await cp.node_state(session, node_type, node.id)).get(kind, (None, None))[0]
    pid = body.profile_id if body.profile_id is not None else current
    if pid is None:
        raise validation_error(["body", "profile_id"], "the node is not in mode profile")
    profile = await cp.lock_profile_for_use(session, kind, pid, ["body", "profile_id"])
    try:
        plain = cp.copy_value(kind, profile, node_type, node.id, rt.secret_key)
    except ValueError:
        raise ApiError(
            422,
            "validation_error",
            "The profile's secrets cannot be decrypted; enter them in the profile again",
            [{"loc": ["body", "profile_id"], "msg": "credentials unreadable"}],
        ) from None
    await _write_manual(session, node_type, node, kind, dict(plain))
    if current is not None:
        await cp.unassign(session, kind, node_type, node.id)
    await session.flush()
    return await _after_change(session, rt, ctx, node_type, node, kind, before)


@router.post("/api/groups/{group_id}/node-credentials/{kind}/copy-from-profile")
async def copy_group(
    group_id: int, kind: str, body: CopyIn, _: Admin, rt: RT, session: DB, ctx: Audit
) -> dict[str, Any]:
    return await _copy(rt, session, ctx, "group", group_id, kind, body)


@router.post("/api/devices/{device_id}/node-credentials/{kind}/copy-from-profile")
async def copy_device(
    device_id: int, kind: str, body: CopyIn, _: Admin, rt: RT, session: DB, ctx: Audit
) -> dict[str, Any]:
    return await _copy(rt, session, ctx, "device", device_id, kind, body)


# ---------------------------------------------------------------- collection state
@router.get("/api/devices/{device_id}/infra/collection")
async def collection(device_id: int, _: Viewer, rt: RT, session: DB) -> dict[str, Any]:
    """api.md `CollectionState` (`credential`: the credential's name, never a secret), with the
    additive `error_l10n` / `credential_l10n` computed now (the remaining pause time)."""
    from datetime import UTC, datetime

    from netmon.infra import texts

    require_infra(rt)
    await _node(session, "device", device_id)
    rows = (
        await session.execute(
            text("SELECT * FROM infra_collection_state WHERE device_id = :d ORDER BY source"),
            {"d": device_id},
        )
    ).all()
    now = datetime.now(UTC)
    refs = {r.credential_ref for r in rows if r.credential_ref}
    labels = await cr.credential_labels(session, refs)
    paused_refs = {
        r.credential_ref
        for r in rows
        if r.state == "backoff"
        and r.credential_ref
        and not (r.backoff_until and r.backoff_until > now)
    }
    glob = await backoff.global_pauses(session, paused_refs, now)
    items = []
    # [infra-S4] a cluster device: the node that served (present only on cluster devices)
    from netmon.infra.servers import cluster as cluster_nodes

    via = await cluster_nodes.via_of(session, [device_id]) if rows else {}
    for r in rows:
        g = glob.get(r.credential_ref) if r.credential_ref in paused_refs else None
        item = texts.state_out(
            r._mapping,  # noqa: SLF001
            labels,
            now=now,
            pause_until=g,
            everywhere=g is not None,
        )
        if r.source == "winrm" and device_id in via:
            item["via_device_id"], item["via_device_name"] = via[device_id]
        items.append(item)
    return {"items": items}


@router.post("/api/devices/{device_id}/infra/collection/{source}/retry", status_code=202)
async def retry(device_id: int, source: str, _: Admin, rt: RT, session: DB, ctx: Audit) -> Response:
    require_infra(rt)
    device = await _node(session, "device", device_id)
    ref = await backoff.clear_pair(session, device_id, source[:64])
    await audit.record(
        session,
        ctx,
        "infra_collection.retry",
        audit.entity("device", device.id, device.name, device_id=device.id),
        {"source": [None, source[:64]], "credential_cleared": [None, bool(ref)]},
    )
    await session.commit()
    coll = getattr(rt, "infra_collector", None)
    if coll is not None:
        coll.credentials_changed()
        coll.run_device_soon(device_id, source)
    return Response(status_code=202)


# ---------------------------------------------------------------- query kinds
@router.get("/api/infra/kinds")
async def infra_kinds(user: Viewer, rt: RT) -> dict[str, Any]:
    """api.md § [infra-F0] `GET /api/infra/kinds` → `{"items": QueryKindInfo[]}`. [infra-S1]
    `installed: false` when a kind's library is missing (the `vsphere` kind without pyvmomi).
    Harness-only kinds are listed only while the harness is loaded."""
    require_infra(rt)
    from netmon.infra import kinds
    from netmon.infra.kinds import synthetic

    items = []
    for spec in kinds.REGISTRY.values():
        if spec.harness_only and not synthetic.harness_enabled():
            continue
        # [infra-S6] [1.11 stage D] the toggle is removed: enabled() reads "available", so the
        # kind is always listed (the per-sensor risk acceptance decides whether it runs)
        if spec.kind == "mgmt_cmdlet" and not rt.features.enabled("infra_mgmt_cmdlets"):
            continue
        items.append(
            {
                "kind": spec.kind,
                "source": spec.source,
                "safety_class": spec.safety_class,
                "user_authorable": spec.user_authorable,
                "installed": spec.is_installed(),
                "fields": [
                    {
                        "name": f["name"],
                        "type": f["type"],
                        "required": bool(f["required"]),
                        "help": dict(f["help"]),
                    }
                    for f in spec.field_info
                ],
            }
        )
    # [infra-S3] api.md § [infra-S3] Type changes: always present (`{}` when none applies)
    capabilities: dict[str, Any] = {}
    from netmon.infra.servers import servers_on

    if servers_on(rt):
        from netmon.infra.servers import capabilities as caps

        capabilities = caps.capabilities_out(admin=user.role == "admin")
    # [infra-S5] the `db` credential's service identity, while infra_applications is ON
    features = getattr(rt, "features", None)
    if features is not None and features.enabled("infra_applications"):
        from netmon.infra.servers import capabilities as caps

        capabilities.update(caps.db_capabilities_out(admin=user.role == "admin"))
    return {"items": items, "capabilities": capabilities}


# ---------------------------------------------------------------- F0-09 monitoring load
@router.get("/api/infra/load")
async def infra_load(_: Admin, rt: RT, session: DB) -> dict[str, Any]:
    """`InfraLoad` — available whatever the toggles (it measures every sensor's lag)."""
    monitor = getattr(rt, "infra_load", None)
    if monitor is None:  # not started (cannot happen in a running server)
        from netmon.infra.load import LoadMonitor

        monitor = LoadMonitor(rt)
    return await monitor.load_out(session)
