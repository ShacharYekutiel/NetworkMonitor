"""[1.10] Pure structure graph of the AWS inventory (level 1 of architecture § 15.2.5).

account → VPC → subnet (grouped by AZ) → ENI / instance (only inside expanded VPCs), with the
gateways as side nodes: IGW, egress-only IGW, NAT gateway, VPC peering, transit gateway and its
attachments. Whatever lies outside the inventoried network stops at one boundary node per far
end: "internet" behind an IGW / egress-only IGW, and an "external" node for a peer VPC or a TGW
that is not in the inventory (another account, another region, not granted). Nothing is drawn
past AWS's edge.

Output is the `CloudGraph` shape of api.md § [4] Cloud inventory with `level = "structure"`.
Deviation (1.10, docs/dev/aws-inventory-1.10.md): nodes add `count` (ENIs folded into a
collapsed subnet) and node types `external` / `internet` / `account`."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

_EDGE_OK = {"available", "active", "attached", "associated", "in-use"}


@dataclass(frozen=True)
class Res:
    """What the graph needs of one `cloud_resources` row."""

    id: int | None
    account_id: str
    region: str
    type: str
    resource_id: str
    parent_id: str | None
    vpc_id: str | None
    name: str | None
    state: str | None
    data: dict[str, Any] = field(default_factory=dict)


# [1.11 stage I] the provider-neutral node kind (api.md CloudGraph `kind`) of each node type
KIND_OF: dict[str, str] = {
    "account": "account",
    "vpc": "network",
    "subnet": "subnet",
    "eni": "interface",
    "instance": "instance",
    "igw": "gateway",
    "egress_only_igw": "gateway",
    "nat_gateway": "gateway",
    "tgw": "gateway",
    "tgw_attachment": "gateway",
    "peering": "gateway",
    "vpn_connection": "gateway",  # [1.11] listed and searched; not drawn on the map
    "internet": "internet",
    "external": "external",
}


def _node(
    nid: str,
    type_: str,
    label: str,
    *,
    state: str | None = None,
    res: Res | None = None,
    group: str | None = None,
    count: int | None = None,
) -> dict[str, Any]:
    return {
        "id": nid,
        "type": type_,
        "kind": KIND_OF.get(type_, "external"),  # [1.11 stage I]
        "label": label,
        "state": state,
        "resource_id": res.id if res else None,
        "device_ids": [],
        "group": group,
        "bytes": None,
        "drops": None,
        "count": count,
    }


def _edge(a: str, b: str, state: str | None = None) -> dict[str, Any]:
    return {
        "id": f"{a}|{b}",
        "source": a,
        "target": b,
        "kind": "structure",
        "state": state,
        "bytes": None,
        "packets": None,
        "reject_bytes": None,
        "reject_packets": None,
        "path_class": None,
        "via": [],
        "inferred": False,
    }


def _label(r: Res) -> str:
    return f"{r.name} ({r.resource_id})" if r.name and r.name != r.resource_id else r.resource_id


def edge_state(state: str | None) -> str | None:
    """`ok` / `down` / None for an edge colour; anything not known-good is `down`."""
    if state is None:
        return None
    return "ok" if state in _EDGE_OK else "down"


def structure_graph(
    resources: Iterable[Res],
    *,
    expand: Iterable[str] = (),
    account_names: dict[str, str] | None = None,
) -> dict[str, Any]:
    """The level-1 graph. `expand` = VPC ids whose ENIs / instances are drawn; other VPCs show
    their subnets with an ENI `count`. Deleted rows must already be filtered out by the caller."""
    rs = list(resources)
    expand_set = set(expand)
    names = account_names or {}
    nodes: dict[str, dict[str, Any]] = {}
    edges: dict[str, dict[str, Any]] = {}
    notes: list[str] = []

    def add_node(n: dict[str, Any]) -> None:
        nodes.setdefault(n["id"], n)

    def add_edge(a: str, b: str, state: str | None = None) -> None:
        if a in nodes and b in nodes:
            e = _edge(a, b, edge_state(state))
            edges.setdefault(e["id"], e)

    by_type: dict[str, list[Res]] = {}
    for r in rs:
        by_type.setdefault(r.type, []).append(r)
    vpcs = {r.resource_id: r for r in by_type.get("vpc", [])}
    subnets = {r.resource_id: r for r in by_type.get("subnet", [])}
    tgws = {r.resource_id: r for r in by_type.get("tgw", [])}

    def vpc_node(vpc_id: str) -> str:
        return f"vpc:{vpc_id}"

    def external(key: str, label: str) -> str:
        nid = f"ext:{key}"
        add_node(_node(nid, "external", label))
        return nid

    for acct in sorted({r.account_id for r in rs}):
        label = f"{names[acct]} ({acct})" if names.get(acct) else acct
        add_node(_node(f"acct:{acct}", "account", label))

    for v in sorted(vpcs.values(), key=lambda r: r.resource_id):
        add_node(
            _node(
                vpc_node(v.resource_id),
                "vpc",
                _label(v),
                state=v.state,
                res=v,
                group=f"acct:{v.account_id}",
            )
        )
        add_edge(f"acct:{v.account_id}", vpc_node(v.resource_id))

    enis_per_subnet: dict[str, int] = {}
    for e in by_type.get("eni", []):
        if e.parent_id:
            enis_per_subnet[e.parent_id] = enis_per_subnet.get(e.parent_id, 0) + 1

    for s in sorted(subnets.values(), key=lambda r: (str(r.data.get("az")), r.resource_id)):
        if s.vpc_id not in vpcs:
            continue
        collapsed = s.vpc_id not in expand_set
        n = _node(
            f"subnet:{s.resource_id}",
            "subnet",
            _label(s),
            state=s.state,
            res=s,
            group=f"{vpc_node(s.vpc_id)}:{s.data.get('az') or '?'}",
            count=enis_per_subnet.get(s.resource_id, 0) if collapsed else None,
        )
        add_node(n)
        add_edge(vpc_node(s.vpc_id), n["id"])

    internet = None

    def internet_node() -> str:
        nonlocal internet
        if internet is None:
            internet = "internet"
            add_node(_node(internet, "internet", "Internet"))
        return internet

    for kind in ("igw", "egress_only_igw"):
        for g in sorted(by_type.get(kind, []), key=lambda r: r.resource_id):
            if g.vpc_id not in vpcs:
                continue  # detached gateways are listed in the inventory, not drawn
            nid = f"{kind}:{g.resource_id}"
            add_node(_node(nid, kind, _label(g), state=g.state, res=g, group=vpc_node(g.vpc_id)))
            add_edge(vpc_node(g.vpc_id), nid, g.state)
            add_edge(nid, internet_node())

    for nat in sorted(by_type.get("nat_gateway", []), key=lambda r: r.resource_id):
        sid = nat.data.get("subnet_id") or nat.parent_id
        if sid not in subnets or nat.state in ("deleted", "deleting"):
            continue
        nid = f"nat_gateway:{nat.resource_id}"
        add_node(
            _node(
                nid,
                "nat_gateway",
                _label(nat),
                state=nat.state,
                res=nat,
                group=vpc_node(nat.vpc_id or ""),
            )
        )
        add_edge(f"subnet:{sid}", nid, nat.state)

    for t in sorted(tgws.values(), key=lambda r: r.resource_id):
        add_node(
            _node(
                f"tgw:{t.resource_id}",
                "tgw",
                _label(t),
                state=t.state,
                res=t,
                group=f"acct:{t.account_id}",
            )
        )

    for a in sorted(by_type.get("tgw_attachment", []), key=lambda r: r.resource_id):
        if a.state in ("deleted", "deleting"):
            continue
        tgw_id = a.data.get("tgw_id") or a.parent_id
        nid = f"tgw_attachment:{a.resource_id}"
        add_node(_node(nid, "tgw_attachment", _label(a), state=a.state, res=a))
        tgw_nid = (
            f"tgw:{tgw_id}"
            if tgw_id in tgws
            else external(str(tgw_id), f"Transit gateway {tgw_id}")
        )
        add_edge(nid, tgw_nid, a.state)
        rtype, rid = a.data.get("resource_type"), a.data.get("resource_id")
        if rtype == "vpc" and rid in vpcs:
            add_edge(vpc_node(rid), nid, a.state)
        elif rid:
            # VPN / DX gateway / peering / Connect: outside the 1.10 inventory → a boundary node
            add_edge(nid, external(str(rid), f"{rtype or 'resource'} {rid}"), a.state)

    for p in sorted(by_type.get("peering", []), key=lambda r: r.resource_id):
        if p.state in ("deleted", "rejected", "failed", "expired"):
            continue
        sides = [p.data.get("requester") or {}, p.data.get("accepter") or {}]
        ids = []
        for side in sides:
            vid = side.get("vpc_id")
            if vid in vpcs:
                ids.append(vpc_node(vid))
            elif vid:
                owner = side.get("owner") or "?"
                region = side.get("region") or "?"
                ids.append(external(str(vid), f"VPC {vid} (account {owner}, {region})"))
        if len(ids) == 2:
            nid = f"peering:{p.resource_id}"
            add_node(_node(nid, "peering", _label(p), state=p.state, res=p))
            add_edge(ids[0], nid, p.state)
            add_edge(nid, ids[1], p.state)

    instances = {r.resource_id: r for r in by_type.get("instance", [])}
    for e in sorted(by_type.get("eni", []), key=lambda r: r.resource_id):
        if e.vpc_id not in expand_set or f"subnet:{e.parent_id}" not in nodes:
            continue
        inst_id = e.data.get("instance_id")
        if inst_id:
            inst = instances.get(inst_id)
            nid = f"instance:{inst_id}"
            label = _label(inst) if inst else inst_id
            add_node(
                _node(
                    nid,
                    "instance",
                    label,
                    state=inst.state if inst else None,
                    res=inst,
                    group=f"subnet:{e.parent_id}",
                )
            )
            add_edge(f"subnet:{e.parent_id}", nid)
        else:
            nid = f"eni:{e.resource_id}"
            add_node(
                _node(nid, "eni", _label(e), state=e.state, res=e, group=f"subnet:{e.parent_id}")
            )
            add_edge(f"subnet:{e.parent_id}", nid)

    if not rs:
        notes.append("no_inventory")
    return {
        "level": "structure",
        "nodes": list(nodes.values()),
        "edges": list(edges.values()),
        "others": [],
        "notes": notes,
    }
