"""[infra-S2] S2-15 (stretch) `views[].backed_by` matchers — the pure parts (architecture
§ IT.7.12a). The engine hook (2 / 1 statements per page, visibility joined in) uses these to
build its statements and to pick the target row; nothing here touches the database.

- `nfs`: source attributes `nas_host`, `nas_path` → target sets `lifs` (`address`, `svm`) and
  `volumes` (`svm`, `junction_path`). Only an IP literal can match (`normalise_address`: IPv6
  compressed, lower case; a host **name** → None, open question IT.7.13-7); the volume is the one
  whose `junction_path` is the **longest segment-wise prefix** of `nas_path` (trailing `/`
  ignored), looked up by an exact `IN` over ≤ 32 prefixes (`path_prefixes`), never a `LIKE`.
- `vmfs_naa`: source attribute `naa` (extent device names, `,`-joined) → target set `luns`
  (`serial`). `naa.600a0980<hex>` → the ONTAP LUN serial (the hex is its ASCII; the NetApp
  prefix `600a0980` is **unverified**, recollection); other vendors' ids are ignored; the first
  extent that matches wins.
- [infra-S5] `cluster_role`: source attribute `machine_name` (an SQL Server FCI's virtual network
  name, `SERVERPROPERTY('MachineName')`) → target set `resources` of the S4 cluster template
  (`Name`, `Type`, `OwnerNode`): the `Network Name` resource named the VNN or `… (<VNN>)` (the
  default naming, e.g. `SQL Network Name (SQLVNN1)`; **unverified**, the owner's stop). The owner
  node is that resource's `OwnerNode`, read from the cluster binding, never from SQL Server.
- Several candidates → the first by instance id, flag `ambiguous`."""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

MATCHERS: dict[str, tuple[str, ...]] = {  # matcher → the source attributes the set must declare
    "nfs": ("nas_host", "nas_path"),
    "vmfs_naa": ("naa",),
    "cluster_role": ("machine_name",),  # [infra-S5] S5-06
    # [infra-S6] S6-05 (architecture § IT.11.8): the source row's label is the database / server /
    # DAG name; only the attributes listed here must be declared by the set
    "exchange_db_mount": ("mounted_on",),
    "exchange_queue": (),
    "dag_cluster": (),
}
TARGET_SETS: dict[str, tuple[str, ...]] = {
    "nfs": ("lifs", "volumes"),
    "vmfs_naa": ("luns",),
    "cluster_role": ("resources",),
    "exchange_db_mount": ("mounted_databases",),  # of the mounting server's exchange_server
    "exchange_queue": (),  # the exchange_server binding's `queues` sensor (no set)
    "dag_cluster": (),  # the S4 cluster binding (infra_cluster_sources.cluster_name)
}
NETWORK_NAME_TYPE = "network name"  # MSCluster_Resource.Type, compared case-insensitively
MAX_NAME = 253
MAX_PREFIXES = 32
MAX_EXTENTS = 16
NETAPP_NAA_PREFIX = "600a0980"  # unverified (recollection): fixture + stop
_NAA = re.compile(r"^naa\.([0-9a-fA-F]+)$")


def normalise_address(v: Any) -> str | None:
    """An IP literal in canonical text (IPv6 compressed, lower case; brackets / zone dropped);
    None for anything else — a host name never matches."""
    if not isinstance(v, str):
        return None
    s = v.strip().strip("[]").split("%", 1)[0]
    try:
        return str(ipaddress.ip_address(s)).lower()
    except ValueError:
        return None


def _segments(path: Any) -> list[str]:
    if not isinstance(path, str) or not path.startswith("/"):
        return []
    return [p for p in path.split("/") if p]


def normalise_path(path: Any) -> str | None:
    """`/vol/a/` → `/vol/a`; `/` stays `/`; not an absolute path → None."""
    if not isinstance(path, str) or not path.startswith("/"):
        return None
    segs = _segments(path)
    return "/" + "/".join(segs) if segs else "/"


def path_prefixes(path: Any) -> list[str]:
    """The segment-wise prefixes of an absolute path, longest first, at most `MAX_PREFIXES`
    (deeper paths keep their longest ones): `/a/b/c` → [`/a/b/c`, `/a/b`, `/a`, `/`]."""
    segs = _segments(path)
    if normalise_path(path) is None:
        return []
    out = ["/" + "/".join(segs[:i]) for i in range(len(segs), 0, -1)] + ["/"]
    return out[:MAX_PREFIXES]


def best_junction(nas_path: Any, junctions: Iterable[tuple[int, Any]]) -> tuple[int | None, bool]:
    """(instance id of the volume whose junction path is the longest segment-wise prefix of
    `nas_path`, ambiguous): among equally long matches the lowest instance id wins and the
    result is ambiguous. `junctions`: (instance id, junction_path)."""
    prefixes = path_prefixes(nas_path)
    rank = {p: i for i, p in enumerate(prefixes)}
    best: list[tuple[int, int]] = []
    for iid, jp in junctions:
        n = normalise_path(jp)
        if n is None or n not in rank:
            continue
        best.append((rank[n], int(iid)))
    if not best:
        return None, False
    top = min(r for r, _ in best)
    ids = sorted(i for r, i in best if r == top)
    return ids[0], len(ids) > 1


def naa_serial(device_name: Any) -> str | None:
    """`naa.600a0980<hex>` → the ONTAP LUN serial (the hex decodes to its ASCII text); None for
    another vendor's id, bad hex, or non-printable text."""
    if not isinstance(device_name, str):
        return None
    m = _NAA.match(device_name.strip())
    if not m:
        return None
    hexpart = m.group(1).lower()
    if not hexpart.startswith(NETAPP_NAA_PREFIX):
        return None
    body = hexpart[len(NETAPP_NAA_PREFIX) :]
    if not body or len(body) % 2:
        return None
    try:
        raw = bytes.fromhex(body)
    except ValueError:
        return None
    try:
        text = raw.decode("ascii")
    except UnicodeDecodeError:
        return None
    if not text.isprintable() or not text.strip():
        return None
    return text


def naa_serials(naa_attr: Any) -> list[str]:
    """The decodable serials of a datastore's `naa` attribute (`,`-joined extent names, ≤ 16),
    in extent order (the first that matches wins), duplicates removed."""
    if not isinstance(naa_attr, str):
        return []
    out: list[str] = []
    for part in naa_attr.split(",")[:MAX_EXTENTS]:
        s = naa_serial(part)
        if s is not None and s not in out:
            out.append(s)
    return out


@dataclass(frozen=True)
class Pick:
    """The chosen target row of one source row: its instance id (None: no match) and whether
    several candidates matched."""

    instance_id: int | None
    ambiguous: bool = False


def pick_first(candidates: Sequence[int]) -> Pick:
    """The first candidate by instance id; ambiguous when there are several."""
    ids = sorted({int(i) for i in candidates})
    if not ids:
        return Pick(None, False)
    return Pick(ids[0], len(ids) > 1)


def pick_vmfs(naa_attr: Any, luns_by_serial: Mapping[str, Sequence[int]]) -> Pick:
    """The first extent whose serial matches a LUN; several LUNs with that serial → ambiguous."""
    for serial in naa_serials(naa_attr):
        ids = luns_by_serial.get(serial)
        if ids:
            return pick_first(ids)
    return Pick(None, False)


def source_problem(match: Any, set_attributes: Sequence[str], set_id: str) -> str | None:
    """The loader message for a `backed_by` whose matcher or source attributes are wrong."""
    if match not in MATCHERS:
        return f"unknown matcher: {match}"
    need = MATCHERS[match]
    if any(a not in set_attributes for a in need):
        return f"backed_by {match} needs attributes {', '.join(need)} on set {set_id}"
    return None


# ------------------------------------------------------------------ [infra-S5] cluster_role
def normalise_name(v: Any) -> str | None:
    """A network name compared case-insensitively, without a trailing dot or a DNS suffix
    (`SQLVNN1.corp.example` and `sqlvnn1` are the same cluster network name); None when empty."""
    if not isinstance(v, str):
        return None
    n = v.strip().rstrip(".").lower()
    if not n or len(n) > MAX_NAME:
        return None
    return n.split(".", 1)[0] or None


def network_name_of(resource_name: Any) -> str | None:
    """The network name a cluster `Network Name` resource carries in its name: the whole name,
    or the text of a trailing `(…)` (`SQL Network Name (SQLVNN1)` → `sqlvnn1`)."""
    if not isinstance(resource_name, str):
        return None
    name = resource_name.strip()
    if name.endswith(")") and "(" in name:
        name = name[name.rindex("(") + 1 : -1]
    return normalise_name(name)


def pick_cluster_role(machine_name: Any, resources: Iterable[tuple[int, Any, Any]]) -> Pick:
    """The `Network Name` resource of the instance's virtual network name; `resources`:
    (instance id, Name, Type). Several → the first by instance id, ambiguous."""
    want = normalise_name(machine_name)
    if want is None:
        return Pick(None, False)
    ids = [
        int(iid)
        for iid, name, rtype in resources
        if isinstance(rtype, str)
        and rtype.strip().lower() == NETWORK_NAME_TYPE
        and network_name_of(name) == want
    ]
    return pick_first(ids)


# ------------------------------------------------------------------ [infra-S6] Exchange
def server_key(v: Any) -> str | None:
    """An Exchange server compared by its short name, case-insensitive (`EX01`,
    `ex01.example.test` and `EX01.` are the same server); None when empty."""
    return normalise_name(v)


def database_key(v: Any) -> str | None:
    """A mailbox database name compared case-insensitively (names may hold spaces / dots)."""
    if not isinstance(v, str):
        return None
    n = v.strip().lower()
    return n if n and len(n) <= MAX_NAME else None


def pick_db_mount(
    database: Any, mounted_on: Any, candidates: Iterable[tuple[int, Any, Any]]
) -> Pick:
    """The `mounted_databases` row of `database` on the server it is mounted on;
    `candidates`: (instance id, device name, row label). Several → the first by id, ambiguous."""
    db, srv = database_key(database), server_key(mounted_on)
    if db is None or srv is None:
        return Pick(None, False)
    return pick_first(
        [
            int(i)
            for i, dev, label in candidates
            if server_key(dev) == srv and database_key(label) == db
        ]  # fmt: skip
    )


def pick_server(server: Any, candidates: Iterable[tuple[int, Any]]) -> Pick:
    """`exchange_queue`: the target (binding / sensor) id of the server's own device;
    `candidates`: (id, device name or DNS name)."""
    want = server_key(server)
    if want is None:
        return Pick(None, False)
    return pick_first([int(i) for i, name in candidates if server_key(name) == want])


def pick_dag_cluster(dag: Any, clusters: Iterable[tuple[int, Any]]) -> Pick:
    """`dag_cluster`: the S4 cluster binding whose cluster name is the DAG name (a DAG with an
    administrative access point is a failover cluster of that name); `clusters`: (binding id,
    cluster_name). A DAG without one matches nothing (null cells)."""
    want = normalise_name(dag)
    if want is None:
        return Pick(None, False)
    return pick_first([int(b) for b, name in clusters if normalise_name(name) == want])
