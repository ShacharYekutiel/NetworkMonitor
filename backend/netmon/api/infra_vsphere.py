"""[infra-S1] `/api/infra/vsphere/...` (api.md § [infra-S1] Endpoints). Shared by route group:
privileges (B2, S1-09) here; hosts (B2, S1-10), conditions and the GET routes (B1, S1-11 /
S1-14) and promotion rules (B2, S1-13) append their own blocks. Every route answers
`409 feature_disabled` (`details: [{"feature": "infra_virtualization"}]`) while the feature is
OFF; a `{binding_id}` that is not a vCenter / standalone ESXi binding is `422
not_vsphere_binding`."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Literal

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text

from netmon.api.deps import DB, RT, Admin, Audit, Viewer
from netmon.api.errors import ApiError, validation_error
from netmon.infra.inventory import sources


async def vsphere_gate(_: Viewer, rt: RT) -> None:
    """The feature gate as a dependency: FastAPI resolves dependencies before it raises the
    body / path validation errors, so `409 feature_disabled` comes before any `422` (an
    authenticated caller first: `401` stays before `409`). On every route of this router and
    on every route of `/api/infra/objects`."""
    sources.require_vsphere(rt)


router = APIRouter(dependencies=[Depends(vsphere_gate)])


# ---------------------------------------------------------------- privileges (S1-09)
class AcceptIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    confirm: str


def _entity(b: Any, name: str) -> Any:
    from netmon.services import audit

    return audit.entity("device", b.device_id, name, device_id=b.device_id)


async def _device_name(session: Any, device_id: int) -> str:
    return str(
        (
            await session.execute(text("SELECT name FROM devices WHERE id = :d"), {"d": device_id})
        ).scalar_one_or_none()
        or ""
    )


def _collector(rt: Any) -> Any:
    return getattr(rt, "infra_collector", None)


@router.post("/api/infra/vsphere/{binding_id}/privileges/check")
async def privileges_check(binding_id: int, _: Admin, rt: RT, session: DB) -> dict[str, Any]:
    """A fresh check now (its own short session: login, check, logout); the acceptance is not
    changed; the result may block or unblock per the rules."""
    from netmon.infra import credentials as cr
    from netmon.infra.collector.interface import CollectFailure, DeviceRef
    from netmon.infra.vsphere import client, privileges
    from netmon.infra.vsphere.session import VsphereSession
    from netmon.models import Device
    from netmon.services import settings as settings_svc

    sources.require_vsphere(rt)
    b = await sources.vsphere_binding(session, binding_id)
    dev = await session.get(Device, b.device_id)
    if not client.installed():
        raise ApiError(502, "vsphere_error", "vSphere collector not installed")
    res = await cr.resolve_device(session, dev, cr.VSPHERE)
    secret = await cr.open_handle(session, res.handle) if res.handle is not None else None
    batch = int(await settings_svc.get(session, "infra_vsphere_privilege_batch"))
    ref = DeviceRef(dev.id, dev.name, dev.host, dev.infra_kind)
    who = SimpleNamespace(id=dev.id, name=dev.name)
    bid = b.id
    await session.rollback()  # no transaction open while the vCenter answers
    sess = VsphereSession()
    try:
        await sess.open(ref, secret)
        rep = await privileges.check(sess, batch)
    except CollectFailure as exc:
        raise ApiError(502, "vsphere_error", f"vSphere check failed at {exc.step}: {exc}") from None
    finally:
        await sess.close()
    out = await sources.apply_report(session, rt, bid, who, rep)
    await session.commit()
    b = await sources.vsphere_binding(session, bid)
    coll = _collector(rt)
    if coll is not None:
        coll.force_privilege_check(b.device_id)
    if out["warnings_changed"]:
        rt.config_changed("device", b.device_id, "updated")
    rt.hub.broadcast(
        "config.changed",
        {"entity": "infra_vsphere_source", "id": b.id, "action": "updated"},
        admin_only=True,
    )
    return await sources.vsphere_source_out(session, rt, b)


@router.post("/api/infra/vsphere/{binding_id}/privileges/accept")
async def privileges_accept(
    binding_id: int, body: AcceptIn, _: Admin, rt: RT, session: DB, ctx: Audit
) -> dict[str, Any]:
    from datetime import UTC, datetime

    from netmon.services import audit

    sources.require_vsphere(rt)
    if body.confirm != "accept_risk":
        raise validation_error(["body", "confirm"], 'must be "accept_risk"')
    b = await sources.vsphere_binding(session, binding_id)
    src = await sources.source_row(session, b.id)
    if src is None or src.privilege_state != "excess":
        raise ApiError(409, "conflict", "The account has no privileges beyond read to accept")
    if body.digest != src.privileges_digest:
        raise ApiError(
            409,
            "privileges_changed",
            "The privileges changed since they were shown: review them again",
            [{"digest": src.privileges_digest}],
        )
    await session.execute(
        text(
            "UPDATE infra_vsphere_sources SET risk_accepted_digest = :d, risk_accepted_at = :t, "
            "risk_accepted_by = :u WHERE binding_id = :b"
        ),
        {"d": body.digest, "t": datetime.now(UTC), "u": ctx.actor_user_id, "b": b.id},
    )
    ids = sorted(str(e.get("privilege")) for e in src.privileges_excess or [])
    await audit.record(
        session,
        ctx,
        "infra_vsphere.risk_accept",
        _entity(b, await _device_name(session, b.device_id)),
        {"privileges": [None, ids], "digest": [None, body.digest], "binding_id": [None, b.id]},
    )
    await session.commit()
    await _after_risk(rt, b)
    return await sources.vsphere_source_out(session, rt, b)


@router.delete("/api/infra/vsphere/{binding_id}/privileges/accept")
async def privileges_withdraw(
    binding_id: int, _: Admin, rt: RT, session: DB, ctx: Audit
) -> dict[str, Any]:
    from netmon.infra.vsphere import privileges
    from netmon.services import audit
    from netmon.services import settings as settings_svc

    sources.require_vsphere(rt)
    b = await sources.vsphere_binding(session, binding_id)
    # lock order as the writer's: the collection state, then the source row (no deadlock)
    from netmon.infra.privileges import store

    await store.lock_collection_state(session, b.device_id, "vsphere")
    src = await sources.source_row(session, b.id)
    if src is not None and src.risk_accepted_digest is not None:
        await session.execute(
            text(
                "UPDATE infra_vsphere_sources SET risk_accepted_digest = NULL, "
                "risk_accepted_at = NULL, risk_accepted_by = NULL WHERE binding_id = :b"
            ),
            {"b": b.id},
        )
        await audit.record(
            session,
            ctx,
            "infra_vsphere.risk_withdraw",
            _entity(b, await _device_name(session, b.device_id)),
            {"digest": [src.risk_accepted_digest, None], "binding_id": [b.id, b.id]},
        )
        protection = bool(await settings_svc.get(session, "infra_vsphere_block_excess_privileges"))
        rep = {"state": src.privilege_state, "digest": src.privileges_digest,
               "excess": src.privileges_excess or []}  # fmt: skip
        if privileges.blocking(rep, None, protection):  # blocked again at once
            await session.execute(
                text(
                    "UPDATE infra_collection_state SET state = 'blocked', error_step = "
                    "'privileges', error_class = 'excess_privileges', error = :e "
                    "WHERE device_id = :d AND source = 'vsphere'"
                ),
                {"e": privileges.blocked_message(rep)[:300], "d": b.device_id},
            )
        await session.commit()
        await _after_risk(rt, b, run=False)
    return await sources.vsphere_source_out(session, rt, b)


async def _after_risk(rt: Any, b: Any, run: bool = True) -> None:
    coll = _collector(rt)
    if run and coll is not None:
        coll.force_privilege_check(b.device_id)  # collection starts at once (run_soon)
    rt.config_changed("device", b.device_id, "updated")  # the warning mark changed
    rt.hub.broadcast(
        "config.changed",
        {"entity": "infra_vsphere_source", "id": b.id, "action": "updated"},
        admin_only=True,
    )


# ---------------------------------------------------------------- hosts (S1-10)
class HostsConfirmIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    group_id: int
    auto_add: bool = True
    overrides: dict[str, Literal["link", "create", "skip"]] | None = None


@router.get("/api/infra/vsphere/{binding_id}/hosts/preview")
async def hosts_preview(binding_id: int, _: Admin, rt: RT, session: DB) -> dict[str, Any]:
    from netmon.infra.inventory import hosts

    sources.require_vsphere(rt)
    b = await sources.vsphere_binding(session, binding_id)
    return (await hosts.preview(session, b.id)).out()


@router.post("/api/infra/vsphere/{binding_id}/hosts/confirm")
async def hosts_confirm(
    binding_id: int, body: HostsConfirmIn, _: Admin, rt: RT, session: DB, ctx: Audit
) -> dict[str, Any]:
    from netmon.infra.inventory import hosts
    from netmon.models import Group

    sources.require_vsphere(rt)
    b = await sources.vsphere_binding(session, binding_id)
    if await session.get(Group, body.group_id) is None:
        raise validation_error(["body", "group_id"], "group does not exist")
    plan = await hosts.preview(session, b.id)
    by_ref = {i.ref: i for i in plan.items}
    for ref, how in (body.overrides or {}).items():
        item = by_ref.get(ref)
        if item is None:
            raise validation_error(["body", "overrides", ref], "not a host of this vCenter")
        if how == "link" and (item.match is None or item.ambiguous):
            raise validation_error(["body", "overrides", ref], "no unique matching device to link")
    bid = b.id
    await session.rollback()
    res = await hosts.apply(
        rt.sessionmaker,
        rt,
        bid,
        group_id=body.group_id,
        overrides=body.overrides,
        ctx=ctx,
        auto_add=body.auto_add,
    )
    b = await sources.vsphere_binding(session, bid)
    return {
        "created": len(res.created),
        "linked": len(res.linked),
        "skipped": res.skipped,
        "over_cap": res.over_cap,
        "source": await sources.vsphere_source_out(session, rt, b),
    }


# ---------------------------------------------------------------- promotion rules (S1-13)
class RuleBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=128)
    match: dict[str, Any]
    group_id: int
    templates: list[str] = Field(default_factory=list, max_length=10)
    add_ping: bool = True
    sort_order: int = 0


class RulePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(default=None, min_length=1, max_length=128)
    match: dict[str, Any] | None = None
    group_id: int | None = None
    templates: list[str] | None = Field(default=None, max_length=10)
    add_ping: bool | None = None
    sort_order: int | None = None
    enabled: bool | None = None
    preview_digest: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


async def _rule_check(session: Any, body: Any) -> dict[str, Any]:
    """The checked definition of a rule body (422 per field)."""
    from netmon.infra.inventory import promote as pm
    from netmon.infra.inventory import rules
    from netmon.models import Group

    try:
        match = rules.check_match(body.match)
    except rules.RuleError as exc:
        raise validation_error(["body", *exc.loc], str(exc)) from None
    if await session.get(Group, body.group_id) is None:
        raise validation_error(["body", "group_id"], "group does not exist")
    if err := pm.check_templates(list(body.templates)):
        raise validation_error(["body", "templates"], err)
    return {
        "match": match,
        "group_id": body.group_id,
        "templates": list(body.templates),
        "add_ping": bool(body.add_ping),
    }


async def _rule(session: Any, bid: int, rule_id: int) -> Any:
    from netmon.api.errors import not_found

    r = (
        await session.execute(
            text("SELECT * FROM infra_promotion_rules WHERE id = :i AND binding_id = :b"),
            {"i": rule_id, "b": bid},
        )
    ).first()
    if r is None:
        raise not_found("Promotion rule")
    return r


async def _rule_out(session: Any, r: Any) -> dict[str, Any]:
    from netmon.infra.inventory import rules

    name = None
    if r.group_id is not None:
        name = (
            await session.execute(text("SELECT name FROM groups WHERE id = :g"), {"g": r.group_id})
        ).scalar_one_or_none()
    return rules.rule_out(r, name)


def _rule_entity(r: Any) -> Any:
    from netmon.services import audit

    return audit.entity("infra_promotion_rule", int(r.id), r.name)


def _rules_changed(rt: Any, rule_id: int, action: str) -> None:
    rt.hub.broadcast(
        "config.changed",
        {"entity": "infra_promotion_rule", "id": rule_id, "action": action},
        admin_only=True,
    )


@router.get("/api/infra/vsphere/{binding_id}/promotion-rules")
async def rules_list(binding_id: int, _: Viewer, rt: RT, session: DB) -> dict[str, Any]:
    from netmon.infra.inventory import rules
    from netmon.services import events as events_svc

    sources.require_vsphere(rt)
    b = await sources.vsphere_binding(session, binding_id)
    evs = await rules.disable_orphans(session, rt, b.id)  # a deleted group disables its rules
    if evs:
        await session.commit()
        events_svc.published(rt, evs)
    rows = await session.execute(
        text("SELECT * FROM infra_promotion_rules WHERE binding_id = :b ORDER BY sort_order, id"),
        {"b": b.id},
    )
    return {"items": [await _rule_out(session, r) for r in rows.all()]}


@router.post("/api/infra/vsphere/{binding_id}/promotion-rules", response_model=None)
async def rules_create(
    binding_id: int, body: RuleBody, user: Admin, rt: RT, session: DB, ctx: Audit
) -> Any:
    from fastapi.responses import JSONResponse

    from netmon.infra.inventory import rules
    from netmon.services import audit

    sources.require_vsphere(rt)
    b = await sources.vsphere_binding(session, binding_id)
    d = await _rule_check(session, body)
    dup = (
        await session.execute(
            text(
                "SELECT 1 FROM infra_promotion_rules WHERE binding_id = :b "
                "AND lower(name) = lower(:n)"
            ),
            {"b": b.id, "n": body.name.strip()},
        )
    ).first()
    if dup is not None:
        raise ApiError(
            409, "conflict", "A promotion rule with this name exists", [{"field": "name"}]
        )
    import json

    rid = (
        await session.execute(
            text(
                "INSERT INTO infra_promotion_rules (binding_id, name, enabled, match, group_id, "
                "templates, add_ping, sort_order, definition_digest, created_by) VALUES "
                "(:b, :n, false, CAST(:m AS jsonb), :g, CAST(:t AS jsonb), :p, :o, :dg, :u) "
                "RETURNING id"
            ),
            {
                "b": b.id,
                "n": body.name.strip(),
                "m": json.dumps(d["match"]),
                "g": d["group_id"],
                "t": json.dumps(d["templates"]),
                "p": d["add_ping"],
                "o": body.sort_order,
                "dg": rules.digest(**d),
                "u": user.id,
            },
        )
    ).scalar_one()
    r = await _rule(session, b.id, int(rid))
    await audit.record(
        session,
        ctx,
        "infra_promotion_rule.create",
        _rule_entity(r),
        audit.created({**d, "name": r.name, "sort_order": r.sort_order, "enabled": False}),
    )
    out = await _rule_out(session, r)
    await session.commit()
    _rules_changed(rt, int(rid), "created")
    return JSONResponse(out, status_code=201)


@router.post("/api/infra/vsphere/{binding_id}/promotion-rules/preview")
async def rules_preview_unsaved(
    binding_id: int, body: RuleBody, _: Admin, rt: RT, session: DB
) -> dict[str, Any]:
    from netmon.infra.inventory import rules

    sources.require_vsphere(rt)
    b = await sources.vsphere_binding(session, binding_id)
    d = await _rule_check(session, body)
    return await rules.preview(session, b.id, **d, sort_order=body.sort_order)


@router.post("/api/infra/vsphere/{binding_id}/promotion-rules/{rule_id}/preview")
async def rules_preview_stored(
    binding_id: int, rule_id: int, _: Admin, rt: RT, session: DB
) -> dict[str, Any]:
    from netmon.infra.inventory import rules

    sources.require_vsphere(rt)
    b = await sources.vsphere_binding(session, binding_id)
    r = await _rule(session, b.id, rule_id)
    out = await rules.preview(
        session,
        b.id,
        dict(r.match or {}),
        r.group_id,
        list(r.templates or []),
        bool(r.add_ping),
        sort_order=r.sort_order,
        rule_id=r.id,
    )
    await session.execute(
        text("UPDATE infra_promotion_rules SET previewed_digest = :d WHERE id = :i"),
        {"d": out["digest"], "i": r.id},
    )
    await session.commit()
    return out


@router.patch("/api/infra/vsphere/{binding_id}/promotion-rules/{rule_id}")
async def rules_patch(
    binding_id: int, rule_id: int, body: RulePatch, _: Admin, rt: RT, session: DB, ctx: Audit
) -> dict[str, Any]:
    import json

    from netmon.infra.inventory import rules
    from netmon.services import audit

    sources.require_vsphere(rt)
    b = await sources.vsphere_binding(session, binding_id)
    r = await _rule(session, b.id, rule_id)
    given = body.model_fields_set
    merged = RuleBody(
        name=body.name if body.name is not None else r.name,
        match=body.match if body.match is not None else dict(r.match or {}),
        group_id=body.group_id if body.group_id is not None else (r.group_id or 0),
        templates=body.templates if body.templates is not None else list(r.templates or []),
        add_ping=body.add_ping if body.add_ping is not None else bool(r.add_ping),
        sort_order=body.sort_order if body.sort_order is not None else int(r.sort_order),
    )
    d = await _rule_check(session, merged)
    new_digest = rules.digest(**d)
    enabled = bool(body.enabled) if "enabled" in given and body.enabled is not None else r.enabled
    definition_changed = new_digest != r.definition_digest
    turning_on = enabled and not r.enabled
    if (turning_on or (enabled and definition_changed)) and body.preview_digest != new_digest:
        raise ApiError(
            409,
            "preview_required",
            "Preview this rule's definition before enabling it",
            [{"digest": new_digest}],
        )
    if "name" in given and body.name is not None:
        dup = (
            await session.execute(
                text(
                    "SELECT 1 FROM infra_promotion_rules WHERE binding_id = :b "
                    "AND lower(name) = lower(:n) AND id <> :i"
                ),
                {"b": b.id, "n": body.name.strip(), "i": r.id},
            )
        ).first()
        if dup is not None:
            raise ApiError(409, "conflict", "A promotion rule with this name exists")
    before = await _rule_out(session, r)
    await session.execute(
        text(
            "UPDATE infra_promotion_rules SET name = :n, enabled = :e, match = CAST(:m AS jsonb), "
            "group_id = :g, templates = CAST(:t AS jsonb), add_ping = :p, sort_order = :o, "
            "definition_digest = :dg, previewed_digest = COALESCE(CAST(:pd AS text), "
            "previewed_digest), updated_at = now() WHERE id = :i"
        ),
        {
            "n": merged.name.strip(),
            "e": enabled,
            "m": json.dumps(d["match"]),
            "g": d["group_id"],
            "t": json.dumps(d["templates"]),
            "p": d["add_ping"],
            "o": merged.sort_order,
            "dg": new_digest,
            "pd": body.preview_digest,
            "i": r.id,
        },
    )
    r = await _rule(session, b.id, r.id)
    after = await _rule_out(session, r)
    keys = ("name", "enabled", "match", "group_id", "templates", "add_ping", "sort_order")
    changes = audit.diff({k: before[k] for k in keys}, {k: after[k] for k in keys})
    if changes:
        await audit.record(session, ctx, "infra_promotion_rule.update", _rule_entity(r), changes)
    await session.commit()
    _rules_changed(rt, int(r.id), "updated")
    if turning_on or (enabled and definition_changed):  # runs over all VMs, in the background
        rt.spawn(rules.evaluate(rt, b.id, None))
    return after


@router.delete("/api/infra/vsphere/{binding_id}/promotion-rules/{rule_id}", status_code=204)
async def rules_delete(
    binding_id: int, rule_id: int, _: Admin, rt: RT, session: DB, ctx: Audit
) -> Response:
    from netmon.services import audit

    sources.require_vsphere(rt)
    b = await sources.vsphere_binding(session, binding_id)
    r = await _rule(session, b.id, rule_id)
    out = await _rule_out(session, r)
    await session.execute(text("DELETE FROM infra_promotion_rules WHERE id = :i"), {"i": r.id})
    await audit.record(
        session, ctx, "infra_promotion_rule.delete", _rule_entity(r), audit.deleted(out)
    )
    await session.commit()
    _rules_changed(rt, int(r.id), "deleted")
    return Response(status_code=204)


# ---------------------------------------------------------------- inventory conditions (S1-11, B1)
class ConditionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool | None = None
    params: dict[str, Any] | None = None


async def _conditions(session: Any, b: Any) -> dict[str, Any]:
    """The binding's condition rows, created when missing (a binding made before S1-11)."""
    from netmon.infra.inventory import conditions as ic
    from netmon.models import Device
    from netmon.services import settings as settings_svc

    dev = await session.get(Device, b.device_id)
    lang = str(await settings_svc.get(session, "default_language") or "en")
    return await ic.ensure(session, b.id, dev, b.template_id, lang=lang)


@router.get("/api/infra/vsphere/{binding_id}/conditions")
async def conditions_list(binding_id: int, _: Viewer, rt: RT, session: DB) -> dict[str, Any]:
    from netmon.infra.inventory import conditions as ic
    from netmon.infra.vsphere import conditions as cd

    sources.require_vsphere(rt)
    b = await sources.vsphere_binding(session, binding_id)
    defs = await _conditions(session, b)
    await session.commit()
    counts = await ic.object_counts(session, b.id)
    return {"items": [ic.info_out(defs[c], counts[c]) for c in cd.CONDITIONS if c in defs]}


@router.put("/api/infra/vsphere/{binding_id}/conditions/{condition}")
async def conditions_update(
    binding_id: int, condition: str, body: ConditionIn, _: Admin, rt: RT, session: DB, ctx: Audit
) -> dict[str, Any]:
    import json

    from netmon.api.errors import not_found
    from netmon.infra.inventory import conditions as ic
    from netmon.infra.vsphere import conditions as cd
    from netmon.models import Device
    from netmon.services import audit
    from netmon.services import events as events_svc
    from netmon.services import settings as settings_svc

    sources.require_vsphere(rt)
    b = await sources.vsphere_binding(session, binding_id)
    if condition not in cd.CONDITIONS:
        raise not_found("Condition")
    defs = await _conditions(session, b)
    d = defs[condition]
    before = {"enabled": d.enabled, "params": {**cd.defaults(condition), **d.params}}
    params = before["params"]
    if body.params is not None:
        try:
            params = cd.validate_params(condition, body.params, d.params)
        except cd.ParamError as exc:
            raise validation_error(["body", "params", exc.key], exc.message) from None
    enabled = d.enabled if body.enabled is None else body.enabled
    evs: list[Any] = []
    sid = d.sensor_id
    if enabled and not d.enabled:
        if sid is None:  # deleted meanwhile (or never made): one sensor per enabled condition
            dev = await session.get(Device, b.device_id)
            lang = str(await settings_svc.get(session, "default_language") or "en")
            sid = await ic.create_sensor(session, b.id, dev, condition, b.template_id, lang)
        else:
            evs += await ic.switch_on(session, sid)
    elif d.enabled and not enabled:
        evs += await ic.switch_off(session, b.id, condition, sid)
    await session.execute(
        text(
            "UPDATE infra_inventory_conditions SET enabled = :e, params = CAST(:p AS jsonb), "
            "updated_at = now() WHERE binding_id = :b AND condition = :c"
        ),
        {"e": enabled, "p": json.dumps(params), "b": b.id, "c": condition},
    )
    after = {"enabled": enabled, "params": params}
    changes = audit.diff(before, after)
    if changes:
        changes["condition"] = [condition, condition]
        await audit.record(
            session,
            ctx,
            "infra_condition.update",
            _entity(b, await _device_name(session, b.device_id)),
            changes,
        )
    await session.commit()
    events_svc.published(rt, evs)
    if changes:
        ic.mark_dirty(rt, b.id)  # every object at the next update batch
        if sid is not None and enabled != d.enabled:
            rt.config_changed("sensor", sid, "updated")
    defs = await ic.load(session, b.id)
    counts = await ic.object_counts(session, b.id)
    return ic.info_out(defs[condition], counts[condition])


# ---------------------------------------------------------------- VsphereSource GET (S1-14, B1)
@router.get("/api/infra/vsphere")
async def sources_list(user: Viewer, rt: RT, session: DB) -> dict[str, Any]:
    """Every vCenter / standalone ESXi binding (every device is visible to every user today);
    `privileges.excess` only for admins."""
    from netmon.models.infra import TemplateBinding

    sources.require_vsphere(rt)
    ids = (
        await session.execute(
            text(
                "SELECT id FROM template_bindings WHERE template_id = ANY(:t) "
                "AND via_binding_id IS NULL ORDER BY id"
            ),
            {"t": list(sources.VSPHERE_TEMPLATES)},
        )
    ).scalars()
    admin = user.role == "admin"
    out = []
    for bid in list(ids):
        b = await session.get(TemplateBinding, bid)
        if b is not None:
            out.append(await sources.vsphere_source_out(session, rt, b, admin=admin))
    return {"items": out}


@router.get("/api/infra/vsphere/{binding_id}")
async def sources_get(binding_id: int, user: Viewer, rt: RT, session: DB) -> dict[str, Any]:
    """`404` also for a binding that is not a vCenter / standalone ESXi one (api.md)."""
    from netmon.api.errors import not_found

    sources.require_vsphere(rt)
    try:
        b = await sources.vsphere_binding(session, binding_id)
    except ApiError as exc:
        if exc.status == 422:
            raise not_found("Binding") from None
        raise
    return await sources.vsphere_source_out(session, rt, b, admin=user.role == "admin")
