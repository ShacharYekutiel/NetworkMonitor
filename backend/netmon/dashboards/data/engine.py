"""[dash-D1] The batch data engine: one call evaluates the widgets of a definition for one
principal (api.md § [dash-D1] Batch data).

- **Budget.** Widgets run concurrently (bounded by the database pool) within
  `dashboards_data_budget_ms`; a widget not done is `pending` (listed in `pending`,
  `retry_after_ms` 500). It keeps computing and lands in the cache, so the client's second call
  (`widgets = pending`) gets it; a computation already running is joined, never started twice.
- **Cache.** Per widget, `dashboards_cache_s` seconds, keyed by (dashboard id, revision, the
  resolved variables, principal class, widget id, that widget's page request). A result that
  finished after its call returned is kept at least `ORPHAN_KEEP_S` (the retry window), also
  with the cache turned off, so a pending widget can be delivered.
- **Size.** If the response would exceed `dashboards_data_max_bytes`, the largest widget
  results become `error / too_large` until it fits.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from netmon.dashboards.data.principal import Principal

log = logging.getLogger("netmon.dashboards.data")

RETRY_AFTER_MS = 500
ORPHAN_KEEP_S = 30.0

WidgetFn = Callable[["WidgetCtx", dict[str, Any]], Awaitable[dict[str, Any]]]


# ---------------------------------------------------------------- results
def result(
    state: str = "ok",
    *,
    reason: str | None = None,
    detail: str | None = None,
    data: Any = None,
    sensor_ids: list[int] | tuple[int, ...] = (),
    device_ids: list[int] | tuple[int, ...] = (),
    truncated: bool = False,
    outside_scope: int = 0,
    binding_ids: list[int] | tuple[int, ...] = (),
) -> dict[str, Any]:
    """A `WidgetResult`."""
    return {
        "state": state,
        "reason": reason,
        "reason_detail": detail,
        "data": data if state == "ok" else None,
        "deps": {
            "sensor_ids": list(sensor_ids),
            "device_ids": list(device_ids),
            "binding_ids": list(binding_ids),  # [infra-F0] F0-06 view widgets
        },
        "truncated": truncated,
        "outside_scope": outside_scope,
    }


def not_found() -> dict[str, Any]:
    return result("not_found")


def misconfigured(reason: str, detail: str | None = None) -> dict[str, Any]:
    return result("misconfigured", reason=reason, detail=detail)


class WidgetProblem(Exception):
    """Raised inside a widget function to end it with a non-ok state."""

    def __init__(self, res: dict[str, Any]) -> None:
        super().__init__(res["state"])
        self.result = res


# ---------------------------------------------------------------- context
@dataclass
class WidgetCtx:
    rt: Any
    inv: Any
    principal: Principal
    variables: dict[str, dict[str, Any]]  # key -> {type, id, exists, name}
    limits: dict[str, int]
    page: dict[str, Any] | None = None
    allowed_groups: set[int] | None = None
    now: datetime = field(default_factory=lambda: datetime.now(UTC))
    # shared by the widgets of one call: computations several widgets need (one home-page
    # build per scope, ...) run once; values are asyncio tasks
    memo: dict[Any, Any] = field(default_factory=dict)
    # [infra-F0] F0-06: bindings and template-made sensors (infra/views/widgets.InfraIndex),
    # read once per call only when the definition uses an infrastructure binding
    infra: Any = None

    def once(self, key: Any, make: Callable[[], Awaitable[Any]]) -> Awaitable[Any]:
        """The shared computation `key` of this call (started by the first widget asking)."""
        task = self.memo.get(key)
        if task is None:
            task = asyncio.ensure_future(make())
            self.memo[key] = task
        return asyncio.shield(task)

    def session(self) -> Any:
        return self.rt.sessionmaker()

    def scope(self, scope: dict[str, Any] | None) -> tuple[str, int] | None:
        """Resolve a binding `Scope` to ("group" | "device" | "binding", id), None = everything
        visible.
        Raises WidgetProblem: an unset variable -> misconfigured / variable_unset; a missing or
        invisible target -> not_found."""
        if scope is None:
            return None
        if "var" in scope:
            var = self.variables.get(scope["var"])
            if var is None or var["id"] is None:
                raise WidgetProblem(misconfigured("variable_unset", scope["var"]))
            if not var["exists"]:
                raise WidgetProblem(not_found())
            return var["type"], var["id"]
        if "group_id" in scope:
            gid = scope["group_id"]
            if not self.principal.sees_group(self.inv, gid, self.allowed_groups):
                raise WidgetProblem(not_found())
            return "group", gid
        if "device_id" in scope:
            did = scope["device_id"]
            if not self.principal.sees_device(self.inv, did, self.allowed_groups):
                raise WidgetProblem(not_found())
            return "device", did
        if "device_of" in scope:  # [infra-S3] S3-12: the device of a binding variable's binding
            var = self.variables.get(scope["device_of"])
            if var is None or var["id"] is None:
                raise WidgetProblem(misconfigured("variable_unset", scope["device_of"]))
            if var["type"] != "binding":
                raise WidgetProblem(misconfigured("variable_type_mismatch", scope["device_of"]))
            if not var["exists"]:
                raise WidgetProblem(not_found())
            b = self.infra.bindings.get(var["id"]) if self.infra is not None else None
            if b is None or not self.principal.sees_device(self.inv, b[0], self.allowed_groups):
                raise WidgetProblem(not_found())
            return "device", int(b[0])
        if "binding_id" in scope:  # [infra-F0] F0-06: visible when its device is
            from netmon.infra.views.widgets import binding_visible

            bid = scope["binding_id"]
            if not binding_visible(self, bid):
                raise WidgetProblem(not_found())
            return "binding", bid
        raise WidgetProblem(not_found())


def _registry() -> dict[str, WidgetFn]:
    from netmon.dashboards.data import builtin, chart, gauge, selector, table, top_n, value

    async def text_widget(ctx: WidgetCtx, w: dict[str, Any]) -> dict[str, Any]:
        return result("ok", data=None)

    return {
        "value": value.value_widget,
        "gauge": gauge.gauge_widget,
        "status_grid": selector.status_grid_widget,
        "status_list": selector.status_list_widget,
        "text": text_widget,
        "builtin": builtin.builtin_widget,
        "table": table.table_widget,
        "chart": chart.chart_widget,
        "top_n": top_n.top_n_widget,
    }


WIDGETS: dict[str, WidgetFn] = {}


def widget_fn(wtype: str) -> WidgetFn:
    if not WIDGETS:
        WIDGETS.update(_registry())
    return WIDGETS[wtype]


# ---------------------------------------------------------------- cache
@dataclass
class DataCache:
    # key -> (expires at, result, orphan: computed after its call returned, not yet delivered)
    entries: dict[tuple[Any, ...], tuple[float, dict[str, Any], bool]] = field(default_factory=dict)
    inflight: dict[tuple[Any, ...], asyncio.Task[dict[str, Any]]] = field(default_factory=dict)
    delivered: set[tuple[Any, ...]] = field(default_factory=set)  # cache off: already answered

    def get(self, key: tuple[Any, ...], *, cached: bool) -> dict[str, Any] | None:
        """A fresh entry; with the cache off (`cached` False) only an orphan, taken once."""
        hit = self.entries.get(key)
        if hit is None:
            return None
        if hit[0] < time.monotonic():
            self.entries.pop(key, None)
            return None
        if not cached:
            if not hit[2]:
                return None
            self.entries.pop(key, None)
        return hit[1]

    def put(self, key: tuple[Any, ...], value: dict[str, Any], ttl: float, orphan: bool) -> None:
        now = time.monotonic()
        self.entries[key] = (now + ttl, value, orphan)
        # drop expired entries (bounded by activity x TTL; no fixed ceiling)
        for k in [k for k, (exp, _, _) in self.entries.items() if exp < now]:
            self.entries.pop(k, None)

    def clear(self) -> None:
        self.entries.clear()


def cache_of(rt: Any) -> DataCache:
    cache = getattr(rt, "_dash_data_cache", None)
    if cache is None:
        cache = DataCache()
        rt._dash_data_cache = cache
    return cache


# ---------------------------------------------------------------- variables
def resolve_variables(
    inv: Any,
    principal: Principal,
    definition: dict[str, Any],
    chosen: dict[str, int],
    allowed: set[int] | None,
    infra: Any = None,
) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for var in definition.get("variables", []):
        key, vtype = var["key"], var["type"]
        default = var.get("default") or None  # 0 = an unresolved import reference = unset
        vid = default if principal.is_kiosk else chosen.get(key, default)  # kiosk: defaults
        name, exists = None, False
        if vid is not None and vtype == "device":
            exists = principal.sees_device(inv, vid, allowed)
            name = inv.devices[vid]["name"] if exists else None
        elif vid is not None and vtype == "group":
            exists = principal.sees_group(inv, vid, allowed)
            name = inv.groups[vid]["name"] if exists else None
        elif vid is not None and vtype == "binding" and infra is not None:  # [infra-F0] F0-06
            from netmon.infra.views.widgets import binding_name

            b = infra.bindings.get(vid)
            want = (var.get("filter") or {}).get("template")
            exists = (
                b is not None
                and (want is None or b[1] == want)
                and principal.sees_device(inv, b[0], allowed)
            )
            name = binding_name(inv, infra, vid) if exists else None
        out[key] = {"type": vtype, "id": vid, "name": name, "exists": exists}
    return out


# ---------------------------------------------------------------- the call
async def compute(
    rt: Any,
    *,
    dashboard_id: int | None,
    revision: int | None,
    definition: dict[str, Any],
    principal: Principal,
    limits: dict[str, int],
    variables: dict[str, int] | None = None,
    widget_ids: list[str] | None = None,
    pages: dict[str, Any] | None = None,
    use_cache: bool = True,
    definition_changed: bool = False,
) -> dict[str, Any]:
    from netmon.infra.views import widgets as infra_widgets
    from netmon.services.status import load_inventory

    infra = None
    async with rt.sessionmaker() as session:
        inv = await load_inventory(session)
        if infra_widgets.uses_infra(definition):  # [infra-F0] F0-06; otherwise as before
            infra = await infra_widgets.load_index(session)
    allowed = principal.allowed_groups(inv)
    resolved = resolve_variables(inv, principal, definition, variables or {}, allowed, infra)
    pages = pages or {}
    wanted = None if widget_ids is None else set(widget_ids)
    widgets = [w for w in definition["widgets"] if wanted is None or w["id"] in wanted]
    var_key = json.dumps({k: v["id"] for k, v in sorted(resolved.items())})
    cache = cache_of(rt)
    ttl = float(limits["dashboards_cache_s"]) if use_cache and dashboard_id is not None else 0.0
    sem = asyncio.Semaphore(_pool_size(rt))
    memo: dict[Any, Any] = {}

    results: dict[str, dict[str, Any]] = {}
    tasks: dict[str, asyncio.Task[dict[str, Any]]] = {}
    keys: dict[str, tuple[Any, ...]] = {}
    for w in widgets:
        page = pages.get(w["id"])
        key = (
            dashboard_id,
            revision,
            var_key,
            principal.cache_class,
            w["id"],
            json.dumps(page, sort_keys=True),
        )
        keys[w["id"]] = key
        if dashboard_id is not None:  # data-preview is never cached
            hit = cache.get(key, cached=ttl > 0)
            if hit is not None:
                results[w["id"]] = hit
                continue
            running = cache.inflight.get(key)
            if running is not None and not running.done():
                tasks[w["id"]] = running
                continue
        ctx = WidgetCtx(rt, inv, principal, resolved, limits, page, allowed, memo=memo, infra=infra)
        task = asyncio.create_task(_run(ctx, w, sem))
        tasks[w["id"]] = task
        if dashboard_id is not None:
            cache.inflight[key] = task
            task.add_done_callback(_landing(cache, key, ttl))

    pending: list[str] = []
    if tasks:
        budget = limits["dashboards_data_budget_ms"] / 1000.0
        done, _ = await asyncio.wait(set(tasks.values()), timeout=budget)
        for wid, task in tasks.items():
            if task in done:
                results[wid] = task.result()
                if ttl == 0 and dashboard_id is not None:  # cache off: answered, not kept
                    cache.entries.pop(keys[wid], None)
                    if keys[wid] in cache.inflight:
                        cache.delivered.add(keys[wid])
            else:
                results[wid] = result("pending", reason="budget")
                pending.append(wid)
    ordered = {w["id"]: results[w["id"]] for w in widgets}
    _cap_size(ordered, limits["dashboards_data_max_bytes"])
    sensors: set[int] = set()
    devices: set[int] = set()
    bindings: set[int] = set()
    for res in ordered.values():
        sensors.update(res["deps"]["sensor_ids"])
        devices.update(res["deps"]["device_ids"])
        bindings.update(res["deps"].get("binding_ids") or ())
    return {
        "dashboard_id": dashboard_id,
        "revision": revision,
        "definition_changed": definition_changed,
        "generated_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "variables": {
            k: {"id": v["id"], "name": v["name"], "exists": v["exists"]}
            for k, v in resolved.items()
        },
        "widgets": ordered,
        # not truncated to ws_subscription_max_ids: a longer list makes the socket overflow,
        # which falls back to unfiltered (fail-open), whereas a cut list would miss values
        "subscribe": {
            "sensor_ids": sorted(sensors),
            "device_ids": sorted(devices),
            "binding_ids": sorted(bindings),
        },
        "pending": pending,
        "retry_after_ms": RETRY_AFTER_MS if pending else None,
    }


def _has_key(obj: Any, key: str) -> bool:
    if isinstance(obj, dict):
        return key in obj or any(_has_key(v, key) for v in obj.values())
    if isinstance(obj, list):
        return any(_has_key(v, key) for v in obj)
    return False


def not_supported_yet(w: dict[str, Any]) -> str | None:
    """[infra-S3] Interim guard until S3-14 evaluates them: a `template_sensor` list widget
    (every copy of a `for_each` sensor), the `aggregate` / `copy_order` options answer
    `unavailable` / `not_supported_yet` (never an error widget; `device_of` evaluated since
    S3-12).
    Returns what is not supported, or None."""
    bind = w.get("bind") or {}
    opts = w.get("options") or {}
    if "template_sensor" in bind and w.get("type") in ("status_grid", "status_list", "table"):
        return "template_sensor_list"
    if isinstance(opts, dict) and ("aggregate" in opts or "copy_order" in opts):
        return "aggregate" if "aggregate" in opts else "copy_order"
    return None


async def _run(ctx: WidgetCtx, w: dict[str, Any], sem: asyncio.Semaphore) -> dict[str, Any]:
    async with sem:
        try:
            what = not_supported_yet(w)
            if what is not None:
                return result("unavailable", reason="not_supported_yet", detail=what)
            return await widget_fn(w["type"])(ctx, w)
        except WidgetProblem as p:
            return p.result
        except Exception:  # noqa: BLE001 - one widget never fails the call
            log.exception("Dashboard widget %s (%s) failed", w.get("id"), w.get("type"))
            return result("error", reason="internal")


def _landing(cache: DataCache, key: tuple[Any, ...], ttl: float) -> Callable[[Any], None]:
    def done(task: asyncio.Task[dict[str, Any]]) -> None:
        if cache.inflight.get(key) is task:
            cache.inflight.pop(key, None)
        if task.cancelled() or task.exception() is not None:
            return
        if key in cache.delivered:  # cache off and the call that started it got the result
            cache.delivered.discard(key)
            return
        if ttl > 0:
            cache.put(key, task.result(), ttl, orphan=False)
        else:  # cache off: a result nobody received yet (pending) is kept for the retry window
            cache.put(key, task.result(), ORPHAN_KEEP_S, orphan=True)

    return done


def _pool_size(rt: Any) -> int:
    try:
        return max(1, int(rt.engine.pool.size()))
    except Exception:  # noqa: BLE001 - a pool without size(): a small default
        return 4


def _cap_size(widgets: dict[str, dict[str, Any]], max_bytes: int) -> None:
    sizes = {wid: len(json.dumps(res, default=str)) for wid, res in widgets.items()}
    total = sum(sizes.values()) + 2048  # the envelope
    for wid in sorted(sizes, key=lambda k: sizes[k], reverse=True):
        if total <= max_bytes:
            break
        if widgets[wid]["state"] != "ok":
            continue
        small = result("error", reason="too_large", **_deps_of(widgets[wid]))
        total -= sizes[wid] - len(json.dumps(small))
        widgets[wid] = small


def _deps_of(res: dict[str, Any]) -> dict[str, Any]:
    return {
        "sensor_ids": res["deps"]["sensor_ids"],
        "device_ids": res["deps"]["device_ids"],
        "binding_ids": res["deps"].get("binding_ids") or [],
    }
