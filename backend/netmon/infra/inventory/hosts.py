"""[infra-S1] S1-10 ESXi hosts as devices (owner decision 2, data-model § ESXi hosts as devices).

- **Preview** (`preview`, from the stored inventory, no remote call): every present `host`
  object with its proposal — `existing` (already this vCenter's host device), `link` (exactly
  one device has the same name, case-insensitive, also the short name before the first dot, or
  whose `host` equals the host's `mgmt_ip`), `create` (no match), or `skip` with `ambiguous`
  (more than one match, or the one matching device is also the only match of another host:
  never linked automatically, "needs a decision"; a vCenter's own device is never a
  candidate); `over_cap` for those beyond `infra_vsphere_host_device_cap` (counting host
  devices already linked to this vCenter). Confirm re-checks each link target in its
  transaction (linked meanwhile → skipped), so one device never gets two objects.
- **Confirm** (`confirm`): nothing is created before it. Per host the override or the
  proposal; creates / links in transactions of at most `BATCH` hosts: device (`name` = host
  name, `host` = `mgmt_ip` or the name, `infra_kind = 'hypervisor'`, the target group), the
  object's device link, a `vmware_esxi_host` binding with `via_binding_id` / `object_ref`
  (its sensors and the device's `vsphere` collection-status sensor), the `member_of` relation.
  Hosts beyond the cap are not created ("not added (limit)") with one warning event. One audit
  entry `infra_vsphere.hosts_confirm` and one `infra_sync` event. Repeatable.
- **Later additions** (`auto_add`, queued by the inventory writer when new host objects
  appear, `hosts_auto_add` on, the preview confirmed): a host first seen after the confirmation
  is linked (unique match) or created; ambiguous → not added (listed "needs a decision"); the
  cap applies; audit `infra_vsphere.host_add` (actor system), one `infra_sync` event per batch.
- Whether this vCenter **created** a device or **linked** an existing one is kept on the object
  (`attributes.device_origin`, a writer-kept key): unbinding the vCenter deletes / pauses only
  devices it created; linked devices are only unlinked.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import text

from netmon.infra import event_texts

BATCH = 100
ORIGIN_KEY = "device_origin"  # "created" | "linked"
HOST_TEMPLATE = "vmware_esxi_host"


@dataclass
class HostItem:
    object_id: int
    ref: str
    name: str
    cluster: str | None
    connection: str | None
    mgmt_ip: str | None
    version: str | None
    device_id: int | None
    first_seen: datetime | None
    match: dict[str, Any] | None = None
    ambiguous: bool = False
    proposed: str = "create"
    over_cap: bool = False

    def out(self) -> dict[str, Any]:
        return {
            "object_id": self.object_id,
            "ref": self.ref,
            "name": self.name,
            "cluster": self.cluster,
            "connection": self.connection,
            "mgmt_ip": self.mgmt_ip,
            "version": self.version,
            "device_id": self.device_id,
            "match": self.match,
            "ambiguous": self.ambiguous,
            "proposed": self.proposed,
            "over_cap": self.over_cap,
        }


@dataclass
class Plan:
    items: list[HostItem] = field(default_factory=list)
    cap: int = 200
    existing: int = 0

    def out(self) -> dict[str, Any]:
        return {
            "items": [i.out() for i in self.items],
            "total": len(self.items),
            "would_create": sum(1 for i in self.items if i.proposed == "create" and not i.over_cap),
            "would_link": sum(1 for i in self.items if i.proposed == "link" and not i.over_cap),
            "over_cap": sum(1 for i in self.items if i.over_cap),
            "cap": self.cap,
        }


def _short(name: str) -> str:
    return name.split(".", 1)[0].lower()


def match_devices(
    name: str, mgmt_ip: str | None, devices: list[Mapping[str, Any]]
) -> list[Mapping[str, Any]]:
    """Devices that match a host: same name (case-insensitive), same short name, or `host`
    equal to the host's management address. Pure."""
    n, s = name.lower(), _short(name)
    out = []
    for d in devices:
        dn = str(d["name"]).lower()
        by_name = dn == n or _short(dn) == s
        by_addr = bool(mgmt_ip) and str(d["host"]) == mgmt_ip
        if by_name or by_addr:
            out.append({**d, "_by": "name" if by_name else "address"})
    return out


async def _devices(session: Any) -> list[dict[str, Any]]:
    """Candidate devices: not already the device of an inventory object, not a vCenter's own
    device (the device a vSphere source binding is on: a host or VM never links to it)."""
    rows = await session.execute(
        text(
            "SELECT d.id, d.name, d.host FROM devices d WHERE NOT EXISTS "
            "(SELECT 1 FROM infra_objects o WHERE o.device_id = d.id) AND NOT EXISTS "
            "(SELECT 1 FROM infra_objects o WHERE o.source_device_id = d.id) AND NOT EXISTS "
            "(SELECT 1 FROM template_bindings b WHERE b.device_id = d.id "
            "AND b.template_id = 'vmware_vcenter')"
        )
    )
    return [dict(r._mapping) for r in rows]  # noqa: SLF001


async def link_target_error(session: Any, device_id: int) -> str | None:
    """Why `device_id` cannot be linked to an inventory object now (None: it can)."""
    r = (
        await session.execute(
            text(
                "SELECT EXISTS (SELECT 1 FROM infra_objects WHERE device_id = :d) AS linked, "
                "(EXISTS (SELECT 1 FROM infra_objects WHERE source_device_id = :d) OR EXISTS "
                "(SELECT 1 FROM template_bindings WHERE device_id = :d "
                "AND template_id = 'vmware_vcenter')) AS vcenter"
            ),
            {"d": device_id},
        )
    ).one()
    if r.vcenter:
        return "a vCenter's own device cannot be linked"
    if r.linked:
        return "device is already linked to an inventory object"
    return None


async def _host_objects(session: Any, bid: int) -> list[HostItem]:
    rows = await session.execute(
        text(
            "SELECT o.id, o.ref, o.name, o.device_id, o.first_seen, o.attributes, c.name AS cl "
            "FROM infra_objects o LEFT JOIN infra_objects c ON c.binding_id = o.binding_id "
            "AND c.ref = o.attributes->>'cluster_ref' AND c.type = 'cluster' "
            "WHERE o.binding_id = :b AND o.type = 'host' AND o.deleted_at IS NULL "
            "ORDER BY lower(o.name), o.id"
        ),
        {"b": bid},
    )
    out = []
    for r in rows:
        a = dict(r.attributes or {})
        ip = a.get("mgmt_ip")
        out.append(
            HostItem(
                int(r.id),
                r.ref,
                r.name,
                r.cl,
                a.get("connection"),
                str(ip) if ip else None,
                a.get("version"),
                r.device_id,
                r.first_seen,
            )  # fmt: skip
        )
    return out


async def preview(session: Any, bid: int) -> Plan:
    from netmon.services import settings as settings_svc

    cap = int(await settings_svc.get(session, "infra_vsphere_host_device_cap"))
    items = await _host_objects(session, bid)
    devices = await _devices(session)
    return plan_of(items, devices, cap)


def plan_of(items: list[HostItem], devices: list[Mapping[str, Any]], cap: int) -> Plan:
    """The proposal for `items` against the candidate `devices` (pure; [S1-14] the bind preview
    uses it on the hosts read in the dry run)."""
    plan = Plan(items, cap)
    plan.existing = sum(1 for i in items if i.device_id is not None)
    used = plan.existing
    found_by: dict[str, list[Mapping[str, Any]]] = {}  # by ref (dry run: no ids yet)
    claims: dict[int, int] = {}  # device id -> hosts whose only match it is
    for i in items:
        if i.device_id is None:
            found_by[i.ref] = match_devices(i.name, i.mgmt_ip, devices)
            if len(found_by[i.ref]) == 1:
                did = int(found_by[i.ref][0]["id"])
                claims[did] = claims.get(did, 0) + 1
    for i in items:
        if i.device_id is not None:
            i.proposed = "existing"
            continue
        found = found_by[i.ref]
        if len(found) == 1 and claims[int(found[0]["id"])] > 1:
            # one device matched by several hosts: never linked automatically
            i.ambiguous = True
            i.proposed = "skip"
        elif len(found) == 1:
            d = found[0]
            i.match = {"device_id": int(d["id"]), "device_name": d["name"], "by": d["_by"]}
            i.proposed = "link"
        elif len(found) > 1:
            i.ambiguous = True
            i.proposed = "skip"  # needs a decision: never linked automatically
        if i.proposed in ("link", "create"):
            if used >= cap:
                i.over_cap = True
            else:
                used += 1
    return plan


def _error(loc: list[Any], msg: str) -> Exception:
    from netmon.api.errors import validation_error

    return validation_error(loc, msg)


@dataclass
class Result:
    created: list[int] = field(default_factory=list)  # device ids
    linked: list[int] = field(default_factory=list)
    skipped: int = 0
    over_cap: int = 0
    names: list[str] = field(default_factory=list)


async def _make_host(
    session: Any, bid: int, item: HostItem, how: str, group_id: int, device_id: int | None,
    lang: str = "en",
) -> int:  # fmt: skip
    """Create or link one host device and its via-binding (in the caller's transaction)."""
    from netmon.models import Device

    if how == "link":
        assert device_id is not None
        dev = await session.get(Device, device_id)
        dev.infra_kind = "hypervisor"
    else:
        dev = Device(
            group_id=group_id,
            name=item.name[:255],
            host=(item.mgmt_ip or item.name)[:255],
            infra_kind="hypervisor",
            enabled=True,
        )
        session.add(dev)
        await session.flush()
    await session.execute(
        text(
            "UPDATE infra_objects SET device_id = :d, "
            "attributes = attributes || CAST(:a AS jsonb), updated_at = now() WHERE id = :o"
        ),
        {"d": dev.id, "a": json.dumps({ORIGIN_KEY: "linked" if how == "link" else "created"}),
         "o": item.object_id},
    )  # fmt: skip
    await bind_defaults(session, dev, HOST_TEMPLATE, lang, via=bid, ref=item.ref)
    return int(dev.id)


async def bind_defaults(
    session: Any,
    dev: Any,
    template_id: str,
    lang: str = "en",
    *,
    via: int | None = None,
    ref: str | None = None,
) -> str | None:
    """Bind a schema-2 template with its default params on `dev` (its sensors and the
    collection-status sensors of its sources) in the caller's transaction. Returns an error
    text instead of raising (a template that cannot be bound is reported, never fatal)."""
    from netmon.infra.bindings import resolve
    from netmon.infra.bindings import service as svc
    from netmon.models.infra import TemplateBinding

    template = svc.registry_template(template_id)
    if template is None:
        return f"unknown template: {template_id}"
    try:
        params = resolve.validate_params(template, {})
    except resolve.ParamError as exc:
        return f"cannot bind with defaults: {exc}"[:300]
    ikey = resolve.instance_key(template, params)
    if await svc.find_binding(session, dev.id, template_id, ikey) is not None:
        return None  # already bound: nothing to do
    limit = await svc.setting(session, "infra_binding_snapshot_max_bytes")
    try:
        snap = svc.snapshot_or_error(template, params, limit)
    except Exception as exc:  # noqa: BLE001 - reported per device
        return f"cannot bind: {exc}"[:300]
    b = TemplateBinding(
        device_id=dev.id,
        template_id=template_id,
        template_version=int(template["version"]),
        template_source="user" if template.get("source") == "user" else "builtin",
        instance_key=ikey,
        params=params,
        resolved=snap,
        resolved_digest=resolve.digest(template),
        state="active",
        via_binding_id=via,
        object_ref=ref,
    )
    session.add(b)
    await session.flush()
    sensors = svc.build_binding_sensors(b, snap, lang, dev.enabled)
    for src in resolve.sources(snap):
        if await svc.status_sensor(session, dev.id, src) is None:
            sensors.append(svc.build_status_sensor(dev.id, src, dev.enabled))
    session.add_all(sensors)
    # [infra-S6] QA8 DEFECT_CONFIRM_BIND: its instance sets, as POST …/bindings creates them,
    # and the binding noted for the caller's first run after the commit (svc.first_run)
    session.add_all(svc.set_rows(b, snap, await svc.setting(session, "infra_set_max_instances")))
    svc.note_new_binding(session, int(b.id))
    return None


async def apply(
    session_factory: Any,
    rt: Any,
    bid: int,
    *,
    group_id: int,
    overrides: Mapping[str, str] | None,
    only_new_since: datetime | None = None,
    ctx: Any = None,
    action: str = "infra_vsphere.hosts_confirm",
    auto_add: bool | None = None,
) -> Result:
    """Create / link the hosts of the plan (confirm, or a later automatic addition when
    `only_new_since` is set: hosts first seen after it, ambiguous ones left out). Each batch of
    ≤ `BATCH` hosts is one transaction; the audit entry and the events go with the last one."""
    from netmon.services import audit
    from netmon.services import events as events_svc

    async with session_factory() as session:
        plan = await preview(session, bid)
        vc = (
            await session.execute(
                text(
                    "SELECT d.id, d.name, d.group_id FROM template_bindings b "
                    "JOIN devices d ON d.id = b.device_id WHERE b.id = :b"
                ),
                {"b": bid},
            )
        ).one()
    over = dict(overrides or {})
    todo: list[tuple[HostItem, str, int | None]] = []
    res = Result()
    used = plan.existing
    for i in plan.items:
        if i.proposed == "existing":
            continue
        if only_new_since is not None and (i.first_seen is None or i.first_seen <= only_new_since):
            continue
        how = over.get(i.ref, i.proposed)
        if how == "skip":
            res.skipped += 1
            continue
        if how == "link" and (i.match is None or i.ambiguous):
            res.skipped += 1  # an override was validated before; here: not linkable any more
            continue
        if used >= plan.cap:
            res.over_cap += 1
            continue
        used += 1
        todo.append((i, how, i.match["device_id"] if how == "link" and i.match else None))
    linked_now: set[int] = set()
    for start in range(0, max(len(todo), 1), BATCH):
        chunk = todo[start : start + BATCH]
        last = start + BATCH >= len(todo)
        async with session_factory() as session:
            from netmon.infra.inventory import locks  # [infra-S1] QA D1 lock order (B1)

            if not await locks.share_binding(session, bid):
                break  # the binding was deleted meanwhile: nothing more to add
            for i, how, did in chunk:
                if did is not None and (
                    did in linked_now or await link_target_error(session, did) is not None
                ):
                    res.skipped += 1  # linked meanwhile: never two objects on one device
                    continue
                if did is not None:
                    linked_now.add(did)
                dev_id = await _make_host(session, bid, i, how, group_id, did)
                (res.linked if how == "link" else res.created).append(dev_id)
                res.names.append(i.name)
            if chunk:
                from netmon.infra.inventory.writer import sync_relations

                await session.flush()
                await sync_relations(session, bid, vc.id)
            evs = []
            if last:
                if only_new_since is None:
                    await session.execute(
                        text(
                            "INSERT INTO infra_vsphere_sources AS s (binding_id, hosts_group_id, "
                            "hosts_confirmed_at, hosts_auto_add) VALUES (:b, :g, now(), :a) "
                            "ON CONFLICT (binding_id) DO UPDATE SET hosts_group_id = :g, "
                            "hosts_auto_add = :a, hosts_confirmed_at = "
                            "COALESCE(s.hosts_confirmed_at, now())"
                        ),
                        {"b": bid, "g": group_id, "a": bool(auto_add)},
                    )
                actx = ctx if ctx is not None else audit.AuditCtx.system(rt)
                await audit.record(
                    session,
                    actx,
                    action,
                    audit.entity("device", vc.id, vc.name, device_id=vc.id),
                    {
                        "group_id": [None, group_id],
                        "auto_add": [None, auto_add],
                        "created": [None, len(res.created)],
                        "linked": [None, len(res.linked)],
                        "skipped": [None, res.skipped],
                        "over_cap": [None, res.over_cap],
                        "overrides": [None, over or None],
                    },
                )
                n = len(res.created) + len(res.linked)
                if n:
                    evs.append(
                        await events_svc.add_event(
                            session,
                            "infra_sync",
                            event_texts.render(
                                "infra_sync",
                                "hosts_added_one" if n == 1 else "hosts_added",
                                count=n,
                                vc=vc.name,
                            )["en"],  # fmt: skip
                            device_id=vc.id,
                            device_name=vc.name,
                            group_id=vc.group_id,
                        )
                    )
                if res.over_cap:
                    evs.append(
                        await events_svc.add_event(
                            session,
                            "infra_sync",
                            event_texts.render(
                                "infra_sync",
                                "hosts_capped_one" if res.over_cap == 1 else "hosts_capped",
                                count=res.over_cap,
                                vc=vc.name,
                                cap=plan.cap,
                                setting="infra_vsphere_host_device_cap",
                            )["en"],  # fmt: skip
                            device_id=vc.id,
                            device_name=vc.name,
                            group_id=vc.group_id,
                        )
                    )
            await session.commit()
        events_svc.published(rt, evs)
    ids = res.created + res.linked
    if ids:
        rt.hub.broadcast(
            "config.changed",
            {"entity": "device", "id": ids[0], "ids": ids, "action": "created"},
        )
        rt.request_rollup()
        coll = getattr(rt, "infra_collector", None)
        if coll is not None:
            from netmon.infra.bindings import service as svc

            svc.collector_changed(rt, bid)
    return res


async def auto_add(rt: Any, bid: int) -> Result | None:
    """Later additions (writer-queued): only after a confirmation and with `hosts_auto_add`."""
    async with rt.sessionmaker() as session:
        src = (
            await session.execute(
                text(
                    "SELECT hosts_group_id, hosts_confirmed_at, hosts_auto_add "
                    "FROM infra_vsphere_sources WHERE binding_id = :b"
                ),
                {"b": bid},
            )
        ).first()
    if src is None or src.hosts_confirmed_at is None or not src.hosts_auto_add:
        return None
    if src.hosts_group_id is None:
        return None  # the target group was deleted: nothing is added until a new confirmation
    return await apply(
        rt.sessionmaker,
        rt,
        bid,
        group_id=int(src.hosts_group_id),
        overrides=None,
        only_new_since=src.hosts_confirmed_at,
        action="infra_vsphere.host_add",
        auto_add=True,
    )


def needs_decision(plan: Plan) -> int:
    return sum(1 for i in plan.items if i.ambiguous)


def now_utc() -> datetime:
    return datetime.now(UTC)


@dataclass
class UnbindPlan:
    created: list[int] = field(default_factory=list)  # devices this vCenter created
    linked: list[int] = field(default_factory=list)  # pre-existing devices it linked
    via: list[int] = field(default_factory=list)  # bindings collecting through it


async def unbind_plan(session: Any, bid: int) -> UnbindPlan:
    """What unbinding a vCenter touches (api.md `DELETE /api/bindings/{id}` `devices`): the
    host devices and promoted VMs it created, the devices it linked, its via-bindings."""
    out = UnbindPlan()
    for r in await session.execute(
        text(
            "SELECT device_id, attributes->>:k AS origin FROM infra_objects "
            "WHERE binding_id = :b AND device_id IS NOT NULL ORDER BY device_id"
        ),
        {"b": bid, "k": ORIGIN_KEY},
    ):
        (out.linked if r.origin == "linked" else out.created).append(int(r.device_id))
    out.via = [
        int(x)
        for x in (
            await session.execute(
                text("SELECT id FROM template_bindings WHERE via_binding_id = :b ORDER BY id"),
                {"b": bid},
            )
        ).scalars()
    ]
    return out
