"""[infra-S1] S1-14 binding a vCenter / standalone ESXi (api.md `VspherePreview`, the bind body's
`vsphere`).

- **Dry run** (`preview_block`): the hook the F0 preview runs on its open sessions before they
  close — the `about` facts of the login, the privilege check (`privileges.check`), the
  inventory the preview's `objects` queries read (one read; read here if no query did), the
  host preview (`hosts.plan_of`, the same matching as `hosts/preview`), every condition with
  the number of VMs it would flag now (shipped defaults), whether tags could be read. Nothing is
  stored. The database facts (candidate devices, settings) are read before the remote calls.
- **Apply** (`before_bind` / `after_bind`): `accept_risk_digest` is compared with a fresh check
  (its own short session: login, check, logout) before anything is created — another digest
  → `409 privileges_changed`; with the binding: the condition rows / sensors with the dialog's
  switches, the report and the acceptance (audit `infra_vsphere.risk_accept`), and the host
  choice. Host devices need the inventory, which the first collection writes: the choice is
  stored with the binding (`infra_vsphere_sources.pending_hosts`, the bind transaction) and
  applied, as the binding user, right after an inventory write of that binding commits
  (`after_inventory`; audit `infra_vsphere.hosts_confirm`) — also after a restart (lead ruling
  on S1-14 reading 1: a user's decision is never dropped).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from netmon.infra.inventory import conditions as ic
from netmon.infra.vsphere import conditions as cd

VCENTER = "vmware_vcenter"
TEMPLATES = ("vmware_vcenter", "vmware_esxi_host")


def applies(template_id: str) -> bool:
    return template_id in TEMPLATES


def _empty_inventory() -> dict[str, int]:
    return {"vm": 0, "template": 0, "host": 0, "cluster": 0, "datastore": 0}


def _not_checked() -> dict[str, Any]:
    from netmon.infra.inventory.sources import privileges_out

    return privileges_out({"state": "not_checked"}, False)


def condition_counts(objects: Mapping[str, Any], now: datetime) -> dict[str, dict[str, int]]:
    """VMs each condition would flag now with its shipped defaults (pure; flattened
    `InventoryObject`s by ref). A power-off is never flagged here: it needs an `on → off`
    change."""
    out = {c: {"down": 0, "warning": 0} for c in cd.CONDITIONS}
    maint = {
        r: o.attributes.get("maintenance") is True for r, o in objects.items() if o.type == "host"
    }
    for o in objects.values():
        if o.type != "vm":
            continue
        facts = cd.Facts(host_in_maintenance=maint.get(str(o.attributes.get("host_ref")), False))
        for c, st in cd.evaluate(o.attributes, {}, cd.DEFAULT_ENABLED, {}, facts, now).items():
            out[c][st["state"]] += 1
    return out


def conditions_out(counts: Mapping[str, Mapping[str, int]]) -> list[dict[str, Any]]:
    return [
        ic.info_out(
            ic.Def(c, cd.DEFAULT_ENABLED[c], cd.defaults(c), None),
            counts.get(c) or {},
        )
        for c in cd.CONDITIONS
    ]


def hosts_out(
    objects: Mapping[str, Any], devices: list[Mapping[str, Any]], cap: int
) -> dict[str, Any]:
    """`HostPreview` of the hosts read in the dry run (`object_id` 0: not stored yet)."""
    from netmon.infra.inventory import hosts

    items = []
    for o in sorted(
        (o for o in objects.values() if o.type == "host"), key=lambda o: (o.name.lower(), o.ref)
    ):
        a = o.attributes
        cl = objects.get(str(a.get("cluster_ref") or ""))
        ip = a.get("mgmt_ip")
        items.append(
            hosts.HostItem(
                0,
                o.ref,
                o.name,
                cl.name if cl is not None else None,
                a.get("connection"),
                str(ip) if ip else None,
                a.get("version"),
                None,
                None,
            )  # fmt: skip
        )
    return hosts.plan_of(items, devices, cap).out()


# ------------------------------------------------------------------ dry run
@dataclass
class PreviewFacts:
    """What the block needs from the database, read before the remote calls."""

    template_id: str
    devices: list[dict[str, Any]]  # host-link candidates (the bound device left out)
    host_cap: int
    protection: bool
    batch: int


async def preview_hook(
    session: Any, device: Any, snapshot: Mapping[str, Any]
) -> Callable[[Any, float], Awaitable[dict[str, Any]]] | None:
    tid = str(snapshot["template"]["id"])
    if not applies(tid):
        return None
    from netmon.infra.inventory import hosts
    from netmon.services import settings as settings_svc

    facts = PreviewFacts(
        template_id=tid,
        devices=[d for d in await hosts._devices(session) if d["id"] != device.id],  # noqa: SLF001
        host_cap=int(await settings_svc.get(session, "infra_vsphere_host_device_cap")),
        protection=bool(await settings_svc.get(session, "infra_vsphere_block_excess_privileges")),
        batch=int(await settings_svc.get(session, "infra_vsphere_privilege_batch")),
    )

    async def block(runner: Any, deadline: float) -> dict[str, Any]:
        return await preview_block(facts, runner, deadline)

    return block


async def preview_block(facts: PreviewFacts, runner: Any, deadline: float) -> dict[str, Any]:
    import asyncio

    from netmon.infra.inventory.sources import privileges_out
    from netmon.infra.vsphere import privileges

    loop = asyncio.get_running_loop()
    warnings: list[str] = []
    out: dict[str, Any] = {
        "about": None,
        "privileges": _not_checked(),
        "hosts": None if facts.template_id != VCENTER else hosts_out({}, [], facts.host_cap),
        "conditions": conditions_out({}),
        "tags_available": False,
        "inventory": _empty_inventory(),
    }
    sess = runner.sessions.get("vsphere")
    if sess is None or not getattr(sess, "is_open", False):
        return out
    a = sess.about or {}
    out["about"] = {
        "api_type": a.get("api_type") or "",
        "version": a.get("version") or "",
        "build": a.get("build") or "",
        "product": a.get("product") or "",
    }
    inventory_read = False
    try:
        if sess.last_update is None and deadline - loop.time() > 1:  # no objects query ran
            await sess.refresh_inventory(runner.ctx, timeout=deadline - loop.time())
        # a completed full read (a failed one leaves an empty mirror: no hint from it)
        inventory_read = sess.waiter.last_full > 0 and sess.inventory_error is None
    except Exception as exc:  # noqa: BLE001 - the block says what it could read
        warnings.append(f"The inventory could not be read: {exc}"[:300])
    objects = dict(sess.mirror.flat)
    counts = sess.mirror.counts()
    out["inventory"] = {k: int(counts.get(k, 0)) for k in _empty_inventory()}
    pending = sess.take_inventory()
    out["tags_available"] = bool(pending is not None and pending.tags_available)
    out["conditions"] = conditions_out(condition_counts(objects, datetime.now(UTC)))
    if facts.template_id == VCENTER:
        out["hosts"] = hosts_out(objects, facts.devices, facts.host_cap)
    remaining = deadline - loop.time()
    if remaining > 1:
        try:
            rep = await privileges.check(sess, facts.batch, timeout=remaining)
            out["privileges"] = privileges_out(
                rep, privileges.blocking(rep, None, facts.protection)
            )
        except Exception as exc:  # noqa: BLE001
            warnings.append(f"The privileges could not be checked: {exc}"[:300])
            out["privileges"] = privileges_out(privileges.unknown(), False)
    else:
        warnings.append("The privileges were not checked: the preview's time limit was reached.")
    if inventory_read:
        out["privileges"] = with_visibility_hint(out["privileges"], out["inventory"])
    if warnings:
        out["warnings"] = warnings  # moved into the preview's `warnings` by the caller
    return out


def with_visibility_hint(priv: Mapping[str, Any], inventory: Mapping[str, int]) -> dict[str, Any]:
    """The `PrivilegeReport` with the "Propagate to children" hint added to its `message_l10n`
    when the inventory was read and holds no host and no VM (a role assigned on the vCenter
    object only). Information only: nothing else changes (state, blocking)."""
    from netmon.infra import texts

    out = dict(priv)
    if inventory.get("host", 0) or inventory.get("vm", 0):
        return out
    hint = texts.VSPHERE_NOTHING_VISIBLE
    msg = out.get("message_l10n") or {}
    out["message_l10n"] = {
        lang: f"{str(msg.get(lang) or '').rstrip('.')}. {hint[lang]}".lstrip(". ")
        for lang in ("en", "he")
    }
    return out


# ------------------------------------------------------------------ apply
async def check_body(session: Any, template_id: str, vs: Any) -> None:
    """422s of the body's `vsphere` (before anything remote or stored)."""
    from netmon.api.errors import validation_error
    from netmon.models import Group

    if vs is None:
        return
    if not applies(template_id):
        raise validation_error(
            ["body", "vsphere"], "only for vmware_vcenter or a standalone vmware_esxi_host"
        )
    for k in vs.conditions or {}:
        if k not in cd.CONDITIONS:
            raise validation_error(["body", "vsphere", "conditions", k], f"unknown condition: {k}")
    if vs.hosts is not None:
        if template_id != VCENTER:
            raise validation_error(
                ["body", "vsphere", "hosts"], "a standalone ESXi host has no hosts to add"
            )
        if await session.get(Group, vs.hosts.group_id) is None:
            raise validation_error(["body", "vsphere", "hosts", "group_id"], "group does not exist")


async def before_bind(session: Any, device: Any, vs: Any) -> dict[str, Any] | None:
    """With `accept_risk_digest`: a fresh privilege check (own short session) — another digest
    → `409 privileges_changed` (nothing created). Returns the report to store."""
    if vs is None or vs.accept_risk_digest is None:
        return None
    from netmon.api.errors import ApiError
    from netmon.infra import credentials as cr
    from netmon.infra.collector.interface import CollectFailure, DeviceRef
    from netmon.infra.vsphere import client, privileges
    from netmon.infra.vsphere.session import VsphereSession
    from netmon.services import settings as settings_svc

    if not client.installed():
        raise ApiError(502, "vsphere_error", "vSphere collector not installed")
    res = await cr.resolve_device(session, device, cr.VSPHERE)
    secret = await cr.open_handle(session, res.handle) if res.handle is not None else None
    batch = int(await settings_svc.get(session, "infra_vsphere_privilege_batch"))
    ref = DeviceRef(device.id, device.name, device.host, device.infra_kind)
    await session.rollback()  # no transaction open while the vCenter answers
    sess = VsphereSession()
    try:
        await sess.open(ref, secret)
        rep = await privileges.check(sess, batch)
    except CollectFailure as exc:
        raise ApiError(502, "vsphere_error", f"vSphere check failed at {exc.step}: {exc}") from None
    finally:
        await sess.close()
    if rep.get("digest") != vs.accept_risk_digest:
        raise ApiError(
            409,
            "privileges_changed",
            "The privileges changed since they were shown: review them again",
            [{"digest": rep.get("digest")}],
        )
    return rep


def _checked(rt: Any) -> set[int]:
    """Bindings known to have no pending host choice (one look-up per binding per process)."""
    c = getattr(rt, "infra_bind_hosts_checked", None)
    if c is None:
        c = set()
        rt.infra_bind_hosts_checked = c
    return c


def _actor(actx: Any) -> dict[str, Any]:
    return {
        "type": actx.actor_type,
        "user_id": actx.actor_user_id,
        "name": actx.actor_name,
        "token_id": actx.token_id,
        "ip": actx.ip,
    }


async def after_bind(
    session: Any,
    rt: Any,
    b: Any,
    device: Any,
    vs: Any,
    rep: dict[str, Any] | None,
    actx: Any,
    lang: str,
) -> None:
    """In the bind's transaction: condition rows + sensors (the dialog's switches), the
    privilege report and its acceptance. The host choice is kept for the first inventory."""
    from sqlalchemy import text

    from netmon.infra.inventory import sources
    from netmon.services import audit

    if not applies(b.template_id):
        return
    # the source row is created with the binding (data-model § `infra_vsphere_sources`), so
    # every route keyed by it answers before the first collection
    await session.execute(
        text(
            "INSERT INTO infra_vsphere_sources (binding_id) VALUES (:b) "
            "ON CONFLICT (binding_id) DO NOTHING"
        ),
        {"b": b.id},
    )
    await ic.ensure(
        session, b.id, device, b.template_id, enabled=(vs.conditions if vs else None), lang=lang
    )
    if rep is not None:
        await sources.apply_report(session, rt, b.id, device, rep)
        await session.execute(
            text(
                "UPDATE infra_vsphere_sources SET risk_accepted_digest = :d, "
                "risk_accepted_at = now(), risk_accepted_by = :u WHERE binding_id = :b"
            ),
            {"d": rep.get("digest"), "u": actx.actor_user_id, "b": b.id},
        )
        ids = sorted(str(e.get("privilege")) for e in rep.get("excess") or [])
        await audit.record(
            session,
            actx,
            "infra_vsphere.risk_accept",
            audit.entity("device", device.id, device.name, device_id=device.id),
            {
                "privileges": [None, ids],
                "digest": [None, rep.get("digest")],
                "binding_id": [None, b.id],
            },
        )
    if vs is not None and vs.hosts is not None:
        import json

        h = vs.hosts
        choice = {
            "group_id": h.group_id,
            "auto_add": bool(h.auto_add),
            "overrides": dict(h.overrides or {}) or None,
            "actor": _actor(actx),
        }
        await session.execute(
            text(
                "INSERT INTO infra_vsphere_sources AS s (binding_id, pending_hosts) "
                "VALUES (:b, CAST(:p AS jsonb)) ON CONFLICT (binding_id) DO UPDATE "
                "SET pending_hosts = EXCLUDED.pending_hosts"
            ),
            {"b": b.id, "p": json.dumps(choice)},
        )
        _checked(rt).discard(b.id)


def after_inventory(rt: Any, binding_ids: list[int]) -> None:
    """After an inventory write was committed: apply a stored bind-time host choice (once)."""
    checked = _checked(rt)
    for bid in dict.fromkeys(binding_ids):
        if bid not in checked:
            checked.add(bid)
            rt.spawn(apply_pending(rt, bid))


async def apply_pending(rt: Any, bid: int) -> bool:
    """Claim the binding's pending host choice (cleared in the same statement, so it is applied
    once) and apply it; on a failure the choice is put back for the next inventory write."""
    import json
    import logging

    from sqlalchemy import text

    from netmon.infra.inventory import hosts
    from netmon.services import audit

    async with rt.sessionmaker() as session:
        from netmon.infra.inventory import locks  # QA D1: the source lock first

        if not await locks.lock_binding_root(session, bid):
            return False
        p = (
            await session.execute(
                text(
                    "UPDATE infra_vsphere_sources s SET pending_hosts = NULL FROM "
                    "(SELECT pending_hosts FROM infra_vsphere_sources WHERE binding_id = :b "
                    "FOR UPDATE) o WHERE s.binding_id = :b AND o.pending_hosts IS NOT NULL "
                    "RETURNING o.pending_hosts"
                ),
                {"b": bid},
            )
        ).scalar_one_or_none()
        await session.commit()
    if p is None:
        return False
    a = p.get("actor") or {}
    ctx = audit.AuditCtx(
        actor_type=str(a.get("type") or "system"),
        actor_user_id=a.get("user_id"),
        actor_name=str(a.get("name") or ""),
        token_id=a.get("token_id"),
        ip=a.get("ip"),
        enabled=audit.audit_enabled(rt),
    )
    try:
        await hosts.apply(
            rt.sessionmaker,
            rt,
            bid,
            group_id=int(p["group_id"]),
            overrides=p.get("overrides"),
            ctx=ctx,
            auto_add=bool(p.get("auto_add", True)),
        )
    except Exception:
        logging.getLogger("netmon.infra.inventory").exception("bind-time host choice failed")
        async with rt.sessionmaker() as session:
            await session.execute(
                text(
                    "UPDATE infra_vsphere_sources SET pending_hosts = CAST(:p AS jsonb) "
                    "WHERE binding_id = :b AND pending_hosts IS NULL"
                ),
                {"b": bid, "p": json.dumps(p)},
            )
            await session.commit()
        _checked(rt).discard(bid)
        return False
    return True
