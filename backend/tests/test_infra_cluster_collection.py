"""[infra-S4] S4-05 collection of a failover cluster through its member nodes (architecture
§ IT.9.1): the ordinary queries in the first usable node's job, moving at once to the next node
on a connect / TLS / auth / timeout failure (same pass), a failed node skipped for
`infra_cluster_node_retry_s` and then tried again at its place (order restored), a blocked node
never serving (no job at all on it), `each_node` queries in every usable node's job with `node`
added to the rows and per-node cursors (`<query>@<node>`), all nodes down → one failure naming
each node, and **no job ever built on the cluster device**. Jobs go through a fake pool (the
cluster simulator is S4-Q0's); the plan / store parts run against the database."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.infra.collector import cluster as cl
from netmon.infra.collector.interface import (
    CollectError,
    CollectResult,
    CredentialHandle,
    DeviceRef,
    QueryResult,
    ResolvedQuery,
)
from netmon.infra.collector.runtime import InfraCollector, Plan, Unit
from tests.conftest import make_device, requires_db
from tests.test_infra_collector import SimpleRt

CLUSTER, N1, N2, N3, BID = 100, 11, 12, 13, 7
NAMES = {N1: "node1", N2: "node2", N3: "node3"}


def _unit(qid: str, each: bool = False, kind: str = "wmi_class") -> Unit:
    fields: dict[str, Any] = {"cursor": {"log": "System", "field": "record"}} if each else {}
    q = ResolvedQuery(BID, qid, kind, fields)
    return Unit(("b", BID, qid), CLUSTER, "winrm", BID, q, 60, "availability", [], each_node=each)


class Harness:
    def __init__(self, monkeypatch: pytest.MonkeyPatch, down: set[int] | None = None) -> None:
        self.now = [1000.0]
        self.c = InfraCollector(SimpleRt(), clock=lambda: self.now[0])
        self.jobs: list[tuple[int, list[str]]] = []  # (device, query ids) of every job run
        self.down = set(down or ())
        self.blocked: dict[int, str] = {}
        self.stored: list[tuple[int | None, dict[str, Any]]] = []
        self.items: list[Any] = []
        c = self.c

        async def resolve(key: Any) -> Any:
            return CredentialHandle("winrm", f"node:{key[0]}", key[0])

        async def not_paused(key: Any, h: Any) -> None:
            return None

        async def nodes_state(nodes: list[int]) -> tuple[dict[int, str], float]:
            return dict(self.blocked), 300.0

        async def store(cluster: Any, node: int | None, failures: dict[str, Any]) -> None:
            self.stored.append((node, failures))

        async def no_cursors(job: Any, cursor_id: Any = None) -> Any:
            return job

        async def run_job(job: Any, ctx: Any, opener: Any) -> CollectResult:
            dev = job.device.id
            self.jobs.append((dev, [q.query_id for q in job.queries]))
            if dev in self.down:
                return CollectResult(job.job_id, "winrm", dev, "t", "t", "failed",
                                     error=CollectError("connect", "unreachable",
                                                        "unreachable"))  # fmt: skip
            res = [
                QueryResult(
                    q.query_id,
                    q.binding_id,
                    "ok",
                    rows=[{"Name": f"{q.query_id}-{dev}"}],
                    cursor={"log": "System", "record": dev * 10}
                    if q.fields.get("cursor")
                    else None,
                )  # fmt: skip
                for q in job.queries
            ]
            return CollectResult(job.job_id, "winrm", dev, "t", "t", "ok", results=res)

        async def put(item: Any) -> None:
            self.items.append(item)

        monkeypatch.setattr(c, "resolve_credential", resolve)
        monkeypatch.setattr(c, "_blocked", not_paused)
        monkeypatch.setattr(c, "_nodes_state", nodes_state)
        monkeypatch.setattr(c, "_store_cluster_pass", store)
        monkeypatch.setattr(c, "_with_cursors", no_cursors)
        monkeypatch.setattr(c.pool, "run_job", run_job)
        monkeypatch.setattr(c.writer, "put", put)
        plan = Plan()
        self.units = [_unit("cluster"), _unit("nodes"), _unit("cluster_events", each=True)]
        for u in self.units:
            plan.units[u.key] = u
        plan.devices[CLUSTER] = DeviceRef(CLUSTER, "clu", "clu.example.test", "service")
        for n, name in NAMES.items():
            plan.devices[n] = DeviceRef(n, name, f"{name}.example.test", "server")
        plan.clusters[CLUSTER] = cl.ClusterPlan(BID, CLUSTER, [N1, N2, N3], dict(NAMES))
        c.install_plan(plan)

    async def run(self, units: list[Unit] | None = None) -> CollectResult:
        self.jobs.clear()
        await self.c._run_group((CLUSTER, "winrm"), units or self.units, self.now[0])  # noqa: SLF001
        return self.items[-1].result  # type: ignore[no-any-return]


def _rows(res: CollectResult, qid: str) -> list[dict[str, Any]]:
    return next(r for r in res.results if r.query_id == qid).rows


async def test_node_down_moves_in_the_same_pass_and_order_comes_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    h = Harness(monkeypatch, down={N1})
    res = await h.run()
    devices = [d for d, _ in h.jobs]
    assert CLUSTER not in devices  # never a job on the cluster device's host
    assert devices[:2] == [N1, N2] and sorted(devices[2:]) == [N3]  # moved at once to node2
    assert h.jobs[1][1] == ["cluster", "nodes", "cluster_events"]  # the serving node's job
    assert h.jobs[2][1] == ["cluster_events"]  # each_node only on the other node
    assert (res.device_id, res.outcome, res.auth_failed) == (CLUSTER, "ok", False)
    assert _rows(res, "nodes") == [{"Name": f"nodes-{N2}"}]
    assert _rows(res, "cluster_events") == [
        {"Name": f"cluster_events-{N2}", "node": "node2"},
        {"Name": f"cluster_events-{N3}", "node": "node3"},
    ]
    carriers = {r.query_id: r.cursor for r in res.results if "@" in r.query_id}
    assert carriers == {
        f"cluster_events@{N2}": {"log": "System", "record": N2 * 10},
        f"cluster_events@{N3}": {"log": "System", "record": N3 * 10},
    }
    assert h.stored[-1][0] == N2 and set(h.stored[-1][1]) == {str(N1)}
    assert h.stored[-1][1][str(N1)]["class"] == "unreachable"
    assert h.items[-1].credential_ref == f"node:{N2}"  # the serving node's credential
    # within the retry time node1 is not tried at all
    h.down.clear()
    h.now[0] += 100
    await h.run()
    assert [d for d, _ in h.jobs][0] == N2 and N1 not in [d for d, _ in h.jobs]
    # after it, node1 serves again (the order is restored)
    h.now[0] += 300
    res = await h.run()
    assert h.jobs[0] == (N1, ["cluster", "nodes", "cluster_events"])
    assert _rows(res, "nodes") == [{"Name": f"nodes-{N1}"}]
    assert {r["node"] for r in _rows(res, "cluster_events")} == {"node1", "node2", "node3"}
    assert h.stored[-1] == (N1, {})


async def test_blocked_node_never_serves(monkeypatch: pytest.MonkeyPatch) -> None:
    h = Harness(monkeypatch)
    h.blocked[N1] = "blocked: the account has excess rights"
    res = await h.run()
    assert N1 not in [d for d, _ in h.jobs]  # not even its each_node queries
    assert h.jobs[0][0] == N2 and res.outcome == "ok"
    assert {r["node"] for r in _rows(res, "cluster_events")} == {"node2", "node3"}


async def test_all_nodes_down_one_failure_naming_each(monkeypatch: pytest.MonkeyPatch) -> None:
    h = Harness(monkeypatch, down={N1, N2})
    h.blocked[N3] = "blocked: the account has excess rights"
    res = await h.run()
    assert sorted(d for d, _ in h.jobs) == [N1, N2]
    assert res.outcome == "failed" and res.device_id == CLUSTER
    assert res.error is not None and res.error.cls == "all_nodes_failed"
    msg = res.error.message
    assert "node1: unreachable" in msg and "node2: unreachable" in msg
    assert "node3: blocked" in msg and len(msg) <= 300
    assert h.stored[-1][0] is None


async def test_only_each_node_due(monkeypatch: pytest.MonkeyPatch) -> None:
    h = Harness(monkeypatch)
    res = await h.run([h.units[2]])
    assert sorted(d for d, _ in h.jobs) == [N1, N2, N3]
    assert all(q == ["cluster_events"] for _, q in h.jobs)
    assert res.outcome == "ok" and len(_rows(res, "cluster_events")) == 3


def test_pure_helpers() -> None:
    assert cl.collection_order([N2, 99, N1], [N1, N2, N3], NAMES) == [N2, N1, N3]
    assert cl.node_cursor_id("cluster_events", 42) == "cluster_events@42"
    with pytest.raises(ValueError):
        cl.node_cursor_id("x" * 63, 42)
    fail = CollectResult("j", "winrm", 1, "t", "t", "failed",
                         error=CollectError("query", "denied", "access denied"))  # fmt: skip
    assert not cl.moves_on(fail)  # the node answered: the cluster's own error
    for step, cls in (("connect", "refused"), ("auth", "auth_failed"), ("query", "timeout")):
        r = CollectResult("j", "winrm", 1, "t", "t", "failed", error=CollectError(step, cls, "x"))
        assert cl.moves_on(r), (step, cls)
    # a node whose each_node query failed: listed in the merged message, others' rows kept
    plan = cl.ClusterPlan(BID, CLUSTER, [N1, N2], dict(NAMES))
    ok = CollectResult("j", "winrm", N1, "t", "t", "ok",
                       results=[QueryResult("ev", BID, "ok", rows=[{"a": 1}])])  # fmt: skip
    bad = CollectResult("j", "winrm", N2, "t", "t", "partial",
                        results=[QueryResult("ev", BID, "timeout", message="slow")])  # fmt: skip
    out = cl.merge(plan, ok, N1, {N1: ok, N2: bad}, ["ev"], started="t", finished="t")
    ev = next(r for r in out.results if r.query_id == "ev")
    assert ev.status == "ok" and ev.rows == [{"a": 1, "node": "node1"}]
    assert ev.message == "node2: slow" and out.outcome == "partial"


# ---------------------------------------------------------------- with the database
@pytest.fixture
async def servers(rt: Any, admin: httpx.AsyncClient) -> Any:
    rt.features.values["infra_servers"] = True
    try:
        yield admin
    finally:
        rt.features.values.pop("infra_servers", None)


@requires_db
async def test_plan_nodes_and_store_the_pass(rt: Any, servers: httpx.AsyncClient) -> None:
    admin = servers
    clu = await make_device(admin, name="clu", host="clu.example.test", infra_kind="service")
    nodes = [
        await make_device(admin, name=f"node{i}", host=f"192.0.2.{120 + i}", infra_kind="server")
        for i in (1, 2, 3)
    ]
    r = await admin.post(f"/api/devices/{clu['id']}/bindings",
                         json={"template_id": "windows_failover_cluster",
                               "cluster": {"seed_device_id": nodes[0]["id"]}})  # fmt: skip
    assert r.status_code == 201, r.text
    bid = int(r.json()["id"])
    n1, n2, n3 = (n["id"] for n in nodes)
    async with rt.sessionmaker() as s:
        for n in (n1, n2, n3):
            await s.execute(
                text("INSERT INTO infra_relations (from_device_id, kind, to_device_id, source, "
                     "binding_id) VALUES (:n, 'member_of', :c, 'winrm', :b)"),
                {"n": n, "c": clu["id"], "b": bid},
            )  # fmt: skip
        await s.execute(
            text("INSERT INTO infra_cluster_sources (binding_id, node_order) "
                 "VALUES (:b, CAST(:o AS jsonb)) ON CONFLICT (binding_id) DO UPDATE "
                 "SET node_order = EXCLUDED.node_order"),
            {"b": bid, "o": json.dumps([n2, n1])},
        )  # fmt: skip
        await s.commit()
    c = InfraCollector(rt)
    # the binding's variants are chosen by its version probe: choose them for the plan
    async with rt.sessionmaker() as s:
        snap = (await s.execute(text("SELECT resolved FROM template_bindings WHERE id = :b"),
                                {"b": bid})).scalar_one()  # fmt: skip
        choice = {q["id"]: 0 for q in snap["queries"] if q.get("variants")}
        await s.execute(
            text("UPDATE template_bindings SET variant_choice = CAST(:v AS jsonb) WHERE id = :b"),
            {"v": json.dumps(choice), "b": bid},
        )
        await s.commit()
    await c.reload()
    plan = c.plan.clusters[clu["id"]]
    assert (plan.binding_id, plan.nodes) == (bid, [n2, n1, n3])
    assert {u.query.query_id for u in c.plan.units.values() if u.each_node} == {
        "cluster_service", "cluster_events"}  # fmt: skip
    assert all(u.device_id == clu["id"] for u in c.plan.units.values() if u.binding_id == bid)
    await c._store_cluster_pass(
        plan, n1, {str(n2): {"at": "x", "step": "connect", "class": "unreachable"}}
    )  # noqa: SLF001, E501
    c._node_retry[(bid, n2)] = c.clock() + 300  # noqa: SLF001
    await c._store_cluster_pass(plan, None, {})  # noqa: SLF001
    async with rt.sessionmaker() as s:
        row = (await s.execute(text("SELECT * FROM infra_cluster_sources WHERE binding_id = :b"),
                               {"b": bid})).one()  # fmt: skip
    assert row.collection_device_id == n1  # kept when no node served
    assert set(row.node_failures) == {str(n2)} and row.last_update_at is not None
    c._node_retry.clear()  # noqa: SLF001
    await c._store_cluster_pass(plan, n2, {})  # noqa: SLF001
    async with rt.sessionmaker() as s:
        row = (await s.execute(text("SELECT * FROM infra_cluster_sources WHERE binding_id = :b"),
                               {"b": bid})).one()  # fmt: skip
    assert row.collection_device_id == n2 and row.node_failures == {}
    assert c.cluster_probe_node(bid) == n2
    # the per-node cursors are stored by the writer under `<query>@<node>`
    from netmon.infra.collector import writer as fw

    merged = CollectResult("j", "winrm", clu["id"], "2026-12-04T00:00:00Z",
                           "2026-12-04T00:00:01Z", "ok",
                           results=[QueryResult(f"cluster_events@{n}", bid, "ok",
                                                cursor={"log": "System", "record": n})
                                    for n in (n1, n2)])  # fmt: skip
    await fw.apply_batch(rt, [fw.WriteItem(result=merged, targets=[])])
    async with rt.sessionmaker() as s:
        got = await s.execute(
            text("SELECT query_id FROM infra_query_cursors WHERE binding_id = :b"), {"b": bid}
        )
        ids = {r.query_id for r in got}
    assert ids == {f"cluster_events@{n1}", f"cluster_events@{n2}"}
    await asyncio.sleep(0)
