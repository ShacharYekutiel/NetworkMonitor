"""[infra-S4] S4-06 cluster nodes ↔ devices (architecture § IT.9.4): the preview from the stored
`nodes` set (nothing created; S1 matching, ambiguous never linked), confirm (create / link /
skip, relations `member_of` source `winrm`, node order, created devices remembered; override
checks), the bind-time choice applied once after a cluster write, a new node → one `infra_sync`
event and nothing created, an evicted node → kept and announced once, unlink deletes only the
relation, and the unbind plan touching only created devices."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.api.errors import ApiError
from netmon.infra.servers import cluster as nodes_svc
from tests.conftest import default_group_id, make_device, requires_db

pytestmark = requires_db


@pytest.fixture
async def servers(rt: Any, admin: httpx.AsyncClient) -> Any:
    await admin.put("/api/settings", json={"feature_audit_enabled": True})
    rt.features.values["infra_servers"] = True
    try:
        yield admin
    finally:
        rt.features.values.pop("infra_servers", None)


async def _q(rt: Any, sql: str, **p: Any) -> list[Any]:
    async with rt.sessionmaker() as s:
        return list((await s.execute(text(sql), p)).all())


async def _set_nodes(rt: Any, bid: int, cluster: int, nodes: dict[str, bool]) -> None:
    """The stored `nodes` set (as the set sync writes it): name -> present."""
    now = datetime.now(UTC)
    async with rt.sessionmaker() as s:
        sid = (
            await s.execute(
                text("INSERT INTO infra_instance_sets (binding_id, device_id, set_key, "
                     "max_instances, missing_policy) VALUES (:b, :d, 'nodes', 64, 'alert') "
                     "ON CONFLICT (binding_id, set_key) DO UPDATE SET max_instances = 64 "
                     "RETURNING id"),
                {"b": bid, "d": cluster},
            )
        ).scalar_one()  # fmt: skip
        for name, present in nodes.items():
            await s.execute(
                text("INSERT INTO infra_instances (set_id, key, label, attributes, present, "
                     "first_seen, last_seen) VALUES (:s, :k, :k, CAST(:a AS jsonb), :p, :t, :t) "
                     "ON CONFLICT (set_id, key) DO UPDATE SET present = EXCLUDED.present"),
                {"s": sid, "k": name, "a": json.dumps({"State": "0" if present else "1"}),
                 "p": present, "t": now},
            )  # fmt: skip
        await s.commit()


async def _cluster(rt: Any, admin: httpx.AsyncClient, host: str = "clu.example.test") -> tuple:
    clu = await make_device(admin, name="clu", host=host, infra_kind="service")
    seed = await make_device(admin, name="seed-srv", host="192.0.2.140", infra_kind="server")
    r = await admin.post(f"/api/devices/{clu['id']}/bindings",
                         json={"template_id": "windows_failover_cluster",
                               "cluster": {"seed_device_id": seed["id"]}})  # fmt: skip
    assert r.status_code == 201, r.text
    bid = int(r.json()["id"])
    async with rt.sessionmaker() as s:
        await s.execute(
            text("INSERT INTO infra_cluster_sources (binding_id, cluster_fqdn) VALUES (:b, :f) "
                 "ON CONFLICT (binding_id) DO UPDATE SET cluster_fqdn = EXCLUDED.cluster_fqdn"),
            {"b": bid, "f": host},
        )  # fmt: skip
        await s.commit()
    clu["seed"] = seed["id"]
    return clu, bid


async def _devices(rt: Any) -> int:
    async with rt.sessionmaker() as s:
        return int((await s.execute(text("SELECT count(*) FROM devices"))).scalar_one())


async def _source(rt: Any, bid: int) -> Any:
    async with rt.sessionmaker() as s:
        return (
            await s.execute(text("SELECT * FROM infra_cluster_sources WHERE binding_id = :b"),
                            {"b": bid})
        ).one()  # fmt: skip


async def _members(rt: Any, bid: int) -> dict[int, str]:
    async with rt.sessionmaker() as s:
        return await nodes_svc.members(s, bid)


async def test_preview_confirm_notices_unlink(rt: Any, servers: httpx.AsyncClient) -> None:
    admin = servers
    clu, bid = await _cluster(rt, admin)
    n1 = await make_device(admin, name="NODE1", host="192.0.2.131", infra_kind="server")
    await make_device(admin, name="node2", host="192.0.2.132")
    await make_device(admin, name="node2.other.test", host="192.0.2.133")  # two matches
    await _set_nodes(rt, bid, clu["id"], {"node1": True, "node2": True, "node3": True,
                                          "node4": False})  # fmt: skip
    before = await _devices(rt)
    async with rt.sessionmaker() as s:
        items = {i.name: i for i in await nodes_svc.preview(s, bid)}
    assert await _devices(rt) == before  # a preview creates nothing
    assert items["node1"].proposed == "link" and items["node1"].match["device_id"] == n1["id"]  # type: ignore[index]
    assert (items["node2"].proposed, items["node2"].ambiguous) == ("skip", True)
    assert items["node3"].proposed == "create" and items["node3"].state == "up"
    assert (items["node4"].proposed, items["node4"].state) == ("skip", "down")
    gid = await default_group_id(admin)
    # an ambiguous node never links, an unknown node is refused
    for over in ({"node2": "link"}, {"nodeX": "create"}, {"node1": "remove"}):
        with pytest.raises(ApiError) as e:
            await nodes_svc.confirm(rt.sessionmaker, rt, bid, group_id=gid, overrides=over)
        name = next(iter(over))
        assert e.value.status == 422 and e.value.details[0]["loc"] == ["body", "overrides", name]
    assert await _devices(rt) == before
    res = await nodes_svc.confirm(rt.sessionmaker, rt, bid, group_id=gid)
    assert res.linked == [n1["id"]] and len(res.created) == 1 and res.skipped == 2
    created = res.created[0]
    async with rt.sessionmaker() as s:
        dev = (await s.execute(text("SELECT name, host, infra_kind FROM devices WHERE id = :d"),
                               {"d": created})).one()  # fmt: skip
    assert tuple(dev) == ("node3", "node3.example.test", "server")
    assert await _members(rt, bid) == {n1["id"]: "NODE1", created: "node3"}
    src = await _source(rt, bid)
    seed = clu["seed"]  # the bind's seed starts the order
    assert src.node_order == [seed, n1["id"], created] and src.created_nodes == [created]
    assert src.nodes_confirmed_at is not None
    rows = await _q(rt, "SELECT action FROM audit_log WHERE action LIKE 'infra_cluster.%'")
    assert [r.action for r in rows] == ["infra_cluster.nodes_confirm"]
    # repeatable: nothing new
    res = await nodes_svc.confirm(rt.sessionmaker, rt, bid, group_id=gid)
    assert (res.created, res.linked) == ([], [])
    assert (await _source(rt, bid)).node_order == [seed, n1["id"], created]
    # a new node: one infra_sync event, nothing created; announced once
    await _set_nodes(rt, bid, clu["id"], {"node5": True})
    n_dev = await _devices(rt)
    assert await nodes_svc.notices(rt, bid) == (["node2", "node5"], [])
    assert await nodes_svc.notices(rt, bid) == ([], [])
    assert await _devices(rt) == n_dev
    evs = await _q(rt, "SELECT message FROM events WHERE kind = 'infra_sync' AND device_id = :d",
                   d=clu["id"])  # fmt: skip
    assert len(evs) == 1 and "node5" in evs[0].message
    # an evicted node: kept (relation and device), announced once
    await _set_nodes(rt, bid, clu["id"], {"node1": False})
    assert await nodes_svc.notices(rt, bid) == ([], ["node1"])
    assert await nodes_svc.notices(rt, bid) == ([], [])
    assert n1["id"] in await _members(rt, bid)
    rows = await _q(
        rt,
        "SELECT action FROM audit_log WHERE action IN "
        "('infra_cluster.node_added', 'infra_cluster.node_evicted') ORDER BY id",
    )
    acts = [r.action for r in rows]
    assert acts == ["infra_cluster.node_added", "infra_cluster.node_added",
                    "infra_cluster.node_evicted"]  # fmt: skip
    # the unbind plan: only the created device; unlink deletes only the relation
    async with rt.sessionmaker() as s:
        plan = await nodes_svc.unbind_plan(s, bid)
    assert (plan.created, plan.linked) == ([created], [n1["id"]])
    from netmon.services import audit

    async with rt.sessionmaker() as s:
        assert await nodes_svc.unlink(s, rt, bid, n1["id"], audit.AuditCtx.system(rt))
        assert not await nodes_svc.unlink(s, rt, bid, n1["id"], audit.AuditCtx.system(rt))
        await s.commit()
    assert n1["id"] not in await _members(rt, bid)
    assert (await _source(rt, bid)).node_order == [seed, created]
    assert len(await _q(rt, "SELECT 1 FROM devices WHERE id = :d", d=n1["id"])) == 1


async def test_pending_choice_applied_once_after_a_write(
    rt: Any, servers: httpx.AsyncClient
) -> None:
    admin = servers
    clu, bid = await _cluster(rt, admin, host="clu")  # no DNS suffix: host = the node name
    await _set_nodes(rt, bid, clu["id"], {"n-a": True, "n-b": True})
    gid = await default_group_id(admin)
    choice = {"group_id": gid, "templates": ["windows_server"], "overrides": {"n-b": "skip"},
              "actor": {"type": "user", "user_id": None, "name": "admin"}}  # fmt: skip
    async with rt.sessionmaker() as s:
        await s.execute(
            text("UPDATE infra_cluster_sources SET pending_nodes = CAST(:p AS jsonb) "
                 "WHERE binding_id = :b"),
            {"p": json.dumps(choice), "b": bid},
        )  # fmt: skip
        await s.commit()
    assert await nodes_svc.apply_pending(rt, bid) is True
    assert await nodes_svc.apply_pending(rt, bid) is False  # once
    mem = await _members(rt, bid)
    assert list(mem.values()) == ["n-a"]
    did = next(iter(mem))
    rows = await _q(rt, "SELECT template_id FROM template_bindings WHERE device_id = :d", d=did)
    assert [r.template_id for r in rows] == ["windows_server"]
    assert (await _source(rt, bid)).pending_nodes is None
    # the writer hook schedules it (and the notices) for cluster writes only
    from netmon.infra.collector import writer as fw
    from netmon.infra.collector.interface import CollectResult

    called: list[int] = []
    monkey = nodes_svc.after_write
    nodes_svc.after_write = lambda _rt, ids: called.extend(ids)  # type: ignore[assignment]
    try:
        at = datetime.now(UTC).isoformat()
        res = CollectResult("j", "winrm", clu["id"], at, at, "ok")
        await fw.apply_batch(rt, [fw.WriteItem(result=res, targets=[], cluster_binding=bid)])
        await fw.apply_batch(rt, [fw.WriteItem(result=res, targets=[])])
    finally:
        nodes_svc.after_write = monkey  # type: ignore[assignment]
    assert called == [bid]


def test_plan_nodes_pure() -> None:
    devices = [
        {"id": 1, "name": "a.example.test", "host": "h1"},
        {"id": 2, "name": "b", "host": "h2"},
    ]
    items = nodes_svc.plan_nodes([("A", "up", True), ("b", "paused", True), ("c", "up", True)],
                                 {2: "B"}, devices)  # fmt: skip
    by = {i.name: i for i in items}
    assert by["A"].proposed == "link" and by["A"].match == {"device_id": 1,
                                                            "device_name": "a.example.test",
                                                            "by": "name"}  # fmt: skip
    assert (by["b"].proposed, by["b"].device_id, by["b"].state) == ("existing", 2, "paused")
    assert by["c"].proposed == "create"
    assert nodes_svc.state_of("3") == "joining" and nodes_svc.state_of(None) == "unknown"
