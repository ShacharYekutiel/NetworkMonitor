"""[infra-S1] S1-09 privilege check of the vCenter account (data-model § `infra_vsphere_sources`,
owner decision 4). **Collector code** (no database, no runtime).

Pure part: the read set, the batching plan, the digest and the report (`PrivilegeReport` of
api.md). Call part (`check`): on an open `VsphereSession`, through its `call` wrapper (B1's
session lock, timeouts, one re-login):

1. `AuthorizationManager.privilegeList` → the privilege universe;
2. the entities: the root folder and every datacenter, cluster, host, folder, resource pool and
   datastore (not VMs: too many), from one container view + one property read;
3. `HasPrivilegeOnEntities` for the current session over the universe minus the read set, in
   batches of `infra_vsphere_privilege_batch` entities; where that method is missing
   (`MethodNotFound`) or the universe is empty (it would answer nothing), the account's own
   privileges via `FetchUserPrivilegeOnEntities`; where both fail (`MethodNotFound`,
   `NoPermission`, …) → state `unknown`, method `none`.

`excess` lists every privilege beyond read with up to 5 entity names where it was found; the
digest is the SHA-256 of the sorted excess privilege ids, newline-joined. The check never
changes anything on the vCenter.
"""

from __future__ import annotations

import hashlib
import time
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from typing import Any

READ_SET = frozenset({"System.Anonymous", "System.Read", "System.View"})
ENTITY_TYPES = (
    "Datacenter",
    "ClusterComputeResource",
    "ComputeResource",
    "HostSystem",
    "Folder",
    "ResourcePool",
    "Datastore",
)
EXCESS_MAX = 2000
ENTITY_NAMES_MAX = 5
DEFAULT_BATCH = 200
DEFAULT_INTERVAL_S = 86_400.0
METHODS = ("has_privilege_on_entities", "fetch_user_privileges", "none")


# ------------------------------------------------------------------ pure
def plan(entities: list[Any], batch: int) -> list[list[Any]]:
    """Entities in calls of at most `batch` (≥ 1)."""
    n = max(1, int(batch))
    return [entities[i : i + n] for i in range(0, len(entities), n)]


def digest(ids: Iterable[str]) -> str:
    return hashlib.sha256("\n".join(sorted(set(ids))).encode()).hexdigest()


def report(
    granted: Mapping[str, Iterable[str]],
    names: Mapping[str, str],
    method: str,
    checked_at: str | None = None,
) -> dict[str, Any]:
    """`granted`: entity ref → privilege ids the account holds there (read set included or
    not). The api.md `PrivilegeReport` without `blocking` (decided on the database side)."""
    where: dict[str, list[str]] = {}
    for ref in sorted(granted):
        for priv in set(granted[ref]) - READ_SET:
            where.setdefault(priv, []).append(names.get(ref, ref))
    ids = sorted(where)[:EXCESS_MAX]
    excess = [
        {
            "privilege": p,
            "entities": sorted(where[p])[:ENTITY_NAMES_MAX],
            "more": max(0, len(where[p]) - ENTITY_NAMES_MAX),
        }
        for p in ids
    ]
    return {
        "state": "excess" if ids else "read_only",
        "method": method,
        "excess": excess,
        "digest": digest(ids) if ids else None,
        "checked_at": checked_at or _now(),
    }


def unknown(checked_at: str | None = None) -> dict[str, Any]:
    return {
        "state": "unknown",
        "method": "none",
        "excess": [],
        "digest": None,
        "checked_at": checked_at or _now(),
    }


def excess_ids(rep: Mapping[str, Any]) -> list[str]:
    return sorted(str(e["privilege"]) for e in rep.get("excess") or [])


def blocking(rep: Mapping[str, Any] | None, accepted: str | None, protection_on: bool) -> bool:
    """Collection is blocked: excess privileges, not accepted (accepted digest ≠ the current
    one) and the protection ON. `unknown` never blocks (warning only)."""
    if rep is None or rep.get("state") != "excess" or not protection_on:
        return False
    return not (accepted is not None and accepted == rep.get("digest"))


def blocked_message(rep: Mapping[str, Any]) -> str:
    n = len(rep.get("excess") or [])
    return (
        "Collection blocked: the vCenter account has more than read rights "
        f"({n} privilege{'s' if n != 1 else ''}) — accept the risk or use a read-only account"
    )


UNKNOWN_TEXT = "Privileges could not be read on this version"


def _now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


# ------------------------------------------------------------------ calls (pool thread)
def _universe(content: Any) -> list[str]:
    return sorted({str(p.privId) for p in content.authorizationManager.privilegeList or []})


def _entities(content: Any, pv: Any) -> list[tuple[Any, str, str]]:
    """(managed object, ref, name) of the root folder and the inventory's container objects."""
    vim, vmodl = pv.vim, pv.vmodl
    root = content.rootFolder
    out: list[tuple[Any, str, str]] = [(root, str(root._moId), "root folder")]  # noqa: SLF001
    types = [getattr(vim, t) for t in ENTITY_TYPES if hasattr(vim, t)]
    view = content.viewManager.CreateContainerView(root, types, True)
    try:
        spec = vmodl.query.PropertyCollector.FilterSpec(
            objectSet=[
                vmodl.query.PropertyCollector.ObjectSpec(
                    obj=view,
                    skip=True,
                    selectSet=[
                        vmodl.query.PropertyCollector.TraversalSpec(
                            name="v", path="view", skip=False, type=vim.view.ContainerView
                        )
                    ],
                )
            ],
            propSet=[
                vmodl.query.PropertyCollector.PropertySpec(type=t, pathSet=["name"], all=False)
                for t in types
            ],
        )
        seen = {str(root._moId)}  # noqa: SLF001
        for oc in content.propertyCollector.RetrieveContents([spec]) or []:
            ref = str(oc.obj._moId)  # noqa: SLF001
            if ref in seen:
                continue
            seen.add(ref)
            name = next((str(p.val) for p in oc.propSet or [] if p.name == "name"), ref)
            out.append((oc.obj, ref, name))
    finally:
        try:
            view.Destroy()
        except Exception:  # noqa: BLE001, S110 - the view expires with the session
            pass
    return out


def _session_key(content: Any) -> tuple[str, str]:
    s = content.sessionManager.currentSession
    return str(s.key), str(s.userName)


def _has(content: Any, mos: list[Any], key: str, ids: list[str]) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for ep in content.authorizationManager.HasPrivilegeOnEntities(mos, key, ids) or []:
        ref = str(ep.entity._moId)  # noqa: SLF001
        out[ref] = {str(a.privId) for a in ep.privAvailability or [] if a.isGranted}
    return out


def _fetch(content: Any, mos: list[Any], user: str) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for r in content.authorizationManager.FetchUserPrivilegeOnEntities(mos, user) or []:
        ref = str(r.entity._moId)  # noqa: SLF001
        out[ref] = {str(p) for p in r.privileges or []}
    return out


async def check(sess: Any, batch: int = DEFAULT_BATCH, timeout: float = 60.0) -> dict[str, Any]:
    """Run the check on an open session (see the module docstring). Never raises for a
    refused method: the report says `unknown`."""
    from netmon.infra.vsphere import client

    pv = client.import_pyvmomi()
    universe = await sess.call(_universe, timeout=timeout)
    ents = await sess.call(lambda c: _entities(c, pv), timeout=timeout)
    key, user = await sess.call(_session_key, timeout=timeout)
    names = {ref: name for _, ref, name in ents}
    mos = [mo for mo, _, _ in ents]
    ask = sorted(set(universe) - READ_SET)
    granted: dict[str, set[str]] = {}

    def refused(exc: BaseException) -> bool:
        names = ("MethodNotFound", "NoPermission", "NotSupported")
        wsdl = str(getattr(exc, "_wsdlName", "") or type(exc).__name__)
        return wsdl in names or any(client.is_fault(pv, exc, f) for f in names)

    if ask:
        try:
            for part in plan(mos, batch):
                granted.update(
                    await sess.call(lambda c, p=part: _has(c, p, key, ask), timeout=timeout)
                )
            return report(granted, names, "has_privilege_on_entities")
        except Exception as exc:  # noqa: BLE001 - a refused method: the next method
            if not refused(exc):
                raise
            granted = {}
    try:
        for part in plan(mos, batch):
            granted.update(await sess.call(lambda c, p=part: _fetch(c, p, user), timeout=timeout))
        return report(granted, names, "fetch_user_privileges")
    except Exception as exc:  # noqa: BLE001
        if not refused(exc):
            raise
    return unknown()


async def maybe_check(
    sess: Any, force: bool, interval_s: float, batch: int
) -> tuple[dict[str, Any] | None, bool]:
    """(the session's latest report, whether a check ran now). A check runs at the first job
    of a session, every `interval_s`, or when `force` (an admin's "check now", a blocked
    source's check-only job). The report is kept on the session object."""
    last = getattr(sess, "privilege_report", None)
    at = getattr(sess, "privilege_checked", None)
    now = time.monotonic()
    if not force and last is not None and at is not None and now - at < interval_s:
        return last, False
    rep = await check(sess, batch)
    sess.privilege_report = rep
    sess.privilege_checked = now
    return rep, True
