"""[1.10] Pure refresh plan of the AWS inventory (netmon.cloud.refresh)."""

from __future__ import annotations

from datetime import UTC, datetime

from netmon.cloud import project as P
from netmon.cloud.refresh import Stored, TypeRead, plan

T0 = datetime(2026, 12, 1, tzinfo=UTC)


def vpc(rid: str, name: str = "n", state: str = "available") -> P.Row:
    return P.Row("vpc", rid, None, rid, name, ("10.0.0.0/16",), state, {"is_default": False})


def eni(rid: str, ip: str) -> P.Row:
    data = {"private_ips": [{"ip": ip, "primary": True}], "owner_kind": "unknown"}
    return P.Row("eni", rid, "subnet-1", "vpc-1", None, (), "in-use", data)


def test_baseline_writes_rows_and_records_no_changes() -> None:
    p = plan([], {"vpc": TypeRead((vpc("vpc-1"), vpc("vpc-2")))}, baseline_done=[])
    assert [r.resource_id for r in p.upserts] == ["vpc-1", "vpc-2"]
    assert p.baseline_types == ["vpc"] and p.changes == []


def test_created_updated_and_two_misses_to_deleted() -> None:
    stored = [Stored(vpc("vpc-1")), Stored(vpc("vpc-2"))]
    p = plan(stored, {"vpc": TypeRead((vpc("vpc-1", name="renamed"), vpc("vpc-3")))}, ["vpc"])
    kinds = sorted((c[0], c[2]) for c in p.changes)
    assert kinds == [("created", "vpc-3"), ("updated", "vpc-1")]
    upd = next(c for c in p.changes if c[0] == "updated")
    assert upd[3] == {"name": ["n", "renamed"]}
    assert p.missed == {("vpc", "vpc-2"): 1} and p.deleted == []
    # the second consecutive miss: deleted, with a change record
    p = plan([Stored(vpc("vpc-2"), missed=1)], {"vpc": TypeRead(())}, ["vpc"])
    assert p.deleted == [("vpc", "vpc-2")] and [c[0] for c in p.changes] == ["deleted"]


def test_failed_or_truncated_read_never_deletes() -> None:
    stored = [Stored(vpc("vpc-1"), missed=1)]
    p = plan(stored, {"vpc": TypeRead(error="UnauthorizedOperation")}, ["vpc"])
    assert p.errors == {"ec2:DescribeVpcs": "UnauthorizedOperation"}
    assert (p.upserts, p.missed, p.deleted, p.changes) == ([], {}, [], [])
    p = plan(stored, {"vpc": TypeRead((vpc("vpc-9"),), truncated=True)}, ["vpc"])
    assert p.truncated == ["vpc"] and (p.upserts, p.missed, p.deleted) == ([], {}, [])


def test_not_attempted_type_is_untouched() -> None:
    p = plan([Stored(vpc("vpc-1"), missed=1)], {}, ["vpc"])
    assert (p.upserts, p.missed, p.deleted, p.changes) == ([], {}, [], [])


def test_a_deleted_resource_that_returns_is_revived() -> None:
    stored = [Stored(vpc("vpc-1"), missed=2, deleted_at=T0)]
    p = plan(stored, {"vpc": TypeRead((vpc("vpc-1"),))}, ["vpc"])
    assert p.revived == [("vpc", "vpc-1")] and [c[0] for c in p.changes] == ["created"]
    # an already deleted row missing again: nothing more
    p = plan(stored, {"vpc": TypeRead(())}, ["vpc"])
    assert (p.missed, p.deleted, p.changes) == ({}, [], [])


def test_ip_index_keeps_deleted_enis_and_survives_a_failed_read() -> None:
    stored = [
        Stored(eni("eni-old", "10.0.1.9"), missed=2, deleted_at=T0),
        Stored(eni("eni-1", "10.0.1.5")),
    ]
    p = plan(
        stored, {"eni": TypeRead((eni("eni-1", "10.0.1.5"), eni("eni-2", "10.0.1.6")))}, ["eni"]
    )
    assert sorted(p.ip_rows) == [
        ("10.0.1.5", "eni-1", "private"),
        ("10.0.1.6", "eni-2", "private"),
        ("10.0.1.9", "eni-old", "private"),
    ]
    p = plan(stored, {"eni": TypeRead(error="Throttling")}, ["eni"])
    assert sorted(p.ip_rows) == [
        ("10.0.1.5", "eni-1", "private"),
        ("10.0.1.9", "eni-old", "private"),
    ]
