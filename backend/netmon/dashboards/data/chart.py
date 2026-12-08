"""[dash-D1] `chart` widget (api.md § Batch data, payload `chart`; data-model § Options `chart`).

Series come from a `series` binding (fixed sensors / channels) or from a selector of sensors
(the `options.top` sensors by the current value of `selector.channel`, in `options.order`).
History is read with the sensor history endpoint's own bucketing (`services.history`:
`time_bucket` / `date_bin` over `measurements`, bucket width by range); the bucket is widened
when needed so a series never has more than `dashboards_chart_max_points` points.
`downsampled` is true when a point averages more than one measurement.
"""

from __future__ import annotations

import math
from datetime import timedelta
from typing import Any

from sqlalchemy import text

from netmon.dashboards.data.engine import WidgetCtx, misconfigured, not_found, result
from netmon.dashboards.data.selector import resolve
from netmon.dashboards.data.table import channel_values
from netmon.services.history import bucket_expr, bucket_for_span
from netmon.services.serialize import iso

RANGES_S = {
    "1h": 3600,
    "6h": 6 * 3600,
    "24h": 86400,
    "7d": 7 * 86400,
    "30d": 30 * 86400,
    "90d": 90 * 86400,
}


def bucket_seconds(span_s: int, max_points: int) -> int:
    """The history endpoint's bucket for the span, widened so that the span holds at most
    `max_points` buckets (a bucket boundary inside the span adds one)."""
    base = bucket_for_span(span_s)
    need = math.ceil(span_s / max(1, max_points - 1))
    return max(base, need)


async def _series_of_selector(
    ctx: WidgetCtx, sel: dict[str, Any], top: int, order: str
) -> tuple[list[tuple[int, str]], bool, int]:
    items, outside = resolve(ctx, sel)
    cap = ctx.limits["dashboards_max_selector_items"]
    truncated = len(items) > cap
    items = items[:cap]
    vals = await channel_values(ctx, [i.id for i in items], sel["channel"])
    ranked = [(sid, v) for sid, v in vals.items() if v[1] is not None]
    ranked.sort(key=lambda t: (-t[1][1] if order == "desc" else t[1][1], t[0]))
    return [(sid, v[0]) for sid, v in ranked[:top]], truncated, outside


async def chart_widget(ctx: WidgetCtx, w: dict[str, Any]) -> dict[str, Any]:
    bind = w["bind"]
    opts = w["options"]
    truncated, outside = False, 0
    copies: Any = None  # [infra-S3] S3-14: a chart over every copy of a for_each sensor
    total = 0
    bids: list[int] = []
    if "series" in bind:
        wanted = [(s["sensor_id"], s["channel"]) for s in bind["series"]]
        visible = [
            (sid, ch)
            for sid, ch in wanted
            if ctx.principal.sees_sensor(ctx.inv, sid, ctx.allowed_groups)
        ]
        if not visible:
            return not_found()
    elif "selector" in bind:
        sel = bind["selector"]
        if not sel["channel"]:
            return misconfigured("selector_empty_channel")
        top = opts["top"] or ctx.limits["dashboards_max_chart_series"]
        visible, truncated, outside = await _series_of_selector(ctx, sel, top, opts["order"])
    else:  # template_sensor ([infra-F0] F0-06): its sensors in the scope, up to `top`
        from netmon.infra.views.widgets import is_for_each, template_sensor_ids

        ts = bind["template_sensor"]
        if is_for_each(ctx, ts["template"], ts["sensor"]) or "copy_order" in opts:
            # [infra-S3] S3-14 every copy, in `copy_order`
            from netmon.dashboards.data import copies as copies_mod

            copies, sids, truncated, total = copies_mod.chart_copies(ctx, w)
            if not sids:
                return copies_mod.empty_chart(w, copies, ctx)
            bids = copies.binding_ids
        else:
            sids, _bids = template_sensor_ids(ctx, ts)
            top = opts["top"] or ctx.limits["dashboards_max_chart_series"]
            truncated = len(sids) > top
            sids = sids[:top]
        if ts["channel"] is not None:
            visible = [(sid, ts["channel"]) for sid in sids]
        else:  # the primary channel of each
            vals = await channel_values(ctx, sids, None)
            visible = [(sid, vals[sid][0]) for sid in sids if sid in vals]
            if not visible:
                return not_found()
    sids = sorted({sid for sid, _ in visible})
    async with ctx.session() as session:
        chans = {
            (r.sensor_id, r.key): r.unit
            for r in await session.execute(
                text("SELECT sensor_id, key, unit FROM sensor_channels WHERE sensor_id = ANY(:i)"),
                {"i": sids},
            )
        }
        for sid, ch in visible:
            if (sid, ch) not in chans:
                if sid not in {s for s, _ in chans}:  # deleted since the inventory was read
                    continue
                res = misconfigured("channel_not_found", ch)
                res["deps"]["sensor_ids"] = sids
                return res
        visible = [(sid, ch) for sid, ch in visible if (sid, ch) in chans]
        if not visible:
            return not_found()
        span = RANGES_S[opts["range"]]
        max_points = ctx.limits["dashboards_chart_max_points"]
        bucket = bucket_seconds(span, max_points)
        start, end = ctx.now - timedelta(seconds=span), ctx.now
        rows = await session.execute(
            text(
                f"""
                SELECT {bucket_expr(bool(getattr(ctx.rt, "timescale_enabled", False)))} AS bucket,
                       sensor_id, channel, avg(value) AS avg, count(value) AS n
                FROM measurements
                WHERE sensor_id = ANY(:sids) AND channel = ANY(:chans)
                  AND time >= :start AND time <= :end
                GROUP BY 1, 2, 3 ORDER BY 2, 3, 1
                """
            ),
            {
                "bucket": bucket,
                "sids": sids,
                "chans": sorted({ch for _, ch in visible}),
                "start": start,
                "end": end,
            },
        )
        points: dict[tuple[int, str], list[list[Any]]] = {k: [] for k in visible}
        multi: dict[tuple[int, str], bool] = dict.fromkeys(visible, False)
        for r in rows:
            k = (r.sensor_id, r.channel)
            if k in points:
                points[k].append([iso(r.bucket), float(r.avg) if r.avg is not None else None])
                multi[k] = multi[k] or r.n > 1
    series = []
    for sid, ch in visible:
        s = ctx.inv.sensors[sid]
        d = ctx.inv.devices[s["device_id"]]
        one = {
            "sensor_id": sid,
            "sensor_name": s["name"],
            "device_name": d["name"],
            "channel": ch,
            "unit": chans[(sid, ch)],
            "points": points[(sid, ch)][-max_points:],
            "downsampled": multi[(sid, ch)],
        }
        if copies is not None and copies.item_ids.get(sid) is not None:
            one["item_id"] = copies.item_ids[sid]
        series.append(one)
    data = {"range": opts["range"], "from": iso(start), "to": iso(end), "series": series}
    if copies is not None:
        data["total"] = total
    return result(
        "ok",
        data=data,
        sensor_ids=sorted({sid for sid, _ in visible}),
        truncated=truncated,
        outside_scope=outside,
        binding_ids=bids,
    )
