"""[1.10] The runtime's lookup (`lookup.for_runtime`): the stored inventory read per batch with
MemoryLookup's rules; empty while `cloud_inventory` is OFF."""

from __future__ import annotations

import json
from datetime import UTC, datetime

from sqlalchemy import text

from netmon.cloud.lookup import DbLookup, NullLookup, for_runtime
from netmon.runtime import Runtime
from tests.conftest import requires_db

A, B = "111122223333", "444455556666"
GONE = datetime(2026, 12, 1, tzinfo=UTC)


async def _seed(rt: Runtime) -> None:
    def res(acct: str, type_: str, rid: str, parent: str | None, vpc: str | None, name: str | None,
            data: dict, deleted: datetime | None = None) -> dict:  # fmt: skip
        return {"a": acct, "t": type_, "r": rid, "p": parent, "v": vpc, "n": name,
                "d": json.dumps(data), "x": deleted}  # fmt: skip

    rows = [
        res(A, "vpc", "vpc-1", None, "vpc-1", "prod", {}),
        res(A, "instance", "i-1", "subnet-1", "vpc-1", "web-1", {}),
        res(
            A,
            "eni",
            "eni-web",
            "subnet-1",
            "vpc-1",
            None,
            {
                "instance_id": "i-1",
                "owner_kind": "ec2_instance",
                "owner_id": "i-1",
                "private_ips": [{"ip": "10.0.1.10", "primary": True}],
            },
        ),  # fmt: skip
        res(
            B,
            "eni",
            "eni-dup",
            "subnet-9",
            "vpc-9",
            "lambda fn",
            {
                "owner_kind": "lambda",
                "owner_id": "fn",
                "private_ips": [{"ip": "10.0.1.10", "primary": True}],
            },
            GONE,
        ),  # fmt: skip
    ]
    async with rt.sessionmaker() as s:
        await s.execute(text("DELETE FROM cloud_addresses"))
        await s.execute(text("DELETE FROM cloud_resources"))
        await s.execute(text("DELETE FROM cloud_accounts"))
        await s.execute(
            text(
                "INSERT INTO cloud_accounts (account_id, name, regions) "
                "VALUES (:a, 'Prod', '{eu-west-1}')"
            ),
            {"a": A},
        )
        for r in rows:
            await s.execute(
                text(
                    "INSERT INTO cloud_resources (account_id, location, type, resource_id, "
                    "parent_id, "
                    "network, name, data, deleted_at) VALUES (:a, 'eu-west-1', :t, :r, :p, :v, :n, "
                    "CAST(:d AS jsonb), :x)"
                ),
                r,
            )
        for ip, eni, acct, vpc in (
            ("10.0.1.10", "eni-web", A, "vpc-1"),
            ("10.0.1.10", "eni-dup", B, "vpc-9"),
        ):
            await s.execute(
                text(
                    "INSERT INTO cloud_addresses (ip, interface_id, origin, account_id, location, "
                    "network, kind) VALUES (CAST(:ip AS inet), :e, 'inventory', :a, 'eu-west-1', "
                    ":v, 'private')"
                ),
                {"ip": ip, "e": eni, "a": acct, "v": vpc},
            )
        await s.commit()


@requires_db
async def test_off_is_empty_on_reads_the_stored_inventory(rt: Runtime) -> None:
    await _seed(rt)
    lk = for_runtime(rt)
    assert isinstance(lk, DbLookup) and isinstance(for_runtime(None), NullLookup)
    await rt.features.apply({"cloud_inventory": False})
    assert not lk.available()
    assert await lk.resolve_ips(["10.0.1.10"]) == {} and await lk.names(["vpc-1"]) == {}
    await rt.features.apply({"cloud_inventory": True})
    assert lk.available()
    got = await lk.resolve_ips(["10.0.1.10", "10.9.9.9", ("10.0.1.10", "vpc-9")])
    assert set(got) == {"10.0.1.10", ("10.0.1.10", "vpc-9")}
    live = got["10.0.1.10"]  # the live ENI wins over the deleted one
    assert (live.eni_id, live.name, live.account_id, live.deleted_at) == (
        "eni-web",
        "web-1",
        A,
        None,
    )
    dup = got[("10.0.1.10", "vpc-9")]
    assert (dup.eni_id, dup.owner_kind, dup.deleted_at) == ("eni-dup", "lambda", GONE)
    enis = await lk.resolve_enis(["eni-dup", "eni-none"])
    assert list(enis) == ["eni-dup"] and enis["eni-dup"].ip == "10.0.1.10"
    assert await lk.names([A, "vpc-1", "i-1", "eni-web", "nope"]) == {
        A: "Prod", "vpc-1": "prod", "i-1": "web-1",
    }  # fmt: skip
    assert await lk.resolve_ips([]) == {} and await lk.resolve_ips(["not-an-ip"]) == {}
    await rt.features.apply({"cloud_inventory": False})


@requires_db
async def test_search_methods_read_the_stored_inventory(rt: Runtime) -> None:
    """[1.10.0 search] find / by_name / enis_of over `cloud_resources` / `cloud_accounts`, with
    MemoryLookup's rules; empty while `cloud_inventory` is OFF; LIKE wildcards are plain text."""
    await _seed(rt)
    async with rt.sessionmaker() as s:
        for rid, name, data, cidrs in (
            ("i-2", "Web-2", {"private_ips": ["10.0.1.12"], "eni_ids": ["eni-w2"]}, []),
            ("subnet-1", "web-a", {"cidr": "10.0.1.0/24"}, ["10.0.1.0/24"]),
            ("i-9", "w%b_1", {}, []),
        ):
            kind = "subnet" if rid.startswith("subnet-") else "instance"
            await s.execute(
                text(
                    "INSERT INTO cloud_resources (account_id, location, type, resource_id, "
                    "parent_id, "
                    "network, name, data, cidrs) VALUES (:a, 'eu-west-1', :t, :r, :p, 'vpc-1', :n, "
                    "CAST(:d AS jsonb), CAST(:c AS cidr[]))"
                ),
                {
                    "a": A,
                    "t": kind,
                    "r": rid,
                    "p": "vpc-1" if kind == "subnet" else "subnet-1",
                    "n": name,
                    "d": json.dumps(data),
                    "c": cidrs,
                },
            )
        await s.commit()
    lk = for_runtime(rt)
    await rt.features.apply({"cloud_inventory": False})
    assert await lk.find(["instance"], "web", 10) == []
    assert await lk.by_name("instance", "web-1") == [] and await lk.enis_of(["i-1"]) == {}
    await rt.features.apply({"cloud_inventory": True})
    try:
        got = await lk.find(["instance", "subnet", "account"], "web", 10)
        assert [(r.kind, r.id, r.name) for r in got] == [
            ("instance", "i-1", "web-1"),
            ("instance", "i-2", "Web-2"),
            ("subnet", "subnet-1", "web-a"),
        ]
        assert got[1].detail == "10.0.1.12 · subnet web-a · eu-west-1"
        assert got[2].detail == "10.0.1.0/24 · vpc prod · eu-west-1"
        assert [r.id for r in await lk.find(["instance"], "w%", 10)] == ["i-9"]
        assert await lk.find(["instance"], "w_b", 10) == []
        assert [(r.kind, r.id) for r in await lk.find(["account"], "pro", 10)] == [("account", A)]
        assert [r.id for r in await lk.by_name("instance", "WEB-2")] == ["i-2"]
        assert [r.id for r in await lk.by_name("account", "prod")] == [A]
        assert await lk.by_name("instance", "nope") == []
        assert await lk.enis_of(["i-1", "i-2", "i-x"]) == {"i-1": ["eni-web"], "i-2": ["eni-w2"]}
    finally:
        await rt.features.apply({"cloud_inventory": False})


@requires_db
async def test_a_nat_interface_is_named_by_its_nat_gateway(rt: Runtime) -> None:
    """[1.11 cloud fixes] E: the stored lookup loads the ENI's owner for its name."""
    await _seed(rt)
    desc = "Interface for NAT Gateway nat-1"
    async with rt.sessionmaker() as s:
        for t, rid, name, data in (
            ("nat_gateway", "nat-1", "egress", {}),
            ("eni", "eni-nat", desc, {"owner_kind": "nat_gateway", "owner_id": "nat-1",
                                      "description": desc,
                                      "private_ips": [{"ip": "10.0.0.5", "primary": True}]}),
        ):  # fmt: skip
            await s.execute(
                text(
                    "INSERT INTO cloud_resources (account_id, location, type, resource_id, "
                    "parent_id, network, name, data) VALUES (:a, 'eu-west-1', :t, :r, "
                    "'subnet-1', 'vpc-1', :n, CAST(:d AS jsonb))"
                ),
                {"a": A, "t": t, "r": rid, "n": name, "d": json.dumps(data)},
            )
        await s.execute(
            text(
                "INSERT INTO cloud_addresses (ip, interface_id, origin, account_id, location, "
                "network, kind) VALUES ('10.0.0.5', 'eni-nat', 'inventory', :a, 'eu-west-1', "
                "'vpc-1', 'private')"
            ),
            {"a": A},
        )
        await s.commit()
    await rt.features.apply({"cloud_inventory": True})
    try:
        lk = for_runtime(rt)
        assert (await lk.names(["eni-nat"])) == {"eni-nat": "egress"}
        assert (await lk.resolve_enis(["eni-nat"]))["eni-nat"].name == "egress"
        assert (await lk.resolve_ips(["10.0.0.5"]))["10.0.0.5"].name == "egress"
    finally:
        await rt.features.apply({"cloud_inventory": False})
