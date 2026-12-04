"""[infra-S1] Inventory attributes per object type and the flattening of vSphere property values
(data-model § [infra-S1] `infra_objects` "Attributes per type"; architecture § IT.6.2 "Value
flattening"). Pure: works on whatever objects pyVmomi returns by duck typing (a managed object
has `_moId`, an enum is a `str`), so this module never imports pyVmomi and is tested without it.

S1-01 holds the attribute table and the flattening; the derived attributes (`cluster_ref`,
`folder_path`, `snapshot_*`, `guest_disk_max_pct`, `mgmt_ip`, `vm_count`, `tags`) are computed
by the mirror (S1-03), which has the other objects at hand."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from netmon.infra import denylist
from netmon.infra.collector.interface import CELL_MAX_CHARS, Cell

LIST_MAX_ITEMS = 16  # lists are `,`-joined, ≤ 16 items (architecture § IT.6.2)
# attributes stored as arrays of strings, not joined (data-model, reading S1-F1)
ARRAY_ATTRIBUTES = frozenset({"datastore_refs", "tags"})
TAG_MAX_CHARS = 128
ATTRIBUTE_MAX_CHARS = 256  # an attribute string ≤ 256 (data-model)

# vSphere managed-object type → `infra_objects.type`
OBJECT_TYPES: dict[str, str] = {
    "VirtualMachine": "vm",
    "HostSystem": "host",
    "ClusterComputeResource": "cluster",
    "ComputeResource": "cluster",  # a standalone host's compute resource (no cluster features)
    "Datastore": "datastore",
    "Datacenter": "datacenter",
    "ResourcePool": "resource_pool",
    "Folder": "folder",
}

# Attribute key → the vSphere property paths read for it, the first non-null one wins
# (`[]` = every element of a list). An empty tuple = derived (computed by the mirror, S1-03).
# Every path is **unverified** per version unless the template's variant marks say otherwise.
ATTRIBUTES: dict[str, dict[str, tuple[str, ...]]] = {
    "vm": {
        "power": ("runtime.powerState",),
        "host_ref": ("runtime.host",),
        "cluster_ref": (),
        "folder_path": (),
        "resource_pool_ref": ("resourcePool",),
        "guest_os": ("config.guestFullName", "summary.guest.guestFullName"),
        "ip": ("guest.ipAddress",),
        "ips": ("guest.net[].ipAddress",),
        "hostname": ("guest.hostName",),
        "tools": ("guest.toolsRunningStatus",),
        "tools_version_status": ("guest.toolsVersionStatus2",),
        "heartbeat": ("guestHeartbeatStatus",),
        "cpu_mhz": ("summary.quickStats.overallCpuUsage",),
        "cpu_count": ("config.hardware.numCPU",),
        "mem_mb_used": ("summary.quickStats.guestMemoryUsage",),
        "mem_mb": ("config.hardware.memoryMB",),
        "snapshot_count": (),  # ← snapshot.rootSnapshotList, walked (S1-03)
        "snapshot_oldest": (),
        "datastore_refs": ("datastore",),
        "guest_disk_max_pct": (),  # ← guest.disk[] capacity / freeSpace (S1-03)
        "template": ("config.template",),
        "tags": (),  # tagging service (S1-04)
        "boot_time": ("runtime.bootTime",),
    },
    "host": {
        "connection": ("runtime.connectionState",),
        "power": ("runtime.powerState",),
        "maintenance": ("runtime.inMaintenanceMode",),
        "overall": ("overallStatus",),
        "cluster_ref": (),
        "version": ("summary.config.product.version",),
        "build": ("summary.config.product.build",),
        "mgmt_ip": (),  # ← config.network.vnic[].spec.ip.ipAddress (S1-03, unverified)
        "cpu_mhz": ("summary.quickStats.overallCpuUsage",),
        "mem_mb_used": ("summary.quickStats.overallMemoryUsage",),
        "boot_time": ("runtime.bootTime",),
        "vm_count": (),
    },
    "cluster": {
        "ha": ("configurationEx.dasConfig.enabled",),
        "drs": ("configurationEx.drsConfig.enabled",),
        "admission_control": ("configurationEx.dasConfig.admissionControlEnabled",),
        "hosts": ("summary.numHosts",),
        "effective_hosts": ("summary.numEffectiveHosts",),
        "overall": ("overallStatus",),
    },
    "datastore": {
        "capacity": ("summary.capacity",),
        "free": ("summary.freeSpace",),
        "accessible": ("summary.accessible",),
        "ds_type": ("summary.type",),
        "url": ("summary.url",),
        "overall": ("overallStatus",),
        "maintenance": ("summary.maintenanceMode",),
    },
    "datacenter": {},
    "folder": {},
    "resource_pool": {},
}

# The vSphere enum values the data model names differently (data-model "Attributes per type").
VALUE_MAPS: dict[tuple[str, str], dict[str, str]] = {
    ("vm", "power"): {"poweredOn": "on", "poweredOff": "off", "suspended": "suspended"},
    ("host", "power"): {
        "poweredOn": "on",
        "poweredOff": "off",
        "standBy": "standby",
        "unknown": "unknown",
    },
    ("host", "connection"): {
        "connected": "connected",
        "disconnected": "disconnected",
        "notResponding": "not_responding",
    },
    ("vm", "tools"): {
        "guestToolsRunning": "running",
        "guestToolsNotRunning": "not_running",
        "guestToolsExecutingScripts": "executing_scripts",
    },
}


def property_paths(obj_type: str) -> tuple[str, ...]:
    """The property-collector paths an object type's attributes need (a `[]` path is read as
    its list property), deduplicated, deny-listed paths never included."""
    out: dict[str, None] = {}
    for paths in ATTRIBUTES.get(obj_type, {}).values():
        for p in paths:
            base = p.split("[]", 1)[0]
            if not denylist.vsphere_property_denied(base):
                out[base] = None
    return tuple(out)


# ------------------------------------------------------------------ flattening
def _iso(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _scalar(v: Any, max_chars: int) -> Cell:
    if v is None or isinstance(v, bool):
        return v
    if isinstance(v, int | float):
        return v
    if isinstance(v, str):  # enums are `str` subclasses: their value
        return str(v)[:max_chars]
    moid = getattr(v, "_moId", None)
    if isinstance(moid, str):  # a managed-object reference: its value (`vm-62`)
        return moid[:max_chars]
    if isinstance(v, datetime):
        return _iso(v)
    # a data object, bytes or anything else: never its text (a nested structure could carry
    # what the deny-list keeps out); the template reads a scalar path instead
    return None


def flatten(v: Any, max_chars: int = CELL_MAX_CHARS) -> Cell:
    """One property value as a cell: enums → their string, morefs → their value, datetimes →
    ISO UTC, booleans and numbers as they are, lists → `,`-joined (≤ 16 items, null items
    skipped; an empty list → null), text ≤ `max_chars`; a data object → null."""
    if isinstance(v, list | tuple):
        items = [_scalar(x, max_chars) for x in v]
        parts = [
            ("true" if x else "false") if isinstance(x, bool) else str(x)
            for x in items
            if x is not None
        ]
        return ",".join(parts[:LIST_MAX_ITEMS])[:max_chars] if parts else None
    return _scalar(v, max_chars)


_MISSING = object()


def _get(obj: Any, name: str) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(name, _MISSING)
    return getattr(obj, name, _MISSING)


def read_path(obj: Any, path: str) -> Any:
    """The raw value at a dotted property path of an object (a pyVmomi object or nested
    mappings); `seg[]` maps the rest of the path over a list. [infra-S2] S2-15: a list of data
    objects met before the path's end is mapped the same way without `[]`
    (`info.vmfs.extent.diskName` → the extents' names; scalars in it are skipped). `None` when
    it does not resolve, and for a deny-listed path (run-time defence in depth: a denied value
    is never read; the check covers every segment)."""
    if denylist.vsphere_property_denied(path):
        return None
    return _read(obj, path.split("."))


def _read(obj: Any, segs: list[str]) -> Any:
    cur = obj
    for i, seg in enumerate(segs):
        if cur is None:
            return None
        each = seg.endswith("[]")
        cur = _get(cur, seg[:-2] if each else seg)
        if cur is _MISSING:
            return None
        rest = segs[i + 1 :]
        if not each and rest and isinstance(cur, list | tuple):
            # S2-15: through a list of data objects (never through a scalar's attributes)
            cur = [x for x in cur if not isinstance(x, str | bytes | int | float | datetime)]
            each = True
        if each:
            if not isinstance(cur, list | tuple):
                return None
            out: list[Any] = []
            for item in cur:
                v = _read(item, rest) if rest else item
                if isinstance(v, list | tuple):
                    out.extend(v)
                elif v is not None:
                    out.append(v)
            return out
    return cur


def attribute(obj_type: str, key: str, props: Mapping[str, Any]) -> Cell:
    """One attribute of an object from the property collector's `{path: value}` (or a nested
    object): the first source path with a value, flattened, mapped, ≤ 256 characters."""
    for p in ATTRIBUTES.get(obj_type, {}).get(key, ()):
        base, _, rest = p.partition("[]")
        if denylist.vsphere_property_denied(p):
            continue
        # the property collector's `{path: value}`, else a nested object
        raw = props[base] if base in props else read_path(props, base)
        if raw is not None and rest:
            raw = _read({"_": raw}, ["_[]", *[s for s in rest.split(".") if s]])
        if raw is None:
            continue
        if key in ARRAY_ATTRIBUTES:
            items = raw if isinstance(raw, list | tuple) else [raw]
            vals = [_scalar(x, ATTRIBUTE_MAX_CHARS) for x in items]
            return [str(x) for x in vals if x is not None][:LIST_MAX_ITEMS]  # type: ignore[return-value]
        v = flatten(raw, ATTRIBUTE_MAX_CHARS)
        vmap = VALUE_MAPS.get((obj_type, key))
        if vmap is not None and isinstance(v, str):
            v = vmap.get(v, v)
        if v is not None:
            return v
    return None


def attributes(obj_type: str, props: Mapping[str, Any]) -> dict[str, Cell]:
    """Every non-derived attribute of the type (derived ones are added by the mirror)."""
    clean = denylist.vsphere_filter_properties(props)
    return {
        key: attribute(obj_type, key, clean)
        for key, paths in ATTRIBUTES.get(obj_type, {}).items()
        if paths
    }


# ------------------------------------------------------------------ [S1-03] derived attributes
# Property paths the mirror reads besides the attribute table: identity, uuid, the inputs of the
# derived attributes, and the triggered alarms of every entity (S1-04's `alarms` mode).
EXTRA_PATHS: dict[str, tuple[str, ...]] = {
    "vm": ("config.instanceUuid", "snapshot", "guest.disk", "guest.guestState"),
    "host": ("hardware.systemInfo.uuid", "config.network.vnic"),
}
COMMON_PATHS = ("name", "parent", "triggeredAlarmState")
SNAPSHOT_MAX_DEPTH = 32


def _snapshots(info: Any) -> tuple[int, datetime | None]:
    """(count, oldest createTime) of `snapshot.rootSnapshotList`, walked to depth ≤ 32."""
    count, oldest = 0, None
    roots = _get(info, "rootSnapshotList") if info is not None else None
    stack = [(t, 1) for t in (roots if isinstance(roots, list | tuple) else [])]
    while stack:
        node, depth = stack.pop()
        count += 1
        ct = _get(node, "createTime")
        if isinstance(ct, datetime):
            ct = ct if ct.tzinfo else ct.replace(tzinfo=UTC)
            oldest = ct if oldest is None or ct < oldest else oldest
        if depth < SNAPSHOT_MAX_DEPTH:
            kids = _get(node, "childSnapshotList")
            stack.extend((k, depth + 1) for k in (kids if isinstance(kids, list | tuple) else []))
    return count, oldest


def _disk_max_pct(disks: Any) -> float | None:
    best = None
    for d in disks if isinstance(disks, list | tuple) else []:
        cap, free = _get(d, "capacity"), _get(d, "freeSpace")
        if isinstance(cap, int | float) and isinstance(free, int | float) and cap > 0:
            pct = round((cap - free) * 100.0 / cap, 1)
            best = pct if best is None or pct > best else best
    return best


def _is_ip(text: str) -> bool:
    import ipaddress

    try:
        ipaddress.ip_address(text)
    except ValueError:
        return False
    return True


def _mgmt_ip(props: Mapping[str, Any]) -> str | None:
    """The first vmknic address (which vmknic is the management one is **unverified** per
    version), else the host's name when it is an address."""
    for nic in props.get("config.network.vnic") or []:
        ip = _read(nic, ["spec", "ip", "ipAddress"])
        if isinstance(ip, str) and ip:
            return ip
    name = props.get("name")
    return name if isinstance(name, str) and _is_ip(name) else None


def own_derived(obj_type: str, props: Mapping[str, Any]) -> dict[str, Cell]:
    """Derived attributes computed from the object's own properties."""
    if obj_type == "vm":
        count, oldest = _snapshots(props.get("snapshot"))
        return {
            "snapshot_count": count,
            "snapshot_oldest": _iso(oldest) if oldest else None,
            "guest_disk_max_pct": _disk_max_pct(props.get("guest.disk")),
        }
    if obj_type == "host":
        return {"mgmt_ip": _mgmt_ip(props)}
    return {}


def uuid_of(obj_type: str, props: Mapping[str, Any]) -> str | None:
    v = props.get("config.instanceUuid" if obj_type == "vm" else "hardware.systemInfo.uuid")
    return v[:64] if isinstance(v, str) and v else None
