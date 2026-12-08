"""[ops] `export.ports_csv` (architecture § 18.7): the ports CSV of one device as a background
export (any role, like the direct `GET /api/devices/{id}/ports.csv`). Same content and name
(BOM, formula guard). The direct download is not audited; neither is this."""

from __future__ import annotations

import asyncio
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from netmon.api.errors import not_found
from netmon.models import Device
from netmon.operations.files import ExportSpaceError
from netmon.operations.kinds.existing import target
from netmon.operations.registry import Plan, StartContext

MEDIA_TYPE = "text/csv; charset=utf-8"
CHUNK = 2000  # lines per write


class PortsCsvIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    device_id: int = Field(ge=1)


class PortsCsvHandler:
    model = PortsCsvIn
    slot = "exports"

    async def _device(self, ctx: StartContext, data: PortsCsvIn) -> Device:
        d = await ctx.session.get(Device, data.device_id)
        if d is None:
            raise not_found("Device")
        return d

    async def precheck(self, ctx: StartContext, data: PortsCsvIn) -> Plan:
        from netmon.api.ports import ports_csv_name
        from netmon.operations.service import FileSpec

        ctx.rt.operations.store.check_space()  # 409 export_space before the row
        d = await self._device(ctx, data)
        return Plan(
            params={},
            target=target("device", d.id, d.name),
            file=FileSpec(ports_csv_name(d.name), MEDIA_TYPE, "csv"),
            queued=True,
            extra={"data": data},
        )

    async def estimate(self, ctx: StartContext, data: PortsCsvIn) -> dict[str, Any]:
        from netmon.api.ports import ports_csv_lines

        await self._device(ctx, data)
        rows = len(await ports_csv_lines(ctx.rt, ctx.session, data.device_id)) - 1
        return {"rows": rows, "direct_max": None, "direct": True}

    async def run(self, ctx: StartContext, handle: Any, plan: Plan) -> None:
        from netmon.api.ports import ports_csv_lines

        data: PortsCsvIn = plan.extra["data"]
        async with ctx.rt.sessionmaker() as session:
            if await session.get(Device, data.device_id) is None:
                await handle.finish("failed", error_code="target_gone")
                return
            lines = await ports_csv_lines(ctx.rt, session, data.device_id)
        rows = len(lines) - 1
        handle.progress(0, rows)
        writer = ctx.rt.operations.store.writer(int(handle.id), "csv")
        try:
            with writer:
                for i in range(0, len(lines), CHUNK):
                    if handle.cancel_requested:
                        writer.abort()
                        await handle.finish("cancelled", counters={"rows": max(0, i - 1)})
                        return
                    chunk = "".join(lines[i : i + CHUNK]).encode("utf-8")
                    await asyncio.to_thread(writer.write, chunk)
                    done = min(rows, i + CHUNK - 1)
                    handle.progress(done, counters={"rows": done})
                size = await asyncio.to_thread(writer.commit)
        except ExportSpaceError as exc:
            await handle.finish("failed", error_code="export_space", error=str(exc))
            return
        handle.file_ready(size)
        await handle.finish("succeeded", counters={"rows": rows})


HANDLER = PortsCsvHandler()
