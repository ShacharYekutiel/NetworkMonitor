"""[1.10] Pure projections of EC2 Describe* items into inventory rows, the registry, and `diff`.

Input items are the EC2 query-protocol XML items as `ec2api.xml_to_obj` returns them: lowerCamel
keys, `...Set` elements as lists, leaves as strings ("true" / "false" for booleans). Anything the
projection does not name is dropped: user data, console output and similar are never requested,
and fields the UI and the change log do not use are not stored (architecture § 15.2.3).

A registry entry (`TYPES`) = the Describe call, its IAM action, the XML item path, the id field and
the projection. Adding a resource type = one entry here + one policy line (test
`test_cloud_project.py::test_policy_matches_registry`)."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

Item = dict[str, Any]

_CTRL = re.compile(r"[\x00-\x1f\x7f]")
NAME_MAX = 256


def _list(v: Any) -> list[Any]:
    if v is None or v == "":
        return []
    return v if isinstance(v, list) else [v]


def _bool(v: Any) -> bool:
    return str(v).strip().lower() == "true"


def _int(v: Any) -> int | None:
    try:
        return int(str(v))
    except (TypeError, ValueError):
        return None


def _get(d: Any, *path: str) -> Any:
    for p in path:
        if not isinstance(d, dict):
            return None
        d = d.get(p)
    return d


def clean_text(v: Any, max_len: int = NAME_MAX) -> str | None:
    """Control characters removed, length bounded; None for empty."""
    if v is None:
        return None
    s = _CTRL.sub("", str(v)).strip()
    return s[:max_len] or None


def tags_of(item: Item) -> dict[str, str]:
    out: dict[str, str] = {}
    for t in _list(item.get("tagSet")):
        if isinstance(t, dict) and t.get("key"):
            out[str(t["key"])] = str(t.get("value") or "")
    return out


@dataclass(frozen=True)
class Row:
    """One `cloud_resources` row before the collector adds account, region and timestamps."""

    type: str
    resource_id: str
    parent_id: str | None
    vpc_id: str | None
    name: str | None
    cidrs: tuple[str, ...]
    state: str | None
    data: dict[str, Any]


# ---- ENI owner -----------------------------------------------------------------------------

_LAMBDA_RE = re.compile(
    r"^AWS Lambda VPC ENI-(?P<fn>.+?)-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
)
_ELB_RE = re.compile(r"^ELB (?:(?P<kind>app|net|gwy)/(?P<name>[^/]+)/[0-9a-f]+|(?P<classic>\S+))$")
_ID_RE = re.compile(r"\b(nat|vpce|tgw-attach|fs|fsmt)-[0-9a-f]+\b")

_TYPE_OWNER = {
    "nat_gateway": "nat_gateway",
    "natGateway": "nat_gateway",
    "vpc_endpoint": "vpc_endpoint",
    "gateway_load_balancer_endpoint": "vpc_endpoint",
    "transit_gateway": "tgw",
    "lambda": "lambda",
    "network_load_balancer": "elb",
    "gateway_load_balancer": "elb",
    "load_balancer": "elb",
    "efs": "efs",
}


def eni_owner(eni: Item) -> tuple[str, str | None]:
    """(owner_kind, owner_id) of a raw DescribeNetworkInterfaces item.

    Kinds: ec2_instance, elb, lambda, nat_gateway, vpc_endpoint, tgw, efs, rds,
    other_requester_managed, unknown. Uses only interfaceType, requesterManaged, the attachment's
    instanceId and the description (AWS writes the owner there for managed interfaces)."""
    desc = str(eni.get("description") or "")
    itype = str(eni.get("interfaceType") or "")
    inst = _get(eni, "attachment", "instanceId")
    if inst:
        return "ec2_instance", str(inst)
    m = _LAMBDA_RE.match(desc)
    if m or itype == "lambda":
        return "lambda", (m.group("fn") if m else None)
    m = _ELB_RE.match(desc)
    if m:
        return "elb", m.group("name") or m.group("classic")
    if desc.startswith("RDSNetworkInterface"):
        return "rds", None
    kind = _TYPE_OWNER.get(itype)
    if kind is None and desc.startswith("EFS mount target"):
        kind = "efs"
    if kind is None and desc.startswith("Interface for NAT Gateway"):
        kind = "nat_gateway"
    if kind is None and desc.startswith("VPC Endpoint Interface"):
        kind = "vpc_endpoint"
    if kind is None and "Transit Gateway Attachment" in desc:
        kind = "tgw"
    if kind is not None:
        m2 = _ID_RE.search(desc)
        return kind, (m2.group(0) if m2 else None)
    if _bool(eni.get("requesterManaged")):
        return "other_requester_managed", None
    return "unknown", None


# ---- projections --------------------------------------------------------------------------


def _vpc(it: Item, keep: set[str]) -> Row:
    cidrs = [
        a.get("cidrBlock")
        for a in _list(it.get("cidrBlockAssociationSet"))
        if isinstance(a, dict) and _get(a, "cidrBlockState", "state") in (None, "associated")
    ] or [it.get("cidrBlock")]
    v6 = [
        a.get("ipv6CidrBlock")
        for a in _list(it.get("ipv6CidrBlockAssociationSet"))
        if isinstance(a, dict)
    ]
    allc = tuple(c for c in [*cidrs, *v6] if c)
    return _row(
        "vpc",
        it,
        "vpcId",
        None,
        it.get("vpcId"),
        allc,
        it.get("state"),
        {"is_default": _bool(it.get("isDefault")), "owner": it.get("ownerId")},
        keep,
    )


def _subnet(it: Item, keep: set[str]) -> Row:
    v6 = [
        a.get("ipv6CidrBlock")
        for a in _list(it.get("ipv6CidrBlockAssociationSet"))
        if isinstance(a, dict)
    ]
    cidrs = tuple(c for c in [it.get("cidrBlock"), *v6] if c)
    data = {
        "az": it.get("availabilityZone"),
        "az_id": it.get("availabilityZoneId"),
        "cidr": it.get("cidrBlock"),
        "ipv6": [c for c in v6 if c],
        "route_table_id": None,  # set by `link`
        "nacl_id": None,  # set by `link`
    }
    return _row(
        "subnet",
        it,
        "subnetId",
        it.get("vpcId"),
        it.get("vpcId"),
        cidrs,
        it.get("state"),
        data,
        keep,
    )


_ROUTE_TARGETS = (
    ("gatewayId", "gateway"),
    ("natGatewayId", "nat_gateway"),
    ("transitGatewayId", "tgw"),
    ("vpcPeeringConnectionId", "peering"),
    ("egressOnlyInternetGatewayId", "egress_only_igw"),
    ("networkInterfaceId", "eni"),
    ("instanceId", "instance"),
    ("localGatewayId", "local_gateway"),
    ("carrierGatewayId", "carrier_gateway"),
    ("coreNetworkArn", "core_network"),
)


def _route_dest(r: Item) -> str | None:
    return (
        r.get("destinationCidrBlock")
        or r.get("destinationIpv6CidrBlock")
        or r.get("destinationPrefixListId")
    )


def _route_table(it: Item, keep: set[str]) -> Row:
    routes = []
    for r in _list(it.get("routeSet")):
        if not isinstance(r, dict):
            continue
        ttype, tid = None, None
        for key, kind in _ROUTE_TARGETS:
            if r.get(key):
                ttype, tid = kind, r[key]
                break
        if ttype == "gateway":
            ttype = (
                "local"
                if tid == "local"
                else (
                    "igw"
                    if str(tid).startswith("igw-")
                    else "vgw"
                    if str(tid).startswith("vgw-")
                    else "gateway"
                )
            )
        routes.append(
            {
                "dest": _route_dest(r),
                "target_type": ttype,
                "target_id": tid,
                "state": r.get("state"),
            }
        )
    assoc = []
    main = False
    for a in _list(it.get("associationSet")):
        if not isinstance(a, dict):
            continue
        if _bool(a.get("main")):
            main = True
        assoc.append(
            {
                "subnet_id": a.get("subnetId"),
                "gateway_id": a.get("gatewayId"),
                "main": _bool(a.get("main")),
            }
        )
    return _row(
        "route_table",
        it,
        "routeTableId",
        it.get("vpcId"),
        it.get("vpcId"),
        (),
        None,
        {"routes": routes, "associations": assoc, "main": main},
        keep,
    )


def _attached_vpc(it: Item) -> str | None:
    for a in _list(it.get("attachmentSet")) + _list(it.get("attachments")):
        if isinstance(a, dict) and a.get("vpcId"):
            return str(a["vpcId"])
    return None


def _igw(it: Item, keep: set[str]) -> Row:
    vpc = _attached_vpc(it)
    state = next(
        (a.get("state") for a in _list(it.get("attachmentSet")) if isinstance(a, dict)), "detached"
    )
    return _row("igw", it, "internetGatewayId", vpc, vpc, (), state, {}, keep)


def _eigw(it: Item, keep: set[str]) -> Row:
    vpc = _attached_vpc(it)
    state = next(
        (a.get("state") for a in _list(it.get("attachmentSet")) if isinstance(a, dict)), "detached"
    )
    return _row("egress_only_igw", it, "egressOnlyInternetGatewayId", vpc, vpc, (), state, {}, keep)


def _nat(it: Item, keep: set[str]) -> Row:
    addrs = [
        {
            "eni_id": a.get("networkInterfaceId"),
            "private_ip": a.get("privateIp"),
            "public_ip": a.get("publicIp"),
        }
        for a in _list(it.get("natGatewayAddressSet"))
        if isinstance(a, dict)
    ]
    return _row(
        "nat_gateway",
        it,
        "natGatewayId",
        it.get("subnetId"),
        it.get("vpcId"),
        (),
        it.get("state"),
        {
            "subnet_id": it.get("subnetId"),
            "connectivity": it.get("connectivityType"),
            "addresses": addrs,
        },
        keep,
    )


def _side(v: Any) -> dict[str, Any]:
    v = v if isinstance(v, dict) else {}
    return {
        "vpc_id": v.get("vpcId"),
        "owner": v.get("ownerId"),
        "region": v.get("region"),
        "cidr": v.get("cidrBlock"),
    }


def _peering(it: Item, keep: set[str]) -> Row:
    req, acc = _side(it.get("requesterVpcInfo")), _side(it.get("accepterVpcInfo"))
    return _row(
        "peering",
        it,
        "vpcPeeringConnectionId",
        None,
        req["vpc_id"],
        (),
        _get(it, "status", "code"),
        {"requester": req, "accepter": acc, "message": clean_text(_get(it, "status", "message"))},
        keep,
    )


def _tgw(it: Item, keep: set[str]) -> Row:
    return _row(
        "tgw",
        it,
        "transitGatewayId",
        None,
        None,
        (),
        it.get("state"),
        {"owner": it.get("ownerId"), "asn": _int(_get(it, "options", "amazonSideAsn"))},
        keep,
    )


def _tgw_attachment(it: Item, keep: set[str]) -> Row:
    rtype = it.get("resourceType")
    data = {
        "tgw_id": it.get("transitGatewayId"),
        "tgw_owner": it.get("transitGatewayOwnerId"),
        "resource_type": rtype,
        "resource_id": it.get("resourceId"),
        "resource_owner": it.get("resourceOwnerId"),
        "route_table_id": _get(it, "association", "transitGatewayRouteTableId"),
        "association_state": _get(it, "association", "state"),
    }
    vpc = it.get("resourceId") if rtype == "vpc" else None
    return _row(
        "tgw_attachment",
        it,
        "transitGatewayAttachmentId",
        it.get("transitGatewayId"),
        vpc,
        (),
        it.get("state"),
        data,
        keep,
    )


def _vpn_tunnels(it: Item) -> list[dict[str, Any]]:
    """The tunnels of a VPN connection: outside address and status (UP / DOWN) from the
    telemetry, else the address from the tunnel options. Nothing else of a tunnel is kept: the
    options also carry the pre-shared keys, and `customerGatewayConfiguration` the whole
    configuration with them; neither is ever read into the projection."""
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for t in _list(it.get("vgwTelemetry")):
        ip = t.get("outsideIpAddress") if isinstance(t, dict) else None
        if ip and ip not in seen:
            seen.add(ip)
            out.append({"outside_ip": ip, "status": clean_text(t.get("status"), 16)})
    for t in _list(_get(it, "options", "tunnelOptionSet")):
        ip = t.get("outsideIpAddress") if isinstance(t, dict) else None
        if ip and ip not in seen:
            seen.add(ip)
            out.append({"outside_ip": ip, "status": None})
    return out


def _vpn(it: Item, keep: set[str]) -> Row:
    """[1.11] A site-to-site VPN connection (`ec2:DescribeVpnConnections`). Parent: its transit
    gateway, else its virtual private gateway. Kept: ids, type, category, routing options and
    the tunnels' outside addresses with their status; never the configuration or a key."""
    opts = it.get("options") if isinstance(it.get("options"), dict) else {}
    data = {
        "vpn_type": it.get("type"),
        "category": it.get("category"),
        "customer_gateway_id": it.get("customerGatewayId"),
        "vpn_gateway_id": it.get("vpnGatewayId") or None,
        "transit_gateway_id": it.get("transitGatewayId") or None,
        "static_routes_only": _bool(opts.get("staticRoutesOnly")),
        "outside_ip_type": opts.get("outsideIpAddressType") or None,
        "tunnels": _vpn_tunnels(it),
    }
    parent = data["transit_gateway_id"] or data["vpn_gateway_id"]
    return _row("vpn_connection", it, "vpnConnectionId", parent, None, (), it.get("state"),
                data, keep)  # fmt: skip


def _eni(it: Item, keep: set[str]) -> Row:
    privs = []
    publics = []
    for p in _list(it.get("privateIpAddressesSet")):
        if not isinstance(p, dict) or not p.get("privateIpAddress"):
            continue
        privs.append({"ip": p["privateIpAddress"], "primary": _bool(p.get("primary"))})
        pub = _get(p, "association", "publicIp")
        if pub:
            publics.append(pub)
    if not privs and it.get("privateIpAddress"):
        privs.append({"ip": it["privateIpAddress"], "primary": True})
    pub0 = _get(it, "association", "publicIp")
    if pub0 and pub0 not in publics:
        publics.insert(0, pub0)
    v6 = [
        a.get("ipv6Address")
        for a in _list(it.get("ipv6AddressesSet"))
        if isinstance(a, dict) and a.get("ipv6Address")
    ]
    owner_kind, owner_id = eni_owner(it)
    data = {
        "subnet_id": it.get("subnetId"),
        "az": it.get("availabilityZone"),
        "private_ips": privs,
        "public_ips": publics,
        "ipv6": v6,
        "instance_id": _get(it, "attachment", "instanceId"),
        "description": clean_text(it.get("description")),
        "interface_type": it.get("interfaceType"),
        "requester_managed": _bool(it.get("requesterManaged")),
        "owner_kind": owner_kind,
        "owner_id": owner_id,
        "sg_ids": [
            g.get("groupId")
            for g in _list(it.get("groupSet"))
            if isinstance(g, dict) and g.get("groupId")
        ],
        "status": it.get("status"),
    }
    row = _row(
        "eni",
        it,
        "networkInterfaceId",
        it.get("subnetId"),
        it.get("vpcId"),
        (),
        it.get("status"),
        data,
        keep,
    )
    if row.name is None:
        # an ENI rarely has a Name tag: the description is the human label (Lambda, ELB, NAT ...)
        row = Row(
            row.type,
            row.resource_id,
            row.parent_id,
            row.vpc_id,
            data["description"],
            row.cidrs,
            row.state,
            row.data,
        )
    return row


def _instance(it: Item, keep: set[str]) -> Row:
    enis = [
        n.get("networkInterfaceId")
        for n in _list(it.get("networkInterfaceSet"))
        if isinstance(n, dict)
    ]
    privs: list[str] = []
    for n in _list(it.get("networkInterfaceSet")):
        for p in _list(n.get("privateIpAddressesSet")) if isinstance(n, dict) else []:
            if isinstance(p, dict) and p.get("privateIpAddress"):
                privs.append(p["privateIpAddress"])
    if not privs and it.get("privateIpAddress"):
        privs.append(it["privateIpAddress"])
    data = {
        "instance_type": it.get("instanceType"),
        "private_ips": privs,
        "eni_ids": [e for e in enis if e],
        "subnet_id": it.get("subnetId"),
    }
    return _row(
        "instance",
        it,
        "instanceId",
        it.get("subnetId"),
        it.get("vpcId"),
        (),
        _get(it, "instanceState", "name"),
        data,
        keep,
    )


def _security_group(it: Item, keep: set[str]) -> Row:
    data = {
        "group_name": clean_text(it.get("groupName")),
        "description": clean_text(it.get("groupDescription")),
        "owner": it.get("ownerId"),
        "rules": [],  # filled by `link` from DescribeSecurityGroupRules
    }
    row = _row(
        "security_group", it, "groupId", it.get("vpcId"), it.get("vpcId"), (), None, data, keep
    )
    if row.name is None:
        row = Row(
            row.type,
            row.resource_id,
            row.parent_id,
            row.vpc_id,
            data["group_name"],
            row.cidrs,
            row.state,
            row.data,
        )
    return row


def sg_rule(it: Item) -> dict[str, Any]:
    """One DescribeSecurityGroupRules item → the rule shape stored inside the group's projection."""
    return {
        "rule_id": it.get("securityGroupRuleId"),
        "group_id": it.get("groupId"),
        "direction": "egress" if _bool(it.get("isEgress")) else "ingress",
        "proto": it.get("ipProtocol"),
        "from_port": _int(it.get("fromPort")),
        "to_port": _int(it.get("toPort")),
        "cidr": it.get("cidrIpv4"),
        "ipv6_cidr": it.get("cidrIpv6"),
        "sg_ref": _get(it, "referencedGroupInfo", "groupId"),
        "prefix_list": it.get("prefixListId"),
        "description": clean_text(it.get("description")),
    }


def _nacl(it: Item, keep: set[str]) -> Row:
    entries = []
    for e in _list(it.get("entrySet")):
        if not isinstance(e, dict):
            continue
        entries.append(
            {
                "rule_no": _int(e.get("ruleNumber")),
                "egress": _bool(e.get("egress")),
                "proto": e.get("protocol"),
                "from_port": _int(_get(e, "portRange", "from")),
                "to_port": _int(_get(e, "portRange", "to")),
                "cidr": e.get("cidrBlock") or e.get("ipv6CidrBlock"),
                "action": e.get("ruleAction"),
            }
        )
    assoc = [
        a.get("subnetId")
        for a in _list(it.get("associationSet"))
        if isinstance(a, dict) and a.get("subnetId")
    ]
    return _row(
        "network_acl",
        it,
        "networkAclId",
        it.get("vpcId"),
        it.get("vpcId"),
        (),
        None,
        {"is_default": _bool(it.get("isDefault")), "entries": entries, "associations": assoc},
        keep,
    )


def _row(
    type_: str,
    it: Item,
    id_key: str,
    parent: Any,
    vpc: Any,
    cidrs: Iterable[str],
    state: Any,
    data: dict[str, Any],
    keep: set[str],
) -> Row:
    tags = tags_of(it)
    extra = {k: clean_text(v, 1024) for k, v in sorted(tags.items()) if k in keep and k != "Name"}
    if extra:
        data = {**data, "tags": extra}
    return Row(
        type=type_,
        resource_id=str(it.get(id_key) or ""),
        parent_id=str(parent) if parent else None,
        vpc_id=str(vpc) if vpc else None,
        name=clean_text(tags.get("Name")),
        cidrs=tuple(str(c) for c in cidrs if c),
        state=clean_text(state, 64),
        data=data,
    )


# ---- registry -------------------------------------------------------------------------------


@dataclass(frozen=True)
class TypeSpec:
    type: str
    action: str  # IAM action, e.g. "ec2:DescribeVpcs"
    item_path: tuple[str, ...]  # XML path from the response root to the item list
    project: Callable[[Item, set[str]], Row] | None  # None: auxiliary call merged by `link`
    page_size: int  # MaxResults at the API maximum for this call (None-able calls use 1000)
    paginated: bool = True  # False: the call takes no MaxResults / NextToken (sent bare, once)


TYPES: tuple[TypeSpec, ...] = (
    TypeSpec("vpc", "ec2:DescribeVpcs", ("vpcSet",), _vpc, 1000),
    TypeSpec("subnet", "ec2:DescribeSubnets", ("subnetSet",), _subnet, 1000),
    TypeSpec("route_table", "ec2:DescribeRouteTables", ("routeTableSet",), _route_table, 100),
    TypeSpec("igw", "ec2:DescribeInternetGateways", ("internetGatewaySet",), _igw, 1000),
    TypeSpec(
        "egress_only_igw",
        "ec2:DescribeEgressOnlyInternetGateways",
        ("egressOnlyInternetGatewaySet",),
        _eigw,
        255,
    ),
    TypeSpec("nat_gateway", "ec2:DescribeNatGateways", ("natGatewaySet",), _nat, 1000),
    TypeSpec(
        "peering", "ec2:DescribeVpcPeeringConnections", ("vpcPeeringConnectionSet",), _peering, 1000
    ),
    TypeSpec("tgw", "ec2:DescribeTransitGateways", ("transitGatewaySet",), _tgw, 1000),
    TypeSpec(
        "tgw_attachment",
        "ec2:DescribeTransitGatewayAttachments",
        ("transitGatewayAttachments",),
        _tgw_attachment,
        1000,
    ),
    # [1.11] not paginated by AWS (no MaxResults / NextToken): one call answers every connection
    TypeSpec(
        "vpn_connection",
        "ec2:DescribeVpnConnections",
        ("vpnConnectionSet",),
        _vpn,
        0,
        paginated=False,
    ),
    TypeSpec("eni", "ec2:DescribeNetworkInterfaces", ("networkInterfaceSet",), _eni, 1000),
    TypeSpec(
        "instance",
        "ec2:DescribeInstances",
        ("reservationSet", "*", "instancesSet"),
        _instance,
        1000,
    ),
    TypeSpec(
        "security_group",
        "ec2:DescribeSecurityGroups",
        ("securityGroupInfo",),
        _security_group,
        1000,
    ),
    TypeSpec("sg_rule", "ec2:DescribeSecurityGroupRules", ("securityGroupRuleSet",), None, 1000),
    TypeSpec("network_acl", "ec2:DescribeNetworkAcls", ("networkAclSet",), _nacl, 1000),
)
BY_TYPE = {t.type: t for t in TYPES}
RESOURCE_TYPES = tuple(t.type for t in TYPES if t.project is not None)

# Account-level calls outside the per-type registry (the policy test includes them).
EXTRA_ACTIONS = ("ec2:DescribeRegions", "sts:GetCallerIdentity")


def required_actions() -> list[str]:
    """Every AWS action the inventory calls, sorted: the expected IAM policy lists exactly these."""
    return sorted({t.action for t in TYPES} | set(EXTRA_ACTIONS))


def project(type_: str, item: Item, tag_keys: Iterable[str] = ()) -> Row:
    spec = BY_TYPE[type_]
    if spec.project is None:
        raise ValueError(f"{type_} is merged by link(), not projected")
    return spec.project(item, set(tag_keys))


def link(rows: list[Row], sg_rules: Iterable[Item] = ()) -> list[Row]:
    """Cross-type facts, pure: subnet → route table (explicit association, else the VPC's main
    table) and NACL; security-group rules into their group. Returns new rows; input untouched."""
    rt_by_subnet: dict[str, str] = {}
    main_rt: dict[str, str] = {}
    nacl_by_subnet: dict[str, str] = {}
    rules: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        if r.type == "route_table":
            for a in r.data.get("associations", []):
                if a.get("subnet_id"):
                    rt_by_subnet[a["subnet_id"]] = r.resource_id
            if r.data.get("main") and r.vpc_id:
                main_rt[r.vpc_id] = r.resource_id
        elif r.type == "network_acl":
            for s in r.data.get("associations", []):
                nacl_by_subnet[s] = r.resource_id
    for it in sg_rules:
        rule = sg_rule(it)
        if rule["group_id"]:
            rules.setdefault(rule["group_id"], []).append(rule)
    out = []
    for r in rows:
        if r.type == "subnet":
            data = {
                **r.data,
                "route_table_id": rt_by_subnet.get(r.resource_id) or main_rt.get(r.vpc_id or ""),
                "nacl_id": nacl_by_subnet.get(r.resource_id),
            }
            r = Row(r.type, r.resource_id, r.parent_id, r.vpc_id, r.name, r.cidrs, r.state, data)
        elif r.type == "security_group" and r.resource_id in rules:
            got = sorted(rules[r.resource_id], key=lambda x: (x["direction"], str(x["rule_id"])))
            r = Row(
                r.type,
                r.resource_id,
                r.parent_id,
                r.vpc_id,
                r.name,
                r.cidrs,
                r.state,
                {**r.data, "rules": got},
            )
        out.append(r)
    return out


def bound_data(data: dict[str, Any], max_bytes: int) -> dict[str, Any]:
    """Keep the jsonb projection ≤ max_bytes (a setting): the longest list is halved until it fits,
    and `"truncated": true` is set. max_bytes ≤ 0 means no bound."""
    if max_bytes <= 0 or len(json.dumps(data, separators=(",", ":"))) <= max_bytes:
        return data
    out = {k: (list(v) if isinstance(v, list) else v) for k, v in data.items()}
    out["truncated"] = True
    while len(json.dumps(out, separators=(",", ":"))) > max_bytes:
        lists = [(len(v), k) for k, v in out.items() if isinstance(v, list) and v]
        if not lists:
            break
        _, key = max(lists)
        out[key] = out[key][: len(out[key]) // 2]
    return out


# ---- diff -----------------------------------------------------------------------------------

# list fields compared element-wise, keyed by the element's own identity
LIST_KEYS: dict[tuple[str, str], Callable[[dict[str, Any]], Any]] = {
    ("security_group", "rules"): lambda e: e.get("rule_id"),
    ("route_table", "routes"): lambda e: e.get("dest"),
    ("network_acl", "entries"): lambda e: (bool(e.get("egress")), e.get("rule_no")),
    ("vpn_connection", "tunnels"): lambda e: e.get("outside_ip"),
}


def _key_str(k: Any) -> str:
    if isinstance(k, tuple):
        return ":".join("egress" if x is True else "ingress" if x is False else str(x) for x in k)
    return str(k)


def diff(type_: str, old: Row | None, new: Row | None) -> tuple[str, dict[str, Any]] | None:
    """(kind, change) for one resource between two refreshes, or None when nothing changed.

    kind ∈ created / updated / deleted. change = {"field": [old, new]}; list fields named in
    LIST_KEYS become {"added": [...], "removed": [...]} (an edited element is in both)."""
    if old is None and new is None:
        return None
    if old is None:
        return "created", {}
    if new is None:
        return "deleted", {}
    change: dict[str, Any] = {}
    for f in ("name", "state", "parent_id", "vpc_id"):
        if getattr(old, f) != getattr(new, f):
            change[f] = [getattr(old, f), getattr(new, f)]
    if old.cidrs != new.cidrs:
        change["cidrs"] = [list(old.cidrs), list(new.cidrs)]
    for k in sorted(set(old.data) | set(new.data)):
        a, b = old.data.get(k), new.data.get(k)
        if a == b:
            continue
        keyf = LIST_KEYS.get((type_, k))
        if keyf and isinstance(a, list) and isinstance(b, list):
            ka = {_key_str(keyf(e)): e for e in a}
            kb = {_key_str(keyf(e)): e for e in b}
            added = [kb[x] for x in sorted(kb) if x not in ka or ka[x] != kb[x]]
            removed = [ka[x] for x in sorted(ka) if x not in kb or ka[x] != kb[x]]
            change[k] = {"added": added, "removed": removed}
        else:
            change[k] = [a, b]
    return ("updated", change) if change else None
