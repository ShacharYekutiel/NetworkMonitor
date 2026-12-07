"""[infra-S4] S4-Q0 the multi-node failover-cluster WS-Man simulator (tests/sim/winrm/cluster,
architecture § IT.9.8), driven through the product's own WinRM session and kinds (no database):

- start-up: three nodes ready in < 3 s, one port pair / CA / pin for every node, the node's own
  name in its answers, mixed OS versions (rolling upgrade);
- the shared model: every node answers the same `root/MSCluster`; a scripted failover is seen by
  every node; node down → that node refuses connections, the others see it down (State 1) and
  log event 1135; paused node; failed resource; lost witness; evicted / added node; ClusSvc
  stopped on one node only;
- per-node System logs: the `event_log` kind filtered to FailoverClustering returns that node's
  records only;
- the cluster name's address: any connection there is a violation; the nodes' are not;
- every query of `windows_failover_cluster` against every fixture version (the classes and
  properties the template reads), and the open questions IT.9.9-4: the descriptor property name
  (`Security_Descriptor`, then `SecurityDescriptor`), the full-access masks, a descriptor only
  full-access accounts may read — through `privileges.check` with the profiles read granted /
  no cluster access / full access;
- fixture hygiene (synthetic names, no address, no secret) and `build_cluster_fixtures --check`."""

# ruff: noqa: E501
from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from netmon.infra import kinds
from netmon.infra.collector.interface import CollectFailure, DeviceRef, ExecCtx, ResolvedQuery
from netmon.infra.winrm import cluster_access as ca
from netmon.infra.winrm import privileges, session, wql, wsman
from tests.conftest_winrm import WINRM_DIR

CLUSTER_DIR = WINRM_DIR / "cluster"
TEMPLATE = (
    Path(__file__).resolve().parents[1]
    / "netmon/templates/library/microsoft/windows_failover_cluster.yaml"
)
FCS = "Microsoft-Windows-FailoverClustering"


def _model() -> Any:
    spec = importlib.util.spec_from_file_location("winrm_cluster_model", CLUSTER_DIR / "model.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


model = _model()


async def _session(
    cl: Any, node: Any, profile: str = "cluster_read", host: str | None = None
) -> session.WinrmSession:
    s = session.WinrmSession()
    secret = {"auth": "basic", "username": cl.username(profile), "password": cl.password,
              "port": cl.https_port, "ca_pem": cl.ca_pem}  # fmt: skip
    await s.open(DeviceRef(1, node.name if node else "cluster", host or node.host), secret)
    return s


OS_VERSIONS = {"2012r2": "6.3.9600", "2016": "10.0.14393", "2019": "10.0.17763",
               "2022": "10.0.20348", "2025": "10.0.26100"}  # fmt: skip


def _template_queries(version: str = "2022") -> dict[str, tuple[str, dict[str, Any]]]:
    """Every query of the template with the variant the product picks for the fixture's OS
    version (`bindings.version.choose_variant`)."""
    from netmon.infra.bindings import version as bv

    doc = yaml.safe_load(TEMPLATE.read_text(encoding="utf-8"))
    ver = tuple(int(x) for x in OS_VERSIONS[version].split("."))
    out = {}
    for q in doc["queries"]:
        i = bv.choose_variant(q["variants"], ver, None, "supported")
        assert i is not None, (q["id"], version)
        v = q["variants"][i]
        out[q["id"]] = (
            v["kind"],
            {k: x for k, x in v.items() if k not in ("when", "verified", "kind")},
        )
    return out


def _missing(version: str) -> dict[str, set[str]]:
    """{query id: the properties its chosen variant asks that the version's fixture lacks}."""
    st = model.build(version, 3)
    out = {}
    for qid, (_kind, f) in _template_queries(version).items():
        if f.get("namespace") == model.NAMESPACE:
            gone = set(f["properties"]) - set(st["classes"][f["class"]]["properties"])
            if gone:
                out[qid] = gone
    return out


async def _run(s: Any, kind: str, fields: dict[str, Any], cursor: Any = None) -> Any:
    vf = kinds.validate_query_fields(kind, fields, "q")
    q = ResolvedQuery(1, "q", kind, vf.fields, timeout_s=20, cursor=cursor)
    return await kinds.get(kind).execute(s, q, ExecCtx())  # type: ignore[union-attr]


async def _rows(
    cl: Any, node: Any, cls: str, props: list[str], profile: str = "cluster_read"
) -> list[dict[str, Any]]:
    s = await _session(cl, node, profile)
    try:
        client = await s.ensure(ExecCtx())
        rows, _ = await client.enumerate(
            model.NAMESPACE, wql.select(cls, props), wsman.Limits(timeout_s=20)
        )
        return rows
    finally:
        await s.close()


async def _cluster_events(cl: Any, node: Any) -> list[dict[str, Any]]:
    kind, fields = _template_queries()["cluster_events"]
    s = await _session(cl, node)
    try:
        res = await _run(s, kind, fields, {"log": "System", "record": 0})
        assert res.status == "ok", res.message
        return list(res.rows)
    finally:
        await s.close()


async def _refused(cl: Any, host: str) -> str:
    """What the product sees when it asks `host` (a down node, the cluster address): the
    failure's status (a `CollectFailure` / `WsmanError`) or the query result's status."""
    s = await _session(cl, None, host=host)
    try:
        await s.ensure(ExecCtx())
        res = await _run(
            s, "wmi_class", {"class": "Win32_OperatingSystem", "properties": ["Version"]}
        )
        return str(res.status) + (f": {res.message}" if res.status != "ok" else "")
    except (CollectFailure, wsman.WsmanError) as exc:
        return str(getattr(exc, "status", None) or type(exc).__name__)
    finally:
        await s.close()


# ------------------------------------------------------------------ start-up, shared model
async def test_three_nodes_start_fast_and_share_one_model(winrm_cluster_sim: Any) -> None:
    cl = winrm_cluster_sim
    assert cl.started_s < 3.0, f"three nodes took {cl.started_s:.2f} s"
    assert [n.name for n in cl.nodes] == ["QA-CL-N1", "QA-CL-N2", "QA-CL-N3"]
    assert len({n.host for n in cl.nodes} | {cl.address}) == 4
    assert {n.info["https_port"] for n in cl.nodes} == {cl.https_port}
    answers = []
    for n in cl.nodes:
        rows = await _rows(cl, n, "MSCluster_ResourceGroup", ["Name", "OwnerNode", "State"])
        answers.append(sorted((r["Name"], r["OwnerNode"]) for r in rows))
        s = await _session(cl, n)
        try:
            res = await _run(
                s,
                "wmi_class",
                {"class": "Win32_OperatingSystem", "properties": ["CSName", "Version"]},
            )
            assert res.rows[0]["CSName"] == n.name
        finally:
            await s.close()
        assert n.log(), "each node keeps its own request log"
    assert answers[0] == answers[1] == answers[2]
    assert ("QA-SQL01", "QA-CL-N1") in answers[0]
    assert cl.violations() == []


async def test_scripted_failover_is_seen_by_every_node(winrm_cluster_sim: Any) -> None:
    cl = winrm_cluster_sim
    res = cl.failover("QA-SQL01", to="QA-CL-N3")
    assert res == {"group": "QA-SQL01", "from": "QA-CL-N1", "to": "QA-CL-N3"}
    for n in cl.nodes:
        groups = {
            r["Name"]: r["OwnerNode"]
            for r in await _rows(cl, n, "MSCluster_ResourceGroup", ["Name", "OwnerNode"])
        }
        assert groups["QA-SQL01"] == "QA-CL-N3"
        res_owner = {
            r["Name"]: r["OwnerNode"]
            for r in await _rows(cl, n, "MSCluster_Resource", ["Name", "OwnerNode"])
        }
        assert res_owner["QA-SQL01 SQL Server"] == res_owner["Cluster Disk 2"] == "QA-CL-N3"
    # the move is an information record (1641) on the new owner: not read by the template (errors + warnings)
    info = [e for e in cl.state()["nodes"]["QA-CL-N3"]["events"] if e["EventCode"] == 1641]
    assert len(info) == 1 and info[0]["Type"] == "Information"


async def test_node_down_refuses_connections_and_the_others_see_it(winrm_cluster_sim: Any) -> None:
    cl = winrm_cluster_sim
    n1, n2, n3 = cl.nodes
    before = len(await _cluster_events(cl, n2))
    cl.node_down("QA-CL-N1")
    assert "ConnectError" in await _refused(cl, n1.host)  # connection refused
    for n in (n2, n3):
        nodes = {
            r["Name"]: int(r["State"])
            for r in await _rows(cl, n, "MSCluster_Node", ["Name", "State"])
        }
        assert nodes == {"QA-CL-N1": 1, "QA-CL-N2": 0, "QA-CL-N3": 0}
        groups = {
            r["Name"]: r["OwnerNode"]
            for r in await _rows(cl, n, "MSCluster_ResourceGroup", ["Name", "OwnerNode"])
        }
        assert "QA-CL-N1" not in groups.values()
    ev = await _cluster_events(cl, n2)
    assert len(ev) == before + 1
    assert ev[0]["event_id"] == 1135 and ev[0]["type"] == "error" and "QA-CL-N1" in ev[0]["message"]
    # the control API of a down node still answers (its own listener)
    assert n1.log() is not None
    cl.node_up("QA-CL-N1")
    rows = await _rows(cl, n1, "MSCluster_Node", ["Name", "State"])
    assert {r["Name"]: int(r["State"]) for r in rows}["QA-CL-N1"] == 0
    assert cl.violations() == []


async def test_paused_failed_resource_lost_witness_clussvc(winrm_cluster_sim: Any) -> None:
    cl = winrm_cluster_sim
    n1, n2, n3 = cl.nodes
    cl.scenario("pause", node="QA-CL-N2")
    nodes = {
        r["Name"]: r
        for r in await _rows(cl, n2, "MSCluster_Node", ["Name", "State", "NodeDrainStatus"])
    }
    assert (
        int(nodes["QA-CL-N2"]["State"]) == 2 and int(nodes["QA-CL-N2"]["NodeDrainStatus"]) == 2
    )  # still answers
    groups = await _rows(cl, n2, "MSCluster_ResourceGroup", ["Name", "OwnerNode"])
    assert all(g["OwnerNode"] != "QA-CL-N2" for g in groups)
    r = cl.scenario("fail_resource", resource="QA-FS01 File Server")
    assert r["node"] != "QA-CL-N2"
    states = {
        g["Name"]: int(g["State"])
        for g in await _rows(cl, n3, "MSCluster_ResourceGroup", ["Name", "State"])
    }
    assert states["QA-FS01"] == 2
    res = {
        x["Name"]: int(x["State"])
        for x in await _rows(cl, n3, "MSCluster_Resource", ["Name", "State"])
    }
    assert res["QA-FS01 File Server"] == 4
    ev = await _cluster_events(cl, cl.node(r["node"]))
    assert any(e["event_id"] == 1069 and "QA-FS01 File Server" in e["message"] for e in ev)
    w = cl.scenario("lose_witness")
    res = {
        x["Name"]: x
        for x in await _rows(
            cl, n1, "MSCluster_Resource", ["Name", "State", "Type", "CoreResource"]
        )
    }
    assert (
        int(res["File Share Witness"]["State"]) == 4
        and res["File Share Witness"]["CoreResource"] == "true"
    )
    # MSCluster_Cluster: full cluster access only (an administrator here)
    c = (
        await _rows(cl, n1, "MSCluster_Cluster", ["Name", "WitnessDynamicWeight"], "domain_admin")
    )[0]
    assert int(c["WitnessDynamicWeight"]) == 0
    assert any(e["event_id"] == 1564 for e in await _cluster_events(cl, cl.node(w["node"])))
    cl.scenario("clussvc", node="QA-CL-N3", svc_state="Stopped")
    kind, fields = _template_queries()["cluster_service"]
    for n in cl.nodes:
        s = await _session(cl, n)
        try:
            out = await _run(s, kind, fields)
            assert out.status == "ok" and [x["Name"] for x in out.rows] == ["ClusSvc"]
            assert out.rows[0]["State"] == ("Stopped" if n.name == "QA-CL-N3" else "Running")
        finally:
            await s.close()


async def test_evicted_and_added_node(winrm_cluster_sim: Any) -> None:
    cl = winrm_cluster_sim
    n1, _n2, n3 = cl.nodes
    cl.scenario("evict", node="QA-CL-N3")
    assert {r["Name"] for r in await _rows(cl, n1, "MSCluster_Node", ["Name"])} == {
        "QA-CL-N1",
        "QA-CL-N2",
    }
    s = await _session(cl, n3)
    try:  # the evicted node answers as a plain server: no root/MSCluster there
        res = await _run(
            s,
            "wmi_class",
            {"namespace": "root/MSCluster", "class": "MSCluster_Node", "properties": ["Name"]},
        )
        assert res.status == "not_present"
        assert (
            await ca.check(
                await s.ensure(ExecCtx()), wsman.Limits(timeout_s=20), None, cl.username()
            )
            is None
        )
    finally:
        await s.close()
    cl.scenario("add_node", name="QA-CL-N4")
    names = {r["Name"] for r in await _rows(cl, n1, "MSCluster_Node", ["Name"])}
    assert names == {"QA-CL-N1", "QA-CL-N2", "QA-CL-N4"}
    ifs = {r["Name"] for r in await _rows(cl, n1, "MSCluster_NetworkInterface", ["Name"])}
    assert "QA-CL-N4 - Ethernet" in ifs and not any(i.startswith("QA-CL-N3") for i in ifs)


async def test_per_node_system_logs(winrm_cluster_sim: Any) -> None:
    cl = winrm_cluster_sim
    n1, n2, n3 = cl.nodes
    e1, e2, e3 = [await _cluster_events(cl, n) for n in cl.nodes]
    assert e1 == []  # N1 has only an information record (1201), not read
    assert sorted(e["event_id"] for e in e2) == [1069, 1126]
    assert e3 == []
    assert all(e["source"] == FCS for e in e2)
    cl.scenario("add_event", node="QA-CL-N3", etype=2, code=1126, message="QA warning on N3")
    assert [e["event_id"] for e in await _cluster_events(cl, n3)] == [1126]
    assert len(await _cluster_events(cl, n1)) == 0
    # the S3 event-log control still works per node and is not merged into the other nodes
    n1.eventlog_add(
        "System", {"type": 1, "code": 1177, "source": FCS, "message": "quorum lost (QA)"}
    )
    assert [e["event_id"] for e in await _cluster_events(cl, n1)] == [1177]
    assert sorted(e["event_id"] for e in await _cluster_events(cl, n2)) == [1069, 1126]
    # a cursor per node: only newer records
    s = await _session(cl, n2)
    try:
        kind, fields = _template_queries()["cluster_events"]
        first = await _run(s, kind, fields, {"log": "System", "record": 0})
        cl.scenario("add_event", node="QA-CL-N2", etype=1, code=1135, message="QA error on N2")
        nxt = await _run(s, kind, fields, first.cursor)
        assert [e["event_id"] for e in nxt.rows] == [1135]
    finally:
        await s.close()


async def test_cluster_address_is_a_violation(winrm_cluster_sim: Any) -> None:
    cl = winrm_cluster_sim
    assert await _refused(cl, cl.address) != "ok"
    v = cl.violations()
    assert v and all(x["address"] == cl.address for x in v)
    assert v[0]["port"] == cl.https_port and v[0]["tls"] is True
    cl.clear_violations()
    await _rows(cl, cl.nodes[1], "MSCluster_Node", ["Name"])
    assert cl.violations() == []


async def test_mixed_os_versions(winrm_cluster_sim_factory: Any) -> None:
    cl = winrm_cluster_sim_factory(n=2, version="2019", node_versions=["2019", "2022"])
    got = []
    for n in cl.nodes:
        s = await _session(cl, n)
        try:
            res = await _run(
                s, "wmi_class", {"class": "Win32_OperatingSystem", "properties": ["Version"]}
            )
            got.append(res.rows[0]["Version"])
        finally:
            await s.close()
    assert got == ["10.0.17763", "10.0.20348"]
    level = (
        await _rows(
            cl, cl.nodes[1], "MSCluster_Cluster", ["ClusterFunctionalLevel"], "domain_admin"
        )
    )[0]
    assert int(level["ClusterFunctionalLevel"]) == 10  # the cluster's level, not the node's OS


# ------------------------------------------------------------------ the template against every version
@pytest.mark.parametrize("version", ["2012r2", "2016", "2019", "2022", "2025"])
async def test_every_template_query_on_every_version(
    winrm_cluster_sim_factory: Any, version: str
) -> None:
    cl = winrm_cluster_sim_factory(n=2, version=version)
    s = await _session(cl, cl.nodes[0])
    try:
        out = {}
        for qid, (kind, fields) in _template_queries(version).items():
            cursor = {"log": "System", "record": 0} if kind == "event_log" else None
            out[qid] = await _run(s, kind, fields, cursor)
    finally:
        await s.close()
    bad = {q: (r.status, r.message) for q, r in out.items() if r.status != "ok"}
    # MSCluster_Cluster is denied to the read-only account (owner's cluster, finding 1): the
    # `cluster` query is `denied`, nothing else; a variant asking a property the version lacks
    # would fail its whole query as an invalid query (`error`)
    assert set(bad) == set(_missing(version)) | {"cluster"}, bad
    assert bad.pop("cluster")[0] == "denied"
    assert all(st == "error" for st, _m in bad.values()), bad
    assert len(out["nodes"].rows) == 2 and len(out["groups"].rows) == 5
    assert {r["Path"] for r in out["disks"].rows} >= {"C:\\ClusterStorage\\Volume1", "Q:"}
    assert out["cluster_service"].rows[0]["Name"] == "ClusSvc"
    assert out["os"].rows[0]["Version"].startswith("10.0" if version != "2012r2" else "6.3")


@pytest.mark.parametrize("version", ["2016", "2019", "2022", "2025"])
def test_functional_level_is_read_from_2016(version: str) -> None:
    """The product's variant choice reads ClusterFunctionalLevel from 2016 on (the variant
    order defect of becb950, fixed by the lead)."""
    _kind, fields = _template_queries(version)["cluster"]
    assert "ClusterFunctionalLevel" in fields["properties"]


def test_template_classes_and_properties_exist_in_every_fixture() -> None:
    """Static: every root/MSCluster class / property the template's chosen variant reads is in
    every version's fixture; the only gap allowed is ClusterFunctionalLevel of the `cluster`
    query on the synthetic 2012 R2 (gone once the template has a variant without it)."""
    for v in model.VERSIONS:
        missing = _missing(v)
        allowed = {"cluster": {"ClusterFunctionalLevel"}} if v == "2012r2" else {}
        assert all(missing.get(q) == allowed.get(q) for q in missing), (v, missing)
        for _qid, (_k, f) in _template_queries(v).items():
            if f.get("namespace") == model.NAMESPACE:
                assert f["class"] in model.build(v, 3)["classes"], (v, f["class"])


# ------------------------------------------------------------------ real class definitions (owner's DAG)
# MSCluster_Resource as the owner's read-only account reads it on a real 3-node cluster
# (Get-CimInstance, 2026-12-07); `IsCoreResource` is not a property of the class.
REAL_RESOURCE_PROPERTIES = {
    "Caption", "Description", "InstallDate", "Name", "Status", "Characteristics", "Flags", "CoreResource",
    "CryptoCheckpoints", "DeadlockTimeout", "DeleteRequiresAllNodes", "EmbeddedFailureAction", "Id",
    "IsAlivePollInterval", "IsClusterSharedVolume", "LastOperationStatusCode", "LocalQuorumCapable",
    "LooksAlivePollInterval", "MonitorProcessId", "OwnerGroup", "OwnerNode", "PendingTimeout", "PersistentState",
    "PrivateProperties", "QuorumCapable", "RegistryCheckpoints", "RequiredDependencyClasses",
    "RequiredDependencyTypes", "ResourceClass", "ResourceSpecificData1", "ResourceSpecificData2",
    "ResourceSpecificStatus", "RestartAction", "RestartDelay", "RestartPeriod", "RestartThreshold",
    "RetryPeriodOnFailure", "SeparateMonitor", "State", "StatusInformation", "Subclass", "Type",
}  # fmt: skip


def test_resource_class_is_the_real_one() -> None:
    """Owner finding 2 (DAG preview): `resources` answered "The WQL query is invalid" — the
    template asked `IsCoreResource`, which the class does not have (it is `CoreResource`). The
    simulator's class is the real one now, and the template asks only real properties."""
    for v in model.VERSIONS:
        assert (
            set(model.build(v, 3)["classes"]["MSCluster_Resource"]["properties"])
            == REAL_RESOURCE_PROPERTIES
        )
        _kind, f = _template_queries(v)["resources"]
        assert set(f["properties"]) <= REAL_RESOURCE_PROPERTIES, (
            set(f["properties"]) - REAL_RESOURCE_PROPERTIES
        )


async def test_an_unknown_property_is_the_invalid_query_fault(winrm_cluster_sim: Any) -> None:
    """A property the class lacks fails the whole query with WMI's "invalid query"
    (0x80041017), as on the owner's cluster; the template's `resources` query answers and
    marks the witness as a core resource."""
    cl = winrm_cluster_sim
    with pytest.raises(wsman.WsmanError) as exc:
        await _rows(cl, cl.nodes[0], "MSCluster_Resource", ["Name", "IsCoreResource"])
    assert exc.value.status == "error" and exc.value.wmi_code == 0x80041017, exc.value
    kind, fields = _template_queries()["resources"]
    s = await _session(cl, cl.nodes[0])
    try:
        res = await _run(s, kind, fields)
    finally:
        await s.close()
    assert res.status == "ok", res.message
    core = {r["Name"] for r in res.rows if r["CoreResource"] is True}
    assert core == {"Cluster Name", "Cluster IP Address", "File Share Witness"}


# ------------------------------------------------------------------ MSCluster_Cluster vs read-only (finding 1)
async def test_the_cluster_class_is_denied_to_read_only_access(
    winrm_cluster_sim_factory: Any,
) -> None:
    """Owner finding 1 (real 3-node cluster, `Grant-ClusterAccess -ReadOnly`): the `cluster`
    query answered "The WMI provider returned an 'access denied' error"; `Get-CimInstance
    MSCluster_Cluster -Property Name` is denied too — the CLASS is denied, not a property. Every
    other root/MSCluster class answers that account. The template's `cluster` query is
    `denied` (not a generic error); full access (an own full ACE, an administrator) reads it."""
    cl = winrm_cluster_sim_factory(n=2, full_ace=True)
    n1, n2 = cl.nodes
    for props in (["Name"], ["Name", "Fqdn", "QuorumType", "ClusterFunctionalLevel"]):
        with pytest.raises(wsman.WsmanError) as exc:
            await _rows(cl, n1, "MSCluster_Cluster", props)
        assert "access denied" in exc.value.message.lower(), exc.value
    assert any(e.get("fault") == "wmi:0x80070005" for e in n1.log())
    s = await _session(cl, n1)
    try:
        out = {q: await _run(s, k, f, {"log": "System", "record": 0} if k == "event_log" else None)
               for q, (k, f) in _template_queries().items()}  # fmt: skip
    finally:
        await s.close()
    assert out["cluster"].status == "denied", (out["cluster"].status, out["cluster"].message)
    assert {q for q, r in out.items() if r.status != "ok"} == {"cluster"}
    assert (await _rows(cl, n2, "MSCluster_Cluster", ["Name"], "cluster_full"))[0][
        "Name"
    ] == "QA-CL-01"
    assert (await _rows(cl, n2, "MSCluster_Cluster", ["Name"], "domain_admin"))[0][
        "Name"
    ] == "QA-CL-01"
    cl.scenario("set_class_access", cls="MSCluster_Cluster", readable_by="all")
    assert (await _rows(cl, n1, "MSCluster_Cluster", ["Name"]))[0]["Name"] == "QA-CL-01"


# ------------------------------------------------------------------ ClusSvc not visible (finding 3)
async def test_clussvc_hidden_by_its_own_service_descriptor(winrm_cluster_sim: Any) -> None:
    """Owner finding 3: after the SCM SDDL fix other services come back but `cluster_service`
    stays at 0 rows. Win32_Service lists only the services whose OWN security descriptor lets
    the caller query them; a network logon of a non-administrator is neither Interactive nor
    Service, so a service without an Authenticated Users (or account) read ACE is silently left
    out — no fault, 0 rows. The simulator's `clussvc_hidden` does that; an administrator still
    sees it."""
    cl = winrm_cluster_sim
    cl.scenario("clussvc_hidden", hidden=True)
    kind, fields = _template_queries()["cluster_service"]
    for profile, want in (("cluster_read", []), ("domain_admin", ["ClusSvc"])):
        s = await _session(cl, cl.nodes[0], profile)
        try:
            out = await _run(s, kind, fields)
        finally:
            await s.close()
        assert out.status == "ok" and [r["Name"] for r in out.rows] == want, (profile, out.rows)
    cl.scenario("clussvc_hidden", hidden=False)
    s = await _session(cl, cl.nodes[0])
    try:
        assert [r["Name"] for r in (await _run(s, kind, fields)).rows] == ["ClusSvc"]
    finally:
        await s.close()


# ------------------------------------------------------------------ cluster access (IT.9.5, IT.9.9-4)
async def _privileges(cl: Any, profile: str, node: int = 0) -> dict[str, Any]:
    s = await _session(cl, cl.nodes[node], profile)
    try:
        await s.ensure(ExecCtx())
        return await privileges.check(s)
    finally:
        await s.close()


def _cluster_part(report: dict[str, Any]) -> tuple[list[str], list[str]]:
    excess = [e["privilege"] for e in report.get("excess") or [] if "cluster" in e["privilege"]]
    notes = [n for n in report.get("notes") or [] if str(n).startswith("cluster_")]
    return excess, notes


async def test_profiles_through_the_privilege_check(winrm_cluster_sim: Any) -> None:
    cl = winrm_cluster_sim
    # the default descriptor: Administrators, SYSTEM and NT SERVICE\ClusSvc full (a service SID:
    # no note, becb950), read ACEs. The read-only account is clean
    assert model.CLUSSVC_SID in {a["sid"] for a in cl.state()["sd"]["aces"]}
    # the expected setup (read-only cluster access) cannot read the descriptor at all: the
    # MSCluster_Cluster class is denied to it (owner's cluster, finding 1) → the note only
    read = await _privileges(cl, "cluster_read")
    assert _cluster_part(read) == ([], [ca.NOTE_UNKNOWN]), read
    # the rest of this test reads the descriptor as a read-only account (synthetic: the class open)
    cl.scenario("set_class_access", cls="MSCluster_Cluster", readable_by="all")
    read = await _privileges(cl, "cluster_read")
    assert _cluster_part(read) == ([], []), read
    cl.scenario("grant", sid=model.account_sid("qa-cl-full"), mask=model.FULL_MASK)
    full = await _privileges(cl, "cluster_full", node=1)
    none = await _privileges(cl, "cluster_none", node=2)
    assert _cluster_part(full)[0] == [ca.EXCESS], full
    assert _cluster_part(none) == ([], [ca.NOTE_UNKNOWN]), none
    # the account's SID was read with an exact Domain + Name filter on the node
    log = cl.nodes[1].log()
    wqls = [e.get("wql") or "" for e in log if e.get("class") == "Win32_UserAccount"]
    assert wqls and all('Name = "qa-cl-full"' in w for w in wqls)
    # no cluster access: 0x80041003 on root/MSCluster only (root/cimv2 still read)
    log = cl.nodes[2].log()
    assert any(
        e.get("fault") == "wmi:0x80041003" and "MSCluster" in (e.get("resource_uri") or "")
        for e in log
    )
    assert not any(e.get("fault") and "cimv2" in (e.get("resource_uri") or "") for e in log)


def _without_full(cl: Any) -> list[dict[str, Any]]:
    return [a for a in cl.state()["sd"]["aces"] if a["sid"] != model.account_sid("qa-cl-full")]


async def test_full_ace_option_and_a_group_full_ace_are_notes(
    winrm_cluster_sim_factory: Any,
) -> None:
    cl = winrm_cluster_sim_factory(n=2, full_ace=True)  # qa-cl-full's ACE: another user's SID
    # the descriptor's logic read by a read-only account (synthetic: MSCluster_Cluster open to it)
    cl.scenario("set_class_access", cls="MSCluster_Cluster", readable_by="all")
    assert _cluster_part(await _privileges(cl, "cluster_read")) == ([], [ca.NOTE_VIA_GROUP])
    assert _cluster_part(await _privileges(cl, "cluster_full", node=1))[0] == [ca.EXCESS]
    cl.scenario("set_aces", aces=_without_full(cl))
    assert _cluster_part(await _privileges(cl, "cluster_read")) == ([], [])
    cl.scenario(
        "grant", sid=model.GROUP_SID, mask=model.FULL_MASK, who="EXAMPLE\\qa-cluster-admins"
    )
    assert _cluster_part(await _privileges(cl, "cluster_read", node=1)) == ([], [ca.NOTE_VIA_GROUP])


@pytest.mark.parametrize(
    ("mask", "full"),
    [
        (0x1, False),
        (0x2, True),
        (0x3, True),
        (ca.GENERIC_ALL, True),
        (ca.GENERIC_WRITE, True),
        (0x00020000, False),
    ],
)
async def test_full_access_masks(winrm_cluster_sim_factory: Any, mask: int, full: bool) -> None:
    cl = winrm_cluster_sim_factory(n=1)
    aces = [a for a in _without_full(cl) if a["sid"] != model.account_sid("qa-cl-read")]
    aces.append(
        {
            "type": "allow",
            "mask": mask,
            "sid": model.account_sid("qa-cl-read"),
            "who": "EXAMPLE\\qa-cl-read",
        }
    )
    cl.scenario("set_aces", aces=aces)
    excess, _notes = _cluster_part(await _privileges(cl, "cluster_read"))
    assert excess == ([ca.EXCESS] if full else [])


async def test_explicit_deny_outranks_full_allow(winrm_cluster_sim_factory: Any) -> None:
    cl = winrm_cluster_sim_factory(n=1, full_ace=True)
    assert _cluster_part(await _privileges(cl, "cluster_full"))[0] == [ca.EXCESS]
    cl.scenario("grant", sid=model.account_sid("qa-cl-full"), mask=0x2, kind="deny")
    assert _cluster_part(await _privileges(cl, "cluster_full"))[0] == []


@pytest.mark.parametrize("version", ["2012r2", "2016"])
async def test_descriptor_property_name_per_version(
    winrm_cluster_sim_factory: Any, version: str
) -> None:
    """2012 R2 (synthetic) names it `SecurityDescriptor`: the product's second guess after an
    invalid query on `Security_Descriptor`; 2016+ answers the first guess."""
    cl = winrm_cluster_sim_factory(n=1, version=version, full_ace=True)
    assert _cluster_part(await _privileges(cl, "cluster_full"))[0] == [ca.EXCESS]
    sd_wql = [e["wql"] for e in cl.nodes[0].log() if e.get("class") == "MSCluster_Cluster"]
    if version == "2012r2":
        assert (
            len(sd_wql) == 2
            and "Security_Descriptor" in sd_wql[0]
            and "SecurityDescriptor" in sd_wql[1]
        )
    else:
        assert len(sd_wql) == 1 and "Security_Descriptor" in sd_wql[0]


async def test_descriptor_absent_or_not_readable_by_a_read_only_user(
    winrm_cluster_sim_factory: Any,
) -> None:
    cl = winrm_cluster_sim_factory(n=3, full_ace=True)
    cl.scenario("set_sd", readable_by="full")  # IT.9.9-4: a read-only user may not read it
    assert _cluster_part(await _privileges(cl, "cluster_read")) == ([], [ca.NOTE_UNKNOWN])
    assert _cluster_part(await _privileges(cl, "cluster_full", node=1))[0] == [ca.EXCESS]
    # the template's own MSCluster_Cluster query (no descriptor) works for an account that may
    # read the class (synthetic here: the class opened to every account)
    cl.scenario("set_class_access", cls="MSCluster_Cluster", readable_by="all")
    kind, fields = _template_queries()["cluster"]
    s = await _session(cl, cl.nodes[2])
    try:
        assert (await _run(s, kind, fields)).status == "ok"
    finally:
        await s.close()
    cl.scenario("set_sd", prop=None)  # no descriptor property at all on this "version"
    assert _cluster_part(await _privileges(cl, "cluster_full")) == ([], [ca.NOTE_UNKNOWN])


def test_descriptor_bytes_parse_with_the_product_parser() -> None:
    st = model.build("2022", 3, full_ace=True)
    aces = ca.parse(model.security_descriptor(st["sd"]["aces"]))
    by_sid = {a.sid: a for a in aces}
    assert by_sid[model.account_sid("qa-cl-full")].full is True
    assert by_sid[model.account_sid("qa-cl-read")].full is False
    assert by_sid[model.ADMINISTRATORS].full is True and by_sid[model.CLUSSVC_SID].full is True
    assert model.account_sid("qa-cl-full") not in {
        a["sid"] for a in model.build("2022", 3)["sd"]["aces"]
    }
    raw = {
        "type": "raw",
        "bytes": [0x05, 0, 12, 0, 1, 0, 0, 0, 0, 0, 0, 0],
    }  # an object ACE: skipped
    assert len(ca.parse(model.security_descriptor([*st["sd"]["aces"], raw]))) == len(aces)


# ------------------------------------------------------------------ fixtures
def test_fixtures_are_current_and_synthetic() -> None:
    r = subprocess.run([sys.executable, str(CLUSTER_DIR / "build_cluster_fixtures.py"), "--check"],
                       capture_output=True, text=True)  # fmt: skip
    assert r.returncode == 0, r.stderr
    for v in model.VERSIONS:
        text = (CLUSTER_DIR / "fixtures" / v / "cluster.json").read_text(encoding="utf-8")
        doc = json.loads(text)
        assert doc["synthetic"] is True and doc["format"] == model.FORMAT
        assert not re.search(r"\b\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}\b", text), f"{v}: an IP address"
        assert not re.search(r"(?i)password|secret|token", text), f"{v}: secret-like text"
        names = {r["Name"] for r in doc["classes"]["MSCluster_Node"]["instances"]}
        assert names == {"QA-CL-N1", "QA-CL-N2", "QA-CL-N3"}
        sids = re.findall(r"S-1-5-21-[0-9-]+", text)
        assert sids and all(s.startswith(model.DOMAIN_SID) for s in sids)


def test_state_path_stays_inside_the_temporary_directory(tmp_path: Path) -> None:
    """The state file a caller names (`--state`, `--state-dir`) is resolved against the fixed
    base (the temporary directory), must stay inside it and be named cluster.json; node names
    from a capture file (they become directory names) match a strict pattern."""
    import tempfile

    ok = model.state_path(tmp_path / "run1" / "cluster.json")
    assert ok.is_relative_to(Path(tempfile.gettempdir()).resolve()) and ok.name == "cluster.json"
    for bad in (
        "/etc/cluster.json",
        Path(tempfile.gettempdir()) / ".." / "etc" / "cluster.json",
        "../cluster.json",
        "../../root/cluster.json",
        tmp_path / "x" / "other.json",
        tmp_path / "a b" / "cluster.json",
        Path(tempfile.gettempdir()) / "cluster.json" / "..",
    ):
        with pytest.raises(ValueError):
            model.state_path(bad)
    with pytest.raises(ValueError):
        model.load("/etc/cluster.json")
    with pytest.raises(ValueError):
        model.save(Path(tempfile.gettempdir()) / ".." / "cluster.json", {"seq": 0})
    with pytest.raises(ValueError):
        model.from_capture({"format": "netmon-capture/1", "source": "winrm_cluster",
                            "nodes": [{"name": "../evil", "classes": {}}]})  # fmt: skip
    r = subprocess.run(
        [sys.executable, str(CLUSTER_DIR / "cluster_sim.py"), "--password-stdin", "--state-dir", "/etc/qa-cluster"],
        input="x" * 20 + "\n", capture_output=True, text=True, timeout=30,
    )  # fmt: skip
    assert r.returncode == 2 and "--state-dir" in r.stderr, r.stderr
    assert not Path("/etc/qa-cluster").exists()


def test_name_prefix() -> None:
    """`--name-prefix`: the cluster `<prefix>-01`, its nodes `<prefix>-N<i>` everywhere in the model
    (owners, interfaces, the nodes' own records); a prefix outside the pattern is refused."""
    st = model.build("2022", 2, prefix="Q27ab12")
    assert st["cluster"] == "Q27ab12-01" and set(st["nodes"]) == {"Q27ab12-N1", "Q27ab12-N2"}
    text = json.dumps(st)
    assert "QA-CL-" not in text
    owners = {r["OwnerNode"] for r in st["classes"]["MSCluster_ResourceGroup"]["instances"]}
    assert owners <= {"Q27ab12-N1", "Q27ab12-N2"}
    for bad in ("../x", "a b", "-x", ""):
        with pytest.raises(ValueError):
            model.build("2022", 2, prefix=bad)
