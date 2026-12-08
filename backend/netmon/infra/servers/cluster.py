"""[infra-S4] S4-06 failover-cluster nodes ↔ devices (architecture § IT.9.4; data-model
§ [infra-S4]; api.md § [infra-S4] `ClusterNodeItem` and the nodes endpoints).

- **Preview** (`preview`, no remote call): every node of the binding's stored `nodes` set with its
  state and its proposal — `existing` (already a `member_of` device of this cluster), `link`
  (exactly one device matches by name, case-insensitive, also the short name before the first
  dot — the S1 matcher `inventory.hosts.match_devices`; a cluster node has no address in
  `MSCluster_Node`), `create` (no match) or `skip` with `ambiguous` (several matches, or one
  device that is the only match of another node: never linked automatically). The cluster
  device itself and devices already members of this cluster are never candidates.
- **Confirm** (`confirm`): nothing is created before it. Per node the override or the
  proposal; at most `BATCH` nodes per transaction: a created device (`infra_kind = server`,
  the chosen group, `host` = the node name + the cluster's DNS suffix when known), optional
  template bindings with defaults (as the AD import: no per-device dry run), the `member_of`
  relation (source `winrm`, `binding_id` = the cluster binding), the node appended to the
  node order; created devices are remembered (`created_nodes`): an unbind deletes / pauses only
  those, linked devices are only unlinked. One audit row `infra_cluster.nodes_confirm`.
  Repeatable. Ambiguous / unmatched link overrides → 422 at `["body","overrides","<name>"]`.
- **Bind-time choice** (`pending_nodes`): stored with the binding, applied once after the
  first collection that wrote the cluster's results (`after_write`, also after a restart).
- **Later changes** (`after_write`, after each cluster write, once confirmed): a node present
  in the set and not a member → one `infra_sync` event and audit `infra_cluster.node_added`
  (actor system) — nothing created (owner item 14 provisional default); a member device whose
  node is no longer present → kept, marked "no longer a member" (`nodes` set `present =
  false`), audit `infra_cluster.node_evicted` once (`node_notices`).
- **Unlink** (`unlink`): deletes only the `member_of` row; the device is untouched.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import text

from netmon.infra import event_texts

BATCH = 100
NODES_SET = "nodes"
MAX_TEMPLATES = 10
# MSCluster_Node.State (IT.9.2) -> ClusterNodeItem.state
NODE_STATES = {"0": "up", "1": "down", "2": "paused", "3": "joining", "-1": "unknown"}
NOT_COLLECTING = ("blocked", "backoff", "disabled")


@dataclass
class NodeItem:
    name: str
    state: str
    present: bool
    device_id: int | None  # already a member device of this cluster
    match: dict[str, Any] | None = None
    ambiguous: bool = False
    proposed: str = "create"
    collecting: bool | None = None
    privilege_state: str | None = None
    os_version: str | None = None

    def out(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "state": self.state,
            "device_id": self.device_id,
            "match": self.match,
            "ambiguous": self.ambiguous,
            "proposed": self.proposed,
            "collecting": self.collecting,
            "privilege_state": self.privilege_state,
            "os_version": self.os_version,
        }


@dataclass
class Result:
    created: list[int] = field(default_factory=list)
    linked: list[int] = field(default_factory=list)
    skipped: int = 0
    names: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)  # bind-with-defaults problems, per device


def _json(v: Any) -> Any:
    return json.loads(v) if isinstance(v, str) else v


def state_of(raw: Any) -> str:
    return NODE_STATES.get(str(raw).strip(), "unknown") if raw is not None else "unknown"


# ---------------------------------------------------------------- reads
async def cluster_row(session: Any, bid: int) -> Any:
    """The binding's device and `infra_cluster_sources` row (None: not a cluster binding)."""
    return (
        await session.execute(
            text(
                "SELECT b.id, b.device_id, b.resolved ? 'members' AS is_cluster, d.name, "
                "d.group_id, cs.cluster_fqdn, cs.node_order, cs.nodes_confirmed_at, "
                "cs.created_nodes, cs.node_notices, cs.pending_nodes "
                "FROM template_bindings b JOIN devices d ON d.id = b.device_id "
                "LEFT JOIN infra_cluster_sources cs ON cs.binding_id = b.id WHERE b.id = :b"
            ),
            {"b": bid},
        )
    ).first()


async def members(session: Any, bid: int) -> dict[int, str]:
    """member device id -> its name (the `member_of` relations of this cluster binding)."""
    rows = await session.execute(
        text(
            "SELECT r.from_device_id AS id, d.name FROM infra_relations r "
            "JOIN template_bindings b ON b.id = r.binding_id "
            "JOIN devices d ON d.id = r.from_device_id "
            "WHERE r.binding_id = :b AND r.kind = 'member_of' AND r.source = 'winrm' "
            "AND r.to_device_id = b.device_id ORDER BY r.from_device_id"
        ),
        {"b": bid},
    )
    return {int(r.id): r.name for r in rows}


async def _nodes(session: Any, bid: int) -> list[tuple[str, str, bool]]:
    """(name, state, present) of the stored `nodes` set, by name."""
    rows = await session.execute(
        text(
            "SELECT i.key, i.label, i.attributes, i.present FROM infra_instances i "
            "JOIN infra_instance_sets s ON s.id = i.set_id "
            "WHERE s.binding_id = :b AND s.set_key = :k ORDER BY lower(i.label), i.key"
        ),
        {"b": bid, "k": NODES_SET},
    )
    out = []
    for r in rows:
        attrs = _json(r.attributes) or {}
        out.append((str(r.label or r.key), state_of(attrs.get("State")), bool(r.present)))
    return out


async def _candidates(session: Any, cluster_device: int, member_ids: Iterable[int]) -> list[dict]:
    skip = {cluster_device, *member_ids}
    rows = await session.execute(text("SELECT id, name, host FROM devices ORDER BY id"))
    return [dict(r._mapping) for r in rows if int(r.id) not in skip]  # noqa: SLF001


def plan_nodes(
    nodes: list[tuple[str, str, bool]],
    member_names: Mapping[int, str],
    devices: list[Mapping[str, Any]],
) -> list[NodeItem]:
    """The proposal per node (pure): S1 rules, ambiguous never linked."""
    from netmon.infra.inventory.hosts import match_devices

    by_member = {name.lower(): did for did, name in member_names.items()}
    short_member = {name.split(".", 1)[0].lower(): did for did, name in member_names.items()}
    items: list[NodeItem] = []
    found: dict[str, list[Mapping[str, Any]]] = {}
    claims: dict[int, int] = {}
    for name, state, present in nodes:
        did = by_member.get(name.lower()) or short_member.get(name.split(".", 1)[0].lower())
        items.append(NodeItem(name, state, present, did))
        if did is None:
            found[name] = match_devices(name, None, devices)
            if len(found[name]) == 1:
                one = int(found[name][0]["id"])
                claims[one] = claims.get(one, 0) + 1
    for it in items:
        if it.device_id is not None:
            it.proposed = "existing"
            continue
        if not it.present:
            it.proposed = "skip"  # evicted before it was ever linked
            continue
        hits = found[it.name]
        if len(hits) > 1 or (len(hits) == 1 and claims[int(hits[0]["id"])] > 1):
            it.ambiguous, it.proposed = True, "skip"
        elif len(hits) == 1:
            d = hits[0]
            it.match = {"device_id": int(d["id"]), "device_name": d["name"], "by": "name"}
            it.proposed = "link"
    return items


async def preview(session: Any, bid: int) -> list[NodeItem]:
    """api.md `GET /api/infra/clusters/{id}/nodes/preview`: from the stored set, no remote
    call."""
    row = await cluster_row(session, bid)
    if row is None:
        return []
    mem = await members(session, bid)
    items = plan_nodes(
        await _nodes(session, bid), mem, await _candidates(session, row.device_id, mem)
    )
    ids = [i.device_id or (i.match or {}).get("device_id") for i in items]
    ids = [int(d) for d in ids if d is not None]
    if ids:
        state = {
            int(r.id): r
            for r in await session.execute(
                text(
                    "SELECT d.id, h.privilege_state, h.os_version, cs.state FROM devices d "
                    "LEFT JOIN infra_winrm_hosts h ON h.device_id = d.id "
                    "LEFT JOIN infra_collection_state cs ON cs.device_id = d.id "
                    "AND cs.source = 'winrm' WHERE d.id = ANY(:ids)"
                ),
                {"ids": ids},
            )
        }
        for it in items:
            did = it.device_id or (it.match or {}).get("device_id")
            r = state.get(int(did)) if did is not None else None
            if r is None:
                continue
            it.privilege_state, it.os_version = r.privilege_state, r.os_version
            if it.device_id is not None:
                it.collecting = r.state not in NOT_COLLECTING
    return items


# ---------------------------------------------------------------- confirm
def check_overrides(items: list[NodeItem], overrides: Mapping[str, str] | None) -> None:
    """422 at `["body","overrides","<name>"]` for an unknown node, a value outside link /
    create / skip, or a link without a unique match."""
    from netmon.api.errors import validation_error

    by_name = {i.name: i for i in items}
    for name, how in (overrides or {}).items():
        loc = ["body", "overrides", name]
        it = by_name.get(name)
        if it is None:
            raise validation_error(loc, f"unknown node: {name}")
        if how not in ("link", "create", "skip"):
            raise validation_error(loc, "must be one of: link, create, skip")
        if how == "link" and (it.match is None or it.ambiguous):
            raise validation_error(loc, "no unique device to link: choose create or skip")


def _node_host(name: str, cluster_fqdn: str | None) -> str:
    """A created node's host: its name with the cluster's DNS suffix when known."""
    if "." not in name and cluster_fqdn and "." in cluster_fqdn:
        return f"{name}.{cluster_fqdn.split('.', 1)[1]}"[:255]
    return name[:255]


def _is_dns_name(host: str | None) -> bool:
    import ipaddress

    if not host or "." not in host:
        return False
    try:
        ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return True
    return False


async def suffix_source(session: Any, row: Any) -> str | None:
    """The name whose DNS suffix created nodes get: the cluster's FQDN when it was read, else
    (MSCluster_Cluster is not readable with read-only cluster access, owner's cluster
    2026-12-07) the DNS name of the first member in the node order (the seed), else of the
    cluster device itself. None when none is a DNS name."""
    if row.cluster_fqdn:
        return str(row.cluster_fqdn)
    ids = [int(i) for i in (row.node_order or [])]
    hosts = {
        int(r.id): r.host
        for r in await session.execute(
            text("SELECT id, host FROM devices WHERE id = ANY(:ids)"),
            {"ids": [*ids, int(row.device_id)]},
        )
    }
    for did in [*ids, int(row.device_id)]:
        if _is_dns_name(hosts.get(did)):
            return str(hosts[did])
    return None


async def confirm(
    session_factory: Any,
    rt: Any,
    bid: int,
    *,
    group_id: int,
    templates: list[str] | None = None,
    overrides: Mapping[str, str] | None = None,
    ctx: Any = None,
    lang: str = "en",
) -> Result:
    """Create / link the nodes (see the module docstring). Each batch of ≤ `BATCH` nodes is one
    transaction; the audit row goes with the last one."""
    from netmon.infra.bindings import service as svc
    from netmon.infra.inventory.hosts import bind_defaults
    from netmon.models import Device
    from netmon.services import audit

    async with session_factory() as session:
        row = await cluster_row(session, bid)
        items = await preview(session, bid)
        suffix = await suffix_source(session, row) if row is not None and row.is_cluster else None
    if row is None or not row.is_cluster:
        return Result()
    check_overrides(items, overrides)
    over = dict(overrides or {})
    todo: list[tuple[NodeItem, str]] = []
    res = Result()
    for it in items:
        if it.proposed == "existing":
            continue
        how = over.get(it.name, it.proposed)
        if how == "skip" or (how == "link" and (it.match is None or it.ambiguous)):
            res.skipped += 1
            continue
        todo.append((it, how))
    new_bindings: list[int] = []  # [infra-S6] their first probe and collection after the commit
    for start in range(0, max(len(todo), 1), BATCH):
        chunk = todo[start : start + BATCH]
        last = start + BATCH >= len(todo)
        async with session_factory() as session:
            mem = await members(session, bid)
            added: list[int] = []
            created: list[int] = []
            for it, how in chunk:
                if how == "link":
                    did = int(it.match["device_id"])  # type: ignore[index]
                    if did in mem:
                        continue  # linked meanwhile
                    dev = await session.get(Device, did)
                    if dev is None:
                        res.skipped += 1
                        continue
                else:
                    dev = Device(
                        group_id=group_id,
                        name=it.name[:255],
                        host=_node_host(it.name, suffix),
                        infra_kind="server",
                        enabled=True,
                    )
                    session.add(dev)
                    await session.flush()
                    created.append(int(dev.id))
                    for tid in (templates or [])[:MAX_TEMPLATES]:
                        err = await bind_defaults(session, dev, tid, lang)
                        if err:
                            res.errors.append(f"{it.name}: {err}")
                await session.execute(
                    text(
                        "INSERT INTO infra_relations (from_device_id, kind, to_device_id, "
                        "source, binding_id) VALUES (:n, 'member_of', :c, 'winrm', :b) "
                        "ON CONFLICT DO NOTHING"
                    ),
                    {"n": dev.id, "c": row.device_id, "b": bid},
                )
                mem[int(dev.id)] = dev.name
                added.append(int(dev.id))
                (res.created if how == "create" else res.linked).append(int(dev.id))
                res.names.append(it.name)
            await session.execute(
                text(
                    "INSERT INTO infra_cluster_sources AS s (binding_id, node_order, "
                    "created_nodes, nodes_confirmed_at) VALUES (:b, CAST(:o AS jsonb), "
                    "CAST(:c AS jsonb), now()) ON CONFLICT (binding_id) DO UPDATE SET "
                    "node_order = s.node_order || (SELECT COALESCE(jsonb_agg(x), '[]'::jsonb) "
                    "FROM jsonb_array_elements(EXCLUDED.node_order) x "
                    "WHERE NOT s.node_order @> jsonb_build_array(x)), "
                    "created_nodes = s.created_nodes || EXCLUDED.created_nodes, "
                    "nodes_confirmed_at = COALESCE(s.nodes_confirmed_at, now())"
                ),
                {"b": bid, "o": json.dumps(added), "c": json.dumps(created)},
            )
            if last:
                actx = ctx if ctx is not None else audit.AuditCtx.system(rt)
                await audit.record(
                    session,
                    actx,
                    "infra_cluster.nodes_confirm",
                    audit.entity("device", row.device_id, row.name, device_id=row.device_id),
                    {
                        "binding_id": [None, bid],
                        "group_id": [None, group_id],
                        "templates": [None, list(templates or []) or None],
                        "created": [None, len(res.created)],
                        "linked": [None, len(res.linked)],
                        "skipped": [None, res.skipped],
                        "overrides": [None, over or None],
                    },
                )
            await session.commit()
            new_bindings += svc.take_new_bindings(session)
    _changed(rt, bid, res.created + res.linked)
    if res.created + res.linked:
        svc.collector_changed(rt, bid)
    svc.first_run(rt, new_bindings)
    return res


def _changed(rt: Any, bid: int, device_ids: list[int], action: str = "updated") -> None:
    hub = getattr(rt, "hub", None)
    if hub is None:
        return
    hub.broadcast("config.changed", {"entity": "infra_cluster_source", "id": bid, "action": action})
    if device_ids:
        hub.broadcast(
            "config.changed",
            {"entity": "device", "id": device_ids[0], "ids": device_ids, "action": "updated"},
        )


# ---------------------------------------------------------------- unlink / unbind
async def unlink(session: Any, rt: Any, bid: int, device_id: int, ctx: Any) -> bool:
    """Delete the node's `member_of` row (the device untouched); drop it from the node order
    and from the created devices (an unbind no longer touches it). False: not a member."""
    from netmon.services import audit

    row = await cluster_row(session, bid)
    if row is None:
        return False
    gone = (
        await session.execute(
            text(
                "DELETE FROM infra_relations WHERE binding_id = :b AND kind = 'member_of' "
                "AND source = 'winrm' AND from_device_id = :d AND to_device_id = :c "
                "RETURNING from_device_id"
            ),
            {"b": bid, "d": device_id, "c": row.device_id},
        )
    ).first()
    if gone is None:
        return False
    # (jsonb `-` removes string elements only: the device ids are numbers)
    await session.execute(
        text(
            "UPDATE infra_cluster_sources SET "
            "node_order = (SELECT COALESCE(jsonb_agg(x), '[]'::jsonb) "
            "FROM jsonb_array_elements(node_order) x WHERE x <> to_jsonb(CAST(:d AS int))), "
            "created_nodes = (SELECT COALESCE(jsonb_agg(x), '[]'::jsonb) "
            "FROM jsonb_array_elements(created_nodes) x WHERE x <> to_jsonb(CAST(:d AS int))) "
            "WHERE binding_id = :b"
        ),
        {"b": bid, "d": device_id},
    )
    await audit.record(
        session,
        ctx,
        "infra_cluster.node_unlink",
        audit.entity("device", row.device_id, row.name, device_id=row.device_id),
        {"binding_id": [None, bid], "node_device_id": [device_id, None]},
    )
    return True


@dataclass
class UnbindPlan:
    created: list[int] = field(default_factory=list)  # node devices this cluster created
    linked: list[int] = field(default_factory=list)  # pre-existing devices it linked


async def unbind_plan(session: Any, bid: int) -> UnbindPlan:
    """What unbinding the cluster touches (api.md `DELETE /api/bindings/{id}` `devices`): only
    the member devices it created are deleted / paused; linked ones are only unlinked (the
    relations go with the binding)."""
    row = await cluster_row(session, bid)
    out = UnbindPlan()
    if row is None:
        return out
    created = {int(x) for x in (_json(row.created_nodes) or []) if isinstance(x, int)}
    for did in sorted(await members(session, bid)):
        (out.created if did in created else out.linked).append(did)
    return out


# ---------------------------------------------------------------- after a cluster write
def _checked(rt: Any) -> set[int]:
    s = getattr(rt, "_cluster_pending_checked", None)
    if s is None:
        s = set()
        rt._cluster_pending_checked = s
    return s  # type: ignore[no-any-return]


def after_write(rt: Any, binding_ids: Iterable[int]) -> None:
    """Called by the writer after a batch with cluster results was committed: the bind-time
    node choice (once per binding and process) and the new / evicted node notices."""
    spawn = getattr(rt, "spawn", None)
    if spawn is None:
        return
    for bid in dict.fromkeys(binding_ids):
        spawn(on_written(rt, bid))


async def on_written(rt: Any, bid: int) -> None:
    import logging

    try:
        if bid not in _checked(rt):
            _checked(rt).add(bid)
            await apply_pending(rt, bid)
        await notices(rt, bid)
    except Exception:  # noqa: BLE001 - never breaks the writer
        logging.getLogger("netmon.infra.servers").exception("cluster node follow-up failed")


async def apply_pending(rt: Any, bid: int) -> bool:
    """Claim the binding's `pending_nodes` (cleared in the same statement: applied once) and
    confirm with it; on a failure the choice is put back."""
    from netmon.services import audit

    async with rt.sessionmaker() as session:
        p = (
            await session.execute(
                text(
                    "UPDATE infra_cluster_sources s SET pending_nodes = NULL FROM "
                    "(SELECT pending_nodes FROM infra_cluster_sources WHERE binding_id = :b "
                    "FOR UPDATE) o WHERE s.binding_id = :b AND o.pending_nodes IS NOT NULL "
                    "RETURNING o.pending_nodes"
                ),
                {"b": bid},
            )
        ).scalar_one_or_none()
        await session.commit()
    p = _json(p)
    if not p:
        return False
    a = p.get("actor") or {}
    ctx = audit.AuditCtx(
        actor_type=str(a.get("type") or "system"),
        actor_user_id=a.get("user_id"),
        actor_name=str(a.get("name") or ""),
        token_id=a.get("token_id"),
        ip=a.get("ip"),
        enabled=audit.audit_enabled(rt),
    )
    try:
        await confirm(
            rt.sessionmaker,
            rt,
            bid,
            group_id=int(p["group_id"]),
            templates=p.get("templates"),
            overrides=p.get("overrides"),
            ctx=ctx,
        )
    except Exception:
        async with rt.sessionmaker() as session:
            await session.execute(
                text(
                    "UPDATE infra_cluster_sources SET pending_nodes = CAST(:p AS jsonb) "
                    "WHERE binding_id = :b AND pending_nodes IS NULL"
                ),
                {"b": bid, "p": json.dumps(p)},
            )
            await session.commit()
        _checked(rt).discard(bid)
        raise
    return True


async def notices(rt: Any, bid: int) -> tuple[list[str], list[str]]:
    """New nodes (present, not a member) and evicted members (their node no longer present):
    announced once each (`node_notices`); nothing created, deleted or paused. Only after the
    node preview was confirmed (before it every node is new). Returns (added, evicted)."""
    from netmon.services import audit
    from netmon.services import events as events_svc

    async with rt.sessionmaker() as session:
        row = await cluster_row(session, bid)
        if row is None or not row.is_cluster or row.nodes_confirmed_at is None:
            return [], []
        nodes = await _nodes(session, bid)
        mem = await members(session, bid)
        items = plan_nodes(nodes, mem, [])
        seen = dict(_json(row.node_notices) or {})
        new_names = [i.name for i in items if i.device_id is None and i.present]
        evicted = [i.name for i in items if i.device_id is not None and not i.present]
        current = {n: "added" for n in new_names} | {n: "evicted" for n in evicted}
        added_now = [n for n in new_names if seen.get(n) != "added"]
        evicted_now = [n for n in evicted if seen.get(n) != "evicted"]
        if current == seen:
            return [], []
        await session.execute(
            text(
                "UPDATE infra_cluster_sources SET node_notices = CAST(:n AS jsonb) "
                "WHERE binding_id = :b"
            ),
            {"b": bid, "n": json.dumps(current)},
        )
        evs = []
        actx = audit.AuditCtx.system(rt)
        ent = audit.entity("device", row.device_id, row.name, device_id=row.device_id)
        for name in added_now:
            await audit.record(session, actx, "infra_cluster.node_added", ent,
                               {"binding_id": [None, bid], "node": [None, name]})  # fmt: skip
        for name in evicted_now:
            await audit.record(session, actx, "infra_cluster.node_evicted", ent,
                               {"binding_id": [None, bid], "node": [name, None]})  # fmt: skip
        if added_now:
            n = len(added_now)
            evs.append(
                await events_svc.add_event(
                    session,
                    "infra_sync",
                    event_texts.render(
                        "infra_sync",
                        "nodes_new_one" if n == 1 else "nodes_new",
                        count=n,
                        cluster=row.name,
                        nodes=", ".join(added_now),
                    )["en"],  # fmt: skip
                    device_id=row.device_id,
                    device_name=row.name,
                    group_id=row.group_id,
                )
            )
        await session.commit()
    events_svc.published(rt, evs)
    _changed(rt, bid, [])
    return added_now, evicted_now


# ---------------------------------------------------------------- [S4-07] ClusterSource
async def cluster_binding_ids(session: Any) -> list[int]:
    rows = await session.execute(
        text(
            "SELECT b.id FROM template_bindings b JOIN devices d ON d.id = b.device_id "
            "WHERE b.resolved ? 'members' ORDER BY lower(d.name), b.id"
        )
    )
    return [int(r.id) for r in rows]


async def via_of(session: Any, device_ids: Iterable[int]) -> dict[int, tuple[int, str]]:
    """cluster device id -> (the node that served its last collection, its name)."""
    ids = sorted(set(device_ids))
    if not ids:
        return {}
    rows = await session.execute(
        text(
            "SELECT b.device_id, cs.collection_device_id AS via, n.name FROM template_bindings b "
            "JOIN infra_cluster_sources cs ON cs.binding_id = b.id "
            "JOIN devices n ON n.id = cs.collection_device_id "
            "WHERE b.device_id = ANY(:ids) AND b.resolved ? 'members'"
        ),
        {"ids": ids},
    )
    return {int(r.device_id): (int(r.via), r.name) for r in rows}


async def source_out(session: Any, rt: Any, bid: int) -> dict[str, Any] | None:
    """api.md `ClusterSource` (None: no such binding; raise nothing)."""
    from netmon.infra import credentials as cr
    from netmon.infra import texts
    from netmon.infra.bindings import version as ver
    from netmon.infra.servers import servers_on

    row = await cluster_row(session, bid)
    if row is None or not row.is_cluster:
        return None
    b = (
        await session.execute(
            text(
                "SELECT b.resolved, b.detected_version, b.version_status, b.detected_facts, "
                "cs.cluster_name, cs.functional_level, cs.quorum_type, cs.node_failures, "
                "cs.collection_device_id, cd.name AS collection_name "
                "FROM template_bindings b "
                "LEFT JOIN infra_cluster_sources cs ON cs.binding_id = b.id "
                "LEFT JOIN devices cd ON cd.id = cs.collection_device_id WHERE b.id = :b"
            ),
            {"b": bid},
        )
    ).one()
    now = rt.clock.now()
    sctx = await ver.support_ctx(session, now)
    status, support = ver.support_view(
        _json(b.resolved) or {}, b.detected_version, b.version_status, sctx,
        facts=_json(b.detected_facts),
    )  # fmt: skip
    items = await preview(session, bid)
    order = [int(x) for x in (_json(row.node_order) or []) if isinstance(x, int)]
    failures = [
        {"device_id": int(k), "at": v.get("at"), "step": v.get("step"), "class": v.get("class")}
        for k, v in sorted((_json(b.node_failures) or {}).items())
        if str(k).isdigit() and isinstance(v, Mapping)
    ]
    st = (
        await session.execute(
            text("SELECT * FROM infra_collection_state WHERE device_id = :d AND source = 'winrm'"),
            {"d": row.device_id},
        )
    ).first()
    collection = None
    if st is not None:
        labels = await cr.credential_labels(session, {st.credential_ref} - {None})
        collection = texts.state_out(st._mapping, labels, now=now)  # noqa: SLF001
        collection["via_device_id"] = b.collection_device_id
        collection["via_device_name"] = b.collection_name
    confirmed = row.nodes_confirmed_at is not None
    return {
        "binding_id": bid,
        "device_id": int(row.device_id),
        "device_name": row.name,
        "cluster": {
            "name": b.cluster_name,
            "fqdn": row.cluster_fqdn,
            "functional_level": b.functional_level,
            "quorum_type": b.quorum_type,
        },
        "version_status": status,
        "support": support,
        "nodes": [i.out() for i in items],
        "node_order": order,
        "collection_device": (
            {"id": int(b.collection_device_id), "name": b.collection_name}
            if b.collection_device_id is not None
            else None
        ),
        "node_failures": failures,
        "new_nodes": (
            sum(1 for i in items if i.device_id is None and i.present) if confirmed else 0
        ),
        "evicted_with_device": sum(1 for i in items if i.device_id is not None and not i.present),
        "stale": not servers_on(rt) or st is None or st.state != "ok",
        "collection": collection,
    }


async def set_order(session: Any, rt: Any, bid: int, device_ids: list[int], ctx: Any) -> None:
    """`PUT …/node-order`: a permutation of the member devices (else 422)."""
    from netmon.api.errors import validation_error
    from netmon.services import audit

    row = await cluster_row(session, bid)
    mem = await members(session, bid)
    if len(device_ids) != len(set(device_ids)) or set(device_ids) != set(mem):
        raise validation_error(
            ["body", "device_ids"], "must list each member device of the cluster exactly once"
        )
    old = [int(x) for x in (_json(row.node_order) or []) if isinstance(x, int)]
    await session.execute(
        text(
            "INSERT INTO infra_cluster_sources AS s (binding_id, node_order) "
            "VALUES (:b, CAST(:o AS jsonb)) ON CONFLICT (binding_id) DO UPDATE "
            "SET node_order = EXCLUDED.node_order"
        ),
        {"b": bid, "o": json.dumps(device_ids)},
    )
    await audit.record(
        session,
        ctx,
        "infra_cluster.node_order",
        audit.entity("device", row.device_id, row.name, device_id=row.device_id),
        {"binding_id": [None, bid], "node_order": [old, device_ids]},
    )
