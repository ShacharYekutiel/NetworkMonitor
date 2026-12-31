"""[1.10.0 search, exposure] `export.flow_exposure_csv` (architecture § 15.2.36): the Internet
exposure rows as a background CSV — the same columns, name, order and bytes as the direct
`GET /api/flows/cloud/exposure.csv`, complete up to `cloud_traffic_export_max_rows` (beyond:
`counters.truncated` and a last line saying so). Built page by page through the search guard,
cancel between pages. Any role; feature `cloud_traffic` and the setting
`flows_exposure_enabled`. Audited `flow_exposure.export` (background, the row count)."""

from __future__ import annotations

import asyncio
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from netmon.api.errors import ApiError
from netmon.operations.files import ExportSpaceError
from netmon.operations.registry import Plan, StartContext

MEDIA_TYPE = "text/csv; charset=utf-8"


class FlowExposureCsvIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    filter: str | None = Field(default=None, max_length=1_000_000)
    since: str = Field(max_length=64)
    until: str = Field(max_length=64)
    action: Literal["all", "accept", "reject"] = "all"


class FlowExposureCsv:
    kind = "export.flow_exposure_csv"
    model = FlowExposureCsvIn
    slot = "exports"

    async def _checked(self, ctx: StartContext, data: FlowExposureCsvIn) -> dict[str, Any]:
        from netmon.aws.flowlogs import exposure
        from netmon.aws.flowlogs import settings as fls

        await exposure.require(ctx.session)  # the toggle, as the endpoints
        cfg = await fls.load(ctx.session)
        try:
            s, u = exposure.parse_range(ctx.rt, data.since, data.until)
        except ApiError as e:  # the params live in the body here
            if e.details:
                e.details = [{**d, "loc": ["body", "params", *d["loc"][1:]]} for d in e.details]
            raise
        q = await exposure.prepare(
            ctx.rt, ctx.session, cfg, since=s, until=u, action=data.action, filter_=data.filter
        )
        return {"cfg": cfg, "q": q, "since": s, "until": u}

    async def precheck(self, ctx: StartContext, data: FlowExposureCsvIn) -> Plan:
        from netmon.aws.flowlogs import exposure
        from netmon.operations.service import FileSpec

        chk = await self._checked(ctx, data)
        await asyncio.to_thread(ctx.rt.operations.store.check_space)
        return Plan(
            params=data.model_dump(mode="json"),
            file=FileSpec(exposure.csv_name(chk["since"], chk["until"]), MEDIA_TYPE, "csv"),
            extra={"data": data},
        )

    async def estimate(self, ctx: StartContext, data: FlowExposureCsvIn) -> dict[str, Any]:
        """`rows` = the exposure rows, counted up to `direct_max + 1` under the search timeout
        (null on a timeout)."""
        from sqlalchemy import text

        from netmon.aws.flowlogs import exposure, search
        from netmon.aws.flowlogs import settings as fls

        chk = await self._checked(ctx, data)
        cfg = chk["cfg"]
        mx = fls.num(cfg, "cloud_traffic_export_direct_max_rows")
        cond, params = exposure.where(chk["q"])
        # [1.11 exposure rollup] ON: the rows as the view merges them (OFF: today's count)
        sql = exposure.count_sql(chk["q"], cond)
        if sql is None:
            sql = (
                "SELECT count(*) FROM (SELECT 1 FROM ("
                + exposure.MATCHED.format(cond=cond)
                + ") m GROUP BY eni, protocol, port LIMIT :cap) t"
            )
        else:
            params = {**params, **exposure.count_params(chk["q"])}
        rows: int | None
        try:
            async with search.guard(ctx.rt, cfg) as s:
                rows = int((await s.execute(text(sql), {**params, "cap": mx + 1})).scalar_one())
        except ApiError as e:
            if e.code not in ("search_timeout", "search_busy"):
                raise
            rows = None
        return {"rows": rows, "direct_max": mx, "direct": rows is not None and rows <= mx}

    async def run(self, ctx: StartContext, h: Any, plan: Plan) -> None:
        from netmon.aws.flowlogs import exposure
        from netmon.aws.flowlogs import settings as fls
        from netmon.services import audit
        from netmon.services.audit import csv_line

        data: FlowExposureCsvIn = plan.extra["data"]
        rt = ctx.rt
        async with rt.sessionmaker() as s:
            cfg = await fls.load(s)
            try:
                since, until = exposure.parse_range(rt, data.since, data.until)
                q = await exposure.prepare(
                    rt, s, cfg, since=since, until=until, action=data.action, filter_=data.filter
                )
            except ApiError as e:
                await h.finish("failed", error_code=e.code, error=e.message)
                return
        mx = fls.num(cfg, "cloud_traffic_export_max_rows")
        rows = 0
        truncated = False
        h.progress(0, None)
        try:
            with rt.operations.store.writer(int(h.id), "csv") as wr:
                async for chunk, n, trunc in exposure.csv_chunks(
                    rt, q, max_rows=mx, cancelled=lambda: h.cancel_requested
                ):
                    await asyncio.to_thread(wr.write, chunk.encode("utf-8"))
                    rows += n
                    truncated = truncated or trunc
                    h.progress(rows, counters={"rows": rows, "truncated": int(truncated)})
                if h.cancel_requested:
                    wr.abort()
                    await h.finish("cancelled", counters={"rows": rows})
                    return
                if truncated:
                    line = csv_line(
                        [f"# truncated: more than {mx} rows (cloud_traffic_export_max_rows)"]
                    )
                    await asyncio.to_thread(wr.write, line.encode("utf-8"))
                size = await asyncio.to_thread(wr.commit)
        except ExportSpaceError as exc:
            await h.finish("failed", error_code="export_space", error=str(exc))
            return
        except ApiError as e:  # search_timeout / search_busy on a page
            await h.finish("failed", error_code=e.code, error=e.message)
            return
        await audit.record_now(
            rt,
            ctx.audit,
            "flow_exposure.export",
            None,
            exposure.export_audit(
                data.filter, since, until, data.action, rows, "background", truncated
            ),
        )
        h.progress(rows, counters={"rows": rows, "truncated": int(truncated)})
        h.file_ready(size)
        await h.finish("succeeded")


HANDLER = FlowExposureCsv()
