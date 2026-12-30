"""[1.10.0] part 2: collector maintenance — retention of cloud exporters with no rows and no
source (device exporters never touched), and filling ENI VPC / subnet / addresses from the
inventory lookup when one is available (`netmon.cloud.lookup.MemoryLookup`); `lookup_for`."""

from __future__ import annotations

from typing import Any

import httpx

from netmon.aws.flowlogs import names as nm
from netmon.cloud.graph import Res
from netmon.cloud.lookup import MemoryLookup
from netmon.runtime import Runtime
from tests.conftest import requires_db
from tests.flowlogs_helpers import execute, insert_source, rows, scalar

pytestmark = requires_db
OLD = "now() - interval '60 days'"


async def _exporter(
    rt: Runtime, kind: str, key: str, *, old: bool = True, source_id: int | None = None
) -> int:
    seen = OLD if old else "now()"
    if kind == "device":
        await execute(
            rt,
            f"INSERT INTO flow_exporters (address, state, first_seen, last_seen) "  # noqa: S608
            f"VALUES (CAST(:a AS inet), 'accepted', {seen}, {seen})",
            a=key,
        )
        return int(
            await scalar(
                rt, "SELECT id FROM flow_exporters WHERE address = CAST(:a AS inet)", a=key
            )
        )
    await execute(
        rt,
        "INSERT INTO flow_exporters (provider, kind, ext_key, cloud_key, action, vpc_id, "
        "source_id, state, "  # noqa: S608
        f"protocols, first_seen, last_seen) VALUES ('aws', :k, :ext, :ck, 'accept', :vpc, :sid, "
        f"'accepted', ARRAY['vpc_flow_log'], {seen}, {seen})",
        k=kind,
        ext=f"{key}:accept",
        ck=key,
        vpc=key.rsplit(":", 1)[-1] if kind == "cloud_network" else None,
        sid=source_id,
    )
    return int(
        await scalar(rt, "SELECT id FROM flow_exporters WHERE ext_key = :e", e=f"{key}:accept")
    )


async def test_retire_cloud_exporters(rt: Runtime, admin: httpx.AsyncClient) -> None:
    sid = await insert_source(rt, enabled=False)
    await execute(
        rt,
        "UPDATE cloud_traffic_sources SET stats = CAST(:s AS jsonb) WHERE id = :i",
        s='{"cloud_keys": ["aws:123456789010:eu-west-1:vpc-0aaaaaaaaaaaaaaa1"]}',
        i=sid,
    )
    dev = await _exporter(rt, "device", "10.5.5.5")  # old, no rows: still kept
    orphan_vpc = await _exporter(
        rt, "cloud_network", "aws:123456789010:eu-west-1:vpc-0bbbbbbbbbbbbbbb1"
    )
    used_vpc = await _exporter(
        rt, "cloud_network", "aws:123456789010:eu-west-1:vpc-0aaaaaaaaaaaaaaa1"
    )
    orphan_unres = await _exporter(rt, "cloud_unresolved", "awsfl:999")
    own_unres = await _exporter(rt, "cloud_unresolved", f"awsfl:{sid}", source_id=sid)
    recent = await _exporter(
        rt, "cloud_network", "aws:123456789010:eu-west-1:vpc-0ccccccccccccccc1", old=False
    )
    with_rows = await _exporter(
        rt, "cloud_network", "aws:123456789010:eu-west-1:vpc-0ddddddddddddddd1"
    )
    await execute(rt, "INSERT INTO flow_app_1m VALUES (now(), :e, 6, 443, 1, 1, 1)", e=with_rows)
    n = await rt.flowlogs.retire_exporters(rt.clock.now())
    left = {r.id for r in await rows(rt, "SELECT id FROM flow_exporters")}
    assert n == 2
    assert left == {dev, used_vpc, own_unres, recent, with_rows}
    assert orphan_vpc not in left and orphan_unres not in left
    assert await scalar(rt, "SELECT kind FROM flow_exporters WHERE id = :i", i=dev) == "device"


def _res(eni: str, vpc: str, subnet: str, ip: str) -> Res:
    return Res(
        None,
        "123456789010",
        "eu-west-1",
        "eni",
        eni,
        subnet,
        vpc,
        f"web-{eni[-4:]}",
        "in-use",
        {"private_ips": [{"ip": ip, "primary": True}]},
    )


async def test_fill_from_lookup(rt: Runtime, admin: httpx.AsyncClient, monkeypatch: Any) -> None:
    ck = "awsfl:1"
    for eni, idx in (("eni-0aaaaaaaaaaaaaaaa", 1), ("eni-0bbbbbbbbbbbbbbbb", 2)):
        await execute(
            rt,
            "INSERT INTO cloud_traffic_interfaces (cloud_key, eni_id, if_index, first_seen, "
            "last_seen) VALUES (:ck, :e, :i, now(), now())",
            ck=ck,
            e=eni,
            i=idx,
        )
    # unavailable lookup (empty inventory): flow-only, nothing filled
    monkeypatch.setattr(rt, "cloud_lookup", MemoryLookup([]), raising=False)
    assert not nm.lookup_for(rt).available()
    assert await rt.flowlogs.fill_from_lookup(rt.clock.now()) == 0
    lk = MemoryLookup(
        [
            _res(
                "eni-0aaaaaaaaaaaaaaaa",
                "vpc-0a1b2c3d4e5f67890",
                "subnet-0123456789abcdef0",
                "10.0.1.10",
            )
        ]
    )
    monkeypatch.setattr(rt, "cloud_lookup", lk, raising=False)
    assert nm.lookup_for(rt) is lk
    assert await rt.flowlogs.fill_from_lookup(rt.clock.now()) == 1
    r = (
        await rows(
            rt,
            "SELECT vpc_id, subnet_id, resolved_by FROM cloud_traffic_interfaces "
            "WHERE eni_id = 'eni-0aaaaaaaaaaaaaaaa'",
        )
    )[0]
    assert (r.vpc_id, r.subnet_id, r.resolved_by) == (
        "vpc-0a1b2c3d4e5f67890",
        "subnet-0123456789abcdef0",
        "lookup",
    )
    a = await rows(
        rt,
        "SELECT host(ip) AS ip, interface_id AS eni_id, origin FROM cloud_addresses "
        "WHERE origin <> 'inventory'",
    )
    assert [(x.ip, x.eni_id, x.origin) for x in a] == [
        ("10.0.1.10", "eni-0aaaaaaaaaaaaaaaa", "lookup")
    ]
    assert (
        await scalar(
            rt, "SELECT vpc_id FROM cloud_traffic_interfaces WHERE eni_id = 'eni-0bbbbbbbbbbbbbbbb'"
        )
        is None
    )
    # a later record of that ENI without vpc-id resolves its VPC through the filled row
    from netmon.aws.flowlogs import commit as cm

    vpc, _ = await cm.iface_maps(rt, {"eni-0aaaaaaaaaaaaaaaa"})
    assert vpc == {"eni-0aaaaaaaaaaaaaaaa": "vpc-0a1b2c3d4e5f67890"}


def test_lookup_for_order(monkeypatch: Any) -> None:
    class Rt:
        pass

    rt = Rt()
    # no database on this runtime: infra's for_runtime gives NullLookup
    assert not nm.lookup_for(rt).available()
    other = MemoryLookup([_res("eni-0bbbbbbbbbbbbbbbb", "vpc-2", "subnet-2", "10.0.0.2")])
    monkeypatch.setattr(nm, "_MOD", type("M", (), {"for_runtime": staticmethod(lambda r: other)}))
    assert nm.lookup_for(rt) is other  # the infra accessor
    full = MemoryLookup([_res("eni-0aaaaaaaaaaaaaaaa", "vpc-1", "subnet-1", "10.0.0.1")])
    rt.cloud_lookup = full  # type: ignore[attr-defined]
    assert nm.lookup_for(rt) is full  # an explicit override wins over the accessor
    del rt.cloud_lookup  # type: ignore[attr-defined]

    def broken(r: Any) -> Any:
        raise RuntimeError("x")

    monkeypatch.setattr(nm, "_MOD", type("M", (), {"for_runtime": staticmethod(broken)}))
    assert not nm.lookup_for(rt).available()  # an accessor error: NullLookup, never a failure


async def test_available_but_empty_is_not_partial() -> None:
    """infra's `available()` = feature ON (sync), not "has data": right after it is turned on
    the answers are empty — plain ids, `names: "inventory"`, never `partial`."""

    class OnButEmpty:
        def available(self) -> bool:
            return True

        async def names(self, ids: Any) -> dict[str, str]:
            return {}

        async def resolve_enis(self, ids: Any) -> dict[str, Any]:
            return {}

        async def resolve_ips(self, ips: Any, **kw: Any) -> dict[Any, Any]:
            return {}

    n = nm.Names(OnButEmpty(), 0.3)
    assert await n.names(["vpc-1"]) == {} and await n.resolve_enis(["eni-0aaaaaaaaaaaaaaaa"]) == {}
    assert n.state == "inventory"
