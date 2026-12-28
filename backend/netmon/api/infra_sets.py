"""[infra-F0] F0-05 instance sets and instances (api.md § [infra-F0] Endpoints: `GET
/api/bindings/{id}/sets`, `POST /api/bindings/{id}/sync`, `PATCH /api/infra/sets/{id}`, `GET
/api/infra/sets/{id}/instances`, `POST /api/infra/sets/{id}/instances/{iid}/monitor`).

Own router, so F0-07a's `api/bindings.py` is not shared. "infra ON" (at least one area toggle)
and the binding's template feature, else `409 feature_disabled`. A sync is never run inside the
request: "sync now" marks the binding's sets due and asks the collector for an immediate
collection; the sync itself runs in the collector's batch writer like every other sync."""

from __future__ import annotations

import base64
import json
from datetime import datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import and_, func, or_, select, update

from netmon.api import infra_views
from netmon.api.deps import DB, RT, Admin, Audit, Viewer
from netmon.api.errors import ApiError, validation_error
from netmon.infra.bindings import service as svc
from netmon.infra.sets import executor as sets_exec
from netmon.models import Device, Sensor
from netmon.models.infra import InfraInstance, InfraInstanceSet, TemplateBinding
from netmon.services import audit
from netmon.services.sensors import set_sensor_status
from netmon.services.serialize import iso
from netmon.templates import schema2
from netmon.templates.library import TemplateError

router = APIRouter()
# [infra-F0] F0-06: the view endpoints ride on this router (registered in app.py), so app.py,
# shared with the other infra tasks, is not touched
router.include_router(infra_views.router)

MONITOR_OFF_FLAG = "infra_monitor_off"  # sensor.state: paused by "never add"
INSTANCES_LIMIT_MAX = 500  # api.md: `limit` (≤ 500)
INSTANCES_LIMIT_DEFAULT = 100


class SetPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    auto_add: Literal["off", "rules"] | None = None
    rules: list[Any] | None = None  # rule lists (OR of ANDs); null = the template's
    exclude: list[Any] | None = None  # null = the template's
    max_instances: int | None = Field(default=None, ge=1)
    missing_policy: Literal["alert", "warning", "pause_after_days"] | None = None
    missing_days: int | None = Field(default=None, ge=1, le=365)
    sync_interval_s: int | None = Field(default=None, ge=600, le=86_400)


class MonitorBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    monitor: Literal["on", "off", "auto"]


# ---------------------------------------------------------------- helpers
def _not_found(what: str = "Instance set") -> ApiError:
    return ApiError(404, "not_found", f"{what} not found")


async def _binding(session: Any, rt: Any, binding_id: int) -> TemplateBinding:
    svc.require_infra(rt)
    b = await session.get(TemplateBinding, binding_id)
    if b is None:
        raise svc.not_found()
    svc.require_feature(rt, svc.feature_of(b.resolved))
    return b


async def _set(session: Any, rt: Any, set_id: int) -> tuple[InfraInstanceSet, TemplateBinding]:
    svc.require_infra(rt)
    sr = await session.get(InfraInstanceSet, set_id)
    if sr is None:
        raise _not_found()
    b = await session.get(TemplateBinding, sr.binding_id)
    if b is None:
        raise _not_found()
    svc.require_feature(rt, svc.feature_of(b.resolved))
    return sr, b


def _spec(b: TemplateBinding, set_key: str) -> dict[str, Any]:
    return next(
        (s for s in b.resolved.get("instance_sets") or [] if s["id"] == set_key),
        {"id": set_key, "name": {"en": set_key, "he": set_key}},
    )


async def _counts(session: Any, set_ids: list[int]) -> dict[int, dict[str, int]]:
    out = {i: {"present": 0, "missing": 0, "monitored": 0, "ignored": 0, "new": 0} for i in set_ids}
    if not set_ids:
        return out
    rows = await session.execute(
        select(
            InfraInstance.set_id,
            func.count().filter(InfraInstance.present),
            func.count().filter(~InfraInstance.present),
            func.count().filter(and_(InfraInstance.sensor_id.isnot(None), Sensor.enabled)),
            func.count().filter(InfraInstance.monitor == "off"),
            func.count().filter(_is_new()),
        )
        .join(InfraInstanceSet, InfraInstanceSet.id == InfraInstance.set_id)
        .outerjoin(Sensor, Sensor.id == InfraInstance.sensor_id)
        .where(InfraInstance.set_id.in_(set_ids))
        .group_by(InfraInstance.set_id)
    )
    for sid, present, missing, monitored, ignored, new in rows:
        out[sid] = {
            "present": int(present),
            "missing": int(missing),
            "monitored": int(monitored),
            "ignored": int(ignored),
            "new": int(new),
        }
    return out


def _is_new() -> Any:
    """[ש5] "new": present and first seen by the set's latest sync (no stored mark: the next sync
    that adds nothing clears it). Needs `InfraInstanceSet` joined."""
    return and_(
        InfraInstance.present,
        InfraInstanceSet.last_sync_at.isnot(None),
        InfraInstance.first_seen >= InfraInstanceSet.last_sync_at,
    )


def next_sync_at(sr: InfraInstanceSet) -> str | None:
    """[ש5] The earliest time of the set's next sync (it runs at the first collection from then
    on); None = at the next collection (never synced, or "sync now")."""
    if sr.last_sync_at is None:
        return None
    return iso(sr.last_sync_at + timedelta(seconds=int(sr.sync_interval_s)))


def set_out(sr: InfraInstanceSet, b: TemplateBinding, counts: dict[str, int]) -> dict[str, Any]:
    spec = _spec(b, sr.set_key)
    return {
        "id": sr.id,
        "binding_id": sr.binding_id,
        "set_key": sr.set_key,
        "name": spec.get("name"),
        "auto_add": sr.auto_add,
        "rules": sr.rules,
        "exclude": sr.exclude,
        "template_rules": spec.get("auto_add"),
        "template_exclude": spec.get("exclude"),
        "max_instances": sr.max_instances,
        "missing_policy": sr.missing_policy,
        "missing_days": sr.missing_days,
        "sync_interval_s": sr.sync_interval_s,
        "last_sync_at": iso(sr.last_sync_at),
        "last_sync_result": sr.last_sync_result,
        "next_sync_at": next_sync_at(sr),
        "capped": sr.capped,
        "counts": counts,
    }


def instance_out(
    i: InfraInstance, status: str | None, last_sync_at: datetime | None = None
) -> dict[str, Any]:
    return {
        "id": i.id,
        "key": i.key,
        "label": i.label,
        "attributes": i.attributes or {},
        "present": i.present,
        "first_seen": iso(i.first_seen),
        "last_seen": iso(i.last_seen),
        "missing_since": iso(i.missing_since),
        "new": bool(i.present and last_sync_at is not None and i.first_seen >= last_sync_at),
        "monitor": i.monitor,
        "sensor_id": i.sensor_id,
        "status": status,
    }


def _rules_or_422(value: Any, field: str, lists: bool) -> Any:
    """The user's rules, validated with the template grammar (data-model § `instance_sets[]`:
    `{field, op, value}`, ≤ 20 rules per list, ≤ 10 lists; no `{param: …}` references)."""
    if value is None:
        return None
    try:
        if not lists:
            return schema2._rules(value, field, None, {}, True)  # noqa: SLF001
        if not isinstance(value, list):
            raise TemplateError(field, "invalid value: must be a list of rule lists")
        if len(value) > schema2.MAX_RULE_LISTS:
            raise TemplateError(
                field, f"invalid value: at most {schema2.MAX_RULE_LISTS} rule lists"
            )
        return [
            schema2._rules(lst, f"{field}[{j}]", None, {}, True)  # noqa: SLF001
            for j, lst in enumerate(value)
        ]
    except TemplateError as exc:
        raise validation_error(["body", field], f"{exc.path}: {exc.message}") from None


def _cursor(label: str, iid: int) -> str:
    return base64.urlsafe_b64encode(json.dumps([label, iid]).encode()).decode()


def _uncursor(cursor: str | None) -> tuple[str, int] | None:
    if not cursor:
        return None
    try:
        label, iid = json.loads(base64.urlsafe_b64decode(cursor.encode()))
        return str(label), int(iid)
    except (ValueError, TypeError):
        raise validation_error(["query", "cursor"], "invalid cursor") from None


def _like(q: str) -> str:
    return "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


# ---------------------------------------------------------------- sets
@router.get("/api/bindings/{binding_id}/sets")
async def list_sets(binding_id: int, _: Viewer, rt: RT, session: DB) -> dict[str, Any]:
    b = await _binding(session, rt, binding_id)
    rows = list(
        (
            await session.execute(
                select(InfraInstanceSet)
                .where(InfraInstanceSet.binding_id == b.id)
                .order_by(InfraInstanceSet.id)
            )
        ).scalars()
    )
    counts = await _counts(session, [r.id for r in rows])
    return {"items": [set_out(r, b, counts[r.id]) for r in rows]}


@router.post("/api/bindings/{binding_id}/sync", status_code=202)
async def sync_now(binding_id: int, _: Admin, rt: RT, session: DB) -> Response:
    from datetime import UTC, datetime

    from netmon.infra.sets import executor as sets_exec

    b = await _binding(session, rt, binding_id)
    # QA D5: only a collection that starts after this request may satisfy the forced sync (a
    # job in flight now may hold rows from before it, e.g. before an instance vanished)
    sets_exec.force_sync(rt, b.id, datetime.now(UTC), b.created_at)
    await session.execute(
        update(InfraInstanceSet)
        .where(InfraInstanceSet.binding_id == b.id)
        .values(last_sync_at=None)
    )
    await session.commit()
    # QA D3: "sync now" collects fresh — the collector's cached results of this binding
    # (kept up to interval / 2) must not feed the forced sync
    coll = getattr(rt, "infra_collector", None)
    if coll is not None:
        coll.cache.drop_binding(b.id)
    svc.run_soon(rt, b.id, first=False)  # IT-X27: an explicit action, never spread
    return Response(status_code=202)


def _refuse_max_from(sr: Any, b: Any) -> None:
    """[infra-S5] A set whose `max` follows a setting (`max_from`, owner item 20) reads it at
    each sync: a PATCH of its max would be overwritten silently, so it is refused (422
    `set_max_follows_setting` naming the setting; nothing changed)."""
    from netmon.api.errors import ApiError
    from netmon.infra.collector import bounds

    spec = next(
        (s for s in (b.resolved or {}).get("instance_sets") or [] if s.get("id") == sr.set_key),
        {},
    )
    key = bounds.max_setting(spec)
    if key is None:
        return
    l10n = {
        "en": f"This set's maximum follows the setting {key}: change it in Settings › Limits",
        "he": f"המקסימום של קבוצה זו נקבע לפי ההגדרה {key}: יש לשנות אותה בהגדרות › מגבלות",
    }
    raise ApiError(
        422,
        "set_max_follows_setting",
        l10n["en"],
        [{"loc": ["body", "max_instances"], "msg": l10n["en"], "message_l10n": l10n,
          "setting": key}],
    )  # fmt: skip


@router.patch("/api/infra/sets/{set_id}")
async def patch_set(
    set_id: int, body: SetPatch, _: Admin, rt: RT, session: DB, actx: Audit
) -> dict[str, Any]:
    sr, b = await _set(session, rt, set_id)
    given = body.model_fields_set
    before = {
        "auto_add": sr.auto_add,
        "rules": sr.rules,
        "exclude": sr.exclude,
        "max_instances": sr.max_instances,
        "missing_policy": sr.missing_policy,
        "missing_days": sr.missing_days,
        "sync_interval_s": sr.sync_interval_s,
    }
    for key in ("auto_add", "missing_policy", "missing_days", "sync_interval_s"):
        if key in given and getattr(body, key) is None:
            raise validation_error(["body", key], "must not be null")
    if "max_instances" in given:
        if body.max_instances is None:
            raise validation_error(["body", "max_instances"], "must not be null")
        _refuse_max_from(sr, b)  # [infra-S5] a max that follows a setting: change the setting
        cap = await sets_exec.setting(session, "infra_set_max_instances")
        if body.max_instances > cap:
            raise validation_error(
                ["body", "max_instances"],
                f"must be 1-{cap} (setting infra_set_max_instances)",
            )
        sr.max_instances = body.max_instances
    if "rules" in given:
        sr.rules = _rules_or_422(body.rules, "rules", lists=True)
    if "exclude" in given:
        sr.exclude = _rules_or_422(body.exclude, "exclude", lists=False)
    for key in ("auto_add", "missing_policy", "missing_days", "sync_interval_s"):
        if key in given:
            setattr(sr, key, getattr(body, key))
    after = {k: getattr(sr, k) for k in before}
    changes = {k: [before[k], after[k]] for k in before if before[k] != after[k]}
    if changes:
        device = await session.get(Device, b.device_id)
        name = f"{sr.set_key} on {device.name if device else b.device_id}"
        await audit.record(
            session,
            actx,
            "infra_set.update",
            audit.entity("infra_set", sr.id, name, device_id=b.device_id),
            changes,
        )
    await session.flush()
    out = set_out(sr, b, (await _counts(session, [sr.id]))[sr.id])
    await session.commit()
    if changes:
        rt.config_changed("infra_set", sr.id, "updated")
    return out


# ---------------------------------------------------------------- instances
@router.get("/api/infra/sets/{set_id}/instances")
async def list_instances(
    set_id: int,
    _: Viewer,
    rt: RT,
    session: DB,
    present: Annotated[Literal["true", "false", "all"], Query()] = "all",
    q: Annotated[str, Query(max_length=200)] = "",
    cursor: Annotated[str | None, Query(max_length=2048)] = None,
    limit: Annotated[int, Query(ge=1, le=INSTANCES_LIMIT_MAX)] = INSTANCES_LIMIT_DEFAULT,
) -> dict[str, Any]:
    sr, _b = await _set(session, rt, set_id)
    stmt = (
        select(InfraInstance, Sensor.status)
        .outerjoin(Sensor, Sensor.id == InfraInstance.sensor_id)
        .where(InfraInstance.set_id == sr.id)
    )
    if present != "all":
        stmt = stmt.where(InfraInstance.present.is_(present == "true"))
    if q.strip():
        pat = _like(q.strip())
        stmt = stmt.where(
            or_(
                InfraInstance.label.ilike(pat, escape="\\"),
                InfraInstance.key.ilike(pat, escape="\\"),
            )
        )
    after = _uncursor(cursor)
    if after is not None:
        stmt = stmt.where(
            or_(
                InfraInstance.label > after[0],
                and_(InfraInstance.label == after[0], InfraInstance.id > after[1]),
            )
        )
    rows = (
        await session.execute(stmt.order_by(InfraInstance.label, InfraInstance.id).limit(limit + 1))
    ).all()
    more = len(rows) > limit
    rows = rows[:limit]
    items = [instance_out(i, st, sr.last_sync_at) for i, st in rows]
    nxt = _cursor(rows[-1][0].label, rows[-1][0].id) if more and rows else None
    return {"items": items, "next_cursor": nxt}


@router.post("/api/infra/sets/{set_id}/instances/{instance_id}/monitor")
async def set_monitor(
    set_id: int, instance_id: int, body: MonitorBody, user: Admin, rt: RT, session: DB, actx: Audit
) -> dict[str, Any]:
    sr, b = await _set(session, rt, set_id)
    inst = await session.get(InfraInstance, instance_id)
    if inst is None or inst.set_id != sr.id:
        raise _not_found("Instance")
    device = await session.get(Device, b.device_id)
    if device is None:
        raise _not_found("Instance")
    spec = _spec(b, sr.set_key)
    before = inst.monitor
    sensor = await session.get(Sensor, inst.sensor_id) if inst.sensor_id else None
    events = []
    replan = False
    if body.monitor == "on" and sensor is None:
        if spec.get("sensor") is None:
            raise ApiError(
                409,
                "conflict",
                "This set has no per-instance sensor (attributes only)",
                [{"field": "monitor"}],
            )
        lang = user.language if user.language in ("en", "he") else "en"
        sensor = sets_exec.build_instance_sensor(
            b, b.resolved, spec, inst.key, inst.label, lang, device.enabled
        )
        session.add(sensor)
        await session.flush()
        inst.sensor_id = sensor.id
        replan = True
    elif body.monitor == "off" and sensor is not None and sensor.enabled:
        sensor.enabled = False
        sensor.state = {**(sensor.state or {}), MONITOR_OFF_FLAG: True}
        ev = await set_sensor_status(session, sensor, device, "paused", "Instance not monitored")
        events += [ev] if ev is not None else []
        replan = True
    elif (
        body.monitor in ("on", "auto")
        and sensor is not None
        and (sensor.state or {}).get(MONITOR_OFF_FLAG)
    ):
        state = dict(sensor.state or {})
        state.pop(MONITOR_OFF_FLAG, None)
        sensor.state = state
        sensor.enabled = True
        ev = await set_sensor_status(session, sensor, device, "unknown", "")
        events += [ev] if ev is not None else []
        replan = True
    inst.monitor = body.monitor
    if before != body.monitor or replan:
        await audit.record(
            session,
            actx,
            "infra_instance.monitor",
            audit.entity("infra_instance", inst.id, inst.label, device_id=b.device_id),
            {"monitor": [before, body.monitor], "sensor_id": [None, inst.sensor_id]},
        )
    await session.flush()
    out = instance_out(inst, sensor.status if sensor is not None else None, sr.last_sync_at)
    await session.commit()
    if events:
        from netmon.services import events as events_svc

        events_svc.published(rt, events)
    if replan:
        svc.collector_changed(rt, b.id)
    sets_exec.notifier_for(rt).add(b.id, sr.set_key, 0, 0, 1)
    return out
