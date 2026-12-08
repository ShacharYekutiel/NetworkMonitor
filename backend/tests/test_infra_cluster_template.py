"""[infra-S4] S4-03 the shipped template `windows_failover_cluster` (architecture § IT.9.2 / IT.9.6;
data-model § [infra-S4] Sets), on synthetic recorded-style WS-Man answers until the simulator has
root/MSCluster (S4-Q0; the per-fixture-version bind preview follows with it):

- loads in every file source and through the shipped registry: `applies_to: [service]`,
  `members: nodes / Name`, the `each_node` queries (ClusSvc, System log FailoverClustering with
  the `events` declaration: prefix Cluster, subject node), support ranges as windows_server;
- every query runs through its kind over the WS-Man client; the rows carry what the sets,
  sensors and rollups read; `csv_state` on a version without the class → `not_present` only;
- roles auto-add (owner item 16 default: not VMs, not core groups); the rollups count what they
  should (nodes not up, roles failed, VM roles failed, witness not online, networks / interfaces,
  cluster service stopped); a role owner change → exactly one `infra_attr_change` event, at the
  confirming collection; disks `used_pct` / `days_to_full`;
- the "Failover cluster" dashboard copies (DB)."""

# ruff: noqa: E501
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

from netmon.infra import kinds
from netmon.infra.collector.interface import ExecCtx, ResolvedQuery
from netmon.infra.collector.writer import compute_channel
from netmon.infra.sets import rules
from netmon.infra.sets.attrs import AttrTracker, StoredInstance, refresh_plan
from netmon.infra.sets.plan import classify
from netmon.templates import registry, schema2
from tests.conftest import requires_db
from tests.schema2_cases import load
from tests.test_infra_winrm_kinds import Endpoint, FakeSession, _items
from tests.test_infra_wsman import _fault

TID = "windows_failover_cluster"
LIB = Path(__file__).resolve().parents[1] / "netmon" / "templates" / "library" / "microsoft"
INVALID_CLASS = _fault(
    "w:InternalError", "The WS-Management service cannot process the request.",
    '<p:MSFT_WmiError xmlns:p="http://schemas.microsoft.com/wbem/wsman/1/wmi/root/cimv2/MSFT_WmiError">'
    "<p:error_Code>2147749904</p:error_Code><p:Message>Invalid class </p:Message></p:MSFT_WmiError>",
)  # fmt: skip

ROWS: dict[str, list[dict[str, Any]]] = {
    "Win32_OperatingSystem": [{"Caption": "Microsoft Windows Server 2022 Datacenter", "Version": "10.0.20348", "ProductType": "3"}],
    "MSCluster_Cluster": [{"Name": "CLU01", "Fqdn": "clu01.corp.example", "QuorumType": "Node and File Share Majority", "QuorumTypeValue": "3",
                           "QuorumPath": "\\\\fs01\\witness", "DynamicQuorumEnabled": "1", "ClusterFunctionalLevel": "11", "WitnessDynamicWeight": "1"}],
    "MSCluster_Node": [
        {"Name": "NODE1", "State": "0", "NodeWeight": "1", "DynamicWeight": "1", "NodeDrainStatus": "0", "NodeHighestVersion": "720907"},
        {"Name": "NODE2", "State": "2", "NodeWeight": "1", "DynamicWeight": "1", "NodeDrainStatus": "2", "NodeHighestVersion": "720907"},
    ],
    "MSCluster_ResourceGroup": [
        {"Name": "Cluster Group", "State": "0", "OwnerNode": "NODE1", "GroupType": "1", "IsCore": "true", "Priority": "3000"},
        {"Name": "SQL01", "State": "0", "OwnerNode": "NODE1", "GroupType": "104", "IsCore": "false", "Priority": "2000"},
        {"Name": "FS01", "State": "2", "OwnerNode": "NODE2", "GroupType": "100", "IsCore": "false", "Priority": "2000"},
        {"Name": "VM-APP01", "State": "2", "OwnerNode": "NODE2", "GroupType": "111", "IsCore": "false", "Priority": "2000"},
        {"Name": "VM-OFF", "State": "1", "OwnerNode": "NODE1", "GroupType": "111", "IsCore": "false", "Priority": "1000"},
        # owner's recheck: Server 2025's cluster-internal group, left out by default (finding 4)
        {"Name": "User Manager Group", "State": "0", "OwnerNode": "NODE2", "GroupType": "124", "IsCore": "false", "Priority": "1000"},
    ],
    "MSCluster_Resource": [
        {"Name": "File Share Witness", "Type": "File Share Witness", "State": "4", "OwnerGroup": "Cluster Group", "OwnerNode": "NODE1", "CoreResource": "true"},
        {"Name": "SQL Server", "Type": "SQL Server", "State": "2", "OwnerGroup": "SQL01", "OwnerNode": "NODE1", "CoreResource": "false"},
        {"Name": "FS01 share", "Type": "File Server", "State": "4", "OwnerGroup": "FS01", "OwnerNode": "NODE2", "CoreResource": "false"},
    ],
    "MSCluster_Network": [
        {"Name": "Cluster Network 1", "State": "3", "Role": "3", "Address": "192.0.2.0", "AddressMask": "255.255.255.0"},
        {"Name": "Cluster Network 2", "State": "1", "Role": "1", "Address": "198.51.100.0", "AddressMask": "255.255.255.0"},
        {"Name": "Storage", "State": "1", "Role": "0", "Address": "203.0.113.0", "AddressMask": "255.255.255.0"},  # not a cluster network: never counted
    ],
    "MSCluster_NetworkInterface": [
        {"Name": "NODE1 - Ethernet", "Node": "NODE1", "Network": "Cluster Network 1", "State": "3"},
        {"Name": "NODE2 - Ethernet", "Node": "NODE2", "Network": "Cluster Network 1", "State": "1"},
    ],
    "MSCluster_DiskPartition": [
        {"Path": "C:\\ClusterStorage\\Volume1", "VolumeLabel": "CSV1", "TotalSize": "102400", "FreeSpace": "10240",
         "VolumeGuid": "0f1e2d3c-0000-0000-0000-000000000001"},
    ],
    "MSCluster_ClusterSharedVolume": [{"Name": "Cluster Disk 1"}],
    "Win32_Service": [{"Name": "ClusSvc", "DisplayName": "Cluster Service", "State": "Running", "StartMode": "Auto",
                       "DelayedAutoStart": "false", "ProcessId": "1400"}],
    "Win32_NTLogEvent": [{"RecordNumber": "91", "TimeWritten": "2026-12-04T09:00:00Z", "EventCode": "1069", "EventType": "1",
                          "SourceName": "Microsoft-Windows-FailoverClustering", "Message": "Cluster resource 'FS01 share' failed."}],
}  # fmt: skip


def _tpl() -> dict[str, Any]:
    return load(yaml.safe_load((LIB / f"{TID}.yaml").read_text(encoding="utf-8")), "shipped")


def _handler(seen: list[str], missing: set[str] = frozenset()) -> Any:  # type: ignore[assignment]
    def handle(action: str, text: str, _body: bytes) -> Any:
        seen.append(text)
        cls = text.split(" FROM ", 1)[1].split(" ", 1)[0]
        if cls in missing:
            return 500, INVALID_CLASS
        return _items(*ROWS[cls])

    return handle


async def _run(missing: set[str] = frozenset()) -> tuple[dict[str, Any], list[str]]:  # type: ignore[assignment]
    seen: list[str] = []
    s = FakeSession(Endpoint(_handler(seen, missing)))
    out = {}
    for q in _tpl()["queries"]:
        var = q["variants"][0]
        rq = ResolvedQuery(1, q["id"], var["kind"], var["fields"], timeout_s=30)
        out[q["id"]] = await kinds.get(var["kind"]).execute(s, rq, ExecCtx())  # type: ignore[union-attr]
    return out, seen


# ------------------------------------------------------------------ loading
@pytest.mark.parametrize("source", ["shipped", "user", "community"])
def test_loads(source: str) -> None:
    t = load(yaml.safe_load((LIB / f"{TID}.yaml").read_text(encoding="utf-8")), source)
    assert t["requires"] == {"source": "winrm", "feature": "infra_servers"}
    assert t["applies_to"] == {"infra_kind": ["service"]}
    assert t["members"] == {"query": "nodes", "key": "Name", "match": "name"}
    assert {q["id"] for q in t["queries"] if q.get("each_node")} == {
        "cluster_service",
        "cluster_events",
    }
    ev = next(q for q in t["queries"] if q["id"] == "cluster_events")
    assert (ev["events"]["prefix"], ev["events"]["subject"], ev["events"]["source"]) == (
        "Cluster",
        "node",
        "source",
    )
    assert ev["variants"][0]["fields"]["sources"] == ["Microsoft-Windows-FailoverClustering"]
    ws = load(yaml.safe_load((LIB / "windows_server.yaml").read_text(encoding="utf-8")), source)
    assert (t["supported_versions"], t["support_phases"], t["best_effort_below"]) == (
        ws["supported_versions"],
        ws["support_phases"],
        ws["best_effort_below"],
    )
    for q in t["queries"]:
        # `cluster` has a 2012 R2 variant without ClusterFunctionalLevel (that property came in 2016)
        want = [">=6.3,<10.0", ">=10.0"] if q["id"] == "cluster" else [">=6.3"]
        assert q["source"] == "winrm" and [v["when"]["version"] for v in q["variants"]] == want, q[
            "id"
        ]
    cl = next(q for q in t["queries"] if q["id"] == "cluster")
    props = [v["fields"]["properties"] for v in cl["variants"]]
    assert "ClusterFunctionalLevel" not in props[0] and "ClusterFunctionalLevel" in props[1]
    assert set(props[1]) - set(props[0]) == {"ClusterFunctionalLevel"}
    # the variant actually chosen per version (the first `when` that matches wins)
    from netmon.infra.bindings import version as bv

    chosen = [
        bv.choose_variant(cl["variants"], v, None, "supported")
        for v in ((6, 3, 9600), (10, 0, 14393), (10, 0, 20348), (10, 0, 26100))
    ]
    assert chosen == [0, 1, 1, 1]


def test_shipped_registry_and_dashboard() -> None:
    reg = registry.build(registry.BUILTIN_DIR, None)
    assert TID in reg.service_by_id, reg.errors
    t = reg.service_by_id[TID]
    assert [d["id"] for d in t["dashboards"]] == ["cluster"]
    assert {v["id"] for v in t["views"]} == {
        "nodes",
        "roles",
        "resources",
        "networks",
        "interfaces",
        "disks",
    }
    assert schema2.template_digest(t)  # a digest of its own


# ------------------------------------------------------------------ queries through their kinds
async def test_every_query_and_the_rows() -> None:
    res, seen = await _run()
    assert {k: r.status for k, r in res.items()} == dict.fromkeys(res, "ok"), {
        k: r.message for k, r in res.items()
    }
    t = _tpl()
    for s in t["instance_sets"]:
        if s["query"] in ("cluster_service",):
            continue  # each_node rows gain `node` from the runtime (B2's planner), not the kind
        row = res[s["query"]].rows[0]
        for f in (s["key"], s["label"], *s["attributes"]):
            assert f in row, (s["id"], f)
    assert not any("CommandLine" in x for x in seen)
    # a version without MSCluster_ClusterSharedVolume: that query only is not_present
    res, _ = await _run({"MSCluster_ClusterSharedVolume"})
    assert res["csv_state"].status == "not_present"
    assert all(r.status == "ok" for k, r in res.items() if k != "csv_state")


async def test_sets_rollups_and_sensors() -> None:
    from netmon.infra.winrm.run import value

    t = _tpl()
    sets = {s["id"]: s for s in t["instance_sets"]}
    rows = {cls: [{k: value(v) for k, v in r.items()} for r in rs] for cls, rs in ROWS.items()}
    # roles auto-add (owner item 16 default): not VMs (GroupType 111), not the core groups
    roles = sets["roles"]
    added = [
        r["Name"]
        for r in rows["MSCluster_ResourceGroup"]
        if rules.auto_add_matches(roles["auto_add"], roles.get("exclude"), r)
    ]
    assert added == ["SQL01", "FS01"]
    assert roles["track"] == ["OwnerNode"]

    def count(rollup: str, rs: list[dict[str, Any]]) -> int:
        r = next(x for x in t["rollups"] if x["id"] == rollup)
        where = r["channels"][0]["compute"]["where"]
        return sum(1 for x in rs if rules.rules_match_all(where, x))

    assert count("nodes_not_up", rows["MSCluster_Node"]) == 1  # NODE2 paused
    assert count("roles_failed", rows["MSCluster_ResourceGroup"]) == 2  # FS01 + VM-APP01
    assert (
        count("vm_roles_failed", rows["MSCluster_ResourceGroup"]) == 1
    )  # VM-APP01 (VM-OFF is off, not failed)
    assert count("resources_failed", rows["MSCluster_Resource"]) == 2
    assert count("witness_not_online", rows["MSCluster_Resource"]) == 1
    assert count("networks_not_up", rows["MSCluster_Network"]) == 1  # Storage (role 0) never counts
    assert count("interfaces_failed", rows["MSCluster_NetworkInterface"]) == 1
    svc = [{"node": "NODE1", "State": "Running"}, {"node": "NODE2", "State": "Stopped"}]
    assert count("cluster_service_stopped", svc) == 1
    # owner finding 3: ClusSvc hidden from the account (its own service descriptor) leaves the
    # set empty; "0 stopped" alone would be a false green, the `visible` channel warns
    stopped = next(x for x in t["rollups"] if x["id"] == "cluster_service_stopped")
    vis = next(c for c in stopped["channels"] if c["key"] == "visible")
    from netmon.infra.collector.writer import channel_status

    bounds = {k: vis.get(k) for k in ("warning_min", "warning_max", "down_min", "down_max")}
    assert channel_status(compute_channel(vis, [], {}, 0.0).value, bounds) == "warning"
    assert channel_status(compute_channel(vis, svc, {}, 0.0).value, bounds) == "up"
    # node / role state maps
    node_ch = sets["nodes"]["sensor"]["channels"][0]
    assert [compute_channel(node_ch, [r], {}, 0.0).status for r in rows["MSCluster_Node"]] == [
        "up",
        "warning",
    ]
    role_ch = roles["sensor"]["channels"][0]
    assert [
        compute_channel(role_ch, [r], {}, 0.0).status for r in rows["MSCluster_ResourceGroup"][:3]
    ] == ["up", "up", "down"]
    # disks: used % and days to full
    chans = {c["key"]: c for c in sets["disks"]["sensor"]["channels"]}
    disk = rows["MSCluster_DiskPartition"][0]
    assert compute_channel(chans["used_pct"], [disk], {}, 0.0).value == 90.0
    assert "days_to_full" in chans and chans["days_to_full"]["compute"]["op"] == "forecast_days"
    # quorum sensor: from MSCluster_Node (MSCluster_Cluster is denied to read-only access)
    q = next(s for s in t["sensors"] if s["id"] == "quorum")
    assert q["availability"] is True and q["query"] == "nodes"
    node_rows = [dict(r) for r in rows["MSCluster_Node"]]
    node_rows[1]["DynamicWeight"] = 0  # dynamic quorum took the paused node's vote
    vals = {c["key"]: compute_channel(c, node_rows, {}, 0.0).value for c in q["channels"]}
    assert vals == {"readable": 2.0, "node_votes": 1.0, "configured_votes": 2.0}


def test_nothing_monitored_reads_the_cluster_class() -> None:
    """Owner finding 1: MSCluster_Cluster is denied as a whole to a read-only cluster account.
    No sensor, set or rollup reads the `cluster` query (so it is never collected: the planner
    schedules only queries something reads; the bind reads it when it can), and it carries the
    right to grant in its own words."""
    t = _tpl()
    used = {s["query"] for s in t["sensors"]} | {s["query"] for s in t["instance_sets"]}
    assert "cluster" not in used
    sets = {s["id"]: s["query"] for s in t["instance_sets"]}
    assert all(sets[r["set"]] != "cluster" for r in t["rollups"])
    cl = next(q for q in t["queries"] if q["id"] == "cluster")
    assert "Grant-ClusterAccess -Full" in cl["grant"]["en"] and cl["grant"]["he"]
    assert all("QuorumPath" not in v["fields"]["properties"] for v in cl["variants"])


def test_role_owner_change_is_one_event_at_confirmation() -> None:
    t = _tpl()
    spec = next(s for s in t["instance_sets"] if s["id"] == "roles")
    t0 = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
    stored = {"SQL01": StoredInstance(1, "SQL01", "SQL01", {"State": 0, "OwnerNode": "NODE1", "GroupType": 104, "IsCore": False, "Priority": 2000},
                                      True, t0, sensor_id=11)}  # fmt: skip
    tracker = AttrTracker()
    events = []
    for i, owner in enumerate(["NODE1", "NODE2", "NODE2", "NODE2"]):
        row = {
            "Name": "SQL01",
            "State": 0,
            "OwnerNode": owner,
            "GroupType": 104,
            "IsCore": False,
            "Priority": 2000,
        }
        _, kept = classify(spec, [row])
        _ups, evs = refresh_plan(5, spec, stored, kept, t0 + timedelta(minutes=i), 3600, tracker)
        events += evs
    assert len(events) == 1
    ev = events[0]
    assert (ev.field, ev.old, ev.new, ev.key) == ("OwnerNode", "NODE1", "NODE2", "SQL01")
    assert stored["SQL01"].attributes["OwnerNode"] == "NODE2"


# ------------------------------------------------------------------ dashboard copy
@requires_db
async def test_dashboard_copies(rt: Any, admin: Any) -> None:
    rt.features.values["infra_servers"] = True
    rt.features.values["dashboards"] = True
    try:
        r = await admin.get(f"/api/device-templates/{TID}/dashboards")
        assert r.status_code == 200, r.text
        assert [d["id"] for d in r.json()["items"]] == ["cluster"]
        r = await admin.post(
            f"/api/device-templates/{TID}/dashboards/cluster/copy",
            json={"owner": {"kind": "personal"}},
        )
        assert r.status_code == 201, r.text
        r = await admin.post(f"/api/dashboards/{r.json()['id']}/data", json={"variables": {}})
        assert r.status_code == 200, r.text
    finally:
        rt.features.values.pop("infra_servers", None)
        rt.features.values.pop("dashboards", None)


def test_snapshot_carries_members_and_each_node() -> None:
    from netmon.infra.bindings import resolve

    t = _tpl()
    snap = resolve.resolve(t, resolve.validate_params(t, {}))
    assert snap["members"] == {"query": "nodes", "key": "Name", "match": "name"}
    assert {q["id"] for q in snap["queries"] if q.get("each_node")} == {
        "cluster_service",
        "cluster_events",
    }
    assert "facts" not in snap


# ------------------------------------------------------------------ upgrade v1 -> v2 (owner's DAG preview)
def _upgrade_from_v1(v: int = 1) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    from types import SimpleNamespace

    from netmon.infra.bindings import resolve, upgrade

    prev = (
        Path(__file__).resolve().parent / "fixtures/templates_infra/previous" / f"{TID}-v{v}.yaml"
    )
    old = load(yaml.safe_load(prev.read_text(encoding="utf-8")), "shipped")
    params = {p["key"]: p.get("default") for p in old["params"]}
    b = SimpleNamespace(
        id=1, resolved=resolve.resolve(old, params), params=params,
        template_version=old["version"], upgrade=None,
    )  # fmt: skip
    pv, _snap = upgrade.preview(b, [], _tpl())
    return old, _tpl(), pv


def test_upgrade_from_v1() -> None:
    """Version 2 (owner's DAG preview): the `cluster` query asks fewer properties (no sensor reads
    it), `resources` asks CoreResource; the quorum sensor's channels change (from MSCluster_Node);
    the resources set and the witness / cluster-service rollups change. Nothing else."""
    old, new, pv = _upgrade_from_v1()
    assert (old["version"], new["version"]) == (
        1,
        3,
    )  # v2's changes plus v3's (test_upgrade_from_v2)
    assert sorted(pv["queries_changed"], key=lambda x: x["id"]) == sorted(
        [{"id": "cluster", "change": "changed"}, {"id": "resources", "change": "changed"}]
        + [{"id": q, "change": "changed"} for q in V3_QUERIES_CHANGED],
        key=lambda x: x["id"],
    ), pv["queries_changed"]
    for k in (
        "params_removed",
        "params_changed",
        "dashboards_changed",
    ):
        assert pv[k] == [], (k, pv[k])
    assert [p["key"] for p in pv["params_added"]] == V3_PARAMS_ADDED
    assert pv["views_changed"] == V3_VIEWS_CHANGED
    assert pv["sets_added"] == []
    assert sorted(pv["sets_changed"]) == sorted({"resources", *V3_SETS_CHANGED})  # CoreResource
    # the quorum sensor is still fed (now by `nodes`); nothing added, no threshold moved
    assert (pv["sensors_added"], pv["sensors_unfed"], pv["thresholds_changed"]) == ([], [], [])
    assert pv["only_adds"] is False  # changed queries / sensors: a manual upgrade
    old_q = next(x for x in old["sensors"] if x["id"] == "quorum")
    new_q = next(x for x in new["sensors"] if x["id"] == "quorum")
    assert (old_q["query"], new_q["query"]) == ("cluster", "nodes")
    assert {c["key"] for c in new_q["channels"]} == {"readable", "node_votes", "configured_votes"}


# ------------------------------------------------------------------ v3: the views name the enumerations (owner's recheck)
V3_VIEWS_CHANGED = ["nodes", "roles", "resources", "networks", "interfaces"]
V3_PARAMS_ADDED = ["include_internal_roles"]  # finding 4
V3_SETS_CHANGED = ["roles", "networks"]  # finding 4: the gated exclude rule; 5: the address
V3_QUERIES_CHANGED = ["networks"]  # finding 5: Address, AddressMask


def _column(t: dict[str, Any], view: str, field: str) -> dict[str, Any]:
    v = next(x for x in t["views"] if x["id"] == view)
    return next(c for c in v["columns"] if c["field"] == field)


def test_views_name_the_enumerations() -> None:
    """Owner's recheck finding 1 / 2: every MSCluster_* enumeration a view shows has its text (en / he,
    per the class documentation); an unknown value shows its number (the UI); NodeHighestVersion is
    major << 16 | minor."""
    t = _tpl()

    def en(view: str, field: str) -> dict[str, str]:
        return {k: x["en"] for k, x in _column(t, view, field)["map"].items()}

    assert en("nodes", "attr.State") == {
        "-1": "Unknown",
        "0": "Up",
        "1": "Down",
        "2": "Paused",
        "3": "Joining",
    }
    assert en("nodes", "attr.NodeDrainStatus") == {
        "0": "Not initiated",
        "1": "In progress",
        "2": "Completed",
        "3": "Failed",
    }
    assert _column(t, "nodes", "attr.NodeHighestVersion")["format"] == "packed_version"
    assert en("roles", "attr.State") == {
        "-1": "Unknown",
        "0": "Online",
        "1": "Offline",
        "2": "Failed",
        "3": "Partial online",
        "4": "Pending",
    }
    types = en("roles", "attr.GroupType")
    assert (types["1"], types["2"], types["111"], types["114"]) == (
        "Cluster group",
        "Available storage",
        "Virtual machine",
        "Scale-out file server",
    )
    assert "124" not in types  # not documented: the number is shown
    assert en("resources", "attr.State") == {
        "-1": "Unknown", "0": "Inherited", "1": "Initializing", "2": "Online", "3": "Offline", "4": "Failed",
        "128": "Pending", "129": "Online pending", "130": "Offline pending",
    }  # fmt: skip
    assert en("networks", "attr.State") == {
        "-1": "Unknown",
        "0": "Unavailable",
        "1": "Down",
        "2": "Partitioned",
        "3": "Up",
    }
    assert en("networks", "attr.Role") == {
        "0": "None",
        "1": "Cluster only",
        "2": "Client only",
        "3": "Cluster and client",
    }
    assert en("interfaces", "attr.State") == {
        "-1": "Unknown",
        "0": "Unavailable",
        "1": "Failed",
        "2": "Unreachable",
        "3": "Up",
    }
    # every text has its Hebrew; the maps agree with what the sensors and rollups count
    for v in t["views"]:
        for c in v["columns"]:
            for x in (c.get("map") or {}).values():
                assert x["en"] and x["he"], (v["id"], c["field"])
    assert en("resources", "attr.State")["4"] == "Failed"  # resources_failed counts State 4
    assert en("networks", "attr.State")["3"] == "Up"  # networks_not_up: State != 3
    assert {
        k for k, x in en("interfaces", "attr.State").items() if x in ("Failed", "Unreachable")
    } == {"1", "2"}
    # NodeHighestVersion of the owner's Server 2025 cluster: 786438 = 12 << 16 | 6
    assert (786438 >> 16, 786438 & 0xFFFF) == (12, 6)


def test_roles_view_shows_every_roles_state() -> None:
    """Owner's recheck finding 3: the roles view's Status was the instance sensor's status, and the
    core groups (Cluster Group, Available Storage) have no sensor (owner item 16), so it read "—"
    for them. The view shows the role's own State (every row has it) and no sensor column."""
    t = _tpl()
    v = next(x for x in t["views"] if x["id"] == "roles")
    fields = [c["field"] for c in v["columns"]]
    assert fields == ["label", "attr.State", "attr.OwnerNode", "attr.GroupType"]
    assert not any(f == "status" or f.startswith("channel.") for f in fields)
    assert v["default_sort"] == [{"field": "attr.State", "dir": "desc"}]
    assert v["card_fields"] == ["attr.State", "attr.OwnerNode"]
    # the owner's DAG: both core groups are rows without a sensor, and their State has its text
    roles = next(s for s in t["instance_sets"] if s["id"] == "roles")
    dag = [
        {"Name": "Cluster Group", "State": 0, "GroupType": 1, "IsCore": True},
        {"Name": "Available Storage", "State": 1, "GroupType": 2, "IsCore": True},
    ]
    assert not any(rules.auto_add_matches(roles["auto_add"], None, r) for r in dag)
    states = _column(t, "roles", "attr.State")["map"]
    assert [states[str(r["State"])]["en"] for r in dag] == ["Online", "Offline"]


def test_networks_show_their_subnet() -> None:
    """Owner's recheck finding 5: MSCluster_Network Address / AddressMask (Get-ClusterNetwork's
    Address column) are read and shown, as address columns (blanked on kiosks)."""
    t = _tpl()
    q = next(x for x in t["queries"] if x["id"] == "networks")
    assert q["variants"][0]["fields"]["properties"] == [
        "Name",
        "State",
        "Role",
        "Address",
        "AddressMask",
    ]
    s = next(x for x in t["instance_sets"] if x["id"] == "networks")
    assert s["attributes"] == ["State", "Role", "Address", "AddressMask"]
    cols = {c["field"]: c for c in next(v for v in t["views"] if v["id"] == "networks")["columns"]}
    assert cols["attr.Address"]["address"] is True and cols["attr.AddressMask"]["address"] is True


def test_upgrade_from_v2() -> None:
    """Version 3 (owner's recheck): the views (findings 1-3), the param include_internal_roles (off)
    and the roles set's gated exclude rule (finding 4); no sensor, rollup or threshold changes."""
    old, new, pv = _upgrade_from_v1(2)
    assert (old["version"], new["version"]) == (2, 3)
    assert pv["views_changed"] == V3_VIEWS_CHANGED, pv["views_changed"]
    assert [p["key"] for p in pv["params_added"]] == V3_PARAMS_ADDED
    assert all(p["default"] is False and not p["needs_value"] for p in pv["params_added"])
    assert pv["sets_changed"] == V3_SETS_CHANGED
    assert [q["id"] for q in pv["queries_changed"]] == V3_QUERIES_CHANGED
    for k in (
        "sensors_added",
        "sensors_unfed",
        "thresholds_changed",
        "sets_added",
        "dashboards_changed",
        "params_removed",
        "params_changed",
    ):
        assert pv[k] == [], (k, pv[k])
    assert old["rollups"] == new["rollups"] and old["sensors"] == new["sensors"]


def test_internal_roles_left_out_unless_asked() -> None:
    """Owner's recheck finding 4: GroupType 124 ("User Manager Group", Server 2025), which
    Get-ClusterGroup and Failover Cluster Manager hide, is left out of the roles set by default
    (param include_internal_roles, off); on, it is listed (and auto-added like any role)."""
    from netmon.infra.bindings import resolve

    t = _tpl()
    dag = [
        {"Name": "Available Storage", "State": 1, "OwnerNode": "N1", "GroupType": 2, "IsCore": True, "Priority": 1000},
        {"Name": "Cluster Group", "State": 0, "OwnerNode": "N1", "GroupType": 1, "IsCore": True, "Priority": 3000},
        {"Name": "User Manager Group", "State": 0, "OwnerNode": "N2", "GroupType": 124, "IsCore": False, "Priority": 1000},
    ]  # fmt: skip
    for on, want_rows, want_added in (
        (False, ["Available Storage", "Cluster Group"], []),
        (
            True,
            ["Available Storage", "Cluster Group", "User Manager Group"],
            ["User Manager Group"],
        ),
    ):
        params = resolve.validate_params(t, {} if not on else {"include_internal_roles": True})
        assert params["include_internal_roles"] is on
        snap = resolve.resolve(t, params)
        spec = next(s for s in snap["instance_sets"] if s["id"] == "roles")
        assert all("unless" not in r for r in spec["exclude"] or [])
        dropped, kept = classify(spec, dag)
        assert [c.label for c in kept] == want_rows
        assert dropped["excluded"] == (0 if on else 1)
        assert [c.label for c in kept if c.match] == want_added
