"""[infra-S4] owner finding (RC day, §7): right after a `windows_failover_cluster` bind on an
Exchange DAG whose three nodes are existing Windows devices with their own WinRM credential, the
`each_node` fan-out reported "No node could collect the cluster (mni-exse01: no WinRM
credentials; aws-exse03: …; mni-exse02: …)" and the cluster's sensors went DOWN for ~4 minutes,
then recovered by themselves.

The rules these tests hold (collector/cluster.py, the module docstring):

1. a member node's credential is resolved **at job time**, every pass — never an earlier answer
   kept in the collector's credential cache (a credential saved by a path that does not notify the
   collector, e.g. a device moved into a group that has one, is used by the next pass);
2. a node job that failed for lack of a usable credential (`no_credentials`: none resolved, or the
   stored one could not be opened) is not a node failure: no `infra_cluster_node_retry_s` (300 s)
   wait, the node is asked again at the next pass;
3. every node unusable only for lack of a credential → the single-device failure (`auth` /
   `no_credentials`, never back-off), not a connect failure;
4. no member node to collect through (none linked yet, every one disabled) → nothing collected,
   the binding's sensors read unknown "no data yet", never down;
5. end to end against the cluster simulator (the owner's flow: three existing nodes with a WinRM
   connection profile, bound with `windows_server`, the cluster bound through a seed with the
   bind-time node choice): no pass reports "no WinRM credentials" and "Cluster service stopped"
   never reads down."""

# ruff: noqa: E501, SLF001  (flow steps read best one assertion per line; the collector's internals)
from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.infra.collector import cluster as cl
from netmon.infra.collector.interface import CollectError, CollectResult, QueryResult
from netmon.infra.collector.runtime import InfraCollector
from netmon.runtime import Runtime
from tests.conftest import make_device, requires_db
from tests.conftest_winrm import WinrmCluster
from tests.test_infra_cluster_collection import BID, CLUSTER, N1, N2, N3, Harness, _rows
from tests.test_infra_cluster_e2e import cred, lab, servers  # noqa: F401  (fixtures)
from tests.test_infra_vmware_e2e import q
from tests.test_infra_windows_e2e import WinLab, bind, sensors

TPL = "windows_failover_cluster"
OWNER_TEXT = "no WinRM credentials"  # the reason in the owner's message


def _no_cred(job: Any) -> CollectResult:
    return CollectResult(job.job_id, "winrm", job.device.id, "t", "t", "failed",
                         error=CollectError("auth", "no_credentials", "No WinRM credentials"))  # fmt: skip


# ---------------------------------------------------------------- 2, 3 (no database)
async def test_a_node_without_a_usable_credential_is_asked_again_next_pass(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Rule 2: before, the node waited `infra_cluster_node_retry_s` (300 s) as if it had failed,
    and every pass meanwhile read "failed recently; tried again later"."""
    h = Harness(monkeypatch)
    run = h.c.pool.run_job
    missing = {N1}

    async def run_job(job: Any, ctx: Any, opener: Any) -> CollectResult:
        if job.device.id in missing:
            h.jobs.append((job.device.id, [x.query_id for x in job.queries]))
            return _no_cred(job)
        return await run(job, ctx, opener)

    monkeypatch.setattr(h.c.pool, "run_job", run_job)
    res = await h.run()
    assert [d for d, _ in h.jobs][:2] == [N1, N2]  # moved on at once (same pass)
    assert res.outcome == "ok" and (BID, N1) not in h.c._node_retry
    missing.clear()  # the credential is usable now (e.g. just saved)
    h.now[0] += 60  # well inside the 300 s retry time
    res = await h.run()
    assert h.jobs[0] == (N1, ["cluster", "nodes", "cluster_events"]), h.jobs
    assert {r["node"] for r in _rows(res, "cluster_events")} == {"node1", "node2", "node3"}


async def test_every_node_without_a_credential_is_the_single_device_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Rule 3: none resolved (N1, N2) or not openable (N3's job) → `auth` / `no_credentials`."""
    h = Harness(monkeypatch)

    async def resolve(key: Any) -> Any:
        return None if key[0] in (N1, N2) else await real(key)

    real = h.c.resolve_credential
    monkeypatch.setattr(h.c, "resolve_credential", resolve)

    async def run_job(job: Any, ctx: Any, opener: Any) -> CollectResult:
        h.jobs.append((job.device.id, [x.query_id for x in job.queries]))
        return _no_cred(job)

    monkeypatch.setattr(h.c.pool, "run_job", run_job)
    res = await h.run()
    assert [d for d, _ in h.jobs] == [N3]  # no job without a credential
    assert res.outcome == "failed" and res.error is not None
    assert (res.error.step, res.error.cls) == ("auth", "no_credentials"), res.error
    msg = res.error.message
    assert msg.startswith("No node could collect the cluster (")
    assert f"node1: {OWNER_TEXT}" in msg and "node3: No WinRM credentials" in msg
    assert not res.auth_failed and not h.c._node_retry
    # one node really failing: the connect failure naming each node, as before
    h.down.add(N3)

    async def down(job: Any, ctx: Any, opener: Any) -> CollectResult:
        h.jobs.append((job.device.id, []))
        return CollectResult(job.job_id, "winrm", job.device.id, "t", "t", "failed",
                             error=CollectError("connect", "unreachable", "unreachable"))  # fmt: skip

    monkeypatch.setattr(h.c.pool, "run_job", down)
    res = await h.run()
    assert res.error is not None and res.error.cls == "all_nodes_failed"


def test_all_failed_kinds() -> None:
    plan = cl.ClusterPlan(BID, CLUSTER, [N1], {N1: "node1"})
    r = cl.all_failed(plan, [(N1, cl.NO_CREDENTIALS)], "t", "t", "", no_credentials=True)
    assert r.error is not None and (r.error.step, r.error.cls) == ("auth", "no_credentials")
    r = cl.all_failed(plan, [], "t", "t", "", no_credentials=True)  # nothing to name: as before
    assert r.error is not None and r.error.cls == "all_nodes_failed"
    ok = CollectResult("j", "winrm", N1, "t", "t", "ok", results=[QueryResult("x", BID, "ok")])
    assert not cl.lacks_credential(ok)
    assert cl.lacks_credential(
        CollectResult(
            "j", "winrm", N1, "t", "t", "failed", error=CollectError("auth", "no_credentials", "x")
        )
    )


# ---------------------------------------------------------------- 1, 4 (with the database)
@pytest.fixture
async def srv(rt: Any, admin: httpx.AsyncClient) -> Any:
    rt.features.values["infra_servers"] = True
    try:
        yield admin
    finally:
        rt.features.values.pop("infra_servers", None)


async def _cluster(rt: Any, admin: httpx.AsyncClient, nodes: list[int]) -> tuple[int, int]:
    """A cluster device bound through `nodes[0]`, the nodes linked, the variants chosen."""
    clu = int(
        (await make_device(admin, name="clu", host="clu.example.test", infra_kind="service"))["id"]
    )
    r = await admin.post(f"/api/devices/{clu}/bindings",
                         json={"template_id": TPL, "cluster": {"seed_device_id": nodes[0]}})  # fmt: skip
    assert r.status_code == 201, r.text
    bid = int(r.json()["id"])
    async with rt.sessionmaker() as s:
        for n in nodes:
            await s.execute(
                text("INSERT INTO infra_relations (from_device_id, kind, to_device_id, source, "
                     "binding_id) VALUES (:n, 'member_of', :c, 'winrm', :b) ON CONFLICT DO NOTHING"),
                {"n": n, "c": clu, "b": bid},
            )  # fmt: skip
        snap = (await s.execute(text("SELECT resolved FROM template_bindings WHERE id = :b"),
                                {"b": bid})).scalar_one()  # fmt: skip
        choice = {x["id"]: 0 for x in snap["queries"] if x.get("variants")}
        await s.execute(
            text("UPDATE template_bindings SET variant_choice = CAST(:v AS jsonb) WHERE id = :b"),
            {"v": json.dumps(choice), "b": bid},
        )
        await s.commit()
    return clu, bid


@requires_db
async def test_member_credential_is_resolved_at_job_time(
    rt: Any, srv: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rule 1: the collector's cache still says "no credential" for the nodes (resolved before
    the credential reached them: here a group that has one, the devices moved into it by a device
    edit, which does not notify the collector); the cluster pass uses the credential at once.
    Before: "No node could collect the cluster (n1: no WinRM credentials; …)" until the next plan
    reload."""
    admin = srv
    g = int(
        (await admin.post("/api/groups", json={"name": "winrm-nodes", "parent_id": None})).json()[
            "id"
        ]
    )
    r = await admin.put(f"/api/groups/{g}/node-credentials/winrm",
                        json={"credentials": {"auth": "basic", "username": "ro", "password": "pw"}})  # fmt: skip
    assert r.status_code == 200, r.text
    nodes = [
        int(
            (
                await make_device(
                    admin, name=f"n{i}", host=f"192.0.2.{130 + i}", infra_kind="server"
                )
            )["id"]
        )
        for i in (1, 2, 3)
    ]
    clu, bid = await _cluster(rt, admin, nodes)
    c = InfraCollector(rt)
    await c.reload()
    assert c.plan.clusters[clu].nodes == nodes
    for n in nodes:
        assert await c.resolve_credential((n, "winrm")) is None  # cached: no credential yet
        r = await admin.patch(f"/api/devices/{n}", json={"group_id": g})
        assert r.status_code == 200, r.text
    jobs: list[tuple[int, Any]] = []

    async def run_job(job: Any, ctx: Any, opener: Any) -> CollectResult:
        jobs.append((job.device.id, job.credential))
        res = [QueryResult(x.query_id, x.binding_id, "ok", rows=[]) for x in job.queries]
        return CollectResult(job.job_id, "winrm", job.device.id, "t", "t", "ok", results=res)

    monkeypatch.setattr(c.pool, "run_job", run_job)
    units = [u for u in c.plan.units.values() if u.binding_id == bid]
    res = await c._collect((clu, "winrm"), units)
    assert res.outcome == "ok", res.error
    assert sorted(d for d, _ in jobs) == sorted(nodes) and all(h is not None for _, h in jobs)
    assert jobs[0][0] == nodes[0]  # the seed serves


@requires_db
async def test_cluster_without_a_member_node_reads_no_data_yet(
    rt: Any, srv: httpx.AsyncClient
) -> None:
    """Rule 4: before, the binding was collected through no node: "No node could collect the
    cluster (no member node to collect through)", every sensor down (alert grouping)."""
    admin = srv
    seed = int(
        (await make_device(admin, name="seed", host="192.0.2.140", infra_kind="server"))["id"]
    )
    clu, bid = await _cluster(rt, admin, [seed])
    c = InfraCollector(rt)
    await c.reload()
    assert c.plan.clusters[clu].nodes == [seed]
    assert any(u.binding_id == bid for u in c.plan.units.values())
    r = await admin.patch(f"/api/devices/{seed}", json={"enabled": False})  # its only node
    assert r.status_code == 200, r.text
    await c.reload()
    assert clu not in c.plan.clusters
    assert not any(u.binding_id == bid for u in c.plan.units.values())  # nothing collected
    rows = await q(
        rt, "SELECT status, status_message, config FROM sensors WHERE device_id = :d", d=clu
    )
    mine = [x for x in rows if (x.config or {}).get("binding_id") == bid]
    assert mine and all(x.status == "unknown" for x in mine), [
        (x.status, x.status_message) for x in mine
    ]
    assert {x.status_message for x in mine} == {cl.NO_MEMBERS_MESSAGE}
    # the node back: collected again
    r = await admin.patch(f"/api/devices/{seed}", json={"enabled": True})
    assert r.status_code == 200, r.text
    await c.reload()
    assert c.plan.clusters[clu].nodes == [seed]
    assert any(u.binding_id == bid for u in c.plan.units.values())


# ---------------------------------------------------------------- 5 (the cluster simulator)
@requires_db
async def test_owner_flow_bind_with_existing_credentialed_nodes(
    rt: Runtime,
    servers: httpx.AsyncClient,  # noqa: F811
    lab: WinLab,  # noqa: F811
    winrm_cluster_sim: WinrmCluster,
) -> None:
    """The owner's flow on the simulator: QA-CL-N1…N3 exist (a WinRM connection profile
    assigned to each, `windows_server` bound), the cluster is bound through N1 with the bind-time
    node choice. Passes every 60 s of collector time (plan reloads as the runtime's): none reports
    "no WinRM credentials" and "Cluster service stopped" never reads down. Then N3 loses its
    profile and gets one through its group by a device edit (no collector notice, no plan reload
    in between): the next pass already asks N3."""
    admin, sim = servers, winrm_cluster_sim
    r = await admin.post("/api/connection-profiles",
                         json={"kind": "winrm", "name": "qa-inf-winrm", "credentials": cred(sim)})  # fmt: skip
    assert r.status_code == 201, r.text
    pid = int(r.json()["id"])
    ids: dict[str, int] = {}
    for name in ("QA-CL-N1", "QA-CL-N2", "QA-CL-N3"):
        d = await make_device(
            admin, name=name.lower(), host=sim.node(name).host, infra_kind="server"
        )
        r = await admin.put(
            f"/api/devices/{d['id']}/node-credentials/winrm", json={"profile_id": pid}
        )
        assert r.status_code == 200, r.text
        await bind(admin, int(d["id"]))
        ids[name] = int(d["id"])
    grp = int(
        (await admin.post("/api/groups", json={"name": "created-nodes", "parent_id": None})).json()[
            "id"
        ]
    )
    clu = int(
        (await make_device(admin, name=sim.name, host=sim.address, infra_kind="service"))["id"]
    )
    await lab.cycle()  # the nodes' own first collections
    c = lab.c
    put = c.writer.put
    passes: list[CollectResult] = []

    async def spy(item: Any) -> None:
        if item.result.device_id == clu:
            passes.append(item.result)
        await put(item)

    c.writer.put = spy  # type: ignore[method-assign]
    b = await bind(
        admin, clu, TPL, cluster={"seed_device_id": ids["QA-CL-N1"], "nodes": {"group_id": grp}}
    )
    bid = int(b["id"])

    async def step(seconds: float, reload: bool = True) -> None:
        await c.idle()
        lab.now[0] += seconds
        if reload:
            await c.reload()
        await c.run_due()
        await c.idle()
        await c.writer.flush()
        await rt.drain()

    seen: list[tuple[str, str]] = []
    for _ in range(6):
        await step(60)
        s = (await sensors(rt, clu))["Cluster service stopped"]
        seen.append((s.status, s.status_message or ""))
    rel = await q(
        rt,
        "SELECT from_device_id FROM infra_relations WHERE binding_id = :b AND kind = 'member_of'",
        b=bid,
    )
    assert {x.from_device_id for x in rel} == set(ids.values())  # linked, none created
    assert c.plan.clusters[clu].nodes[0] == ids["QA-CL-N1"]
    assert passes, "the cluster was collected"
    for res in passes:
        text_ = res.error.message if res.error is not None else ""
        assert res.outcome != "failed" and OWNER_TEXT not in text_, (res.outcome, text_)
    assert all(st != "down" for st, _ in seen), seen
    assert not any(OWNER_TEXT in m for _, m in seen), seen

    # N3: its credential moves from its own profile to its group's, by a device edit
    n3 = ids["QA-CL-N3"]
    r = await admin.put(
        f"/api/devices/{n3}/node-credentials/winrm", json={"profile_id": None, "credentials": None}
    )
    assert r.status_code == 200, r.text
    await step(300)
    last = passes[-1]
    ev = next((x for x in last.results if x.query_id == "cluster_service"), None)
    assert ev is not None and "qa-cl-n3" not in {row.get("node") for row in ev.rows}, ev
    g2 = int(
        (await admin.post("/api/groups", json={"name": "winrm-group", "parent_id": None})).json()[
            "id"
        ]
    )
    r = await admin.put(f"/api/groups/{g2}/node-credentials/winrm", json={"profile_id": pid})
    assert r.status_code == 200, r.text
    await step(60)  # that write notified the collector; then the device edit alone does not
    r = await admin.patch(f"/api/devices/{n3}", json={"group_id": g2})
    assert r.status_code == 200, r.text
    n_before = len(passes)
    await step(300, reload=False)  # no plan reload between the edit and the pass
    assert len(passes) > n_before
    ev = next(x for x in passes[-1].results if x.query_id == "cluster_service")
    assert "qa-cl-n3" in {row.get("node") for row in ev.rows}, ev
