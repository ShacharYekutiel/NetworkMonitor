"""[infra-S1] The inventory mirror of one vCenter (architecture § IT.6.4).

- `Waiter` owns the session's **own** `PropertyCollector` (`CreatePropertyCollector`), a
  recursive `ContainerView` over the root folder for the inventory types and one filter whose
  property set is `INVENTORY_PATHS` (the data-model attributes, their inputs, the triggered
  alarms) ∪ the property paths of the `objects` queries the session serves. It polls
  `WaitForUpdatesEx(version, maxWaitSeconds=0)` — each call returns at once with only what
  changed — looping while the update set is `truncated` (vcsim truncates at about 100 objects
  per call). A grown path union rebuilds the filter (a full read); `InvalidCollectorVersion`
  too. A path going into a subtype of its declared type is asked for through its declared root
  (`spec_paths`; a real server refuses the subtype path, vcsim does not). A path the server
  refuses (`InvalidProperty`) is dropped from the union and reported to the queries that asked
  for it; the rest of the filter is created without it.
- `Mirror` is pure: it applies `enter` / `modify` / `leave` entries (`Entry`, built from the
  update set in the waiter's thread) to `ref → {wsdl type, props}`, flattens each touched
  object into its `InventoryObject` (attributes of data-model § `infra_objects`, derived ones
  included) and diffs it against the previous flattening → `InventoryDelta`.
- More than `max_objects` objects → `InventoryTooLarge`; the mirror and the collector are
  dropped (the next attempt is a full read), so nothing is half-applied.

Every function that touches pyVmomi runs in the vSphere thread pool under the session lock
(`VsphereSession.call`). Collector code: no database, no runtime."""

from __future__ import annotations

import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from netmon.infra import denylist
from netmon.infra.collector.interface import (
    Cell,
    CollectFailure,
    InventoryChange,
    InventoryDelta,
    InventoryObject,
    PowerOff,
    Row,
    clip_cell,
)
from netmon.infra.vsphere import attrs, schema

VIEW_TYPES = (
    "VirtualMachine",
    "HostSystem",
    "ComputeResource",  # ClusterComputeResource included (subtype)
    "Datastore",
    "Datacenter",
    "Folder",
    "ResourcePool",  # vApps included (subtype)
)
WAIT_MAX_OBJECT_UPDATES = 1000
# ComputeResource (a standalone host's) has no cluster configuration: only these paths
_COMPUTE_PATHS = ("summary.numHosts", "summary.numEffectiveHosts", "overallStatus")


class InventoryTooLarge(CollectFailure):
    step = "query"
    error_class = "protocol"

    def __init__(self, count: int, limit: int) -> None:
        super().__init__(
            f"inventory too large ({count} objects; setting "
            f"infra_vsphere_inventory_max_objects = {limit})"
        )


def type_paths(wsdl: str) -> tuple[str, ...]:
    """`INVENTORY_PATHS` of one managed-object type (no deny-listed path ever)."""
    t = attrs.OBJECT_TYPES.get(wsdl)
    if wsdl == "ComputeResource":
        own: tuple[str, ...] = _COMPUTE_PATHS
    elif t is None:
        own = ()
    else:
        own = (*attrs.property_paths(t), *attrs.EXTRA_PATHS.get(t, ()))
    out = dict.fromkeys((*attrs.COMMON_PATHS, *own))
    return tuple(p for p in out if not denylist.vsphere_property_denied(p))


INVENTORY_PATHS: dict[str, tuple[str, ...]] = {
    w: type_paths(w) for w in (*VIEW_TYPES, "ClusterComputeResource")
}


def path_union(extra: Mapping[str, Iterable[str]]) -> dict[str, tuple[str, ...]]:
    out: dict[str, tuple[str, ...]] = {}
    for wsdl, base in INVENTORY_PATHS.items():
        more = [p for p in extra.get(wsdl, ()) if not denylist.vsphere_property_denied(p)]
        out[wsdl] = tuple(dict.fromkeys((*base, *sorted(more))))
    return out


def query_paths(fields: Mapping[str, Any]) -> dict[str, list[str]]:
    """The property paths an `objects` query adds to the session's filter, by type."""
    if fields.get("mode") != "objects":
        return {}
    paths = list((fields.get("fields") or {}).values())
    if fields.get("list"):
        paths.append(str(fields["list"]))
    return {str(fields.get("type")): paths}


def spec_paths(pv: Any, paths: Mapping[str, Iterable[str]]) -> dict[str, dict[str, list[str]]]:
    """Per type, the paths a `PropertySpec` carries → the logical paths read through each.
    A path going into a subtype of its declared type (`configurationEx.dasConfig.enabled`,
    `info.nas.remoteHost`) is asked for through its declared root (`configurationEx`, `info`),
    which a real PropertyCollector accepts; the rest is read client-side (`_prop`,
    `attrs.read_path`). See `schema.collector_path`."""
    out: dict[str, dict[str, list[str]]] = {}
    for w, ps_ in paths.items():
        m = out.setdefault(w, {})
        for p in ps_:
            m.setdefault(schema.collector_path(pv, w, p), []).append(p)
    return out


def is_template(attributes: Mapping[str, Any]) -> bool:
    """A VM template (`config.template`): kept in the inventory as a `vm` object, counted and
    listed apart (`vm_kind`), never in a condition, a host's `vm_count` or a promotion."""
    return attributes.get("template") is True


def count_key(obj_type: str, attributes: Mapping[str, Any]) -> str:
    return "template" if obj_type == "vm" and is_template(attributes) else obj_type


# ------------------------------------------------------------------ the mirror (pure)
@dataclass
class Entry:
    """One object of an update set: `kind` enter | modify | leave; `changes` (path, op, value)
    with op assign | add | remove | indirectRemove."""

    kind: str
    ref: str
    wsdl: str
    changes: list[tuple[str, str, Any]] = field(default_factory=list)


@dataclass
class MObj:
    wsdl: str
    props: dict[str, Any] = field(default_factory=dict)


def _ref(v: Any) -> str | None:
    if v is None:
        return None
    moid = getattr(v, "_moId", None)
    return moid if isinstance(moid, str) else (v if isinstance(v, str) else None)


class Mirror:
    def __init__(self) -> None:
        self.objects: dict[str, MObj] = {}
        self.flat: dict[str, InventoryObject] = {}
        self.partial = False  # an array element change was not applied: re-read in full soon
        self.tags: dict[str, list[str]] = {}  # vm ref -> tag names (tags.py)
        self.prev_guest: dict[str, Any] = {}  # vm ref -> guest state before its last change
        self.powered_off: list[str] = []  # VMs whose power went on -> off in the last delta

    def reset(self) -> None:
        self.objects.clear()
        self.flat.clear()
        self.partial = False
        self.prev_guest.clear()
        self.powered_off = []

    def counts(self) -> dict[str, int]:
        """Objects per type; a VM template (`attributes.template`) is counted as `template`,
        never as a `vm` (owner's round on vCenter 7.0.3: 213 "VMs" = 205 VMs + 6 templates +
        2 not explained yet)."""
        out: dict[str, int] = {}
        for o in self.flat.values():
            k = count_key(o.type, o.attributes)
            out[k] = out.get(k, 0) + 1
        return out

    # ---------------------------------------------------------------- apply
    def apply(self, entries: Iterable[Entry]) -> tuple[set[str], set[str]]:
        touched: set[str] = set()
        left: set[str] = set()
        for e in entries:
            if e.kind == "leave":
                if self.objects.pop(e.ref, None) is not None:
                    left.add(e.ref)
                touched.discard(e.ref)
                continue
            if attrs.OBJECT_TYPES.get(e.wsdl) is None:
                continue
            obj = self.objects.get(e.ref)
            if obj is None or e.kind == "enter":
                obj = self.objects[e.ref] = MObj(e.wsdl, dict(obj.props) if obj else {})
            for name, op, val in e.changes:
                if "[" in name:  # an element of a list property: only a full read fixes it
                    self.partial = True
                    continue
                if denylist.vsphere_property_denied(name):
                    continue
                if name == "guest.guestState":  # (c) "shuttingDown seen before off"
                    self.prev_guest[e.ref] = obj.props.get(name)
                if op in ("remove", "indirectRemove"):
                    obj.props.pop(name, None)
                else:
                    obj.props[name] = val
            touched.add(e.ref)
            left.discard(e.ref)
        return touched, left

    # ---------------------------------------------------------------- flatten
    def _type(self, ref: str | None) -> str | None:
        o = self.objects.get(ref) if ref else None
        return o.wsdl if o else None

    def _host_cluster(self, host_ref: Any) -> str | None:
        o = self.objects.get(host_ref) if isinstance(host_ref, str) else None
        if o is None:
            return None
        parent = _ref(o.props.get("parent"))
        return parent if self._type(parent) == "ClusterComputeResource" else None

    def _folder_path(self, parent: str | None) -> str | None:
        """The VM-folder chain below the datacenter (`/Prod/Web`; `/` for the datacenter's VM
        folder itself); None when the VM is not in a folder chain (a vApp)."""
        names: list[str] = []
        cur = parent
        for _ in range(64):
            o = self.objects.get(cur) if cur else None
            if o is None or o.wsdl != "Folder":
                return None
            up = _ref(o.props.get("parent"))
            if self._type(up) == "Datacenter":
                return ("/" + "/".join(reversed(names)))[: attrs.ATTRIBUTE_MAX_CHARS]
            names.append(str(o.props.get("name") or ""))
            cur = up
        return None

    def _flatten(self, ref: str, obj: MObj) -> InventoryObject:
        t = attrs.OBJECT_TYPES[obj.wsdl]
        props = obj.props
        a: dict[str, Cell] = {**attrs.attributes(t, props), **attrs.own_derived(t, props)}
        parent = _ref(props.get("parent"))
        if t == "vm":
            a["cluster_ref"] = self._host_cluster(a.get("host_ref"))
            a["folder_path"] = self._folder_path(parent)
            a["tags"] = list(self.tags.get(ref, []))  # type: ignore[assignment]
        elif t == "host":
            a["cluster_ref"] = parent if self._type(parent) == "ClusterComputeResource" else None
            a["vm_count"] = 0  # counted in `_relations`
        name = props.get("name")
        return InventoryObject(
            ref=ref,
            type=t,
            name=str(name)[:256] if name is not None else ref,
            parent_ref=parent,
            uuid=attrs.uuid_of(t, props),
            attributes=a,
        )

    def _relations(self, new: dict[str, InventoryObject]) -> None:
        """Host `vm_count` (every host, from the VMs' `host_ref`)."""
        counts: dict[str, int] = {}
        for o in new.values():
            if (
                o.type == "vm"
                and not is_template(o.attributes)
                and isinstance(o.attributes.get("host_ref"), str)
            ):
                h = str(o.attributes["host_ref"])
                counts[h] = counts.get(h, 0) + 1
        for ref, o in new.items():
            if o.type == "host":
                o.attributes["vm_count"] = counts.get(ref, 0)

    # ---------------------------------------------------------------- delta
    def delta(self, full: bool, touched: set[str], left: set[str]) -> InventoryDelta:
        structural = any(
            self.objects[r].wsdl not in ("VirtualMachine", "Datastore") for r in touched
        ) or any(self.flat.get(r) is not None and self.flat[r].type != "vm" for r in left)
        recompute = set(touched)
        if full or structural:  # a folder / host / cluster changed: VM derived attributes too
            recompute = set(self.objects)
        new = dict(self.flat)
        for r in left:
            new.pop(r, None)
        for r in recompute:
            o = self.objects.get(r)
            if o is not None:
                new[r] = self._flatten(r, o)
        # vm_count of every host (a VM moved, appeared or left)
        for r, o in new.items():
            if o.type == "host" and r not in recompute:
                new[r] = InventoryObject(
                    o.ref, o.type, o.name, o.parent_ref, o.uuid, dict(o.attributes)
                )
        self._relations(new)
        old, self.flat = self.flat, new
        self.powered_off = []
        if full:
            return InventoryDelta(full=True, added=list(new.values()), counts=self.counts())
        added: list[InventoryObject] = []
        changed: list[InventoryChange] = []
        for r, o in new.items():
            before = old.get(r)
            if before is None:
                added.append(o)
                continue
            if before is o:
                continue
            diff = {
                k: v
                for k, v in o.attributes.items()
                if k not in before.attributes or before.attributes[k] != v
            }
            name = o.name if o.name != before.name else None
            parent = o.parent_ref if o.parent_ref != before.parent_ref else None
            if diff or name is not None or parent is not None:
                changed.append(InventoryChange(r, diff, name, parent))
            if (
                o.type == "vm"
                and diff.get("power") == "off"
                and before.attributes.get("power") == "on"
            ):
                self.powered_off.append(r)
        removed = sorted(r for r in left if r in old)
        return InventoryDelta(
            full=False, added=added, changed=changed, removed=removed, counts=self.counts()
        )

    def guest_state_before(self, ref: str) -> str | None:
        v = self.prev_guest.get(ref)
        return str(v) if v is not None else None

    def set_tags(self, tags: Mapping[str, list[str]]) -> InventoryDelta:
        """New VM tags (`tags.py`): the changed `tags` attributes as a delta."""
        self.tags = {r: list(t) for r, t in tags.items() if t}
        changed: list[InventoryChange] = []
        for r, o in list(self.flat.items()):
            if o.type != "vm":
                continue
            v = list(self.tags.get(r, []))
            if o.attributes.get("tags") != v:
                self.flat[r] = InventoryObject(
                    o.ref, o.type, o.name, o.parent_ref, o.uuid, {**o.attributes, "tags": v}
                )
                changed.append(InventoryChange(r, {"tags": v}))
        return InventoryDelta(
            full=False, changed=changed, counts=self.counts(), tags_available=True
        )

    # ---------------------------------------------------------------- query rows
    def rows(
        self,
        wsdl: str,
        fields: Mapping[str, str],
        list_path: str | None,
        item_fields: Mapping[str, str] | None,
        max_rows: int,
        max_chars: int,
        only: str | None = None,
    ) -> tuple[list[Row], bool]:
        """`objects` mode rows from the mirror (no remote call). `only`: a binding's
        `object_ref` (an object view through its vCenter)."""
        out: list[Row] = []
        for ref, o in self.objects.items():
            if o.wsdl != wsdl or (only is not None and ref != only):
                continue
            base: Row = {
                "moref": ref,
                "name": clip_cell(o.props.get("name"), max_chars),
                "parent": _ref(o.props.get("parent")),
            }
            for f, p in fields.items():
                base[f] = attrs.flatten(_prop(o.props, p), max_chars)
            if not list_path:
                out.append(base)
            else:
                items = _prop(o.props, list_path)
                for item in items if isinstance(items, list | tuple) else []:
                    row = dict(base)
                    for f, p in (item_fields or {}).items():
                        row[f] = attrs.flatten(attrs.read_path(item, p), max_chars)
                    out.append(row)
            if len(out) > max_rows:
                return out[:max_rows], True
        return out, False


def _prop(props: Mapping[str, Any], path: str) -> Any:
    """A requested path's value (the collector reports it under its full path); a deny-listed
    path is never read."""
    if denylist.vsphere_property_denied(path):
        return None
    if path in props:
        return props[path]
    return attrs.read_path(props, path)


def merge(pending: InventoryDelta | None, new: InventoryDelta) -> InventoryDelta:
    """Two consecutive deltas as one (a delta not yet handed to the writer is never lost)."""
    if pending is None or new.full:
        if pending is not None and new.full:
            return _carry_partial(
                InventoryDelta(
                    full=True,
                    added=new.added,
                    counts=new.counts,
                    poweroff={**pending.poweroff, **new.poweroff},
                    tags_available=new.tags_available
                    if new.tags_available is not None
                    else pending.tags_available,
                ),
                new,
            )
        return new
    added = {o.ref: o for o in pending.added}
    changed = {c.ref: c for c in pending.changed}
    removed = set(pending.removed)
    for o in new.added:
        added[o.ref] = o
        changed.pop(o.ref, None)
        removed.discard(o.ref)
    for c in new.changed:
        if c.ref in added:
            a = added[c.ref]
            added[c.ref] = InventoryObject(
                a.ref,
                a.type,
                c.name if c.name is not None else a.name,
                c.parent_ref if c.parent_ref is not None else a.parent_ref,
                a.uuid,
                {**a.attributes, **c.attrs},
            )
        elif c.ref in changed:
            p = changed[c.ref]
            changed[c.ref] = InventoryChange(
                c.ref,
                {**p.attrs, **c.attrs},
                c.name if c.name is not None else p.name,
                c.parent_ref if c.parent_ref is not None else p.parent_ref,
            )
        else:
            changed[c.ref] = c
    for r in new.removed:
        if added.pop(r, None) is None:
            removed.add(r)
        changed.pop(r, None)
    poweroff: dict[str, PowerOff] = {**pending.poweroff, **new.poweroff}
    out = InventoryDelta(
        full=pending.full,
        added=list(added.values()),
        changed=list(changed.values()),
        removed=sorted(removed),
        poweroff=poweroff,
        counts=new.counts,
        tags_available=new.tags_available
        if new.tags_available is not None
        else pending.tags_available,
    )
    return _carry_partial(out, pending, new)


def _carry_partial(out: InventoryDelta, *parts: InventoryDelta | None) -> InventoryDelta:
    reasons = [p.partial_reason or "error" for p in parts if p is not None and p.partial]
    if not reasons:
        return out
    return replace(out, partial=True, partial_reason="; ".join(dict.fromkeys(reasons))[:300])


# ------------------------------------------------------------------ the waiter (pyVmomi)
class Waiter:
    """The session's own PropertyCollector / ContainerView / filter and its `version`.
    Its methods run in the vSphere thread pool (`VsphereSession.call`)."""

    def __init__(self) -> None:
        self.pc: Any = None
        self.view: Any = None
        self.version = ""
        self.paths: dict[str, tuple[str, ...]] = {}
        self.refused: set[tuple[str, str]] = set()  # (wsdl, path) the server refused
        self.calls = 0  # WaitForUpdatesEx calls (tests)
        self.faults: list[str] = []  # property faults seen in the last poll (missingSet)
        self.last_full = 0.0

    @property
    def built(self) -> bool:
        return self.pc is not None

    def destroy(self) -> None:
        pc, view = self.pc, self.view
        self.pc = self.view = None
        self.version = ""
        for obj, method in ((pc, "DestroyPropertyCollector"), (view, "Destroy")):
            if obj is not None:
                try:
                    getattr(obj, method)()
                except Exception:  # noqa: BLE001, S110 - gone with the session anyway
                    pass

    def build(self, pv: Any, content: Any, paths: Mapping[str, tuple[str, ...]]) -> None:
        self.destroy()
        vim, vmodl = pv.vim, pv.vmodl
        ps = vmodl.query.PropertyCollector
        self.view = content.viewManager.CreateContainerView(
            content.rootFolder, [getattr(vim, t) for t in VIEW_TYPES], True
        )
        self.pc = content.propertyCollector.CreatePropertyCollector()
        want = {w: [p for p in ps_ if (w, p) not in self.refused] for w, ps_ in paths.items()}
        asked = spec_paths(pv, want)
        # each refusal drops at least one asked path: this always ends (no fixed budget, which
        # used to leave the collector without a filter - an empty inventory - when exhausted)
        for _ in range(sum(len(m) for m in asked.values()) + 1):
            spec = ps.FilterSpec(
                objectSet=[
                    ps.ObjectSpec(
                        obj=self.view,
                        skip=True,
                        selectSet=[
                            ps.TraversalSpec(
                                name="view", path="view", skip=False, type=vim.view.ContainerView
                            )
                        ],
                    )
                ],
                propSet=[
                    ps.PropertySpec(type=getattr(vim, w), pathSet=list(m))
                    for w, m in asked.items()
                    if m
                ],
            )
            try:
                self.pc.CreateFilter(spec, partialUpdates=False)
                break
            except vmodl.query.InvalidProperty as exc:
                # one refused path is dropped (with the logical paths read through it) and
                # reported to the queries that asked for it; the other paths, types and
                # queries keep their data
                bad = str(getattr(exc, "name", "") or "")
                hit = [w for w, m in asked.items() if bad in m]
                if not hit or bad in attrs.COMMON_PATHS:
                    raise
                for w in hit:
                    for p in asked[w].pop(bad):
                        self.refused.add((w, p))
        else:  # unreachable: every try drops a path
            raise CollectFailure("the inventory filter could not be created", step="query")
        self.paths = dict(paths)
        self.version = ""

    def poll(self, pv: Any, max_objects: int, mirror: Mirror, full: bool) -> tuple[Any, Any]:
        """All pending updates (looping while truncated) applied to `mirror`; returns
        (touched refs, left refs)."""
        ps = pv.vmodl.query.PropertyCollector
        opts = ps.WaitOptions(maxWaitSeconds=0, maxObjectUpdates=WAIT_MAX_OBJECT_UPDATES)
        if full:
            mirror.reset()
        touched: set[str] = set()
        left: set[str] = set()
        version = self.version
        self.faults = []
        while True:
            self.calls += 1
            us = self.pc.WaitForUpdatesEx(version, opts)
            if us is None:
                break
            for f in us.filterSet or []:
                for o in f.objectSet or []:
                    for m in o.missingSet or []:
                        fault = getattr(m, "fault", None)
                        fname = getattr(fault, "_wsdlName", None) or type(fault).__name__
                        self.faults.append(
                            f"{o.obj._moId} {m.path}: {fname}"  # noqa: SLF001
                        )
            entries = [
                Entry(
                    kind=str(o.kind),
                    ref=o.obj._moId,  # noqa: SLF001 - pyVmomi's moref value
                    wsdl=o.obj._wsdlName,  # noqa: SLF001
                    changes=[(c.name, str(c.op), c.val) for c in (o.changeSet or [])],
                )
                for f in (us.filterSet or [])
                for o in (f.objectSet or [])
            ]
            t, lft = mirror.apply(entries)
            touched = (touched - lft) | t
            left = (left - t) | lft
            if len(mirror.objects) > max_objects:
                n = len(mirror.objects)
                mirror.reset()
                self.destroy()
                raise InventoryTooLarge(n, max_objects)
            version = us.version
            if not us.truncated:
                break
        self.version = version
        return touched, left


def refresh(
    content: Any,
    pv: Any,
    waiter: Waiter,
    mirror: Mirror,
    paths: Mapping[str, tuple[str, ...]],
    full: bool,
    max_objects: int,
) -> InventoryDelta | None:
    """One inventory update (runs in the pool): rebuild the filter when asked, poll, diff.
    None when nothing changed."""
    rebuild = full or not waiter.built or dict(paths) != waiter.paths or mirror.partial
    if rebuild:
        waiter.build(pv, content, paths)
    try:
        touched, left = waiter.poll(pv, max_objects, mirror, rebuild)
    except pv.vmodl.query.InvalidCollectorVersion:
        waiter.build(pv, content, paths)
        rebuild = True
        touched, left = waiter.poll(pv, max_objects, mirror, True)
    if rebuild:
        waiter.last_full = time.monotonic()
        d = mirror.delta(True, touched, set())
    elif not touched and not left:
        return None
    else:
        d = mirror.delta(False, touched, left)
    if waiter.faults:
        more = len(waiter.faults) - 3
        reason = "property faults: " + ", ".join(waiter.faults[:3])
        d = mark_partial(d, reason + (f" (+{more} more)" if more > 0 else ""))
    return d


def mark_partial(d: InventoryDelta, reason: str) -> InventoryDelta:
    """The delta with the session-error signal set (reasons joined)."""
    text = "; ".join(r for r in (d.partial_reason, reason) if r)[:300]
    return replace(d, partial=True, partial_reason=text)
