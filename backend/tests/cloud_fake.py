"""[1.10 M6] An in-process fake of the AWS calls the inventory makes (EC2 query protocol and
STS GetCallerIdentity), served through `netmon.aws.transport.set_transport_factory` as an
`httpx.MockTransport`: the client's read-only and operation hooks still run.

`World` holds, per region, the items of each registry call (dicts in the shapes of the EC2 XML;
a list value is rendered as `<item>` children). `modes` per action: `denied` (403
UnauthorizedOperation with a message that must never be stored), `throttle`, `broken` (not XML),
`pages` (answer in pages of that size). A call the registry marks not paginated
(DescribeVpnConnections) answers every item at once and refuses MaxResults / NextToken with
`UnknownParameter`, as AWS does."""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs

import httpx

from netmon.cloud import project

NS = 'xmlns="http://ec2.amazonaws.com/doc/2016-11-15/"'
SECRET_MESSAGE = "Encoded authorization failure message: SECRETPOLICYDOC"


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


# [1.11] what DescribeVpnConnections also answers and the product must never keep: the tunnels'
# pre-shared keys (in the options and in the customer gateway configuration document)
VPN_SECRET = "PSK-NEVER-STORED-0123456789"


def vpn_item(
    vpn_id: str,
    name: str | None,
    tunnels: list[tuple[str, str]],
    *,
    state: str = "available",
    tgw: str | None = None,
) -> dict[str, Any]:
    """One DescribeVpnConnections item in the EC2 XML's shape: `tunnels` = (outside ip, status);
    attached to a virtual private gateway, or to the transit gateway `tgw`."""
    conf = (
        "<vpn_connection><ipsec_tunnel><ike><pre_shared_key>"
        f"{VPN_SECRET}</pre_shared_key></ike></ipsec_tunnel></vpn_connection>"
    )
    return {
        "vpnConnectionId": vpn_id,
        "state": state,
        "customerGatewayConfiguration": conf,
        "type": "ipsec.1",
        "customerGatewayId": "cgw-1",
        "vpnGatewayId": None if tgw else "vgw-1",
        "transitGatewayId": tgw,
        "category": "VPN",
        "tagSet": tags(Name=name) if name else None,
        "options": {
            "staticRoutesOnly": False,
            "outsideIpAddressType": "PublicIpv4",
            "tunnelOptionSet": [
                {"outsideIpAddress": ip, "tunnelInsideCidr": "169.254.10.0/30",
                 "preSharedKey": VPN_SECRET}
                for ip, _ in tunnels
            ],
        },
        "routes": [],
        "vgwTelemetry": [
            {"outsideIpAddress": ip, "status": st, "lastStatusChange": "2026-12-30T10:00:00Z",
             "statusMessage": "2 BGP ROUTES", "acceptedRouteCount": 2}
            for ip, st in tunnels
        ],
    }  # fmt: skip


def base_world() -> dict[str, list[dict[str, Any]]]:
    """One VPC with two subnets, a main and an explicit route table, an IGW, a NACL, an instance
    with its ENI (private + secondary + public IP), a security group with one rule."""
    return {
        "vpc": [{"vpcId": "vpc-1", "state": "available", "cidrBlock": "10.0.0.0/16",
                 "cidrBlockAssociationSet": [{"cidrBlock": "10.0.0.0/16",
                                              "cidrBlockState": {"state": "associated"}}],
                 "isDefault": False, "tagSet": tags(Name="prod")}],
        "subnet": [
            {"subnetId": "subnet-1", "vpcId": "vpc-1", "cidrBlock": "10.0.1.0/24",
             "availabilityZone": "eu-west-1a", "state": "available",
             "tagSet": tags(Name="web-a")},
            {"subnetId": "subnet-2", "vpcId": "vpc-1", "cidrBlock": "10.0.2.0/24",
             "availabilityZone": "eu-west-1b", "state": "available",
             "tagSet": tags(Name="web-b")},
        ],
        "route_table": [
            {"routeTableId": "rtb-main", "vpcId": "vpc-1",
             "associationSet": [{"routeTableAssociationId": "rtbassoc-m", "main": True}],
             "routeSet": [{"destinationCidrBlock": "10.0.0.0/16", "gatewayId": "local",
                           "state": "active"}]},
            {"routeTableId": "rtb-pub", "vpcId": "vpc-1",
             "associationSet": [{"routeTableAssociationId": "rtbassoc-1", "main": False,
                                 "subnetId": "subnet-1"}],
             "routeSet": [{"destinationCidrBlock": "0.0.0.0/0", "gatewayId": "igw-1",
                           "state": "active"}]},
        ],
        "igw": [{"internetGatewayId": "igw-1",
                 "attachmentSet": [{"vpcId": "vpc-1", "state": "available"}]}],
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
                     {"privateIpAddress": "10.0.1.10", "primary": True,
                      "association": {"publicIp": "3.3.3.3"}},
                     {"privateIpAddress": "10.0.1.11", "primary": False}],
                 "attachment": {"instanceId": "i-1"},
                 "groupSet": [{"groupId": "sg-1", "groupName": "web"}]}],
        "instance": [{"instanceId": "i-1", "instanceType": "t3.small",
                      "instanceState": {"name": "running"}, "subnetId": "subnet-1",
                      "vpcId": "vpc-1", "privateIpAddress": "10.0.1.10",
                      "tagSet": tags(Name="web-1"),
                      "networkInterfaceSet": [{"networkInterfaceId": "eni-1"}]}],
        "security_group": [{"groupId": "sg-1", "groupName": "web", "vpcId": "vpc-1",
                            "groupDescription": "web servers"}],
        "sg_rule": [{"securityGroupRuleId": "sgr-1", "groupId": "sg-1", "isEgress": False,
                     "ipProtocol": "tcp", "fromPort": 443, "toPort": 443,
                     "cidrIpv4": "0.0.0.0/0"}],
        "network_acl": [{"networkAclId": "acl-1", "vpcId": "vpc-1", "isDefault": True,
                         "associationSet": [{"subnetId": "subnet-1"}, {"subnetId": "subnet-2"}],
                         "entrySet": [{"ruleNumber": 100, "protocol": "-1", "ruleAction": "allow",
                                       "egress": False, "cidrBlock": "0.0.0.0/0"}]}],
    }  # fmt: skip


@dataclass
class Fake:
    account: str
    regions: dict[str, dict[str, list[dict[str, Any]]]] = field(default_factory=dict)
    enabled_regions: list[str] = field(default_factory=lambda: ["eu-west-1"])
    modes: dict[str, str] = field(default_factory=dict)  # action -> mode
    page_size: int = 0  # 0 = one page
    calls: list[tuple[str, str, str]] = field(default_factory=list)  # (service, region, action)
    identity: str | None = None  # None = `account`

    def world(self, region: str) -> dict[str, list[dict[str, Any]]]:
        return self.regions.setdefault(region, base_world())

    def transport(self, _cfg: Any = None) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def handle(self, request: httpx.Request) -> httpx.Response:
        auth = request.headers.get("authorization", "")
        scope = auth.split("Credential=", 1)[1].split(",", 1)[0].split("/") if auth else []
        service = scope[3] if len(scope) == 5 else "?"
        region = scope[2] if len(scope) == 5 else "?"
        form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        action = form.get("Action", "")
        self.calls.append((service, region, action))
        if not auth.startswith("AWS4-HMAC-SHA256 "):
            return self._err(401, "AuthFailure")
        if service == "sts" and action == "GetCallerIdentity":
            acct = self.identity or self.account
            return httpx.Response(200, text=(
                "<GetCallerIdentityResponse><GetCallerIdentityResult>"
                f"<Arn>arn:aws:iam::{acct}:user/netmon</Arn><UserId>AIDA</UserId>"
                f"<Account>{acct}</Account></GetCallerIdentityResult>"
                "</GetCallerIdentityResponse>"))  # fmt: skip
        if service != "ec2":
            return self._err(400, "InvalidAction")
        mode = self.modes.get(action)
        if mode == "denied":
            return self._err(403, "UnauthorizedOperation", SECRET_MESSAGE)
        if mode == "broken":
            return httpx.Response(200, text="not xml <")
        if action == "DescribeRegions":
            items = "".join(f"<item><regionName>{r}</regionName></item>"
                            for r in self.enabled_regions)  # fmt: skip
            return httpx.Response(200, text=(
                f"<DescribeRegionsResponse {NS}><regionInfo>{items}</regionInfo>"
                "</DescribeRegionsResponse>"))  # fmt: skip
        spec = next((t for t in project.TYPES if t.action == f"ec2:{action}"), None)
        if spec is None:
            return self._err(400, "InvalidAction")
        items = copy.deepcopy(self.world(region).get(spec.type, []))
        if not spec.paginated:
            # as AWS: a call without pagination refuses MaxResults / NextToken, answers all
            if "MaxResults" in form or "NextToken" in form:
                return self._err(400, "UnknownParameter")
            body = to_xml(items)
            path = spec.item_path[0]
            return httpx.Response(200, text=(
                f"<{action}Response {NS}><requestId>r</requestId><{path}>{body}</{path}>"
                f"</{action}Response>"))  # fmt: skip
        start = int(form.get("NextToken") or 0)
        size = self.page_size or max(len(items), 1)
        page = items[start : start + size]
        nxt = start + size if start + size < len(items) else None
        if spec.type == "instance":
            body = to_xml([{"reservationId": "r-1", "instancesSet": page}])
        else:
            body = to_xml(page)
        path = spec.item_path[0]
        token = f"<nextToken>{nxt}</nextToken>" if nxt is not None else ""
        return httpx.Response(200, text=(
            f"<{action}Response {NS}><requestId>r</requestId><{path}>{body}</{path}>{token}"
            f"</{action}Response>"))  # fmt: skip

    @staticmethod
    def _err(status: int, code: str, message: str = "no") -> httpx.Response:
        return httpx.Response(status, text=(
            f"<Response><Errors><Error><Code>{code}</Code><Message>{message}</Message></Error>"
            "</Errors><RequestID>x</RequestID></Response>"))  # fmt: skip
