"""[1.10.0 search] `export.flow_records_csv` (architecture § 15.2.27, data-model "[search] Operation
kind, audit"): the records of a flow-log filter as a background CSV — the same columns, name and
bytes as the direct `GET /api/flows/search/records.csv?source=cloud`, complete up to
`cloud_traffic_export_max_rows` (beyond: `counters.truncated` and a last line saying so). Built page
by page through the search guard (each page under the statement timeout), cancel between pages.
Any role; feature `cloud_traffic`. Audited `flow_records.export` (background, the row count)."""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from netmon.api.errors import ApiError
from netmon.operations.files import ExportSpaceError
from netmon.operations.registry import Plan, StartContext

log = logging.getLogger("netmon.operations")
MEDIA_TYPE = "text/csv; charset=utf-8"


class FlowRecordsCsvIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    filter: str | None = Field(default=None, max_length=1_000_000)
    since: str = Field(max_length=64)
    until: str = Field(max_length=64)
    action: Literal["all", "accept", "reject"] = "all"
    symmetric: bool = False


class FlowRecordsCsv:
    kind = "export.flow_records_csv"
    model = FlowRecordsCsvIn
    slot = "exports"

    async def _checked(self, ctx: StartContext, data: FlowRecordsCsvIn) -> dict[str, Any]:
        from netmon.aws.flowlogs import search
        from netmon.aws.flowlogs import settings as fls

        cfg = await fls.load(ctx.session)
        try:
            s, u = search.parse_range(data.since, data.until)
        except ApiError as e:  # the params live in the body here
            if e.details:
                e.details = [{**d, "loc": ["body", "params", *d["loc"][1:]]} for d in e.details]
            raise
        res = await search.check(ctx.rt, ctx.session, data.filter, cfg)
        return {"cfg": cfg, "res": res, "since": s, "until": u}

    async def precheck(self, ctx: StartContext, data: FlowRecordsCsvIn) -> Plan:
        from netmon.aws.flowlogs import search
        from netmon.operations.service import FileSpec

        chk = await self._checked(ctx, data)
        await asyncio.to_thread(ctx.rt.operations.store.check_space)
        return Plan(
            params=data.model_dump(mode="json"),
            file=FileSpec(search.csv_name(chk["since"], chk["until"]), MEDIA_TYPE, "csv"),
            extra={"data": data},
        )

    async def estimate(self, ctx: StartContext, data: FlowRecordsCsvIn) -> dict[str, Any]:
        """`rows` = a count bounded by `direct_max + 1` under the search timeout (null on a
        timeout)."""
        from sqlalchemy import text

        from netmon.aws.flowlogs import search
        from netmon.aws.flowlogs import settings as fls

        chk = await self._checked(ctx, data)
        cfg = chk["cfg"]
        mx = fls.num(cfg, "cloud_traffic_export_direct_max_rows")
        w = search.window(ctx.rt, cfg, chk["since"], chk["until"])
        act = None if data.action == "all" else data.action
        cond, params = search.where(chk["res"], w, action=act, symmetric=data.symmetric)
        rows: int | None
        try:
            async with search.guard(ctx.rt, cfg) as s:
                rows = int(
                    (
                        await s.execute(
                            text(
                                "SELECT count(*) FROM (SELECT 1 FROM cloud_traffic_records r WHERE "  # noqa: S608
                                f"{cond} LIMIT :cap) t"
                            ),
                            {**params, "cap": mx + 1},
                        )
                    ).scalar_one()
                )
        except ApiError as e:
            if e.code not in ("search_timeout", "search_busy"):
                raise
            rows = None
        return {"rows": rows, "direct_max": mx, "direct": rows is not None and rows <= mx}

    async def run(self, ctx: StartContext, h: Any, plan: Plan) -> None:
        from netmon.aws.flowlogs import search
        from netmon.aws.flowlogs import settings as fls
        from netmon.services import audit
        from netmon.services.audit import csv_line

        data: FlowRecordsCsvIn = plan.extra["data"]
        rt = ctx.rt
        async with rt.sessionmaker() as s:
            cfg = await fls.load(s)
            try:
                res = await search.check(rt, s, data.filter, cfg)
                since, until = search.parse_range(data.since, data.until)
            except ApiError as e:
                await h.finish("failed", error_code=e.code, error=e.message)
                return
        w = search.window(rt, cfg, since, until)
        mx = fls.num(cfg, "cloud_traffic_export_max_rows")
        act = None if data.action == "all" else data.action
        rows = 0
        truncated = False
        h.progress(0, None)
        try:
            with rt.operations.store.writer(int(h.id), "csv") as wr:
                async for chunk, n, trunc in search.csv_chunks(
                    rt,
                    cfg,
                    res,
                    w,
                    action=act,
                    symmetric=data.symmetric,
                    max_rows=mx,
                    cancelled=lambda: h.cancel_requested,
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
                        [f"# truncated: more than {mx} records (cloud_traffic_export_max_rows)"]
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
            "flow_records.export",
            None,
            search.export_audit(
                data.filter, since, until, data.action, data.symmetric, rows, "background",
                truncated,
            ),
        )  # fmt: skip
        h.progress(rows, counters={"rows": rows, "truncated": int(truncated)})
        h.file_ready(size)
        await h.finish("succeeded")


HANDLER = FlowRecordsCsv()
