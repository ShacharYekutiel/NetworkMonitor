"""[infra-S1] S1-13 promotion of inventory VMs to devices (owner decision D17; data-model § VMs:
promotion; api.md `PromoteRequest` / `PromoteResult`).

Promote = in one transaction: create the device (`name` = the VM's name, `host` = its `ip`, else
its `hostname`, else the name; `infra_kind = 'vm'` (a host object: `hypervisor`), the chosen
group, `dependency_mode = 'infra'`), link the object (`attributes.device_origin = created`),
write the `runs_on` relation when the host has a device, add a `ping` sensor when `add_ping`
and the VM has an address, bind each chosen schema-2 template with its defaults. Schema-1
templates are applied after the commit (their own per-device lock and transaction). A template
that cannot apply is reported per VM, never fatal. Linking an existing device instead of
creating one (`link`) records `device_origin = linked`.

Skipped: `already_device`, `vm_template` (`attributes.template`), `removed`, `not_found`,
`not_promotable` (a type other than vm / host). Manual promotion is not capped (an explicit
choice per VM) but counts toward `infra_vm_autopromote_cap`; the rules (`rules.py`) are.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import text

from netmon.infra.inventory.hosts import (
    ORIGIN_KEY,
    bind_defaults,
    link_target_error,
    match_devices,
)

MAX_OBJECTS = 100
MAX_TEMPLATES = 10


@dataclass
class Request:
    object_ids: list[int]
    group_id: int
    templates: list[str] = field(default_factory=list)
    add_ping: bool = True
    link: dict[int, int] = field(default_factory=dict)
    dry_run: bool = False


def template_kind(template_id: str) -> str | None:
    """ "schema2" | "schema1" | None (unknown)."""
    from netmon.templates import registry

    reg = registry.current()
    if template_id in reg.service_by_id:
        return "schema2"
    if template_id in reg.by_id:
        return "schema1"
    return None


def check_templates(ids: list[str]) -> str | None:
    if len(ids) > MAX_TEMPLATES:
        return f"at most {MAX_TEMPLATES} templates"
    for t in ids:
        if template_kind(t) is None:
            return f"unknown template: {t}"
    return None


def address_of(attrs: Mapping[str, Any]) -> str | None:
    for key in ("ip", "hostname"):
        v = attrs.get(key)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return None


async def objects(session: Any, ids: list[int]) -> dict[int, Any]:
    rows = await session.execute(
        text(
            "SELECT id, binding_id, source_device_id, type, ref, name, attributes, device_id, "
            "deleted_at FROM infra_objects WHERE id = ANY(:i)"
        ),
        {"i": list(ids)},
    )
    return {int(r.id): r for r in rows}


async def count_promoted(session: Any, bid: int) -> int:
    return int(
        (
            await session.execute(
                text(
                    "SELECT count(*) FROM infra_objects WHERE binding_id = :b AND type = 'vm' "
                    "AND device_id IS NOT NULL"
                ),
                {"b": bid},
            )
        ).scalar_one()
    )


def skip_reason(o: Any) -> str | None:
    if o is None:
        return "not_found"
    if o.type not in ("vm", "host"):
        return "not_promotable"
    if o.deleted_at is not None:
        return "removed"
    if o.device_id is not None:
        return "already_device"
    if o.type == "vm" and (o.attributes or {}).get("template") is True:
        return "vm_template"
    return None


async def _ping(session: Any, device: Any) -> Any:
    from netmon.models import Sensor
    from netmon.poller.sensor_types import default_sensor_name, validate_config
    from netmon.services import settings as settings_svc
    from netmon.services.sensors import build_channels

    cfg = validate_config("ping", {})
    s = Sensor(
        device_id=device.id,
        name=default_sensor_name("ping", cfg),
        type="ping",
        config=cfg,
        interval_s=int(await settings_svc.get(session, "default_interval_s")),
        enabled=True,
        status="unknown",
        status_message="",
        state={},
        sort_order=0,
        channels=build_channels("ping", {}),
        origin="auto",
    )
    session.add(s)
    return s


async def promote(
    rt: Any,
    req: Request,
    *,
    ctx: Any = None,
    rule_id: int | None = None,
    lang: str = "en",
) -> dict[str, Any]:
    """Run (or dry-run) a promotion; one transaction for the devices, schema-1 templates after
    it. Returns api.md `PromoteResult`."""
    from netmon.infra.inventory.writer import sync_relations
    from netmon.models import Device
    from netmon.services import audit

    created: list[dict[str, Any]] = []
    linked: list[dict[str, int]] = []
    skipped: list[dict[str, Any]] = []
    ping_ids: list[int] = []
    schema1: list[tuple[int, int, str]] = []  # (created index, device id, template id)
    new_bindings: list[int] = []  # [infra-S6] their first probe and collection after the commit
    bid = None
    vc_id = None
    async with rt.sessionmaker() as session:
        objs = await objects(session, req.object_ids)
        if not req.dry_run:  # [infra-S1] QA D1 lock order (B1): the source binding first
            from netmon.infra.inventory import locks

            for b in sorted({int(o.binding_id) for o in objs.values()}):
                if not await locks.share_binding(session, b):
                    objs = {}  # the vCenter was deleted meanwhile: nothing to promote
                    break
            if objs:
                objs = await objects(session, req.object_ids)  # read again under the lock
        candidates = None
        claims: dict[int, int] = {}  # dry run: device id -> objects whose only match it is
        for oid in req.object_ids:
            o = objs.get(oid)
            reason = skip_reason(o)
            if reason is not None:
                skipped.append({"object_id": oid, "reason": reason})
                continue
            bid, vc_id = int(o.binding_id), int(o.source_device_id)
            attrs = dict(o.attributes or {})
            if req.dry_run:
                if candidates is None:
                    from netmon.infra.inventory.hosts import _devices

                    candidates = await _devices(session)
                found = match_devices(o.name, address_of(attrs), candidates)
                item: dict[str, Any] = {
                    "object_id": oid,
                    "device_id": None,
                    "name": o.name,
                    "templates": [{"id": t, "ok": True, "message": None} for t in req.templates],
                    "match": None,
                    "ambiguous": len(found) > 1,
                }
                if len(found) == 1:
                    claims[int(found[0]["id"])] = claims.get(int(found[0]["id"]), 0) + 1
                    item["match"] = {
                        "device_id": int(found[0]["id"]),
                        "device_name": found[0]["name"],
                        "by": found[0]["_by"],
                    }
                if oid in req.link:
                    linked.append({"object_id": oid, "device_id": req.link[oid]})
                else:
                    created.append(item)
                continue
            if oid in req.link:
                dev = await session.get(Device, req.link[oid])
                if dev is None or await link_target_error(session, int(dev.id)) is not None:
                    # gone or linked meanwhile: never two objects on one device
                    skipped.append({"object_id": oid, "reason": "not_found"})
                    continue
                dev.infra_kind = "vm" if o.type == "vm" else "hypervisor"
                origin = "linked"
            else:
                dev = Device(
                    group_id=req.group_id,
                    name=o.name[:255],
                    host=(address_of(attrs) or o.name)[:255],
                    infra_kind="vm" if o.type == "vm" else "hypervisor",
                    enabled=True,
                    dependency_mode="infra" if o.type == "vm" else "inherit",
                )
                session.add(dev)
                await session.flush()
                origin = "created"
            await session.execute(
                text(
                    "UPDATE infra_objects SET device_id = :d, attributes = attributes || "
                    "CAST(:a AS jsonb), updated_at = now() WHERE id = :o"
                ),
                {"d": dev.id, "a": json.dumps({ORIGIN_KEY: origin}), "o": oid},
            )
            if origin == "linked":
                linked.append({"object_id": oid, "device_id": int(dev.id)})
                continue
            if req.add_ping and address_of(attrs):
                ping = await _ping(session, dev)
                await session.flush()
                ping_ids.append(int(ping.id))
            results = []
            for t in req.templates:
                if template_kind(t) == "schema2":
                    err = await bind_defaults(session, dev, t, lang)
                    results.append({"id": t, "ok": err is None, "message": err})
                else:
                    results.append({"id": t, "ok": True, "message": None})
                    schema1.append((len(created), int(dev.id), t))
            created.append(
                {"object_id": oid, "device_id": int(dev.id), "name": o.name, "templates": results}
            )
        for c in created if req.dry_run else ():
            m = c.get("match")
            if m is not None and claims.get(m["device_id"], 0) > 1:
                c["match"], c["ambiguous"] = None, True  # one device for several VMs
        if bid is not None and not req.dry_run and (created or linked):
            await session.flush()
            await sync_relations(session, bid, vc_id)
        count_after = await count_promoted(session, bid) if bid is not None else 0
        from netmon.services import settings as settings_svc

        cap = int(await settings_svc.get(session, "infra_vm_autopromote_cap"))
        if req.dry_run:
            count_after += sum(1 for c in created if objs[c["object_id"]].type == "vm")
            count_after += sum(1 for c in linked if objs[c["object_id"]].type == "vm")
            await session.rollback()
        elif created or linked:
            actx = ctx if ctx is not None else audit.AuditCtx.system(rt)
            vc_name = (
                await session.execute(text("SELECT name FROM devices WHERE id = :d"), {"d": vc_id})
            ).scalar_one_or_none()
            await audit.record(
                session,
                actx,
                "infra_object.promote",
                audit.entity("device", vc_id, vc_name, device_id=vc_id),
                {
                    "objects": [None, [objs[c["object_id"]].ref for c in created + linked]],
                    "names": [None, [objs[c["object_id"]].name for c in created + linked]],
                    "group_id": [None, req.group_id],
                    "templates": [None, req.templates],
                    "created": [None, len(created)],
                    "linked": [None, len(linked)],
                    "skipped": [None, len(skipped)],
                    **({"rule_id": [None, rule_id]} if rule_id is not None else {}),
                },
            )
            await session.commit()
            from netmon.infra.bindings import service as svc

            new_bindings = svc.take_new_bindings(session)
    if not req.dry_run:
        await _after(rt, created, linked, ping_ids, schema1, lang)
        from netmon.infra.bindings import service as svc

        svc.first_run(rt, new_bindings)  # as the members / nodes confirms (DEFECT_CONFIRM_BIND)
    return {
        "created": created,
        "linked": linked,
        "skipped": skipped,
        "count_after": count_after,
        "cap": cap,
    }


async def _after(
    rt: Any,
    created: list[dict[str, Any]],
    linked: list[dict[str, int]],
    ping_ids: list[int],
    schema1: list[tuple[int, int, str]],
    lang: str,
) -> None:
    from netmon.templates.apply import apply_template
    from netmon.templates.builtin import get_template

    for idx, device_id, tid in schema1:
        t = get_template(tid)
        try:
            if t is None:
                raise ValueError(f"unknown template: {tid}")
            await apply_template(rt, device_id, t, lang, broadcast=False)
        except Exception as exc:  # noqa: BLE001 - reported per VM, never fatal
            for r in created[idx]["templates"]:
                if r["id"] == tid:
                    r["ok"], r["message"] = False, str(exc)[:300]
    coll = getattr(rt, "infra_collector", None)
    if coll is not None and any(r["ok"] for c in created for r in c["templates"]):
        rt.spawn(coll.reload())  # the new bindings' units
    if rt.scheduler is not None:
        for sid in ping_ids:
            await rt.scheduler.upsert(sid)
    ids = [int(c["device_id"]) for c in created] + [int(c["device_id"]) for c in linked]
    if ids:
        rt.hub.broadcast(
            "config.changed", {"entity": "device", "id": ids[0], "ids": ids, "action": "created"}
        )
        rt.request_rollup()
        cascade = getattr(rt, "cascade", None)
        if cascade is not None:
            cascade.invalidate()
