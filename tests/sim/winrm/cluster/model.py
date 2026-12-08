"""[infra-S4] S4-Q0 — the shared failover-cluster model of the multi-node WS-Man simulator
(architecture § IT.9.8; tests/sim/winrm/cluster/README.md).

One JSON **state file** holds the cluster that every node instance answers from: the `root/MSCluster` classes, the
cluster's security descriptor (as ACEs), and per node: down or not, the `ClusSvc` state and the node's own
FailoverClustering records of its System log. The node instances (`node.py`) read it on every request; the launcher
(`server.py`) and the pytest fixture (`backend/tests/conftest_winrm.py`) change it through :func:`update` (an
exclusive lock on ``<state>.lock``, written atomically) — scripted failover, node down, paused node, failed
resource, lost witness, evicted / added node, stopped cluster service.

**SYNTHETIC.** Every class, property, value and per-version difference here was written from Microsoft's
documentation as the team remembers it; nothing was recorded from a real cluster and all of it is **unverified**
per Windows version (IT.9.2, IT.9.9). Names are invented (`QA-CL-01`, `QA-CL-N1`), there are no IP addresses,
GUIDs are uuid5 of names, SIDs use the made-up domain identifier S-1-5-21-1111111111-2222222222-3333333333.
Standard library only.
"""

from __future__ import annotations

import contextlib
import copy
import fcntl
import json
import os
import re
import struct
import tempfile
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

FORMAT = "netmon-winrm-cluster/1"
NS = uuid.UUID("3c7a2f60-9d1e-4b5a-8e44-0a7e00000004")
NAMESPACE = "root/MSCluster"
CLUSTER = "QA-CL-01"
PREFIX = "QA-CL"  # the default name prefix: cluster `<prefix>-01`, nodes `<prefix>-N1` …
PREFIX_RE = re.compile(r"^[A-Za-z][A-Za-z0-9-]{0,40}$")
DNS_SUFFIX = "example.test"
SOURCE = "Microsoft-Windows-FailoverClustering"
DOMAIN_SID = "S-1-5-21-1111111111-2222222222-3333333333"
ADMINISTRATORS = "S-1-5-32-544"
SYSTEM = "S-1-5-18"
GROUP_SID = f"{DOMAIN_SID}-1201"  # EXAMPLE\qa-cluster-admins (used by the "full access through a group" ACE)
GROUP_NAME = "qa-cluster-admins"
# NT SERVICE\ClusSvc (a service SID, S-1-5-80-<hash of the name>; this hash is made up): real clusters probably
# grant it full access (unverified); the product must not read it as a group (no note)
CLUSSVC_SID = "S-1-5-80-3001003001-3002003002-3003003003-3004003004-3005003005"

# The cluster access masks (unverified: CLUSAPI_READ_ACCESS 0x1, CLUSAPI_CHANGE_ACCESS 0x2; "Full Control" = 0x3).
READ_MASK = 0x1
FULL_MASK = 0x3
ALLOW, DENY = 0x00, 0x01

# profile → (account, RID, cluster access in the default descriptor: "read" | "full" | None).
# The S3 profiles keep their meaning on every node; the cluster ones are added by node.py.
CLUSTER_PROFILES: dict[str, str] = {
    "cluster_read": "qa-cl-read",  # Grant-ClusterAccess -ReadOnly: a read ACE in the descriptor
    "cluster_none": "qa-cl-none",  # no cluster access: 0x80041003 on root/MSCluster only
    "cluster_full": "qa-cl-full",  # a full-access ACE for the account itself (→ excess "cluster full access")
}
RIDS: dict[str, int] = {
    "qa-nonadmin": 1105, "qa-local-admin": 1106, "qa-domain-admin": 1107, "qa-no-wmi-acl": 1108, "qa-no-rmu": 1109,
    "qa-cl-read": 1110, "qa-cl-none": 1111, "qa-cl-full": 1112, "qa-no-scm": 1113, "qa-no-svc-config": 1114,
}  # fmt: skip
DEFAULT_ACCESS: dict[str, str] = {
    "qa-nonadmin": "read", "qa-local-admin": "read", "qa-cl-read": "read",
}  # fmt: skip
# qa-cl-full's full ACE is added only with `build(..., full_ace=True)` (launcher `--full-ace`): the product cannot
# tell a user SID from a group's, so that ACE gives every other account the note cluster_access_via_group_unknown

# version → (cluster functional level, the descriptor's property name, has ClusterFunctionalLevel)
# Synthetic per-version choices for the tests (NOT facts about Windows): 2012 R2 names the descriptor
# `SecurityDescriptor` (the product's second guess) and has no ClusterFunctionalLevel; the others name it
# `Security_Descriptor` (the first guess).
VERSIONS: dict[str, tuple[int, str, bool]] = {
    "2012r2": (8, "SecurityDescriptor", False),
    "2016": (9, "Security_Descriptor", True),
    "2019": (10, "Security_Descriptor", True),
    "2022": (11, "Security_Descriptor", True),
    "2025": (12, "Security_Descriptor", True),
}

RESOURCE_PROPERTIES = [
    "Caption", "Description", "InstallDate", "Name", "Status", "Characteristics", "Flags", "CoreResource",
    "CryptoCheckpoints", "DeadlockTimeout", "DeleteRequiresAllNodes", "EmbeddedFailureAction", "Id",
    "IsAlivePollInterval", "IsClusterSharedVolume", "LastOperationStatusCode", "LocalQuorumCapable",
    "LooksAlivePollInterval", "MonitorProcessId", "OwnerGroup", "OwnerNode", "PendingTimeout", "PersistentState",
    "PrivateProperties", "QuorumCapable", "RegistryCheckpoints", "RequiredDependencyClasses",
    "RequiredDependencyTypes", "ResourceClass", "ResourceSpecificData1", "ResourceSpecificData2",
    "ResourceSpecificStatus", "RestartAction", "RestartDelay", "RestartPeriod", "RestartThreshold",
    "RetryPeriodOnFailure", "SeparateMonitor", "State", "StatusInformation", "Subclass", "Type",
]  # fmt: skip

PROPERTIES: dict[str, list[str]] = {
    "MSCluster_Cluster": ["Name", "Fqdn", "QuorumType", "QuorumTypeValue", "QuorumPath", "DynamicQuorumEnabled",
                          "WitnessDynamicWeight", "ClusterFunctionalLevel"],
    "MSCluster_Node": ["Name", "State", "NodeWeight", "DynamicWeight", "NodeDrainStatus", "NodeHighestVersion",
                       "NodeLowestVersion", "BuildNumber"],
    "MSCluster_ResourceGroup": ["Name", "State", "OwnerNode", "GroupType", "IsCore", "Priority", "PersistentState"],
    # the owner's real class (a read-only account, Get-CimInstance on a node of a 3-node Server cluster,
    # 2026-12-07): the source of truth for this class (there is no `IsCoreResource`; it is `CoreResource`)
    "MSCluster_Resource": RESOURCE_PROPERTIES,
    # Address / AddressMask: the network's subnet (synthetic: no address is written, they stay null)
    "MSCluster_Network": ["Name", "State", "Role", "Address", "AddressMask"],
    "MSCluster_NetworkInterface": ["Name", "Node", "Network", "Adapter", "State"],
    "MSCluster_DiskPartition": ["Path", "VolumeLabel", "TotalSize", "FreeSpace", "VolumeGuid", "FileSystem"],
    "MSCluster_ClusterSharedVolume": ["Name", "Caption"],
}  # fmt: skip

# class → "full": only an account with full cluster access (its own full ACE, or an administrator) may
# enumerate it; any other class answers every account that may read root/MSCluster ("all")
CLASS_ACCESS: dict[str, str] = {"MSCluster_Cluster": "full"}

NODE_UP, NODE_DOWN, NODE_PAUSED = 0, 1, 2
GROUP_ONLINE, GROUP_OFFLINE, GROUP_FAILED, GROUP_PARTIAL = 0, 1, 2, 3
RES_ONLINE, RES_OFFLINE, RES_FAILED = 2, 3, 4
IF_FAILED, IF_UP = 1, 3
WITNESS_TYPES = ("File Share Witness", "Cloud Witness")
CLUSTER_GROUP = "Cluster Group"

# Initial System-log FailoverClustering records of the first nodes (synthetic; RecordNumber assigned per node)
INITIAL_EVENTS: dict[int, list[tuple[int, int, str, str]]] = {
    # node index → [(EventType 1 error / 2 warning / 3 information, EventCode, TimeWritten, message)]
    0: [(3, 1201, "2026-12-03T21:00:00Z", "The Cluster service successfully brought the clustered role 'QA-SQL01' "
                                          "online.")],
    1: [(2, 1126, "2026-12-03T21:30:00Z", "Cluster network interface 'QA-CL-N2 - Ethernet 2' for cluster node "
                                          "'QA-CL-N2' on network 'Cluster Network 2' is unreachable by at least one "
                                          "other cluster node attached to the network."),
        (1, 1069, "2026-12-03T21:40:00Z", "Cluster resource 'QA-FS01 File Server' of type 'File Server' in "
                                          "clustered role 'QA-FS01' failed.")],
}  # fmt: skip


def guid(*parts: str) -> str:
    return str(uuid.uuid5(NS, "/".join(parts)))


def node_names(n: int, prefix: str = PREFIX) -> list[str]:
    return [f"{prefix}-N{i + 1}" for i in range(n)]


def cluster_name(prefix: str = PREFIX) -> str:
    return f"{prefix}-01"


def account_sid(account: str) -> str:
    return f"{DOMAIN_SID}-{RIDS[account]}"


# ------------------------------------------------------------------------------------------------ build
def _row(cls: str, **values: Any) -> dict[str, Any]:
    return {p: values.get(p) for p in PROPERTIES[cls]}


def build(version: str, n: int = 3, full_ace: bool = False, prefix: str = PREFIX) -> dict[str, Any]:
    """The initial state of an `n`-node cluster on `version` (deterministic: no clock, no randomness).
    `full_ace`: the descriptor also grants `qa-cl-full` (profile `cluster_full`) full access; `prefix`: the
    cluster's and nodes' names (a run of its own: E2E specs share one database)."""
    if not PREFIX_RE.match(prefix):
        raise ValueError(f"prefix must match {PREFIX_RE.pattern}")
    clu = cluster_name(prefix)
    if version not in VERSIONS:
        raise ValueError(f"unknown cluster version {version!r} (known: {sorted(VERSIONS)})")
    if not 1 <= n <= 16:
        raise ValueError("the simulator runs 1 to 16 nodes")
    level, sd_prop, has_level = VERSIONS[version]
    names = node_names(n, prefix)
    owner = lambda i: names[i % n]  # noqa: E731
    groups = [
        # name, GroupType (synthetic: 1 cluster, 2 available storage, 5 file server, 102 generic, 111 VM), IsCore, owner
        (CLUSTER_GROUP, 1, True, owner(0)),
        ("Available Storage", 2, True, owner(0)),
        ("QA-SQL01", 102, False, owner(0)),
        ("QA-FS01", 5, False, owner(1)),
        ("QA-VM01", 111, False, owner(2)),
    ]
    g_rows = [_row("MSCluster_ResourceGroup", Name=g, State=GROUP_ONLINE, OwnerNode=o, GroupType=t, IsCore=core,
                   Priority=3000 if t == 111 else 2000, PersistentState=1) for g, t, core, o in groups]  # fmt: skip
    resources = [
        # name, Type, group, core
        ("Cluster Name", "Network Name", CLUSTER_GROUP, True),
        ("Cluster IP Address", "IP Address", CLUSTER_GROUP, True),
        ("File Share Witness", "File Share Witness", CLUSTER_GROUP, True),
        ("Cluster Disk 1", "Physical Disk", "Available Storage", False),
        ("QA-SQL01 SQL Server", "SQL Server", "QA-SQL01", False),
        ("Cluster Disk 2", "Physical Disk", "QA-SQL01", False),
        ("QA-FS01 File Server", "File Server", "QA-FS01", False),
        ("Virtual Machine QA-VM01", "Virtual Machine", "QA-VM01", False),
    ]
    g_owner = {g: o for g, _t, _c, o in groups}
    r_rows = [_row("MSCluster_Resource", Name=r, Type=t, State=RES_ONLINE, OwnerGroup=g, OwnerNode=g_owner[g],
                   CoreResource=core, ResourceClass=1 if t == "Physical Disk" else 0, Caption=r, Id=guid("resource", r),
                   IsClusterSharedVolume=False, PersistentState=True, QuorumCapable=t in WITNESS_TYPES + ("Physical Disk",),
                   Characteristics=0, Flags=1 if core else 0)
              for r, t, g, core in resources]  # fmt: skip
    networks = [("Cluster Network 1", 3, 3), ("Cluster Network 2", 3, 1), ("Cluster Network 3", 1, 0)]
    n_rows = [_row("MSCluster_Network", Name=nm, State=st, Role=role) for nm, st, role in networks]
    i_rows = []
    for node in names:
        for nm, adapter in (("Cluster Network 1", "Ethernet"), ("Cluster Network 2", "Ethernet 2")):
            i_rows.append(_row("MSCluster_NetworkInterface", Name=f"{node} - {adapter}", Node=node, Network=nm,
                               Adapter=adapter, State=IF_UP))  # fmt: skip
    gib_mb = 1024
    disks = [
        # path, label, total MB, free MB
        ("C:\\ClusterStorage\\Volume1", "CSV1", 2048 * gib_mb, 1536 * gib_mb),
        ("C:\\ClusterStorage\\Volume2", "CSV2", 1024 * gib_mb, 92 * gib_mb),  # 91 % used: warning
        ("Q:", "SQLData", 512 * gib_mb, 300 * gib_mb),
    ]
    d_rows = [_row("MSCluster_DiskPartition", Path=p, VolumeLabel=lab, TotalSize=tot, FreeSpace=free,
                   VolumeGuid=guid("disk", p), FileSystem="CSVFS" if p.startswith("C:") else "NTFS")
              for p, lab, tot, free in disks]  # fmt: skip
    csv_rows = [_row("MSCluster_ClusterSharedVolume", Name=f"Cluster Disk {i}", Caption=f"Cluster Disk {i}")
                for i in (3, 4)]  # fmt: skip
    build_no = {"2012r2": 9600, "2016": 14393, "2019": 17763, "2022": 20348, "2025": 26100}[version]
    node_rows = [_row("MSCluster_Node", Name=nm, State=NODE_UP, NodeWeight=1, DynamicWeight=1, NodeDrainStatus=0,
                      NodeHighestVersion=(level << 16) | 8, NodeLowestVersion=(level << 16) | 8, BuildNumber=build_no)
                 for nm in names]  # fmt: skip
    cluster_props = list(PROPERTIES["MSCluster_Cluster"])
    if not has_level:
        cluster_props.remove("ClusterFunctionalLevel")
    cluster_props.append(sd_prop)
    c_row = {p: v for p, v in {
        "Name": clu, "Fqdn": f"{clu}.{DNS_SUFFIX}", "QuorumType": "Node and File Share Majority",
        "QuorumTypeValue": 3, "QuorumPath": "\\\\qa-fsw.example.test\\qa-witness$", "DynamicQuorumEnabled": 1,
        "WitnessDynamicWeight": 1 if n % 2 == 0 else 0, "ClusterFunctionalLevel": level, sd_prop: None,
    }.items() if p in cluster_props}  # fmt: skip
    classes = {
        "MSCluster_Cluster": {"properties": cluster_props, "instances": [c_row]},
        "MSCluster_Node": {"properties": PROPERTIES["MSCluster_Node"], "instances": node_rows},
        "MSCluster_ResourceGroup": {"properties": PROPERTIES["MSCluster_ResourceGroup"], "instances": g_rows},
        "MSCluster_Resource": {"properties": PROPERTIES["MSCluster_Resource"], "instances": r_rows},
        "MSCluster_Network": {"properties": PROPERTIES["MSCluster_Network"], "instances": n_rows},
        "MSCluster_NetworkInterface": {"properties": PROPERTIES["MSCluster_NetworkInterface"], "instances": i_rows},
        "MSCluster_DiskPartition": {"properties": PROPERTIES["MSCluster_DiskPartition"], "instances": d_rows},
        "MSCluster_ClusterSharedVolume": {"properties": PROPERTIES["MSCluster_ClusterSharedVolume"],
                                          "instances": csv_rows},
    }  # fmt: skip
    if version == "2012r2":
        classes["MSCluster_ClusterSharedVolume"]["properties"] = ["Name"]  # synthetic: no Caption
        for r in csv_rows:
            r.pop("Caption", None)
    aces = [{"type": "allow", "mask": FULL_MASK, "sid": ADMINISTRATORS, "who": "BUILTIN\\Administrators"},
            {"type": "allow", "mask": FULL_MASK, "sid": SYSTEM, "who": "NT AUTHORITY\\SYSTEM"},
            {"type": "allow", "mask": FULL_MASK, "sid": CLUSSVC_SID, "who": "NT SERVICE\\ClusSvc"}]  # fmt: skip
    access_of = dict(DEFAULT_ACCESS, **({"qa-cl-full": "full"} if full_ace else {}))
    for account, access in access_of.items():
        aces.append({"type": "allow", "mask": FULL_MASK if access == "full" else READ_MASK,
                     "sid": account_sid(account), "who": f"EXAMPLE\\{account}"})  # fmt: skip
    nodes: dict[str, Any] = {}
    for i, nm in enumerate(names):
        nodes[nm] = {"down": False, "clussvc": "Running", "events": []}
        for et, code, t, msg in INITIAL_EVENTS.get(i, []):
            _add_event(nodes[nm], nm, et, code, msg.replace("QA-CL-", f"{prefix}-"), t)
    return {
        "format": FORMAT,
        "synthetic": True,
        "version": version,
        "cluster": clu,
        "dns_suffix": DNS_SUFFIX,
        "classes": classes,
        "sd": {"property": sd_prop, "readable_by": "all", "aces": aces},
        # which root/MSCluster classes an account without full cluster access may enumerate: the owner's
        # real cluster (2026-12-07) denies MSCluster_Cluster as a whole to a `Grant-ClusterAccess -ReadOnly`
        # account (`-Property Name` alone is denied too), while nodes, groups, resources, networks,
        # interfaces, disks and CSVs answer
        "class_access": dict(CLASS_ACCESS),
        "nodes": nodes,
        "seq": 0,
    }


def from_capture(doc: dict[str, Any]) -> dict[str, Any]:
    """The initial state from a `netmon infra-capture` file of a cluster binding (source `winrm_cluster`): the
    collection node's `root/MSCluster` classes, the descriptor's property and ACEs (the bytes were dropped: they
    are rebuilt from the ACEs; an unreadable descriptor stays unreadable), one entry per captured node with its
    `ClusSvc` state. The nodes' own `root/cimv2` answers are served by node.py from the file itself."""
    if doc.get("format") != "netmon-capture/1" or doc.get("source") != "winrm_cluster":
        raise ValueError("not a netmon-capture/1 file of a failover-cluster binding")
    bad = [n.get("name") for n in doc["nodes"] if not NODE_NAME_RE.match(str(n.get("name")))]
    if bad or not doc["nodes"]:
        raise ValueError(f"node names must match {NODE_NAME_RE.pattern}")
    coll = next((n for n in doc["nodes"] if n.get("role") == "collection"), doc["nodes"][0])
    classes = copy.deepcopy(coll["classes"].get(NAMESPACE, {}))
    sd = doc.get("security_descriptor") or {}
    prop = sd.get("property")
    if prop and "MSCluster_Cluster" in classes and prop not in classes["MSCluster_Cluster"]["properties"]:
        prop = None
    aces = [{"type": a["type"], "mask": int(str(a["mask"]), 0), "sid": a["sid"], "who": ""}
            for a in sd.get("aces") or []]  # fmt: skip
    nodes: dict[str, Any] = {}
    for n in doc["nodes"]:
        svc = (n["classes"].get("root/cimv2", {}).get("Win32_Service") or {}).get("instances") or []
        state = next((r.get("State") for r in svc if str(r.get("Name")).lower() == "clussvc"), "Running")
        nodes[n["name"]] = {"down": False, "clussvc": state or "Running", "events": []}
    cluster = next(iter((classes.get("MSCluster_Cluster") or {}).get("instances") or [{}])).get("Name")
    return {
        "format": FORMAT, "synthetic": False, "captured": True, "version": "capture", "cluster": cluster,
        "dns_suffix": None, "classes": classes,
        "sd": {"property": prop, "readable_by": "all" if sd.get("readable") else "none", "aces": aces},
        "class_access": {}, "nodes": nodes, "seq": 0,
    }  # fmt: skip


# ------------------------------------------------------------------------------------------------ the descriptor
def sid_bytes(sid: str) -> bytes:
    parts = [int(x) for x in sid.split("-")[2:]]
    auth, subs = parts[0], parts[1:]
    return bytes([1, len(subs)]) + auth.to_bytes(6, "big") + struct.pack(f"<{len(subs)}I", *subs)


def security_descriptor(aces: list[dict[str, Any]]) -> bytes:
    """A self-relative security descriptor: header (SE_SELF_RELATIVE | SE_DACL_PRESENT), the DACL at offset 20,
    then the owner (BUILTIN\\Administrators). ACE types: allow 0x00, deny 0x01 (``{"type": "raw", "bytes": [...]}``
    adds an ACE as given, e.g. an object ACE the parser must skip)."""
    body = b""
    for a in aces:
        if a["type"] == "raw":
            body += bytes(a["bytes"])
            continue
        sid = sid_bytes(a["sid"])
        atype = ALLOW if a["type"] == "allow" else DENY
        body += struct.pack("<BBHI", atype, 0, 8 + len(sid), int(a["mask"])) + sid
    acl = struct.pack("<BBHHH", 2, 0, 8 + len(body), len(aces), 0) + body
    owner = sid_bytes(ADMINISTRATORS)
    header = struct.pack("<BBHIIII", 1, 0, 0x8004, 20 + len(acl), 0, 0, 20)
    return header + acl + owner


def full_access(state: dict[str, Any], sid: str) -> bool:
    """Whether the descriptor grants `sid` itself an allow ACE with change / generic rights (the simulator's own
    reading, used only for `readable_by: full`)."""
    return any(a.get("type") == "allow" and a.get("sid") == sid and int(a["mask"]) & 0x50000002
               for a in state["sd"]["aces"])  # fmt: skip


def mscluster_classes(state: dict[str, Any]) -> dict[str, Any]:
    """`root/MSCluster` as served: the stored classes with the descriptor property filled in (a byte array)."""
    classes = copy.deepcopy(state["classes"])
    prop = state["sd"]["property"]
    for row in classes["MSCluster_Cluster"]["instances"]:
        if prop in row:
            row[prop] = list(security_descriptor(state["sd"]["aces"]))
    return classes


# ------------------------------------------------------------------------------------------------ file
STATE_NAME = "cluster.json"  # the only file name a state file may have
NODE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,62}$")  # a node name: also a directory name of the run
STATE_DIR_RE = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")  # each directory name under the base


def state_base() -> Path:
    """The fixed base every state file lives under: the system temporary directory (the launcher's own
    `mkdtemp`, pytest's `tmp_path`)."""
    return Path(tempfile.gettempdir()).resolve()


def state_path(path: Any) -> Path:
    """A caller-given state file path, resolved and checked: inside `state_base()`, named `cluster.json`, every
    directory name below the base plain (no `..`, no separators). Anything else → ValueError."""
    base = state_base()
    p = Path(os.path.realpath(os.path.join(str(base), str(path))))
    if not p.is_relative_to(base) or p == base:
        raise ValueError("the state file must be inside the temporary directory")
    rel = p.relative_to(base)
    if p.name != STATE_NAME or not all(STATE_DIR_RE.match(part) for part in rel.parts[:-1]):
        raise ValueError(f"the state file must be <temporary directory>/<plain names>/{STATE_NAME}")
    return base.joinpath(*rel.parts)


def load(path: Path) -> dict[str, Any]:
    return json.loads(state_path(path).read_text(encoding="utf-8"))


def save(path: Path, state: dict[str, Any]) -> None:
    path = state_path(path)
    fd, tmp = tempfile.mkstemp(prefix=".state-", dir=path.parent)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=1, sort_keys=True)
    os.replace(tmp, path)


@contextlib.contextmanager
def locked(path: Path) -> Iterator[dict[str, Any]]:
    """The state under an exclusive lock; written back (atomically, `seq` + 1) when the block ends."""
    path = state_path(path)
    with open(path.with_name(STATE_NAME + ".lock"), "a+") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        try:
            state = load(path)
            yield state
            state["seq"] = int(state.get("seq", 0)) + 1
            save(path, state)
        finally:
            fcntl.flock(lk, fcntl.LOCK_UN)


def update(path: Path, fn: Callable[[dict[str, Any]], Any]) -> Any:
    with locked(path) as state:
        return fn(state)


# ------------------------------------------------------------------------------------------------ scenarios
def _instances(state: dict[str, Any], cls: str) -> list[dict[str, Any]]:
    return state["classes"][cls]["instances"]


def _one(state: dict[str, Any], cls: str, key: str, value: str) -> dict[str, Any]:
    for r in _instances(state, cls):
        if str(r.get(key)).lower() == value.lower():
            return r
    raise KeyError(f"{cls}: no {key} {value!r}")


def _node(state: dict[str, Any], name: str) -> dict[str, Any]:
    for k, v in state["nodes"].items():
        if k.lower() == name.lower():
            return v
    raise KeyError(f"no node {name!r}")


def _add_event(node: dict[str, Any], name: str, etype: int, code: int, message: str, t: str | None) -> dict[str, Any]:
    from datetime import UTC, datetime

    t = t or datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    rec = {"Logfile": "System", "RecordNumber": 5001 + len(node["events"]), "EventCode": int(code),
           "EventType": int(etype), "Type": {1: "Error", 2: "Warning", 3: "Information"}.get(int(etype), "Error"),
           "SourceName": SOURCE, "TimeWritten": t, "TimeGenerated": t, "Message": message, "ComputerName": name}  # fmt: skip
    node["events"].append(rec)
    return rec


def add_event(state: dict[str, Any], node: str, etype: int, code: int, message: str, t: str | None = None) -> Any:
    return _add_event(_node(state, node), _node_name(state, node), etype, code, message, t)


def _node_name(state: dict[str, Any], name: str) -> str:
    return next(k for k in state["nodes"] if k.lower() == name.lower())


def _up_nodes(state: dict[str, Any], exclude: str | None = None) -> list[str]:
    return [r["Name"] for r in _instances(state, "MSCluster_Node")
            if r["State"] == NODE_UP and (exclude is None or r["Name"].lower() != exclude.lower())]  # fmt: skip


def failover(state: dict[str, Any], group: str, to: str | None = None) -> dict[str, Any]:
    """Moves a role (and its resources) to `to` (default: the next up node). Event 1641 (information) on the new
    owner — a move is not an error by itself."""
    g = _one(state, "MSCluster_ResourceGroup", "Name", group)
    src = g["OwnerNode"]
    if to is None:
        ups = _up_nodes(state, exclude=src)
        if not ups:
            raise ValueError("no other node is up")
        to = ups[0]
    to = _node_name(state, to)
    g["OwnerNode"] = to
    for r in _instances(state, "MSCluster_Resource"):
        if r["OwnerGroup"] == g["Name"]:
            r["OwnerNode"] = to
    add_event(state, to, 3, 1641, f"Clustered role '{g['Name']}' is moving from cluster node '{src}' to cluster "
                                  f"node '{to}'.")  # fmt: skip
    return {"group": g["Name"], "from": src, "to": to}


def _move_all_off(state: dict[str, Any], node: str) -> list[dict[str, Any]]:
    moved = []
    for g in _instances(state, "MSCluster_ResourceGroup"):
        if str(g["OwnerNode"]).lower() == node.lower():
            moved.append(failover(state, g["Name"]))
    return moved


def node_down(state: dict[str, Any], node: str, move_roles: bool = True) -> dict[str, Any]:
    """The node stops: its instance refuses connections, `MSCluster_Node.State` 1, its interfaces failed, its roles
    move to the next up node (`move_roles`), event 1135 (error) on every other up node."""
    name = _node_name(state, node)
    _node(state, name)["down"] = True
    _one(state, "MSCluster_Node", "Name", name)["State"] = NODE_DOWN
    _one(state, "MSCluster_Node", "Name", name)["DynamicWeight"] = 0
    for i in _instances(state, "MSCluster_NetworkInterface"):
        if i["Node"] == name:
            i["State"] = IF_FAILED
    moved = _move_all_off(state, name) if move_roles else []
    for other in _up_nodes(state):
        add_event(state, other, 1, 1135, f"Cluster node '{name}' was removed from the active failover cluster "
                                         "membership.")  # fmt: skip
    return {"node": name, "moved": moved}


def node_up(state: dict[str, Any], node: str) -> dict[str, Any]:
    name = _node_name(state, node)
    _node(state, name)["down"] = False
    row = _one(state, "MSCluster_Node", "Name", name)
    row.update(State=NODE_UP, DynamicWeight=1, NodeDrainStatus=0)
    for i in _instances(state, "MSCluster_NetworkInterface"):
        if i["Node"] == name:
            i["State"] = IF_UP
    return {"node": name}


def pause(state: dict[str, Any], node: str, drain: bool = True) -> dict[str, Any]:
    """Pauses a node (State 2); `drain`: its roles move off and NodeDrainStatus = 2 (completed). It still answers."""
    name = _node_name(state, node)
    row = _one(state, "MSCluster_Node", "Name", name)
    row["State"] = NODE_PAUSED
    moved = _move_all_off(state, name) if drain else []
    row["NodeDrainStatus"] = 2 if drain else 0
    return {"node": name, "moved": moved}


def resume(state: dict[str, Any], node: str) -> dict[str, Any]:
    name = _node_name(state, node)
    _one(state, "MSCluster_Node", "Name", name).update(State=NODE_UP, NodeDrainStatus=0)
    return {"node": name}


def fail_resource(state: dict[str, Any], resource: str, group_state: int = GROUP_FAILED) -> dict[str, Any]:
    """A resource fails (State 4); its role becomes `group_state` (default 2 failed); event 1069 (error) on the
    owner node."""
    r = _one(state, "MSCluster_Resource", "Name", resource)
    r["State"] = RES_FAILED
    g = _one(state, "MSCluster_ResourceGroup", "Name", r["OwnerGroup"])
    g["State"] = group_state
    add_event(state, r["OwnerNode"], 1, 1069, f"Cluster resource '{r['Name']}' of type '{r['Type']}' in clustered "
                                              f"role '{r['OwnerGroup']}' failed.")  # fmt: skip
    return {"resource": r["Name"], "group": g["Name"], "node": r["OwnerNode"]}


def restore_resource(state: dict[str, Any], resource: str) -> dict[str, Any]:
    r = _one(state, "MSCluster_Resource", "Name", resource)
    r["State"] = RES_ONLINE
    _one(state, "MSCluster_ResourceGroup", "Name", r["OwnerGroup"])["State"] = GROUP_ONLINE
    return {"resource": r["Name"]}


def lose_witness(state: dict[str, Any]) -> dict[str, Any]:
    """The witness resource fails (State 4), its vote goes (WitnessDynamicWeight 0); event 1564 (error) on the
    core group's owner. The core group stays online."""
    w = next(r for r in _instances(state, "MSCluster_Resource") if r["CoreResource"] and r["Type"] in WITNESS_TYPES)
    w["State"] = RES_FAILED
    _instances(state, "MSCluster_Cluster")[0]["WitnessDynamicWeight"] = 0
    add_event(state, w["OwnerNode"], 1, 1564, f"File share witness resource '{w['Name']}' failed to arbitrate for "
                                              "the file share.")  # fmt: skip
    return {"resource": w["Name"], "node": w["OwnerNode"]}


def evict(state: dict[str, Any], node: str) -> dict[str, Any]:
    """The node leaves the cluster: no longer in MSCluster_Node / its interfaces; its instance keeps answering as a
    plain server (root/MSCluster → invalid namespace there)."""
    name = _node_name(state, node)
    _move_all_off(state, name)
    cls = state["classes"]
    cls["MSCluster_Node"]["instances"] = [r for r in cls["MSCluster_Node"]["instances"] if r["Name"] != name]
    cls["MSCluster_NetworkInterface"]["instances"] = [
        r for r in cls["MSCluster_NetworkInterface"]["instances"] if r["Node"] != name]  # fmt: skip
    _node(state, name)["evicted"] = True
    return {"node": name}


def add_node(state: dict[str, Any], name: str) -> dict[str, Any]:
    """A node joins in the model only (MSCluster_Node + interfaces); no instance answers for it unless the
    launcher started one with that name (``--spare``)."""
    cls = state["classes"]
    template = cls["MSCluster_Node"]["instances"][0] if cls["MSCluster_Node"]["instances"] else None
    row = dict(template) if template else {p: None for p in cls["MSCluster_Node"]["properties"]}
    row.update(Name=name, State=NODE_UP, DynamicWeight=1, NodeDrainStatus=0, NodeWeight=1)
    cls["MSCluster_Node"]["instances"].append(row)
    for nm, adapter in (("Cluster Network 1", "Ethernet"), ("Cluster Network 2", "Ethernet 2")):
        cls["MSCluster_NetworkInterface"]["instances"].append(
            {"Name": f"{name} - {adapter}", "Node": name, "Network": nm, "Adapter": adapter, "State": IF_UP})
    node = state["nodes"].setdefault(name, {"down": False, "clussvc": "Running", "events": []})
    node.pop("evicted", None)
    return {"node": name}


def clussvc(state: dict[str, Any], node: str, svc_state: str = "Stopped") -> dict[str, Any]:
    _node(state, node)["clussvc"] = svc_state
    return {"node": _node_name(state, node), "state": svc_state}


def set_aces(state: dict[str, Any], aces: list[dict[str, Any]]) -> dict[str, Any]:
    state["sd"]["aces"] = aces
    return {"aces": len(aces)}


def grant(state: dict[str, Any], sid: str, mask: int, kind: str = "allow", who: str = "") -> dict[str, Any]:
    """Adds an ACE (e.g. a full-access ACE for the group `GROUP_SID`, or another mask for an account)."""
    state["sd"]["aces"].append({"type": kind, "mask": int(mask), "sid": sid, "who": who})
    return {"aces": len(state["sd"]["aces"])}


def set_sd(state: dict[str, Any], prop: str | None = "", readable_by: str | None = None) -> dict[str, Any]:
    """`prop`: rename the descriptor property (`Security_Descriptor`, `SecurityDescriptor`; `None` → the class has
    no descriptor property at all; `""` → unchanged); `readable_by`: `all` | `full` (only accounts with a full ACE
    may select it, others get 0x80041003 — IT.9.9-4 "may a read-only user read it") | `none` (nobody may)."""
    cls = state["classes"]["MSCluster_Cluster"]
    old = state["sd"]["property"]
    if prop != "" and prop != old:
        cls["properties"] = [p for p in cls["properties"] if p != old] + ([prop] if prop else [])
        for r in cls["instances"]:
            r.pop(old, None)
            if prop:
                r[prop] = None
        state["sd"]["property"] = prop
    if readable_by is not None:
        if readable_by not in ("all", "full", "none"):
            raise ValueError("readable_by: all | full | none")
        state["sd"]["readable_by"] = readable_by
    return {"property": state["sd"]["property"], "readable_by": state["sd"]["readable_by"]}


def clussvc_hidden(state: dict[str, Any], hidden: bool = True) -> dict[str, Any]:
    """ClusSvc's own service security descriptor without a read ACE for the account (owner finding 3):
    Win32_Service silently leaves the service out for every account but an administrator, on every node."""
    state["clussvc_hidden"] = bool(hidden)
    return {"clussvc_hidden": state["clussvc_hidden"]}


def set_class_access(state: dict[str, Any], cls: str, readable_by: str = "all") -> dict[str, Any]:
    """`readable_by`: `all` (every account that may read root/MSCluster) | `full` (only full cluster access;
    others get the WMI provider's access denied — the real MSCluster_Cluster)."""
    if readable_by not in ("all", "full"):
        raise ValueError("readable_by: all | full")
    access = state.setdefault("class_access", {})
    if readable_by == "all":
        access.pop(cls, None)
    else:
        access[cls] = "full"
    return {"class_access": access}


def has_full_access(state: dict[str, Any], account: str | None, admin: bool = False) -> bool:
    """Full cluster access as the simulator decides it: an administrator (BUILTIN\\Administrators has a full
    ACE) or the account's own full ACE."""
    if admin:
        return True
    return account is not None and account in RIDS and full_access(state, account_sid(account))


def set_instances(state: dict[str, Any], cls: str, match: dict[str, Any], values: dict[str, Any]) -> dict[str, Any]:
    hits = [r for r in _instances(state, cls) if all(r.get(k) == v for k, v in match.items())]
    for r in hits:
        r.update(values)
    return {"matched": len(hits)}


SCENARIOS: dict[str, Callable[..., Any]] = {
    "failover": failover, "node_down": node_down, "node_up": node_up, "pause": pause, "resume": resume,
    "fail_resource": fail_resource, "restore_resource": restore_resource, "lose_witness": lose_witness,
    "evict": evict, "add_node": add_node, "clussvc": clussvc, "add_event": add_event, "set_aces": set_aces,
    "grant": grant, "set_sd": set_sd, "set_instances": set_instances, "set_class_access": set_class_access,
    "clussvc_hidden": clussvc_hidden,
}  # fmt: skip


def run(path: Path, op: str, **kw: Any) -> Any:
    """One scripted change of the shared model (`SCENARIOS`), under the lock."""
    fn = SCENARIOS.get(op)
    if fn is None:
        raise KeyError(f"unknown scenario {op!r} (known: {sorted(SCENARIOS)})")
    return update(path, lambda st: fn(st, **kw))
