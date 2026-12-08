"""[infra-S4] S4-07 `/api/infra/clusters/...` (api.md § [infra-S4] Endpoints): the failover
clusters (`ClusterSource`, viewer), their nodes preview / confirm / unlink and the node order
(admin). Every route answers `409 feature_disabled` (`details: [{"feature": "infra_servers"}]`)
while the feature is OFF, before any validation (router dependency). A binding that does not
exist → `404`; one that is not a cluster binding → `422 not_cluster_binding`. One
`config.changed` `{"entity": "infra_cluster_source", "id": <binding id>}` frame per change."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from netmon.api.deps import DB, RT, Admin, Audit, Viewer
from netmon.api.errors import ApiError, not_found, validation_error
from netmon.infra.servers import cluster as nodes_svc
from netmon.infra.servers import require_servers
from netmon.schemas.infra_clusters import ClusterNodesIn, NodeOrderIn


async def servers_gate(_: Viewer, rt: RT) -> None:
    require_servers(rt)


router = APIRouter(dependencies=[Depends(servers_gate)])


async def _source(session: Any, rt: Any, bid: int) -> dict[str, Any]:
    row = await nodes_svc.cluster_row(session, bid)
    if row is None:
        raise not_found("Binding")
    if not row.is_cluster:
        raise ApiError(
            422,
            "not_cluster_binding",
            "Not a failover-cluster binding",
            [{"loc": ["path", "binding_id"], "msg": "not a cluster binding"}],
        )
    out = await nodes_svc.source_out(session, rt, bid)
    assert out is not None
    return out


def _frame(rt: Any, bid: int, action: str = "updated") -> None:
    rt.hub.broadcast(
        "config.changed", {"entity": "infra_cluster_source", "id": bid, "action": action}
    )


@router.get("/api/infra/clusters")
async def clusters_list(_: Viewer, rt: RT, session: DB) -> dict[str, Any]:
    """Every cluster binding (every device is visible to every user today), by device name."""
    items = []
    for bid in await nodes_svc.cluster_binding_ids(session):
        out = await nodes_svc.source_out(session, rt, bid)
        if out is not None:
            items.append(out)
    return {"items": items}


@router.get("/api/infra/clusters/{binding_id}")
async def clusters_get(binding_id: int, _: Viewer, rt: RT, session: DB) -> dict[str, Any]:
    return await _source(session, rt, binding_id)


@router.get("/api/infra/clusters/{binding_id}/nodes/preview")
async def nodes_preview(binding_id: int, _: Admin, rt: RT, session: DB) -> dict[str, Any]:
    """From the stored `nodes` set: no remote call, nothing created."""
    await _source(session, rt, binding_id)
    return {"items": [i.out() for i in await nodes_svc.preview(session, binding_id)]}


@router.post("/api/infra/clusters/{binding_id}/nodes/confirm")
async def nodes_confirm(
    binding_id: int, body: ClusterNodesIn, user: Admin, rt: RT, session: DB, ctx: Audit
) -> dict[str, Any]:
    from netmon.infra.bindings import service as svc
    from netmon.models import Group

    lang = user.language if user.language in ("en", "he") else "en"
    await _source(session, rt, binding_id)
    if await session.get(Group, body.group_id) is None:
        raise validation_error(["body", "group_id"], "group not found")
    for i, tid in enumerate(body.templates or []):
        if svc.registry_template(tid) is None:
            raise validation_error(["body", "templates", i], f"unknown template: {tid}")
    await session.rollback()  # confirm runs its own transactions
    res = await nodes_svc.confirm(
        rt.sessionmaker,
        rt,
        binding_id,
        group_id=body.group_id,
        templates=body.templates,
        overrides=body.overrides,
        ctx=ctx,
        lang=lang,
    )
    _frame(rt, binding_id)
    return {
        "created": len(res.created),
        "linked": len(res.linked),
        "skipped": res.skipped,
        "source": await _source(session, rt, binding_id),
    }


@router.post("/api/infra/clusters/{binding_id}/nodes/{device_id}/unlink")
async def nodes_unlink(
    binding_id: int, device_id: int, _: Admin, rt: RT, session: DB, ctx: Audit
) -> dict[str, Any]:
    from netmon.infra.bindings import service as svc

    await _source(session, rt, binding_id)
    if not await nodes_svc.unlink(session, rt, binding_id, device_id, ctx):
        raise not_found("Node")
    await session.commit()
    svc.collector_changed(rt, binding_id)
    _frame(rt, binding_id)
    rt.config_changed("device", device_id, "updated")
    return await _source(session, rt, binding_id)


@router.put("/api/infra/clusters/{binding_id}/node-order")
async def node_order(
    binding_id: int, body: NodeOrderIn, _: Admin, rt: RT, session: DB, ctx: Audit
) -> dict[str, Any]:
    from netmon.infra.bindings import service as svc

    await _source(session, rt, binding_id)
    await nodes_svc.set_order(session, rt, binding_id, body.device_ids, ctx)
    await session.commit()
    svc.collector_changed(rt, binding_id)
    _frame(rt, binding_id)
    return await _source(session, rt, binding_id)
