"""[1.10] Pure projections, ENI owner, link and diff of the AWS inventory (netmon.cloud.project)."""

from __future__ import annotations

import json

import pytest

from netmon.cloud import project as P


def _tags(**kv):
    return [{"key": k, "value": v} for k, v in kv.items()]


VPC = {
    "vpcId": "vpc-1",
    "state": "available",
    "cidrBlock": "10.0.0.0/16",
    "cidrBlockAssociationSet": [
        {"cidrBlock": "10.0.0.0/16", "cidrBlockState": {"state": "associated"}},
        {"cidrBlock": "10.1.0.0/16", "cidrBlockState": {"state": "disassociated"}},
    ],
    "ipv6CidrBlockAssociationSet": [{"ipv6CidrBlock": "2600:1f18::/56"}],
    "isDefault": "false",
    "ownerId": "111122223333",
    "tagSet": _tags(Name="prod\x07 vpc", team="net", secret_ish="x"),
}


def test_vpc_projection_drops_unlisted_tags_and_control_chars():
    r = P.project("vpc", VPC, tag_keys=["team"])
    assert r.resource_id == "vpc-1" and r.vpc_id == "vpc-1" and r.parent_id is None
    assert r.name == "prod vpc"
    assert r.cidrs == ("10.0.0.0/16", "2600:1f18::/56")
    assert r.data == {"is_default": False, "owner": "111122223333", "tags": {"team": "net"}}
    assert "secret_ish" not in json.dumps(r.data)


def test_vpc_no_tag_keys_stores_no_tags():
    assert "tags" not in P.project("vpc", VPC).data


@pytest.mark.parametrize(
    ("eni", "expected"),
    [
        ({"attachment": {"instanceId": "i-1"}, "description": "primary"}, ("ec2_instance", "i-1")),
        (
            {
                "interfaceType": "lambda",
                "description": "AWS Lambda VPC ENI-my-func-1-0f1e2d3c-aaaa-bbbb-cccc-0123456789ab",
            },
            ("lambda", "my-func-1"),
        ),
        (
            {"description": "ELB app/web-alb/50dc6c495c0c9188", "requesterManaged": "true"},
            ("elb", "web-alb"),
        ),
        (
            {"interfaceType": "network_load_balancer", "description": "ELB net/nlb1/0a1b"},
            ("elb", "nlb1"),
        ),
        ({"description": "ELB classic-lb"}, ("elb", "classic-lb")),
        (
            {"interfaceType": "nat_gateway", "description": "Interface for NAT Gateway nat-0abc"},
            ("nat_gateway", "nat-0abc"),
        ),
        (
            {"interfaceType": "vpc_endpoint", "description": "VPC Endpoint Interface vpce-0123"},
            ("vpc_endpoint", "vpce-0123"),
        ),
        (
            {
                "interfaceType": "transit_gateway",
                "description": "Network Interface for Transit Gateway Attachment tgw-attach-0f00",
            },
            ("tgw", "tgw-attach-0f00"),
        ),
        ({"description": "EFS mount target for fs-0a1 (fsmt-0b2)"}, ("efs", "fs-0a1")),
        ({"description": "RDSNetworkInterface", "requesterManaged": "true"}, ("rds", None)),
        (
            {"description": "something", "requesterManaged": "true"},
            ("other_requester_managed", None),
        ),
        ({"description": ""}, ("unknown", None)),
    ],
)
def test_eni_owner(eni, expected):
    assert P.eni_owner(eni) == expected


ENI = {
    "networkInterfaceId": "eni-1",
    "subnetId": "subnet-1",
    "vpcId": "vpc-1",
    "availabilityZone": "eu-west-1a",
    "description": "ELB app/web-alb/50dc6c495c0c9188",
    "interfaceType": "interface",
    "requesterManaged": "true",
    "status": "in-use",
    "privateIpAddress": "10.0.1.10",
    "privateIpAddressesSet": [
        {
            "privateIpAddress": "10.0.1.10",
            "primary": "true",
            "association": {"publicIp": "3.3.3.3"},
        },
        {"privateIpAddress": "10.0.1.11", "primary": "false"},
    ],
    "groupSet": [{"groupId": "sg-1", "groupName": "web"}],
}


def test_eni_projection_and_description_as_name():
    r = P.project("eni", ENI)
    assert (r.parent_id, r.vpc_id, r.state) == ("subnet-1", "vpc-1", "in-use")
    assert r.name == "ELB app/web-alb/50dc6c495c0c9188"
    assert r.data["private_ips"] == [
        {"ip": "10.0.1.10", "primary": True},
        {"ip": "10.0.1.11", "primary": False},
    ]
    assert r.data["public_ips"] == ["3.3.3.3"]
    assert (r.data["owner_kind"], r.data["owner_id"]) == ("elb", "web-alb")
    assert r.data["sg_ids"] == ["sg-1"]


def test_route_table_targets_and_link_main_and_explicit():
    main_rt = {
        "routeTableId": "rtb-main",
        "vpcId": "vpc-1",
        "routeSet": [
            {"destinationCidrBlock": "10.0.0.0/16", "gatewayId": "local", "state": "active"},
            {"destinationCidrBlock": "0.0.0.0/0", "gatewayId": "igw-1", "state": "active"},
        ],
        "associationSet": [{"main": "true"}],
    }
    priv_rt = {
        "routeTableId": "rtb-priv",
        "vpcId": "vpc-1",
        "routeSet": [
            {"destinationCidrBlock": "0.0.0.0/0", "natGatewayId": "nat-1", "state": "active"},
            {
                "destinationCidrBlock": "172.16.0.0/12",
                "transitGatewayId": "tgw-1",
                "state": "blackhole",
            },
            {
                "destinationPrefixListId": "pl-1",
                "vpcPeeringConnectionId": "pcx-1",
                "state": "active",
            },
        ],
        "associationSet": [{"main": "false", "subnetId": "subnet-2"}],
    }
    s1 = {
        "subnetId": "subnet-1",
        "vpcId": "vpc-1",
        "cidrBlock": "10.0.1.0/24",
        "availabilityZone": "a",
        "state": "available",
    }
    s2 = {**s1, "subnetId": "subnet-2", "cidrBlock": "10.0.2.0/24"}
    nacl = {
        "networkAclId": "acl-1",
        "vpcId": "vpc-1",
        "isDefault": "true",
        "entrySet": [
            {
                "ruleNumber": "100",
                "protocol": "-1",
                "ruleAction": "allow",
                "egress": "false",
                "cidrBlock": "0.0.0.0/0",
            }
        ],
        "associationSet": [{"subnetId": "subnet-1"}, {"subnetId": "subnet-2"}],
    }
    rows = [
        P.project("route_table", main_rt),
        P.project("route_table", priv_rt),
        P.project("subnet", s1),
        P.project("subnet", s2),
        P.project("network_acl", nacl),
    ]
    routes = rows[1].data["routes"]
    assert [(r["target_type"], r["target_id"], r["dest"]) for r in routes] == [
        ("nat_gateway", "nat-1", "0.0.0.0/0"),
        ("tgw", "tgw-1", "172.16.0.0/12"),
        ("peering", "pcx-1", "pl-1"),
    ]
    assert rows[0].data["routes"][0]["target_type"] == "local"
    assert rows[0].data["routes"][1]["target_type"] == "igw"
    linked = {r.resource_id: r for r in P.link(rows)}
    assert linked["subnet-1"].data["route_table_id"] == "rtb-main"
    assert linked["subnet-2"].data["route_table_id"] == "rtb-priv"
    assert linked["subnet-1"].data["nacl_id"] == "acl-1"
    assert rows[2].data["route_table_id"] is None  # input untouched


def test_security_group_rules_merged_and_sorted():
    sg = P.project(
        "security_group",
        {"groupId": "sg-1", "groupName": "web", "groupDescription": "d", "vpcId": "vpc-1"},
    )
    assert sg.name == "web"
    rules = [
        {
            "securityGroupRuleId": "sgr-2",
            "groupId": "sg-1",
            "isEgress": "true",
            "ipProtocol": "-1",
            "fromPort": "-1",
            "toPort": "-1",
            "cidrIpv4": "0.0.0.0/0",
        },
        {
            "securityGroupRuleId": "sgr-1",
            "groupId": "sg-1",
            "isEgress": "false",
            "ipProtocol": "tcp",
            "fromPort": "443",
            "toPort": "443",
            "referencedGroupInfo": {"groupId": "sg-9"},
        },
    ]
    out = P.link([sg], rules)[0]
    assert [
        (r["rule_id"], r["direction"], r["from_port"], r["sg_ref"]) for r in out.data["rules"]
    ] == [("sgr-2", "egress", -1, None), ("sgr-1", "ingress", 443, "sg-9")]


def test_tgw_attachment_peering_nat_igw_instance():
    att = P.project(
        "tgw_attachment",
        {
            "transitGatewayAttachmentId": "tgw-attach-1",
            "transitGatewayId": "tgw-1",
            "resourceType": "vpc",
            "resourceId": "vpc-1",
            "resourceOwnerId": "1",
            "state": "available",
            "association": {"transitGatewayRouteTableId": "tgw-rtb-1", "state": "associated"},
        },
    )
    assert (att.parent_id, att.vpc_id, att.state, att.data["route_table_id"]) == (
        "tgw-1",
        "vpc-1",
        "available",
        "tgw-rtb-1",
    )
    pcx = P.project(
        "peering",
        {
            "vpcPeeringConnectionId": "pcx-1",
            "status": {"code": "active", "message": "Active"},
            "requesterVpcInfo": {
                "vpcId": "vpc-1",
                "ownerId": "1",
                "region": "eu-west-1",
                "cidrBlock": "10.0.0.0/16",
            },
            "accepterVpcInfo": {"vpcId": "vpc-9", "ownerId": "2", "region": "us-east-1"},
        },
    )
    assert pcx.state == "active" and pcx.data["accepter"]["owner"] == "2"
    nat = P.project(
        "nat_gateway",
        {
            "natGatewayId": "nat-1",
            "vpcId": "vpc-1",
            "subnetId": "subnet-1",
            "state": "available",
            "natGatewayAddressSet": [
                {"networkInterfaceId": "eni-n", "privateIp": "10.0.1.5", "publicIp": "4.4.4.4"}
            ],
        },
    )
    assert nat.parent_id == "subnet-1" and nat.data["addresses"][0]["public_ip"] == "4.4.4.4"
    igw = P.project(
        "igw",
        {"internetGatewayId": "igw-1", "attachmentSet": [{"vpcId": "vpc-1", "state": "available"}]},
    )
    assert (igw.parent_id, igw.state) == ("vpc-1", "available")
    lone = P.project("igw", {"internetGatewayId": "igw-2"})
    assert (lone.parent_id, lone.state) == (None, "detached")
    inst = P.project(
        "instance",
        {
            "instanceId": "i-1",
            "instanceType": "t3.micro",
            "instanceState": {"name": "running"},
            "subnetId": "subnet-1",
            "vpcId": "vpc-1",
            "privateIpAddress": "10.0.1.20",
            "networkInterfaceSet": [
                {
                    "networkInterfaceId": "eni-9",
                    "privateIpAddressesSet": [{"privateIpAddress": "10.0.1.20"}],
                }
            ],
            "tagSet": _tags(Name="web-1"),
        },
    )
    assert (inst.name, inst.state, inst.data["eni_ids"], inst.data["private_ips"]) == (
        "web-1",
        "running",
        ["eni-9"],
        ["10.0.1.20"],
    )


def test_sg_rule_type_is_not_projectable():
    with pytest.raises(ValueError):
        P.project("sg_rule", {})


def test_required_actions_are_read_only():
    acts = P.required_actions()
    assert "ec2:DescribeVpcs" in acts and "sts:GetCallerIdentity" in acts
    for a in acts:
        svc, verb = a.split(":")
        assert verb.startswith(("Describe", "List", "Get")), a


def test_bound_data_halves_longest_list():
    data = {"rules": [{"x": "y" * 50}] * 400, "name": "n"}
    out = P.bound_data(data, 4096)
    assert out["truncated"] is True and len(json.dumps(out)) <= 4096 and out["name"] == "n"
    assert P.bound_data(data, 0) is data
    small = {"a": 1}
    assert P.bound_data(small, 4096) is small


def _sg(rules, name="web"):
    r = P.project("security_group", {"groupId": "sg-1", "groupName": name, "vpcId": "vpc-1"})
    return P.Row(
        r.type,
        r.resource_id,
        r.parent_id,
        r.vpc_id,
        r.name,
        r.cidrs,
        r.state,
        {**r.data, "rules": rules},
    )


def test_diff_kinds_and_keyed_lists():
    a = {"rule_id": "sgr-1", "direction": "ingress", "from_port": 22}
    b = {"rule_id": "sgr-2", "direction": "ingress", "from_port": 443}
    b2 = {**b, "from_port": 8443}
    assert P.diff("security_group", None, _sg([a])) == ("created", {})
    assert P.diff("security_group", _sg([a]), None) == ("deleted", {})
    assert P.diff("security_group", _sg([a]), _sg([a])) is None
    kind, change = P.diff("security_group", _sg([a, b]), _sg([b2], name="web2"))
    assert kind == "updated"
    assert change["name"] == ["web", "web2"]
    assert change["rules"] == {"added": [b2], "removed": [a, b]}
    assert P.diff("security_group", None, None) is None


def test_diff_nacl_key_includes_direction():
    def nacl(entries):
        r = P.project("network_acl", {"networkAclId": "acl-1", "vpcId": "vpc-1"})
        return P.Row(
            r.type,
            r.resource_id,
            r.parent_id,
            r.vpc_id,
            r.name,
            r.cidrs,
            r.state,
            {**r.data, "entries": entries},
        )

    e_in = {"rule_no": 100, "egress": False, "action": "allow"}
    e_out = {"rule_no": 100, "egress": True, "action": "allow"}
    e_out_deny = {**e_out, "action": "deny"}
    _, change = P.diff("network_acl", nacl([e_in, e_out]), nacl([e_in, e_out_deny]))
    assert change == {"entries": {"added": [e_out_deny], "removed": [e_out]}}
