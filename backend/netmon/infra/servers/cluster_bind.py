"""[infra-S4] S4-07 the bind of `windows_failover_cluster` (api.md § [infra-S4] Endpoints, the
bind body's `cluster`, `BindingPreview.cluster`).

- **Body** (`check_body`): `cluster: {seed_device_id, nodes?: {group_id, templates?, overrides?}
  | null}` is required for a cluster template (`422` at `["body","cluster"]`) and refused on
  any other (`422`); the seed must be another existing device (`422` at
  `["body","cluster","seed_device_id"]`).
- **Read through the seed only.** The dry run and the bind-time version probe run on the seed
  node's device with its own `winrm` credential — never on the cluster device's host.
- **Dry run** (`preview_hook`): the `cluster` block from the preview's results — `about` from
  `MSCluster_Cluster` (else `about_error` with S3's reasons), the nodes of `MSCluster_Node`
  matched to devices by the S1 rules (`servers.cluster.plan_nodes`), the per-set counts. A seed
  whose `cluster` query answers but is not a member (no row, or the namespace not present) →
  `422 seed_not_cluster_node`, in the dry run and on apply.
- **Apply** (`after_bind`, in the bind's transaction): the `infra_cluster_sources` row (cluster
  facts, the node order starting with the seed, the bind-time node choice as `pending_nodes`
  with its actor; applied after the first collection — `servers.cluster.after_write`).
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from sqlalchemy import text

TEMPLATE = "windows_failover_cluster"
CLUSTER_QUERY = "cluster"
ABOUT_QUERY = "os"
NOT_MEMBER = ("not_present",)  # the cluster query's status when the seed is not a member


def is_cluster(template_or_snapshot: Mapping[str, Any]) -> bool:
    t = template_or_snapshot.get("template") or template_or_snapshot
    return bool(template_or_snapshot.get("members")) or t.get("id") == TEMPLATE


def check_body(template: Mapping[str, Any], body: Any) -> None:
    from netmon.api.errors import validation_error

    if is_cluster(template) and body is None:
        raise validation_error(["body", "cluster"], "required for a cluster template")
    if not is_cluster(template) and body is not None:
        raise validation_error(["body", "cluster"], "only for a cluster template")


async def seed_device(session: Any, body: Any, cluster_device_id: int) -> Any:
    """The seed node's device (422 when missing or the cluster device itself)."""
    from netmon.api.errors import validation_error
    from netmon.models import Device

    loc = ["body", "cluster", "seed_device_id"]
    if int(body.seed_device_id) == int(cluster_device_id):
        raise validation_error(loc, "the seed is a node of the cluster, not the cluster device")
    dev = await session.get(Device, int(body.seed_device_id))
    if dev is None:
        raise validation_error(loc, "device not found")
    nodes = getattr(body, "nodes", None)
    if nodes is not None:
        from netmon.models import Group

        if await session.get(Group, int(nodes.group_id)) is None:
            raise validation_error(["body", "cluster", "nodes", "group_id"], "group not found")
        from netmon.infra.bindings import service as svc

        for i, tid in enumerate(nodes.templates or []):
            if svc.registry_template(tid) is None:
                raise validation_error(
                    ["body", "cluster", "nodes", "templates", i], f"unknown template: {tid}"
                )
    return dev


def not_member_error() -> Exception:
    from netmon.api.errors import ApiError

    return ApiError(
        422,
        "seed_not_cluster_node",
        "The seed server is not a node of a failover cluster",
        [{"loc": ["body", "cluster", "seed_device_id"], "msg": "not a cluster node"}],
    )


def about_of(cluster_res: Any, os_res: Any, node_count: int) -> tuple[Any, Any]:
    """(`about`, `about_error`) of the `cluster` query's result; raises seed_not_cluster_node
    when the seed answered but is not a member."""
    if cluster_res is not None and cluster_res.status == "ok" and cluster_res.rows:
        row = cluster_res.rows[0]

        def num(v: Any) -> int | None:
            try:
                return int(v) if v is not None and str(v) != "" else None
            except (TypeError, ValueError):
                return None

        os_row = (
            os_res.rows[0] if os_res is not None and os_res.status == "ok" and os_res.rows else {}
        )
        return {
            "name": str(row.get("Name") or "")[:256],
            "fqdn": (str(row["Fqdn"])[:256] if row.get("Fqdn") else None),
            "functional_level": num(row.get("ClusterFunctionalLevel")),
            "quorum_type": (str(row["QuorumType"])[:64] if row.get("QuorumType") else None),
            "os_version": str(os_row.get("Version") or "")[:64],
            "node_count": node_count,
        }, None
    if cluster_res is not None and (
        cluster_res.status in NOT_MEMBER or (cluster_res.status == "ok" and not cluster_res.rows)
    ):
        raise not_member_error()
    msg = (cluster_res.message if cluster_res is not None else None) or "The seed did not answer"
    return None, {
        "step": "query" if cluster_res is not None else "connect",
        "reason": str(cluster_res.status) if cluster_res is not None else None,
        "message_l10n": {"en": str(msg)[:300], "he": str(msg)[:300]},
    }


async def preview_hook(
    session: Any, cluster_device_id: int, seed_id: int, snapshot: Mapping[str, Any]
) -> Callable[[Any, float, Mapping[str, Any]], Awaitable[dict[str, Any]]] | None:
    """The `cluster` block of the dry run (candidates read now, before the remote calls)."""
    if not is_cluster(snapshot):
        return None
    from netmon.infra.servers import cluster as nodes_svc
    from netmon.services import settings as settings_svc

    devices = await nodes_svc._candidates(session, cluster_device_id, [])  # noqa: SLF001
    hosts = {
        int(r.device_id): r
        for r in await session.execute(
            text("SELECT device_id, privilege_state, os_version FROM infra_winrm_hosts")
        )
    }
    set_max = int(await settings_svc.get(session, "infra_set_max_instances"))
    members = snapshot.get("members") or {}
    nodes_query = members.get("query", "nodes")
    key = members.get("key", "Name")

    async def block(runner: Any, deadline: float, results: Mapping[str, Any]) -> dict[str, Any]:
        from netmon.infra.sets.plan import preview_counts
        from netmon.infra.storage.bind import counts_of

        nres = results.get(nodes_query)
        rows = nres.rows if nres is not None and nres.status == "ok" else []
        nodes = [
            (str(r.get(key) or ""), nodes_svc.state_of(r.get("State")), True)
            for r in rows
            if r.get(key)
        ]
        about, about_error = about_of(
            results.get(CLUSTER_QUERY), results.get(ABOUT_QUERY), len(nodes)
        )
        items = nodes_svc.plan_nodes(sorted(nodes, key=lambda n: n[0].lower()), {}, devices)
        for it in items:
            did = (it.match or {}).get("device_id")
            h = hosts.get(int(did)) if did is not None else None
            if h is not None:
                it.privilege_state, it.os_version = h.privilege_state, h.os_version
        sets = [
            preview_counts(s, (results[s["query"]].rows if s["query"] in results
                               and results[s["query"]].status == "ok" else []),
                           max_setting=set_max)
            for s in snapshot.get("instance_sets") or []
        ]  # fmt: skip
        out: dict[str, Any] = {
            "about": about,
            "about_error": about_error,
            "seed_device_id": seed_id,
            "nodes": [it.out() for it in items],
            "counts": counts_of(sets, results, set_max, int(runner.ctx.query_max_rows)),
        }
        if about_error is not None:
            out["warnings"] = [
                f"The cluster could not be read through the seed: "
                f"{about_error['message_l10n']['en']}"[:300]
            ]
        return out

    return block


async def read_about(session: Any, seed: Any, snapshot: Mapping[str, Any], probe: Any) -> Any:
    """Apply: the `cluster` query once through the seed (its variant from the probe); raises
    seed_not_cluster_node. Returns `about` (None when the seed could not be read)."""
    import asyncio

    from netmon.infra import credentials as cr
    from netmon.infra.bindings import preview as pv
    from netmon.infra.bindings import resolve

    q = resolve.query_of(snapshot, CLUSTER_QUERY)
    if q is None:
        return None
    variant = probe.variant_choice.get(CLUSTER_QUERY) if q.get("variants") else None
    rq = pv._resolved(q, variant, 0)  # noqa: SLF001
    if rq is None:
        return None
    rt = session.info.get("rt")
    handles, blocked = await cr.runner_credentials(session, seed, resolve.sources(snapshot))
    from netmon.api.bindings import _device_ref, _exec_ctx  # the bind route's own helpers

    runner = pv.Runner(
        _device_ref(seed),
        await _exec_ctx(session),
        credentials=handles,
        open_credential=cr.opener(rt) if rt is not None else None,
        blocked=blocked,
    )
    await session.rollback()
    try:
        res = await asyncio.wait_for(runner.run(rq, rq.timeout_s), rq.timeout_s + 5)
    except TimeoutError:
        return None
    finally:
        await runner.close()
    about, _err = about_of(res, None, 0)
    return about


async def after_bind(
    session: Any, b: Any, seed: Any, about: Mapping[str, Any] | None, body: Any, actx: Any
) -> None:
    """In the bind's transaction: the cluster source row and the bind-time node choice."""
    nodes = getattr(body, "nodes", None)
    pending = None
    if nodes is not None:
        pending = {
            "group_id": int(nodes.group_id),
            "templates": list(nodes.templates or []),
            "overrides": dict(nodes.overrides or {}) or None,
            "actor": {
                "type": actx.actor_type,
                "user_id": actx.actor_user_id,
                "name": actx.actor_name,
                "token_id": actx.token_id,
                "ip": actx.ip,
            },
        }
    a = dict(about or {})
    await session.execute(
        text(
            "INSERT INTO infra_cluster_sources (binding_id, cluster_name, cluster_fqdn, "
            "functional_level, quorum_type, node_order, pending_nodes) VALUES (:b, :n, :f, :l, "
            ":q, CAST(:o AS jsonb), CAST(:p AS jsonb)) ON CONFLICT (binding_id) DO NOTHING"
        ),
        {
            "b": b.id,
            "n": a.get("name") or None,
            "f": a.get("fqdn"),
            "l": a.get("functional_level"),
            "q": a.get("quorum_type"),
            "o": json.dumps([int(seed.id)]),
            "p": json.dumps(pending) if pending is not None else None,
        },
    )
