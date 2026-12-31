"""[dash-D1] Selectors and the selector widgets `status_grid` and `status_list` (api.md § Batch
data "Selectors", payloads `status_grid` / `status_list`).

A selector is resolved at read time over the inventory (`services.status.load_inventory`):
`of` sensors / devices / groups, `scope` (a group = the group and all its subgroups, a device,
or a variable), `sensor_types`, `name_regex` (RE2 through `netmon.util.saferegex`, case-
insensitive, on the item name) and `status`. More than `dashboards_max_selector_items` matches
-> the first N in the widget's order and `truncated: true`. On a kiosk, matches outside the
screen's scope are counted in `outside_scope`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import text

from netmon.services import status_codes
from netmon.services.status_codes import code_of
from netmon.dashboards.data.engine import WidgetCtx, result
from netmon.services.serialize import iso

PROBLEM_ORDER = {"down": 0, "unreachable": 1, "warning": 2, "unknown": 3, "paused": 4, "up": 5}
# [dash-D1] what `status_list` counts as a problem (its `problems` count and `show: "problems"`);
# unknown / paused / up are not problems
PROBLEMS = frozenset({"down", "unreachable", "warning"})


@dataclass
class Item:
    kind: str  # sensors | devices | groups
    id: int
    name: str
    status: str
    device_id: int | None
    device_name: str | None
    group_id: int | None
    group_name: str | None
    acknowledged: bool
    counts: dict[str, int] | None


def _items(ctx: WidgetCtx, of: str) -> list[Item]:
    inv = ctx.inv
    out: list[Item] = []
    if of == "sensors":
        for sid, s in inv.sensors.items():
            d = inv.devices.get(s["device_id"])
            if d is None:
                continue
            g = inv.groups.get(d["group_id"], {})
            out.append(
                Item(
                    of,
                    sid,
                    s["name"],
                    s["status"],
                    s["device_id"],
                    d["name"],
                    d["group_id"],
                    g.get("name"),
                    bool(s["acknowledged"]),
                    None,
                )
            )
    elif of == "devices":
        for did, d in inv.devices.items():
            g = inv.groups.get(d["group_id"], {})
            out.append(
                Item(
                    of,
                    did,
                    d["name"],
                    inv.device_status[did],
                    did,
                    d["name"],
                    d["group_id"],
                    g.get("name"),
                    False,
                    dict(inv.device_counts[did]),
                )
            )
    else:
        for gid, g in inv.groups.items():
            parent = inv.groups.get(g["parent_id"]) if g["parent_id"] is not None else None
            out.append(
                Item(
                    of,
                    gid,
                    g["name"],
                    inv.group_status[gid],
                    None,
                    None,
                    g["parent_id"],
                    parent["name"] if parent else None,
                    False,
                    dict(inv.group_counts[gid]),
                )
            )
    return out


def _in_scope(ctx: WidgetCtx, item: Item, scope: tuple[str, int] | None) -> bool:
    if scope is None:
        return True
    kind, sid = scope
    inv = ctx.inv
    if kind == "binding":  # [infra-F0] F0-06
        from netmon.infra.views.widgets import in_binding_scope

        return in_binding_scope(ctx, item, sid)
    if kind == "device":
        if item.kind == "groups":
            return item.id == inv.devices[sid]["group_id"]
        return item.device_id == sid
    subtree = _subtree(ctx, sid)
    if item.kind == "groups":
        return item.id in subtree
    return item.group_id in subtree


def _subtree(ctx: WidgetCtx, gid: int) -> set[int]:
    cache = ctx.__dict__.setdefault("_subtrees", {})
    if gid not in cache:
        cache[gid] = set(ctx.inv.descendants(gid))
    return cache[gid]  # type: ignore[no-any-return]


def _visible(ctx: WidgetCtx, item: Item) -> bool:
    allowed = ctx.allowed_groups
    if allowed is None:
        return True
    if item.kind == "groups":
        return item.id in allowed
    return item.group_id in allowed


def resolve(ctx: WidgetCtx, sel: dict[str, Any]) -> tuple[list[Item], int]:
    """(matching visible items, matches outside the principal's scope)."""
    from netmon.util.saferegex import compile_safe

    scope = ctx.scope(sel["scope"])
    rx = compile_safe(sel["name_regex"], ignorecase=True) if sel["name_regex"] else None
    types = set(sel["sensor_types"])
    statuses = set(sel["status"])
    template = sel.get("template")  # [infra-F0] F0-06
    if template:
        from netmon.infra.views.widgets import matches_template
    out: list[Item] = []
    outside = 0
    for item in _items(ctx, sel["of"]):
        if types and ctx.inv.sensors[item.id]["type"] not in types:
            continue
        if statuses and item.status not in statuses:
            continue
        if sel["name_regex"] and (rx is None or not rx.search(item.name)):
            continue
        if template and not matches_template(ctx, item, template):
            continue
        if not _in_scope(ctx, item, scope):
            continue
        if not _visible(ctx, item):
            outside += 1
            continue
        out.append(item)
    return out, outside


def _cap(ctx: WidgetCtx, items: list[Item]) -> tuple[list[Item], bool]:
    cap = ctx.limits["dashboards_max_selector_items"]
    return (items[:cap], True) if len(items) > cap else (items, False)


def _deps(items: list[Item]) -> dict[str, list[int]]:
    if not items or items[0].kind == "groups":
        return {"sensor_ids": [], "device_ids": []}
    if items[0].kind == "sensors":
        return {"sensor_ids": [i.id for i in items], "device_ids": []}
    return {"sensor_ids": [], "device_ids": [i.id for i in items]}


# ---------------------------------------------------------------- status_grid
async def status_grid_widget(ctx: WidgetCtx, w: dict[str, Any]) -> dict[str, Any]:
    if "template_sensor" in w["bind"]:  # [infra-S3] S3-14 every copy of a for_each sensor
        from netmon.dashboards.data import copies

        return await copies.status_grid(ctx, w)
    if "view" in w["bind"]:  # [infra-F0] F0-06
        from netmon.infra.views.widgets import view_status_grid

        return await view_status_grid(ctx, w)
    sel = w["bind"]["selector"]
    items, outside = resolve(ctx, sel)
    total = len(items)
    items.sort(key=lambda i: (i.name.lower(), i.id))
    items, truncated = _cap(ctx, items)
    group_by = w["options"]["group_by"]
    groups = None
    if group_by != "none":
        buckets: dict[str, dict[str, Any]] = {}
        for i in items:
            if group_by == "device":
                key, name = f"d{i.device_id}", i.device_name
            else:
                key, name = f"g{i.group_id}", i.group_name
            buckets.setdefault(key, {"key": key, "name": name, "item_ids": []})["item_ids"].append(
                i.id
            )
        groups = sorted(buckets.values(), key=lambda b: ((b["name"] or "").lower(), b["key"]))
    show_counts = w["options"]["show_counts"]
    data = {
        "of": sel["of"],
        "items": [
            {
                "id": i.id,
                "name": i.name,
                "status": i.status,
                "counts": i.counts if show_counts else None,
                "device_id": i.device_id,
                "device_name": i.device_name,
                "group_name": i.group_name,
                "acknowledged": i.acknowledged,
            }
            for i in items
        ],
        "groups": groups,
        "total": total,
        "shown": len(items),
    }
    return result("ok", data=data, truncated=truncated, outside_scope=outside, **_deps(items))


# ---------------------------------------------------------------- status_list
async def status_list_widget(ctx: WidgetCtx, w: dict[str, Any]) -> dict[str, Any]:
    if "template_sensor" in w["bind"]:  # [infra-S3] S3-14
        from netmon.dashboards.data import copies

        return await copies.status_list(ctx, w)
    if "view" in w["bind"]:  # [infra-F0] F0-06
        from netmon.infra.views.widgets import view_status_list

        return await view_status_list(ctx, w)
    sel = w["bind"]["selector"]
    opts = w["options"]
    items, outside = resolve(ctx, sel)
    if not opts["include_acknowledged"]:
        items = [i for i in items if not i.acknowledged]
    # live updates: every candidate (a sensor outside the shown rows that turns into a problem
    # must make the client refetch the list)
    candidates, _ = _cap(ctx, list(items))
    deps = _deps(candidates)
    problems = sum(1 for i in items if i.status in PROBLEMS)
    if opts.get("show", "all") == "problems":  # absent = "all" (stored before the key)
        items = [i for i in items if i.status in PROBLEMS]
    total = len(items)
    detail: dict[int, Any] = {}
    if sel["of"] == "sensors" and items:
        async with ctx.session() as session:
            rows = await session.execute(
                text(
                    "SELECT id, status_message, last_status_change_at FROM sensors "
                    "WHERE id = ANY(:ids)"
                ),
                {"ids": [i.id for i in items]},
            )
            detail = {r.id: r for r in rows}

    def since(i: Item) -> Any:
        r = detail.get(i.id)
        return r.last_status_change_at if r is not None else None

    if opts["sort"] == "name":
        items.sort(key=lambda i: (i.name.lower(), i.id))
    elif opts["sort"] == "since":  # most recent change first
        items.sort(
            key=lambda i: (since(i) is None, -(since(i).timestamp() if since(i) else 0), i.id)
        )
    else:  # problems first, then longest in state
        items.sort(
            key=lambda i: (
                PROBLEM_ORDER.get(i.status, 9),
                since(i) is None,
                since(i).timestamp() if since(i) else 0,
                i.id,
            )
        )
    items, truncated = _cap(ctx, items)
    items = items[: opts["limit"]]
    rows = [
        {
            "id": i.id,
            "name": i.name,
            "status": i.status,
            "message": detail[i.id].status_message if i.id in detail else None,
            # [1.11 F] the stable code of a system message (api.md § [1.11 F] "Message codes")
            **status_codes.field(
                "message_code",
                code_of(
                    detail[i.id].status_message if i.id in detail else None,
                    (ctx.inv.sensors.get(i.id) or {}).get("type"),
                ),
            ),
            "since": iso(since(i)),
            "acknowledged": i.acknowledged,
            "device_id": i.device_id,
            "device_name": i.device_name,
            "group_name": i.group_name,
        }
        for i in items
    ]
    return result(
        "ok",
        data={"of": sel["of"], "rows": rows, "total": total, "problems": problems},
        truncated=truncated,
        outside_scope=outside,
        **deps,
    )
