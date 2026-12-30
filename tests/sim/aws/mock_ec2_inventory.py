"""[1.10] EC2 Describe* stub of the AWS inventory (feature `aws_inventory`; docs/dev/aws-inventory-1.10.md)
for the E2E spec tests/e2e/specs/i60-aws-inventory.spec.ts. A port of the backend tests' in-process fake
(backend/tests/cloud_fake.py: same world, same XML shapes) onto the shared mock app.

Wiring: `mock_ec2_flowlogs.make_handler` (the shared `POST /` EC2 route) hands every action of `ACTIONS`
(DescribeRegions + the 15 registry calls of netmon.cloud.project.TYPES) to `handle` after verifying SigV4
(service `ec2`) exactly as it does for DescribeFlowLogs, and records it as op `ec2_inventory` with `action`,
`region` (the signature's scope) and `sig`. Any other EC2 action stays `ec2_forbidden`.

Model (`state.ec2inv`, `default_config()`):

    {"regions": {region: {type: [items in the EC2 XML's shape]}},   # unknown region: empty lists
     "enabled_regions": [...],                                       # DescribeRegions
     "modes": {action: "denied" | "throttle" | "broken"},            # 403 UnauthorizedOperation /
                                                                     # 503 RequestLimitExceeded / 200 not XML
     "page_size": 0,                                                 # 0 = one page; else NextToken paging
                                                                     # (not DescribeVpnConnections: never paged)
     "account": "111122223333"}            # the account the mock STS reports for the static access key

HTTP control (tests that run the mock as a process): `$BEDROCK_URL/_inventory`, registered next to
`/_flowlogs` in mock_bedrock.py.

`GET /_inventory[?since=<seq>]` → `{"config": <the model>, "requests": [the recorded ec2_inventory entries
(seq, action, region, sig, status)]}`.

`POST /_inventory` — a JSON body, applied in this order (every part optional), answered as GET:

    {"reset": true,                          # back to default_config()
     "world": {region: {type: [items]}},     # replaces that region's world (missing types: empty)
     "patch": {region: {type: [items]}},     # replaces those types' lists only
     "enabled_regions": [...],
     "modes": {action: mode | null},         # merged; null clears that action's mode
     "page_size": n}
"""

from __future__ import annotations

import copy
import json
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse, Response

NS = 'xmlns="http://ec2.amazonaws.com/doc/2016-11-15/"'
# Never stored by the product (only the error code is): an UnauthorizedOperation message can carry an
# encoded policy document.
DENIED_MESSAGE = "You are not authorized to perform this operation. Encoded authorization failure message: QA-MOCK"

# (type, action, item path) — netmon.cloud.project.TYPES (kept equal by hand: the sim does not import the backend)
TYPES: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("vpc", "DescribeVpcs", ("vpcSet",)),
    ("subnet", "DescribeSubnets", ("subnetSet",)),
    ("route_table", "DescribeRouteTables", ("routeTableSet",)),
    ("igw", "DescribeInternetGateways", ("internetGatewaySet",)),
    ("egress_only_igw", "DescribeEgressOnlyInternetGateways", ("egressOnlyInternetGatewaySet",)),
    ("nat_gateway", "DescribeNatGateways", ("natGatewaySet",)),
    ("peering", "DescribeVpcPeeringConnections", ("vpcPeeringConnectionSet",)),
    ("tgw", "DescribeTransitGateways", ("transitGatewaySet",)),
    ("tgw_attachment", "DescribeTransitGatewayAttachments", ("transitGatewayAttachments",)),
    ("vpn_connection", "DescribeVpnConnections", ("vpnConnectionSet",)),  # [1.11]
    ("eni", "DescribeNetworkInterfaces", ("networkInterfaceSet",)),
    ("instance", "DescribeInstances", ("reservationSet", "*", "instancesSet")),
    ("security_group", "DescribeSecurityGroups", ("securityGroupInfo",)),
    ("sg_rule", "DescribeSecurityGroupRules", ("securityGroupRuleSet",)),
    ("network_acl", "DescribeNetworkAcls", ("networkAclSet",)),
)
BY_ACTION = {a: (t, p) for t, a, p in TYPES}
# [1.11] calls AWS does not paginate: they answer every item at once and refuse MaxResults / NextToken
NOT_PAGINATED = frozenset({"DescribeVpnConnections"})
ACTIONS = frozenset({"DescribeRegions", *BY_ACTION})


def _x(v: Any) -> str:
    return str(v).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def to_xml(obj: Any) -> str:
    if isinstance(obj, dict):
        return "".join(f"<{k}>{to_xml(v)}</{k}>" for k, v in obj.items() if v is not None)
    if isinstance(obj, list):
        return "".join(f"<item>{to_xml(v)}</item>" for v in obj)
    if isinstance(obj, bool):
        return "true" if obj else "false"
    return _x(obj)


def tags(**kv: str) -> list[dict[str, str]]:
    return [{"key": k, "value": v} for k, v in kv.items()]


def base_world() -> dict[str, list[dict[str, Any]]]:
    """cloud_fake.base_world(): one VPC with two subnets, a main and an explicit route table, an IGW, a
    NACL, an instance with its ENI (private + secondary + public IP), a security group with one rule."""
    return {
        "vpc": [{"vpcId": "vpc-1", "state": "available", "cidrBlock": "10.0.0.0/16",
                 "cidrBlockAssociationSet": [{"cidrBlock": "10.0.0.0/16",
                                              "cidrBlockState": {"state": "associated"}}],
                 "isDefault": False, "tagSet": tags(Name="prod")}],
        "subnet": [
            {"subnetId": "subnet-1", "vpcId": "vpc-1", "cidrBlock": "10.0.1.0/24",
             "availabilityZone": "eu-west-1a", "state": "available", "tagSet": tags(Name="web-a")},
            {"subnetId": "subnet-2", "vpcId": "vpc-1", "cidrBlock": "10.0.2.0/24",
             "availabilityZone": "eu-west-1b", "state": "available", "tagSet": tags(Name="web-b")},
        ],
        "route_table": [
            {"routeTableId": "rtb-main", "vpcId": "vpc-1",
             "associationSet": [{"routeTableAssociationId": "rtbassoc-m", "main": True}],
             "routeSet": [{"destinationCidrBlock": "10.0.0.0/16", "gatewayId": "local", "state": "active"}]},
            {"routeTableId": "rtb-pub", "vpcId": "vpc-1",
             "associationSet": [{"routeTableAssociationId": "rtbassoc-1", "main": False,
                                 "subnetId": "subnet-1"}],
             "routeSet": [{"destinationCidrBlock": "0.0.0.0/0", "gatewayId": "igw-1", "state": "active"}]},
        ],
        "igw": [{"internetGatewayId": "igw-1", "attachmentSet": [{"vpcId": "vpc-1", "state": "available"}]}],
        "egress_only_igw": [],
        "nat_gateway": [],
        "peering": [],
        "tgw": [],
        "tgw_attachment": [],
        "vpn_connection": [],
        "eni": [{"networkInterfaceId": "eni-1", "subnetId": "subnet-1", "vpcId": "vpc-1",
                 "availabilityZone": "eu-west-1a", "description": "web-1 primary",
                 "interfaceType": "interface", "requesterManaged": False, "status": "in-use",
                 "privateIpAddress": "10.0.1.10",
                 "privateIpAddressesSet": [
                     {"privateIpAddress": "10.0.1.10", "primary": True, "association": {"publicIp": "3.3.3.3"}},
                     {"privateIpAddress": "10.0.1.11", "primary": False}],
                 "attachment": {"instanceId": "i-1"},
                 "groupSet": [{"groupId": "sg-1", "groupName": "web"}]}],
        "instance": [{"instanceId": "i-1", "instanceType": "t3.small", "instanceState": {"name": "running"},
                      "subnetId": "subnet-1", "vpcId": "vpc-1", "privateIpAddress": "10.0.1.10",
                      "tagSet": tags(Name="web-1"), "networkInterfaceSet": [{"networkInterfaceId": "eni-1"}]}],
        "security_group": [{"groupId": "sg-1", "groupName": "web", "vpcId": "vpc-1",
                            "groupDescription": "web servers"}],
        "sg_rule": [{"securityGroupRuleId": "sgr-1", "groupId": "sg-1", "isEgress": False, "ipProtocol": "tcp",
                     "fromPort": 443, "toPort": 443, "cidrIpv4": "0.0.0.0/0"}],
        "network_acl": [{"networkAclId": "acl-1", "vpcId": "vpc-1", "isDefault": True,
                         "associationSet": [{"subnetId": "subnet-1"}, {"subnetId": "subnet-2"}],
                         "entrySet": [{"ruleNumber": 100, "protocol": "-1", "ruleAction": "allow",
                                       "egress": False, "cidrBlock": "0.0.0.0/0"}]}],
    }  # fmt: skip


def default_config() -> dict[str, Any]:
    return {
        "regions": {"eu-west-1": base_world()},
        "enabled_regions": ["eu-west-1"],
        "modes": {},
        "page_size": 0,
        # tests/sim/aws/mock_sts.py: the static access key's identity (arn:aws:iam::111122223333:user/netmon-static)
        "account": "111122223333",
    }


def _err(status: int, code: str, message: str = "no") -> tuple[int, str]:
    return status, (
        f"<Response><Errors><Error><Code>{code}</Code><Message>{_x(message)}</Message></Error>"
        "</Errors><RequestID>x</RequestID></Response>"
    )


def handle(cfg: dict[str, Any], form: dict[str, str], region: str | None) -> tuple[int, str]:
    """One inventory action → (HTTP status, body)."""
    action = form.get("Action", "")
    mode = (cfg.get("modes") or {}).get(action)
    if mode == "denied":
        return _err(403, "UnauthorizedOperation", DENIED_MESSAGE)
    if mode == "throttle":
        return _err(503, "RequestLimitExceeded", "Request limit exceeded.")
    if mode == "broken":
        return 200, "not xml <"
    if action == "DescribeRegions":
        items = "".join(f"<item><regionName>{_x(r)}</regionName>"
                        f"<regionEndpoint>ec2.{_x(r)}.amazonaws.com</regionEndpoint></item>"
                        for r in cfg.get("enabled_regions") or [])  # fmt: skip
        return 200, (
            f"<DescribeRegionsResponse {NS}><requestId>r</requestId><regionInfo>{items}</regionInfo>"
            "</DescribeRegionsResponse>"
        )
    if action not in BY_ACTION:
        return _err(400, "InvalidAction", "not an inventory action")
    rtype, path = BY_ACTION[action]
    items = copy.deepcopy(((cfg.get("regions") or {}).get(region or "") or {}).get(rtype) or [])
    if action in NOT_PAGINATED:
        if "MaxResults" in form or "NextToken" in form:
            return _err(400, "UnknownParameter", "The parameter MaxResults is not recognized")
        return 200, (
            f"<{action}Response {NS}><requestId>r</requestId><{path[0]}>{to_xml(items)}</{path[0]}>"
            f"</{action}Response>"
        )
    start = int(form.get("NextToken") or 0)
    size = int(cfg.get("page_size") or 0) or max(len(items), 1)
    page = items[start : start + size]
    nxt = start + size if start + size < len(items) else None
    body = (
        to_xml([{"reservationId": "r-1", "instancesSet": page}])
        if rtype == "instance"
        else to_xml(page)
    )
    token = f"<nextToken>{nxt}</nextToken>" if nxt is not None else ""
    return 200, (
        f"<{action}Response {NS}><requestId>r</requestId><{path[0]}>{body}</{path[0]}>{token}"
        f"</{action}Response>"
    )


# ------------------------------------------------------------------------------------------------ HTTP control
def summary(state: Any, since: int = 0) -> dict[str, Any]:
    with state.lock:
        reqs = [{k: e.get(k) for k in ("seq", "action", "region", "sig", "status")}
                for e in state.log if e.get("op") == "ec2_inventory" and e["seq"] > since]  # fmt: skip
        return {"config": copy.deepcopy(state.ec2inv), "requests": reqs}


def apply(state: Any, b: dict[str, Any]) -> None:
    with state.lock:
        cfg = state.ec2inv
        if b.get("reset"):
            cfg = state.ec2inv = default_config()
        for region, world in (b.get("world") or {}).items():
            cfg["regions"][region] = {t: list(world.get(t) or []) for t, _, _ in TYPES}
        for region, part in (b.get("patch") or {}).items():
            w = cfg["regions"].setdefault(region, {t: [] for t, _, _ in TYPES})
            for t, items in part.items():
                if t not in w:
                    raise KeyError(f"unknown type {t}")
                w[t] = list(items or [])
        if "enabled_regions" in b:
            cfg["enabled_regions"] = list(b["enabled_regions"])
        for action, mode in (b.get("modes") or {}).items():
            if mode is None:
                cfg["modes"].pop(action, None)
            elif mode not in ("denied", "throttle", "broken"):
                raise ValueError(f"unknown mode {mode}")
            else:
                cfg["modes"][action] = mode
        if "page_size" in b:
            cfg["page_size"] = int(b["page_size"])


def make_control(state: Any) -> Any:
    async def control(request: Request) -> Response:
        if request.method == "POST":
            raw = await request.body()
            try:
                apply(state, json.loads(raw) if raw else {})
            except (KeyError, TypeError, ValueError, AttributeError) as e:
                return JSONResponse({"error": f"{type(e).__name__}: {e}"}, status_code=400)
        return JSONResponse(summary(state, int(request.query_params.get("since") or 0)))

    return control
