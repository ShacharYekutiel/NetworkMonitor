"""[1.10] ENI / IP → resource lookup contract (netmon.cloud.lookup)."""

from __future__ import annotations

from datetime import UTC, datetime

from netmon.cloud.graph import Res
from netmon.cloud.lookup import CloudRef, MemoryLookup, NullLookup, ip_entries, norm_ip

A, B = "111122223333", "444455556666"


def eni(rid, *, account=A, vpc="vpc-1", subnet="subnet-1", name=None, data=None):
    return Res(None, account, "eu-west-1", "eni", rid, subnet, vpc, name, "in-use", data or {})


ROWS = [
    eni(
        "eni-web",
        data={
            "instance_id": "i-1",
            "owner_kind": "ec2_instance",
            "owner_id": "i-1",
            "private_ips": [
                {"ip": "10.0.1.10", "primary": True},
                {"ip": "10.0.1.11", "primary": False},
            ],
            "public_ips": ["3.3.3.3"],
            "ipv6": ["2600:1F18:0:0::5"],
        },
    ),
    eni(
        "eni-alb",
        name="ELB app/web/1",
        data={
            "owner_kind": "elb",
            "owner_id": "web",
            "private_ips": [{"ip": "10.0.2.5", "primary": True}],
        },
    ),
    # the same private address in another account's VPC (overlapping ranges)
    eni(
        "eni-dup",
        account=B,
        vpc="vpc-9",
        subnet="subnet-9",
        data={
            "owner_kind": "lambda",
            "owner_id": "fn",
            "private_ips": [{"ip": "10.0.1.10", "primary": True}],
        },
    ),
    Res(None, A, "eu-west-1", "instance", "i-1", "subnet-1", "vpc-1", "web-1", "running", {}),
    Res(None, A, "eu-west-1", "vpc", "vpc-1", None, "vpc-1", "prod", "available", {}),
]


async def test_null_lookup_is_empty_and_unavailable():
    n = NullLookup()
    assert not n.available()
    assert await n.resolve_ips(["10.0.0.1"]) == {} and await n.resolve_enis(["eni-1"]) == {}
    assert await n.names(["vpc-1"]) == {}


async def test_resolve_ips_batch_unknown_absent_and_kinds():
    lk = MemoryLookup(ROWS)
    assert lk.available()
    got = await lk.resolve_ips(["10.0.1.11", "3.3.3.3", "2600:1f18::5", "10.9.9.9", "not-an-ip"])
    assert set(got) == {"10.0.1.11", "3.3.3.3", "2600:1f18::5"}
    assert got["10.0.1.11"] == CloudRef(
        "10.0.1.11",
        "eni-web",
        "subnet-1",
        "vpc-1",
        A,
        "eu-west-1",
        "web-1",
        "ec2_instance",
        "i-1",
        "secondary",
    )
    assert got["3.3.3.3"].ip_kind == "public" and got["2600:1f18::5"].ip_kind == "ipv6"


async def test_overlapping_ip_prefers_live_then_stable_order():
    lk = MemoryLookup(ROWS)
    assert (await lk.resolve_ips(["10.0.1.10"]))[
        "10.0.1.10"
    ].eni_id == "eni-dup"  # stable: sorted by id
    gone = datetime(2026, 12, 1, tzinfo=UTC)
    lk = MemoryLookup(ROWS, deleted={"eni-dup": gone})
    ref = (await lk.resolve_ips(["10.0.1.10"]))["10.0.1.10"]
    assert ref.eni_id == "eni-web" and ref.deleted_at is None
    dup = (await lk.resolve_enis(["eni-dup"]))["eni-dup"]
    assert dup.deleted_at == gone  # still resolvable, marked deleted


async def test_scope_for_colliding_private_ips():
    lk = MemoryLookup(ROWS)
    assert (await lk.resolve_ips(["10.0.1.10"], vpc_id="vpc-1"))["10.0.1.10"].eni_id == "eni-web"
    assert (await lk.resolve_ips(["10.0.1.10"], account_id=B))["10.0.1.10"].eni_id == "eni-dup"
    assert await lk.resolve_ips(["10.0.1.10"], vpc_id="vpc-404") == {}
    got = await lk.resolve_ips([("10.0.1.10", "vpc-1"), ("10.0.1.10", "vpc-9"), "10.0.2.5"])
    assert got[("10.0.1.10", "vpc-1")].eni_id == "eni-web"
    assert got[("10.0.1.10", "vpc-9")].eni_id == "eni-dup"
    assert got["10.0.2.5"].eni_id == "eni-alb"
    # a pair's own vpc overrides the batch scope; (ip, None) falls back to it
    got = await lk.resolve_ips([("10.0.1.10", None), ("10.0.1.10", "vpc-9")], vpc_id="vpc-1")
    assert (
        got[("10.0.1.10", None)].eni_id == "eni-web"
        and got[("10.0.1.10", "vpc-9")].eni_id == "eni-dup"
    )


async def test_resolve_enis_and_names():
    lk = MemoryLookup(ROWS)
    got = await lk.resolve_enis(["eni-alb", "eni-missing"])
    assert list(got) == ["eni-alb"]
    assert (got["eni-alb"].name, got["eni-alb"].owner_kind, got["eni-alb"].ip) == (
        "ELB app/web/1",
        "elb",
        "10.0.2.5",
    )
    assert await lk.names(["vpc-1", "i-1", "eni-web", "nope"]) == {"vpc-1": "prod", "i-1": "web-1"}
    lk = MemoryLookup(ROWS, account_names={A: "Prod account", B: ""})
    assert await lk.names([A, B, "vpc-1"]) == {A: "Prod account", "vpc-1": "prod"}


def test_ip_entries_and_norm():
    kinds = {(ip, e, k) for ip, e, k in ip_entries(ROWS)}
    assert ("10.0.1.10", "eni-web", "private") in kinds and (
        "2600:1f18::5",
        "eni-web",
        "ipv6",
    ) in kinds
    assert norm_ip(" 10.0.0.1 ") == "10.0.0.1" and norm_ip("x") is None


# ---------------------------------------------------------------- [1.10.0 search] named refs
SEARCH_ROWS = [
    *ROWS,
    Res(
        None,
        A,
        "eu-west-1",
        "instance",
        "i-2",
        "subnet-1",
        "vpc-1",
        "web-2",
        "running",
        {"private_ips": ["10.0.1.12"], "eni_ids": ["eni-w2"]},
    ),  # fmt: skip
    Res(None, A, "eu-west-1", "instance", "i-3", "subnet-1", "vpc-1", "WEB-1", "running", {}),
    Res(
        None,
        A,
        "eu-west-1",
        "subnet",
        "subnet-1",
        "vpc-1",
        "vpc-1",
        "web-a",
        "available",
        {"cidr": "10.0.1.0/24"},
    ),  # fmt: skip
    Res(None, A, "eu-west-1", "instance", "i-9", "subnet-1", "vpc-1", "w%b_1", "running", {}),
]


async def test_null_lookup_search_methods_are_empty():
    n = NullLookup()
    assert await n.find(["instance"], "web", 10) == []
    assert await n.by_name("instance", "web-1") == []
    assert await n.enis_of(["i-1"]) == {}


async def test_find_prefix_names_ids_kinds_and_limit():
    lk = MemoryLookup(SEARCH_ROWS, account_names={A: "Prod account"})
    got = await lk.find(["instance", "subnet"], "web", 10)
    assert [(r.kind, r.id, r.name) for r in got] == [
        ("instance", "i-1", "web-1"),
        ("instance", "i-3", "WEB-1"),
        ("instance", "i-2", "web-2"),
        ("subnet", "subnet-1", "web-a"),
    ]
    web2 = next(r for r in got if r.id == "i-2")
    assert web2.detail == "10.0.1.12 · subnet web-a · eu-west-1"
    assert (web2.account_id, web2.region, web2.vpc_id, web2.subnet_id) == (
        A,
        "eu-west-1",
        "vpc-1",
        "subnet-1",
    )
    sub = next(r for r in got if r.kind == "subnet")
    assert sub.detail == "10.0.1.0/24 · vpc prod · eu-west-1" and sub.subnet_id == "subnet-1"
    assert len(await lk.find(["instance"], "web", 1)) == 1
    assert [r.id for r in await lk.find(["instance"], "I-", 10)] == ["i-9", "i-1", "i-3", "i-2"]
    assert await lk.find(["vpc"], "web", 10) == []
    acct = await lk.find(["account"], "prod", 5)
    assert [(r.kind, r.id, r.name) for r in acct] == [("account", A, "Prod account")]
    # wildcard characters are plain text
    assert [r.id for r in await lk.find(["instance"], "w%", 5)] == ["i-9"]
    assert await lk.find(["instance"], "w_b", 5) == []
    assert (await lk.find(["instance"], "web-2", 1))[0].as_dict()["detail"].startswith("10.0.1.12")


async def test_by_name_case_insensitive_all_matches():
    lk = MemoryLookup(SEARCH_ROWS, deleted={"i-3": datetime(2026, 12, 1, tzinfo=UTC)})
    got = await lk.by_name("instance", "web-1")
    assert [(r.id, r.name) for r in got] == [("i-1", "web-1"), ("i-3", "WEB-1")]  # live first
    assert await lk.by_name("instance", "nope") == []
    assert [r.id for r in await lk.by_name("subnet", "WEB-A")] == ["subnet-1"]
    lk = MemoryLookup(SEARCH_ROWS, account_names={A: "Prod account"})
    assert [r.id for r in await lk.by_name("account", "prod account")] == [A]


async def test_enis_of():
    lk = MemoryLookup(SEARCH_ROWS)
    assert await lk.enis_of(["i-1", "i-2", "i-none"]) == {"i-1": ["eni-web"], "i-2": ["eni-w2"]}


# [1.11 cloud fixes] E: a NAT gateway's interface is named by its NAT gateway
NAT_ROWS = [
    eni(
        "eni-nat",
        name="Interface for NAT Gateway nat-0abc",  # no Name tag: AWS's description
        data={
            "owner_kind": "nat_gateway",
            "owner_id": "nat-0abc",
            "description": "Interface for NAT Gateway nat-0abc",
            "private_ips": [{"ip": "10.0.0.5", "primary": True}],
        },
    ),
    eni(
        "eni-nat-tagged",
        name="my-own-tag",
        data={
            "owner_kind": "nat_gateway",
            "owner_id": "nat-0abc",
            "description": "Interface for NAT Gateway nat-0abc",
            "private_ips": [{"ip": "10.0.0.6", "primary": True}],
        },
    ),
    eni(
        "eni-orphan",
        name="Interface for NAT Gateway nat-gone",
        data={
            "owner_kind": "nat_gateway",
            "owner_id": "nat-gone",
            "description": "Interface for NAT Gateway nat-gone",
            "private_ips": [{"ip": "10.0.0.7", "primary": True}],
        },
    ),
    Res(None, A, "eu-west-1", "nat_gateway", "nat-0abc", "subnet-1", "vpc-1", "egress",
        "available", {}),
]  # fmt: skip


async def test_an_eni_is_named_by_the_resource_that_owns_it():
    lk = MemoryLookup(ROWS + NAT_ROWS)
    got = await lk.resolve_ips(["10.0.0.5", "10.0.0.6", "10.0.0.7"])
    assert got["10.0.0.5"].name == "egress"  # the NAT gateway's name, not AWS's description
    assert got["10.0.0.6"].name == "my-own-tag"  # its own Name tag wins
    assert got["10.0.0.7"].name == "Interface for NAT Gateway nat-gone"  # owner not known
    enis = await lk.resolve_enis(["eni-nat"])
    assert enis["eni-nat"].name == "egress"
    names = await lk.names(["eni-nat", "eni-nat-tagged", "eni-web", "eni-alb"])
    # an instance's ENI keeps its own (absent) name in `names`; an ELB's is its own name
    assert names == {
        "eni-nat": "egress",
        "eni-nat-tagged": "my-own-tag",
        "eni-alb": "ELB app/web/1",
    }
