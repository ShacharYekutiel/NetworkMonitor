"""[dash-D1] `gauge` widget: as `value` (no sparkline) plus the scale and the threshold bands
(api.md § Batch data, payload `gauge`; data-model § Options `gauge`)."""

from __future__ import annotations

from typing import Any

from netmon.dashboards.data.engine import WidgetCtx, misconfigured, result
from netmon.dashboards.data.value import load_sensor_channel, sensor_bind


def scale(options: dict[str, Any], channel: dict[str, Any]) -> tuple[float, float] | None:
    """(min, max) of the gauge; None when no max can be found (misconfigured / gauge_needs_max).
    A null `max` takes 100 for a `%` channel, else the highest down / warning maximum."""
    lo = options["min"] if options["min"] is not None else 0.0
    hi = options["max"]
    if hi is None:
        if channel["unit"] == "%":
            hi = 100.0
        else:
            tops = [v for v in (channel["down_max"], channel["warning_max"]) if v is not None]
            hi = max(tops) if tops else None
    if hi is None or not lo < hi:
        return None
    return float(lo), float(hi)


def bands(lo: float, hi: float, ch: dict[str, Any]) -> list[dict[str, Any]]:
    """Threshold bands inside [lo, hi]: down below `down_min`, warning up to `warning_min`,
    warning from `warning_max`, down from `down_max`."""
    out: list[dict[str, Any]] = []

    def add(a: float | None, b: float | None, status: str) -> None:
        if a is None or b is None:
            return
        a, b = max(a, lo), min(b, hi)
        if a < b:
            out.append({"from": a, "to": b, "status": status})

    dmin, wmin, wmax, dmax = ch["down_min"], ch["warning_min"], ch["warning_max"], ch["down_max"]
    add(lo, dmin, "down")
    add(dmin if dmin is not None else lo, wmin, "warning")
    add(wmax, dmax if dmax is not None else hi, "warning")
    add(dmax, hi, "down")
    return out


async def gauge_widget(ctx: WidgetCtx, w: dict[str, Any]) -> dict[str, Any]:
    sensor, channel = await load_sensor_channel(ctx, sensor_bind(ctx, w["bind"]))
    sc = scale(w["options"], channel)
    if sc is None:
        res = misconfigured("gauge_needs_max")
        res["deps"]["sensor_ids"] = [sensor["id"]]
        return res
    lo, hi = sc
    return result(
        "ok",
        data={
            "sensor": sensor,
            "channel": channel,
            "min": lo,
            "max": hi,
            "bands": bands(lo, hi, channel),
        },
        sensor_ids=[sensor["id"]],
    )
