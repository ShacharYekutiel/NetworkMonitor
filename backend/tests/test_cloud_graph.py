"""[1.10] Pure structure graph of the AWS inventory (netmon.cloud.graph)."""

from __future__ import annotations

from netmon.cloud.graph import Res, edge_state, structure_graph

A = "111122223333"


def r(type_, rid, *, parent=None, vpc=None, name=None, state=None, data=None, id_=None):
    return Res(id_, A, "eu-west-1", type_, rid, parent, vpc, name, state, data or {})


INV = [
    r("vpc", "vpc-1", vpc="vpc-1", name="prod", state="available", id_=1),
    r("vpc", "vpc-2", vpc="vpc-2", state="available"),
    r(
        "subnet",
        "subnet-a",
        parent="vpc-1",
        vpc="vpc-1",
        state="available",
        data={"az": "eu-west-1a"},
    ),
    r(
        "subnet",
        "subnet-b",
        parent="vpc-1",
        vpc="vpc-1",
        state="available",
        data={"az": "eu-west-1b"},
    ),
    r("subnet", "subnet-orphan", parent="vpc-x", vpc="vpc-x"),
    r("igw", "igw-1", parent="vpc-1", vpc="vpc-1", state="available"),
    r("igw", "igw-detached", state="detached"),
    r(
        "nat_gateway",
        "nat-1",
        parent="subnet-a",
        vpc="vpc-1",
        state="available",
        data={"subnet_id": "subnet-a"},
    ),
    r(
        "nat_gateway",
        "nat-old",
        parent="subnet-a",
        vpc="vpc-1",
        state="deleted",
        data={"subnet_id": "subnet-a"},
    ),
    r("tgw", "tgw-1", state="available"),
    r(
        "tgw_attachment",
        "tgw-attach-1",
        parent="tgw-1",
        vpc="vpc-1",
        state="available",
        data={"tgw_id": "tgw-1", "resource_type": "vpc", "resource_id": "vpc-1"},
    ),
    r(
        "tgw_attachment",
        "tgw-attach-vpn",
        parent="tgw-1",
        state="pendingAcceptance",
        data={"tgw_id": "tgw-1", "resource_type": "vpn", "resource_id": "vpn-9"},
    ),
    r(
        "tgw_attachment",
        "tgw-attach-shared",
        parent="tgw-other",
        vpc="vpc-2",
        state="available",
        data={"tgw_id": "tgw-other", "resource_type": "vpc", "resource_id": "vpc-2"},
    ),
    r(
        "peering",
        "pcx-1",
        vpc="vpc-1",
        state="active",
        data={
            "requester": {"vpc_id": "vpc-1"},
            "accepter": {"vpc_id": "vpc-99", "owner": "999", "region": "us-east-1"},
        },
    ),
    r(
        "peering",
        "pcx-gone",
        state="deleted",
        data={"requester": {"vpc_id": "vpc-1"}, "accepter": {"vpc_id": "vpc-2"}},
    ),
    r("eni", "eni-1", parent="subnet-a", vpc="vpc-1", state="in-use", data={"instance_id": "i-1"}),
    r(
        "eni",
        "eni-2",
        parent="subnet-a",
        vpc="vpc-1",
        state="in-use",
        name="ELB app/web/1",
        data={},
    ),
    r("eni", "eni-3", parent="subnet-b", vpc="vpc-1", state="available", data={}),
    r("instance", "i-1", parent="subnet-a", vpc="vpc-1", name="web-1", state="running"),
]


def _ids(g):
    return {n["id"] for n in g["nodes"]}, {(e["source"], e["target"]) for e in g["edges"]}


def test_collapsed_structure():
    g = structure_graph(INV, account_names={A: "Prod"})
    nodes, edges = _ids(g)
    assert g["level"] == "structure" and g["notes"] == []
    assert {"acct:" + A, "vpc:vpc-1", "vpc:vpc-2", "subnet:subnet-a", "subnet:subnet-b"} <= nodes
    assert "subnet:subnet-orphan" not in nodes and "igw:igw-detached" not in nodes
    assert "nat_gateway:nat-old" not in nodes and "peering:pcx-gone" not in nodes
    assert not any(n.startswith(("eni:", "instance:")) for n in nodes)
    by = {n["id"]: n for n in g["nodes"]}
    assert by["acct:" + A]["label"] == f"Prod ({A})"
    assert by["vpc:vpc-1"]["label"] == "prod (vpc-1)" and by["vpc:vpc-1"]["resource_id"] == 1
    assert by["subnet:subnet-a"]["count"] == 2 and by["subnet:subnet-b"]["count"] == 1
    assert by["subnet:subnet-a"]["group"] == "vpc:vpc-1:eu-west-1a"
    assert ("vpc:vpc-1", "igw:igw-1") in edges and ("igw:igw-1", "internet") in edges
    assert ("subnet:subnet-a", "nat_gateway:nat-1") in edges
    assert ("vpc:vpc-1", "tgw_attachment:tgw-attach-1") in edges
    assert ("tgw_attachment:tgw-attach-1", "tgw:tgw-1") in edges


def test_boundaries_stop_at_aws_edge():
    g = structure_graph(INV)
    nodes, edges = _ids(g)
    by = {n["id"]: n for n in g["nodes"]}
    # TGW in another account (shared) and the VPN behind an attachment are boundary nodes
    assert ("tgw_attachment:tgw-attach-shared", "ext:tgw-other") in edges
    assert ("tgw_attachment:tgw-attach-vpn", "ext:vpn-9") in edges
    assert by["ext:vpn-9"]["type"] == "external"
    # peering to a VPC we do not inventory
    assert ("vpc:vpc-1", "peering:pcx-1") in edges and ("peering:pcx-1", "ext:vpc-99") in edges
    assert by["ext:vpc-99"]["label"] == "VPC vpc-99 (account 999, us-east-1)"
    st = {(e["source"], e["target"]): e["state"] for e in g["edges"]}
    assert st[("tgw_attachment:tgw-attach-vpn", "tgw:tgw-1")] == "down"
    assert st[("tgw_attachment:tgw-attach-1", "tgw:tgw-1")] == "ok"


def test_expanded_vpc_draws_instances_and_enis():
    g = structure_graph(INV, expand=["vpc-1"])
    nodes, edges = _ids(g)
    assert ("subnet:subnet-a", "instance:i-1") in edges
    assert ("subnet:subnet-a", "eni:eni-2") in edges and ("subnet:subnet-b", "eni:eni-3") in edges
    assert "eni:eni-1" not in nodes  # shown as its instance
    by = {n["id"]: n for n in g["nodes"]}
    assert by["instance:i-1"]["label"] == "web-1 (i-1)" and by["subnet:subnet-a"]["count"] is None


def test_every_edge_endpoint_is_a_node_and_ids_unique():
    g = structure_graph(INV, expand=["vpc-1", "vpc-2"])
    ids = [n["id"] for n in g["nodes"]]
    assert len(ids) == len(set(ids))
    for e in g["edges"]:
        assert e["source"] in ids and e["target"] in ids


def test_empty_inventory_note():
    g = structure_graph([])
    assert g["nodes"] == [] and g["notes"] == ["no_inventory"]


def test_edge_state():
    assert edge_state(None) is None
    assert edge_state("available") == "ok" and edge_state("pendingAcceptance") == "down"
