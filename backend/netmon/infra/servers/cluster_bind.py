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
  `422 seed_not_cluster_node`, in the dry run and on apply. `MSCluster_Cluster` is denied to a
  read-only cluster account (owner's cluster, 2026-12-07): then membership and `about` come from
  the readable `nodes` / `resources` (`about_of`), with one line in the warnings.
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


NODES_QUERY = "nodes"
RESOURCES_QUERY = "resources"
# the witness resource types (a core resource of one of them is the quorum witness)
WITNESS_TYPES = {"File Share Witness": "File Share Witness", "Cloud Witness": "Cloud Witness",
                 "Physical Disk": "Disk Witness"}  # fmt: skip
NO_WITNESS = "No witness (node majority)"
CLASS_DENIED_WARNING = (
    "The cluster's own properties (MSCluster_Cluster) are not readable with read-only cluster "
    "access, as expected: the cluster's FQDN and functional level are not shown and the quorum "
    "type is derived from the witness resource. Monitoring does not need them."
)


SERVICE_QUERY = "cluster_service"
CLUSSVC_HIDDEN_WARNING = (
    "The cluster service (ClusSvc) is not listed for this account on the seed, although the node "
    "is a cluster member: Windows lists a service only when its own security descriptor lets the "
    "account read it. On every node, add a read ACE for the account to the service "
    "(sc.exe sdshow ClusSvc, then sc.exe sdset ClusSvc with (A;;CCLCSWLOCRRC;;;<account SID>) "
    "added to the D: part); until then the cluster service is not monitored."
)


def extra_warnings(results: Mapping[str, Any]) -> list[str]:
    """Preview notes from the readable results: ClusSvc not listed on a member (owner finding
    3: the service's own descriptor hides it — 0 rows, no fault)."""
    nodes = _ok_rows(results.get(NODES_QUERY))
    svc = _ok_rows(results.get(SERVICE_QUERY))
    if nodes and svc is not None and not svc:
        return [CLUSSVC_HIDDEN_WARNING]
    return []


def _ok_rows(res: Any) -> list[dict[str, Any]] | None:
    return list(res.rows) if res is not None and res.status == "ok" else None


def witness_of(resources_res: Any) -> str | None:
    """The quorum witness derived from MSCluster_Resource (readable with read-only cluster
    access): the type of the core witness resource, `NO_WITNESS` when the cluster has none,
    None when the resources were not read."""
    rows = _ok_rows(resources_res)
    if rows is None:
        return None
    for r in rows:
        core = r.get("CoreResource")
        if (core is True or str(core).lower() == "true") and str(r.get("Type")) in WITNESS_TYPES:
            return WITNESS_TYPES[str(r.get("Type"))]
    return NO_WITNESS


def about_of(
    cluster_res: Any,
    os_res: Any,
    node_count: int,
    *,
    nodes_res: Any = None,
    resources_res: Any = None,
    fallback_name: str | None = None,
) -> tuple[Any, Any]:
    """(`about`, `about_error`) of the `cluster` query's result; raises seed_not_cluster_node
    when the seed answered but is not a member.

    MSCluster_Cluster is denied to a read-only cluster account (owner's cluster, 2026-12-07).
    Then the seed is a member when it lists the nodes (`nodes_res`), and `about` is what the
    readable classes give: the name `fallback_name` (the cluster device's), no FQDN, no
    functional level, the quorum type from the witness resource (`witness_of`)."""

    def num(v: Any) -> int | None:
        try:
            return int(v) if v is not None and str(v) != "" else None
        except (TypeError, ValueError):
            return None

    os_row = os_res.rows[0] if os_res is not None and os_res.status == "ok" and os_res.rows else {}
    if cluster_res is not None and cluster_res.status == "ok" and cluster_res.rows:
        row = cluster_res.rows[0]
        return {
            "name": str(row.get("Name") or "")[:256],
            "fqdn": (str(row["Fqdn"])[:256] if row.get("Fqdn") else None),
            "functional_level": num(row.get("ClusterFunctionalLevel")),
            "quorum_type": (
                str(row["QuorumType"])[:64] if row.get("QuorumType") else witness_of(resources_res)
            ),
            "os_version": str(os_row.get("Version") or "")[:64],
            "node_count": node_count,
        }, None
    if cluster_res is not None and (
        cluster_res.status in NOT_MEMBER or (cluster_res.status == "ok" and not cluster_res.rows)
    ):
        raise not_member_error()
    if cluster_res is not None and cluster_res.status == "denied" and nodes_res is not None:
        if nodes_res.status in NOT_MEMBER or (nodes_res.status == "ok" and not nodes_res.rows):
            raise not_member_error()
        if nodes_res.status == "ok":
            return {
                "name": str(fallback_name or "")[:256],
                "fqdn": None,
                "functional_level": None,
                "quorum_type": witness_of(resources_res),
                "os_version": str(os_row.get("Version") or "")[:64],
                "node_count": node_count,
            }, None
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
    from netmon.models import Device
    from netmon.services import settings as settings_svc

    devices = await nodes_svc._candidates(session, cluster_device_id, [])  # noqa: SLF001
    cdev = await session.get(Device, int(cluster_device_id))
    cluster_name = str(cdev.name) if cdev is not None else None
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
            results.get(CLUSTER_QUERY), results.get(ABOUT_QUERY), len(nodes),
            nodes_res=nres, resources_res=results.get(RESOURCES_QUERY),
            fallback_name=cluster_name,
        )  # fmt: skip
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
        cres = results.get(CLUSTER_QUERY)
        warnings: list[str] = []
        if about is not None and cres is not None and cres.status == "denied":
            warnings.append(CLASS_DENIED_WARNING)
        if about is not None:
            warnings += extra_warnings(results)
        if warnings:
            out["warnings"] = warnings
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
    others = {}
    for qid in (NODES_QUERY, RESOURCES_QUERY):  # read when MSCluster_Cluster is denied
        oq = resolve.query_of(snapshot, qid)
        if oq is not None:
            ov = probe.variant_choice.get(qid) if oq.get("variants") else None
            others[qid] = pv._resolved(oq, ov, 0)  # noqa: SLF001
    await session.rollback()

    async def run(one: Any) -> Any:
        if one is None:
            return None
        try:
            return await asyncio.wait_for(runner.run(one, one.timeout_s), one.timeout_s + 5)
        except TimeoutError:
            return None

    try:
        res = await run(rq)
        if res is None:
            return None
        nres = rres = None
        if res.status == "denied":
            nres = await run(others.get(NODES_QUERY))
            rres = await run(others.get(RESOURCES_QUERY))
    finally:
        await runner.close()
    about, _err = about_of(res, None, 0, nodes_res=nres, resources_res=rres)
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
