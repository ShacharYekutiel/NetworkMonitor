"""[1.10.0 search, on-prem] `export.flow_conversations_csv` (architecture § 15.2.34): the matching
conversation rows of a device-scope flow filter as a background CSV — the same columns, name and
bytes as the direct `GET /api/flows/search/records.csv?source=device`, complete up to
`cloud_traffic_export_max_rows` (beyond: `counters.truncated` and a last line saying so). Built page
by page through the search guard, cancel between pages. Any role; feature `flows`. Audited
`flow_conversations.export` (background, the row count)."""

from __future__ import annotations

import asyncio
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from netmon.api.errors import ApiError
from netmon.operations.files import ExportSpaceError
from netmon.operations.registry import Plan, StartContext

MEDIA_TYPE = "text/csv; charset=utf-8"


class FlowConversationsCsvIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    filter: str | None = Field(default=None, max_length=1_000_000)
    since: str = Field(max_length=64)
    until: str = Field(max_length=64)
    exporter_id: int | None = None


def _services(rt: Any) -> Any:
    c = getattr(rt, "flows", None)
    if c is not None:
        return c.services()
    from netmon.flows.services import default_map

    return default_map()


class FlowConversationsCsv:
    kind = "export.flow_conversations_csv"
    model = FlowConversationsCsvIn
    slot = "exports"

    async def _checked(self, ctx: StartContext, data: FlowConversationsCsvIn) -> dict[str, Any]:
        from netmon.aws.flowlogs import search
        from netmon.aws.flowlogs import settings as fls
        from netmon.flows import query
        from netmon.flows import search as dsearch

        if not await dsearch.enabled(ctx.session):  # [on-prem] the toggle, as the endpoints
            raise dsearch.disabled_error()
        cfg = await fls.load(ctx.session)
        try:
            s, u = search.parse_range(data.since, data.until)
        except ApiError as e:  # the params live in the body here
            if e.details:
                e.details = [{**d, "loc": ["body", "params", *d["loc"][1:]]} for d in e.details]
            raise
        res = await dsearch.check(ctx.session, data.filter, cfg)
        ids = await query.exporter_ids(ctx.session, data.exporter_id, None)
        return {"cfg": cfg, "res": res, "since": s, "until": u, "ids": ids}

    async def precheck(self, ctx: StartContext, data: FlowConversationsCsvIn) -> Plan:
        from netmon.flows import search as dsearch
        from netmon.operations.service import FileSpec

        chk = await self._checked(ctx, data)
        await asyncio.to_thread(ctx.rt.operations.store.check_space)
        return Plan(
            params=data.model_dump(mode="json"),
            file=FileSpec(dsearch.csv_name(chk["since"], chk["until"]), MEDIA_TYPE, "csv"),
            extra={"data": data},
        )

    async def estimate(self, ctx: StartContext, data: FlowConversationsCsvIn) -> dict[str, Any]:
        """`rows` = a count bounded by `direct_max + 1` under the search timeout (null on a
        timeout)."""
        from sqlalchemy import text

        from netmon.aws.flowlogs import search
        from netmon.aws.flowlogs import settings as fls
        from netmon.flows import search as dsearch

        chk = await self._checked(ctx, data)
        cfg = chk["cfg"]
        mx = fls.num(cfg, "cloud_traffic_export_direct_max_rows")
        w = dsearch.window(ctx.rt, cfg, chk["since"], chk["until"], records=True)
        cond, params = dsearch.where(chk["res"], w, chk["ids"])
        rows: int | None
        try:
            async with search.guard(ctx.rt, cfg) as s:
                rows = int(
                    (
                        await s.execute(
                            text(
                                "SELECT count(*) FROM (SELECT 1 FROM flow_conv_1m c WHERE "  # noqa: S608
                                f"{cond} GROUP BY {', '.join(dsearch.KEY_COLS)} LIMIT :cap) t"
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
        from netmon.flows import query
        from netmon.flows import search as dsearch
        from netmon.services import audit
        from netmon.services.audit import csv_line

        data: FlowConversationsCsvIn = plan.extra["data"]
        rt = ctx.rt
        async with rt.sessionmaker() as s:
            cfg = await fls.load(s)
            try:
                res = await dsearch.check(s, data.filter, cfg)
                since, until = search.parse_range(data.since, data.until)
            except ApiError as e:
                await h.finish("failed", error_code=e.code, error=e.message)
                return
            ids = await query.exporter_ids(s, data.exporter_id, None)
        w = dsearch.window(rt, cfg, since, until, records=True)
        mx = fls.num(cfg, "cloud_traffic_export_max_rows")
        rows = 0
        truncated = False
        h.progress(0, None)
        try:
            with rt.operations.store.writer(int(h.id), "csv") as wr:
                async for chunk, n, trunc in dsearch.csv_chunks(
                    rt, cfg, res, w, ids, max_rows=mx, services=_services(rt),
                    cancelled=lambda: h.cancel_requested,
                ):  # fmt: skip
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
            "flow_conversations.export",
            None,
            dsearch.export_audit(
                data.filter, since, until, data.exporter_id, rows, "background", truncated
            ),
        )
        h.progress(rows, counters={"rows": rows, "truncated": int(truncated)})
        h.file_ready(size)
        await h.finish("succeeded")


HANDLER = FlowConversationsCsv()
