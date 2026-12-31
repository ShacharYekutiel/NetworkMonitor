"""[1.11 stage B] The templates tab of a device: its template links (both schemas), each with
its sensors and their "from template" state, and the unlink with a preview (docs/design-1.11.md
§1.3; api.md § [1.11 stage B] Template links).

A sensor of a link is

- `linked`: it follows the template (no field overridden, every channel follows);
- `overridden`: the user changed a field (`sensors.overrides`) or a channel's thresholds
  (`sensor_channels.follow = false`); `overridden` / `thresholds_overridden` name them;
- `not_linked`: it belongs to the binding but holds no item of the link (a duplicate item of a
  schema-2 binding, or one the collector links at its next plan reload).

Unlink of one link, always previewed (`plan`) and applied only with the preview's `token`:

- `keep`: the sensors become standalone with their current values (schema 1: the link and its
  item are cleared, `origin = manual`, every channel keeps its thresholds; schema 2: detached
  exactly as `DELETE /api/bindings/{id}?sensors=keep`);
- `pause`: as `keep`, and the sensors are paused;
- `remove`: the sensors are deleted; their history stays until the history retention removes it
  (`retention_days`).

A schema-1 link's "keep in sync" (1.10 ש5) is turned off with it (its known / ignored rows are
kept). One `system` event per unlink. Schema-2 links follow the area toggles exactly as the 1.10
binding routes (`409 feature_disabled`)."""

from __future__ import annotations

import hashlib
import json
from typing import Any

from sqlalchemy import select, text

from netmon.links.guard import ALL_SCHEMAS

CHOICES = ("keep", "pause", "remove")
OVERRIDABLE = ("name", "interval_s", "config", "impact")
# vCenter / ESXi / cluster bindings created or linked devices: the new unlink keeps them
DEVICE_TEMPLATES_KEEP = ("vmware_vcenter", "vmware_esxi_host")


def _template(link: Any) -> dict[str, Any] | None:
    from netmon.templates import registry

    reg = registry.current()
    if int(link.schema) == 1:
        return reg.by_id.get(str(link.template_id))
    return reg.service_by_id.get(str(link.template_id))


def feature_of(link: Any) -> str:
    if int(link.schema) != 2:
        return ""
    meta = (link.resolved or {}).get("template") or {}
    return str((meta.get("requires") or {}).get("feature") or "")


def visible(rt: Any, link: Any) -> bool:
    """A schema-2 link is shown and changed only while its area toggle is ON (1.10 rule)."""
    if int(link.schema) != 2:
        return True
    features = getattr(rt, "features", None)
    return features is not None and features.enabled(feature_of(link))


def sensor_state(sensor: Any, link_id: int) -> dict[str, Any]:
    """The "from template" state of one sensor of a link."""
    fields = [f for f in OVERRIDABLE if (sensor.overrides or {}).get(f)]
    pinned = [c.key for c in sensor.channels if not c.follow]
    if sensor.link_id != link_id:
        state = "not_linked"
    elif fields or pinned:
        state = "overridden"
    else:
        state = "linked"
    return {
        "id": int(sensor.id),
        "name": sensor.name,
        "type": sensor.type,
        "enabled": bool(sensor.enabled),
        "status": sensor.status,
        "item_key": sensor.item_key if sensor.link_id == link_id else None,
        "from_template": state,
        "overridden": fields,
        "thresholds_overridden": pinned,
    }


async def links_of(session: Any, device_id: int) -> list[Any]:
    from netmon.models.infra import TemplateBinding

    rows = await session.execute(
        select(TemplateBinding)
        .where(TemplateBinding.device_id == device_id)
        .order_by(TemplateBinding.id)
        .execution_options(**ALL_SCHEMAS)
    )
    return list(rows.scalars().all())


async def get_link(session: Any, link_id: int, *, lock: bool = False) -> Any | None:
    from netmon.models.infra import TemplateBinding

    stmt = select(TemplateBinding).where(TemplateBinding.id == link_id)
    if lock:
        stmt = stmt.with_for_update()
    return (
        await session.execute(stmt.execution_options(**ALL_SCHEMAS, populate_existing=True))
    ).scalar_one_or_none()


async def members(session: Any, link: Any) -> list[Any]:
    """The sensors of a link: schema 1 its linked sensors; schema 2 the binding's sensors (the
    1.10 `config.binding_id`, linked or not) and those of its via-bindings (an unbind treats them
    alike)."""
    from netmon.models import Sensor

    if int(link.schema) == 1:
        rows = await session.execute(
            select(Sensor).where(Sensor.link_id == link.id).order_by(Sensor.id)
        )
        return list(rows.scalars().all())
    from netmon.infra.bindings import service as svc
    from netmon.models.infra import TemplateBinding

    out = list(await svc.binding_sensors(session, link.id))
    via = (
        await session.execute(
            select(TemplateBinding.id)
            .where(TemplateBinding.via_binding_id == link.id)
            .order_by(TemplateBinding.id)
        )
    ).scalars()
    for vid in list(via):
        out += await svc.binding_sensors(session, vid)
    return out


async def status_sensors_removed(session: Any, link: Any) -> list[Any]:
    """Schema 2, `remove`: the collection-status sensors that go with the link (the last binding
    of their device and source), as the 1.10 unbind removes them."""
    from netmon.infra.bindings import resolve
    from netmon.infra.bindings import service as svc

    out = []
    for src in resolve.sources(link.resolved):
        if await svc.source_in_use(session, link.device_id, src, except_binding=link.id):
            continue
        st = await svc.status_sensor(session, link.device_id, src)
        if st is not None:
            out.append(st)
    return out


def _name(template: dict[str, Any] | None, link: Any) -> Any:
    if template is not None and template.get("name") is not None:
        return template["name"]
    return {"en": str(link.template_id), "he": str(link.template_id)}


async def link_view(session: Any, link: Any) -> dict[str, Any]:
    template = _template(link)
    sensors = [sensor_state(s, int(link.id)) for s in await members(session, link)]
    return {
        "link_id": int(link.id),
        "schema": int(link.schema),
        "template_id": str(link.template_id),
        "template_name": _name(template, link),
        "template_available": template is not None,
        "template_version": int(link.template_version),
        "latest_version": int(template.get("version") or 1) if template is not None else None,
        "instance_key": str(link.instance_key or ""),
        "state": str(link.state),
        "feature": feature_of(link) or None,
        "parent_link_id": link.parent_link_id,
        # [1.11 H7] a child link: whether its parent's template still includes its template
        # (false: paused and kept); null for a link of its own
        "included": None if link.parent_link_id is None else str(link.state) != "paused",
        "sensors": sensors,
        "counts": {
            "sensors": len(sensors),
            "linked": sum(1 for s in sensors if s["from_template"] == "linked"),
            "overridden": sum(1 for s in sensors if s["from_template"] == "overridden"),
            "not_linked": sum(1 for s in sensors if s["from_template"] == "not_linked"),
        },
    }


async def device_view(session: Any, rt: Any, device_id: int) -> dict[str, Any]:
    from netmon.models import Sensor

    rows = await links_of(session, device_id)
    shown = [b for b in rows if visible(rt, b)]
    items = [await link_view(session, b) for b in shown]
    in_links = {s["id"] for i in items for s in i["sensors"]}
    all_ids = set(
        (await session.execute(select(Sensor.id).where(Sensor.device_id == device_id))).scalars()
    )
    return {
        "device_id": device_id,
        "items": items,
        "standalone_sensors": len(all_ids - in_links),
        "hidden_links": len(rows) - len(shown),
    }


# ------------------------------------------------------------------ unlink
def _action(choice: str, sensor: Any) -> str:
    if choice == "remove":
        return "delete"
    if choice == "pause" and sensor.enabled:
        return "standalone_paused"
    return "standalone"


def token_of(body: dict[str, Any]) -> str:
    text_ = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text_.encode("utf-8")).hexdigest()


async def plan(session: Any, link: Any, choice: str) -> dict[str, Any]:
    """`UnlinkPreview`: every sensor of the link and what the choice does to it, and the token
    the apply must send back (a hash of exactly this plan). [1.11 H7] A parent's child links
    (`child_links`, each with its sensors) go with it, with the same choice; the token covers
    them too."""
    from netmon.links import nested

    own = await _plan_one(session, link, choice)
    children = []
    for c in await nested.descendants(session, int(link.id)):
        children.append(await _plan_one(session, c, choice))
    if not children:
        return own
    for k in own["counts"]:
        own["counts"][k] += sum(c["counts"][k] for c in children)
    own["child_links"] = [
        {k: c[k] for k in ("link_id", "schema", "template_id", "template_name", "parent_link_id",
                           "sensors", "status_sensors", "counts", "keep_in_sync_turned_off",
                           "devices_kept")}
        for c in children
    ]  # fmt: skip
    own["token"] = token_of({"own": own["token"], "children": [c["token"] for c in children]})
    return own


async def _plan_one(session: Any, link: Any, choice: str) -> dict[str, Any]:
    from netmon.models import Device

    device = await session.get(Device, link.device_id)
    sensors = await members(session, link)
    status = (
        await status_sensors_removed(session, link)
        if (choice == "remove" and int(link.schema) == 2)
        else []
    )
    sync_on = False
    if int(link.schema) == 1:
        sync_on = bool(
            (
                await session.execute(
                    text(
                        "SELECT enabled FROM device_template_sync WHERE device_id = :d "
                        "AND template_id = :t"
                    ),
                    {"d": link.device_id, "t": link.template_id},
                )
            ).scalar()
        )
    devices_kept = False
    if int(link.schema) == 2:
        devices_kept = link.template_id in DEVICE_TEMPLATES_KEEP or bool(
            (link.resolved or {}).get("members")
        )
    items = [
        {
            "id": int(s.id),
            "name": s.name,
            "type": s.type,
            "enabled": bool(s.enabled),
            "action": _action(choice, s),
        }
        for s in sensors
    ]
    status_items = [
        {"id": int(s.id), "name": s.name, "type": s.type, "enabled": bool(s.enabled),
         "action": "delete"}
        for s in status
        if s.id not in {i["id"] for i in items}
    ]  # fmt: skip
    body = {
        "link_id": int(link.id),
        "schema": int(link.schema),
        "template_id": str(link.template_id),
        "template_version": int(link.template_version),
        "instance_key": str(link.instance_key or ""),
        "choice": choice,
        "sensors": [[i["id"], i["enabled"], i["action"]] for i in items],
        "status_sensors": [i["id"] for i in status_items],
        "sync_off": sync_on,
        "devices_kept": devices_kept,
    }
    counts = {a: 0 for a in ("standalone", "standalone_paused", "delete")}
    for i in [*items, *status_items]:
        counts[i["action"]] += 1
    return {
        "link_id": int(link.id),
        "schema": int(link.schema),
        "template_id": str(link.template_id),
        "template_name": _name(_template(link), link),
        "device_id": int(link.device_id),
        "device_name": device.name if device is not None else None,
        "choice": choice,
        "sensors": items,
        "status_sensors": status_items,
        "counts": counts,
        "history": "kept_until_retention" if choice == "remove" else "kept",
        "keep_in_sync_turned_off": sync_on,
        "devices_kept": devices_kept,
        "parent_link_id": link.parent_link_id,
        "token": token_of(body),
    }


def event_message(view: dict[str, Any]) -> str:
    name = view["template_name"]
    tname = name.get("en") if isinstance(name, dict) else str(name)
    c = view["counts"]
    n = len(view["sensors"]) + len(view["status_sensors"])
    kids = view.get("child_links") or []
    n += sum(len(k["sensors"]) + len(k["status_sensors"]) for k in kids)
    what = {
        "keep": f"{n} sensors kept as standalone sensors",
        "pause": f"{n} sensors kept as standalone sensors ({c['standalone_paused']} paused)",
        "remove": f"{n} sensors deleted (their history is kept until the history retention)",
    }[view["choice"]]
    also = ""
    if kids:  # [1.11 H7]
        names = ", ".join(k["template_id"] for k in kids)
        also = f" (with its {len(kids)} included templates: {names})"
    return f"Template {tname} unlinked from {view['device_name']}{also}: {what}."


async def apply_schema1(
    session: Any, rt: Any, actx: Any, link: Any, view: dict[str, Any]
) -> tuple[list[Any], list[int]]:
    """Apply the plan of a schema-1 link in the caller's transaction (the sensors are locked
    root first by the caller). Returns (status events, deleted sensor ids)."""
    from netmon.api.sensors import delete_rows
    from netmon.models import Device, Sensor
    from netmon.services import audit
    from netmon.services.sensors import set_sensor_status

    choice = view["choice"]
    device = await session.get(Device, link.device_id)
    in_maint = rt.maintenance is not None and rt.maintenance.in_maintenance(link.device_id)
    rows = list(
        (
            await session.execute(
                select(Sensor)
                .where(Sensor.id.in_([i["id"] for i in view["sensors"]]))
                .order_by(Sensor.id)
                .with_for_update()
            )
        ).scalars()
    )
    evs: list[Any] = []
    deleted: list[int] = []
    if choice == "remove":
        await delete_rows(session, actx, rows, reason="template_unlinked")
        deleted = [int(s.id) for s in rows]
    else:
        for s in rows:
            s.link_id = None
            s.item_key = None
            s.overrides = {}
            s.origin = "manual"  # [1.11] standalone (dual-write: 1.10 reads it as manual)
            for ch in s.channels:
                ch.follow = False  # its current thresholds are its own now
            if choice == "pause" and s.enabled:
                s.enabled = False
                ev = await set_sensor_status(session, s, device, "paused", in_maintenance=in_maint)
                if ev is not None:
                    evs.append(ev)
    if view["keep_in_sync_turned_off"]:
        await session.execute(
            text(
                "UPDATE device_template_sync SET enabled = false WHERE device_id = :d "
                "AND template_id = :t"
            ),
            {"d": link.device_id, "t": link.template_id},
        )
    await session.execute(
        text("DELETE FROM template_bindings WHERE id = :l AND schema = 1"), {"l": link.id}
    )
    await audit.record(
        session,
        actx,
        "template_link.delete",
        audit.entity(
            "template_link",
            int(link.id),
            f"{link.template_id} on {view['device_name']}",
            device_id=int(link.device_id),
        ),
        {
            "template_id": [str(link.template_id), None],
            "choice": [None, choice],
            "sensor_count": [len(rows), None],
        },
    )
    return evs, deleted
