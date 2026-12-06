"""[dash-D1] `top_n` widget (api.md § Batch data, payload `top_n`; data-model § Options `top_n`).

The selector's sensors ranked by the current value of `selector.channel` (`options.order`,
ties by sensor id), the first `options.n`. `candidates` = how many matched sensors have a
current value in that channel (the ranked set); sensors without one are not ranked.
"""

from __future__ import annotations

from typing import Any

from netmon.dashboards.data.engine import WidgetCtx, misconfigured, result
from netmon.dashboards.data.selector import resolve
from netmon.dashboards.data.table import channel_values


async def top_n_widget(ctx: WidgetCtx, w: dict[str, Any]) -> dict[str, Any]:
    if "selector" not in (w["bind"] or {}):
        return result("unavailable", reason="needs_infra")
    sel = w["bind"]["selector"]
    if not sel["channel"]:
        return misconfigured("selector_empty_channel")
    opts = w["options"]
    items, outside = resolve(ctx, sel)
    cap = ctx.limits["dashboards_max_selector_items"]
    truncated = len(items) > cap
    items = items[:cap]
    vals = await channel_values(ctx, [i.id for i in items], sel["channel"])
    ranked = [(i, vals[i.id]) for i in items if i.id in vals and vals[i.id][1] is not None]
    desc = opts["order"] == "desc"
    ranked.sort(key=lambda t: (-t[1][1] if desc else t[1][1], t[0].id))
    shown = ranked[: opts["n"]]
    rows = [
        {
            "sensor_id": i.id,
            "sensor_name": i.name,
            "device_id": i.device_id,
            "device_name": i.device_name,
            "value": v[1],
            "unit": v[2],
            "status": i.status,
        }
        for i, v in shown
    ]
    return result(
        "ok",
        data={"rows": rows, "candidates": len(ranked)},
        sensor_ids=[r["sensor_id"] for r in rows],
        truncated=truncated,
        outside_scope=outside,
    )
