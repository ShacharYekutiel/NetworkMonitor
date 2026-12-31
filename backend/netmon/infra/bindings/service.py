"""[infra-F0] Binding service (api.md § [infra-F0] Endpoints, bindings rows; data-model
§ `template_bindings`, § Collection status sensor, api.md "Unbind choices").

Database side of a binding: create (snapshot, sensors with their channel rows from the snapshot,
the collection-status sensor of a new (device, source), the instance-set rows), params / state
changes, unbind with the three choices, and the `Binding` object. Callers (the API) commit.

Binding sensors: one per template sensor and per rollup, of the binding-only type of their
source, `config = {binding_id, query, sensor | rollup, set, instance}`, `origin =
template:<id>`, channels = the snapshot's channels in template order (the primary first: keys,
units, thresholds), `interval_s` = the sensor's own or its query's interval. Instance sensors
are the set sync's (F0-05)."""

from __future__ import annotations

import copy
from collections.abc import Mapping
from typing import Any

from sqlalchemy import func, select

from netmon.api.errors import ApiError, validation_error
from netmon.infra import holds
from netmon.infra.bindings import resolve
from netmon.infra.collector.bounds import stored_bound  # [infra-S5]
from netmon.models import Device, Sensor, SensorChannel
from netmon.models.infra import InfraInstanceSet, TemplateBinding
from netmon.services import settings as settings_svc
from netmon.services.features import feature_error
from netmon.templates import registry, schema2
from netmon.templates.library import BOUNDS

STATUS_QUERY = "collector.status"
SOURCE_LABELS = {
    "http": "HTTP",
    "synthetic": "Synthetic",
    "winrm": "WinRM",
    "psrp": "PowerShell",
    "vsphere": "vSphere",
    "storage_api": "Storage API",
    "db": "Database",
    "ldap": "LDAP",
    "ssh": "SSH",
    "exporter": "Exporter",
    "redfish": "Redfish",
    "ipmi": "IPMI",
}
# [infra-F0] settings this module reads, with the contract's defaults (data-model § [infra-F0]
# Settings keys); used while a key is not registered in services/settings.py yet
SETTING_DEFAULTS: dict[str, int] = {
    "infra_binding_snapshot_max_bytes": 262_144,
    "infra_set_max_instances": 500,
    "infra_response_max_bytes": 4_194_304,
    "infra_query_max_rows": 5000,
}
UNBIND_CHOICES = ("keep", "pause", "delete")


# ------------------------------------------------------------------ feature / settings
def infra_on(rt: Any) -> bool:
    """[1.11 stage D] the area toggles are removed: infrastructure is always available."""
    return True


def infra_in_use(rt: Any) -> bool:
    """[1.11 stage D] infrastructure is in use: the collector's plan has a device (a schema-2
    link or a detached sensor). Where 1.10 asked "is an area ON" for something a network-only
    installation must not see (the Find object search, the load events), this is the question
    now: such an installation stays exactly as before."""
    c = getattr(rt, "infra_collector", None)
    plan = getattr(c, "plan", None)
    return bool(getattr(plan, "devices", None))


async def infra_used(rt: Any, session: Any) -> bool:
    """[1.11 stage D] `infra_in_use`, or a schema-2 link exists (read where a request has a
    session, so the answer does not wait for the collector's first plan)."""
    if infra_in_use(rt):
        return True
    from sqlalchemy import text

    q = "SELECT EXISTS (SELECT 1 FROM template_bindings WHERE schema = 2)"
    return bool((await session.execute(text(q))).scalar())


def require_infra(rt: Any) -> None:
    """[1.11 stage D] nothing to check (no area toggle any more)."""


def feature_of(snapshot_or_template: Mapping[str, Any]) -> str:
    meta = snapshot_or_template.get("template") or snapshot_or_template
    return str((meta.get("requires") or {}).get("feature") or "")


def require_feature(rt: Any, feature: str) -> None:
    if not rt.features.enabled(feature):
        raise feature_error(feature)


async def setting(session: Any, key: str) -> int:
    if key in settings_svc.DEFAULTS:
        return int(await settings_svc.get(session, key))
    return SETTING_DEFAULTS[key]


# ------------------------------------------------------------------ errors
def not_found() -> ApiError:
    return ApiError(404, "not_found", "Binding not found")


def binding_exists() -> ApiError:
    return ApiError(
        409,
        "binding_exists",
        "This template is already bound to the device with the same instance",
        [{"field": "template_id"}],
    )


def template_for_bind(template_id: str) -> dict[str, Any]:
    reg = registry.current()
    t = reg.service_by_id.get(template_id)
    if t is not None:
        return t
    if template_id in reg.by_id:
        raise ApiError(
            422,
            "template_not_bindable",
            "This is a device template: apply it with the template apply action",
            [{"loc": ["body", "template_id"], "msg": "schema-1 template", "type": "value_error"}],
        )
    raise validation_error(["body", "template_id"], f"unknown template: {template_id}")


def params_error(exc: resolve.ParamError, cap: int | None = None) -> ApiError:
    """[infra-S3] an object_list item at fault: `loc` down to `<index>, <field>`; too many items
    with the installation's cap: `details: [{loc, msg, cap, setting}]` (api.md IT.8.5a)."""
    loc: list[str | int] = ["body", "params"] + ([exc.key] if exc.key else [])
    item = getattr(exc, "item", None)
    if item is not None:
        loc += [item[0]] + ([item[1]] if item[1] else [])
    if cap is not None and "infra_param_list_max_items" in exc.message:
        return ApiError(
            422,
            "validation_error",
            "Request validation failed",
            [{"loc": loc, "msg": exc.message, "cap": cap, "setting": "infra_param_list_max_items"}],
        )
    return validation_error(loc, exc.message)


def snapshot_or_error(template: Mapping[str, Any], params: Mapping[str, Any], limit: int) -> dict:
    try:
        snap = resolve.resolve(template, params)
    except resolve.ParamError as exc:
        raise params_error(exc) from None
    try:
        resolve.check_size(snap, limit)
    except resolve.SnapshotTooLarge as exc:
        raise ApiError(
            422,
            "validation_error",
            f"The binding is too large ({exc.size} bytes; setting "
            f"infra_binding_snapshot_max_bytes = {exc.limit})",
            [{"loc": ["body", "template_id"], "msg": "snapshot too large", "type": "value_error"}],
        ) from None
    return snap


# ------------------------------------------------------------------ queries
def _binding_id_expr() -> Any:
    return Sensor.config["binding_id"].astext


async def binding_sensors(session: Any, binding_id: int) -> list[Sensor]:
    rows = await session.execute(
        select(Sensor).where(_binding_id_expr() == str(binding_id)).order_by(Sensor.id)
    )
    return list(rows.scalars().all())


PAUSED_MESSAGE = "Template binding paused"


async def mark_paused(session: Any, rt: Any, b: TemplateBinding) -> list[Any]:
    """IT-X8 (data-model § `template_bindings`, correction "state paused"): while a binding is
    paused its sensors read `unknown` "Template binding paused" (no stale values shown as
    current; `unknown` never alerts). Individually paused sensors are left as they are; the
    sensors are not paused, so resuming restores them with the next collection. Returns the
    events to publish."""
    from netmon.services.sensors import set_sensor_status

    device = await device_or_404(session, b.device_id)
    in_maint = rt.maintenance is not None and rt.maintenance.in_maintenance(device.id)
    events = []
    for s in await binding_sensors(session, b.id):
        if not s.enabled or s.status == "paused":
            continue
        if s.status == "unknown":
            s.status_message = PAUSED_MESSAGE
            continue
        ev = await set_sensor_status(
            session, s, device, "unknown", PAUSED_MESSAGE, in_maintenance=in_maint
        )
        if ev is not None:
            events.append(ev)
    return events


async def sensor_count(session: Any, binding_id: int) -> int:
    return int(
        await session.scalar(
            select(func.count()).select_from(Sensor).where(_binding_id_expr() == str(binding_id))
        )
        or 0
    )


async def status_sensor(session: Any, device_id: int, source: str) -> Sensor | None:
    return (
        await session.execute(
            select(Sensor).where(
                Sensor.device_id == device_id,
                Sensor.config["query"].astext == STATUS_QUERY,
                Sensor.config["source"].astext == source,
            )
        )
    ).scalar_one_or_none()


async def source_in_use(
    session: Any, device_id: int, source: str, *, except_binding: int | None = None
) -> bool:
    """Whether another binding of the device, or a detached sensor, still uses `source`."""
    rows = await session.execute(
        select(TemplateBinding.id, TemplateBinding.resolved).where(
            TemplateBinding.device_id == device_id
        )
    )
    for bid, snap in rows:
        if bid != except_binding and source in resolve.sources(snap):
            return True
    detached = await session.scalar(
        select(func.count())
        .select_from(Sensor)
        .where(
            Sensor.device_id == device_id,
            Sensor.config["detached_snapshot"]["source"].astext == source,
        )
    )
    return bool(detached)


async def find_binding(
    session: Any, device_id: int, template_id: str, instance_key: str
) -> TemplateBinding | None:
    return (
        await session.execute(
            select(TemplateBinding).where(
                TemplateBinding.device_id == device_id,
                TemplateBinding.template_id == template_id,
                TemplateBinding.instance_key == instance_key,
            )
        )
    ).scalar_one_or_none()


# ------------------------------------------------------------------ sensors
def _channels(defs: list[Mapping[str, Any]]) -> list[SensorChannel]:
    ordered = sorted(defs, key=lambda c: not c.get("primary"))  # primary first, else template order
    return [
        SensorChannel(
            key=c["key"],
            unit=str(c.get("unit") or "")[:16],
            status="unknown",
            last_value=None,
            **{b: stored_bound(c, b) for b in BOUNDS},  # [infra-S5] `bounds_from`: NULL
            follow=True,  # [1.11] the template's bounds (an edit makes it an override)
        )
        for c in ordered
    ]


def build_binding_sensors(
    binding: TemplateBinding, snapshot: Mapping[str, Any], lang: str, device_enabled: bool
) -> list[Sensor]:
    tid = snapshot["template"]["id"]
    out = []
    for item in resolve.scalar_sensors(snapshot, lang):
        q = resolve.query_of(snapshot, item["query"]) if item["query"] else None
        source = str(q["source"]) if q else str(snapshot["template"]["requires"]["source"])
        d = item["def"]
        interval = d.get("interval_s") or (q["interval_s"] if q else 300)
        cfg: dict[str, Any] = {
            "binding_id": binding.id,
            "query": item["query"],
            "sensor": item["key"] if item["kind"] == "sensor" else None,
            "set": None,
            "instance": None,
            "rollup": item["key"] if item["kind"] == "rollup" else None,
        }
        if d.get("item"):  # [infra-S3] S3-11: a for_each copy (Sensor.binding.item_id, sensor_key)
            cfg["item"] = dict(d["item"])
        out.append(
            Sensor(
                device_id=binding.device_id,
                name=(item["name"] or item["key"])[:128],
                type=resolve.sensor_type_for(source),
                config=cfg,
                interval_s=int(interval),
                enabled=True,
                status="unknown" if device_enabled else "paused",
                status_message="",
                state={},
                sort_order=0,
                channels=_channels(d["channels"]),
                origin=f"template:{tid}",
            )
        )
    return out


def build_status_sensor(device_id: int, source: str, device_enabled: bool) -> Sensor:
    """The collection-status sensor of (device, source) (data-model § Collection status sensor):
    channels `ok` (1 / 0; below 1 is down) and `duration_ms`."""
    label = SOURCE_LABELS.get(source, source)
    return Sensor(
        device_id=device_id,
        name=f"{label} collection",
        type=resolve.sensor_type_for(source),
        config={"binding_id": None, "query": STATUS_QUERY, "source": source},
        interval_s=60,
        enabled=True,
        status="unknown" if device_enabled else "paused",
        status_message="",
        state={},
        sort_order=0,
        channels=[
            SensorChannel(key="ok", unit="", status="unknown", last_value=None, down_min=1.0),
            SensorChannel(key="duration_ms", unit="ms", status="unknown", last_value=None),
        ],
        origin="auto",
    )


def set_rows(binding: TemplateBinding, snapshot: Mapping[str, Any], max_cap: int) -> list[Any]:
    return [
        InfraInstanceSet(
            binding_id=binding.id,
            device_id=binding.device_id,
            set_key=s["id"],
            auto_add="rules",
            rules=None,
            exclude=None,
            # [infra-S5] a `max_from` set reads its setting at each sync (the default here)
            max_instances=max(1, min(int(s["max"]), max_cap)),
            missing_policy=s["missing_policy"],
            missing_days=int(s.get("missing_days") or 7),
            sync_interval_s=int(s.get("sync_interval_s") or 3600),
        )
        for s in snapshot.get("instance_sets") or []
    ]


# ------------------------------------------------------------------ detach (unbind keep / pause)
def frozen_query(snapshot: Mapping[str, Any], query_id: str, variant: int | None) -> dict | None:
    """The query a detached sensor keeps collecting: the snapshot query with the variant the
    binding had chosen resolved into it (`{id, kind, source, fields, row_fields, interval_s,
    timeout_s, variant, supported}`); None when the query is unknown. A query no variant
    applied to is kept with `supported: false` (its sensor keeps reading "not supported")."""
    q = resolve.query_of(snapshot, query_id)
    if q is None:
        return None
    eff = resolve.effective(q, variant)
    return {
        "id": q["id"],
        "kind": eff["kind"] if eff else None,  # None: no variant applied ("not supported")
        "source": eff["source"] if eff else q["source"],
        "fields": copy.deepcopy(eff["fields"]) if eff else None,
        "row_fields": copy.deepcopy(eff.get("row_fields")) if eff else None,
        "interval_s": q["interval_s"],
        "timeout_s": q["timeout_s"],
        "variant": variant if q.get("variants") else None,
        "supported": eff is not None,
    }


def detached_config(cfg: Mapping[str, Any], binding: TemplateBinding) -> dict[str, Any] | None:
    """`config` of a sensor detached from `binding` (api.md "Unbind choices"):
    `{binding_id: null, detached_snapshot: {source, query, sensor | rollup (+ set) | set +
    instance, params}}`. A rollup also keeps its set's definition (it is computed over that
    query's rows). None for a sensor that cannot be detached (its query is gone)."""
    snap = binding.resolved
    qid = cfg.get("query")
    variant = (binding.variant_choice or {}).get(qid) if qid else None
    q = frozen_query(snap, qid, variant) if qid else None
    if q is None:
        return None
    ds: dict[str, Any] = {
        "source": q["source"],
        "query": q,
        "params": copy.deepcopy(binding.params),
    }
    if cfg.get("sensor"):
        ds["sensor"] = next(
            (s for s in snap.get("sensors") or [] if s["id"] == cfg["sensor"]), None
        )
    elif cfg.get("rollup"):
        r = next((r for r in snap.get("rollups") or [] if r["id"] == cfg["rollup"]), None)
        ds["rollup"] = r
        ds["set"] = resolve.set_of(snap, r["set"]) if r else None
    elif cfg.get("set"):
        ds["set"] = resolve.set_of(snap, cfg["set"])
        ds["instance"] = cfg.get("instance")
    return {"binding_id": None, "detached_snapshot": ds}


# ------------------------------------------------------------------ output
def upgrade_available(b: TemplateBinding) -> int | None:
    t = registry.current().service_by_id.get(b.template_id)
    if t is None:
        return None
    newer = int(t["version"])
    if newer <= b.template_version:
        return None
    if b.skipped_version is not None and newer <= b.skipped_version:
        return None
    return newer


def query_items(
    b: TemplateBinding, last: Mapping[str, Mapping[str, Any]] | None = None
) -> list[dict[str, Any]]:
    snap = b.resolved
    tverified = bool(snap["template"].get("verified"))
    out = []
    for q in snap.get("queries") or []:
        if q.get("variants"):
            variant = (b.variant_choice or {}).get(q["id"])
            eff = resolve.effective(q, variant)
            kind = eff["kind"] if eff else q["variants"][0]["kind"]
            supported = eff is not None
            verified = bool(eff["verified"]) if eff else False
        else:
            variant, kind, supported, verified = None, q["kind"], True, tverified
        st = (last or {}).get(q["id"]) or {}
        out.append(
            {
                "id": q["id"],
                "kind": kind,
                "variant": variant,
                "supported": supported,
                "verified": verified,
                "last_status": st.get("status"),
                "last_message": st.get("message"),
            }
        )
    return out


def _iso(dt: Any) -> str | None:
    from netmon.services.serialize import iso

    return iso(dt)


async def binding_out(
    session: Any, rt: Any, b: TemplateBinding, last: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    snap = b.resolved
    meta = snap["template"]
    set_count = int(
        await session.scalar(
            select(func.count())
            .select_from(InfraInstanceSet)
            .where(InfraInstanceSet.binding_id == b.id)
        )
        or 0
    )
    if last is None:
        last = query_status(rt, b.id)
    # [infra-S1] S1-17: support facts and the date-aware status computed at read time
    from netmon.infra.bindings import version as ver

    sctx = await ver.support_ctx(session, rt.clock.now())
    status, support = ver.support_view(
        snap, b.detected_version, b.version_status, sctx, facts=b.detected_facts
    )
    return {
        "id": b.id,
        "device_id": b.device_id,
        "template_id": b.template_id,
        "template_name": meta["name"],
        "template_version": b.template_version,
        "template_source": b.template_source,
        "instance_key": b.instance_key,
        "params": b.params,
        "state": b.state,
        # [1.11 stage D] why a paused link is paused: `area_switch_removed` (held by the upgrade,
        # netmon.infra.holds) or null (paused by an admin)
        "paused_reason": (
            holds.HELD_REASON
            if b.state == "paused" and await holds.is_held(session, b.id)
            else None
        ),
        "feature_on": bool(rt.features.enabled(feature_of(snap))),
        "detected_version": b.detected_version,
        "detected_facts": b.detected_facts,
        "detected_at": _iso(b.detected_at),
        "version_status": status,
        "support": support,
        "queries": query_items(b, last),
        "upgrade_available": upgrade_available(b),
        "sensor_count": await sensor_count(session, b.id),
        "set_count": set_count,
        "first_run": first_run_state(rt, b.id),  # [infra-S6] QA8 DEFECT_CONFIRM_BIND
        "view_ids": [v["id"] for v in snap.get("views") or []],
        "created_at": _iso(b.created_at),
        "updated_at": _iso(b.updated_at),
    }


def query_status(rt: Any, binding_id: int) -> dict[str, Any]:
    """Last status per query, kept by the collector runtime (F0-03) in memory; {} before."""
    runtime = getattr(rt, "infra_collector", None)
    fn = getattr(runtime, "query_status", None)
    if fn is None:
        return {}
    try:
        return dict(fn(binding_id) or {})
    except Exception:  # noqa: BLE001 - output never fails for this
        return {}


def first_run_state(rt: Any, binding_id: int) -> str | None:
    """api.md `Binding.first_run`: "waiting" / "running" while a confirm's new binding waits for
    / runs its first version probe and collection (`first_run`), None otherwise."""
    runtime = getattr(rt, "infra_collector", None)
    fn = getattr(runtime, "first_run_state", None)
    if fn is None:
        return None
    try:
        v = fn(binding_id)
    except Exception:  # noqa: BLE001 - output never fails for this
        return None
    return v if v in ("waiting", "running") else None


def collector_changed(rt: Any, binding_id: int) -> None:
    """A binding changed or was removed: the collector re-reads its plan (F0-03)."""
    runtime = getattr(rt, "infra_collector", None)
    fn = getattr(runtime, "binding_changed", None)
    if fn is not None:
        fn(binding_id)


NEW_BINDINGS = "infra_new_bindings"  # session.info key


def note_new_binding(session: Any, binding_id: int) -> None:
    """[infra-S6] A binding created with defaults (`hosts.bind_defaults`: the members / nodes
    confirms, the AD import): noted on the session for `take_new_bindings` after the commit."""
    session.info.setdefault(NEW_BINDINGS, []).append(binding_id)


def take_new_bindings(session: Any) -> list[int]:
    return list(session.info.pop(NEW_BINDINGS, None) or [])


def first_run(rt: Any, binding_ids: list[int]) -> None:
    """[infra-S6] QA8 DEFECT_CONFIRM_BIND: what POST …/bindings gives a new binding, for the
    bindings a confirm created with defaults (after its commit): the version probe at once
    (its variants are chosen by it), then the first collection and sync (`run_soon`), at most
    `infra_first_run_concurrency` at a time (the rest show `Binding.first_run = "waiting"`);
    without a collector runtime nothing happens (as `run_soon`)."""
    runtime = getattr(rt, "infra_collector", None)
    fn = getattr(runtime, "probe_and_run_soon", None)
    if fn is not None and binding_ids:
        fn(list(binding_ids))


def run_soon(rt: Any, binding_id: int, first: bool = True) -> None:
    """The first collection and sync at once (api.md `run_soon`): handed to the collector
    runtime when it runs (F0-03 / F0-05). `first` = a bind / resume (joins the first-collection
    spread during a burst, IT-X27); `first=False` = "sync now" (never spread)."""
    runtime = getattr(rt, "infra_collector", None)
    fn = getattr(runtime, "run_binding_soon", None)
    if fn is not None:
        fn(binding_id, first)


async def device_or_404(session: Any, device_id: int) -> Device:
    d = await session.get(Device, device_id)
    if d is None:
        raise ApiError(404, "not_found", "Device not found")
    return d


def sensor_binding_ref(config: Mapping[str, Any] | None, origin: str | None) -> dict | None:
    """`Sensor.binding` of a binding-only sensor: `{id, template_id, template_name}` from its
    `config.binding_id` and `origin = template:<id>`; the name from the registry (the template
    id when the template left the registry). None for detached and collection-status sensors."""
    bid = (config or {}).get("binding_id")
    if not isinstance(bid, int) or isinstance(bid, bool):
        return None
    tid = origin[9:] if isinstance(origin, str) and origin.startswith("template:") else ""
    if not tid:  # not created by a binding
        return None
    t = registry.current().service_by_id.get(tid)
    name = t["name"] if t is not None else {"en": tid, "he": tid}
    return {"id": bid, "template_id": tid, "template_name": name, **sensor_identity(config or {})}


def sensor_identity(cfg: Mapping[str, Any]) -> dict[str, Any]:
    """[infra-S3] S3-08 (api.md § [infra-S3] Type changes, `Sensor.binding`): `kind`,
    `sensor_key` (the template's sensor / set / rollup id, stable across template versions; a
    `for_each` copy's **base** id), `instance_key` (instance sensors) and `item_id` (a `for_each`
    copy), read from the sensor's `config` (no database change)."""
    if cfg.get("rollup"):
        kind, key = "rollup", cfg.get("rollup")
    elif cfg.get("set"):
        kind, key = "instance", cfg.get("set")
    else:
        kind, key = "sensor", cfg.get("sensor") or cfg.get("condition")
    key = str(key or "")
    item = cfg.get("item")
    item_id = str(item["id"]) if isinstance(item, Mapping) and item.get("id") is not None else None
    if item_id is not None and key.endswith(f"__{item_id}"):
        key = key[: -len(item_id) - 2]  # `<base id>__<item id>` → the base id
    inst = cfg.get("instance") if kind == "instance" else None
    return {
        "kind": kind,
        "sensor_key": key,
        "instance_key": str(inst) if inst is not None else None,
        "item_id": item_id,
    }


# ------------------------------------------------------------------ [F0-07b] upgrades
SETTING_DEFAULTS.update(
    {
        "templates_auto_upgrade": 0,  # OFF: auto-apply upgrades whose preview only adds
        "infra_version_probe_interval_s": 86_400,  # product-version re-detection
    }
)


def upgrade_stale() -> ApiError:
    return ApiError(
        409,
        "upgrade_stale",
        "The template changed since the upgrade preview: preview it again",
    )


def registry_template(template_id: str) -> dict[str, Any] | None:
    return registry.current().service_by_id.get(template_id)


def rechoose(b: TemplateBinding, snap: Mapping[str, Any], today: Any = None) -> None:
    """Variant choice of `snap` for the binding's stored detected version and facts
    ([infra-S1] `today`: the support phases decide `supported` / `best_effort` by date)."""
    from netmon.infra.bindings import version as ver

    probe = snap["template"].get("version_probe") or {}
    parsed = None
    if b.detected_version:
        parsed, _ = ver.parse_detected(b.detected_version, probe.get("parse", "dotted"))
    status = ver.version_status(
        snap["template"], parsed, today, ver.phases_of(snap), facts=b.detected_facts
    )
    b.version_status = status
    b.variant_choice = ver.choose_variants(
        snap.get("queries") or [], parsed, b.detected_facts, status
    )


async def apply_upgrade(
    session: Any,
    rt: Any,
    b: TemplateBinding,
    template: Mapping[str, Any],
    take_new_defaults: bool,
    lang: str,
    params: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Apply the upgrade to `template` (the registry's version). Sensors are never deleted:
    new ones are created, unfed ones paused; thresholds the user edited are kept unless
    `take_new_defaults`. IT-X8: `params` (the request's values for new / changed params) are
    checked against the new definitions first — `422` on `body.params.<key>`, nothing applied.
    Returns the preview that was applied and the events to publish (`{"preview", "events"}`)."""
    from netmon.infra.bindings import upgrade as up
    from netmon.links import thresholds
    from netmon.services.sensors import set_sensor_status

    try:
        checked = up.upgrade_params(template, b.params or {}, params)
    except resolve.ParamError as exc:
        raise params_error(exc) from None
    device = await device_or_404(session, b.device_id)
    sensors = await binding_sensors(session, b.id)
    pv, snap = up.preview(b, sensors, template, checked)
    old_defs = {**up._by_id(b.resolved.get("sensors")), **up._by_id(b.resolved.get("rollups"))}  # noqa: SLF001
    new_defs = {**up._by_id(snap.get("sensors")), **up._by_id(snap.get("rollups"))}  # noqa: SLF001
    unfed = set(pv["sensors_unfed"])
    in_maint = rt.maintenance is not None and rt.maintenance.in_maintenance(device.id)
    events = []
    removed_sets = {s["id"] for s in b.resolved.get("instance_sets") or []} - {
        s["id"] for s in snap.get("instance_sets") or []
    }
    for s in sensors:
        cfg = s.config or {}
        key = cfg.get("sensor") or cfg.get("rollup")
        if (key and (key in unfed or key not in new_defs)) or cfg.get("set") in removed_sets:
            if s.enabled:
                s.enabled = False
                ev = await set_sensor_status(
                    session,
                    s,
                    device,
                    "paused",
                    f"No longer fed by {b.template_id} version {template['version']}",
                    in_maintenance=in_maint,
                )
                if ev is not None:
                    events.append(ev)
            continue
        if not key:
            continue
        nd, od = new_defs[key], old_defs.get(key) or {}
        rows = {c.key: c for c in s.channels}
        och = {c["key"]: c for c in od.get("channels") or []}
        for c in nd.get("channels") or []:
            row = rows.get(c["key"])
            if row is None:
                s.channels.append(_channels([c])[0])
                continue
            row.unit = str(c.get("unit") or "")[:16]
            prev = och.get(c["key"])
            edited = prev is not None and any(
                getattr(row, x) != stored_bound(prev, x) for x in BOUNDS
            )
            # [1.11] a channel that follows the template always takes it; an override keeps
            # the 1.10 rule (a bound the user never edited takes the new template value)
            if thresholds.take_template(
                bool(row.follow), edited=edited, take_new_defaults=take_new_defaults
            ):
                for x in BOUNDS:
                    setattr(row, x, stored_bound(c, x))  # [infra-S5] `bounds_from`: NULL
    b.template_version = int(template["version"])
    b.template_source = "user" if template.get("source") == "user" else "builtin"
    b.params = snap["params"]
    b.resolved = snap
    b.resolved_digest = schema2.template_digest(template)
    b.skipped_version = None
    from netmon.infra.bindings import version as ver

    rechoose(b, snap, (await ver.support_ctx(session, rt.clock.now())).today)
    added = set(pv["sensors_added"])
    new_sensors = [
        s
        for s in build_binding_sensors(b, snap, lang, device.enabled)
        if ((s.config or {}).get("sensor") or (s.config or {}).get("rollup")) in added
    ]
    session.add_all(new_sensors)
    if removed_sets:
        from sqlalchemy import delete

        await session.execute(
            delete(InfraInstanceSet).where(
                InfraInstanceSet.binding_id == b.id, InfraInstanceSet.set_key.in_(removed_sets)
            )
        )
    if pv["sets_added"]:
        cap = await setting(session, "infra_set_max_instances")
        rows_ = [r for r in set_rows(b, snap, cap) if r.set_key in set(pv["sets_added"])]
        session.add_all(rows_)
    for src in resolve.sources(snap):
        if await status_sensor(session, device.id, src) is None:
            session.add(build_status_sensor(device.id, src, device.enabled))
    # A changed set definition (key / label / rules / extract) takes effect at the next
    # collection, not after the set's `sync_interval_s`: every set of the binding is due
    # again (owner's ONTAP v2 → v4: the cluster-scoped LIFs a v2 label dropped waited an hour).
    # The caller then calls `after_upgrade` (fresh collection soon) once committed.
    from sqlalchemy import update

    await session.execute(
        update(InfraInstanceSet)
        .where(InfraInstanceSet.binding_id == b.id)
        .values(last_sync_at=None)
    )
    # [1.11 H7] a child binding whose template the new version no longer includes (directly or
    # through a child that is still included): paused and kept, never deleted
    paused_ids: list[int] = []
    paused_tpl: list[str] = []
    if "includes_removed" in pv:
        from netmon.links import nested
        from netmon.templates import includes

        reg_by_id = {str(x["id"]): x for x in _registry_services()}
        keep = {(n.template_id, n.parent_id) for n in includes.tree(template, reg_by_id)}
        tree = await nested.descendants(session, int(b.id))
        by_link = {int(b.id): str(b.template_id), **{int(c.id): str(c.template_id) for c in tree}}
        dropped: set[int] = set()
        for c in tree:  # parents before children
            parent = int(c.parent_link_id or 0)
            ok = parent not in dropped and (str(c.template_id), by_link.get(parent)) in keep
            if ok or int(c.schema) != 2:
                continue
            dropped.add(int(c.id))
            if str(c.state) != "paused":
                c.state = "paused"
                events += await mark_paused(session, rt, c)
                paused_ids.append(int(c.id))
                paused_tpl.append(str(c.template_id))
    await session.flush()
    return {"preview": pv, "events": events, "includes_paused": paused_tpl,
            "includes_paused_ids": paused_ids}  # fmt: skip


def _registry_services() -> list[dict[str, Any]]:
    from netmon.templates import registry

    return list(registry.current().service_templates)


def after_upgrade(rt: Any, binding_id: int) -> None:
    """After an applied upgrade is committed: the collector re-reads the plan, the binding's
    cached query results are dropped (they were read with the old definitions) and its next
    collection runs at once (never spread), so the sets' due sync uses the new definitions."""
    collector_changed(rt, binding_id)
    coll = getattr(rt, "infra_collector", None)
    cache = getattr(coll, "cache", None)
    if cache is not None:
        cache.drop_binding(binding_id)
    run_soon(rt, binding_id, first=False)


def facts_of(probe: Any, previous: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """`detected_facts` of a probe outcome; [infra-S1] plus the product `build` of the probe
    row (vSphere `about`), else the one stored before (shown with the version)."""
    rows = list(getattr(probe.result, "rows", None) or []) if probe.result is not None else []
    v = rows[0].get("build") if rows and isinstance(rows[0], Mapping) else None
    build = str(v) if v else (previous or {}).get("build")
    if not build:
        return probe.facts
    return {**(probe.facts or {}), "build": str(build)}


async def probe_and_store(session: Any, rt: Any, b: TemplateBinding, probe: Any) -> list[Any]:
    """Store a version-probe outcome (`preview.ProbeOutcome`). A detected version different
    from the stored one re-chooses the variants and writes one `infra_binding_version` event
    (every sensor kept: keys unchanged, history continues). Returns the events to publish."""
    from netmon.services import events as events_svc
    from netmon.services.serialize import now_utc

    old_version, old_choice = b.detected_version, dict(b.variant_choice or {})
    if probe.result is not None:
        b.detected_at = now_utc()
    if probe.text is None and probe.result is not None and probe.result.status != "ok":
        b.version_status = "unknown" if b.detected_version is None else b.version_status
        return []
    b.detected_version = probe.text
    b.detected_facts = facts_of(probe, b.detected_facts)
    b.version_status = probe.status
    if probe.version is not None:  # [infra-S1] S1-17: the stored status follows the date too
        from netmon.infra.bindings import version as ver

        sctx = await ver.support_ctx(session, rt.clock.now())
        b.version_status = ver.version_status(
            b.resolved["template"],
            probe.version,
            sctx.today,
            ver.phases_of(b.resolved),
            facts=b.detected_facts,  # [infra-S3] the platform rule
        )
    b.variant_choice = dict(probe.variant_choice)
    if old_version is None or old_version == probe.text:
        return []
    switched = sum(1 for k, v in b.variant_choice.items() if old_choice.get(k) != v)
    device = await device_or_404(session, b.device_id)
    name = resolve.l10n(b.resolved["template"]["name"], "en")
    from netmon.infra import event_texts  # en / he templates (`Event.message_l10n`)

    key = (
        "version"
        if not switched
        else "version_switched_one"
        if switched == 1
        else "version_switched"
    )
    msg = event_texts.render(
        "infra_binding_version", key, name=name, device=device.name,
        version=probe.text or "unknown", old=old_version, switched=switched,
    )["en"]  # fmt: skip
    ev = await events_svc.add_event(
        session,
        "infra_binding_version",
        msg[:4000],
        device_id=device.id,
        device_name=device.name,
        group_id=device.group_id,
    )
    return [ev]


async def auto_upgrade(rt: Any) -> int:
    """`templates_auto_upgrade` ON: apply, as actor `system`, every pending upgrade whose
    preview only adds (an upgrade that changes or removes anything always waits for the user).
    Called after a registry reload; returns the number of bindings upgraded."""
    from netmon.infra.bindings import upgrade as up
    from netmon.services import audit
    from netmon.services import events as events_svc

    done = 0
    async with rt.sessionmaker() as session:
        if not bool(await setting(session, "templates_auto_upgrade")):
            return 0
        ids = [r[0] for r in await session.execute(select(TemplateBinding.id))]
    for bid in ids:
        async with rt.sessionmaker() as session:
            from netmon.infra.inventory import locks  # [infra-S1] QA D1: the source lock first

            if not await locks.lock_binding_root(session, bid, updates_self=True):
                continue
            b = await session.get(TemplateBinding, bid, populate_existing=True)
            if b is None or upgrade_available(b) is None:
                continue
            template = registry_template(b.template_id)
            if template is None:
                continue
            pv, _ = up.preview(b, await binding_sensors(session, b.id), template)
            if not pv["only_adds"]:
                continue
            frm = b.template_version
            res = await apply_upgrade(session, rt, b, template, False, "en")
            device = await device_or_404(session, b.device_id)
            await audit.record(
                session,
                audit.AuditCtx.system(rt),
                "binding.upgrade",
                audit.entity(
                    "binding", b.id, f"{b.template_id} on {device.name}", device_id=device.id
                ),
                {
                    "template_version": [frm, b.template_version],
                    "take_new_defaults": [None, False],
                    "auto": [None, True],
                },
            )
            await session.commit()
            events_svc.published(rt, res["events"])
            rt.config_changed("binding", bid, "updated")
            after_upgrade(rt, bid)
            done += 1
    return done


# ------------------------------------------------------------------ [infra-S1] S1-17
async def support_pass(session: Any, rt: Any, now: Any) -> list[Any]:
    """The daily support pass (00:05 in the installation's time zone, and at start-up): every
    binding with a detected version gets its `version_status` recomputed from its snapshot and
    today's date — no remote call. A change writes one `infra_binding_version` event; variants
    and sensors never change here. Returns the events to publish (caller commits)."""
    from netmon.infra import event_texts  # en / he templates (`Event.message_l10n`)
    from netmon.infra.bindings import version as ver
    from netmon.models import Device
    from netmon.services import events as events_svc

    sctx = await ver.support_ctx(session, now)
    # [infra-S1] QA D1: the vSphere sources' locks before their binding rows are updated
    from netmon.infra.inventory import locks

    ids = (
        await session.execute(
            select(TemplateBinding.id).where(TemplateBinding.detected_version.is_not(None))
        )
    ).scalars()
    await locks.lock_binding_roots(session, list(ids), "no_key_update")
    rows = (
        await session.execute(
            select(TemplateBinding)
            .where(TemplateBinding.detected_version.is_not(None))
            .execution_options(populate_existing=True)
        )
    ).scalars()
    events = []
    for b in rows:
        snap = b.resolved or {}
        status, sup = ver.support_view(
            snap, b.detected_version, b.version_status, sctx, facts=b.detected_facts
        )
        if status is None or status == b.version_status:
            continue
        old, b.version_status = b.version_status, status
        dev = await session.get(Device, b.device_id)
        name = resolve.l10n((snap.get("template") or {}).get("name") or b.template_id, "en")
        where = dev.name if dev is not None else f"device {b.device_id}"
        if status == "best_effort" and sup is not None and sup["ended"]:
            phases = next(
                (e["phases"] for e in ver.phases_of(snap) if e.get("range") == sup["range"]),
                [],
            )
            last = [p for p in phases if p["phase"] in ver.COUNTED_PHASES]
            ended = last[-1] if last and last[-1]["ends"] else None
            msg = event_texts.render(
                "infra_binding_version", "support_ended" if ended else "support_none",
                name=name, version=b.detected_version, device=where,
                phase=ended["phase"].replace("_", " ") if ended else "",
                date=ended["ends"] if ended else "",
            )["en"]  # fmt: skip
        else:
            msg = event_texts.render(
                "infra_binding_version", "support_status", name=name,
                version=b.detected_version, device=where, old_status=old, status=status,
            )["en"]  # fmt: skip
        events.append(
            await events_svc.add_event(
                session,
                "infra_binding_version",
                msg[:4000],
                device_id=b.device_id,
                device_name=dev.name if dev is not None else None,
                group_id=dev.group_id if dev is not None else None,
            )
        )
    return events
