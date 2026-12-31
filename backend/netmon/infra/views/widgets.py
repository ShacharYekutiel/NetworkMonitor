"""[infra-F0] F0-06 dashboard bindings over infrastructure data (data-model § [dash-D1] Bindings:
`view`, `template_sensor`, scope `binding_id`, variable type `binding`, selector `template`;
api.md § [dash-D1] Batch data).

Everything is evaluated with the **viewer's** principal, exactly as the network widgets: a
binding is visible when its device is (kiosk screens: inside the screen's group scope), a view
row is one of a visible binding's instances, address columns are blanked for kiosk screens
without `show_addresses`. A dashboard never shows more than the API would give its viewer.

`InfraIndex` is read once per data call, and only when the definition uses an infrastructure
binding (so a dashboard without one costs exactly what it cost before): the bindings (id,
device, template, instance key) and the template-made sensors (template, binding, template
sensor / rollup id) — two statements, no snapshot.

[infra-S3] S3-14: the index also holds, per `for_each` copy, its base key and item (the copy's
`config.sensor` is `<base id>__<item id>`, `config.item` = `{param, id}`), and per binding its
list parameters (the item order of `copy_order: "item"`), so widgets over every copy of a
`for_each` sensor add no statement per copy.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import text

from netmon.dashboards.data.engine import WidgetCtx, WidgetProblem, not_found, result
from netmon.infra.views import engine
from netmon.services import status_codes
from netmon.services.status_codes import code_of

VIEW_SETTING = "infra_view_max_rows"
# the selector-table defaults the validator fills for a table (data-model § Options `table`);
# a view table left at them shows the view's own columns and default sort
SELECTOR_TABLE_COLUMNS = ["name", "device", "status", "value", "since"]
SELECTOR_TABLE_SORT = {"col": "status", "dir": "desc"}
PROBLEM_ORDER = {"down": 0, "unreachable": 1, "warning": 2, "unknown": 3, "paused": 4, "up": 5}
PROBLEMS = frozenset({"down", "unreachable", "warning"})  # [dash-D1] as selector.PROBLEMS


@dataclass
class InfraIndex:
    # binding id -> (device id, template id, instance key)
    bindings: dict[int, tuple[int, str, str]] = field(default_factory=dict)
    # sensor id -> (template id, binding id | None, template sensor / rollup id | None)
    sensors: dict[int, tuple[str, int | None, str | None]] = field(default_factory=dict)
    # [infra-S3] S3-14 for_each copies: sensor id -> (base key, item id, list param key)
    copies: dict[int, tuple[str, str, str]] = field(default_factory=dict)
    # [infra-S3] S3-14 binding id -> {param key: [item, ...]} (its object_list params only)
    lists: dict[int, dict[str, list[Any]]] = field(default_factory=dict)


def uses_infra(definition: Mapping[str, Any]) -> bool:
    """Whether a (normalised) definition uses anything that needs the InfraIndex."""
    if any(v.get("type") == "binding" for v in definition.get("variables") or []):
        return True
    for w in definition.get("widgets") or []:
        bind = w.get("bind") or {}
        if "view" in bind or "template_sensor" in bind:
            return True
        for kind in ("selector", "builtin"):
            body = bind.get(kind)
            if isinstance(body, dict) and (
                body.get("template") or "binding_id" in (body.get("scope") or {})
            ):
                return True
    return False


async def load_index(session: Any) -> InfraIndex:
    idx = InfraIndex()
    for r in await session.execute(
        text(  # [1.11] schema-2 bindings only (not the device-template links)
            "SELECT id, device_id, template_id, instance_key, params FROM template_bindings "
            "WHERE schema = 2"
        )
    ):
        idx.bindings[r.id] = (r.device_id, r.template_id, r.instance_key)
        lists = _object_lists(r.params)
        if lists:
            idx.lists[r.id] = lists
    for r in await session.execute(
        text(
            "SELECT id, substr(origin, 10) AS template, "
            "CASE WHEN config->>'binding_id' ~ '^[0-9]{1,9}$' "
            "THEN (config->>'binding_id')::int END AS binding_id, "
            "COALESCE(config->>'sensor', config->>'rollup') AS key, "
            "config->'item'->>'id' AS item_id, config->'item'->>'param' AS item_param "
            "FROM sensors WHERE origin LIKE 'template:%'"
        )
    ):
        idx.sensors[r.id] = (r.template, r.binding_id, r.key)
        if r.item_id is not None and r.key:
            # the base key as `bindings.service.sensor_identity` splits it
            suffix = f"__{r.item_id}"
            base = r.key[: -len(suffix)] if r.key.endswith(suffix) else r.key
            idx.copies[r.id] = (base, r.item_id, r.item_param or "")
    return idx


def _object_lists(params: Any) -> dict[str, list[Any]]:
    """The list-of-objects parameters of a binding's `params` (the others are not kept)."""
    if isinstance(params, str):
        try:
            params = json.loads(params)
        except ValueError:
            return {}
    if not isinstance(params, Mapping):
        return {}
    return {
        k: v
        for k, v in params.items()
        if isinstance(v, list) and v and all(isinstance(x, Mapping) for x in v)
    }


# ---------------------------------------------------------------- visibility and scope
def binding_visible(ctx: WidgetCtx, binding_id: int) -> bool:
    b = ctx.infra.bindings.get(binding_id) if ctx.infra is not None else None
    return b is not None and ctx.principal.sees_device(ctx.inv, b[0], ctx.allowed_groups)


def binding_name(inv: Any, idx: InfraIndex, binding_id: int) -> str | None:
    b = idx.bindings.get(binding_id)
    d = inv.devices.get(b[0]) if b is not None else None
    if d is None:
        return None
    return f"{d['name']} ({b[2]})" if b[2] else d["name"]  # type: ignore[index]


def _subtree(ctx: WidgetCtx, gid: int) -> set[int]:
    cache = ctx.__dict__.setdefault("_subtrees", {})
    if gid not in cache:
        cache[gid] = set(ctx.inv.descendants(gid))
    return cache[gid]  # type: ignore[no-any-return]


def target_bindings(ctx: WidgetCtx, template: str, scope: tuple[str, int]) -> list[int]:
    """The visible bindings of `template` in a resolved scope."""
    kind, sid = scope
    idx = ctx.infra
    if idx is None:
        return []
    out = []
    for bid, (did, tid, _ik) in idx.bindings.items():
        if tid != template:
            continue
        if kind == "binding" and bid != sid:
            continue
        if kind == "device" and did != sid:
            continue
        if kind == "group":
            d = ctx.inv.devices.get(did)
            if d is None or d["group_id"] not in _subtree(ctx, sid):
                continue
        if ctx.principal.sees_device(ctx.inv, did, ctx.allowed_groups):
            out.append(bid)
    return sorted(out)


def in_binding_scope(ctx: WidgetCtx, item: Any, binding_id: int) -> bool:
    """Selector scope `binding_id`: the binding's sensors / its device / the device's group."""
    idx = ctx.infra
    b = idx.bindings.get(binding_id) if idx is not None else None
    if b is None:
        return False
    if item.kind == "sensors":
        meta = idx.sensors.get(item.id)  # type: ignore[union-attr]
        return meta is not None and meta[1] == binding_id
    if item.kind == "devices":
        return bool(item.id == b[0])
    d = ctx.inv.devices.get(b[0])
    return d is not None and item.id == d["group_id"]


def matches_template(ctx: WidgetCtx, item: Any, template: str) -> bool:
    """Selector `template`: sensors created by the template; devices / groups holding a binding
    of it (directly)."""
    idx = ctx.infra
    if idx is None:
        return False
    if item.kind == "sensors":
        meta = idx.sensors.get(item.id)
        return meta is not None and meta[0] == template
    devices = {did for did, tid, _ik in idx.bindings.values() if tid == template}
    if item.kind == "devices":
        return item.id in devices
    return any(ctx.inv.devices.get(did, {}).get("group_id") == item.id for did in devices)


# ---------------------------------------------------------------- features
def _feature_problem(ctx: WidgetCtx, template: str) -> dict[str, Any] | None:
    """`unavailable / feature_off` while the infra areas or the template's feature are OFF."""
    from netmon.infra.bindings import service as svc
    from netmon.templates import registry

    t = registry.current().service_by_id.get(template)
    feature = svc.feature_of(t) if t is not None else ""
    if feature and not ctx.rt.features.enabled(feature):
        return result("unavailable", reason="feature_off", detail=feature)
    return None


# ---------------------------------------------------------------- views
def _resolve_view_target(ctx: WidgetCtx, bind: Mapping[str, Any]) -> tuple[list[int], int | None]:
    scope = ctx.scope(bind["scope"])
    assert scope is not None  # a view scope is never null (validator)
    if scope[0] == "binding":
        b = ctx.infra.bindings.get(scope[1]) if ctx.infra is not None else None
        if b is None or b[1] != bind["template"]:
            raise WidgetProblem(not_found())
    bids = target_bindings(ctx, bind["template"], scope)
    return bids, (scope[1] if scope[0] == "binding" else None)


async def evaluate_view(
    ctx: WidgetCtx, bind: Mapping[str, Any], req: engine.PageRequest
) -> tuple[engine.Page, dict[str, Any], list[int], int | None]:
    """(page, view, binding ids, binding id of a single-binding scope); raises WidgetProblem."""
    from netmon.infra.bindings import service as svc

    problem = _feature_problem(ctx, bind["template"])
    if problem is not None:
        raise WidgetProblem(problem)
    bids, single = _resolve_view_target(ctx, bind)
    async with ctx.session() as session:
        spec = await engine.view_definition(session, bind["template"], bind["view"], bids)
        if spec is None:
            raise WidgetProblem(not_found())
        view = spec[0]
        max_rows = await svc.setting(session, VIEW_SETTING)
        hide = ctx.principal.address("x") is None
        reader = engine.Reader.of(ctx.allowed_groups, ctx.rt.features.enabled)  # S2-15
        try:
            page = await engine.evaluate(
                session,
                view=view,
                binding_ids=bids,
                req=req,
                max_rows=max_rows,
                hide_addresses=hide,
                reader=reader,
            )
        except engine.ViewRequestError:  # a stale page request: the first page, own sort
            page = await engine.evaluate(
                session,
                view=view,
                binding_ids=bids,
                req=engine.PageRequest(limit=req.limit),
                max_rows=max_rows,
                hide_addresses=hide,
                reader=reader,
            )
    return page, view, bids, single


async def view_table(ctx: WidgetCtx, w: dict[str, Any]) -> dict[str, Any]:
    """A view table: the `ViewPage` (api.md § Batch data `table`)."""
    bind = w["bind"]["view"]
    opts = w["options"]
    page_req = ctx.page or {}
    sort = page_req.get("sort") or None
    if sort is None and opts.get("sort") != SELECTOR_TABLE_SORT:
        sort = opts.get("sort")
    req = engine.PageRequest(
        cursor=page_req.get("cursor"),
        limit=int(opts.get("page_size") or engine.LIMIT_DEFAULT),
        sort=(sort or {}).get("col"),
        dir=(sort or {}).get("dir") if sort else None,
        q=page_req.get("q") or "",
    )
    page, view, bids, single = await evaluate_view(ctx, bind, req)
    data = {
        "binding_id": single,
        "template": bind["template"],
        "view": view["id"],
        "title": view["title"],
        **page.as_dict(),
    }
    wanted = opts.get("columns")
    if wanted and wanted != SELECTOR_TABLE_COLUMNS:  # the widget's choice of the view's columns
        chosen = [c for c in data["columns"] if c["field"] in wanted]
        if chosen:
            data["columns"] = chosen
            keep = {c["field"] for c in chosen}
            data["rows"] = [
                {
                    **r,
                    "cells": {k: v for k, v in r["cells"].items() if k in keep},
                    "cell_status": {k: v for k, v in r["cell_status"].items() if k in keep},
                    "cell_forecast": {
                        k: v for k, v in (r.get("cell_forecast") or {}).items() if k in keep
                    },
                }
                for r in data["rows"]
            ]
    return result(
        "ok",
        data=data,
        sensor_ids=page.sensor_ids,
        binding_ids=bids,
        truncated=page.capped,
    )


async def _labels_and_sensors(ctx: WidgetCtx, ids: list[int]) -> dict[int, tuple[str, int, Any]]:
    """instance id -> (label, sensor id, the sensor row) for the status widgets (one read)."""
    if not ids:
        return {}
    async with ctx.session() as session:
        rows = await session.execute(
            text(
                "SELECT i.id, i.label, s.id AS sensor_id, s.status_message, "
                "s.last_status_change_at, s.ack_at IS NOT NULL AS acked "
                "FROM infra_instances i JOIN sensors s ON s.id = i.sensor_id "
                "WHERE i.id = ANY(:ids)"
            ),
            {"ids": ids},
        )
        return {r.id: (r.label, r.sensor_id, r) for r in rows}


def _device(ctx: WidgetCtx, did: int) -> tuple[str | None, str | None]:
    d = ctx.inv.devices.get(did)
    if d is None:
        return None, None
    g = ctx.inv.groups.get(d["group_id"], {})
    return d["name"], g.get("name")


async def view_status_grid(ctx: WidgetCtx, w: dict[str, Any]) -> dict[str, Any]:
    """A status grid over a view: one item per row with an instance sensor (`of: sensors`, the
    item id is the sensor id, its name the instance label). Rows without a sensor carry no
    status and are not items."""
    bind = w["bind"]["view"]
    cap = ctx.limits["dashboards_max_selector_items"]
    page, _view, bids, _single = await evaluate_view(
        ctx, bind, engine.PageRequest(limit=cap, sort="label", dir="asc")
    )
    rows = [r for r in page.rows if r["status"] is not None]
    meta = await _labels_and_sensors(ctx, [r["instance_id"] for r in rows])
    items = []
    for r in rows:
        m = meta.get(r["instance_id"])
        if m is None:
            continue
        dname, gname = _device(ctx, r["device_id"])
        items.append(
            {
                "id": m[1],
                "name": m[0],
                "status": r["status"],
                "counts": None,
                "device_id": r["device_id"],
                "device_name": dname,
                "group_name": gname,
                "acknowledged": bool(m[2].acked),
            }
        )
    groups = None
    group_by = w["options"]["group_by"]
    if group_by != "none":
        buckets: dict[str, dict[str, Any]] = {}
        for it in items:
            if group_by == "device":
                key, name = f"d{it['device_id']}", it["device_name"]
            else:
                did = it["device_id"]
                gid = ctx.inv.devices.get(did, {}).get("group_id")
                key, name = f"g{gid}", it["group_name"]
            buckets.setdefault(key, {"key": key, "name": name, "item_ids": []})["item_ids"].append(
                it["id"]
            )
        groups = sorted(buckets.values(), key=lambda b: ((b["name"] or "").lower(), b["key"]))
    return result(
        "ok",
        data={
            "of": "sensors",
            "items": items,
            "groups": groups,
            "total": len(items),
            "shown": len(items),
        },
        sensor_ids=[it["id"] for it in items],
        binding_ids=bids,
        truncated=page.capped or page.total > cap,
    )


async def view_status_list(ctx: WidgetCtx, w: dict[str, Any]) -> dict[str, Any]:
    """A status list over a view (as `view_status_grid`; problems first, then longest in
    state, or by name / most recent change as the widget's `sort`)."""
    bind = w["bind"]["view"]
    opts = w["options"]
    cap = ctx.limits["dashboards_max_selector_items"]
    page, _view, bids, _single = await evaluate_view(
        ctx, bind, engine.PageRequest(limit=cap, sort="status", dir="desc")
    )
    rows = [r for r in page.rows if r["status"] is not None]
    meta = await _labels_and_sensors(ctx, [r["instance_id"] for r in rows])
    out = []
    for r in rows:
        m = meta.get(r["instance_id"])
        if m is None:
            continue
        if not opts["include_acknowledged"] and m[2].acked:
            continue
        dname, gname = _device(ctx, r["device_id"])
        out.append(
            {
                "id": m[1],
                "name": m[0],
                "status": r["status"],
                "message": m[2].status_message,
                **status_codes.field("message_code", code_of(m[2].status_message)),  # [1.11 F]
                "since": r["since"],
                "_since": m[2].last_status_change_at,
                "acknowledged": bool(m[2].acked),
                "device_id": r["device_id"],
                "device_name": dname,
                "group_name": gname,
            }
        )

    def ts(x: Mapping[str, Any]) -> float:
        return x["_since"].timestamp() if x["_since"] is not None else 0.0

    if opts["sort"] == "name":
        out.sort(key=lambda x: (x["name"].lower(), x["id"]))
    elif opts["sort"] == "since":
        out.sort(key=lambda x: (x["_since"] is None, -ts(x), x["id"]))
    else:
        out.sort(
            key=lambda x: (PROBLEM_ORDER.get(x["status"], 9), x["_since"] is None, ts(x), x["id"])
        )
    # [dash-D1] the problems count and `show` (absent = "all"); every candidate is a dependency
    sensor_ids = [x["id"] for x in out]
    problems = sum(1 for x in out if x["status"] in PROBLEMS)
    if opts.get("show", "all") == "problems":
        out = [x for x in out if x["status"] in PROBLEMS]
    total = len(out)
    out = out[: opts["limit"]]
    for x in out:
        x.pop("_since")
    return result(
        "ok",
        data={"of": "sensors", "rows": out, "total": total, "problems": problems},
        sensor_ids=sensor_ids,
        binding_ids=bids,
        truncated=page.capped or page.total > cap,
    )


# ---------------------------------------------------------------- template sensors
def _template_bindings(ctx: WidgetCtx, bind: Mapping[str, Any]) -> set[int]:
    """The visible bindings of a `template_sensor`'s template in its scope; raises
    WidgetProblem (feature off, unset / invisible scope, `device_of` not bound)."""
    problem = _feature_problem(ctx, bind["template"])
    if problem is not None:
        raise WidgetProblem(problem)
    scope = ctx.scope(bind["scope"])
    assert scope is not None
    if scope[0] == "binding":
        b = ctx.infra.bindings.get(scope[1]) if ctx.infra is not None else None
        if b is None or b[1] != bind["template"]:
            raise WidgetProblem(not_found())
    bids = set(target_bindings(ctx, bind["template"], scope))
    if not bids and "device_of" in (bind.get("scope") or {}):
        # [infra-S3] S3-12: a companion template not bound on that device (no new widget state)
        raise WidgetProblem(result("unavailable", reason="not_bound", detail=bind["template"]))
    return bids


def template_sensor_ids(ctx: WidgetCtx, bind: Mapping[str, Any]) -> tuple[list[int], list[int]]:
    """(the visible sensors of `template_sensor` in its scope — ordered by device name, then
    sensor id —, the bindings they come from); raises WidgetProblem."""
    bids = _template_bindings(ctx, bind)
    idx = ctx.infra
    assert idx is not None
    found = [
        sid
        for sid, (tid, bid, key) in idx.sensors.items()
        if tid == bind["template"]
        and bid in bids
        and key == bind["sensor"]
        and sid in ctx.inv.sensors
        and ctx.principal.sees_sensor(ctx.inv, sid, ctx.allowed_groups)
    ]
    if not found:
        raise WidgetProblem(not_found())

    def order(sid: int) -> tuple[str, int]:
        d = ctx.inv.devices.get(ctx.inv.sensors[sid]["device_id"], {})
        return ((d.get("name") or "").lower(), sid)

    found.sort(key=order)
    return found, sorted(bids)


# ---------------------------------------------------------------- [infra-S3] S3-14 for_each copies
# `copy_order: "status"`: worst first (api.md: down, warning, unknown, paused, up)
COPY_STATUS_ORDER = {"down": 0, "unreachable": 1, "warning": 2, "unknown": 3, "paused": 4, "up": 5}


def is_for_each(ctx: WidgetCtx, template: str, sensor: str) -> bool:
    """Whether `sensor` is a `for_each` sensor of `template` (the registry's template; a
    template no longer installed: whether a copy of that base id exists)."""
    from netmon.templates import registry

    t = registry.current().service_by_id.get(template)
    if t is not None:
        return any(s.get("id") == sensor and s.get("for_each") for s in t.get("sensors") or [])
    idx = ctx.infra
    return idx is not None and any(
        base == sensor and idx.sensors[sid][0] == template
        for sid, (base, _i, _p) in idx.copies.items()
    )


@dataclass
class Copies:
    """The copies of a `template_sensor` in its scope, visible to the principal, in
    `copy_order`; `item_ids` holds the copy's item id (None for a sensor that is not a copy)."""

    for_each: bool
    sensor_ids: list[int]
    item_ids: dict[int, str | None]
    binding_ids: list[int]


def _item_keys(template: str) -> dict[str, str]:
    """param key -> item_key of the template's list-of-objects params (default `id`)."""
    from netmon.templates import registry

    t = registry.current().service_by_id.get(template) or {}
    return {
        p["key"]: p.get("item_key") or "id"
        for p in t.get("params") or []
        if isinstance(p, Mapping) and p.get("type") == "object_list"
    }


def template_copies(ctx: WidgetCtx, bind: Mapping[str, Any], copy_order: str | None) -> Copies:
    """Every copy of a `template_sensor` (api.md § [infra-S3] "template_sensor over all copies"):
    binding sensors whose base key is the sensor id, of the template's bindings in the scope,
    visible to the principal (`device_of`: that device's bindings only); detached sensors
    (`binding_id` null) are never copies. A sensor that is not `for_each` gives its sensors in
    the scope (not found when none); a `for_each` sensor with no copy gives an empty list.
    Order `item` (default): the item's position in its binding's list parameter, then device
    name, then sensor id; `status`: worst first, then as `item`. No statement: the InfraIndex
    and the inventory only. Raises WidgetProblem."""
    bids = _template_bindings(ctx, bind)
    idx = ctx.infra
    assert idx is not None
    template, sensor = bind["template"], bind["sensor"]
    for_each = is_for_each(ctx, template, sensor)
    found: list[int] = []
    items: dict[int, str | None] = {}
    for sid, (tid, bid, key) in idx.sensors.items():
        if tid != template or bid is None or bid not in bids:
            continue
        copy = idx.copies.get(sid)
        if for_each:
            if copy is None or copy[0] != sensor:
                continue
        elif key != sensor:
            continue
        if sid not in ctx.inv.sensors or not ctx.principal.sees_sensor(
            ctx.inv, sid, ctx.allowed_groups
        ):
            continue
        found.append(sid)
        items[sid] = copy[1] if (for_each and copy is not None) else None
    if not found and not for_each:
        raise WidgetProblem(not_found())
    item_keys = _item_keys(template)
    positions: dict[tuple[int, str], dict[str, int]] = {}

    def position(sid: int) -> int:
        copy = idx.copies.get(sid) if for_each else None
        if copy is None:
            return 0
        bid = idx.sensors[sid][1]
        assert bid is not None
        pk = (bid, copy[2])
        if pk not in positions:
            ik = item_keys.get(copy[2], "id")
            lst = (idx.lists.get(bid) or {}).get(copy[2]) or []
            positions[pk] = {str(it.get(ik)): i for i, it in enumerate(lst) if it.get(ik)}
        return positions[pk].get(copy[1], 1 << 30)  # an item no longer listed: last

    def by_item(sid: int) -> tuple[int, str, int]:
        d = ctx.inv.devices.get(ctx.inv.sensors[sid]["device_id"], {})
        return (position(sid), (d.get("name") or "").lower(), sid)

    if copy_order == "status":
        found.sort(
            key=lambda sid: (
                COPY_STATUS_ORDER.get(ctx.inv.sensors[sid]["status"], 9),
                *by_item(sid),
            )
        )
    else:
        found.sort(key=by_item)
    return Copies(for_each, found, items, sorted(bids))
