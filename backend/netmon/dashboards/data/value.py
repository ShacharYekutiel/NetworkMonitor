"""[dash-D1] `value` widget: one channel of one sensor, with a 1 h sparkline (api.md § Batch
data, payload `value`). Reads the sensor row, its `sensor_channels` row and the measurements
through `services.history` (the sensor page's own queries and downsampling)."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from sqlalchemy import text

from netmon.services import status_codes
from netmon.dashboards.data.engine import (
    WidgetCtx,
    WidgetProblem,
    misconfigured,
    not_found,
    result,
)

SPARKLINE_S = 3600  # last hour; the history bucketing gives <= 60 points


async def load_sensor_channel(
    ctx: WidgetCtx, bind: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any]]:
    """(sensor, channel) payload parts of a `sensor` binding; raises WidgetProblem."""
    from netmon.poller.sensor_types import SENSOR_TYPES

    sid = bind["sensor_id"]
    if not ctx.principal.sees_sensor(ctx.inv, sid, ctx.allowed_groups):
        raise WidgetProblem(not_found())
    s = ctx.inv.sensors[sid]
    d = ctx.inv.devices[s["device_id"]]
    async with ctx.session() as session:
        srow = (
            await session.execute(
                text("SELECT status_message FROM sensors WHERE id = :id"), {"id": sid}
            )
        ).first()
        if srow is None:  # deleted since the inventory was read
            raise WidgetProblem(not_found())
        chans = (
            await session.execute(
                text(
                    "SELECT key, unit, last_value, status, warning_min, warning_max, down_min, "
                    "down_max FROM sensor_channels WHERE sensor_id = :id ORDER BY id"
                ),
                {"id": sid},
            )
        ).all()
    key = bind.get("channel")
    if key is None:
        tdef = SENSOR_TYPES.get(s["type"])
        key = tdef.primary_channel if tdef is not None else None
        if key not in {c.key for c in chans} and chans:
            key = chans[0].key  # e.g. a custom sensor's own channel list
    ch = next((c for c in chans if c.key == key), None)
    if ch is None:
        raise WidgetProblem(misconfigured("channel_not_found", key))
    maint = getattr(ctx.rt, "maintenance", None)
    sensor = {
        "id": sid,
        "name": s["name"],
        "type": s["type"],
        "device_id": s["device_id"],
        "device_name": d["name"],
        "status": s["status"],
        "status_message": srow.status_message,
        **status_codes.field(  # [1.11 F]
            "status_message_code", status_codes.code_of(srow.status_message, s["type"])
        ),
        "acknowledged": bool(s["acknowledged"]),
        "in_maintenance": bool(maint.in_maintenance(s["device_id"])) if maint else False,
    }
    channel = {
        "key": ch.key,
        "name": ch.key,
        "unit": ch.unit,
        "value": ch.last_value,
        "status": ch.status,
        "warning_min": ch.warning_min,
        "warning_max": ch.warning_max,
        "down_min": ch.down_min,
        "down_max": ch.down_max,
    }
    return sensor, channel


async def sparkline(ctx: WidgetCtx, sensor_id: int, key: str, unit: str) -> list[list[Any]]:
    from netmon.services.history import query_history

    async with ctx.session() as session:
        h = await query_history(
            session,
            timescale=bool(getattr(ctx.rt, "timescale_enabled", False)),
            sensor_id=sensor_id,
            channels=[(key, unit)],
            start=ctx.now - timedelta(seconds=SPARKLINE_S),
            end=ctx.now,
        )
    return [[p["t"], p["avg"]] for p in h["channels"][0]["points"]]


def sensor_bind(ctx: WidgetCtx, bind: dict[str, Any]) -> dict[str, Any]:
    """The `sensor` binding of a value / gauge widget; a `template_sensor` binding ([infra-F0]
    F0-06) resolves to the first visible sensor of the template sensor in its scope (by device
    name, then sensor id)."""
    if "template_sensor" not in bind:
        return bind["sensor"]  # type: ignore[no-any-return]
    from netmon.infra.views.widgets import template_sensor_ids

    ts = bind["template_sensor"]
    sids, _bids = template_sensor_ids(ctx, ts)
    return {"sensor_id": sids[0], "channel": ts["channel"]}


async def value_widget(ctx: WidgetCtx, w: dict[str, Any]) -> dict[str, Any]:
    if "template_sensor" in w["bind"] and w["options"].get("aggregate"):  # [infra-S3] S3-14
        from netmon.dashboards.data import copies

        return await copies.value_aggregate(ctx, w)
    bind = sensor_bind(ctx, w["bind"])
    sensor, channel = await load_sensor_channel(ctx, bind)
    spark = None
    if w["options"]["sparkline"]:
        spark = await sparkline(ctx, sensor["id"], channel["key"], channel["unit"])
    return result(
        "ok",
        data={"sensor": sensor, "channel": channel, "sparkline": spark},
        sensor_ids=[sensor["id"]],
    )
