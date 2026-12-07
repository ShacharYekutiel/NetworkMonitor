"""[infra-S1] Property paths against the vSphere API's **declared** types (owner's round on
vCenter 7.0.3: `property configurationEx.dasConfig.enabled is not valid for
ClusterComputeResource on this server`).

A real PropertyCollector checks every path of a `PropertySpec` against the declared type of each
segment and refuses (`InvalidProperty`) a segment that exists only on a **subtype**:
`configurationEx` is declared `ComputeResourceConfigInfo` (`dasConfig` lives on
`ClusterConfigInfoEx`), `Datastore.info` is declared `DatastoreInfo` (`nas` / `vmfs` live on
`NasDatastoreInfo` / `VmfsDatastoreInfo`). A path cannot go through an array or a managed-object
reference either. vcsim accepts all of these, so only a real server shows it.

`collector_path` is what the collector asks the server for: the path cut before the first
segment the declared type does not have (or after an array property it goes through). The
rest of the path is resolved client-side by `attrs.read_path`, which tolerates a subtype field
that is absent (null). A path that does not resolve even through subtypes (a typo, a newer
property) is left whole: the server refuses it and the query reports it, as before.

A cut path is never widened to an ancestor of a deny-listed path (`config` would carry
`config.extraConfig`): such a path is left whole too.

Works on pyVmomi's type definitions (`VmomiSupport._dataDefMap` / `_managedDefMap`); the module
never imports pyVmomi — callers pass the module from `client.import_pyvmomi()` (lazy-import rule).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from netmon.infra import denylist


@dataclass(frozen=True)
class _Defs:
    data: dict[str, tuple[str | None, dict[str, str]]]  # vmodl name → (parent, own props)
    managed: dict[str, tuple[str | None, dict[str, str]]]
    managed_by_wsdl: dict[str, str]  # `ClusterComputeResource` → `vim.ClusterComputeResource`
    children: dict[str, list[str]]  # data type → its direct subtypes


_CACHE: dict[int, _Defs] = {}


def _defs(pv: Any) -> _Defs:
    vs = pv.VmomiSupport
    key = id(vs)
    got = _CACHE.get(key)
    if got is not None:
        return got
    data: dict[str, tuple[str | None, dict[str, str]]] = {}
    children: dict[str, list[str]] = {}
    for name, d in vs._dataDefMap.items():  # noqa: SLF001 - pyVmomi's type definitions
        parent = d[2]
        data[name] = (parent, {p[0]: p[1] for p in d[4] or ()})
        if parent:
            children.setdefault(parent, []).append(name)
    managed: dict[str, tuple[str | None, dict[str, str]]] = {}
    by_wsdl: dict[str, str] = {}
    for name, d in vs._managedDefMap.items():  # noqa: SLF001
        managed[name] = (d[2], {p[0]: p[1] for p in d[4] or ()})
        by_wsdl[d[1]] = name
    out = _Defs(data, managed, by_wsdl, children)
    _CACHE[key] = out
    return out


def _prop_type(table: dict[str, tuple[str | None, dict[str, str]]], t: str, seg: str) -> str | None:
    """The declared type of property `seg` of `t` or one of its ancestors."""
    cur: str | None = t
    for _ in range(64):
        if cur is None or cur not in table:
            return None
        parent, props = table[cur]
        if seg in props:
            return props[seg]
        cur = parent
    return None


def _subtypes(defs: _Defs, t: str) -> list[str]:
    out, stack = [], list(defs.children.get(t, ()))
    while stack:
        c = stack.pop()
        out.append(c)
        stack.extend(defs.children.get(c, ()))
    return out


def _resolves(defs: _Defs, t: str, segs: list[str]) -> bool:
    """`segs` resolve from data type `t`, through subtypes and array elements (client side)."""
    if not segs:
        return True
    base = t[:-2] if t.endswith("[]") else t
    if base not in defs.data:
        return False
    for cand in (base, *_subtypes(defs, base)):
        nxt = _prop_type(defs.data, cand, segs[0])
        if nxt is not None and _resolves(defs, nxt, segs[1:]):
            return True
    return False


@dataclass(frozen=True)
class Walk:
    """`valid`: the longest prefix a strict PropertyCollector accepts; `stop`: why the walk
    stopped before the end (`subtype`, `array`, `moref`, `scalar`, `unknown`), None when the
    whole path is valid as declared."""

    valid: str
    stop: str | None


def walk(pv: Any, wsdl: str, path: str) -> Walk:
    """Walk `path` from managed-object type `wsdl` against the declared types only."""
    defs = _defs(pv)
    segs = path.split(".")
    mo = defs.managed_by_wsdl.get(wsdl)
    t = _prop_type(defs.managed, mo, segs[0]) if mo else None
    if t is None:
        return Walk("", "unknown")
    for i in range(1, len(segs)):
        done = ".".join(segs[:i])
        if t.endswith("[]"):
            return Walk(done, "array")
        if t in defs.managed:
            return Walk(done, "moref")
        if t not in defs.data:
            return Walk(done, "scalar")
        nxt = _prop_type(defs.data, t, segs[i])
        if nxt is None:
            sub = any(_prop_type(defs.data, s, segs[i]) for s in _subtypes(defs, t))
            return Walk(done, "subtype" if sub else "unknown")
        t = nxt
    return Walk(path, None)


def resolves(pv: Any, wsdl: str, path: str) -> bool:
    """The path resolves client-side from what `collector_path` asks for (through subtypes and
    list elements, as `attrs.read_path` reads it)."""
    defs = _defs(pv)
    segs = path.split(".")
    mo = defs.managed_by_wsdl.get(wsdl)
    t = _prop_type(defs.managed, mo, segs[0]) if mo else None
    if t is None:
        return False
    if len(segs) == 1:
        return True
    return _resolves(defs, t, segs[1:])


def _widens_into_denied(path: str) -> bool:
    p = path.casefold()
    return any(d == p or d.startswith(p + ".") for d in denylist._VSPHERE_DENIED)  # noqa: SLF001


def collector_path(pv: Any, wsdl: str, path: str) -> str:
    """The path to put in a `PropertySpec` for the logical `path` (see the module docstring)."""
    if pv is None:
        return path
    try:
        w = walk(pv, wsdl, path)
    except Exception:  # noqa: BLE001 - an unexpected pyVmomi layout: ask as before
        return path
    if w.stop is None or w.stop in ("unknown", "moref", "scalar") or not w.valid:
        return path
    if not resolves(pv, wsdl, path) or _widens_into_denied(w.valid):
        return path
    return w.valid
