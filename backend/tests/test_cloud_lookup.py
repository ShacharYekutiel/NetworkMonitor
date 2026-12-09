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
