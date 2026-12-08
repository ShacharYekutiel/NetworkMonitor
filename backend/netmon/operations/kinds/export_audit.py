"""[ops] `export.audit_csv` (architecture § 18.7): every matching audit row into a CSV file under
the exports directory, streamed in chunks of 2 000 (constant memory, any number of rows), with
the same bytes as the direct download (BOM, header, formula guard, order) and the same name.
Cancel between chunks (the `.part` is deleted). Not audited (the direct download is not)."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from netmon.api.errors import validation_error
from netmon.operations.files import ExportSpaceError, ExportWriter
from netmon.operations.registry import Plan, StartContext
from netmon.operations.service import FileSpec, Handle
from netmon.services import audit as audit_svc
from netmon.services import settings as settings_svc

log = logging.getLogger("netmon.operations")


class Cancelled(Exception):
    """Raised between chunks when the owner cancelled (or the server stops)."""


class AuditExportIn(BaseModel):
    """The `GET /api/audit/export.csv` query as an object."""

    model_config = ConfigDict(extra="forbid")
    since: datetime | None = None
    until: datetime | None = None
    actor: str | None = Field(default=None, max_length=256)
    actor_user_id: int | None = None
    action: str | None = Field(default=None, max_length=64)
    entity_type: str | None = Field(default=None, max_length=32)
    entity_id: int | None = None
    device_id: int | None = None
    ip: str | None = Field(default=None, max_length=45)

    def filter(self) -> audit_svc.AuditFilter:
        return audit_svc.AuditFilter(
            since=self.since,
            until=self.until,
            actor=self.actor or None,
            actor_user_id=self.actor_user_id,
            action=self.action or None,
            entity_type=self.entity_type or None,
            entity_id=self.entity_id,
            device_id=self.device_id,
            ip=self.ip or None,
        )


async def finish_export(
    h: Handle, w: ExportWriter, rows: int, counters: dict[str, int] | None = None
) -> None:
    size = await asyncio.to_thread(w.commit)
    h.progress(counters={"rows": rows, **(counters or {})})
    h.file_ready(size)
    await h.finish("succeeded")


async def fail_space(h: Handle, exc: ExportSpaceError) -> None:
    await h.finish("failed", error_code="export_space", error=str(exc))


class AuditCsv:
    kind = "export.audit_csv"
    model = AuditExportIn
    slot = "exports"

    def _checked(self, data: AuditExportIn) -> audit_svc.AuditFilter:
        if data.since is not None and data.until is not None and data.since > data.until:
            raise validation_error(["body", "params", "since"], "must be before until")
        return data.filter()

    async def precheck(self, ctx: StartContext, data: AuditExportIn) -> Plan:
        flt = self._checked(data)
        await asyncio.to_thread(ctx.rt.operations.store.check_space)
        name = await audit_svc.export_name(ctx.rt, flt)
        sent = data.model_dump(mode="json", exclude_none=True)
        return Plan(
            params=sent,
            file=FileSpec(name, "text/csv; charset=utf-8", "csv"),
            extra={"filter": flt},
        )

    async def estimate(self, ctx: StartContext, data: AuditExportIn) -> dict[str, Any]:
        flt = self._checked(data)
        mx = int(await settings_svc.get(ctx.session, "audit_export_direct_max_rows"))
        rows = await audit_svc.count_matching(ctx.session, flt, mx + 1)
        return {"rows": rows, "direct_max": mx, "direct": rows <= mx}

    async def run(self, ctx: StartContext, h: Handle, plan: Plan) -> None:
        rt = ctx.rt
        flt: audit_svc.AuditFilter = plan.extra["filter"]
        async with rt.sessionmaker() as s:
            total = await audit_svc.count_matching(s, flt, 2**62)
        h.progress(0, total)
        rows = 0
        try:
            with rt.operations.store.writer(h.id, "csv") as w:
                async for chunk, n in audit_svc.export_chunks(rt, flt, None):
                    if h.cancel_requested:
                        raise Cancelled
                    await asyncio.to_thread(w.write, chunk.encode("utf-8"))
                    rows += n
                    h.progress(add=n, inc={"rows": n})
                await finish_export(h, w, rows)
        except Cancelled:
            await h.finish("cancelled")
        except ExportSpaceError as exc:
            await fail_space(h, exc)


HANDLER = AuditCsv()
