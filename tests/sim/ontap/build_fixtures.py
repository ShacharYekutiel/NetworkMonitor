#!/usr/bin/env python3
"""[infra-S2] S2-Q0 — writes the mock's fixtures: ``fixtures/<release>/*.json`` (standard library only).

    python3 tests/sim/ontap/build_fixtures.py            # all releases, into tests/sim/ontap/fixtures/
    python3 tests/sim/ontap/build_fixtures.py --check    # exit 1 when the committed files differ

SYNTHETIC data, authored from NetApp's ONTAP REST reference as the team remembers it (architecture § IT.7.10; every
path and field unverified per release). Deterministic: no clock, no randomness — the same files on every run. Names
are made up (``qa-…``, ``svm…``), addresses are from the documentation ranges (RFC 5737: 192.0.2.0/24,
198.51.100.0/24, 203.0.113.0/24), serial numbers are ``QA…`` placeholders, UUIDs are uuid5 of the object's name.

One file per endpoint: ``cluster.json`` is the ``/api/cluster`` document, every other file is a collection
``{"records": [...]}``. ``_fields.json`` lists, per endpoint, the field paths the release knows (the mock answers
``400`` for any other field in ``fields=``); a field can be known without being set on every record.
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
FIXTURES = HERE / "fixtures"
RELEASES = ["9.8", "9.12.1", "9.19.1"]
NS = uuid.UUID("6f1d5c7e-2b1a-4c3e-9a55-0a7e00000000")  # namespace of the synthetic UUIDs

VERSION_FULL = {
    "9.8": "NetApp Release 9.8P21: Thu Jan 11 08:00:00 UTC 2024",
    "9.12.1": "NetApp Release 9.12.1P12: Tue Feb 04 08:00:00 UTC 2025",
    "9.19.1": "NetApp Release 9.19.1: Mon Nov 02 08:00:00 UTC 2026",
}
CLUSTER = "qa-cluster-01"
NODES = [f"{CLUSTER}-n1", f"{CLUSTER}-n2"]
SVMS = [("svm1", "default"), ("svm2", "default"), ("svm_dr", "dp_destination")]
GIB = 1024**3

# endpoint path → fixture file
ENDPOINTS: dict[str, str] = {
    "/api/cluster": "cluster.json",
    "/api/cluster/nodes": "cluster_nodes.json",
    "/api/storage/aggregates": "storage_aggregates.json",
    "/api/storage/volumes": "storage_volumes.json",
    "/api/storage/luns": "storage_luns.json",
    "/api/storage/disks": "storage_disks.json",
    "/api/svm/svms": "svm_svms.json",
    "/api/network/ethernet/ports": "network_ethernet_ports.json",
    "/api/network/ip/interfaces": "network_ip_interfaces.json",
    "/api/snapmirror/relationships": "snapmirror_relationships.json",
    "/api/support/ems/events": "support_ems_events.json",
    "/api/security/accounts": "security_accounts.json",
    "/api/security/roles": "security_roles.json",
}


def uid(*parts: str) -> str:
    return str(uuid.uuid5(NS, "/".join(parts)))


def has_metric(release: str) -> bool:
    return release != "9.8"  # the `>=9.10.1` variant family of the template


def metric(iops: int, latency_us: int, mbps: int) -> dict[str, Any]:
    return {
        "iops": {"total": iops, "read": iops * 2 // 3, "write": iops // 3, "other": 0},
        "latency": {"total": latency_us, "read": latency_us, "write": latency_us + 40, "other": 0},
        "throughput": {"total": mbps * 1_000_000, "read": mbps * 600_000, "write": mbps * 400_000},
        "status": "ok",
        "duration": "PT15S",
        "timestamp": "2026-12-01T12:00:00Z",
    }


# ------------------------------------------------------------------------------------------------ objects
def cluster_doc(release: str) -> dict[str, Any]:
    major, minor = (int(x) for x in release.split(".")[:2])
    doc: dict[str, Any] = {
        "name": CLUSTER,
        "uuid": uid("cluster", CLUSTER),
        "version": {"full": VERSION_FULL[release], "generation": major, "major": minor, "minor": 1 if release.count(".") == 2 else 0},
        "management_interfaces": [{"name": "cluster_mgmt", "ip": {"address": "192.0.2.10"}}],
        "location": "qa-lab",
        "contact": "qa",
    }
    if has_metric(release):
        doc["metric"] = metric(4200, 310, 180)
        doc["statistics"] = {"iops_raw": {"total": 9_000_000}, "status": "ok"}
    return doc


def nodes(release: str) -> list[dict[str, Any]]:
    out = []
    for i, n in enumerate(NODES):
        partner = NODES[1 - i]
        rec: dict[str, Any] = {
            "name": n,
            "uuid": uid("node", n),
            "state": "up",
            "model": "QA-A400",
            "serial_number": f"QA00000000{i + 1:02d}",
            "uptime": 8_640_000 + i * 3600,
            "location": "qa-rack-1",
            "ha": {
                "enabled": True,
                "partners": [{"name": partner, "uuid": uid("node", partner)}],
                "takeover": {"state": "not_attempted"},
                "giveback": {"state": "nothing_to_giveback"},
            },
            "controller": {
                "over_temperature": "normal",
                "failed_fan": {"count": 1 if i == 1 else 0, "message": {"message": "", "code": "0"}},
                "failed_power_supply": {"count": 0, "message": {"message": "", "code": "0"}},
            },
            "management_interfaces": [{"name": f"{n}_mgmt1", "ip": {"address": f"192.0.2.{11 + i}"}}],
        }
        # appearance release unverified (IT.7.4): absent in 9.8 and — as on the owner's 9.12.1P5,
        # which answered 400 to it (2026-12-07) — in 9.12.1
        if release not in ("9.8", "9.12.1"):
            rec["ha"]["takeover_check"] = {"takeover_possible": i == 0, "reasons": [] if i == 0 else ["partner_waiting"]}
        if has_metric(release):
            rec["metric"] = metric(2100 + i * 50, 300 + i * 20, 90)
        out.append(rec)
    return out


AGGREGATES = [("aggr1_n1", 0, 20, 0.62), ("aggr2_n1", 0, 20, 0.91), ("aggr1_n2", 1, 30, 0.48), ("aggr2_n2", 1, 10, 0.97)]


def aggregates(release: str) -> list[dict[str, Any]]:
    out = []
    for name, node, size_tib, used in AGGREGATES:
        size = size_tib * 1024 * GIB
        u = int(size * used)
        rec: dict[str, Any] = {
            "name": name,
            "uuid": uid("aggr", name),
            "state": "online",
            "node": {"name": NODES[node], "uuid": uid("node", NODES[node])},
            "space": {"block_storage": {"size": size, "used": u, "available": size - u, "full_threshold_percent": 98}},
            "block_storage": {"primary": {"disk_count": 5, "disk_class": "solid_state", "raid_type": "raid_dp"}},
        }
        if has_metric(release):
            rec["metric"] = metric(900, 250, 40)
        out.append(rec)
    return out


def volume(release: str, i: int, svm: str, aggr: str, *, root: bool = False, state: str = "online", used: float = 0.4, size_gib: int = 500, typ: str = "rw", protected: bool = False) -> dict[str, Any]:
    name = f"{svm}_root" if root else f"vol_{svm}_{i:03d}"
    size = (1 if root else size_gib) * GIB
    u = int(size * used)
    rec: dict[str, Any] = {
        "name": name,
        "uuid": uid("volume", svm, name),
        "svm": {"name": svm, "uuid": uid("svm", svm)},
        "state": state,
        "type": typ,
        "style": "flexvol",
        "is_svm_root": root,
        "space": {"size": size, "used": u, "available": size - u, "snapshot": {"reserve_percent": 5}},
        "aggregates": [{"name": aggr, "uuid": uid("aggr", aggr)}],
        "snapmirror": {"is_protected": protected},
        "nas": {"path": "/" if root else f"/{name}"},
    }
    if has_metric(release):
        rec["metric"] = metric(40 + i, 200 + i, 2)
    return rec


def volumes(release: str) -> list[dict[str, Any]]:
    """40 volumes: 3 SVM roots + 37 data volumes (one offline, one restricted, two above 95 %, DP destinations)."""
    out = []
    aggrs = [a[0] for a in AGGREGATES]
    out += [volume(release, 0, s, aggrs[k], root=True, used=0.05) for k, (s, _) in enumerate(SVMS)]
    for i in range(1, 38):
        svm = SVMS[0][0] if i <= 20 else SVMS[1][0] if i <= 32 else SVMS[2][0]
        kw: dict[str, Any] = {"used": 0.1 + (i % 9) * 0.09, "size_gib": 100 * (1 + i % 5)}
        if i == 7:
            kw["state"] = "offline"
        if i == 8:
            kw["state"] = "restricted"
        if i in (11, 25):
            kw["used"] = 0.965
        if svm == "svm_dr":
            kw["typ"] = "dp"
        if i in (2, 3, 21):
            kw["protected"] = True
        out.append(volume(release, i, svm, aggrs[i % 4], **kw))
    return out


def luns(release: str) -> list[dict[str, Any]]:
    out = []
    for i in range(1, 11):
        svm = "svm1" if i <= 6 else "svm2"
        vol = f"vol_{svm}_{(i % 5) + 1 if svm == 'svm1' else 21 + i % 4:03d}"
        size = 200 * GIB
        out.append(
            {
                "name": f"/vol/{vol}/lun{i:02d}",
                "uuid": uid("lun", svm, str(i)),
                "svm": {"name": svm, "uuid": uid("svm", svm)},
                "location": {"volume": {"name": vol, "uuid": uid("volume", svm, vol)}, "logical_unit": f"lun{i:02d}"},
                "space": {"size": size, "used": int(size * (0.2 + i * 0.05))},
                "status": {"state": "offline" if i == 9 else "online", "mapped": i <= 7, "read_only": i == 10},
                "os_type": "vmware" if i <= 6 else "linux",
                "serial_number": f"QAlun{i:07d}",
            }
        )
    return out


def disks(release: str) -> list[dict[str, Any]]:
    """24 disks: 20 in aggregates, 1 broken, 2 spare, 1 unassigned (one reconstructing among the aggregate disks)."""
    out = []
    for i in range(24):
        node = NODES[i % 2]
        state, ctype = "present", "aggregate"
        if i == 20:
            state, ctype = "broken", "broken"
        elif i in (21, 22):
            ctype = "spare"
        elif i == 23:
            ctype = "unassigned"
        elif i == 5:
            state = "reconstructing"
        out.append(
            {
                "name": f"1.0.{i}",
                "state": state,
                "container_type": ctype,
                "node": {"name": node, "uuid": uid("node", node)},
                "type": "ssd",
                "class": "solid_state",
                "model": "QA-SSD-3840",
                "serial_number": f"QAdisk{i:06d}",
                "shelf": {"uid": "1000000000000001"},
                "bay": i,
                "usable_size": 3_840_000_000_000,
            }
        )
    return out


def svms(release: str) -> list[dict[str, Any]]:
    return [
        {"name": s, "uuid": uid("svm", s), "state": "stopped" if sub == "dp_destination" else "running", "subtype": sub}
        for s, sub in SVMS
    ]


def ports(release: str) -> list[dict[str, Any]]:
    out = []
    for n in NODES:
        for j, p in enumerate(("e0a", "e0b", "e0c", "e0d")):
            down = n == NODES[1] and p == "e0c"  # enabled, in a domain, down → rollup `ports_down`
            rec: dict[str, Any] = {
                "name": p,
                "uuid": uid("port", n, p),
                "node": {"name": n, "uuid": uid("node", n)},
                "state": "down" if down or p == "e0d" else "up",
                "enabled": p != "e0d",
                "type": "physical",
                "speed": 25000,
                "mtu": 9000 if j < 2 else 1500,
            }
            if p != "e0d":
                rec["broadcast_domain"] = {"name": "Default" if j >= 2 else "Data", "ipspace": {"name": "Default"}}
            out.append(rec)
    return out


def lifs(release: str) -> list[dict[str, Any]]:
    rows = [
        ("svm1_data1", "svm1", 0, "e0a", "198.51.100.11", True, True),
        ("svm1_data2", "svm1", 1, "e0a", "198.51.100.12", True, True),
        ("svm1_iscsi1", "svm1", 0, "e0b", "198.51.100.13", True, True),
        ("svm2_data1", "svm2", 0, "e0a", "198.51.100.21", True, True),
        ("svm2_data2", "svm2", 1, "e0b", "198.51.100.22", False, True),  # down
        ("svm2_mgmt", "svm2", 1, "e0c", "198.51.100.23", True, False),  # not home
        ("svm_dr_data1", "svm_dr", 0, "e0a", "203.0.113.31", True, True),
        ("svm_dr_data2", "svm_dr", 1, "e0a", "203.0.113.32", True, True),
    ]
    out = []
    for name, svm, node, port, ip, up, home in rows:
        home_node = NODES[node]
        cur_node = home_node if home else NODES[1 - node]
        out.append(
            {
                "name": name,
                "uuid": uid("lif", svm, name),
                "svm": {"name": svm, "uuid": uid("svm", svm)},
                "state": "up" if up else "down",
                "enabled": True,
                "ip": {"address": ip, "netmask": "24", "family": "ipv4"},
                "location": {
                    "is_home": home,
                    "home_node": {"name": home_node, "uuid": uid("node", home_node)},
                    "home_port": {"name": port},
                    "node": {"name": cur_node, "uuid": uid("node", cur_node)},
                    "port": {"name": port},
                },
                "scope": "svm",
                "ipspace": {"name": "Default"},
            }
        )
    # cluster-scoped LIFs have no `svm` (cluster LIFs are link-local on a real cluster; documentation
    # addresses here) (owner's 9.12.1P5: 9 of 19): per node two cluster LIFs,
    # node management and intercluster, plus cluster_mgmt; one is down, one is not home
    scoped: list[tuple[str, int, str, str, str, bool, bool]] = []
    for i, n in enumerate(NODES):
        scoped += [
            (f"{n}_clus1", i, "e4a", f"192.0.2.{31 + 10 * i}", "Cluster", True, True),
            (f"{n}_clus2", i, "e4b", f"192.0.2.{32 + 10 * i}", "Cluster", True, True),
            (f"{n}_mgmt1", i, "e0M", f"192.0.2.{11 + i}", "Default", True, True),
            (f"{n}_icl1", i, "e0d", f"192.0.2.{21 + i}", "Default", i == 0, True),  # n2's is down
        ]
    scoped.append(("cluster_mgmt", 0, "e0M", "192.0.2.10", "Default", True, False))  # not home
    for name, node, port, ip, ipspace, up, home in scoped:
        home_node = NODES[node]
        cur_node = home_node if home else NODES[1 - node]
        out.append(
            {
                "name": name,
                "uuid": uid("lif", "cluster", name),
                "state": "up" if up else "down",
                "enabled": True,
                "ip": {"address": ip, "netmask": "24", "family": "ipv4"},
                "location": {
                    "is_home": home,
                    "home_node": {"name": home_node, "uuid": uid("node", home_node)},
                    "home_port": {"name": port},
                    "node": {"name": cur_node, "uuid": uid("node", cur_node)},
                    "port": {"name": port},
                },
                "scope": "cluster",
                "ipspace": {"name": ipspace},
            }
        )
    return out


def snapmirror(release: str) -> list[dict[str, Any]]:
    rows = [
        ("svm1:vol_svm1_002", "svm_dr:vol_svm_dr_033", "snapmirrored", True, "PT2H15M", None),
        ("svm1:vol_svm1_003", "svm_dr:vol_svm_dr_034", "snapmirrored", True, "PT45M", None),
        ("svm2:vol_svm2_021", "svm_dr:vol_svm_dr_035", "snapmirrored", False, "P3DT4H", "Transfer failed: destination volume is offline"),
    ]
    out = []
    for src, dst, state, healthy, lag, reason in rows:
        rec: dict[str, Any] = {
            "uuid": uid("snapmirror", dst),
            "source": {"path": src, "svm": {"name": src.split(":")[0]}},
            "destination": {"path": dst, "svm": {"name": dst.split(":")[0]}},
            "state": state,
            "healthy": healthy,
            "lag_time": lag,
            "transfer": {"state": "success" if healthy else "failed"},
            "policy": {"name": "MirrorAllSnapshots", "type": "async"},
        }
        if reason:
            rec["unhealthy_reason"] = [{"message": reason, "code": "6619546", "arguments": []}]
        out.append(rec)
    return out


EMS = [
    ("2026-12-01T08:00:00Z", 0, "callhome.battery.low", "alert", "Call home for BATTERY LOW"),
    ("2026-12-01T08:05:00Z", 1, "monitor.fan.failed", "error", "Fan 2 in module B is failed"),
    ("2026-12-01T09:10:00Z", 0, "wafl.vol.full", "error", "Volume vol_svm1_011@vserver:svm1 is full (using or reserving 97% of space)"),
    ("2026-12-01T09:12:00Z", 0, "sms.status.out.of.sync", "error", "Relationship svm_dr:vol_svm_dr_035 is out of sync"),
    ("2026-12-01T10:00:00Z", 1, "raid.disk.missing", "alert", "Disk 1.0.20 is missing from the system"),
    ("2026-12-01T10:30:00Z", 1, "disk.failmsg", "error", "Disk 1.0.20 (QAdisk000020): failed"),
    ("2026-12-01T11:00:00Z", 0, "vifmgr.lifdown.noports", "error", "LIF svm2_data2 (on virtual server svm2) is down"),
    ("2026-12-01T11:00:00Z", 1, "vifmgr.lifs.noredundancy", "error", "No redundant ports for LIF svm2_mgmt"),
    ("2026-12-01T12:00:00Z", 0, "secd.ldap.slowServer", "notice", "LDAP server 198.51.100.200 response is slow"),
    ("2026-12-01T12:30:00Z", 1, "mgmtgwd.jobmgr.jobcomplete", "informational", "Job 101 completed"),
    ("2026-12-01T13:00:00Z", 0, "kern.syslog.msg", "debug", "debug message"),
    ("2026-12-01T13:30:00Z", 1, "monitor.shelf.fault", "emergency", "Shelf 1 power supply fault"),
]


def ems_events(release: str) -> list[dict[str, Any]]:
    return [
        {
            "index": 1000 + i,
            "time": t,
            "node": {"name": NODES[n], "uuid": uid("node", NODES[n])},
            "message": {"name": name, "severity": sev},
            "log_message": text,
            "source": "qa",
        }
        for i, (t, n, name, sev, text) in enumerate(EMS)
    ]


# ------------------------------------------------------------------------------------------------ accounts / roles
def accounts(release: str) -> list[dict[str, Any]]:
    """One account per profile (profiles.PROFILES). 9.8 / 9.12.1: the role at the top level; 9.19.1: per
    application (`applications[].role`) — which releases use which shape is unverified (IT.7.6 step 2)."""
    sys.path.insert(0, str(HERE))
    from profiles import PROFILES

    cl = {"name": CLUSTER, "uuid": uid("cluster", CLUSTER)}
    role_of = {"ro": "readonly", "custom_ro": "qa_readonly_custom", "admin": "admin", "custom_rw": "qa_volumes_rw", "svm_ro": "vsadmin-readonly", "no_role_read": "readonly"}
    out = []
    for profile, user in PROFILES.items():
        owner = {"name": "svm1", "uuid": uid("svm", "svm1")} if profile == "svm_ro" else cl
        apps = [{"application": a, "authentication_methods": ["password"], "second_authentication_method": "none"} for a in ("http", "ontapi")]
        rec: dict[str, Any] = {"name": user, "owner": owner, "locked": False, "scope": "svm" if profile == "svm_ro" else "cluster"}
        if release == "9.19.1":
            for a in apps:
                a["role"] = {"name": role_of[profile]}
        else:
            rec["role"] = {"name": role_of[profile]}
        rec["applications"] = apps
        out.append(rec)
    return out


def roles(release: str) -> list[dict[str, Any]]:
    cl = {"name": CLUSTER, "uuid": uid("cluster", CLUSTER)}
    svm1 = {"name": "svm1", "uuid": uid("svm", "svm1")}
    return [
        {"owner": cl, "name": "admin", "builtin": True, "privileges": [{"path": "/api", "access": "all"}]},
        {"owner": cl, "name": "readonly", "builtin": True, "privileges": [{"path": "/api", "access": "readonly"}]},
        {"owner": cl, "name": "backup", "builtin": True, "privileges": [{"path": "/api/storage/volumes", "access": "read_create_modify"}]},
        {"owner": cl, "name": "none", "builtin": True, "privileges": [{"path": "/api", "access": "none"}]},
        {"owner": svm1, "name": "vsadmin-readonly", "builtin": True, "privileges": [{"path": "/api", "access": "readonly"}]},
        {"owner": svm1, "name": "vsadmin", "builtin": True, "privileges": [{"path": "/api", "access": "all"}]},
        {
            "owner": cl,
            "name": "qa_readonly_custom",
            "builtin": False,
            "privileges": [
                {"path": "/api/cluster", "access": "readonly"},
                {"path": "/api/storage", "access": "readonly"},
                {"path": "/api/network", "access": "readonly"},
                {"path": "/api/svm", "access": "readonly"},
                {"path": "/api/snapmirror", "access": "readonly"},
                {"path": "/api/support/ems", "access": "readonly"},
                {"path": "/api/security", "access": "none"},
            ],
        },
        {
            "owner": cl,
            "name": "qa_volumes_rw",
            "builtin": False,
            "privileges": [
                {"path": "/api", "access": "readonly"},
                {"path": "/api/storage/volumes", "access": "read_create_modify", "query": "-vserver svm1"},
            ],
        },
    ]


BUILDERS = {
    "/api/cluster/nodes": nodes,
    "/api/storage/aggregates": aggregates,
    "/api/storage/volumes": volumes,
    "/api/storage/luns": luns,
    "/api/storage/disks": disks,
    "/api/svm/svms": svms,
    "/api/network/ethernet/ports": ports,
    "/api/network/ip/interfaces": lifs,
    "/api/snapmirror/relationships": snapmirror,
    "/api/support/ems/events": ems_events,
    "/api/security/accounts": accounts,
    "/api/security/roles": roles,
}

# fields a release knows although no record sets them (the mock must not answer 400 for them)
DECLARED_ONLY: dict[str, dict[str, list[str]]] = {
    "9.19.1": {"/api/security/accounts": ["role.name"]},
}


def leaf_paths(value: Any, prefix: str = "") -> set[str]:
    """Dotted leaf paths of a document; lists are transparent (`aggregates.name`)."""
    out: set[str] = set()
    if isinstance(value, dict):
        for k, v in value.items():
            out |= leaf_paths(v, f"{prefix}.{k}" if prefix else k)
    elif isinstance(value, list):
        if not value and prefix:
            out.add(prefix)
        for v in value:
            out |= leaf_paths(v, prefix)
    elif prefix:
        out.add(prefix)
    return out


def build(release: str) -> dict[str, Any]:
    """{file name: JSON document} for one release (the fixture set; `gen_scale.py` reuses it)."""
    files: dict[str, Any] = {"cluster.json": cluster_doc(release)}
    fields: dict[str, list[str]] = {"/api/cluster": sorted(leaf_paths(files["cluster.json"]))}
    for path, fn in BUILDERS.items():
        recs = fn(release)
        files[ENDPOINTS[path]] = {"records": recs}
        known = set().union(*(leaf_paths(r) for r in recs)) | set(DECLARED_ONLY.get(release, {}).get(path, []))
        fields[path] = sorted(known)
    files["_fields.json"] = fields
    return files


def dump(doc: Any) -> str:
    return json.dumps(doc, indent=1, sort_keys=True, ensure_ascii=False) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", type=Path, default=FIXTURES)
    ap.add_argument("--check", action="store_true", help="compare with the files on disk, write nothing")
    a = ap.parse_args()
    differ = []
    for rel in RELEASES:
        d = a.out / rel
        for name, doc in build(rel).items():
            p = d / name
            text = dump(doc)
            if a.check:
                if not p.is_file() or p.read_text(encoding="utf-8") != text:
                    differ.append(str(p))
                continue
            d.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8")
    if differ:
        print("fixtures differ from build_fixtures.py:\n  " + "\n  ".join(differ), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
