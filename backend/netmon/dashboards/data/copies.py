"""[infra-S3] S3-14 widgets over every copy of a `for_each` sensor (api.md § [infra-S3] "D1
binding `template_sensor` over all copies of a `for_each` sensor").

A `template_sensor` binding on `status_grid`, `status_list`, `table` or `chart` (and `value`
with `options.aggregate`) evaluates over the copies of `netmon.infra.views.widgets.
template_copies` (scope, visibility, `device_of`, detached sensors left out, `copy_order`).
Rows keep each widget's existing row type plus `item_id` on copy rows; a `for_each` sensor
without copies answers `ok` with an empty payload and `data.empty_reason: "no_items"`.

Statements: the copies come from the call's InfraIndex and the inventory; a widget adds the
same fixed statements as its selector form (status / message, channel values), each over all
the copies at once — never one per copy.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import text

from netmon.services import status_codes
from netmon.services.status_codes import code_of
from netmon.dashboards.data.engine import WidgetCtx, result
from netmon.dashboards.data.selector import PROBLEMS
from netmon.services.serialize import iso

NO_ITEMS = "no_items"
TABLE_COLUMNS = ["name", "status", "value", "since"]
AGGREGATES = ("sum", "max", "min", "count_not_up")


def _copies(ctx: WidgetCtx, w: dict[str, Any]) -> Any:
    from netmon.infra.views.widgets import template_copies

    opts = w.get("options") or {}
    return template_copies(ctx, w["bind"]["template_sensor"], opts.get("copy_order"))


def _cap(ctx: WidgetCtx, sids: list[int]) -> tuple[list[int], bool]:
    cap = ctx.limits["dashboards_max_selector_items"]
    return (sids[:cap], True) if len(sids) > cap else (sids, False)


def _empty(data: dict[str, Any], copies: Any) -> dict[str, Any]:
    if copies.for_each and not copies.sensor_ids:
        data["empty_reason"] = NO_ITEMS
    return data


def _base(ctx: WidgetCtx, sid: int, item_id: str | None) -> dict[str, Any]:
    s = ctx.inv.sensors[sid]
    d = ctx.inv.devices.get(s["device_id"], {})
    g = ctx.inv.groups.get(d.get("group_id"), {})
    out = {
        "id": sid,
        "name": s["name"],
        "status": s["status"],
        "device_id": s["device_id"],
        "device_name": d.get("name"),
        "group_name": g.get("name"),
        "acknowledged": bool(s["acknowledged"]),
    }
    if item_id is not None:
        out["item_id"] = item_id
    return out


async def _detail(ctx: WidgetCtx, sids: list[int]) -> dict[int, Any]:
    if not sids:
        return {}
    async with ctx.session() as session:
        rows = await session.execute(
            text(
                "SELECT id, status_message, last_status_change_at FROM sensors WHERE id = ANY(:ids)"
            ),
            {"ids": sids},
        )
        return {r.id: r for r in rows}


# ---------------------------------------------------------------- status_grid
async def status_grid(ctx: WidgetCtx, w: dict[str, Any]) -> dict[str, Any]:
    copies = _copies(ctx, w)
    shown, truncated = _cap(ctx, copies.sensor_ids)
    items = []
    for sid in shown:
        it = _base(ctx, sid, copies.item_ids.get(sid))
        items.append({**it, "counts": None})
    groups = None
    group_by = w["options"].get("group_by", "none")
    if group_by != "none":
        buckets: dict[str, dict[str, Any]] = {}
        for it in items:
            if group_by == "device":
                key, name = f"d{it['device_id']}", it["device_name"]
            else:
                gid = ctx.inv.devices.get(it["device_id"], {}).get("group_id")
                key, name = f"g{gid}", it["group_name"]
            buckets.setdefault(key, {"key": key, "name": name, "item_ids": []})["item_ids"].append(
                it["id"]
            )
        groups = sorted(buckets.values(), key=lambda b: ((b["name"] or "").lower(), b["key"]))
    data = {
        "of": "sensors",
        "items": items,
        "groups": groups,
        "total": len(copies.sensor_ids),
        "shown": len(items),
    }
    return result(
        "ok",
        data=_empty(data, copies),
        sensor_ids=shown,
        binding_ids=copies.binding_ids,
        truncated=truncated,
    )


# ---------------------------------------------------------------- status_list
async def status_list(ctx: WidgetCtx, w: dict[str, Any]) -> dict[str, Any]:
    """The rows in `copy_order` (the list's own `sort` orders selector rows only)."""
    opts = w["options"]
    copies = _copies(ctx, w)
    sids = list(copies.sensor_ids)
    if not opts.get("include_acknowledged", True):
        sids = [sid for sid in sids if not ctx.inv.sensors[sid]["acknowledged"]]
    candidates, truncated = _cap(ctx, sids)  # every candidate is a dependency
    problems = sum(1 for sid in sids if ctx.inv.sensors[sid]["status"] in PROBLEMS)
    if opts.get("show", "all") == "problems":
        sids = [sid for sid in sids if ctx.inv.sensors[sid]["status"] in PROBLEMS]
    total = len(sids)
    shown = _cap(ctx, sids)[0][: opts.get("limit", 50)]
    detail = await _detail(ctx, shown)
    rows = []
    for sid in shown:
        r = detail.get(sid)
        rows.append(
            {
                **_base(ctx, sid, copies.item_ids.get(sid)),
                "message": r.status_message if r is not None else None,
                **status_codes.field(  # [1.11 F]
                    "message_code",
                    code_of(
                        r.status_message if r is not None else None,
                        (ctx.inv.sensors.get(sid) or {}).get("type"),
                    ),
                ),
                "since": iso(r.last_status_change_at) if r is not None else None,
            }
        )
    data = {"of": "sensors", "rows": rows, "total": total, "problems": problems}
    return result(
        "ok",
        data=_empty(data, copies),
        sensor_ids=candidates,
        binding_ids=copies.binding_ids,
        truncated=truncated,
    )


# ---------------------------------------------------------------- table
async def table(ctx: WidgetCtx, w: dict[str, Any]) -> dict[str, Any]:
    """The selector-table payload with the fixed columns name / status / value / since, in
    `copy_order` unless sorted by one of them (the page request's sort, else a widget sort
    other than the default), keyset-paged as the selector table."""
    from netmon.dashboards.data import table as tbl
    from netmon.infra.views.widgets import SELECTOR_TABLE_SORT

    opts = w["options"]
    page = ctx.page or {}
    copies = _copies(ctx, w)
    sids = list(copies.sensor_ids)
    q = (page.get("q") or "").strip()
    if q:
        ql = q.lower()
        sids = [
            sid
            for sid in sids
            if ql in (ctx.inv.sensors[sid]["name"] or "").lower()
            or ql
            in (
                ctx.inv.devices.get(ctx.inv.sensors[sid]["device_id"], {}).get("name") or ""
            ).lower()
        ]
    total = len(sids)
    detail = await _detail(ctx, sids)
    values = await tbl.channel_values(ctx, sids, w["bind"]["template_sensor"]["channel"])
    rows_all = []
    for sid in sids:
        r = detail.get(sid)
        v = values.get(sid)
        row = _base(ctx, sid, copies.item_ids.get(sid))
        host = ctx.inv.devices.get(row["device_id"], {}).get("host")
        rows_all.append(
            {
                **row,
                "type": ctx.inv.sensors[sid]["type"],
                "value": {"channel": v[0], "value": v[1], "unit": v[2]} if v else None,
                "since": iso(r.last_status_change_at) if r is not None else None,
                "message": r.status_message if r is not None else None,
                **status_codes.field(  # [1.11 F]
                    "message_code",
                    code_of(
                        r.status_message if r is not None else None, ctx.inv.sensors[sid]["type"]
                    ),
                ),
                "address": ctx.principal.address(host) if host is not None else None,
            }
        )
    since_ts = {
        k: r.last_status_change_at.timestamp()
        for k, r in detail.items()
        if r.last_status_change_at is not None
    }
    want = page.get("sort") or None
    if want is None and opts.get("sort") and opts["sort"] != SELECTOR_TABLE_SORT:
        want = opts["sort"]
    if want is not None and want.get("col") in TABLE_COLUMNS:
        col, direction = want["col"], want.get("dir") or "asc"
        desc = direction == "desc"
        raws = [tbl._raw(r, col, ctx, since_ts) for r in rows_all]  # noqa: SLF001
    else:  # the copy order: a row's position
        col, direction = "copy", opts.get("copy_order") or "item"
        desc = False
        raws = list(range(len(rows_all)))
    keyed = sorted(
        zip(raws, rows_all, strict=True),
        key=lambda t: tbl._key(t[0], t[1]["id"], desc),  # noqa: SLF001
    )
    shown, truncated, next_cursor, prev_cursor = _page(ctx, keyed, (col, direction), q, desc, opts)
    data = {
        "columns": list(TABLE_COLUMNS),
        "rows": shown,
        "total": total,
        "page_size": opts.get("page_size", 25),
        "next_cursor": next_cursor,
        "prev_cursor": prev_cursor,
    }
    return result(
        "ok",
        data=_empty(data, copies),
        sensor_ids=[r["id"] for r in shown],
        binding_ids=copies.binding_ids,
        truncated=truncated,
    )


def _page(
    ctx: WidgetCtx,
    keyed: list[tuple[Any, dict[str, Any]]],
    sort_t: tuple[str, str],
    q: str,
    desc: bool,
    opts: dict[str, Any],
) -> tuple[list[dict[str, Any]], bool, str | None, str | None]:
    """Cap, then one keyset page (the selector table's cursors)."""
    import bisect

    from netmon.dashboards.data import table as tbl

    cap = ctx.limits["dashboards_max_selector_items"]
    truncated = len(keyed) > cap
    keyed = keyed[:cap]
    keys = [tbl._key(raw, r["id"], desc) for raw, r in keyed]  # noqa: SLF001
    size = opts.get("page_size", 25)
    cur = tbl._decode((ctx.page or {}).get("cursor"), sort_t, q)  # noqa: SLF001
    if cur is None:
        start = 0
    elif cur[0] == "n":
        start = bisect.bisect_right(keys, tbl._key(cur[1], cur[2], desc))  # noqa: SLF001
    else:
        start = max(0, bisect.bisect_left(keys, tbl._key(cur[1], cur[2], desc)) - size)  # noqa: SLF001
    part = keyed[start : start + size]
    nxt = (
        tbl._encode("n", part[-1][0], part[-1][1]["id"], sort_t, q)  # noqa: SLF001
        if part and start + size < len(keyed)
        else None
    )
    prev = (
        tbl._encode("p", part[0][0], part[0][1]["id"], sort_t, q)  # noqa: SLF001
        if part and start > 0
        else None
    )
    return [r for _, r in part], truncated, nxt, prev


# ---------------------------------------------------------------- chart
def chart_copies(ctx: WidgetCtx, w: dict[str, Any]) -> tuple[Any, list[int], bool, int]:
    """(copies, the charted sensor ids — up to `top` in `copy_order` —, truncated, total)."""
    copies = _copies(ctx, w)
    top = w["options"].get("top") or ctx.limits["dashboards_max_chart_series"]
    sids = copies.sensor_ids
    return copies, sids[:top], len(sids) > top, len(sids)


def empty_chart(w: dict[str, Any], copies: Any, ctx: WidgetCtx) -> dict[str, Any]:
    from datetime import timedelta

    from netmon.dashboards.data.chart import RANGES_S

    span = RANGES_S[w["options"]["range"]]
    data = {
        "range": w["options"]["range"],
        "from": iso(ctx.now - timedelta(seconds=span)),
        "to": iso(ctx.now),
        "series": [],
        "total": 0,
    }
    return result("ok", data=_empty(data, copies), binding_ids=copies.binding_ids)


# ---------------------------------------------------------------- value + aggregate
async def value_aggregate(ctx: WidgetCtx, w: dict[str, Any]) -> dict[str, Any]:
    """The existing `value` payload with `sensor: null`, `sparkline: null`, the aggregate as
    `channel.value`, the worst copy status as `channel.status`, no thresholds, and
    `aggregate: {op, copies, items_without_value}`."""
    from netmon.dashboards.data import table as tbl

    op = w["options"]["aggregate"]
    ts = w["bind"]["template_sensor"]
    copies = _copies(ctx, w)
    sids = copies.sensor_ids
    values = await tbl.channel_values(ctx, sids, ts["channel"])
    nums = [values[sid][1] for sid in sids if sid in values and values[sid][1] is not None]
    without = len(sids) - len(nums)
    statuses = [ctx.inv.sensors[sid]["status"] for sid in sids]
    agg: float | int | None
    if not sids:
        agg = None
    elif op == "count_not_up":
        agg = sum(1 for st in statuses if st != "up")
    elif not nums:
        agg = None
    elif op == "sum":
        agg = sum(nums)
    elif op == "max":
        agg = max(nums)
    else:
        agg = min(nums)
    from netmon.infra.views.widgets import COPY_STATUS_ORDER

    worst = min(statuses, key=lambda st: COPY_STATUS_ORDER.get(st, 9)) if statuses else None
    first = next((values[sid] for sid in sids if sid in values), None)
    key = ts["channel"] or (first[0] if first else None)
    unit = "" if op == "count_not_up" else (first[2] if first else "")
    channel = {
        "key": key,
        "name": key,
        "unit": unit,
        "value": agg,
        "status": worst,
        "warning_min": None,
        "warning_max": None,
        "down_min": None,
        "down_max": None,
    }
    data = {
        "sensor": None,
        "channel": channel,
        "sparkline": None,
        "aggregate": {"op": op, "copies": len(sids), "items_without_value": without},
    }
    return result("ok", data=_empty(data, copies), sensor_ids=sids, binding_ids=copies.binding_ids)
