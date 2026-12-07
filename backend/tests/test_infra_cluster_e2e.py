"""[infra-S4] S4-Q1 — backend end to end of a Windows failover cluster against the multi-node
WS-Man simulator (tests/sim/winrm/cluster, S4-Q0; plan S4-Q1; architecture § IT.9; data-model /
api.md § [infra-S4]; the S4 "Runtime rules").

The real collector, writer, API and database (both DB modes); the cluster simulator's three nodes
(`QA-CL-N1`…`N3` on their own 127.0.0.x addresses, one port pair / CA for all), the account
`cluster_read` unless a step says otherwise, Basic over HTTPS with the test CA:

1. bind via a seed node (dry run through the seed only: the cluster block, nodes matched by name,
   nothing stored; then for real with a bind-time node choice) → the first collection runs through
   the seed; the choice is applied after it: the existing node devices linked, the missing one
   created (in the chosen group, with `windows_server` and its defaults) → `member_of` relations,
   `created_nodes`;
2. sets, rollups and forecast: nodes, roles (VM role counted, not a sensor), resources, networks,
   interfaces, disks (`used_pct`, `days_to_full` over simulated days), the cluster service per
   node; the quorum sensor;
3. a role failover → "role moved" (`track: OwnerNode`) event;
4. the collection node down (refused, its open connections dropped) → the same pass moves to
   the next usable node at step `connect` / class refused|unreachable (1319eef); the failed node
   is in `node_failures` and not asked inside its retry time; past it the order comes back;
   the nodes set shows it down;
5. a node blocked by its own privilege state (excess: full cluster access in the descriptor)
   never serves the cluster — neither the ordinary queries nor its `each_node` queries — and
   serves once its risk is accepted;
6. cluster events from every node's System log as vendor events with the node as subject, the
   per-node cursors (`cluster_events@<node id>`) across a collector restart (nothing counted
   twice);
7. a node evicted (kept, marked, announced once) / a node added (announced once, not created);
8. unbind: `devices=delete` deletes only the node the cluster created; the linked ones stay.

At every step: **no request to the cluster's own host** (the simulator's violation listener on
the cluster device's address stays empty) and only read operations reached the nodes.
"""

# ruff: noqa: E501  (flow steps read best one assertion per line)
from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Iterator
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest

from netmon.runtime import Runtime
from tests.conftest import make_device, requires_db
from tests.conftest_winrm import WinrmCluster
from tests.test_infra_vmware_e2e import q, scalar
from tests.test_infra_windows_e2e import (
    SecretGuard,
    WinLab,
    assert_no_secret,
    assert_read_only,
    bind,
    collection,
    sensors,
)

pytestmark = [requires_db]
TPL = "windows_failover_cluster"


@pytest.fixture
async def servers(rt: Runtime, admin: httpx.AsyncClient) -> AsyncIterator[httpx.AsyncClient]:
    await admin.put(
        "/api/settings", json={"feature_audit_enabled": True, "alert_grouping_enabled": False}
    )
    rt.features.values["infra_servers"] = True
    # the bind-time node choice is applied once per binding id and process
    # (`servers.cluster._checked`): the test runtime outlives a test, binding ids do not
    rt._cluster_pending_checked = set()
    try:
        yield admin
    finally:
        rt.features.values.pop("infra_servers", None)


@pytest.fixture
def guard() -> Iterator[SecretGuard]:
    """Log records collected (test_infra_windows_e2e's `guard`)."""
    import logging

    h = SecretGuard()
    root = logging.getLogger()
    old = root.level
    root.addHandler(h)
    root.setLevel(logging.DEBUG)
    try:
        yield h
    finally:
        root.removeHandler(h)
        root.setLevel(old)


@pytest.fixture
async def lab(rt: Runtime, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[WinLab]:
    lb = WinLab(rt, monkeypatch)
    await lb.start()
    try:
        yield lb
    finally:
        await lb.end()


def cred(cl: WinrmCluster, profile: str = "cluster_read") -> dict[str, Any]:
    return {"auth": "basic", "username": cl.username(profile), "password": cl.password,
            "port": cl.https_port, "verify_tls": True, "ca_pem": cl.ca_pem}  # fmt: skip


@dataclass
class Clu:
    cl: WinrmCluster
    bid: int
    clu: int  # the cluster device
    group: int  # the group created nodes go to (its winrm credential)
    nodes: dict[str, int] = field(default_factory=dict)  # node name -> device id

    def ok(self) -> None:
        """No request to the cluster's own host; only read operations on the nodes."""
        assert self.cl.violations() == [], self.cl.violations()
        assert_read_only(*self.cl.nodes)


async def _node_device(admin: httpx.AsyncClient, cl: WinrmCluster, name: str, profile: str) -> int:
    n = cl.node(name)
    d = await make_device(admin, name=name, host=n.host, infra_kind="server")
    r = await admin.put(
        f"/api/devices/{d['id']}/node-credentials/winrm", json={"credentials": cred(cl, profile)}
    )
    assert r.status_code == 200, r.text
    await bind(admin, int(d["id"]))  # windows_server: the node's own jobs (privilege check)
    return int(d["id"])


async def source(admin: httpx.AsyncClient, bid: int) -> dict[str, Any]:
    r = await admin.get(f"/api/infra/clusters/{bid}")
    assert r.status_code == 200, r.text
    return dict(r.json())


async def setup(
    rt: Runtime,
    admin: httpx.AsyncClient,
    lab: WinLab,
    cl: WinrmCluster,
    *,
    n2_profile: str = "cluster_read",
) -> Clu:
    """Step 1: N1 and N2 exist as server devices (N2 with `n2_profile`), N3 does not; the cluster
    device (host = the cluster's own address); dry run through N1; bind with a node choice; the
    first collection; N3 created and its host pointed at its node (the DNS name the product
    derives does not resolve in the lab)."""
    r = await admin.post("/api/groups", json={"name": "qa-cluster-nodes", "parent_id": None})
    assert r.status_code == 201, r.text
    group = int(r.json()["id"])
    r = await admin.put(
        f"/api/groups/{group}/node-credentials/winrm", json={"credentials": cred(cl)}
    )
    assert r.status_code == 200, r.text
    n1 = await _node_device(admin, cl, "QA-CL-N1", "cluster_read")
    n2 = await _node_device(admin, cl, "QA-CL-N2", n2_profile)
    clu = int((await make_device(admin, name=cl.name, host=cl.address, infra_kind="service"))["id"])
    dry = await bind(admin, clu, TPL, dry_run=True, cluster={"seed_device_id": n1})
    block = dry["cluster"]
    assert block["seed_device_id"] == n1 and block["about_error"] is None, block
    assert block["about"]["name"] == cl.name and block["about"]["node_count"] == 3, block
    # MSCluster_Cluster is denied to the read-only account (owner finding 1): the name is the
    # cluster device's, the quorum type comes from the witness resource, no FQDN / level
    assert (block["about"]["fqdn"], block["about"]["functional_level"]) == (None, None), block
    assert block["about"]["quorum_type"] == "File Share Witness", block
    assert {qq["id"]: qq["status"] for qq in dry["queries"]}["cluster"] == "denied"
    assert any("MSCluster_Cluster" in w for w in dry["warnings"]), dry["warnings"]
    props = {
        i["name"]: (i["proposed"], (i["match"] or {}).get("device_id")) for i in block["nodes"]
    }
    assert props == {
        "QA-CL-N1": ("link", n1),
        "QA-CL-N2": ("link", n2),
        "QA-CL-N3": ("create", None),
    }, props
    assert not await q(rt, "SELECT 1 FROM template_bindings WHERE device_id = :d", d=clu)
    b = await bind(
        admin,
        clu,
        TPL,
        cluster={
            "seed_device_id": n1,
            "nodes": {"group_id": group, "templates": ["windows_server"]},
        },
    )
    c = Clu(cl, int(b["id"]), clu, group, {"QA-CL-N1": n1, "QA-CL-N2": n2})
    await lab.cycle()
    rows = await q(rt, "SELECT id, host, group_id FROM devices WHERE name = 'QA-CL-N3'")
    assert len(rows) == 1, (
        "the bind-time choice creates the missing node after the first collection"
    )
    n3 = int(rows[0].id)
    # no cluster FQDN (MSCluster_Cluster denied) and the seed and the cluster device were added by
    # address: no DNS suffix to give the created node
    assert rows[0].group_id == group and rows[0].host == "QA-CL-N3", rows[0]
    r = await admin.patch(f"/api/devices/{n3}", json={"host": cl.node("QA-CL-N3").host})
    assert r.status_code == 200, r.text
    c.nodes["QA-CL-N3"] = n3
    # the instance sets take new keys at their sync interval (3600 s), not at every collection:
    # the first sync saw one member (the seed) for the per-node sets
    lab.days(0.05)
    c.ok()
    return c


def ch(sens: dict[str, Any], name: str, key: str = "count") -> Any:
    assert name in sens, (name, sorted(sens))
    return (sens[name].ch or {}).get(key)


def classes_asked(node: Any) -> set[str]:
    return {e.get("class") for e in node.log() if e.get("op") == "enumerate" and e.get("class")}


def cluster_reads(node: Any) -> list[str]:
    """What the cluster pass asked a node (not its own windows_server / privilege calls): the
    root/MSCluster template reads (the privilege check's descriptor read excluded) and the
    FailoverClustering System-log read (each_node; the ClusSvc read is not told apart from the
    node's own `cluster_probe`)."""
    out = []
    for e in node.log():
        wql = e.get("wql") or ""
        if e.get("op") != "enumerate":
            continue
        if (
            "MSCluster" in (e.get("resource_uri") or "") and "Security" not in wql
        ) or "FailoverClustering" in wql:
            out.append(wql)
    return out


# ------------------------------------------------------------------ 1-3
async def test_bind_nodes_sets_rollups_forecast_failover(
    rt: Runtime,
    servers: httpx.AsyncClient,
    lab: WinLab,
    winrm_cluster_sim: WinrmCluster,
    guard: SecretGuard,
) -> None:
    admin, cl = servers, winrm_cluster_sim
    c = await setup(rt, admin, lab, cl)
    n1, n2, n3 = (c.nodes[f"QA-CL-N{i}"] for i in (1, 2, 3))
    # 1. relations, created nodes, the created node's own binding
    rel = await q(
        rt,
        "SELECT from_device_id, binding_id FROM infra_relations WHERE kind = 'member_of' AND to_device_id = :c AND source = 'winrm'",
        c=c.clu,
    )
    assert {r.from_device_id for r in rel} == {n1, n2, n3} and {r.binding_id for r in rel} == {
        c.bid
    }
    src_row = (await q(rt, "SELECT * FROM infra_cluster_sources WHERE binding_id = :b", b=c.bid))[0]
    assert src_row.created_nodes == [n3] and src_row.pending_nodes is None, src_row
    assert await q(
        rt,
        "SELECT 1 FROM template_bindings WHERE device_id = :d AND template_id = 'windows_server'",
        d=n3,
    )
    assert await q(rt, "SELECT 1 FROM audit_log WHERE action = 'infra_cluster.nodes_confirm'")
    await lab.cycle()
    src = await source(admin, c.bid)
    assert src["collection_device"] == {"id": n1, "name": "QA-CL-N1"}, src
    # MSCluster_Cluster denied to the read-only account: no cluster name / FQDN / level read; the
    # quorum type from the witness resource; the card names the cluster by its device
    assert src["cluster"] == {"name": None, "fqdn": None, "functional_level": None,
                              "quorum_type": "File Share Witness"}, src  # fmt: skip
    assert src["device_name"] == cl.name and src["node_failures"] == [], src
    assert {i["name"]: (i["device_id"], i["state"]) for i in src["nodes"]} == {
        "QA-CL-N1": (n1, "up"), "QA-CL-N2": (n2, "up"), "QA-CL-N3": (n3, "up")}, src["nodes"]  # fmt: skip
    # every node was asked its own each_node queries; only the collection node the cluster's
    assert all(cluster_reads(cl.node(f"QA-CL-N{i}")) for i in (1, 2, 3))
    assert "MSCluster_Node" in classes_asked(cl.node("QA-CL-N1"))
    assert "MSCluster_Node" not in classes_asked(cl.node("QA-CL-N2")) | classes_asked(
        cl.node("QA-CL-N3")
    )

    # 2. sets and rollups
    sens = await sensors(rt, c.clu)
    assert all(sens[f"Node QA-CL-N{i}"].status == "up" for i in (1, 2, 3)), {
        k: v.status for k, v in sens.items()
    }
    assert (
        "Role QA-SQL01" in sens and "Role QA-FS01" in sens and "Role QA-VM01" not in sens
    )  # VM roles: rollup only
    assert not any(
        k in sens for k in ("Role Cluster Group", "Role Available Storage")
    )  # core groups
    assert (
        ch(sens, "Nodes not up") == 0
        and ch(sens, "Roles failed") == 0
        and ch(sens, "Virtual machine roles failed") == 0
    )
    assert (
        ch(sens, "Cluster networks not up") == 0
    )  # the down network has Role 0 (not used by the cluster)
    assert ch(sens, "Cluster network interfaces failed") == 0 and ch(sens, "Resources failed") == 0
    assert ch(sens, "Quorum witness not online") == 0 and ch(sens, "Cluster service stopped") == 0
    assert ch(sens, "Cluster quorum", "readable") == 3 and sens["Cluster quorum"].status == "up"
    assert ch(sens, "Cluster quorum", "node_votes") == 3
    assert ch(sens, "Cluster quorum", "configured_votes") == 3
    assert sens["Cluster disk C:\\ClusterStorage\\Volume2"].status == "warning"  # 91 % used
    svc = await q(
        rt,
        "SELECT i.key FROM infra_instances i JOIN infra_instance_sets s ON s.id = i.set_id WHERE s.binding_id = :b AND s.set_key = 'cluster_services'",
        b=c.bid,
    )
    assert sorted(r.key for r in svc) == ["QA-CL-N1", "QA-CL-N2", "QA-CL-N3"]
    # the cluster service stopped on one node
    cl.scenario("clussvc", node="QA-CL-N3", svc_state="Stopped")
    await lab.cycle()
    sens = await sensors(rt, c.clu)
    assert (
        ch(sens, "Cluster service stopped") == 1
        and sens["Cluster service stopped"].status == "down"
    )
    cl.scenario("clussvc", node="QA-CL-N3", svc_state="Running")

    # forecast: CSV1 losing one percent a day
    total, free = 2048 * 1024, 1536 * 1024
    step = total // 100
    for day in range(6):
        cl.scenario(
            "set_instances",
            cls="MSCluster_DiskPartition",
            match={"Path": "C:\\ClusterStorage\\Volume1"},
            values={"FreeSpace": free - day * step},
        )
        await lab.cycle()
        lab.days(1)
    d1 = (await sensors(rt, c.clu))["Cluster disk C:\\ClusterStorage\\Volume1"]
    left = (free - 5 * step) / step
    assert d1.ch["days_to_full"] is not None and abs(d1.ch["days_to_full"] - left) <= 2, (
        d1.ch,
        left,
    )

    # 3. a role failover → "role moved" event; a failed resource, the witness lost
    cl.failover("QA-SQL01", to="QA-CL-N2")
    await lab.cycle(2)  # a tracked attribute is written once a second collection confirms it
    moved = await q(
        rt,
        "SELECT message FROM events WHERE device_id = :d AND message LIKE '%OwnerNode%'",
        d=c.clu,
    )
    assert [m.message for m in moved] == ["QA-SQL01: OwnerNode QA-CL-N1 → QA-CL-N2"], moved
    cl.scenario("fail_resource", resource="QA-FS01 File Server")
    cl.scenario("lose_witness")
    await lab.cycle()
    sens = await sensors(rt, c.clu)
    assert (
        ch(sens, "Resources failed") == 2 and sens["Resources failed"].status == "down"
    )  # the resource and the witness
    assert (
        ch(sens, "Quorum witness not online") == 1
        and sens["Quorum witness not online"].status == "down"
    )
    assert ch(sens, "Roles failed") == 1 and sens["Role QA-FS01"].status == "down"
    assert sens["Cluster quorum"].status == "up"  # the witness is its own rollup
    c.ok()
    await assert_no_secret(rt, guard, cl.password)


# ------------------------------------------------------------------ 4-6
async def test_blocked_node_never_serves_and_cluster_events(
    rt: Runtime, servers: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch,
    winrm_cluster_sim_factory: Callable[..., WinrmCluster], guard: SecretGuard,
) -> None:  # fmt: skip
    admin = servers
    cl = winrm_cluster_sim_factory(n=3, full_ace=True)  # N2's account has full cluster access
    lab = WinLab(rt, monkeypatch)
    await lab.start()
    try:
        c = await setup(rt, admin, lab, cl, n2_profile="cluster_full")
        n1, n2, n3 = (c.nodes[f"QA-CL-N{i}"] for i in (1, 2, 3))
        await lab.cycle()
        # 5. N2 is blocked by its own privilege check (full cluster access) and never serves
        host2 = (await admin.get(f"/api/infra/servers/{n2}")).json()
        assert host2["privileges"]["state"] == "excess", host2["privileges"]
        assert "cluster full access" in [e["privilege"] for e in host2["privileges"]["excess"]]
        assert (await collection(rt, n2)).state == "blocked"
        for n in cl.nodes:
            n.clear_log()
        await lab.cycle()
        assert cluster_reads(cl.node("QA-CL-N2")) == [], cluster_reads(cl.node("QA-CL-N2"))
        assert cluster_reads(cl.node("QA-CL-N1")) and cluster_reads(cl.node("QA-CL-N3"))
        src = await source(admin, c.bid)
        items = {i["name"]: i for i in src["nodes"]}
        assert (
            items["QA-CL-N2"]["collecting"] is False
            and items["QA-CL-N2"]["privilege_state"] == "excess"
        ), items
        assert src["collection_device"]["id"] == n1
        c.ok()

        # 5. accepting N2's risk lets it serve
        host2 = (await admin.get(f"/api/infra/servers/{n2}")).json()
        r = await admin.post(
            f"/api/infra/servers/{n2}/privileges/accept",
            json={"digest": host2["privileges"]["digest"], "confirm": "accept_risk"},
        )
        assert r.status_code == 200, r.text
        cl.node("QA-CL-N2").clear_log()
        # the node's own job clears its blocked state; the cluster pass then takes it again
        await lab.cycle(2)
        assert (await collection(rt, n2)).state == "ok"
        assert cluster_reads(cl.node("QA-CL-N2")), "an accepted node serves its each_node queries"
        c.ok()

        # 6. cluster events from every node, the node as subject, per-node cursors
        before = len(
            await q(
                rt,
                "SELECT 1 FROM events WHERE device_id = :d AND kind = 'infra_vendor_event'",
                d=c.clu,
            )
        )
        cl.scenario(
            "add_event", node="QA-CL-N1", etype=1, code=1069, message="QA resource failed on N1"
        )
        cl.scenario(
            "add_event",
            node="QA-CL-N2",
            etype=2,
            code=1126,
            message="QA interface unreachable on N2",
        )
        cl.scenario(
            "add_event", node="QA-CL-N3", etype=1, code=1177, message="QA quorum lost on N3"
        )
        await lab.cycle()
        vend = await q(
            rt,
            "SELECT id, message FROM events WHERE device_id = :d AND kind = 'infra_vendor_event' ORDER BY id",
            d=c.clu,
        )
        new = vend[before:]
        assert len(new) == 3, new
        r = await admin.get(
            "/api/events", params={"device_id": c.clu, "kind": "infra_vendor_event", "limit": 200}
        )
        assert r.status_code == 200, r.text
        items = [i for i in r.json()["items"] if i["id"] in {v.id for v in new}]
        got = {(i["vendor"]["subject"], i["vendor"]["name"], i["vendor"]["level"]) for i in items}
        assert got == {("QA-CL-N1", "1069", "critical"), ("QA-CL-N2", "1126", "warning"),
                       ("QA-CL-N3", "1177", "critical")}, items  # fmt: skip
        assert all(i["vendor"]["source"] == "Microsoft-Windows-FailoverClustering" for i in items)
        assert all(i["message"].startswith("Cluster ") for i in items), items
        cur = await q(
            rt,
            "SELECT query_id FROM infra_query_cursors WHERE binding_id = :b AND query_id LIKE 'cluster_events@%'",
            b=c.bid,
        )
        assert {r.query_id for r in cur} == {f"cluster_events@{n}" for n in (n1, n2, n3)}, cur
    finally:
        await lab.end()
    # a collector restart: the per-node cursors go on, nothing counted twice
    lab = WinLab(rt, monkeypatch)
    await lab.start()
    try:
        await lab.cycle()
        vend2 = await q(
            rt,
            "SELECT id FROM events WHERE device_id = :d AND kind = 'infra_vendor_event'",
            d=c.clu,
        )
        assert len(vend2) == len(vend), (len(vend2), len(vend))
        cl.scenario(
            "add_event", node="QA-CL-N2", etype=1, code=1069, message="QA after the restart"
        )
        await lab.cycle()
        vend3 = await q(
            rt,
            "SELECT id FROM events WHERE device_id = :d AND kind = 'infra_vendor_event'",
            d=c.clu,
        )
        assert len(vend3) == len(vend) + 1
    finally:
        await lab.end()
    c.ok()
    await assert_no_secret(rt, guard, cl.password)


# ------------------------------------------------------------------ 7-8
async def test_evicted_and_added_nodes_and_unbind(
    rt: Runtime, servers: httpx.AsyncClient, lab: WinLab, winrm_cluster_sim: WinrmCluster
) -> None:
    admin, cl = servers, winrm_cluster_sim
    c = await setup(rt, admin, lab, cl)
    n1, n2, n3 = (c.nodes[f"QA-CL-N{i}"] for i in (1, 2, 3))
    await lab.cycle()
    # 7. evicted: kept, marked, announced once
    cl.scenario("evict", node="QA-CL-N3")
    lab.days(0.05)  # a set sync is due: the missing key is marked
    await lab.cycle(2)
    src = await source(admin, c.bid)
    assert src["evicted_with_device"] == 1, src
    assert await q(
        rt,
        "SELECT 1 FROM infra_relations WHERE from_device_id = :n AND to_device_id = :c AND kind = 'member_of'",
        n=n3,
        c=c.clu,
    )
    assert (
        len(await q(rt, "SELECT 1 FROM audit_log WHERE action = 'infra_cluster.node_evicted'")) == 1
    )
    assert (
        await scalar(rt, "SELECT count(*) FROM devices WHERE id = :d AND enabled", d=n3) == 1
    )  # never paused / deleted by itself
    # added: announced once, nothing created
    cl.scenario("add_node", name="QA-CL-N4")
    lab.days(0.05)  # a set sync is due: the new key is taken
    await lab.cycle(2)
    src = await source(admin, c.bid)
    assert src["new_nodes"] == 1, src
    assert (
        len(await q(rt, "SELECT 1 FROM audit_log WHERE action = 'infra_cluster.node_added'")) == 1
    )
    assert (
        len(
            await q(
                rt, "SELECT 1 FROM events WHERE kind = 'infra_sync' AND message LIKE '%QA-CL-N4%'"
            )
        )
        == 1
    )
    assert not await q(rt, "SELECT 1 FROM devices WHERE name = 'QA-CL-N4'")
    c.ok()
    # 8. unbind: devices=delete deletes only the node the cluster created; linked ones stay
    r = await admin.request("DELETE", f"/api/bindings/{c.bid}", params={"sensors": "delete"})
    assert r.status_code == 422 and r.json()["error"]["details"][0]["loc"] == [
        "query",
        "devices",
    ], r.text
    r = await admin.request(
        "DELETE", f"/api/bindings/{c.bid}", params={"sensors": "delete", "devices": "delete"}
    )
    assert r.status_code == 204, r.text
    left = {
        r.id for r in await q(rt, "SELECT id FROM devices WHERE id = ANY(:ids)", ids=[n1, n2, n3])
    }
    assert left == {n1, n2}, left
    assert not await q(
        rt, "SELECT 1 FROM infra_relations WHERE to_device_id = :c AND kind = 'member_of'", c=c.clu
    )
    assert not await q(rt, "SELECT 1 FROM infra_cluster_sources WHERE binding_id = :b", b=c.bid)
    c.ok()


# ------------------------------------------------------------------ 4
async def test_collection_node_down_moves_to_the_next_node(
    rt: Runtime, servers: httpx.AsyncClient, lab: WinLab,
    winrm_cluster_sim_factory: Callable[..., WinrmCluster],
) -> None:  # fmt: skip
    admin = servers
    cl = winrm_cluster_sim_factory(n=3, full_ace=True)  # N2's account has full cluster access
    c = await setup(rt, admin, lab, cl, n2_profile="cluster_full")
    n1, n3 = c.nodes["QA-CL-N1"], c.nodes["QA-CL-N3"]
    await lab.cycle()
    assert (await source(admin, c.bid))["collection_device"]["id"] == n1
    # a long retry time, set before the failure (the node's retry clock is taken when it fails)
    r = await admin.put("/api/settings", json={"infra_cluster_node_retry_s": 86400})
    assert r.status_code == 200, r.text
    await lab.c.load_settings()
    # 4. the collection node down → the same pass moves on (N2 blocked: to N3)
    cl.node_down("QA-CL-N1")
    await lab.cycle()
    src = await source(admin, c.bid)
    assert src["collection_device"] == {"id": n3, "name": "QA-CL-N3"}, src
    fails = {f["device_id"]: f for f in src["node_failures"]}
    assert set(fails) == {n1}, src["node_failures"]
    assert fails[n1]["step"] == "connect" and fails[n1]["class"] in (
        "refused",
        "unreachable",
    ), fails  # lead item 3
    sens = await sensors(rt, c.clu)
    assert sens["Node QA-CL-N1"].status == "down" and ch(sens, "Nodes not up") == 1
    assert ch(sens, "Cluster events", "errors") >= 1  # 1135 on the up nodes
    coll = await collection(rt, c.clu)
    assert coll is not None and coll.state in ("ok", "partial"), coll
    # inside the retry time the failed node is not tried: back up, it still does not serve;
    # N3 failing too leaves no usable node (N2 blocked): the pass fails naming both
    cl.node_down("QA-CL-N3")
    cl.node_up("QA-CL-N1")
    cl.node("QA-CL-N1").clear_log()
    await lab.cycle()
    src = await source(admin, c.bid)
    assert {f["device_id"] for f in src["node_failures"]} == {n1, n3}, src["node_failures"]
    assert cluster_reads(cl.node("QA-CL-N1")) == [], "N1 is inside its retry time"
    # past the retry time (the collector's clock): tried again at its place, the order is back
    cl.node_up("QA-CL-N3")
    lab.now[0] += 86400
    await lab.cycle()
    src = await source(admin, c.bid)
    assert src["collection_device"]["id"] == n1 and src["node_failures"] == [], src
    c.ok()
