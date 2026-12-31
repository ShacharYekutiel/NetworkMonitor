"""[dash-D1] Selector `table` widget (api.md § Batch data, payload `table`; data-model § Options
`table`).

Rows are the selector's items (sensors, devices or groups) with the columns the widget chose,
filtered by the page request's `q` (case-insensitive, on name / device / group), sorted by the
page request's `sort` or the widget's `options.sort`, capped at `dashboards_max_selector_items`
(`truncated`), and paged by **keyset cursors**: a cursor holds the sort key of the row it
follows / precedes, so a page stays stable when rows are added or removed elsewhere. A cursor
made for another sort or filter is ignored (first page). On a kiosk without `show_addresses`
the `address` column is null and sorting by it falls back to the name.
"""

from __future__ import annotations

import base64
import binascii
import bisect
import json
from functools import total_ordering
from typing import Any

from sqlalchemy import text

from netmon.services import status_codes
from netmon.services.status_codes import code_of
from netmon.dashboards.data.engine import WidgetCtx, result
from netmon.dashboards.data.selector import PROBLEM_ORDER, Item, _cap, resolve
from netmon.services.serialize import iso

COLUMNS = ("name", "device", "group", "type", "status", "value", "since", "message", "address")


# ---------------------------------------------------------------- channel values (shared)
async def channel_values(
    ctx: WidgetCtx, sensor_ids: list[int], channel: str | None
) -> dict[int, tuple[str, float | None, str]]:
    """sensor id -> (channel key, last value, unit) of `channel` (None: the sensor type's
    primary channel, else the sensor's first channel); sensors without it are absent."""
    from netmon.poller.sensor_types import SENSOR_TYPES

    if not sensor_ids:
        return {}
    async with ctx.session() as session:
        rows = (
            await session.execute(
                text(
                    "SELECT sensor_id, key, unit, last_value FROM sensor_channels "
                    "WHERE sensor_id = ANY(:ids) ORDER BY sensor_id, id"
                ),
                {"ids": sensor_ids},
            )
        ).all()
    by_sensor: dict[int, list[Any]] = {}
    for r in rows:
        by_sensor.setdefault(r.sensor_id, []).append(r)
    out: dict[int, tuple[str, float | None, str]] = {}
    for sid, chans in by_sensor.items():
        key = channel
        if key is None:
            s = ctx.inv.sensors.get(sid)
            tdef = SENSOR_TYPES.get(s["type"]) if s is not None else None
            key = tdef.primary_channel if tdef is not None else None
            if key not in {c.key for c in chans}:
                key = chans[0].key
        ch = next((c for c in chans if c.key == key), None)
        if ch is not None:
            out[sid] = (ch.key, ch.last_value, ch.unit)
    return out


# ---------------------------------------------------------------- sort keys and cursors
@total_ordering
class _Desc:
    """Reverses the order of a value (descending sort inside an ascending key)."""

    __slots__ = ("v",)

    def __init__(self, v: Any) -> None:
        self.v = v

    def __eq__(self, other: object) -> bool:
        return isinstance(other, _Desc) and self.v == other.v

    def __lt__(self, other: _Desc) -> bool:
        return bool(self.v > other.v)

    def __hash__(self) -> int:
        return hash(self.v)


def _raw(row: dict[str, Any], col: str, ctx: WidgetCtx, since_ts: dict[int, float]) -> Any:
    """The JSON-safe sort value of a row for `col` (None sorts last in both directions)."""
    if col == "status":
        return 5 - PROBLEM_ORDER.get(row["status"], 5)  # down highest: "desc" = problems first
    if col == "value":
        return row["value"]["value"] if row["value"] is not None else None
    if col == "since":
        return since_ts.get(row["id"])
    if col == "address" and row["address"] is None:
        return None
    field = {"device": "device_name", "group": "group_name"}.get(col, col)
    v = row.get(field)
    return v.lower() if isinstance(v, str) else v


def _key(raw: Any, rid: int, desc: bool) -> tuple[Any, ...]:
    if raw is None:
        return (1, 0, rid)
    return (0, _Desc(raw) if desc else raw, rid)


def _encode(direction: str, raw: Any, rid: int, sort: tuple[str, str], q: str) -> str:
    doc = {"d": direction, "k": [raw, rid], "s": list(sort), "q": q}
    return base64.urlsafe_b64encode(json.dumps(doc, separators=(",", ":")).encode()).decode()


def _decode(cursor: str | None, sort: tuple[str, str], q: str) -> tuple[str, Any, int] | None:
    if not cursor:
        return None
    try:
        doc = json.loads(base64.urlsafe_b64decode(cursor.encode()))
        if doc["s"] != list(sort) or doc["q"] != q or doc["d"] not in ("n", "p"):
            return None
        raw, rid = doc["k"]
        if not isinstance(rid, int):
            return None
        return doc["d"], raw, rid
    except (ValueError, KeyError, TypeError, binascii.Error):
        return None  # a cursor of another shape: the first page


# ---------------------------------------------------------------- the widget
def _row(ctx: WidgetCtx, i: Item, detail: dict[int, Any], values: dict[int, Any]) -> dict[str, Any]:
    inv = ctx.inv
    host = None
    rtype = None
    if i.kind == "sensors":
        rtype = inv.sensors[i.id]["type"]
        host = inv.devices[i.device_id]["host"] if i.device_id in inv.devices else None
    elif i.kind == "devices":
        host = inv.devices[i.id]["host"]
    d = detail.get(i.id)
    v = values.get(i.id)
    return {
        "id": i.id,
        "name": i.name,
        "device_id": i.device_id,
        "device_name": i.device_name,
        "group_name": i.group_name,
        "type": rtype,
        "status": i.status,
        "value": {"channel": v[0], "value": v[1], "unit": v[2]} if v is not None else None,
        "since": iso(d.last_status_change_at) if d is not None else None,
        "message": d.status_message if d is not None else None,
        **status_codes.field(  # [1.11 F]
            "message_code", code_of(d.status_message if d is not None else None, rtype)
        ),
        "address": ctx.principal.address(host) if host is not None else None,
    }


async def table_widget(ctx: WidgetCtx, w: dict[str, Any]) -> dict[str, Any]:
    if "template_sensor" in (w["bind"] or {}):  # [infra-S3] S3-14
        from netmon.dashboards.data import copies

        return await copies.table(ctx, w)
    if "view" in (w["bind"] or {}):  # a view table ([infra-F0] F0-06): the ViewPage
        from netmon.infra.views.widgets import view_table

        return await view_table(ctx, w)
    sel = w["bind"]["selector"]
    opts = w["options"]
    page = ctx.page or {}
    items, outside = resolve(ctx, sel)
    q = (page.get("q") or "").strip()
    if q:
        ql = q.lower()
        items = [
            i
            for i in items
            if any(ql in (s or "").lower() for s in (i.name, i.device_name, i.group_name))
        ]
    total = len(items)
    detail: dict[int, Any] = {}
    values: dict[int, Any] = {}
    if sel["of"] == "sensors" and items:
        ids = [i.id for i in items]
        async with ctx.session() as session:
            rows = await session.execute(
                text(
                    "SELECT id, status_message, last_status_change_at FROM sensors "
                    "WHERE id = ANY(:ids)"
                ),
                {"ids": ids},
            )
            detail = {r.id: r for r in rows}
        values = await channel_values(ctx, ids, sel["channel"])
    rows_all = [_row(ctx, i, detail, values) for i in items]
    since_ts = {
        k: r.last_status_change_at.timestamp()
        for k, r in detail.items()
        if r.last_status_change_at is not None
    }
    # the sort: the page request's, else the widget's; an unknown column -> the widget's
    want = page.get("sort") or opts["sort"]
    if want["col"] not in COLUMNS:
        want = opts["sort"]
    col, direction = want["col"], want["dir"]
    if col == "address" and ctx.principal.address("x") is None:
        col = "name"
    desc = direction == "desc"
    raws = [_raw(r, col, ctx, since_ts) for r in rows_all]
    keyed = sorted(zip(raws, rows_all, strict=True), key=lambda t: _key(t[0], t[1]["id"], desc))
    rows_sorted = [r for _, r in keyed]
    keys = [_key(raw, r["id"], desc) for raw, r in keyed]
    # cap (the first N in the widget's order), then page
    capped, truncated = _cap(ctx, rows_sorted)  # type: ignore[arg-type]
    keys = keys[: len(capped)]
    size = opts["page_size"]
    sort_t = (col, direction)
    cur = _decode(page.get("cursor"), sort_t, q)
    if cur is None:
        start = 0
    elif cur[0] == "n":
        start = bisect.bisect_right(keys, _key(cur[1], cur[2], desc))
    else:
        start = max(0, bisect.bisect_left(keys, _key(cur[1], cur[2], desc)) - size)
    shown = capped[start : start + size]
    raw_of = {id(r): raw for raw, r in keyed}
    next_cursor = (
        _encode("n", raw_of[id(shown[-1])], shown[-1]["id"], sort_t, q)
        if shown and start + size < len(capped)
        else None
    )
    prev_cursor = (
        _encode("p", raw_of[id(shown[0])], shown[0]["id"], sort_t, q)
        if shown and start > 0
        else None
    )
    columns = list(opts["columns"])
    deps: dict[str, list[int]] = {"sensor_ids": [], "device_ids": []}
    if sel["of"] == "sensors":
        deps["sensor_ids"] = [r["id"] for r in shown]
    elif sel["of"] == "devices":
        deps["device_ids"] = [r["id"] for r in shown]
    return result(
        "ok",
        data={
            "columns": columns,
            "rows": shown,
            "total": total,
            "page_size": size,
            "next_cursor": next_cursor,
            "prev_cursor": prev_cursor,
        },
        truncated=truncated,
        outside_scope=outside,
        **deps,
    )
