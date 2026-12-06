"""[ops] `export.config_zip` (architecture § 18.7): every device's latest stored configuration
as a ZIP, written to the export store as it is read (keyset pages of 200 devices, one ZIP entry
per config, ZIP_DEFLATED on the open file): constant memory whatever the device count. The
content and names are those of `GET /api/config-backups/export.zip` (configs as stored, masked
when masking is ON), only complete. Audited once (`config.export`) when the file is ready."""

from __future__ import annotations

import asyncio
import contextlib
import zipfile
from typing import Any

from pydantic import BaseModel, ConfigDict
from sqlalchemy import text

from netmon.api.errors import validation_error
from netmon.operations.files import ExportSpaceError
from netmon.operations.kinds.existing import target
from netmon.operations.registry import Plan, StartContext

PAGE = 200
MEDIA_TYPE = "application/zip"


class ConfigZipIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    group_id: int | None = None


async def _group_name(session: Any, group_id: int | None) -> str | None:
    if group_id is None:
        return None
    return (
        await session.execute(text("SELECT name FROM groups WHERE id = :g"), {"g": group_id})
    ).scalar_one_or_none()


async def _count(session: Any, group_id: int | None, limit: int | None = None) -> int:
    from netmon.api.configbackup import config_zip_where

    where, params = await config_zip_where(session, group_id)
    lim = "" if limit is None else " LIMIT :lim"
    if limit is not None:
        params["lim"] = limit
    sql = (
        "SELECT count(*) FROM (SELECT 1 FROM config_versions v JOIN devices d "  # noqa: S608
        f"ON d.id = v.device_id WHERE {where}{lim}) x"
    )
    return int((await session.execute(text(sql), params)).scalar_one())


async def _checked_group(session: Any, group_id: int | None) -> str | None:
    """Owner decision 9: an unknown id is refused before an operation starts (422)."""
    name = await _group_name(session, group_id)
    if group_id is not None and name is None:
        raise validation_error(["body", "params", "group_id"], "group does not exist")
    return name


class ConfigZipHandler:
    model = ConfigZipIn
    slot = "exports"

    async def precheck(self, ctx: StartContext, data: ConfigZipIn) -> Plan:
        from netmon.api.configbackup import config_zip_name
        from netmon.operations.service import FileSpec

        name = await _checked_group(ctx.session, data.group_id)
        ctx.rt.operations.store.check_space()  # 409 export_space before the row
        total = await _count(ctx.session, data.group_id)
        return Plan(
            params={"group_name": name},
            target=target("group", data.group_id, name) if data.group_id is not None else None,
            total=total,
            file=FileSpec(await config_zip_name(ctx.rt, ctx.session), MEDIA_TYPE, "zip"),
            queued=True,
            extra={"data": data},
        )

    async def estimate(self, ctx: StartContext, data: ConfigZipIn) -> dict[str, Any]:
        from netmon.api.configbackup import config_zip_direct_limit

        await _checked_group(ctx.session, data.group_id)
        # [1.9.0 merge] the same cap as the direct ZIP (the lower of the two settings)
        limit, _keys = await config_zip_direct_limit(ctx.rt, ctx.session)
        rows = await _count(ctx.session, data.group_id, limit + 1)
        return {"rows": rows, "direct_max": limit, "direct": rows <= limit}

    async def run(self, ctx: StartContext, handle: Any, plan: Plan) -> None:
        from netmon.api.configbackup import ZipNames, audit_config_export, config_zip_where

        data: ConfigZipIn = plan.extra["data"]
        store = ctx.rt.operations.store
        writer = store.writer(int(handle.id), "zip")
        names = ZipNames()
        devices = 0
        zf: zipfile.ZipFile | None = None
        # the device filter once (a group's subtree from one inventory read), not per page
        async with ctx.rt.sessionmaker() as session:
            base_where, base_params = await config_zip_where(session, data.group_id)
        try:
            with writer:
                f = writer.file
                zf = zipfile.ZipFile(f, "w", zipfile.ZIP_DEFLATED)
                try:
                    last: tuple[str, int] | None = None
                    while True:
                        if handle.cancel_requested:
                            _close(zf)
                            writer.abort()
                            await handle.finish("cancelled", counters={"devices": devices})
                            return
                        async with ctx.rt.sessionmaker() as session:
                            where, params = base_where, dict(base_params)
                            if last is not None:
                                where += " AND (d.name, d.id) > (:ln, :li)"
                                params.update(ln=last[0], li=last[1])
                            rows = (
                                await session.execute(
                                    text(
                                        "SELECT d.id, d.name, v.content FROM config_versions v "  # noqa: S608
                                        f"JOIN devices d ON d.id = v.device_id WHERE {where} "
                                        "ORDER BY d.name, d.id LIMIT :page"
                                    ),
                                    {**params, "page": PAGE},
                                )
                            ).all()
                        if not rows:
                            break
                        before = f.tell()
                        page = [(names.entry(r.name, r.id), r.content) for r in rows]
                        await asyncio.to_thread(_write_page, zf, page)
                        writer.count(f.tell() - before)  # disk limits every 16 MB
                        devices += len(rows)
                        handle.progress(devices, counters={"devices": devices})
                        last = (rows[-1].name, int(rows[-1].id))
                    before = f.tell()
                    await asyncio.to_thread(zf.close)
                    writer.count(f.tell() - before)
                    size = await asyncio.to_thread(writer.commit)
                finally:
                    _close(zf)  # D2: closed before the writer removes the .part
        except ExportSpaceError as exc:
            await handle.finish(
                "failed", error_code="export_space", error=str(exc), counters={"devices": devices}
            )
            return
        handle.file_ready(size)
        async with ctx.rt.sessionmaker() as session:
            await audit_config_export(session, ctx.audit, devices, data.group_id)
            await session.commit()
        await handle.finish("succeeded", counters={"devices": devices})


def _close(zf: zipfile.ZipFile | None) -> None:
    """Close the ZipFile on every path that does not complete it (idempotent; its file may
    already be closed and deleted by the writer)."""
    if zf is None:
        return
    with contextlib.suppress(Exception):
        zf.close()
    zf.fp = None  # nothing left for the finalizer to write


def _write_page(zf: zipfile.ZipFile, page: list[tuple[str, str]]) -> None:
    for name, content in page:
        zf.writestr(name, content)


HANDLER = ConfigZipHandler()
