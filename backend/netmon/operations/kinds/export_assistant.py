"""[ops] `export.assistant_table` (architecture § 18.7): an assistant table as a file in the
background. A data table re-runs its tool with the row limit `exports_assistant_max_rows` and the
time budget `exports_assistant_timeout_s` (the direct download: `assistant_export_direct_max_rows`
and 30 s); a table as shown is the stored answer's table. Same checks (owner's message, admin +
session, the tool's gate), same columns, redaction, sheet direction and name as the direct
download; the XLSX data sheet continues on "Data 2", … past Excel's row limit. Audited
`assistant.export` once when the file is ready."""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, model_validator

from netmon.api.errors import ApiError
from netmon.operations.files import ExportSpaceError
from netmon.operations.kinds.export_audit import Cancelled, fail_space
from netmon.operations.registry import Plan, StartContext
from netmon.operations.service import FileSpec, Handle, Target
from netmon.services import settings as settings_svc

log = logging.getLogger("netmon.operations")


class AssistantExportIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: Literal["data", "shown"]
    message_id: int
    seq: int | None = None
    index: int | None = None
    format: Literal["xlsx", "csv"] = "xlsx"

    @model_validator(mode="after")
    def _which(self) -> AssistantExportIn:
        if self.source == "data" and self.seq is None:
            raise ValueError("a data table needs 'seq'")
        if self.source == "shown" and self.index is None:
            raise ValueError("a table as shown needs 'index'")
        return self


class AssistantTable:
    kind = "export.assistant_table"
    model = AssistantExportIn
    slot = "exports"

    async def _source(self, ctx: StartContext, data: AssistantExportIn) -> dict[str, Any]:
        from netmon.api import assistant_export as ae

        if data.source == "data":
            assert data.seq is not None
            return await ae.data_table_source(
                ctx.rt, ctx.session, ctx.user, data.message_id, data.seq
            )
        assert data.index is not None
        return await ae.shown_table_source(
            ctx.rt, ctx.session, ctx.user, data.message_id, data.index
        )

    async def precheck(self, ctx: StartContext, data: AssistantExportIn) -> Plan:
        from netmon.api import assistant_export as ae
        from netmon.assistant import tables
        from netmon.services import xlsx

        src = await self._source(ctx, data)
        await asyncio.to_thread(ctx.rt.operations.store.check_space)
        now = ae._now(ctx.rt)  # noqa: SLF001
        if data.source == "data":
            name = ae.data_table_name(src, now, data.format)
        else:
            name = ae.shown_table_name(src, now, data.format)
        media = tables.CSV_MEDIA_TYPE if data.format == "csv" else xlsx.MEDIA_TYPE
        u = ctx.user
        user = SimpleNamespace(
            id=u.id, username=u.username, role=u.role, language=getattr(u, "language", "en")
        )
        return Plan(
            params={"source": data.source, "format": data.format},
            target=Target("message", data.message_id, None),
            file=FileSpec(name, media, data.format),
            extra={"src": src, "now": now, "user": user, "data": data},
        )

    async def estimate(self, ctx: StartContext, data: AssistantExportIn) -> dict[str, Any]:
        from netmon.api import assistant_export as ae

        src = await self._source(ctx, data)
        mx = await ae.direct_max_rows(ctx.session)
        rows = None if data.source == "data" else len(src["table"].rows)
        return {"rows": rows, "direct_max": mx, "direct": rows is not None and rows <= mx}

    async def run(self, ctx: StartContext, h: Handle, plan: Plan) -> None:
        from netmon.api import assistant_export as ae

        rt = ctx.rt
        data: AssistantExportIn = plan.extra["data"]
        src, now, user = plan.extra["src"], plan.extra["now"], plan.extra["user"]
        async with rt.sessionmaker() as session:
            max_rows = int(await settings_svc.get(session, "exports_assistant_max_rows"))
            timeout = float(await settings_svc.get(session, "exports_assistant_timeout_s"))
            try:
                if data.source == "data":
                    exp = await ae.data_table_export(
                        rt, session, user, src, max_rows=max_rows, timeout_s=timeout, now=now
                    )
                else:
                    exp = await ae.shown_table_export(
                        session, user, src, max_rows=max_rows, now=now
                    )
            except ApiError as exc:
                code = {504: "timeout", 404: "target_gone"}.get(exc.status, "subsystem")
                await h.finish("failed", error_code=code, error=exc.message)
                return
        n = len(exp.rows)
        h.progress(0, n)
        try:
            with rt.operations.store.writer(h.id, data.format) as w:

                def tick() -> None:
                    w.sync()
                    if h.cancel_requested:
                        raise Cancelled

                await asyncio.to_thread(exp.write, w.file, data.format, 2000, tick)
                size = await asyncio.to_thread(w.commit)
            async with rt.sessionmaker() as session:  # once, when the file is ready
                await ae.record_export(
                    session,
                    ctx.audit,
                    data.message_id,
                    {
                        "source": data.source,
                        **({"seq": data.seq} if data.source == "data" else {"index": data.index}),
                        **({"tool": src["tool"].name} if data.source == "data" else {}),
                        "format": data.format,
                        "rows": n,
                        "capped": exp.capped,
                    },
                )
            h.progress(n, counters={"rows": n, "capped": int(exp.capped)})
            h.file_ready(size)
            await h.finish("succeeded")
        except Cancelled:
            await h.finish("cancelled")
        except ExportSpaceError as exc:
            await fail_space(h, exc)


HANDLER = AssistantTable()
