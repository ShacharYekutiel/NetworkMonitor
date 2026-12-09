"""[1.10] The runtime's lookup (`lookup.for_runtime`): the stored inventory read per batch with
MemoryLookup's rules; empty while `aws_inventory` is OFF."""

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
        await s.execute(text("DELETE FROM aws_ip_index"))
        await s.execute(text("DELETE FROM aws_resources"))
        await s.execute(text("DELETE FROM aws_accounts"))
        await s.execute(
            text(
                "INSERT INTO aws_accounts (account_id, name, regions) "
                "VALUES (:a, 'Prod', '{eu-west-1}')"
            ),
            {"a": A},
        )
        for r in rows:
            await s.execute(
                text(
                    "INSERT INTO aws_resources (account_id, region, type, resource_id, parent_id, "
                    "vpc_id, name, data, deleted_at) VALUES (:a, 'eu-west-1', :t, :r, :p, :v, :n, "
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
                    "INSERT INTO aws_ip_index (ip, eni_id, account_id, region, vpc_id, kind) "
                    "VALUES (CAST(:ip AS inet), :e, :a, 'eu-west-1', :v, 'private')"
                ),
                {"ip": ip, "e": eni, "a": acct, "v": vpc},
            )
        await s.commit()


@requires_db
async def test_off_is_empty_on_reads_the_stored_inventory(rt: Runtime) -> None:
    await _seed(rt)
    lk = for_runtime(rt)
    assert isinstance(lk, DbLookup) and isinstance(for_runtime(None), NullLookup)
    await rt.features.apply({"aws_inventory": False})
    assert not lk.available()
    assert await lk.resolve_ips(["10.0.1.10"]) == {} and await lk.names(["vpc-1"]) == {}
    await rt.features.apply({"aws_inventory": True})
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
    await rt.features.apply({"aws_inventory": False})
