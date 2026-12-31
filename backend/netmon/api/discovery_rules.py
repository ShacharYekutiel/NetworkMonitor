"""[1.11 stage C] Discovery rules of a device's template links (api.md § [1.11 stage C]).

One API for the three kinds of rule (`snmp_table`: the 1.10 keep-in-sync, `snmp_interfaces`:
new, `instance_set`: the service templates' instance sets):

- `GET  /api/devices/{id}/discovery-rules` (viewer): the device's rules, and the rules it can have.
- `POST /api/devices/{id}/discovery-rules` (admin): create an SNMP rule on a device-template link,
  OFF (nothing is read until it is turned on).
- `GET  /api/discovery-rules/{id}` (viewer), `PATCH` (admin): one rule; turning an SNMP rule ON
  runs its first sync at once.
- `POST /api/discovery-rules/{id}/preview` (admin, SNMP rules): what a sync would do now.
- `POST /api/discovery-rules/{id}/run` (admin): sync now.
- `GET  /api/discovery-rules/{id}/objects` (viewer): the objects the rule found.
- `POST /api/discovery-rules/{id}/objects/{object_id}/monitor` (admin).
- `GET  /api/settings/discovery-rules` (admin): the one settings group.

Every write of an `snmp_table` rule goes through the 1.10 keep-in-sync service (which writes the
rule and the 1.10 row together), every write of an `instance_set` rule through the 1.10 set and
instance endpoints (migration 0052 copies them into the rule), so the 1.10 endpoints and these
always agree. Instance-set rules follow the area toggles exactly as the 1.10 set routes (hidden
while OFF; `409 feature_disabled`). No response carries a credential or a secret."""

from __future__ import annotations

import base64
import json
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import and_, or_, select

from netmon.api.deps import DB, RT, Admin, Audit, Viewer
from netmon.api.errors import ApiError, not_found, validation_error
from netmon.links import device_links as dl
from netmon.links.discovery import interfaces, store
from netmon.links.discovery import settings as group_settings
from netmon.models import Device, Sensor
from netmon.models.links import DiscoveredObject, DiscoveryRule
from netmon.services import audit
from netmon.services.serialize import iso

router = APIRouter()

OBJECTS_LIMIT_MAX = 500
OBJECTS_LIMIT_DEFAULT = 100
RULE_NAMES = {
    store.KIND_TABLE: {"en": "Tables", "he": "טבלאות"},
    store.KIND_INTERFACES: {"en": "Interfaces", "he": "ממשקים"},
}
# the fields PATCH accepts, per kind
EDITABLE = {
    store.KIND_TABLE: ("auto_add", "keep_days"),
    store.KIND_INTERFACES: ("auto_add", "keep_days", "sync_interval_s"),
    store.KIND_SET: (
        "auto_add",
        "rules",
        "exclude",
        "max_objects",
        "missing_policy",
        "missing_days",
        "sync_interval_s",
        "keep_days",
    ),  # fmt: skip
}
MONITOR = {
    store.KIND_TABLE: ("auto", "ignored"),
    store.KIND_INTERFACES: ("auto", "ignored", "on"),
    store.KIND_SET: ("auto", "on", "off"),
}
# [1.11 D3/H3] `keep_days` out of range (0 = keep forever .. the setting `discovery_keep_days_max`)
KEEP_DAYS_L10N = {
    "en": "Days to keep a gone object: 0 (keep forever) to {max} (setting discovery_keep_days_max)",
    "he": "ימים לשמירת אובייקט שנעלם: 0 (לשמור לתמיד) עד {max} (ההגדרה discovery_keep_days_max)",
}


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RuleCreate(_In):
    link_id: int
    kind: Literal["snmp_table", "snmp_interfaces"]


class RulePatch(_In):
    auto_add: Literal["off", "rules"] | None = None
    rules: list[Any] | None = None
    exclude: list[Any] | None = None
    max_objects: int | None = Field(default=None, ge=1)
    missing_policy: Literal["alert", "warning", "pause_after_days"] | None = None
    missing_days: int | None = Field(default=None, ge=1, le=365)
    sync_interval_s: int | None = Field(default=None, ge=600, le=86_400)
    # [1.11 D3/H3] 0 .. discovery_keep_days_max (the bound is a setting: checked with it)
    keep_days: int | None = Field(default=None, strict=True)


class MonitorIn(_In):
    monitor: Literal["auto", "on", "off", "ignored"]


# ---------------------------------------------------------------- helpers
def _template(link: Any) -> dict[str, Any] | None:
    return dl._template(link)  # noqa: SLF001


def _template_name(link: Any) -> Any:
    return dl._name(_template(link), link)  # noqa: SLF001


def _set_name(link: Any, set_key: str) -> Any:
    spec = next(
        (s for s in (link.resolved or {}).get("instance_sets") or [] if s.get("id") == set_key),
        None,
    )
    name = (spec or {}).get("name")
    return name if name is not None else {"en": set_key, "he": set_key}


def _offers(template: dict[str, Any] | None) -> list[str]:
    kinds = []
    entries = (template or {}).get("entries") or []
    if any(e.get("kind") == "snmp_table" for e in entries):
        kinds.append(store.KIND_TABLE)
    if any(e.get("kind") == "snmp_interfaces" for e in entries):
        kinds.append(store.KIND_INTERFACES)
    return kinds


def rule_out(rule: DiscoveryRule, link: Any, counts: dict[str, int]) -> dict[str, Any]:
    kind = str(rule.kind)
    on = rule.auto_add == "rules" if kind in store.SNMP_KINDS else True
    return {
        "rule_id": int(rule.id),
        "link_id": int(rule.link_id),
        "schema": int(link.schema),
        "device_id": int(link.device_id),
        "template_id": str(link.template_id),
        "template_name": _template_name(link),
        "kind": kind,
        "item_key": str(rule.item_key),
        "name": RULE_NAMES.get(kind) or _set_name(link, str(rule.item_key)),
        "on": on,
        "auto_add": rule.auto_add,
        "rules": rule.rules,
        "exclude": rule.exclude,
        "max_objects": rule.max_objects,
        "keep_days": int(rule.keep_days),
        "missing_policy": rule.missing_policy,
        "missing_days": rule.missing_days,
        "sync_interval_s": rule.sync_interval_s,
        "last_sync_at": iso(rule.last_sync_at),
        "last_result": rule.last_result,
        "capped": bool(rule.capped),
        "legacy": rule.legacy_source,
        "set_id": rule.legacy_set_id,
        "editable": list(EDITABLE.get(kind, ())),
        "monitor_choices": list(MONITOR.get(kind, ())),
        "counts": counts,
        **_paused(link),
    }


def _paused(link: Any) -> dict[str, Any]:
    """[1.11 H7] A rule of a paused link never runs (the scheduler skips it, run and turning ON
    answer 409 `link_paused`): it says so, and why. Only present when the link is paused
    (`not_included`: its parent template no longer includes it; `paused`: paused by a user)."""
    if str(getattr(link, "state", "active")) != "paused":
        return {}
    reason = "not_included" if getattr(link, "parent_link_id", None) is not None else "paused"
    return {"link_paused": True, "paused_reason": reason}


def _refuse_paused(link: Any) -> None:
    if _paused(link):
        raise ApiError(
            409,
            "link_paused",
            "This template link is paused: its discovery rules do not run until it is active",
        )


async def _device(session: Any, device_id: int) -> Device:
    d = await session.get(Device, device_id)
    if d is None:
        raise not_found("Device")
    return d


async def _rule(
    session: Any, rt: Any, rule_id: int, *, lock: bool = False
) -> tuple[DiscoveryRule, Any]:
    """The rule and its link; a rule of a schema-2 link whose area is OFF: 409 (1.10 rule)."""
    from netmon.infra.bindings import service as svc

    rule = await session.get(DiscoveryRule, rule_id, with_for_update=lock, populate_existing=True)
    if rule is None:
        raise not_found("Discovery rule")
    link = await dl.get_link(session, int(rule.link_id))
    if link is None:
        raise not_found("Discovery rule")
    if not dl.visible(rt, link):
        svc.require_feature(rt, dl.feature_of(link))
    return rule, link


async def _view(session: Any, rt: Any, rule_id: int) -> dict[str, Any]:
    session.expire_all()
    rule, link = await _rule(session, rt, rule_id)
    return rule_out(rule, link, (await store.counts(session, [rule.id]))[rule.id])


def _cursor(label: str, oid: int) -> str:
    return base64.urlsafe_b64encode(json.dumps([label, oid]).encode()).decode()


def _uncursor(cursor: str | None) -> tuple[str, int] | None:
    if not cursor:
        return None
    try:
        label, oid = json.loads(base64.urlsafe_b64decode(cursor.encode()))
        return str(label), int(oid)
    except (ValueError, TypeError):
        raise validation_error(["query", "cursor"], "invalid cursor") from None


def _like(q: str) -> str:
    return "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


async def _keep_days(session: Any, value: int | None) -> None:
    """[1.11 D3/H3] 0 (keep forever, the default) or 1 .. `discovery_keep_days_max`."""
    from netmon.links.discovery import retention
    from netmon.services import settings as settings_svc

    if value is None:
        return
    hi = int(await settings_svc.get(session, retention.SETTING))
    if isinstance(value, bool) or not 0 <= int(value) <= hi:
        l10n = {k: v.format(max=hi) for k, v in KEEP_DAYS_L10N.items()}
        raise ApiError(
            422,
            "validation_error",
            l10n["en"],
            [{"loc": ["body", "keep_days"], "msg": l10n["en"], "message_l10n": l10n,
              "min": 0, "max": hi, "setting": retention.SETTING}],
        )  # fmt: skip


async def _set_keep_days(
    rt: Any, rule_id: int, value: int, name: str, device_id: int, ctx: Any
) -> None:
    """Store a rule's `keep_days` (a 1.11 field of the rule only: no 1.10 row has it); audited
    `discovery_rule.update`. Nothing is removed now: the rule's next sync applies it."""
    async with rt.sessionmaker() as s2:
        rule = await s2.get(DiscoveryRule, rule_id, with_for_update=True)
        if rule is None:
            raise not_found("Discovery rule")
        before = int(rule.keep_days)
        if before == value:
            return
        rule.keep_days = value
        await audit.record(
            s2, ctx, "discovery_rule.update",
            audit.entity("discovery_rule", rule_id, name, device_id=device_id),
            {"keep_days": [before, value]},
        )  # fmt: skip
        await s2.commit()


# ---------------------------------------------------------------- device
@router.get("/api/devices/{device_id}/discovery-rules")
async def device_rules(device_id: int, _: Viewer, rt: RT, session: DB) -> dict[str, Any]:
    d = await _device(session, device_id)
    links = await dl.links_of(session, d.id)
    shown = {int(b.id): b for b in links if dl.visible(rt, b)}
    rules = list(
        (
            await session.execute(
                select(DiscoveryRule)
                .where(DiscoveryRule.link_id.in_([int(b.id) for b in links] or [0]))
                .order_by(DiscoveryRule.link_id, DiscoveryRule.id)
            )
        ).scalars()
    )
    visible = [r for r in rules if int(r.link_id) in shown]
    counts = await store.counts(session, [int(r.id) for r in visible])
    have = {(int(r.link_id), str(r.kind)) for r in rules}
    available = []
    for b in links:
        if int(b.schema) != 1:
            continue
        for kind in _offers(_template(b)):
            if (int(b.id), kind) not in have:
                available.append({"link_id": int(b.id), "template_id": str(b.template_id),
                                  "template_name": _template_name(b), "kind": kind,
                                  "name": RULE_NAMES[kind]})  # fmt: skip
    return {
        "device_id": d.id,
        "rules": [rule_out(r, shown[int(r.link_id)], counts[int(r.id)]) for r in visible],
        "hidden_rules": len(rules) - len(visible),
        "available": available,
    }


@router.post("/api/devices/{device_id}/discovery-rules", status_code=201)
async def create_rule(
    device_id: int, body: RuleCreate, _: Admin, rt: RT, session: DB, ctx: Audit
) -> dict[str, Any]:
    from netmon.services import template_sync as ts

    d = await _device(session, device_id)
    link = await dl.get_link(session, body.link_id)
    if link is None or int(link.device_id) != d.id:
        raise not_found("Template link")
    if int(link.schema) != 1:
        raise validation_error(
            ["body", "link_id"], "a service template's discovery comes from its instance sets"
        )
    if body.kind not in _offers(_template(link)):
        raise ApiError(
            422,
            "nothing_to_discover",
            "This template has nothing of this kind to discover",
            [{"loc": ["body", "kind"], "msg": f"no {body.kind} entry in the template"}],
        )
    if await store.rule_of_link(session, int(link.id), body.kind) is not None:
        raise ApiError(409, "rule_exists", "This link already has a rule of this kind")
    tid, dev_name = str(link.template_id), d.name
    if body.kind == store.KIND_TABLE:
        # the 1.10 keep-in-sync turned OFF: its row and the rule, together
        await session.rollback()
        await ts.set_enabled(rt, device_id, tid, False, None)
        async with rt.sessionmaker() as s2:
            rule = await store.sync_rule(s2, device_id, tid)
            if rule is None:
                raise ApiError(409, "conflict", "The template link changed; try again")
            rule_id = int(rule.id)
    else:
        rule = DiscoveryRule(link_id=int(link.id), item_key=store.ITEM_KEY[body.kind],
                             kind=body.kind, auto_add="off", keep_days=0,
                             missing_policy="pause")  # fmt: skip
        session.add(rule)
        await session.flush()
        rule_id = int(rule.id)
        await session.commit()
    async with rt.sessionmaker() as s2:
        await audit.record(
            s2,
            ctx,
            "discovery_rule.create",
            audit.entity(
                "discovery_rule", rule_id, f"{tid} {body.kind} on {dev_name}", device_id=device_id
            ),  # fmt: skip
            {"kind": [None, body.kind], "link_id": [None, body.link_id], "auto_add": [None, "off"]},
        )
        await s2.commit()
    return await _view(session, rt, rule_id)


# ---------------------------------------------------------------- one rule
@router.get("/api/discovery-rules/{rule_id}")
async def get_rule(rule_id: int, _: Viewer, rt: RT, session: DB) -> dict[str, Any]:
    return await _view(session, rt, rule_id)


@router.patch("/api/discovery-rules/{rule_id}")
async def patch_rule(
    rule_id: int, body: RulePatch, user: Admin, rt: RT, session: DB, ctx: Audit
) -> dict[str, Any]:
    from netmon.services import template_sync as ts

    rule, link = await _rule(session, rt, rule_id)
    kind = str(rule.kind)
    given = body.model_fields_set
    extra = sorted(given - set(EDITABLE[kind]))
    if extra:
        raise validation_error(["body", extra[0]], f"not a setting of a {kind} rule")
    for key in given - {"rules", "exclude"}:
        if getattr(body, key) is None:
            raise validation_error(["body", key], "must not be null")
    await _keep_days(session, body.keep_days)
    result = None
    keep_name = f"{link.template_id} {kind} on {link.device_id}"
    if "keep_days" in given:
        device = await session.get(Device, int(link.device_id))
        keep_name = f"{link.template_id} {kind} on {device.name if device else link.device_id}"
    if kind == store.KIND_SET:
        from netmon.api import infra_sets

        fields = {k: getattr(body, k) for k in given if k != "keep_days"}
        if "max_objects" in fields:
            fields["max_instances"] = fields.pop("max_objects")
        set_id = rule.legacy_set_id
        if fields and set_id is not None:  # the 1.10 PATCH first: its 422 leaves keep_days as is
            await infra_sets.patch_set(
                int(set_id), infra_sets.SetPatch(**fields), user, rt, session, ctx
            )
        if "keep_days" in given:
            await _set_keep_days(rt, rule_id, int(body.keep_days or 0), keep_name,
                                 int(link.device_id), ctx)  # fmt: skip
        return {"rule": await _view(session, rt, rule_id), "result": None}
    if "keep_days" in given:  # before the sync this PATCH may run (which then applies it)
        await _set_keep_days(rt, rule_id, int(body.keep_days or 0), keep_name,
                             int(link.device_id), ctx)  # fmt: skip
        rule, link = await _rule(session, rt, rule_id)
    if "auto_add" not in given and "sync_interval_s" not in given:
        return {"rule": await _view(session, rt, rule_id), "result": None}
    was_on = rule.auto_add == "rules"
    want_on = body.auto_add == "rules" if "auto_add" in given else was_on
    if want_on and not was_on:
        _refuse_paused(link)  # [1.11 H7] turning ON runs a first sync: never for a paused link
    tid, device_id = str(link.template_id), int(link.device_id)
    device = await session.get(Device, device_id)
    name = f"{tid} {kind} on {device.name if device else device_id}"
    changes: dict[str, Any] = {}
    if want_on != was_on:
        changes["auto_add"] = [rule.auto_add, "rules" if want_on else "off"]
    if kind == store.KIND_TABLE:
        await session.rollback()
        if changes:
            await ts.set_enabled(rt, device_id, tid, want_on, None)
            if want_on:
                result = await ts.run(rt, device_id, tid, first=True)
    else:
        if "sync_interval_s" in given and body.sync_interval_s != rule.sync_interval_s:
            changes["sync_interval_s"] = [rule.sync_interval_s, body.sync_interval_s]
            rule.sync_interval_s = body.sync_interval_s
        rule.auto_add = "rules" if want_on else "off"
        await session.commit()
        if want_on and not was_on:
            result = await interfaces.run(rt, rule_id, first=True)
    if changes:
        async with rt.sessionmaker() as s2:
            await audit.record(
                s2, ctx, "discovery_rule.update",
                audit.entity("discovery_rule", rule_id, name, device_id=device_id), changes,
            )  # fmt: skip
            await s2.commit()
    return {"rule": await _view(session, rt, rule_id), "result": result}


@router.post("/api/discovery-rules/{rule_id}/preview")
async def preview_rule(rule_id: int, _: Admin, rt: RT, session: DB) -> dict[str, Any]:
    from netmon.services import template_sync as ts

    rule, link = await _rule(session, rt, rule_id)
    kind = str(rule.kind)
    tid, device_id = str(link.template_id), int(link.device_id)
    await session.rollback()
    if kind == store.KIND_TABLE:
        return {"rule_id": rule_id, "kind": kind,
                **await ts.preview(rt, device_id, tid, removal=True)}  # fmt: skip
    if kind == store.KIND_INTERFACES:
        return {"kind": kind, **await interfaces.preview(rt, rule_id)}
    raise ApiError(
        422,
        "no_preview",
        "An instance set is synced by its collection; use run to sync it now",
    )


@router.post("/api/discovery-rules/{rule_id}/run", response_model=None)
async def run_rule(rule_id: int, user: Admin, rt: RT, session: DB) -> Any:
    from netmon.services import template_sync as ts

    rule, link = await _rule(session, rt, rule_id)
    kind = str(rule.kind)
    if kind == store.KIND_SET:
        from netmon.api import infra_sets

        await infra_sets.sync_now(int(link.id), user, rt, session)
        return JSONResponse(status_code=202, content={"rule_id": rule_id, "queued": True})
    if rule.auto_add != "rules":
        raise ApiError(409, "sync_off", "This discovery rule is off")
    _refuse_paused(link)  # [1.11 H7]
    tid, device_id = str(link.template_id), int(link.device_id)
    await session.rollback()
    if kind == store.KIND_TABLE:
        return {"rule_id": rule_id, "kind": kind, **await ts.run(rt, device_id, tid)}
    return {"kind": kind, **await interfaces.run(rt, rule_id)}


# ---------------------------------------------------------------- objects
def object_out(o: DiscoveredObject, sensor: Any) -> dict[str, Any]:
    attrs = {k: v for k, v in (o.attributes or {}).items() if k != "known"}
    return {
        "id": int(o.id),
        "key": o.key,
        "label": o.label,
        "attributes": attrs,
        "present": bool(o.present),
        "first_seen": iso(o.first_seen),
        "last_seen": iso(o.last_seen),
        "missing_since": iso(o.missing_since),
        "monitor": o.monitor,
        "sensor_id": o.sensor_id,
        "sensor_status": sensor.status if sensor is not None else None,
        "sensor_enabled": bool(sensor.enabled) if sensor is not None else None,
    }


@router.get("/api/discovery-rules/{rule_id}/objects")
async def list_objects(
    rule_id: int,
    _: Viewer,
    rt: RT,
    session: DB,
    state: Annotated[Literal["all", "present", "gone"], Query()] = "all",
    q: Annotated[str, Query(max_length=200)] = "",
    cursor: Annotated[str | None, Query(max_length=2048)] = None,
    limit: Annotated[int, Query(ge=1, le=OBJECTS_LIMIT_MAX)] = OBJECTS_LIMIT_DEFAULT,
) -> dict[str, Any]:
    rule, _link = await _rule(session, rt, rule_id)
    stmt = (
        select(DiscoveredObject, Sensor)
        .outerjoin(Sensor, Sensor.id == DiscoveredObject.sensor_id)
        .where(DiscoveredObject.rule_id == rule.id)
    )
    if state != "all":
        stmt = stmt.where(DiscoveredObject.present.is_(state == "present"))
    if q.strip():
        pat = _like(q.strip())
        stmt = stmt.where(
            or_(
                DiscoveredObject.label.ilike(pat, escape="\\"),
                DiscoveredObject.key.ilike(pat, escape="\\"),
            )
        )
    after = _uncursor(cursor)
    if after is not None:
        stmt = stmt.where(
            or_(
                DiscoveredObject.label > after[0],
                and_(DiscoveredObject.label == after[0], DiscoveredObject.id > after[1]),
            )
        )
    rows = (
        await session.execute(
            stmt.order_by(DiscoveredObject.label, DiscoveredObject.id).limit(limit + 1)
        )
    ).all()
    more = len(rows) > limit
    rows = rows[:limit]
    nxt = _cursor(rows[-1][0].label, int(rows[-1][0].id)) if more and rows else None
    return {"rule_id": rule_id, "items": [object_out(o, s) for o, s in rows], "next_cursor": nxt}


@router.post("/api/discovery-rules/{rule_id}/objects/{object_id}/monitor")
async def monitor_object(
    rule_id: int, object_id: int, body: MonitorIn, user: Admin, rt: RT, session: DB, ctx: Audit
) -> dict[str, Any]:
    from netmon.services import template_sync as ts

    rule, link = await _rule(session, rt, rule_id)
    kind = str(rule.kind)
    o = await session.get(DiscoveredObject, object_id)
    if o is None or int(o.rule_id) != int(rule.id):
        raise not_found("Discovered object")
    if body.monitor not in MONITOR[kind]:
        raise validation_error(
            ["body", "monitor"], f"one of {', '.join(MONITOR[kind])} for a {kind} rule"
        )
    if kind == store.KIND_SET:
        from netmon.api import infra_sets

        if o.legacy_instance_id is None or rule.legacy_set_id is None:
            raise not_found("Discovered object")
        await infra_sets.set_monitor(
            int(rule.legacy_set_id), int(o.legacy_instance_id),
            infra_sets.MonitorBody(monitor=body.monitor), user, rt, session, ctx,
        )  # fmt: skip
        return await _object_view(session, object_id)
    tid, device_id = str(link.template_id), int(link.device_id)
    before, label = o.monitor, o.label
    if kind == store.KIND_TABLE:
        _known, ignored = await store.lists(session, int(rule.id))
        k = store.key_tuple(o.key)
        want = ignored | {k} if body.monitor == "ignored" else ignored - {k}
        enabled = rule.auto_add == "rules"
        await session.rollback()
        if want != ignored:
            await ts.set_enabled(
                rt, device_id, tid, enabled, [list(x) for x in sorted(want, key=repr)]
            )
    elif body.monitor == "on":
        await _monitor_interface(rt, session, link, int(o.id), o.key)
    else:
        o.monitor = body.monitor
        await session.commit()
    if before != body.monitor:
        async with rt.sessionmaker() as s2:
            await audit.record(
                s2, ctx, "discovery_object.monitor",
                audit.entity("discovery_object", object_id, label, device_id=device_id),
                {"monitor": [before, body.monitor]},
            )  # fmt: skip
            await s2.commit()
    return await _object_view(session, object_id)


async def _object_view(session: Any, object_id: int) -> dict[str, Any]:
    session.expire_all()
    o = await session.get(DiscoveredObject, object_id)
    if o is None:
        raise not_found("Discovered object")
    sensor = await session.get(Sensor, o.sensor_id) if o.sensor_id else None
    return object_out(o, sensor)


async def _monitor_interface(rt: Any, session: Any, link: Any, object_id: int, key: str) -> None:
    """`monitor = on` of an interface: its sensor is created now, exactly as the template
    creates it (when the device has none for it); the object is then followed as any other."""
    from netmon.links.schema1 import attach
    from netmon.services.template_sync import _sensors, _setting
    from netmon.templates.apply import device_lock, identity

    template = _template(link)
    k = store.key_tuple(key)
    entry = next(iter(interfaces.entries(template)), None)
    if template is None or entry is None:
        raise ApiError(409, "conflict", "The template no longer has interface entries")
    device_id, template_id = int(link.device_id), str(link.template_id)
    created = None
    await session.rollback()
    async with device_lock(device_id), rt.sessionmaker() as s:
        device = await s.get(Device, device_id)
        obj = await s.get(DiscoveredObject, object_id, with_for_update=True)
        sensors = await _sensors(s, device_id)
        existing = next((x for x in sensors if identity(x.type, x.config or {}) == k), None)
        if existing is None and device is not None:
            item = {
                "if_index": int(k[1]),
                "name": obj.label,
                "descr": (obj.attributes or {}).get("descr"),
            }
            sort = max((x.sort_order for x in sensors), default=-1) + 1
            interval = await _setting(s, "default_interval_s")
            created = interfaces._new_sensor(device, {"item": item, "entry": entry},  # noqa: SLF001
                                             template_id, sort, interval)  # fmt: skip
            s.add(created)
            await s.flush()
            await attach(s, device_id, template, [created])
            obj.sensor_id = created.id
        elif existing is not None:
            obj.sensor_id = existing.id
        obj.monitor = "on"
        await s.commit()
    if created is not None:
        if rt.scheduler:
            await rt.scheduler.upsert(created.id)
        rt.config_changed("device", device_id, "updated")


# ---------------------------------------------------------------- settings group
@router.get("/api/settings/discovery-rules")
async def settings_group(_: Admin, session: DB) -> dict[str, Any]:
    return {"items": await group_settings.group(session)}
